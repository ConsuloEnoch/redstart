"""书签：目录/章节导航（对齐 PDF outline 概念）。

借鉴成熟书签软件（JPdfBookmarks 等）：层级 + 标题 + 页定位。
- import_from_pdf：一键导入 PDF 内嵌 TOC（Z-Library 等渠道书大多带目录）；
  导入时自动经 page_labels 把物理页换算成原书页码（未标注则留空，补标后可 refresh）。
- 手动 add/remove/list 支持逐条维护；scan_page_no 始终指向物理扫描页，
  与 pages.page_no 对齐，跳转用 scan_page_no 即可。
"""
from __future__ import annotations

from pathlib import Path

from .db import LIB_DB_NAME
from .edition_scope import legacy_connection as connect
from .ocr.pdf import extract_toc
from .pagelabel import lookup_label


def _reader_kinds(conn) -> bool:
    return any(row[1] == 'kind' for row in conn.execute('PRAGMA table_info(bookmarks)'))


def list_bookmarks(library: str | Path, doc_id: int) -> list[dict]:
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        kind = " AND kind='outline'" if _reader_kinds(conn) else ''
        rows = conn.execute('SELECT * FROM sl_current_bookmarks WHERE document_id=?' + kind + ' ORDER BY scan_page_no,id', (doc_id,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def add_bookmark(library: str | Path, doc_id: int, title: str,
                 scan_page_no: int, *, level: int = 1) -> dict:
    library = Path(library)
    label = lookup_label(library, doc_id, scan_page_no)
    conn = connect(library / LIB_DB_NAME)
    try:
        reader_kinds = _reader_kinds(conn)
        columns = 'document_id,level,title,scan_page_no,book_page_label' + (',kind' if reader_kinds else '')
        values = (doc_id, level, title, scan_page_no, label) + (('outline',) if reader_kinds else ())
        with conn:
            conn.execute(
                f'INSERT INTO bookmarks({columns}) VALUES({",".join("?" for _ in values)}) '
                f'ON CONFLICT DO UPDATE SET level=excluded.level,book_page_label=excluded.book_page_label', values,
            )
        return {"title": title, "scan_page_no": scan_page_no,
                "book_page_label": label, "level": level}
    finally:
        conn.close()


def remove_bookmark(library: str | Path, doc_id: int, title: str) -> dict:
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        reader_kinds = _reader_kinds(conn)
        kind = " AND kind='outline'" if reader_kinds else ''
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            moved = set()
            if reader_kinds:
                rows = {row['id']: dict(row) for row in conn.execute('SELECT id,parent_id,level,kind,title FROM sl_current_bookmarks WHERE document_id=?', (doc_id,))}
                removing = {ident for ident, row in rows.items() if row['kind'] == 'outline' and row['title'] == title}
                if removing:
                    placeholders = ','.join('?' for _ in removing)
                    if conn.execute(f'SELECT 1 FROM sl_current_bookmarks WHERE parent_id IN ({placeholders}) AND document_id!=? LIMIT 1', (*removing, doc_id)).fetchone():
                        raise ValueError('目录存在跨文献父子引用，请先修复后再删除。')
                    for ident, row in rows.items():
                        if ident in removing or row['parent_id'] not in removing:
                            continue
                        parent, seen = row['parent_id'], {ident}
                        while parent in removing:
                            if parent in seen:
                                raise ValueError('目录存在循环，未删除条目。')
                            seen.add(parent)
                            parent = rows[parent]['parent_id']
                        # The CLI has always removed only matching entries. It
                        # must not acquire the GUI's explicit subtree deletion.
                        if parent is not None and (parent not in rows or rows[parent]['kind'] != row['kind']):
                            parent = None
                        conn.execute('UPDATE bookmarks SET parent_id=? WHERE id=?', (parent, ident))
                        moved.add(ident)
            cur = conn.execute(
                "DELETE FROM bookmarks WHERE id IN (SELECT id FROM sl_current_bookmarks WHERE document_id=? AND title=?" + kind + ")",
                (doc_id, title),
            )
            removed = cur.rowcount
            if moved:
                remaining = {row['id']: dict(row) for row in conn.execute('SELECT id,parent_id,level FROM sl_current_bookmarks WHERE document_id=?', (doc_id,))}
                affected = set(moved)
                for _ in range(len(remaining)):
                    children = {ident for ident, row in remaining.items() if row['parent_id'] in affected}
                    if children.issubset(affected):
                        break
                    affected.update(children)
                levels = {}
                def level_of(ident, seen=None):
                    if ident in levels:
                        return levels[ident]
                    if ident not in affected:
                        return remaining[ident]['level']
                    seen = set() if seen is None else set(seen)
                    if ident in seen:
                        raise ValueError('目录存在循环，未删除条目。')
                    seen.add(ident)
                    parent = remaining[ident]['parent_id']
                    level = 1 if parent is None or parent not in remaining else level_of(parent, seen) + 1
                    if level > 64:
                        raise ValueError('目录超过64层，未删除条目。')
                    levels[ident] = level
                    return level
                conn.executemany('UPDATE bookmarks SET level=? WHERE id=?', [(level_of(ident), ident) for ident in affected])
        return {"removed": removed}
    finally:
        conn.close()


def import_from_pdf(library: str | Path, doc_id: int) -> dict:
    """从该史料第一个 PDF 的内嵌目录导入书签（TOC 物理页 → 自动换算原书页码）。"""
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        pdf_row = conn.execute(
            """SELECT * FROM files WHERE document_id=? AND file_ext='.pdf'
               ORDER BY id LIMIT 1""", (doc_id,)
        ).fetchone()
    finally:
        conn.close()
    if pdf_row is None:
        return {"imported": 0, "reason": f"doc {doc_id} 无 PDF 文件"}

    toc = extract_toc(library / pdf_row["file_path"])
    if not toc:
        return {"imported": 0, "reason": "该 PDF 无内嵌目录（outline）"}

    n = 0
    for level, title, page in toc:
        title = (title or "").strip()
        if not title or page < 1:
            continue
        add_bookmark(library, doc_id, title, page, level=level)
        n += 1
    return {"imported": n, "pdf": pdf_row["file_path"]}


def refresh_page_labels(library: str | Path, doc_id: int) -> dict:
    """页码映射补齐后，回填书签的原书页码（book_page_label 为空的重算）。"""
    library = Path(library)
    marks = list_bookmarks(library, doc_id)
    conn = connect(library / LIB_DB_NAME)
    try:
        n = 0
        with conn:
            for m in marks:
                if m["book_page_label"] or not m["scan_page_no"]:
                    continue
                label = lookup_label(library, doc_id, m["scan_page_no"])
                if label:
                    conn.execute(
                        "UPDATE bookmarks SET book_page_label=? WHERE id=?",
                        (label, m["id"]))
                    n += 1
        return {"refreshed": n}
    finally:
        conn.close()
