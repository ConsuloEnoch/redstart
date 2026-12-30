from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, MIGRATIONS_DIR, connect, init_library, run_migrations


def test_failed_migration_is_atomic(tmp_path: Path):
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_bad.sql").write_text(
        "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY);\n"
        "CREATE TABLE partial(x);\nTHIS IS INVALID;\n",
        encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    with pytest.raises(sqlite3.OperationalError):
        run_migrations(conn, migrations)
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "partial" not in names
    assert "schema_migrations" not in names


def test_applied_migration_hash_change_is_rejected(tmp_path: Path):
    migrations = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, migrations)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    run_migrations(conn, migrations)
    first = migrations / "001_init.sql"
    first.write_text(first.read_text(encoding="utf-8") + "\n-- changed\n",
                     encoding="utf-8")
    with pytest.raises(RuntimeError, match="内容已变化"):
        run_migrations(conn, migrations)


def test_existing_library_is_backed_up_before_upgrade(tmp_path: Path):
    root = tmp_path / "library"
    root.mkdir()
    old = tmp_path / "old-migrations"
    old.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        if int(path.stem.split("_")[0]) <= 8:
            shutil.copy2(path, old / path.name)
    conn = connect(root / LIB_DB_NAME)
    assert run_migrations(conn, old)[-1] == 8
    conn.close()

    conn, ran = init_library(root)
    conn.close()
    assert ran == [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    snapshots = list((root / "backups" / "release").glob("*.zip"))
    assert len(snapshots) == 1
    from src.backup import verify_backup
    verified = verify_backup(snapshots[0])
    assert verified["manifest"]["schema_version"] == 8
