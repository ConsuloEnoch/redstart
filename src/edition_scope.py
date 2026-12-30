"""Scope old document/page-number readers to one concrete edition per document."""

def available(conn):
    return conn.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='document_versions'").fetchone() is not None


def adopted(conn, table):
    return "adopted_" + table if available(conn) else table


def fast_adopted_pages_join(conn, alias: str = "p", *, on_expr: str = "pages_fts.rowid") -> str:
    """Return a JOIN clause onto ``pages`` that uses the compact covering index
    ``idx_pages_id_doc`` whenever default adopted scope is active and the index
    exists, avoiding random table seeks over multi-GB inline OCR text blobs.
    """
    if available(conn):
        has_idx = conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='index' AND name='idx_pages_id_doc'"
        ).fetchone() is not None
        has_override = False
        if conn.execute(
            "SELECT 1 FROM temp.sqlite_master WHERE type='table' AND name='sl_read_versions'"
        ).fetchone() is not None:
            has_override = conn.execute("SELECT 1 FROM temp.sl_read_versions LIMIT 1").fetchone() is not None
        if has_idx and not has_override:
            return (
                f"JOIN main.pages {alias} INDEXED BY idx_pages_id_doc ON {alias}.id = {on_expr} "
                f"JOIN main.document_versions _dv_{alias} ON _dv_{alias}.id = {alias}.version_id AND _dv_{alias}.is_adopted = 1"
            )
    return f"JOIN pages {alias} ON {alias}.id = {on_expr}"


def read_scope(conn, selected=None):
    if not available(conn):
        return
    was_in_transaction = conn.in_transaction
    only=conn.execute("PRAGMA query_only").fetchone()[0]
    if only:
        conn.execute("PRAGMA query_only=OFF")
    try:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS sl_read_versions(document_id INTEGER PRIMARY KEY,version_id INTEGER NOT NULL)")
        conn.execute("DELETE FROM sl_read_versions")
        for vname in ("pages", "page_labels", "page_times", "bookmarks", "text_chunk_sets"):
            conn.execute(f"DROP VIEW IF EXISTS temp.{vname}")
        if selected:
            conn.executemany("INSERT INTO sl_read_versions VALUES(?,?)", selected.items())
            wanted="""coalesce((SELECT version_id FROM sl_read_versions s WHERE s.document_id=t.document_id),
                (SELECT id FROM main.document_versions v WHERE v.document_id=t.document_id AND is_adopted=1))"""
            conn.execute("CREATE TEMP VIEW pages AS SELECT t.* FROM main.pages t WHERE t.version_id="+wanted)
            for name in ("page_labels","page_times","bookmarks"):
                conn.execute(f"CREATE TEMP VIEW {name} AS SELECT t.* FROM main.{name} t WHERE t.version_id={wanted} OR (t.version_id IS NULL AND t.scope_key=0)")
            conn.execute("CREATE TEMP VIEW text_chunk_sets AS SELECT t.* FROM main.text_chunk_sets t WHERE t.version_id="+wanted)
        else:
            # Fast adopted-only views allow SQLite to flatten JOINs onto covering indexes
            # instead of scanning full page overflow chains via correlated scalar subqueries.
            conn.execute("CREATE TEMP VIEW pages AS SELECT * FROM main.adopted_pages")
            for name in ("page_labels", "page_times", "bookmarks"):
                conn.execute(f"CREATE TEMP VIEW {name} AS SELECT * FROM main.adopted_{name}")
            conn.execute(
                "CREATE TEMP VIEW text_chunk_sets AS SELECT t.* FROM main.text_chunk_sets t "
                "JOIN main.document_versions v ON v.id=t.version_id WHERE v.is_adopted=1"
            )
        if not was_in_transaction:
            conn.commit()
    finally:
        if only:
            conn.execute("PRAGMA query_only=ON")

def legacy_connection(path):
    from .db import connect
    conn = connect(path)
    versioned = available(conn)
    for name in ("pages","page_labels","page_times","bookmarks"):
        source = "adopted_" + name if versioned else name
        conn.execute(f"CREATE TEMP VIEW sl_current_{name} AS SELECT * FROM main.{source}")
    return conn
