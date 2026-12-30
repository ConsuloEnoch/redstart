"""导出史料文本为 Markdown：检索后一键输出 / 按文档直接输出。

用法（CLI）：
    sk export <库> "关键词"          # 检索，命中的每份史料导出为一个 .md
    sk export <库> --doc 3          # 直接导出指定史料
默认写到 <库>/export/，文件名 = <标题>_d<id>.md。
"""
from __future__ import annotations

import re
from pathlib import Path

from .edition_scope import read_scope
from .db import LIB_DB_NAME, connect
from .filters import DocFilter, resolve_doc_ids
from .search import search

_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n]')


def _safe_name(title: str, doc_id: int) -> str:
    name = _ILLEGAL.sub("_", title or "").strip() or f"doc{doc_id}"
    return f"{name}_d{doc_id}.md"


def export(library: str | Path, out_dir: str | Path | None = None, *,
           doc_id: int | None = None, query: str | None = None,
           mode: str = "or", near: int = 5, tag: str | None = None,
           doc_type: str | None = None, limit: int = 20,
           year: tuple[int, int] | None = None,
           confirmed_only: bool = False,
           fields: DocFilter | None = None) -> list[str]:
    """导出史料全文。doc_id 优先；否则用 query 检索命中集合。

    fields：文献字段条件（filters.DocFilter），与 sk search 同口径。
    返回写出的文件绝对路径列表。
    """
    library = Path(library)
    out = Path(out_dir) if out_dir else library / "export"
    out.mkdir(parents=True, exist_ok=True)

    conn = connect(library / LIB_DB_NAME)
    read_scope(conn)
    try:
        if doc_id is not None:
            ids = [doc_id]
        elif query:
            doc_ids = resolve_doc_ids(conn, fields, None)
            if doc_ids is not None and not doc_ids:
                return []                   # 字段条件已排除全部文献
            ids = []
            for r in search(library, query, mode=mode, near=near,
                            tag=tag, doc_type=doc_type, limit=limit,
                            year=year, confirmed_only=confirmed_only,
                            doc_ids=doc_ids):
                if r["doc_id"] not in ids:
                    ids.append(r["doc_id"])
        else:
            raise ValueError("需要提供 query 或 --doc 之一")

        written: list[str] = []
        for did in ids:
            doc = conn.execute(
                "SELECT id, title FROM documents WHERE id=?", (did,)
            ).fetchone()
            if doc is None:
                continue
            pages = conn.execute(
                """SELECT page_no, ocr_text, ocr_engine
                   FROM pages WHERE document_id=? AND ocr_status='done'
                   ORDER BY page_no""",
                (did,),
            ).fetchall()
            if not pages:
                continue

            lines = [f"# {doc['title']}", "",
                     f"- 史料 ID: {did}",
                     f"- 页数: {len(pages)}"]
            if query:
                lines.append(f"- 检索词: {query}")
            engines = sorted({p["ocr_engine"] for p in pages if p["ocr_engine"]})
            if engines:
                lines.append(f"- OCR 引擎: {', '.join(engines)}")
            lines.append("")
            for p in pages:
                lines.append(f"## 第 {p['page_no']} 页")
                lines.append("")
                lines.append(p["ocr_text"] or "")
                lines.append("")

            path = out / _safe_name(doc["title"], did)
            path.write_text("\n".join(lines), encoding="utf-8")
            written.append(str(path))
        return written
    finally:
        conn.close()
