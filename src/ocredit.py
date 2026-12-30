"""OCR 校对接口：ocr-edit（手动修正单页文本）+ lowconf（低置信页清单）。

数据层接口先行（v0.2），原图对照校订 UI 留 v0.5。
修正后自动重算 norm/seg 并依赖 pages_au 触发器同步 FTS，review_status 置 corrected。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import uuid
from pathlib import Path

from . import repo
from .db import LIB_DB_NAME, connect
from .edition_scope import adopted
from .textnorm import prepare_for_index


def get_page(library: str | Path, doc_id: int, page_no: int) -> dict | None:
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        row = conn.execute(
            f"SELECT * FROM {adopted(conn,'pages')} WHERE document_id=? AND page_no=?",
            (doc_id, page_no),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _apply_text(library: Path, doc_id: int, page_no: int, new_text: str,
                expected_version: str | None = None) -> dict:
    from .library_lock import library_lock
    with library_lock(library):
        return _apply_text_locked(library, doc_id, page_no, new_text, expected_version)


def _apply_text_locked(library: Path, doc_id: int, page_no: int, new_text: str,
                       expected_version: str | None = None) -> dict:
    from . import reader
    conn = connect(library / LIB_DB_NAME)
    try:
        if reader.has_reader(conn):
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                page = conn.execute(f"SELECT * FROM {adopted(conn,'pages')} WHERE document_id=? AND page_no=?", (doc_id, page_no)).fetchone()
                if page is None:
                    return {"updated": False, "reason": f"doc {doc_id} 无第 {page_no} 页"}
                result = reader.save_text(conn, page, new_text,
                    expected_version=expected_version or reader.text_hash(page['ocr_text'] or ''),
                    commit_id=uuid.uuid4().hex)
                if result.get('conflict'):
                    return {'updated': False, 'conflict': True, 'reason': '正文已由其他操作改变，未覆盖较新内容。'}
                return {'updated': result.get('updated', False), 'doc_id': doc_id, 'page_no': page_no, 'chars': len(new_text)}
        page = conn.execute(
            f"SELECT id, ocr_text, ocr_status FROM {adopted(conn,'pages')} WHERE document_id=? AND page_no=?",
            (doc_id, page_no),
        ).fetchone()
        if page is None:
            return {"updated": False, "reason": f"doc {doc_id} 无第 {page_no} 页"}

        norm, seg = prepare_for_index(new_text)
        with conn:
            conn.execute(
                """UPDATE pages
                   SET ocr_text=?, ocr_text_norm=?, ocr_text_seg=?,
                       ocr_status='done', review_status='corrected',
                       ocr_engine=CASE WHEN ocr_engine IS NULL OR ocr_engine=''
                                       THEN 'manual' ELSE ocr_engine || '+corrected' END
                   WHERE id=?""",
                (new_text, norm, seg, page["id"]),
            )
            # v0.3：文本已变，该页语义向量必失效——删除行，下次 sk embed 自动重算
            repo.invalidate_page_vector(conn, page["id"])
            repo.log(conn, "ocr-edit", document_id=doc_id,
                     detail=f"page {page_no} corrected "
                            f"({len(page['ocr_text'] or '')} → {len(new_text)} 字符)")
        return {"updated": True, "doc_id": doc_id, "page_no": page_no,
                "chars": len(new_text)}
    finally:
        conn.close()


def edit_page_with_text(library: str | Path, doc_id: int, page_no: int,
                        new_text: str) -> dict:
    """直接以给定文本修正该页（--text / --file 通道）。"""
    return _apply_text(Path(library), doc_id, page_no, new_text)


def edit_page_with_editor(library: str | Path, doc_id: int, page_no: int,
                          editor: str | None = None) -> dict:
    """调 $EDITOR（Windows 默认 notepad）编辑该页文本，保存退出后回读。

    编辑器退出后文本未变则不落库（no-op）。
    """
    library = Path(library)
    page = get_page(library, doc_id, page_no)
    if page is None:
        return {"updated": False, "reason": f"doc {doc_id} 无第 {page_no} 页"}

    editor = editor or os.environ.get("EDITOR") or "notepad"
    with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", encoding="utf-8", delete=False) as tf:
        tf.write(page["ocr_text"] or "")
        tf.write("\n")
        tmp = tf.name
    try:
        if editor == "notepad":
            # notepad 需 start /wait 才会阻塞到关闭（空标题占位防路径被当标题）
            subprocess.run(["cmd", "/c", "start", "/wait", "", editor, tmp],
                           check=False)
        else:
            subprocess.run([editor, tmp], check=False)
        new_text = Path(tmp).read_text(encoding="utf-8").rstrip("\n")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass

    if new_text == (page["ocr_text"] or ""):
        return {"updated": False, "reason": "文本未变化，未落库"}
    from .reader import text_hash
    return _apply_text(library, doc_id, page_no, new_text,
                       expected_version=text_hash(page['ocr_text'] or ''))


def list_lowconf(library: str | Path, threshold: float = 0.85,
                 limit: int = 50) -> list[dict]:
    """低置信页清单（OCR 必误识，民国竖排繁体/手写体尤甚），供优先校对。"""
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        return conn.execute(
            """SELECT p.document_id, p.page_no, p.ocr_conf, p.ocr_engine,
                      p.review_status, d.title
               FROM pages p JOIN documents d ON d.id = p.document_id
               WHERE p.ocr_status = 'done'
                 AND p.ocr_conf IS NOT NULL AND p.ocr_conf < ?
               ORDER BY p.ocr_conf ASC
               LIMIT ?""",
            (threshold, limit),
        ).fetchall()
    finally:
        conn.close()
