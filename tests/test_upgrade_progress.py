"""End-to-end upgrade events, consistency and abort boundaries on synthetic libraries."""
from contextlib import closing
import hashlib
import shutil
import sqlite3
import time
import zipfile

import pytest

from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import backup, db, repo
from src.upgrade_progress import UpgradeProgress


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    root = tmp_path / "合成资料"
    root.mkdir()
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for path in db.MIGRATIONS_DIR.glob("*.sql"):
        if int(path.name[:3]) <= 17:
            (scripts / path.name).write_bytes(path.read_bytes())
    folder = root / "storage" / "originals"
    folder.mkdir(parents=True)
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        db.run_migrations(conn, scripts)
        for name in ("合成.PDF", "合成.txt"):
            data = name.encode() * 200
            source = folder / name
            source.write_bytes(data)
            doc = repo.create_document(conn, name)
            repo.add_file(conn, doc, "original", source.relative_to(root).as_posix(),
                          source.suffix, hashlib.sha256(data).hexdigest())
    return root


def run_desktop(root, stop_at=None):
    manager = TaskManager()
    desktop = DesktopService(manager)
    events = []

    def observe(task):
        events.append(task.json())
        if task.phase == stop_at and task.state == "running":
            manager.cancel(task.task_id)

    manager.subscribe(observe)
    info = desktop.open(str(root))
    desktop.upgrade(info["generation"])
    deadline = time.monotonic() + 20
    while manager.active and time.monotonic() < deadline:
        time.sleep(.01)
    assert not manager.active
    return events, desktop.snapshot()


def test_streamed_upgrade_reports_each_phase_and_protects_commit(legacy, monkeypatch):
    # A standalone database must not require another full staging write.
    monkeypatch.setattr(backup, "_sqlite_copy", lambda *args: pytest.fail("unexpected backup API"))
    before = (legacy / db.LIB_DB_NAME).read_bytes()
    events, info = run_desktop(legacy, stop_at="migrate")
    assert events[-1]["state"] == "done" and info["schema_version"] == 19
    steps = [e for e in events if e["phase"] in UpgradeProgress.phases]
    assert tuple(dict.fromkeys(e["phase"] for e in steps)) == UpgradeProgress.phases
    assert all(e["completed"] == UpgradeProgress.phases.index(e["phase"]) for e in steps)
    assert all(e["total"] == 10 for e in steps)
    assert events[-1]["completed"] == events[-1]["total"] == 10
    for phase in ("database", "originals", "verify"):
        samples = [e["maintenance_detail"] for e in steps if e["phase"] == phase]
        assert samples[-1]["completed"] == samples[-1]["total"] > 0
        assert samples[-1]["unit"] == "bytes"
    snapshot, = (legacy / "backups" / "release").glob("*.zip")
    assert backup.verify_backup(snapshot)["schema_version"] == 17
    with zipfile.ZipFile(snapshot) as archive:
        assert archive.read(db.LIB_DB_NAME) == before
        assert archive.getinfo("storage/originals/合成.PDF").compress_type == zipfile.ZIP_STORED
        assert archive.getinfo("storage/originals/合成.txt").compress_type == zipfile.ZIP_DEFLATED


def test_live_wal_is_included_in_verified_upgrade_snapshot(legacy, tmp_path):
    with closing(db.connect(legacy / db.LIB_DB_NAME)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        repo.create_document(writer, "已提交的日志记录")
        writer.commit()
        assert (legacy / (db.LIB_DB_NAME + "-wal")).stat().st_size > 0
        events = []
        conn, ran = db.init_library(legacy, upgrade=UpgradeProgress(events.append))
        conn.close()
        assert ran == [18, 19]
    assert any(e["phase"] == "prepare" and e["maintenance_detail"]["total"] > 0 for e in events)
    snapshot, = (legacy / "backups" / "release").glob("*.zip")
    with zipfile.ZipFile(snapshot) as archive:
        path = archive.extract(db.LIB_DB_NAME, tmp_path)
    with closing(sqlite3.connect(path)) as image:
        assert image.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 3
        assert image.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 17


@pytest.mark.parametrize("phase", ["database", "verify", "rehearse", "bad-original"])
def test_cancel_or_failed_verification_never_migrates_or_publishes(legacy, phase):
    before = (legacy / db.LIB_DB_NAME).read_bytes()
    if phase == "bad-original":
        (legacy / "storage" / "originals" / "合成.PDF").write_bytes(b"altered")
    events, info = run_desktop(legacy, stop_at=phase)
    assert events[-1]["state"] == ("failed" if phase == "bad-original" else "cancelled")
    assert events[-1]["completed"] < events[-1]["total"]
    assert info["schema_version"] == 17
    assert (legacy / db.LIB_DB_NAME).read_bytes() == before
    assert not list((legacy / "backups" / "release").iterdir())


@pytest.mark.parametrize("replace_after_backup", [True, False])
def test_same_path_replacement_is_not_upgraded(legacy, tmp_path, monkeypatch, replace_after_backup):
    path = legacy / db.LIB_DB_NAME
    other = tmp_path / "other.sqlite3"
    shutil.copyfile(path, other)
    before = other.read_bytes()
    original = backup.backup
    stat = path.stat()
    if replace_after_backup:
        def switch(*args, **kwargs):
            result = original(*args, **kwargs)
            other.replace(path)
            return result
        monkeypatch.setattr(backup, "backup", switch)
    else:
        other.replace(path)
    with pytest.raises(ValueError, match="已替换"):
        db.init_library(legacy, upgrade=UpgradeProgress(), expected_identity=(stat.st_dev, stat.st_ino))
    assert path.read_bytes() == before
    assert len(list((legacy / "backups" / "release").glob("*.zip"))) == int(replace_after_backup)


def test_eta_waits_for_sample_and_accounts_for_overlapping_validation(monkeypatch):
    now = 20.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    events = []
    progress = UpgradeProgress(events.append)
    unit = 1 << 20
    progress.plan(database=300 * unit, originals=600 * unit, stored=600 * unit)
    for phase in UpgradeProgress.phases[:3]:
        progress.step(phase, phase)
    assert events[-1]["maintenance_detail"]["eta_seconds"] is None
    now += 2
    progress.detail(completed=60 * unit, total=300 * unit, unit="bytes")
    sample = events[-1]["maintenance_detail"]
    assert sample["step_eta_seconds"] == 8
    assert sample["eta_seconds"] > sample["step_eta_seconds"]
    now += 3
    progress._tick()
    tick = events[-1]["maintenance_detail"]
    assert tick["elapsed"] == sample["elapsed"] + 3
    assert tick["completed"] == sample["completed"]
    assert tick["step_eta_seconds"] == 5
    now += 8
    progress._tick()
    assert events[-1]["maintenance_detail"]["step_eta_seconds"] is None
    progress.step("originals", "原件")
    progress.step("verify", "回读")
    now += 6
    progress.detail(completed=450 * unit, total=900 * unit, unit="bytes")
    sample = events[-1]["maintenance_detail"]
    assert sample["eta_seconds"] == sample["step_eta_seconds"] == 6
    progress.step("integrity", "检查")
    assert events[-1]["maintenance_detail"]["eta_seconds"] is None
