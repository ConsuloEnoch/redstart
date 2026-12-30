"""Explicit local operations, shared by desktop and CLI. Never called by MCP."""
from contextlib import closing
from pathlib import Path

from . import db, vector_spaces
from .library_lock import library_lock
from .library_inspection import latest_schema, validate_schema
from .maintenance_gate import access
from .vector_search import VectorSearchError, _check_cancel, clear_coverage_cache


def run(library, action, *, space_id=None, cancel_event=None):
    root = Path(library)
    database = root / db.LIB_DB_NAME
    if not database.is_file():
        raise VectorSearchError('invalid_filter', '找不到指定资料库。')
    _check_cancel(cancel_event)
    if action in ('spaces', 'select'):
        writing = action == 'select'
        gate = library_lock if writing else access
        with gate(root), closing(db.connect(database)) as conn, conn:
            if validate_schema(conn, allow_pending=False) < latest_schema():
                raise VectorSearchError('schema_upgrade_required', '请先备份并升级资料库。')
            if writing:
                conn.execute('BEGIN IMMEDIATE')
                state = vector_spaces.select_space(conn, space_id)
                _check_cancel(cancel_event)
                clear_coverage_cache()
                return state
            conn.execute('BEGIN')
            return vector_spaces.list_spaces(conn)
    from .vector_acceleration import maintain_index
    return maintain_index(root, action, space_id=space_id, cancel_event=cancel_event)
