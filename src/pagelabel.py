"""页码映射：物理扫描页序 ↔ 原书标注页码。

三级来源（按成本从低到高）：
1. textlayer — PDF 原生文本层内嵌页码（零人工）
2. regex    — OCR 文本正则候选（第X页 / - 123 - / p.45 / 頁），confidence=pending 待确认
3. manual   — 手动录入（默认 confirmed）

按需标注：不要求一次标完；confirmed 记录永不被 scan 覆盖。
"""
from __future__ import annotations

import re
from pathlib import Path

from .db import LIB_DB_NAME
from .edition_scope import legacy_connection as connect
from .ocr.pdf import extract_textlayer

# 页码模式（从保守到宽松；候选仅作提示，人确认后才算数）
PAGE_PATTERNS = [
    re.compile(r"第\s*([0-9０-９一二三四五六七八九十百]+)\s*[頁页]"),
    re.compile(r"[-—–]\s*(\d{1,4})\s*[-—–]"),
    re.compile(r"\bp\.?\s*(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"^(\d{1,4})\s*$", re.MULTILINE),  # 独占一行的纯数字
]


def _match_label(text: str) -> str | None:
    """返回文本中第一个页码候选（捕获组：纯页码部分），无则 None。

    取 group(1) 而非整段匹配：「第1页」「- 123 -」「p.45」统一得到「1」「123」「45」，
    避免引用串出现「第 第1页 页」这类冗余。
    """
    if not text:
        return None
    for pat in PAGE_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(1).strip()
    return None


def set_label(library: str | Path, doc_id: int, scan_page_no: int,
              book_page_label: str, *, volume: str | None = None,
              issue: str | None = None, source: str = "manual",
              confidence: str = "confirmed") -> dict:
    """写入/覆盖一条页码映射（manual 默认 confirmed）。"""
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        with conn:
            conn.execute(
                """INSERT INTO page_labels
                     (document_id, scan_page_no, book_page_label, volume, issue, source, confidence)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT DO UPDATE SET
                     book_page_label=excluded.book_page_label,
                     volume=COALESCE(excluded.volume, page_labels.volume),
                     issue=COALESCE(excluded.issue, page_labels.issue),
                     source=excluded.source, confidence=excluded.confidence,
                     updated_at=datetime('now','localtime')""",
                (doc_id, scan_page_no, book_page_label, volume, issue, source, confidence),
            )
        return {"doc_id": doc_id, "scan_page_no": scan_page_no,
                "book_page_label": book_page_label, "source": source,
                "confidence": confidence}
    finally:
        conn.close()


def get_labels(library: str | Path, doc_id: int) -> list[dict]:
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        rows = conn.execute(
            """SELECT * FROM sl_current_page_labels WHERE document_id=?
               ORDER BY scan_page_no""", (doc_id,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def lookup_label(library: str | Path, doc_id: int, scan_page_no: int) -> str | None:
    """取某扫描页的原书页码（优先 confirmed 记录）。"""
    labels = get_labels(library, doc_id)
    for lb in labels:
        if lb["scan_page_no"] == scan_page_no and lb["confidence"] == "confirmed":
            return lb["book_page_label"]
    for lb in labels:
        if lb["scan_page_no"] == scan_page_no:
            return lb["book_page_label"]
    return None


def confirm_label(library: str | Path, doc_id: int, scan_page_no: int,
                  book_page_label: str | None = None) -> dict:
    """把候选确认下来（可顺带修正标签）。"""
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        row = conn.execute(
            "SELECT * FROM sl_current_page_labels WHERE document_id=? AND scan_page_no=?",
            (doc_id, scan_page_no),
        ).fetchone()
        if row is None:
            if book_page_label is None:
                return {"confirmed": False,
                        "reason": f"doc {doc_id} 第 {scan_page_no} 页无候选，请用 set 录入"}
            conn.close()
            return set_label(library, doc_id, scan_page_no, book_page_label,
                             source="manual", confidence="confirmed")
        label = book_page_label or row["book_page_label"]
        with conn:
            conn.execute(
                """UPDATE page_labels SET book_page_label=?, confidence='confirmed',
                       source=CASE WHEN source='manual' THEN 'manual' ELSE source END,
                       updated_at=datetime('now','localtime')
                   WHERE id IN (SELECT id FROM sl_current_page_labels WHERE document_id=? AND scan_page_no=?)""",
                (label, doc_id, scan_page_no),
            )
        return {"confirmed": True, "doc_id": doc_id,
                "scan_page_no": scan_page_no, "book_page_label": label}
    finally:
        conn.close()


def scan_candidates(library: str | Path, doc_id: int) -> dict:
    """三级来源扫描：文本层 + OCR 正则，产出候选并落库（pending）。

    已 confirmed 的记录不动；同页旧 pending 候选被新候选覆盖。
    返回 {"textlayer": n1, "regex": n2, "kept_confirmed": n3, "candidates": [...]}。
    """
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        # 文本层来源：找到该史料第一个 PDF 的原生文本层
        page_texts: dict[int, str] = {}
        pdf_row = conn.execute(
            """SELECT * FROM files WHERE document_id=? AND file_ext='.pdf'
               ORDER BY id LIMIT 1""", (doc_id,)
        ).fetchone()
        if pdf_row is not None:
            try:
                texts = extract_textlayer(library / pdf_row["file_path"])
                page_texts = {i + 1: t for i, t in enumerate(texts)}
            except Exception:
                page_texts = {}

        pages = conn.execute(
            "SELECT page_no, ocr_text FROM sl_current_pages WHERE document_id=? ORDER BY page_no",
            (doc_id,),
        ).fetchall()
        existing = {
            r["scan_page_no"]: dict(r) for r in conn.execute(
                "SELECT * FROM sl_current_page_labels WHERE document_id=?", (doc_id,)
            ).fetchall()
        }

        result = {"textlayer": 0, "regex": 0, "kept_confirmed": 0, "candidates": []}
        for page in pages:
            pno = page["page_no"]
            ex = existing.get(pno)
            if ex and ex["confidence"] == "confirmed":
                result["kept_confirmed"] += 1
                continue
            label, source = None, None
            tl = _match_label(page_texts.get(pno, ""))
            rx = _match_label(page["ocr_text"] or "")
            if tl:
                label, source = tl, "textlayer"
            elif rx:
                label, source = rx, "regex"
            if label is None:
                continue
            with conn:
                conn.execute(
                    """INSERT INTO page_labels
                         (document_id, scan_page_no, book_page_label, source, confidence)
                       VALUES (?, ?, ?, ?, 'pending')
                       ON CONFLICT DO UPDATE SET
                         book_page_label=excluded.book_page_label,
                         source=excluded.source,
                         updated_at=datetime('now','localtime')""",
                    (doc_id, pno, label, source),
                )
            result[source] += 1
            result["candidates"].append(
                {"scan_page_no": pno, "book_page_label": label, "source": source})
        return result
    finally:
        conn.close()


# ---------- 批量操作（借鉴书签软件工作流：锚点+偏移，而非逐页确认） ----------

def anchor_fill(library: str | Path, doc_id: int, scan_page: int,
                book_page: int) -> dict:
    """锚点式批量映射：声明「扫描第 N 页 = 原书第 M 页」，
    按偏移量 M-N 一次性生成全部扫描页的页码标签（confirmed，source='anchor'）。

    典型场景：第 3 张扫描页是原书第 1 页 → anchor 3→1，全书自动标号。
    个别例外页（插图/扉页）事后用 set 单独修正。
    """
    offset = book_page - scan_page
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        pages = conn.execute(
            "SELECT page_no FROM sl_current_pages WHERE document_id=? ORDER BY page_no",
            (doc_id,),
        ).fetchall()
        if not pages:
            return {"filled": 0, "reason": f"doc {doc_id} 无页面"}
        n = 0
        with conn:
            for p in pages:
                num = p["page_no"] + offset
                label = str(num) if num > 0 else f"front-{p['page_no']}"  # 正文前页（扉页/目录）
                conn.execute(
                    """INSERT INTO page_labels
                         (document_id, scan_page_no, book_page_label, source, confidence)
                       VALUES (?, ?, ?, 'anchor', 'confirmed')
                       ON CONFLICT DO UPDATE SET
                         book_page_label=excluded.book_page_label,
                         source='anchor', confidence='confirmed',
                         updated_at=datetime('now','localtime')""",
                    (doc_id, p["page_no"], label),
                )
                n += 1
        return {"filled": n, "offset": offset}
    finally:
        conn.close()


def shift_labels(library: str | Path, doc_id: int, delta: int) -> dict:
    """整体平移：所有纯数字标签 ±delta（非数字标签跳过并报告）。"""
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        rows = conn.execute(
            "SELECT scan_page_no, book_page_label FROM sl_current_page_labels WHERE document_id=?",
            (doc_id,),
        ).fetchall()
        moved, skipped = 0, []
        with conn:
            for r in rows:
                label = (r["book_page_label"] or "").strip()
                if label.isdigit():
                    conn.execute(
                        """UPDATE page_labels SET book_page_label=?,
                               updated_at=datetime('now','localtime')
                           WHERE document_id=? AND scan_page_no=?""",
                        (str(int(label) + delta), doc_id, r["scan_page_no"]),
                    )
                    moved += 1
                else:
                    skipped.append(label)
        return {"moved": moved, "skipped": skipped, "delta": delta}
    finally:
        conn.close()


def export_labels_csv(library: str | Path, doc_id: int,
                      path: str | Path | None = None) -> str:
    """导出页码映射为 CSV（供表格软件批量编辑），返回路径。"""
    import csv
    labels = get_labels(library, doc_id)
    out = Path(path) if path else (
        Path(library) / "export" / f"pagelabels_d{doc_id}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig：Excel 直接打开不乱码
        w = csv.writer(f)
        w.writerow(["scan_page_no", "book_page_label", "volume", "issue",
                    "source", "confidence"])
        for lb in labels:
            w.writerow([lb["scan_page_no"], lb["book_page_label"] or "",
                        lb["volume"] or "", lb["issue"] or "",
                        lb["source"], lb["confidence"]])
    return str(out)


def import_labels_csv(library: str | Path, doc_id: int,
                      path: str | Path) -> dict:
    """从 CSV 批量导入页码映射（upsert；表格软件批量编辑后的回灌通道）。"""
    import csv
    n = 0
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            scan_no = int(row["scan_page_no"])
            label = (row.get("book_page_label") or "").strip()
            if not label:
                continue
            set_label(library, doc_id, scan_no, label,
                      volume=(row.get("volume") or "").strip() or None,
                      issue=(row.get("issue") or "").strip() or None,
                      source="csv",
                      confidence=(row.get("confidence") or "confirmed").strip())
            n += 1
    return {"imported": n}
