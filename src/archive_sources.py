"""Read item-level archive transcripts without indexing the catalogue or the raw volumes."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from . import catalogue_tables, item_time, reader
from .archive_records import load_records, plain_pages
from .maintenance_gate import is_reparse


COLUMNS = {
    "archive_id": "档号", "fonds": "全宗目录", "schema_ver": "规范", "title": "题名",
    "extent": "文献量", "date": "时间(统一8位)", "date_raw": "时间(原记)", "date_tc": "时间待核",
    "sender": "发文方/责任方", "recipient": "收文方", "autofill": "自动补全",
    "status": "摘抄状态", "notes": "整件备注与提要", "sources": "来源文件及页码",
}
EXTRA = {"序号": "原表序号", "正文字数": "原表正文字数", "缺字数": "缺字数",
         "待核/校勘": "待核/校勘", "多来源/补录": "多来源/补录"}
NUMBERS = {"文献量", "原表序号", "原表正文字数", "缺字数"}
TEXT_TABLES = {".xlsx", ".csv", ".tsv"}
SOURCE = re.compile(r"^<!--[ \t]*source:[ \t]*(.+?)#p([1-9]\d*)[ \t]*-->[ \t]*$", re.M)
SECTION = re.compile(r"^## (正文|补录)片段（来源：(.+?)）[ \t]*$", re.M)
RULE = re.compile(r"^---[ \t]*$", re.M)
MAX_BYTES = 32 << 20


@dataclass(frozen=True)
class Page:
    text: str
    label: str = ""
    inferred: bool = False
    difference: bool = False


@dataclass
class Record:
    meta: dict[str, str]
    custom: dict[str, str]
    date: str
    pages: list[Page]
    issues: list[str]


def read_bytes(path):
    if not path.is_file() or is_reparse(path) or is_reparse(path.parent):
        raise ValueError("档案来源须为普通文件，不能使用链接。")
    # Avoid allocating the full size limit for every tiny catalogue record.
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise ValueError("单件或单份合抄稿超过 32 MiB，请拆分。")
    with path.open("rb") as stream:
        raw = stream.read(size + 1)
    if len(raw) != size:
        raise ValueError("文件大小在读取时发生变化，请重新预检。")
    return raw, hashlib.sha256(raw).hexdigest()


def _text(raw):
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    if "\0" in text:
        raise ValueError("来源含空字符，请核对 UTF-8 编码。")
    return text


def _catalogue(path):
    records, _ = catalogue_tables.read_table(path, sheet_name="档案总编目")
    by_id = {}
    for _, line, row in records:
        key = row.get("档号")
        if not key or key in by_id:
            raise ValueError(f"目录表第 {line} 行档号缺失或重复。")
        by_id[key] = row
    if not by_id:
        raise ValueError("未找到有数据的「档案总编目」工作表。")
    return by_id


def _date(value, pending, origin):
    if pending not in ("", "否") or not value or value == "时间不明" or value.lower().startswith("tc"):
        return "", "时间待核"
    if "时间" in origin:
        return "", "题名推定时间"
    dates = []
    for part in value.split("-"):
        if not re.fullmatch(r"[0-9]{8}", part) or part[:4] == "0000":
            return "", "日期格式待核"
        year, month, day = part[:4], part[4:6], part[6:]
        dates.append(year if month + day == "0000" else
                     f"{year}-{month}" if day == "00" else f"{year}-{month}-{day}")
    try:
        parsed = item_time.parse_item_time("至".join(dates))
    except ValueError as exc:
        return "", "日期区间倒置" if "倒置" in str(exc) else "日期格式待核"
    return parsed.raw_text, ""


def _references(value):
    result = []
    for part in value.split("；"):
        m = re.fullmatch(r"(.+?) \(P([1-9]\d*)(?:-P([1-9]\d*))?\)", part.strip())
        if not m:
            continue
        start, end = int(m[2]), int(m[3] or m[2])
        if start > end or len(result) + end - start >= 10000:
            raise ValueError("抄录来源页范围倒置或超过一万页。")
        result.extend((m[1], n) for n in range(start, end + 1))
    return list(dict.fromkeys(result))


def _compact(text):
    return re.sub(r"\s+", "", text.replace(r"\*", "*"))


def _infer_page(text, refs, following, lookup):
    if len(refs) == 1:
        return refs[0]
    if not refs:
        return None
    needle = _compact(text)
    hits = [ref for ref in refs if needle in lookup(ref)]
    if len(hits) == 1:
        return hits[0]
    # If a short phrase repeats, only disambiguate with a consecutive explicit marker.
    if following:
        previous = (following[0], following[1] - 1)
        if previous in hits:
            return previous
        if not hits and previous in refs and len(needle) >= 24 and needle[:24] in lookup(previous):
            return previous
    return None


def _transcript(body, sources, lookup, issues):
    refs = _references(sources)
    sections = list(SECTION.finditer(body))
    if sections and body[:sections[0].start()].strip():
        raise ValueError("正文片段之前有未分配的文字。")
    pages = []
    for index, section in enumerate(sections or [None]):
        part = body
        candidates = refs
        if section:
            end = sections[index + 1].start() if index + 1 < len(sections) else len(body)
            part = body[section.end():end].strip()
            if index + 1 < len(sections):
                part = re.sub(r"(?m)^---\s*\Z", "", part)
            candidates = _references(section[2])
            if refs and not set(candidates).issubset(refs):
                raise ValueError("片段来源超出本件著录范围。")
        markers = list(SOURCE.finditer(part))
        start, current = 0, None
        for marker in [*markers, None]:
            following = (marker[1], int(marker[2])) if marker else None
            if following and candidates and following not in candidates:
                raise ValueError("正文页标记与来源页范围不一致。")
            text = part[start:marker.start() if marker else len(part)].strip()
            if text:
                if "<!-- source:" in text:
                    raise ValueError("无法解析正文来源标记。")
                ref = current or _infer_page(text, candidates, following, lookup)
                if not ref and sources and "摘抄页待核" not in issues:
                    issues.append("摘抄页待核")
                label = f"抄本 {ref[0]} P{ref[1]}" if ref else ""
                reference = lookup(ref) if ref else ""
                difference = bool(reference and _compact(text) not in reference)
                pages.append(Page(text, label, not current and len(candidates) > 1, difference))
            if marker:
                start, current = marker.end(), following
    return pages


def _plain_pages(body):
    return [Page(text, label) for text, label in plain_pages(body)]


def _structured(text, row, archive, lookup, *, inline=False):
    head, body = catalogue_tables.front_matter(text, required=True)
    values = {k: head.get(k, "").strip() for k in COLUMNS}
    code = values["archive_id"]
    parts = code.split("-")
    if len(parts) != 4 or not all(parts) or values["fonds"] != "-".join(parts[:2]):
        raise ValueError("档号须分全宗、目录、案卷、件号四段，且与全宗目录一致。")
    if row is not None:
        diff = [col for key, col in COLUMNS.items() if col in row and values[key] != row[col]]
        if diff:
            raise ValueError("总目与逐件稿不一致：" + "、".join(diff))
    issues = []
    if not values["title"]:
        issues.append("题名缺失")
    if not values["extent"]:
        issues.append("文献量缺失")
    date, warning = _date(values["date"], values["date_tc"], values["autofill"])
    if warning:
        issues.append(warning)
    meta = {"title": values["title"] or f"（无题名）{code}", "doc_type": "档案",
            "identifier": code, "source_collection": parts[0], "source_archive": archive,
            "author": values["sender"], "date_display": values["date_raw"] or date}
    custom = {"目录": parts[1], "案卷": parts[2], "件号": parts[3], "全宗目录": values["fonds"],
              "收文者": values["recipient"], "文献量": values["extent"], "摘抄状态": values["status"],
              "规范日期": values["date"], "原记日期": values["date_raw"], "时间待核": values["date_tc"],
              "自动补全": values["autofill"], "整件备注与提要": values["notes"],
              "来源文件及页码": values["sources"], "著录规范": values["schema_ver"]}
    if row:
        custom.update({name: row.get(col, "") for col, name in EXTRA.items()})
    if not inline:
        body = body.strip()
    if not inline and body.startswith("# " + code + " "):
        before, *after = RULE.split(body, maxsplit=1)
        if "- **摘抄状态**" not in before:
            raise ValueError("无法确认生成题录与正文的分界。")
        if any(line.strip() and not re.fullmatch(r"- \*\*[^*]+\*\*[：:].*", line)
               for line in before.splitlines()[1:]):
            raise ValueError("题录区混有其他文字，请在正文前单独一行写 ---。")
        body = after[0].strip() if after else ""
    if body and values["status"] in {"仅编目", "未摘抄", "内容未摘抄", "数据未摘抄"}:
        if inline or body.strip("* \n") != "时间不明":
            raise ValueError("未摘抄状态下仍有文字，请先核对。")
        custom["非正文残行"] = body
        issues.append("排除时间说明")
        body = ""
    pages = _plain_pages(body) if inline and body else _transcript(body, values["sources"], lookup, issues)
    if not pages and ("部分摘抄" in values["status"] or
                      (row and row.get("正文字数") not in (None, "", "0") and "非正文残行" not in custom)):
        raise ValueError("声明有摘抄但未找到正文。")
    if pages and row and row.get("正文字数") == "0":
        raise ValueError("正文字数为零但逐件稿含正文。")
    differences = [p.label for p in pages if p.difference]
    if differences:
        issues.append("合抄文字有异")
        custom["需对照抄本页"] = "；".join(differences)
    if issues:
        custom["入库复核"] = "、".join(issues)
    return Record({k: v for k, v in meta.items() if v}, {k: v for k, v in custom.items() if v},
                  date, pages, issues)


class Sources:
    def __init__(self, source, *, text_only, archive):
        self.text_only = text_only
        self.archive = archive
        self.table = None
        self.volumes = {}
        self.evidence = {}
        self.extracted = {}
        self.blank_rows = 0
        self.inline = isinstance(source, list)
        if self.inline and not text_only:
            self._entries(source)
            return
        path = None if self.inline else Path(source)
        if text_only and (self.inline or path.suffix.lower() == ".jsonl" and path.is_file()):
            if path:
                if (any(is_reparse(p) for p in (path, *path.absolute().parents))
                        or path.stat().st_size > catalogue_tables.MAX_BYTES):
                    raise ValueError("请选择不超过 64 MiB 的普通 JSONL 文件。")
                with path.open("rb") as stream:
                    self.evidence[path] = hashlib.file_digest(stream, "sha256").hexdigest()
            for code, title, uid, raw, origin in load_records(source if self.inline else path):
                self.extracted[Path(code + ".txt")] = (raw, title, uid, origin)
            self.files = sorted(self.extracted)
            return
        if text_only and path.is_file() and path.suffix.lower() in TEXT_TABLES:
            self._supplements(path)
            return
        if not path.is_dir() or is_reparse(path):
            raise ValueError("请指定普通来源目录，或用于补录正文的表格。")
        if not text_only and (path / "archives").is_dir():
            catalogue = path / "catalog.xlsx"
            if catalogue.exists():
                if is_reparse(catalogue) or catalogue.stat().st_size > catalogue_tables.MAX_BYTES:
                    raise ValueError("请选择不超过 64 MiB 的普通目录表。")
                with catalogue.open("rb") as stream:
                    self.evidence[catalogue] = hashlib.file_digest(stream, "sha256").hexdigest()
                self.table = _catalogue(catalogue)
            volumes = path / "raw_by_pdf"
            if volumes.is_dir() and not is_reparse(volumes):
                self.volumes = {f.stem + ".pdf": f for f in volumes.glob("*.md")}
            path = path / "archives"
            if is_reparse(path):
                raise ValueError("逐件稿目录不能是链接。")
        extensions = {".md", ".txt"} if text_only else {".md"}
        self.files = sorted(f for f in path.iterdir() if f.suffix.lower() in extensions
                            and not f.name.startswith(("~$", "._")))
        if not self.files:
            raise ValueError("目录内没有可处理的逐件文件。")
        self._cached = lru_cache(maxsize=3)(self._volume)

    def _entries(self, records):
        """Represent inline entries as deterministic Markdown, including the stable identifier."""
        if not 1 <= len(records) <= catalogue_tables.MAX_ROWS:
            raise ValueError("逐件档案应为 1 至 50000 条。")
        total = 0
        keys = (COLUMNS.keys() - {"archive_id", "fonds"}) | {"identifier", "text", "pages"}
        for i, entry in enumerate(records, 1):
            if not isinstance(entry, dict) or entry.keys() - keys:
                raise ValueError(f"第 {i} 件档案格式不符或含未知字段。")
            meta = {k: v for k, v in entry.items() if k not in ("text", "pages")}
            code = meta.pop("identifier", "")
            if (not isinstance(code, str) or not re.fullmatch(r"[\w.]+(?:-[\w.]+){3}", code)
                    or len(code) > 500 or not all(isinstance(v, str) and "\0" not in v for v in meta.values())
                    or not meta.get("title", "").strip()):
                raise ValueError(f"第 {i} 件请填写四段档号、题名和文本著录值。")
            filename = Path(code + ".md")
            if filename in self.extracted:
                raise ValueError(f"第 {i} 件档号重复。")
            meta.update(archive_id=code, fonds="-".join(code.split("-")[:2]))
            raw = b""
            if "text" in entry or "pages" in entry:
                record = {k: v for k, v in entry.items() if k in ("identifier", "text", "pages")}
                raw = load_records([record], first_index=i)[0][3]
            meta.setdefault("status", "已录入" if raw else "仅编目")
            header = json.dumps(meta, sort_keys=True, ensure_ascii=False)
            raw = f"---\n{header}\n---\n".encode() + raw
            total += len(raw)
            if len(raw) > MAX_BYTES or total > catalogue_tables.MAX_BYTES:
                raise ValueError("逐件档案单件超过 32 MiB 或合计超过 64 MiB。")
            self.extracted[filename] = (raw, "", "", f"records 第 {i} 项")
        self.files = sorted(self.extracted)

    def _supplements(self, path):
        if is_reparse(path) or path.stat().st_size > catalogue_tables.MAX_BYTES:
            raise ValueError("请选择不超过 64 MiB 的普通补录表。")
        with path.open("rb") as stream:
            self.evidence[path] = hashlib.file_digest(stream, "sha256").hexdigest()
        seen = set()
        total = 0
        rows = catalogue_tables._rows(path, required_header={"档号", "正文"})
        for n, (sheet, line, row) in enumerate(rows, 1):
            if n > catalogue_tables.MAX_ROWS:
                raise ValueError("补录表最多五万行，请分批导入。")
            if "档号" not in row or "正文" not in row:
                raise ValueError(f"{sheet} 需要「档号」和「正文」列。")
            code = catalogue_tables._clean(row["档号"])
            if not code or re.search(r'[/\\:*?"<>|\x00-\x1f]', code) or code in seen:
                raise ValueError(f"{sheet} 第 {line} 行档号缺失、重复或含路径字符。")
            seen.add(code)
            body = row["正文"]
            if body is None or isinstance(body, str) and not body.strip():
                self.blank_rows += 1
                continue
            if not isinstance(body, str):
                raise ValueError(f"{sheet} 第 {line} 行正文须为文本。")
            raw = body.encode("utf8")
            total += len(raw)
            if len(raw) > MAX_BYTES or total > catalogue_tables.MAX_BYTES:
                raise ValueError("补录表正文合计超过 64 MiB 或单件超过 32 MiB，请拆分。")
            filename = Path(code + ".txt")
            if filename in self.extracted:
                raise ValueError(f"{sheet} 第 {line} 行档号与其他文件名冲突。")
            self.extracted[filename] = (raw, catalogue_tables._clean(row.get("题名")),
                                        catalogue_tables._clean(row.get("文献 UUID")),
                                        f"{path.name} / {sheet} 第 {line} 行")
        self.files = sorted(self.extracted)
        if not self.files and not self.blank_rows:
            raise ValueError("补录表没有档案记录。")

    def read(self, path):
        if not self.extracted:
            return read_bytes(path)
        raw = self.extracted[path][0]
        return raw, hashlib.sha256(raw).hexdigest()

    def origin(self, path):
        return self.extracted[path][3] if self.extracted else path.name

    def _volume(self, filename):
        path = self.volumes.get(filename)
        if not path:
            return {}
        raw, digest = read_bytes(path)
        if self.evidence.setdefault(path, digest) != digest:
            raise ValueError("合抄稿在处理期间发生变化。")
        text = _text(raw)
        parts = SOURCE.split(text)
        pages = {}
        for name, number, page in zip(parts[1::3], parts[2::3], parts[3::3]):
            if name != filename or int(number) in pages:
                raise ValueError("合抄稿文件名或分页标记有冲突。")
            pages[int(number)] = _compact(page)
        return pages

    def _lookup(self, ref):
        return self._cached(ref[0]).get(ref[1], "")

    def verify_evidence(self):
        for path, digest in self.evidence.items():
            if is_reparse(path) or is_reparse(path.parent):
                raise ValueError("题录或合抄稿路径已变化。")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("题录或合抄稿已变化，请重新预检。")

    def parse(self, path, raw):
        text = _text(raw)
        if self.text_only:
            code = path.stem
            if text.lstrip().startswith("---\n") and re.match(r"---\n[\w.-]+:\s*", text.lstrip()):
                raise ValueError("纯正文补录不接受 YAML 题录头，逐件稿请用 archives。")
            if "<!-- source:" in text:
                raise ValueError("纯正文请用 <!-- page: 页码 --> 分页，逐件稿请用 archives。")
            record = Record({"identifier": code}, {}, "", _plain_pages(text), [])
        else:
            code = path.stem if self.inline else path.stem.split("_", 1)[0]
            if self.table is not None and code not in self.table:
                raise ValueError("总目没有此档号。")
            record = _structured(text, self.table.get(code) if self.table else None,
                                 self.archive, self._lookup, inline=self.inline)
            if record.meta["identifier"] != code:
                raise ValueError("文件名档号与题录头不符。")
        if not code.strip() or len(record.pages) > 10000:
            raise ValueError("档号为空或单件超过一万页。")
        for page in record.pages:
            reader._string(page.text, "正文", reader.MAX_PAGE_TEXT, empty=False)
            reader._string(page.label, "来源页标记", 200)
        return record
