"""High-risk plugin operations only use isolated synthetic libraries."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import threading

import pytest

from src import backup, db, plugin_maintenance as maintenance, repo
from src.library_inspection import readonly_database, validate_schema
from src.service_errors import ServiceError


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))


def _library(root, schema=None):
    if schema is None:
        conn, _ = db.init_library(root)
        conn.close()
    else:
        scripts = root.parent / f"migrations-{schema}"
        scripts.mkdir()
        for script in db.MIGRATIONS_DIR.glob("*.sql"):
            if int(script.name[:3]) <= schema:
                shutil.copy2(script, scripts)
        root.mkdir()
        with closing(db.connect(root / db.LIB_DB_NAME)) as conn:
            db.run_migrations(conn, scripts)
    return root


def _add(root, title):
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        repo.create_document(conn, title)


def _info(root):
    with readonly_database(root) as conn:
        return (conn.execute("SELECT library_uuid FROM library_identity").fetchone()[0],
                validate_schema(conn), conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])


def _prepare(root, action, *, destination=None, **params):
    return maintenance.prepare(root, action, params, None, destination)


def test_upgrade_rehearses_first_and_rejects_unidentified_or_current_libraries(tmp_path):
    root = _library(tmp_path / "legacy", 18)
    uid, _, _ = _info(root)
    preview, commit = _prepare(root, "upgrade_library")
    assert preview["schemaVersion"] == 18 and preview["targetSchema"] == 19
    assert _info(root) == (uid, 18, 0)
    assert not maintenance.list_snapshots(root)
    receipt = commit()
    assert receipt["backupVerified"] and receipt["migrations"] == [19]
    assert _info(root) == (uid, 19, 0)
    before, = maintenance.list_snapshots(root)
    assert before["snapshot"].startswith("backups/release/")
    assert backup.verify_backup(root / before["snapshot"])["schema_version"] == 18
    assert tmp_path.name not in json.dumps([preview, receipt])
    with pytest.raises(ServiceError):
        _prepare(root, "upgrade_library")
    with pytest.raises(ServiceError):
        _prepare(_library(tmp_path / "unidentified", 11), "upgrade_library")


def test_restore_requires_verified_same_library_snapshot_and_backs_up_before_exchange(tmp_path):
    root = _library(tmp_path / "current")
    uid, schema, _ = _info(root)
    _add(root, "原记录")
    snap = Path(backup.backup(root, root / "backups" / "snapshots", note="private-note")["snapshot"])
    name = snap.relative_to(root).as_posix()
    _add(root, "后补记录")
    preview, commit = _prepare(root, "restore_snapshot", snapshot=name)
    assert preview["snapshotCounts"]["documents"] == 1 and preview["currentCounts"]["documents"] == 2
    assert preview["replaceInPlace"] and preview["automaticBackup"] and preview["verified"]
    assert _info(root) == (uid, schema, 2)
    result = commit()
    assert result["restored"] and result["backupVerified"]
    assert _info(root) == (uid, schema, 1)
    pre, = [row for row in maintenance.list_snapshots(root) if row["snapshot"].startswith("backups/pre_restore/")]
    preview_pre, _ = _prepare(root, "restore_snapshot", snapshot=pre["snapshot"])
    assert preview_pre["snapshotCounts"]["documents"] == 2
    payload = json.dumps([preview, result, preview_pre])
    assert "private-note" not in payload and tmp_path.name not in payload


def test_preview_rejects_other_library_and_corruption_even_inside_backup_directory(tmp_path):
    root = _library(tmp_path / "current")
    other = _library(tmp_path / "other")
    archive = Path(backup.backup(other, root / "backups")["snapshot"])
    name = archive.relative_to(root).as_posix()
    with pytest.raises(ServiceError, match="其他资料库"):
        _prepare(root, "restore_snapshot", snapshot=name)
    archive.write_bytes(b"broken")
    with pytest.raises(ServiceError) as failure:
        _prepare(root, "restore_snapshot", snapshot=name)
    assert str(root) not in str(failure.value)
    assert not (root / "backups" / "pre_restore").exists()


def test_recheck_archive_bytes_even_when_size_and_time_are_preserved(tmp_path):
    root = _library(tmp_path / "current")
    archive = Path(backup.backup(root)["snapshot"])
    _add(root, "不可覆盖")
    _, commit = _prepare(root, "restore_snapshot", snapshot=archive.relative_to(root).as_posix())
    before = archive.stat()
    with archive.open("r+b") as stream:
        stream.write(b"xx")
    os.utime(archive, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ServiceError, match="快照内容已改变"):
        commit()
    assert _info(root)[2] == 1
    assert not (root / "backups" / "pre_restore").exists()


def test_restore_rejects_change_to_live_database_after_preview(tmp_path):
    root = _library(tmp_path / "current")
    archive = Path(backup.backup(root)["snapshot"])
    _, commit = _prepare(root, "restore_snapshot", snapshot=archive.relative_to(root).as_posix())
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn:
        with conn:
            repo.create_document(conn, "WAL 内的记录")
        with pytest.raises(ServiceError):
            commit()
    assert _info(root)[2] == 1


def test_no_arbitrary_paths_hardlinks_or_other_backup_subdirectories(tmp_path):
    root = _library(tmp_path / "current")
    hidden = Path(backup.backup(root, root / "backups" / "other")["snapshot"])
    linked = root / "backups" / "alias.zip"
    linked.hardlink_to(hidden)
    assert not maintenance.list_snapshots(root)
    for name in (str(hidden), hidden.relative_to(root).as_posix(), "backups/alias.zip",
                 "backups/../other.zip", "backups//alias.zip", "backups/alias.zip:stream", 12, None):
        with pytest.raises(ServiceError):
            _prepare(root, "restore_snapshot", snapshot=name)
    assert not (root / "backups" / "pre_restore").exists()


def test_migrate_uses_only_configured_target_and_original_plan(tmp_path, monkeypatch):
    root = _library(tmp_path / "initial")
    _add(root, "将被迁移")
    before = _info(root)
    dest = tmp_path / "new"
    for invalid in (None, Path("relative"), tmp_path, root / "nested"):
        with pytest.raises(ServiceError):
            _prepare(root, "migrate_library", destination=invalid)
    with pytest.raises(ServiceError):
        maintenance.prepare(root, "migrate_library", {"destination": str(dest)}, None, dest)
    preview, commit = _prepare(root, "migrate_library", destination=dest)
    assert not dest.exists() and preview["removeSource"] and preview["destinationName"] == dest.name
    monkeypatch.setattr(maintenance.library_lifecycle, "preview",
                        lambda *a, **kw: pytest.fail("commit must not approve a fresh preview"))
    receipt = commit()
    assert receipt["migrated"] and receipt["reconfigureRequired"] and not receipt["sourceResidue"]
    assert not root.exists() and _info(dest) == before
    assert tmp_path.name not in json.dumps([preview, receipt])


@pytest.mark.parametrize("change", ["target", "source"])
def test_migration_rejects_new_target_or_changed_tree(tmp_path, change):
    root = _library(tmp_path / "initial")
    dest = tmp_path / "new"
    _, commit = _prepare(root, "migrate_library", destination=dest)
    if change == "target":
        dest.mkdir()
    else:
        (root / "new-file").write_text("变动", encoding="utf-8")
    with pytest.raises(ServiceError):
        commit()
    assert root.is_dir() and not (dest / db.LIB_DB_NAME).exists()


def test_preview_cancel_during_verification_cleans_private_copy(tmp_path, monkeypatch):
    root = _library(tmp_path / "current")
    archive = Path(backup.backup(root)["snapshot"])
    name = archive.relative_to(root).as_posix()
    cancelled = threading.Event()
    verify_into = maintenance.snapshot_verify.verify_into

    def verify(*args, **kwargs):
        cancelled.set()
        return verify_into(*args, **kwargs)

    monkeypatch.setattr(maintenance.snapshot_verify, "verify_into", verify)
    with pytest.raises(ServiceError) as failure:
        maintenance.prepare(root, "restore_snapshot", {"snapshot": name}, None, None, cancel_event=cancelled)
    assert failure.value.code == "cancelled"
    assert not list(tmp_path.glob(".redstart-check-*"))
    assert not (root / "backups" / "pre_restore").exists()


@pytest.mark.parametrize("before_commit", [True, False])
def test_restore_cancellation_obeys_exchange_boundary(tmp_path, monkeypatch, before_commit):
    root = _library(tmp_path / "current")
    archive = Path(backup.backup(root)["snapshot"])
    _add(root, "后补记录")
    preview_event = threading.Event()
    _, commit = maintenance.prepare(root, "restore_snapshot", {"snapshot": archive.relative_to(root).as_posix()},
                                    None, None, cancel_event=preview_event)
    preview_event.set()  # The confirmation is a separate MCP request.
    confirm_event = threading.Event()
    exchange = maintenance.snapshot_restore._exchange

    def exchange_with_cancel(*args):
        if before_commit:
            confirm_event.set()
        exchange(*args)
        confirm_event.set()

    monkeypatch.setattr(maintenance.snapshot_restore, "_exchange", exchange_with_cancel)
    if before_commit:
        with pytest.raises(ServiceError) as failure:
            commit(cancel_event=confirm_event)
        assert failure.value.code == "cancelled"
        assert _info(root)[2] == 1
    else:
        receipt = commit(cancel_event=confirm_event)
        assert receipt["restored"] and _info(root)[2] == 0
    assert confirm_event.is_set()
    assert not list(tmp_path.glob(".redstart-restore-*"))


def test_plugin_upgrades_then_restores_its_own_snapshot_and_migrates_once(tmp_path):
    from src.plugin_server import PluginServer

    root = _library(tmp_path / "source", 18)
    dest = tmp_path / "destination"
    uid = _info(root)[0]
    config = tmp_path / "plugin.json"
    config.write_text(json.dumps({
        "format": 1,
        "libraries": {"demo": {"path": str(root), "uuid": uid, "grants": ["upgrade", "restore", "migrate"],
                               "destination": str(dest)}},
    }), encoding="utf-8")
    server = PluginServer(config)
    lib = {"library_id": "demo"}

    def apply(action, **params):
        plan = server.call_tool("preview_" + action, {**lib, **params})
        assert plan["requires_confirm"] and tmp_path.name not in json.dumps(plan)
        confirm = {**lib, "action": action, "token": plan["token"], "confirm": True}
        return server.call_tool("confirm_change", confirm)["result"]

    assert apply("upgrade_library")["upgraded"]
    candidate, = server.call_tool("list_snapshots", lib)["snapshots"]
    _add(root, "预备份时保存")
    assert apply("restore_snapshot", snapshot=candidate["snapshot"])["restored"]
    assert _info(root) == (uid, 19, 0)
    assert apply("migrate_library")["reconfigureRequired"]
    assert _info(dest) == (uid, 19, 0)
    with pytest.raises(ServiceError):
        server.call_tool("library_inspect", lib)
