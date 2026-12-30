"""删除史料：库记录级联清理（files/pages/tags + FTS 同步），可选回收磁盘原件。

删除语义：
- DELETE documents 一行 → 外键 CASCADE 删 files/pages/document_tags，
  pages 的 AFTER DELETE 触发器自动同步 pages_fts（检索索引）。
- 默认同时删除该史料独享的磁盘原件（storage 下按 sha256 存放的文件）；
  因 content_hash 有 UNIQUE 约束，一个物理文件只属于一条 files 记录，
  文档删除后即无引用，可安全回收。
- --keep-files 则只删库记录、保留磁盘原件（留作它用/人工复核）。
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import time

from .db import LIB_DB_NAME, connect
from .maintenance_gate import is_reparse
from .runtime_paths import runtime_dir


_TOKEN_TTL_SECONDS = 300


def _token_store() -> Path:
    folder = runtime_dir() / "delete_tokens"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _doc_delete_snapshot(conn: sqlite3.Connection, doc_id: int, library_root: Path | None = None) -> dict:
    row = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    if row is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    keys = row.keys()
    delete_rev = int(row["delete_revision"]) if "delete_revision" in keys else 0
    reader_rev = int(row["reader_revision"]) if "reader_revision" in keys else 0
    doc_uuid = row["uuid"] if "uuid" in keys else ""
    pages = int(conn.execute("SELECT COUNT(*) FROM pages WHERE document_id=?", (doc_id,)).fetchone()[0])
    files = int(conn.execute("SELECT COUNT(*) FROM files WHERE document_id=?", (doc_id,)).fetchone()[0])
    drafts = 0
    if library_root is not None and doc_uuid:
        from . import reader, reader_drafts
        lib_uuid = reader.library_uuid(conn)
        if lib_uuid:
            drafts = int(
                reader_drafts.list_drafts(lib_uuid, library_root, document_uuids=[doc_uuid], limit=1)["total"]
            )
    digest = hashlib.sha256(
        json.dumps([doc_id, doc_uuid, row["title"], pages, files, delete_rev, reader_rev], ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {
        "doc_id": int(doc_id),
        "uuid": doc_uuid,
        "title": row["title"],
        "pages": pages,
        "file_rows": files,
        "drafts": drafts,
        "delete_revision": delete_rev,
        "reader_revision": reader_rev,
        "signature": digest,
    }


def preview_delete(library: str | Path, doc_id: int, *, keep_files: bool = True) -> dict:
    """Create a 5-minute single-use delete preview token without mutating data."""
    lib = Path(library).resolve()
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        snap = _doc_delete_snapshot(conn, doc_id, lib)
    token = secrets.token_hex(16)
    expires_at = time.time() + _TOKEN_TTL_SECONDS
    payload = {
        "library": str(lib),
        "expires_at": expires_at,
        "keep_files": bool(keep_files),
        "snapshot": snap,
    }
    (_token_store() / f"{token}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {
        "token": token,
        "expires_in_seconds": _TOKEN_TTL_SECONDS,
        "keep_files": bool(keep_files),
        **snap,
    }


def confirm_delete(library: str | Path, doc_id: int, token: str, *, keep_files: bool | None = None) -> dict:
    """Validate preview token, draft state, and revision; snapshot DB before deleting."""
    if not token or not all(ch in "0123456789abcdef" for ch in token.lower()):
        raise ValueError("删除确认令牌格式无效，请重新运行 --preview。")
    token_path = _token_store() / f"{token}.json"
    if not token_path.is_file():
        raise ValueError("删除确认令牌不存在或已使用，请重新运行 --preview。")
    try:
        ticket = json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("删除确认令牌无效，请重新预览。") from exc

    lib = Path(library).resolve()
    if ticket.get("library") != str(lib) or ticket.get("expires_at", 0) < time.time():
        token_path.unlink(missing_ok=True)
        raise ValueError("删除预览已过期或库路径不匹配，请重新运行 --preview。")
    expected = ticket["snapshot"]
    if expected["doc_id"] != doc_id:
        raise ValueError("删除目标与预览令牌不一致。")
    effective_keep = bool(ticket.get("keep_files", True) if keep_files is None else keep_files)

    with closing(connect(lib / LIB_DB_NAME)) as conn:
        current = _doc_delete_snapshot(conn, doc_id, lib)
        if current["signature"] != expected["signature"]:
            token_path.unlink(missing_ok=True)
            raise ValueError("目标文献已发生变化，请重新运行 --preview 核对。")
        if current["drafts"] > 0:
            raise ValueError(f"目标文献尚有 {current['drafts']} 份未提交阅读草稿，请先处理后再删除。")
        backups = lib / "backups"
        if backups.is_symlink() or (backups.exists() and is_reparse(backups)):
            raise ValueError("备份目录无效（存在重解析点）。")
        backups.mkdir(exist_ok=True)
        backup_path = backups / f"before-confirmed-delete-{secrets.token_hex(12)}.sqlite3"
        with closing(sqlite3.connect(backup_path)) as dst:
            conn.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("删前数据库副本未通过完整性检查，已中止删除。")

    token_path.unlink(missing_ok=True)
    result = delete_document(lib, doc_id, keep_files=effective_keep)
    result["recovery_database"] = str(backup_path)
    return result


def delete_document(library: str | Path, doc_id: int, *,
                    keep_files: bool = False) -> dict:
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        doc = conn.execute(
            "SELECT id, title FROM documents WHERE id=?", (doc_id,)
        ).fetchone()
        if doc is None:
            return {"deleted": False, "reason": f"史料 {doc_id} 不存在"}

        rows = conn.execute(
            "SELECT file_path, content_hash FROM files WHERE document_id=?",
            (doc_id,),
        ).fetchall()
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        conn.commit()

        removed_physical: list[str] = []
        if not keep_files:
            for r in rows:
                # 防御性检查：该 hash 是否仍被其他史料引用（UNIQUE 约束下通常不会）
                still = conn.execute(
                    "SELECT 1 FROM files WHERE content_hash=? LIMIT 1",
                    (r["content_hash"],),
                ).fetchone()
                p = library / r["file_path"]
                if not still and p.exists():
                    p.unlink()
                    removed_physical.append(r["file_path"])

        return {
            "deleted": True,
            "title": doc["title"],
            "doc_id": doc_id,
            "file_rows": len(rows),
            "removed_physical": removed_physical,
            "keep_files": keep_files,
        }
    finally:
        conn.close()
