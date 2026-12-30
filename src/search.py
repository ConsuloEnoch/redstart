"""检索：中文（简繁归一）+ OR/AND/NEAR/短语 + tag 过滤 + 原文标亮。

v0.4 字段检索：三个入口都接受 ``fields: DocFilter``（见 filters.py），
先把它解析成 doc_id 集合，再交给 _filter_sql 现成的 doc_ids 分支。
字段匹配需要 OpenCC 归一，SQL LIKE 做不到，所以走 Python 侧预筛。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .db import LIB_DB_NAME, connect
from .edition_scope import fast_adopted_pages_join, read_scope
from .filters import DocFilter, resolve_doc_ids
from .search_expression import match_parts


def _match_query(conn, query, mode, near, tag, doc_type, doc_ids, year, confirmed_only):
    match, literal, values = match_parts(conn, query, mode=mode, near=near)
    params = [match]
    where = _filter_sql(tag, doc_type, params, doc_ids, year, confirmed_only)
    if literal:
        where += ' AND (' + literal + ')'
        params.extend(values)
    join = "JOIN pages p ON p.id=pages_fts.rowid" if literal else fast_adopted_pages_join(conn)
    return join, where, params


def _filter_sql(tag: str | None, doc_type: str | None,
                params: list, doc_ids: list[int] | None = None,
                year: tuple[int, int] | None = None,
                confirmed_only: bool = False) -> str:
    """构造 AND 条件串（参数按序追加进 params）。

    year=(lo, hi)：页面级时间过滤——EXISTS page_times，无标注页被排除。
    confidence 条件显式写出（默认含 pending，confirmed_only 时仅 confirmed）；
    与 vectors.py 的语义过滤条件必须逐字一致（防 ask/search 行为漂移）。
    """
    sql = ""
    if tag:
        sql += """ AND d.id IN (SELECT dt.document_id FROM document_tags dt
                    JOIN tags t ON t.id = dt.tag_id WHERE t.name = ?)"""
        params.append(tag)
    if doc_type:
        sql += " AND d.doc_type = ?"
        params.append(doc_type)
    if doc_ids:
        sql += " AND +p.document_id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(list(doc_ids)))
    if year is not None or confirmed_only:
        year = year or (1, 9999)
        conf = "= 'confirmed'" if confirmed_only else "IN ('confirmed', 'pending')"
        # 区间相交：页面区间 [year_int, COALESCE(year_end_int, year_int)]
        # 与查询区间 [lo, hi] 有交集即命中（跨年页在中间任一年可检出）
        sql += f"""
            AND EXISTS (SELECT 1 FROM page_times pt
                        WHERE pt.document_id = d.id
                          AND pt.scan_page_no = p.page_no
                          AND pt.year_int <= ?
                          AND COALESCE(pt.year_end_int, pt.year_int) >= ?
                          AND pt.confidence {conf})"""
        params.extend([year[1], year[0]])   # (hi, lo)
    return sql


def search(library: str | Path, query: str, *, mode: str = "or",
           near: int = 5, tag: str | None = None,
           doc_type: str | None = None, doc_ids: list[int] | None = None,
           year: tuple[int, int] | None = None, confirmed_only: bool = False,
           limit: int = 20, offset: int = 0,
           fields: DocFilter | None = None) -> list[sqlite3.Row]:
    """逐页命中明细（片段/全文视图用；通常配合 doc_ids 圈定范围）。

    page_label 列：原书页码标注（page_labels，无标注为 NULL）。
    year=(lo, hi)：页面级时间过滤（page_times；无标注页被排除）。
    fields：文献字段条件（题名/责任者/出版年/ISBN…），见 filters.py。
    """
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        read_scope(conn)
        conn.execute("BEGIN")
        doc_ids = resolve_doc_ids(conn, fields, doc_ids)
        pages_join, where, params = _match_query(
            conn, query, mode, near, tag, doc_type, doc_ids, year, confirmed_only
        )
        if doc_ids is not None and not doc_ids:
            return []                       # 字段条件已排除全部文献
        sql = f"""
            SELECT d.id AS doc_id, d.title, p.page_no, p.ocr_text, p.ocr_conf,
                   pl.book_page_label AS page_label,
                   bm25(pages_fts) AS rank
            FROM pages_fts
            JOIN pages p    ON p.id = pages_fts.rowid
            JOIN documents d ON d.id = p.document_id
            LEFT JOIN page_labels pl
                   ON pl.document_id = d.id AND pl.scan_page_no = p.page_no
            WHERE pages_fts MATCH ?
            {where}
            ORDER BY rank LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def search_grouped(library: str | Path, query: str, *, mode: str = "or",
                   near: int = 5, tag: str | None = None,
                   doc_type: str | None = None,
                   doc_ids: list[int] | None = None,
                   year: tuple[int, int] | None = None,
                   confirmed_only: bool = False,
                   limit: int = 50, offset: int = 0,
                   fields: DocFilter | None = None) -> tuple[list[dict], int]:
    """按文献聚合命中：每本史料一行（命中次数 + 页码清单 + 首个命中片段）。

    默认检索视图——一本书内出现 50 次不再占 50 条目；要看逐页片段用
    search(..., doc_ids=[...]) 或 CLI `--doc/--docs`。doc_ids 用于浏览循环
    内圈定文献子集后重查（聚合结果限定在圈内）。
    pages：原书页码口径——有标注显示 label（如 p.5），无标注 "p.N*"（N=扫描页序）。
    snippet：该文献 bm25 最优命中页的原文（渲染层负责高亮截断）；
    snippet 子查询复用 _filter_sql（tag/doc_type/doc_ids/year 同口径生效，
    防聚合计数过滤后片段却来自范围外页）。
    fields：文献字段条件，见 filters.py。
    返回 (行, 命中文献总数)。
    """
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        read_scope(conn)
        conn.execute("BEGIN")
        doc_ids = resolve_doc_ids(conn, fields, doc_ids)
        pages_join, where, params = _match_query(
            conn, query, mode, near, tag, doc_type, doc_ids, year, confirmed_only
        )
        if doc_ids is not None and not doc_ids:
            return [], 0                    # 字段条件已排除全部文献
        # Freeze one set of page addresses. Returning more books must not
        # re-scan the global posting list twice per visible document.
        rows = conn.execute(f"""
            WITH hits AS MATERIALIZED (
                SELECT p.id AS page_id,p.document_id AS doc_id,p.page_no,pages_fts.rank AS score
                FROM pages_fts {pages_join} JOIN documents d ON d.id=p.document_id
                WHERE pages_fts MATCH ? {where}
            ), counts AS MATERIALIZED (
                SELECT doc_id,COUNT(*) AS n FROM hits GROUP BY doc_id
            ), top_docs AS (
                SELECT doc_id FROM counts ORDER BY n DESC,doc_id LIMIT ? OFFSET ?
            ), selected AS (
                SELECT h.*,c.n FROM hits h JOIN counts c ON c.doc_id=h.doc_id
                WHERE h.doc_id IN (SELECT doc_id FROM top_docs)
            )
            SELECT totals.total,s.doc_id,d.title,s.n,s.page_id,s.page_no,s.score,
                   coalesce(pl.book_page_label, 'p.' || s.page_no || '*') AS label
            FROM (SELECT COUNT(*) AS total FROM counts) totals
            LEFT JOIN selected s ON 1
            LEFT JOIN documents d ON d.id=s.doc_id
            LEFT JOIN page_labels pl ON pl.document_id=s.doc_id AND pl.scan_page_no=s.page_no
            ORDER BY s.n DESC,s.doc_id,s.page_no
        """, [*params, limit, offset])
        grouped = {}
        best = {}
        for row in rows:
            total = row["total"]
            did = row["doc_id"]
            if did is None:
                continue
            if did not in grouped:
                grouped[did] = dict(doc_id=did, title=row["title"], hits=row["n"], pages=[])
            grouped[did]["pages"].append(row["label"])
            key = (row["score"], row["page_no"], row["page_id"])
            if did not in best or key < best[did]:
                best[did] = key
        if best:
            page_ids = json.dumps([key[2] for key in best.values()])
            for row in conn.execute(
                "SELECT document_id,ocr_text FROM main.pages WHERE id IN (SELECT value FROM json_each(?))",
                (page_ids,),
            ):
                grouped[row["document_id"]]["snippet"] = row["ocr_text"] or ""
        return list(grouped.values()), total
    finally:
        conn.close()


def search_total(library: str | Path, query: str, *, mode: str = "or",
                 near: int = 5, tag: str | None = None,
                 doc_type: str | None = None,
                 doc_ids: list[int] | None = None,
                 year: tuple[int, int] | None = None,
                 confirmed_only: bool = False,
                 fields: DocFilter | None = None) -> int:
    """总命中数（分页提示用：还有 XXX 条，--offset N 看下一页）。"""
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        read_scope(conn)
        conn.execute("BEGIN")
        doc_ids = resolve_doc_ids(conn, fields, doc_ids)
        pages_join, where, params = _match_query(
            conn, query, mode, near, tag, doc_type, doc_ids, year, confirmed_only
        )
        if doc_ids is not None and not doc_ids:
            return 0                        # 字段条件已排除全部文献
        sql = f"""
            SELECT COUNT(*) AS n
            FROM pages_fts
            {pages_join}
            JOIN documents d ON d.id = p.document_id
            WHERE pages_fts MATCH ?
            {where}
        """
        return conn.execute(sql, params).fetchone()["n"]
    finally:
        conn.close()


def highlight(text: str, query: str, width: int = 60) -> str:
    """在原文上定位归一后的查询词，返回带【】标亮的片段（规避分词列偏移问题）。"""
    if not text:
        return ""
    from .search_expression import expression_terms
    from .textnorm import find_ranges
    ranges = sorted(find_ranges(text, expression_terms(query), ignore_ascii_case=True))
    if not ranges:
        return text[:width].replace("\n", " ") + ("…" if len(text) > width else "")
    pos, hit_end = ranges[0]
    start = max(0, pos - width // 2)
    end = min(len(text), hit_end + width // 2)
    merged = []
    for left, right in ranges:
        left, right = max(start, left), min(end, right)
        if left >= right:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
        else:
            merged.append((left, right))
    parts = []
    cursor = start
    for left, right in merged:
        parts.extend([text[cursor:left], '【' + text[left:right] + '】'])
        cursor = right
    frag = (''.join(parts) + text[cursor:end]).replace("\n", " ")
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + frag + suffix
