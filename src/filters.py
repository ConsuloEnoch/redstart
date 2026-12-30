"""文献字段过滤（v0.4 字段检索）。

职责边界 —— 与 ``search.py::_filter_sql`` **不重叠**：

* 本模块只回答「**哪些文献**」：按 ``documents`` 的元数据字段做条件匹配，
  产出 doc_id 列表，交给 ``_filter_sql`` 现成的 ``doc_ids`` 分支消费。
* ``tag`` / ``doc_type`` / ``year`` / ``confirmed_only`` 仍由 ``_filter_sql`` 管
  （其中 year/confirmed 是页面级），本模块一概不碰。

两条路径都调 ``resolve_doc_ids``，所以字段条件的语义只有一份实现，不会漂移。

为什么不用 SQL ``LIKE`` / ``instr``：
    SQL 侧拿不到 OpenCC 归一——「申报」搜不到「申報」，与全文检索
    （``textnorm.normalize``）的简繁互通口径直接冲突。而 documents 通常只有
    几十到几百行，Python 侧全表扫完全无感。

两个「年」别混：
    ``pub_year_from/to`` = **这本书出版于哪年**（documents.pub_year，元数据）
    ``year``             = **这一页记载的是哪年的事**（page_times，页面级，在 _filter_sql）
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Iterable

from .era import era_to_year
from .textnorm import normalize

__all__ = [
    "FieldCond", "DocFilter", "FIELD_COLUMNS", "OPS",
    "resolve_doc_ids", "explain_filter", "parse_pub_year", "field_coverage",
]

# 可检索的文本字段 → documents 列名
FIELD_COLUMNS: dict[str, str] = {
    "title": "title",
    "author": "author",
    "publisher": "publisher",
    "pub_place": "pub_place",
    "archive": "source_archive",
    "identifier": "identifier",
}

# 每种操作符的语义（全部在归一后的文本上比较）
OPS = ("contains", "not", "eq", "prefix")

_OP_LABEL = {
    "contains": "包含",
    "not": "不包含",
    "eq": "等于",
    "prefix": "开头是",
}


@dataclass(frozen=True)
class FieldCond:
    """单个字段条件。

    操作符是**每条件独立**的，不是全局开关——否则表达不了
    「题名包含 X 且 责任者不包含 Y」这种常见组合。
    """

    field: str                 # FIELD_COLUMNS 的键
    value: str
    op: str = "contains"       # contains / not / eq / prefix

    def __post_init__(self) -> None:
        if self.field not in FIELD_COLUMNS:
            raise ValueError(
                f"未知字段: {self.field}（可选: {'、'.join(FIELD_COLUMNS)}）")
        if self.op not in OPS:
            raise ValueError(f"未知操作符: {self.op}（可选: {'、'.join(OPS)}）")

    @property
    def column(self) -> str:
        return FIELD_COLUMNS[self.field]

    @property
    def op_label(self) -> str:
        return _OP_LABEL[self.op]


@dataclass(frozen=True)
class DocFilter:
    """文献级字段条件。全部条件之间为 AND。

    只包含本模块负责的东西（字段检索）；tag/doc_type/year/confirmed_only
    不在这里，仍走 _filter_sql。
    """

    conds: tuple[FieldCond, ...] = field(default_factory=tuple)
    pub_year_from: int | None = None
    pub_year_to: int | None = None
    isbn: str | None = None

    def is_empty(self) -> bool:
        return (not self.conds
                and self.pub_year_from is None
                and self.pub_year_to is None
                and not self.isbn)

    def steps(self) -> list[dict]:
        """把条件摊平成可供 explain 逐步统计的列表（顺序即执行顺序）。"""
        out: list[dict] = [{
            "kind": "cond", "field": c.field, "op": c.op,
            "op_label": c.op_label, "value": c.value, "cond": c,
        } for c in self.conds]
        if self.pub_year_from is not None or self.pub_year_to is not None:
            out.append({
                "kind": "pub_year", "field": "pub_year", "op": "range",
                "op_label": "区间",
                "value": [self.pub_year_from, self.pub_year_to],
            })
        if self.isbn:
            out.append({
                "kind": "isbn", "field": "isbn", "op": "eq",
                "op_label": "等于", "value": self.isbn,
            })
        return out


# ---------- 匹配 ----------

def _isbn_key(s: str) -> str:
    """ISBN 归一：去掉连字符与空白（纸质书上常见的分隔符写法）。"""
    return "".join(ch.upper() for ch in (s or "") if not ch.isspace() and ch != "-")


def parse_pub_year(raw: str | None) -> int | None:
    """出版年解析：阿拉伯数字优先，非数字走纪年换算（民国/光绪/宣统）。

    解析不出来返回 None（调用方据此跳过该文献，而不是当成 0 年）。
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    return era_to_year(s)


def _text_hit(col_value: str | None, cond: FieldCond) -> bool:
    """单条件是否命中。

    NULL 列值：对 contains/eq/prefix 算不命中；对 not 算命中
    （「没有作者」确实「不包含某个作者」）。这样 not 的语义才自然。
    """
    if col_value is None:
        return cond.op == "not"
    hay = normalize(str(col_value))
    q = normalize(cond.value)
    if not q:
        return cond.op == "not"
    if cond.op == "contains":
        return q in hay
    if cond.op == "eq":
        return hay == q
    if cond.op == "prefix":
        return hay.startswith(q)
    return not (q in hay)          # not


def _doc_pass(row: sqlite3.Row, f: DocFilter) -> bool:
    """一条 documents 记录是否满足全部字段条件。"""
    for c in f.conds:
        if not _text_hit(row[c.column], c):
            return False
    if f.pub_year_from is not None or f.pub_year_to is not None:
        y = parse_pub_year(row["pub_year"])
        if y is None:
            return False
        if f.pub_year_from is not None and y < f.pub_year_from:
            return False
        if f.pub_year_to is not None and y > f.pub_year_to:
            return False
    if f.isbn:
        if _isbn_key(row["isbn"]) != _isbn_key(f.isbn):
            return False
    return True


def _load_docs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, title, author, publisher, pub_place, pub_year, isbn, "
        "       source_archive, identifier "
        "FROM documents").fetchall()


def field_coverage(conn: sqlite3.Connection) -> dict[str, int]:
    """每个可检索字段的非空文献数（含 pub_year / isbn）。

    GUI 用它显示「责任者 · 1/20」这类覆盖率，CLI 的 --explain 用它解释
    「为什么这个条件一条都没命中」——元数据稀疏时，0 结果多半不是 bug。
    """
    out: dict[str, int] = {}
    row = conn.execute("SELECT COUNT(*) AS n FROM documents").fetchone()
    out["_total"] = row["n"]
    extra = [("pub_year", "pub_year"), ("isbn", "isbn")]
    for name, col in list(FIELD_COLUMNS.items()) + extra:
        out[name] = conn.execute(
            f"SELECT COUNT(*) AS n FROM documents "
            f"WHERE {col} IS NOT NULL AND TRIM({col}) <> ''").fetchone()["n"]
    return out


# ---------- 对外两个函数 ----------

def resolve_doc_ids(conn: sqlite3.Connection,
                    f: DocFilter | None,
                    doc_ids: Iterable[int] | None = None) -> list[int] | None:
    """字段条件 → doc_id 列表，并与 ``doc_ids`` 取交集。

    这是**字段条件的唯一真源**：search.py 三个入口与 vectors.semantic_search
    都必须调它，禁止各自实现。

    ``f`` 为 None 或空条件时原样返回 ``doc_ids``（保持既有行为，零开销）。
    返回 None = 不加 ``d.id IN (...)`` 条件；返回空列表 = 条件不可能命中。
    """
    base = list(doc_ids) if doc_ids is not None else None
    if f is None or f.is_empty():
        return base

    matched = [row["id"] for row in _load_docs(conn) if _doc_pass(row, f)]
    if base is None:
        return matched
    base_set = set(base)
    return [i for i in matched if i in base_set]


def explain_filter(conn: sqlite3.Connection,
                   f: DocFilter | None,
                   doc_ids: Iterable[int] | None = None) -> dict:
    """``sk search --explain`` 专用：逐条件统计（主路径不调，避免拖慢检索）。

    返回::

        {
          "total_docs": int,                  # 库内文献总数
          "steps": [{field, op, op_label, value, matched, removed}],
          "final_ids": [int],                 # 字段条件命中的 doc_id
          "doc_ids_given": [int] | None,      # 调用方传入的 doc_ids
          "overlap_with_doc_ids": [int] | None,
        }
    """
    rows = _load_docs(conn)
    total = len(rows)
    base = list(doc_ids) if doc_ids is not None else None

    if f is None or f.is_empty():
        return {
            "total_docs": total,
            "steps": [],
            "final_ids": [r["id"] for r in rows] if base is None else list(base),
            "doc_ids_given": base,
            "overlap_with_doc_ids": base,
        }

    current = [r["id"] for r in rows]
    by_id = {r["id"]: r for r in rows}
    steps: list[dict] = []

    for st in f.steps():
        kind = st["kind"]
        kept = []
        for did in current:
            row = by_id[did]
            if kind == "cond":
                ok = _text_hit(row[st["cond"].column], st["cond"])
            elif kind == "pub_year":
                y = parse_pub_year(row["pub_year"])
                ok = y is not None
                if ok and st["value"][0] is not None:
                    ok = y >= st["value"][0]
                if ok and st["value"][1] is not None:
                    ok = y <= st["value"][1]
            else:  # isbn
                ok = _isbn_key(row["isbn"]) == _isbn_key(st["value"])
            if ok:
                kept.append(did)
        removed = len(current) - len(kept)
        steps.append({
            "field": st["field"],
            "op": st["op"],
            "op_label": st["op_label"],
            "value": st["value"] if kind != "cond" else st["value"],
            "matched": len(kept),
            "removed": removed,
        })
        current = kept

    overlap = None
    if base is not None:
        base_set = set(base)
        overlap = [i for i in current if i in base_set]

    return {
        "total_docs": total,
        "steps": steps,
        "final_ids": current,
        "doc_ids_given": base,
        "overlap_with_doc_ids": overlap,
    }
