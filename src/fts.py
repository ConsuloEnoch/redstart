"""FTS5 索引一致性维护（大纲问题 6）。"""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .db import LIB_DB_NAME, LEGACY_SEGMENTS, ensure_performance_indexes, missing_performance_indexes
from .library_inspection import latest_schema, readonly_database, validate_schema
from .library_lock import library_lock
from .maintenance_gate import is_reparse
from .maintenance_progress import MaintenanceProgress, cancellable_sql


def _validate(conn):
    if validate_schema(conn) != latest_schema():
        raise ValueError("请先备份并升级资料库。")


@contextmanager
def _maintenance_connection(library, cancel=None):
    root = Path(library).resolve()
    db = root / LIB_DB_NAME
    if not db.is_file() or is_reparse(db):
        raise ValueError("请选择已存在的资料库。")
    def proceed():
        if cancel:
            cancel()
        return True
    with library_lock(root, control=proceed), closing(sqlite3.connect(
        db.as_uri() + "?mode=rw", uri=True, timeout=10
    )) as conn, cancellable_sql(conn, cancel):
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        _validate(conn)
        yield conn


def _status(conn):
    return {
        "missing_indexes": missing_performance_indexes(conn),
        "pages": conn.execute("SELECT count(*) FROM pages").fetchone()[0],
        "legacy_pages": conn.execute(f"SELECT count(*) FROM pages WHERE {LEGACY_SEGMENTS}").fetchone()[0],
        "database_bytes": conn.execute("PRAGMA page_count").fetchone()[0] *
                          conn.execute("PRAGMA page_size").fetchone()[0],
    }


def _ensure(conn, stages):
    stages.step("indexes", "补建大库索引")
    ensure_performance_indexes(conn, progress=lambda done, total: stages.detail(
        completed=done, total=total, unit="项", force=True))


def index_status(library: str | Path, *, optimize: bool = False, notify=None, cancel=None) -> dict:
    root = Path(library).resolve()
    stages = MaintenanceProgress(3 if optimize else 1, notify, cancel)
    if not optimize:
        stages.step("index-status", "检查索引并统计旧分词页数")
        with readonly_database(root) as conn, cancellable_sql(conn, cancel):
            _validate(conn)
            return _status(conn)
    with _maintenance_connection(root, cancel) as conn:
        missing = missing_performance_indexes(conn)
        _ensure(conn, stages)
        stages.step("optimize", "更新查询计划")
        conn.execute("PRAGMA optimize")
        stages.step("verify-indexes", "复核大库索引和分词状态")
        return _status(conn) | {"created": missing}


def _check(conn):
    # With rank=1 FTS5 compares its postings against the external content table.
    conn.execute("INSERT INTO pages_fts(pages_fts,rank) VALUES('integrity-check',1)")


def _consistent(conn):
    try:
        _check(conn)
    except sqlite3.DatabaseError as exc:
        # FTS5 may return the extended SQLITE_CORRUPT_VTAB code. In particular,
        # a busy file, interruption or I/O failure is not a reason to rebuild.
        if (getattr(exc, "sqlite_errorcode", 0) & 0xff) != sqlite3.SQLITE_CORRUPT:
            raise
        return False
    return True


def fts_check(library: str | Path, *, cancel=None) -> bool:
    with _maintenance_connection(library, cancel) as conn:
        return _consistent(conn)


def fts_rebuild(library: str | Path, *, batch_size=128, progress=None, notify=None, cancel=None) -> int:
    """Refresh old derived text in committed batches, preserving page identities.

    The marker is persisted by the same UPDATE as the normalized text and FTS
    triggers. An interrupted run can resume by querying the partial index.
    """
    from .textnorm import prepare_for_index
    if batch_size < 1:
        raise ValueError("重建批量必须为正整数。")
    stages = MaintenanceProgress(5, notify, cancel)
    with _maintenance_connection(library, cancel) as conn:
        _ensure(conn, stages)
        stages.step("prepare-fts", "核对旧分词页与现有索引")
        count = conn.execute(f"SELECT count(*) FROM pages WHERE {LEGACY_SEGMENTS}").fetchone()[0]
        # A corrupt index may not accept the delete emitted by pages_au.
        if count:
            consistent = _consistent(conn)
            conn.rollback()
            if not consistent:
                stages.check()
                with conn:
                    conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('rebuild')")
        stages.step("resegment", "更新旧分词" if count else "无需更新旧分词")
        changed = 0
        if count:
            stages.detail(completed=0, total=count, unit="页", force=True)
        while changed < count:
            updates = []
            size = 0
            for row in conn.execute(
                f"SELECT id,ocr_text FROM pages WHERE {LEGACY_SEGMENTS} ORDER BY id LIMIT ?", (batch_size,)
            ):
                stages.check()
                text = row["ocr_text"]
                norm, seg = prepare_for_index(text)
                updates.append((norm, seg, row["id"], text))
                size += len(text) + len(norm) + len(seg)
                if size >= 4 * 1024 * 1024:
                    break
            if not updates:
                break
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                changed_rows = conn.executemany(
                    "UPDATE pages SET ocr_text_norm=?,ocr_text_seg=? WHERE id=? AND ocr_text=?", updates
                ).rowcount
                if changed_rows != len(updates):
                    raise ValueError("正文在重建期间发生变化，请重试。")
            changed += len(updates)
            stages.detail(completed=changed, total=count, unit="页")
            if progress is not None:
                progress(changed)
        stages.step("rebuild-fts", "从正式正文重建全文索引")
        with conn:
            conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('rebuild')")
            stages.step("check-fts", "校验重建后的全文索引")
            _check(conn)
            stages.check()
        return changed
