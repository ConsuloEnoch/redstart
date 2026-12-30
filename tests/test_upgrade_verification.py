"""Upgrade verification on synthetic pre-migration images only."""
from contextlib import closing
import hashlib
import json
import shutil
import threading
import zipfile

import pytest

from src import repo, snapshot_verify as verifier
from src.db import LIB_DB_NAME, MIGRATIONS_DIR, connect, run_migrations
from src.model_access.contracts import ProcessingCancelled


def snapshot(tmp_path, fault=None):
    scripts = tmp_path / "old"
    scripts.mkdir()
    for script in MIGRATIONS_DIR.glob("*.sql"):
        if int(script.name[:3]) <= 17:
            shutil.copy2(script, scripts)
    path = tmp_path / LIB_DB_NAME
    original = "storage/originals/合成.txt"
    content = b"synthetic"
    with closing(connect(path)) as db, db:
        run_migrations(db, scripts)
        if fault == "foreign":
            db.execute("PRAGMA foreign_keys=OFF")
        if fault == "integrity":
            db.executescript("CREATE TABLE probe(n CHECK(n>0));"
                             "PRAGMA ignore_check_constraints=ON;INSERT INTO probe VALUES(0);")
        doc = repo.create_document(db, "合成")
        repo.add_file(db, doc + int(fault == "foreign"), "original", original, ".txt",
                      hashlib.sha256(content).hexdigest())
    items = {LIB_DB_NAME: path.read_bytes(), verifier.REDACTED_CONFIG: b"",
             original: b"changed" if fault == "original" else content}
    members = {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
               for name, data in items.items()}
    if fault == "member":
        members[original]["sha256"] = "0" * 64
    snap = tmp_path / "合成.zip"
    with zipfile.ZipFile(snap, "w") as archive:
        for name, data in items.items():
            archive.writestr(name, data)
        archive.writestr("manifest.json", json.dumps(dict(format_version=2, schema_version=17,
                                                         members=members)))
    return snap


class Recorder:
    def __init__(self):
        self.owner = threading.current_thread()
        self.steps = []
        self.scanned = []

    def step(self, phase, message):
        assert threading.current_thread() is self.owner
        self.steps.append(phase)

    def plan(self, *, verify, database):
        self.total = verify
        self.database = database

    def detail(self, *, completed, total, unit):
        assert threading.current_thread() is self.owner
        assert self.steps == ["verify"] and total == self.total and unit == "bytes"
        self.scanned.append(completed)


@pytest.mark.parametrize("parallel", [False, True])
def test_upgrade_checks_match_serial_and_overlap_remaining_members(tmp_path, monkeypatch, parallel):
    snap = snapshot(tmp_path)
    recorder = Recorder()
    monkeypatch.setattr(verifier, "PARALLEL_CHECK_BYTES", 1 if parallel else 1 << 30)
    expected = verifier.verify_backup(snap, temp_parent=tmp_path)
    if parallel:
        # Both read-only checks must be running while the last original is read.
        gate = threading.Barrier(3, timeout=5)
        tune = verifier.tune_verification
        detail = recorder.detail

        def record(db):
            if threading.current_thread() is not recorder.owner:
                assert db.execute("PRAGMA query_only").fetchone()[0] == 1
                gate.wait()
            tune(db)

        def tick(**kwargs):
            detail(**kwargs)
            if kwargs["completed"] == recorder.total:
                gate.wait()

        monkeypatch.setattr(verifier, "tune_verification", record)
        monkeypatch.setattr(recorder, "detail", tick)
    assert verifier.verify_backup(snap, upgrade=recorder, temp_parent=tmp_path) == expected
    assert expected["schema_version"] == 17 and expected["pending_migrations"] == [18, 19]
    assert recorder.steps == ["verify", "integrity", "rehearse"]
    assert recorder.scanned == sorted(recorder.scanned)
    assert recorder.scanned[0] == 0 and recorder.scanned[-1] == recorder.total
    assert recorder.total == recorder.database + len(b"synthetic")
    assert not list(tmp_path.glob("snapshot-verify-*"))


@pytest.mark.parametrize("fault,error", [
    ("foreign", "外键违规"), ("integrity", "完整性失败"),
    ("member", "哈希不一致"), ("original", "入库摘要不一致"),
])
def test_parallel_checks_preserve_failure_and_cleanup(tmp_path, monkeypatch, fault, error):
    snap = snapshot(tmp_path, fault)
    monkeypatch.setattr(verifier, "PARALLEL_CHECK_BYTES", 1)
    for upgrade in (None, Recorder()):
        with pytest.raises(verifier.SnapshotError, match=error) as exc:
            verifier.verify_backup(snap, upgrade=upgrade, temp_parent=tmp_path)
        assert exc.value.checks == {"archive_intact": fault == "original",
                                    "originals_match": False if fault == "original" else None,
                                    "restorable": False}
        assert not list(tmp_path.glob("snapshot-verify-*"))


def test_parallel_checks_propagate_cancellation_and_close_readers(tmp_path, monkeypatch):
    monkeypatch.setattr(verifier, "PARALLEL_CHECK_BYTES", 1)
    recorder = Recorder()
    workers = set()

    def cancel():
        if threading.current_thread() is not recorder.owner:
            workers.add(threading.current_thread())
            raise ProcessingCancelled("stop")

    with pytest.raises(ProcessingCancelled, match="stop"):
        verifier.verify_backup(snapshot(tmp_path), cancel=cancel, upgrade=recorder, temp_parent=tmp_path)
    assert workers and all(not worker.is_alive() for worker in workers)
    assert "rehearse" not in recorder.steps and not list(tmp_path.glob("snapshot-verify-*"))
