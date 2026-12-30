"""页面级时间标注：每页覆盖的时间（年谱/档案类编年文献的检索维度）。

与 pagelabel 同构的来源体系（按成本从低到高）：
1. regex — OCR 文本正则候选（民国N年[月[日]] / 光緒N年 / 宣統N年 / 公元年月日 /
   汉字逐位年），era.py 换算成 ISO 日期，confidence=pending 待确认
2. llm   — LLM 补漏（正则无命中页批量抽取；单次信息抽取，非 agent）
3. manual — 手动录入（默认 confirmed）

按需标注：不要求一次标完；confirmed 记录永不被 scan 覆盖。
**范围语义（v0.3.6）**：一页取页内最早~最晚时间（date_start~date_end，
精度随原文 "1936" / "1936-03" / "1936-03-18"）；只有单个时间时 start=end。
--year 过滤按区间相交（页面区间与查询区间有交集即命中）。
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import date
import hashlib
import json
import re
from pathlib import Path

from .db import LIB_DB_NAME
from .edition_scope import legacy_connection as connect
from .era import TIME_EXPRESSION, calendar_kind, era_to_date
from .library_lock import library_lock
from .maintenance_gate import access


def _match_times(text: str) -> list[tuple[str, str]]:
    """返回可解析的 (ISO 日期, 原文时间串)，按日期排序，同年保留出现顺序。"""
    hits: list[tuple[str, str]] = []
    for match in TIME_EXPRESSION.finditer(text):
        label = match.group()
        parsed = era_to_date(label)
        if parsed is not None:
            hits.append((parsed[0], label))
    hits.sort(key=lambda h: h[0])   # ISO 字典序 = 时间序
    return hits


def _calendar_info(row: dict) -> dict:
    """Expose the source calendar also for old records, without rewriting them."""
    parts = (row.get("time_label") or "").split("~", 1)
    kinds = [calendar_kind(label) for label in parts]
    row["calendar"] = kinds[0] if kinds[0] == kinds[-1] else "mixed"
    if row.get("source") in {"regex", "llm"} and row.get("confidence") == "pending":
        for key, kind, label in (("date_start", kinds[0], parts[0]),
                                 ("date_end", kinds[-1], parts[-1])):
            if row.get(key) and kind != "gregorian" and (kind == "lunar" or TIME_EXPRESSION.search(label)):
                row[key] = row[key][:4]
    return row


CALENDAR_NAMES = {
    "gregorian": "公历", "lunar": "阴历", "unspecified": "历法未明", "mixed": "起止历法不同",
}


def set_time(library: str | Path, doc_id: int, scan_page_no: int, year: int,
             label: str | None = None, *,
             date_start: str | None = None, date_end: str | None = None,
             source: str = "manual", confidence: str = "confirmed") -> dict:
    """写入/覆盖一条页面时间（manual 默认 confirmed）。

    year = 起始公元年（过滤用）；date_start/date_end 为可选 ISO 显示字段
    （"1936" / "1936-03" / "1936-03-18"）；date_end 缺省 = 单点时间。
    """
    if source == "llm":
        return {"set": False, "reason": "模型补漏须通过请求批次和页面版本校验。"}
    if not (1800 <= year <= 2100):
        return {"set": False, "reason": f"年份 {year} 超出合理范围（1800-2100）"}
    year_end = None
    if date_end:
        try:
            y_end = int(date_end[:4])
            if y_end != year:
                year_end = y_end
        except (ValueError, TypeError):
            year_end = None
    if date_start is None:
        date_start = str(year)
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        with conn:
            conn.execute(
                """INSERT INTO page_times
                     (document_id, scan_page_no, year_int, year_end_int,
                      date_start, date_end, time_label, source, confidence)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT DO UPDATE SET
                     year_int=excluded.year_int, year_end_int=excluded.year_end_int,
                     date_start=excluded.date_start, date_end=excluded.date_end,
                     time_label=COALESCE(excluded.time_label, page_times.time_label),
                     source=excluded.source, confidence=excluded.confidence,
                     updated_at=datetime('now','localtime')""",
                (doc_id, scan_page_no, year, year_end,
                 date_start, date_end, label, source, confidence),
            )
        return {"set": True, "doc_id": doc_id, "scan_page_no": scan_page_no,
                "year_int": year, "year_end_int": year_end,
                "date_start": date_start, "date_end": date_end,
                "time_label": label, "source": source, "confidence": confidence}
    finally:
        conn.close()


def get_times(library: str | Path, doc_id: int) -> list[dict]:
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        rows = conn.execute(
            """SELECT * FROM sl_current_page_times WHERE document_id=?
               ORDER BY scan_page_no""", (doc_id,)
        ).fetchall()
        return [_calendar_info(dict(r)) for r in rows]
    finally:
        conn.close()


def lookup_time(library: str | Path, doc_id: int, scan_page_no: int) -> dict | None:
    """取某页的时间标注（优先 confirmed 记录）。"""
    times = get_times(library, doc_id)
    for t in times:
        if t["scan_page_no"] == scan_page_no and t["confidence"] == "confirmed":
            return t
    for t in times:
        if t["scan_page_no"] == scan_page_no:
            return t
    return None


def confirm_time(library: str | Path, doc_id: int, scan_page_no: int,
                 year: int | None = None, label: str | None = None) -> dict:
    """把候选确认下来（可顺带修正年份）。"""
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        row = conn.execute(
            "SELECT * FROM sl_current_page_times WHERE document_id=? AND scan_page_no=?",
            (doc_id, scan_page_no),
        ).fetchone()
        if row is None:
            if year is None:
                return {"confirmed": False,
                        "reason": f"doc {doc_id} 第 {scan_page_no} 页无候选，请用 set 录入"}
            conn.close()
            return set_time(library, doc_id, scan_page_no, year, label)
        final_year = year if year is not None else row["year_int"]
        final_label = label or row["time_label"]
        with conn:
            conn.execute(
                """UPDATE page_times SET year_int=?, time_label=?, confidence='confirmed',
                       updated_at=datetime('now','localtime')
                   WHERE id IN (SELECT id FROM sl_current_page_times WHERE document_id=? AND scan_page_no=?)""",
                (final_year, final_label, doc_id, scan_page_no),
            )
        return {"confirmed": True, "doc_id": doc_id,
                "scan_page_no": scan_page_no, "year_int": final_year,
                "time_label": final_label}
    finally:
        conn.close()


def scan_times(library: str | Path, doc_id: int) -> dict:
    """正则扫描：遍历该文献页面 OCR 文本，抽取时间候选并落库（pending）。

    范围语义（v0.3.6）：一页取页内最早~最晚时间——date_start/date_end（ISO，
    精度随原文）+ year_int/year_end_int（起止公元年，过滤用）。
    已 confirmed 的记录不动；同页旧 pending 候选被新候选覆盖。
    返回 {"filled": n, "kept_confirmed": m, "candidates": [...]}。
    """
    with library_lock(library), closing(connect(Path(library) / LIB_DB_NAME)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        pages = conn.execute(
            "SELECT page_no, ocr_text FROM sl_current_pages WHERE document_id=? ORDER BY page_no",
            (doc_id,),
        ).fetchall()
        existing = {
            r["scan_page_no"]: dict(r) for r in conn.execute(
                "SELECT * FROM sl_current_page_times WHERE document_id=?", (doc_id,)
            ).fetchall()
        }
        result = {"filled": 0, "kept_confirmed": 0, "candidates": []}
        for page in pages:
            pno = page["page_no"]
            ex = existing.get(pno)
            if ex and ex["confidence"] == "confirmed":
                result["kept_confirmed"] += 1
                continue
            hits = _match_times(page["ocr_text"] or "")
            if not hits:
                continue
            date_start, date_end = hits[0][0], hits[-1][0]
            year = int(date_start[:4])
            year_end = int(date_end[:4])
            year_end = year_end if year_end != year else None
            # 原文时间串：单点取首个；范围取「首~尾」
            label = (hits[0][1] if hits[0] == hits[-1]
                     else f"{hits[0][1]}~{hits[-1][1]}")
            conn.execute(
                """INSERT INTO page_times
                     (document_id, scan_page_no, year_int, year_end_int,
                      date_start, date_end, time_label, source, confidence)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'regex', 'pending')
                   ON CONFLICT DO UPDATE SET
                     year_int=excluded.year_int, year_end_int=excluded.year_end_int,
                     date_start=excluded.date_start, date_end=excluded.date_end,
                     time_label=excluded.time_label, source='regex',
                     updated_at=datetime('now','localtime')
                   WHERE page_times.confidence != 'confirmed'""",
                (doc_id, pno, year, year_end, date_start, date_end, label),
            )
            result["filled"] += 1
            result["candidates"].append(_calendar_info(
                {"scan_page_no": pno, "year_int": year,
                 "year_end_int": year_end,
                 "date_start": date_start, "date_end": date_end,
                 "time_label": label}))
        return result


# ---------- LLM 补漏（单次信息抽取，与 ai-search 出词同构，非 agent） ----------

LLM_BATCH = 10       # 每批页数
LLM_SNIPPET = 300    # 每页截取字符数

_LLM_SYSTEM = (
    "你是史料编年专家。给定若干页的 OCR 文本片段，判断每页内容覆盖的时间范围。"
    '输出 JSON：{"pages": [{"page_no": 页码, "date_start": "起始日期", '
    '"date_end": "结束日期", "label": "原文纪年"}]}。'
    "日期格式 ISO：只有年写 \"1936\"，到月写 \"1936-03\"，到日写 \"1936-03-18\"。"
    "规则：时间从正文纪年推断（民国N年=1911+N、光绪N年=1874+N、宣统N年=1908+N、"
    "公元年、汉字逐位年）；一页含多个日期时 date_start=最早、date_end=最晚，"
    "只有一个时间则 date_end 与 date_start 相同或省略；"
    "没有明确公历依据的传统纪年及农历、闰月只能写年，保留原文，不猜测公历月日。"
    "只报有把握的页，拿不准的页不要输出；只输出 JSON。"
)


def _extract_json(text: str) -> dict:
    """从 LLM 输出提取首个括号平衡的 JSON 对象；失败抛 ValueError。"""
    s = text.strip()
    start = s.find("{")
    if start < 0:
        raise ValueError("输出中无 JSON 对象")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                obj = json.loads(s[start:i + 1])
                if isinstance(obj, dict):
                    return obj
                raise ValueError("顶层不是对象")
    raise ValueError("JSON 括号不平衡")


@dataclass(frozen=True)
class _Target:
    page_id: int
    page_uuid: str | None
    edition_id: int | None
    revision: str | None
    text_hash: bytes
    snippet: str


def _unmarked(conn, doc_id, numbers=None):
    """Only adopted, unmarked pages can enter the request or the write set."""
    if numbers is not None and not numbers:
        return {}
    params = [doc_id]
    scope = ""
    if numbers is not None:
        scope = " AND p.page_no IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(list(numbers)))
    rows = conn.execute(f"""
        SELECT p.* FROM sl_current_pages p
        WHERE p.document_id=? {scope} AND p.ocr_status='done'
          AND NOT EXISTS (SELECT 1 FROM sl_current_page_times pt
                          WHERE pt.document_id=p.document_id AND pt.scan_page_no=p.page_no)
        ORDER BY p.page_no""", params)
    targets = {}
    for row in rows:
        page = dict(row)
        text = page["ocr_text"] or ""
        if text.strip():
            targets[page["page_no"]] = _Target(
                page["id"], page.get("uuid"), page.get("version_id"), page.get("head_revision_id"),
                hashlib.sha256(text.encode()).digest(), text[:LLM_SNIPPET])
    return targets


def _iso(value):
    """Accept years, year-month or Gregorian dates at the declared precision."""
    if type(value) is int and 1800 <= value <= 2100:
        return str(value)
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value):
        return None
    fields = [int(part) for part in value.split("-")]
    try:
        date(*fields, *([1] * (3 - len(fields))))
    except ValueError:
        return None
    return value if 1800 <= fields[0] <= 2100 else None


def _time_candidate(item, snippet):
    start = _iso(item.get("date_start"))
    end = start if item.get("date_end") in (None, "") else _iso(item["date_end"])
    if not start or not end:
        return None
    precision = min(len(start), len(end))
    if start[:precision] > end[:precision]:
        return None
    # Keep actual source wording and never manufacture a Gregorian month or
    # day from a traditional date supplied to the model.
    source = item.get("label")
    label = source.strip() if isinstance(source, str) and len(source) <= LLM_SNIPPET else ""
    if not label or label not in snippet:
        label = ""
    matches = _match_times(snippet)
    if matches and not label:
        label = matches[0][1] if len(matches) == 1 else f"{matches[0][1]}~{matches[-1][1]}"
    if (calendar_kind(label or snippet) == "lunar"
            or item.get("calendar") in ("lunar", "lunisolar", "unspecified", "unknown")
            or any(calendar_kind(raw) != "gregorian" for _, raw in matches)):
        start, end = start[:4], end[:4]
    return start, end, label or (start if start == end else f"{start}~{end}")


def _save_times(root, conn, doc_id, batch, candidates, rejected):
    if not candidates:
        return 0
    written = 0
    with library_lock(root), conn:
        conn.execute("BEGIN IMMEDIATE")
        current = _unmarked(conn, doc_id, candidates)
        for pno, (start, end, label) in candidates.items():
            if current.get(pno) != batch[pno]:
                rejected["页面、版本或标注已改变"] += 1
                continue
            year, last = int(start[:4]), int(end[:4])
            # A fill is insert-only. A concurrent manual or pending value wins.
            conn.execute("""
                INSERT INTO page_times(document_id, scan_page_no, year_int, year_end_int,
                                       date_start, date_end, time_label, source, confidence)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'llm', 'pending')""",
                (doc_id, pno, year, last if last != year else None, start, end, label))
            written += 1
    return written


def llm_fill(library: str | Path, doc_id: int, provider,
             pages: list[dict] | None = None) -> dict:
    """Fill only the frozen page set. A supplied page list can narrow it, never add text.

    Network calls hold no write lock or SQLite transaction. A malformed JSON
    batch gets one corrective request. Rejections contain only fixed reason counts.
    """
    root = Path(library)
    db = root / LIB_DB_NAME
    numbers = None if pages is None else {
        page["page_no"] for page in pages
        if isinstance(page, dict) and type(page.get("page_no")) is int and page["page_no"] > 0
    }
    result = {"filled": 0, "batches": 0, "skipped": 0}
    rejected = Counter()
    with access(root), closing(connect(db)) as conn:
        targets = _unmarked(conn, doc_id, numbers)
        ids = list(targets)
        for pos in range(0, len(ids), LLM_BATCH):
            batch = {n: targets[n] for n in ids[pos:pos + LLM_BATCH]}
            for attempt in range(2):
                current = _unmarked(conn, doc_id, batch)
                rejected["页面、版本或标注已改变"] += sum(current.get(n) != t for n, t in batch.items())
                batch = {n: t for n, t in batch.items() if current.get(n) == t}
                if not batch:
                    break
                if not attempt:
                    result["batches"] += 1
                payload = [{"page_no": n, "text": page.snippet} for n, page in batch.items()]
                messages = [{"role": "system", "content": _LLM_SYSTEM},
                            {"role": "user", "content": json.dumps({"pages": payload}, ensure_ascii=False)}]
                if attempt:
                    messages.append({"role": "user", "content": "上次输出不是合法 JSON，只输出合法的 pages 数组对象。"})
                reply = provider.chat(messages, json_mode=True)
                try:
                    items = _extract_json(reply).get("pages") if isinstance(reply, str) else None
                except (ValueError, RecursionError):
                    items = None
                if isinstance(items, list):
                    break
            else:
                result["skipped"] += len(batch)
                continue
            if not batch:
                continue
            counts = Counter(item["page_no"] for item in items
                             if isinstance(item, dict) and type(item.get("page_no")) is int)
            candidates = {}
            for item in items:
                pno = item.get("page_no") if isinstance(item, dict) else None
                if type(pno) is not int or pno not in batch:
                    rejected["无效或非本批页码"] += 1
                elif counts[pno] > 1:
                    rejected["重复页码"] += 1
                elif candidate := _time_candidate(item, batch[pno].snippet):
                    candidates[pno] = candidate
                else:
                    rejected["日期或范围无效"] += 1
            result["filled"] += _save_times(root, conn, doc_id, batch, candidates, rejected)
    if rejected:
        result["rejected"] = dict(+rejected)
    return result


# ---------- CSV 批量（表格软件编辑通道） ----------

def export_times_csv(library: str | Path, doc_id: int,
                     path: str | Path | None = None) -> str:
    """导出页面时间为 CSV（供表格软件批量编辑），返回路径。"""
    import csv
    times = get_times(library, doc_id)
    out = Path(path) if path else (
        Path(library) / "export" / f"pagetimes_d{doc_id}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["scan_page_no", "year_int", "year_end_int",
                    "date_start", "date_end", "time_label", "source", "confidence", "calendar"])
        for t in times:
            w.writerow([t["scan_page_no"], t["year_int"] or "",
                        t["year_end_int"] or "", t["date_start"] or "",
                        t["date_end"] or "", t["time_label"] or "",
                        t["source"], t["confidence"], t["calendar"]])
    return str(out)


def import_times_csv(library: str | Path, doc_id: int,
                     path: str | Path) -> dict:
    """从 CSV 批量导入页面时间（upsert；表格软件批量编辑后的回灌通道）。"""
    import csv
    n = 0
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            scan_no = int(row["scan_page_no"])
            year_s = (row.get("year_int") or "").strip()
            if not year_s:
                continue
            set_time(library, doc_id, scan_no, int(year_s),
                     (row.get("time_label") or "").strip() or None,
                     date_start=(row.get("date_start") or "").strip() or None,
                     date_end=(row.get("date_end") or "").strip() or None,
                     source="csv",
                     confidence=(row.get("confidence") or "confirmed").strip())
            n += 1
    return {"imported": n}
