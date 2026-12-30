"""与 Qt 控件无关的会话和演示查询；不连接 SQLite 或加载模型。"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
import json
import re

FIELDS = {"title": "题名", "author": "责任者", "publisher": "出版社",
          "pub_place": "出版地", "archive": "馆藏", "identifier": "档号"}
OPERATORS = {"contains": "包含", "not": "不包含", "eq": "等于", "prefix": "以…开头"}


@dataclass(frozen=True)
class Condition:
    field: str
    op: str
    value: str


@dataclass(frozen=True)
class Query:
    keyword: str = ""
    mode: str = "or"
    near: int = 5
    conditions: tuple[Condition, ...] = ()
    pub_from: str = ""
    pub_to: str = ""
    isbn: str = ""
    doc_type: str = ""
    tag: str = ""
    time_from: str = ""
    time_to: str = ""
    confirmed: bool = False

    def validate(self) -> None:
        if self.mode not in ("or", "and", "near") or not 1 <= self.near <= 100:
            raise ValueError("请选择检索模式，词距须为 1–100。")
        for c in self.conditions:
            if c.field not in FIELDS or c.op not in OPERATORS:
                raise ValueError("字段或操作符无效。")
            if not c.value.strip():
                raise ValueError(f"请填写{FIELDS[c.field]}条件值，或移除该条件。")
        for lo, hi, label in [(self.pub_from, self.pub_to, "出版年"),
                              (self.time_from, self.time_to, "页面年代")]:
            for value in (lo, hi):
                if value and (not value.isascii() or not value.isdigit()
                              or not 1 <= int(value) <= 9999):
                    raise ValueError(f"{label}请输入 1–9999 的年份。")
            if lo and hi and int(lo) > int(hi):
                raise ValueError(f"{label}起始年不能大于结束年。")
        if self.isbn and not re.fullmatch(r"(?:\d{13}|\d{9}[\dXx])",
                                         self.isbn.replace("-", "").replace(" ", "")):
            raise ValueError("ISBN 应为 10 或 13 位，可含空格与连字符。")

    def without_advanced(self) -> Query:
        return Query(keyword=self.keyword, mode=self.mode, near=self.near)


@dataclass(frozen=True)
class Document:
    id: int
    title: str
    author: str
    publisher: str
    pub_place: str
    doc_type: str
    pub_year: int
    pages: int
    ocr_done: int
    vector_done: int
    tags: tuple[str, ...]
    body: str
    archive: str = "演示馆藏"
    identifier: str = ""
    isbn: str = ""
    confirmed: bool = True

    @property
    def ocr_complete(self) -> bool:
        return self.pages > 0 and self.ocr_done == self.pages

    @property
    def vector_complete(self) -> bool:
        return self.ocr_complete and self.vector_done == self.pages


class DemoCatalog:
    """确定性的内存资料；仅演示查询交集，不模拟真实 FTS/简繁/NEAR 语义。"""
    def __init__(self, documents: list[Document] | None = None):
        topics = ["铁路资料汇编", "地方教育调查", "银行经济记录", "报刊剪辑"]
        self.documents = documents if documents is not None else [
            Document(i, f"{topics[(i-1)%4]}（演示 {i:03d}）", f"演示编者 {(i-1)%5+1}",
                     f"演示资料社 {(i-1)%3+1}", ["上海", "南京", "北平"][(i-1)%3],
                     ["汇编", "调查", "档案", "报刊"][(i-1)%4], 1920+(i-1)%30,
                     42+(i-1)%8*12, 42+(i-1)%8*12 if i%3 else 24,
                     42+(i-1)%8*12 if i%4 == 1 else 0,
                     (["铁路", "教育", "经济", "报刊"][(i-1)%4],),
                     f"{topics[(i-1)%4]}：上海近代社会的研究资料。\n"
                     "这是完全合成的正文，用于检索、翻页与高亮交互验收。\n"
                     "演示记录不取自任何个人资料库。", identifier=f"DEMO-{i:03d}",
                     isbn=f"978000{i:07d}", confirmed=bool(i%2)) for i in range(1, 124)]
        self.by_id = {d.id: d for d in self.documents}

    def query(self, query: Query, scope: frozenset[int] | None,
              sort_key: str = "id", descending: bool = False) -> list[Document]:
        query.validate()
        out = []
        for doc in self.documents:
            if scope is not None and doc.id not in scope:
                continue
            ok = True
            for c in query.conditions:
                hay = str(getattr(doc, c.field)).casefold(); value = c.value.strip().casefold()
                ok &= {"contains": value in hay, "not": value not in hay,
                       "eq": value == hay, "prefix": hay.startswith(value)}[c.op]
            for lo, hi in [(query.pub_from, query.pub_to), (query.time_from, query.time_to)]:
                ok &= not lo or doc.pub_year >= int(lo)
                ok &= not hi or doc.pub_year <= int(hi)
            ok &= not query.doc_type or doc.doc_type == query.doc_type
            ok &= not query.tag or query.tag in doc.tags
            ok &= not query.isbn or doc.isbn == query.isbn.replace("-", "").replace(" ", "")
            ok &= not query.confirmed or doc.confirmed
            terms = query.keyword.strip().casefold().split()
            matches = [term in doc.body.casefold() for term in terms]
            ok &= not terms or (any(matches) if query.mode == "or" else all(matches))
            if ok:
                out.append(doc)
        return sorted(out, key=lambda d: (getattr(d, sort_key), d.id), reverse=descending)


class ReaderMode(str, Enum):
    CLOSED = "closed"
    PREVIEW = "preview"
    EXPANDED = "expanded"


_KEEP_SCOPE = object()


@dataclass
class Session:
    catalog: DemoCatalog
    applied: Query = field(default_factory=Query)
    scope_ids: frozenset[int] | None = None
    checked_ids: set[int] = field(default_factory=set)
    active_id: int | None = None
    reader_id: int | None = None
    reader_page: int = 1
    reader_mode: ReaderMode = ReaderMode.CLOSED
    return_mode: ReaderMode = ReaderMode.CLOSED
    page_index: int = 0
    page_size: int = 50
    sort_key: str = "id"
    descending: bool = False
    results: list[Document] = field(default_factory=list)
    query_revision: int = 0

    def __post_init__(self):
        self.results = self.catalog.query(self.applied, self.scope_ids)

    @property
    def page(self) -> list[Document]:
        start = self.page_index*self.page_size
        return self.results[start:start+self.page_size]

    def apply(self, query: Query, scope=_KEEP_SCOPE) -> int:
        candidate_scope = self.scope_ids if scope is _KEEP_SCOPE else (
            None if scope is None else frozenset(scope))
        # 先验证/取得结果；失败不改变已应用条件、范围、结果或选择。
        rows = self.catalog.query(query, candidate_scope, self.sort_key, self.descending)
        old_count = len(self.checked_ids)
        self.applied = query; self.scope_ids = candidate_scope; self.results = rows
        self.checked_ids.clear(); self.page_index = 0; self.query_revision += 1
        return old_count

    def sort(self, key: str, descending: bool):
        rows = self.catalog.query(self.applied, self.scope_ids, key, descending)
        self.sort_key = key; self.descending = descending; self.results = rows

    def scope_selected(self, query: Query) -> int:
        if not self.checked_ids:
            raise ValueError("请先勾选要圈定的文献。")
        return self.apply(query, frozenset(self.checked_ids))

    def toggle(self, doc_id: int, checked: bool):
        if doc_id not in self.catalog.by_id:
            raise ValueError("文献已不存在。")
        if checked:
            self.checked_ids.add(doc_id)
        else:
            self.checked_ids.discard(doc_id)

    def select_page(self, checked: bool):
        for doc in self.page:
            self.toggle(doc.id, checked)

    def select_all_results(self):
        self.checked_ids.update(d.id for d in self.results)

    def targets(self) -> tuple[Document, ...]:
        return tuple(self.catalog.by_id[i] for i in sorted(self.checked_ids))

    def activate(self, doc_id: int):
        self.active_id = doc_id
        if self.reader_mode == ReaderMode.PREVIEW:
            self.open_document(doc_id)

    def open_document(self, doc_id: int):
        if self.reader_id != doc_id:
            self.reader_id = doc_id; self.reader_page = 1

    def expand(self, doc_id: int):
        if self.reader_mode != ReaderMode.EXPANDED:
            self.return_mode = self.reader_mode
        self.open_document(doc_id); self.reader_mode = ReaderMode.EXPANDED

    def return_to_catalog(self):
        self.reader_mode = self.return_mode


class Preferences:
    """可注入内存模式；只存界面偏好，不保存演示库路径或查询/勾选。"""
    def __init__(self, path: Path | None = None):
        self.path = path; self.error = ""; self.data = {}
        if path and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict): raise ValueError("偏好配置应为对象")
                if type(data.get("version")) is not int or data["version"] != 1:
                    raise ValueError("缺少或不支持的界面偏好版本")
                for key in ("preview_open", "sort_descending"):
                    if key in data and type(data[key]) is not bool:
                        raise ValueError(f"界面偏好字段 {key} 应为布尔值")
                self.data = data
            except (OSError, ValueError) as exc:
                self.error = f"界面偏好读取失败，保留原文件：{exc}"

    def save(self, data: dict) -> bool:
        self.data = data
        if not self.path:
            return True
        if self.error:
            return False  # 错误文件不能由默认值覆盖。
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".partial")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(self.path)
            return True
        except OSError as exc:
            self.error = f"界面偏好保存失败：{exc}"
            return False
