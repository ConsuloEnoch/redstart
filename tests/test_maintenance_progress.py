"""Index and diagnostic operations use only disposable, user-independent libraries."""
from contextlib import closing
import hashlib
import sqlite3
import time

import pytest

from gui.desktop_service import DesktopService
from gui.library_maintenance import action
from gui.tasks import TaskManager
from src import doctor, editions, fts, repo
from src.backup import backup
from src.db import LIB_DB_NAME, PERFORMANCE_INDEXES, connect, init_library
from src.maintenance_progress import cancellable_sql
from src.model_access.contracts import ProcessingCancelled


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path / "索引 验收"
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    conn, _ = init_library(root)
    with closing(conn), conn:
        doc = repo.create_document(conn, "合成报刊")
        editions.new_manual(conn, doc, "合成", [{"text": "本館新刊"} for _ in range(3)])
        conn.execute("UPDATE pages SET ocr_text_norm=ocr_text,ocr_text_seg=ocr_text")
        for idx in PERFORMANCE_INDEXES:
            conn.execute(f"DROP INDEX {idx}")
        original = root / "storage/originals/test.txt"
        original.write_bytes(b"synthetic")
        repo.add_file(conn, doc, "original", "storage/originals/test.txt", ".txt",
                      hashlib.sha256(original.read_bytes()).hexdigest())
    return root


def finish(svc, task, state="done"):
    deadline = time.monotonic() + 20
    while svc.tasks.active and time.monotonic() < deadline:
        time.sleep(.01)
    result = svc.tasks.get(task["task_id"])
    assert result.state == state, result
    return result


def test_desktop_index_maintenance_roundtrip(fixture):
    service = DesktopService(TaskManager())
    events = []
    service.tasks.subscribe(lambda s: events.append(s.json()))
    assert len(service.open(str(fixture))["indexWarnings"]) == 2
    gen = service.generation

    def run(command, **args):
        return finish(service, action(service, gen, command, args)).result

    snapshot = run("backup")["snapshot"]
    assert snapshot
    with closing(connect(fixture / LIB_DB_NAME)) as conn:
        rows = [tuple(r) for r in conn.execute("SELECT uuid,head_revision_id,ocr_text FROM pages ORDER BY id")]
    status = run("index-status")["indexStatus"]
    assert status["legacy_pages"] == 3 and set(status["missing_indexes"]) == set(PERFORMANCE_INDEXES)
    assert status["free_bytes"] > 0 and status["database_bytes"] > 0
    assert fts.index_status(fixture)["missing_indexes"]
    with pytest.raises(ValueError, match="预检"):
        run("confirm", token=status["optimizeToken"], confirmed=False)
    updated = run("confirm", token=status["optimizeToken"], confirmed=True)["indexStatus"]
    assert updated["legacy_pages"] == 3 and not updated["missing_indexes"]
    assert "optimizeToken" not in updated
    for stale in [status["rebuildToken"], status["optimizeToken"]]:
        with pytest.raises(ValueError, match="预检"):
            run("confirm", token=stale, confirmed=True)
    final = run("confirm", token=updated["rebuildToken"], confirmed=True)["indexStatus"]
    assert not final["legacy_pages"] and not final["missing_indexes"]
    assert run("index-check")["ftsValid"]
    assert not service.snapshot()["indexWarnings"]
    assert service.generation == gen and service._read_ready and not service._maintenance
    assert any(s["phase"] == "resegment" and s.get("maintenance_detail", {}).get("completed") == 3
               for s in events)
    with closing(connect(fixture / LIB_DB_NAME)) as conn:
        assert rows == [tuple(r) for r in conn.execute("SELECT uuid,head_revision_id,ocr_text FROM pages ORDER BY id")]
    report = run("doctor", deep=True)["report"]
    assert report["ok"] and report["checks"]["latest_backup"]["valid"]
    assert list(report["timings"]) == ["copy", "integrity", "references", "counts", "fulltext",
                                       "originals", "inventory", "snapshot"]
    steps = [s for s in events if s["kind"] == "library-doctor" and "maintenance_detail" in s]
    assert {s["total"] for s in steps} == {8}
    assert {s["completed"] for s in steps if s["state"] == "running"} == set(range(8))
    assert any(s["maintenance_detail"]["unit"] == "件" for s in steps)
    assert steps[-1]["state"] == "done" and steps[-1]["completed"] == 8
    assert {(s["kind"], s["completed"], s["total"]) for s in events
            if s["kind"].startswith("library-index-") and s["state"] == "done" and s.get("maintenance_detail")} == {
                ("library-index-status", 1, 1), ("library-index-optimize", 3, 3), ("library-index-rebuild", 5, 5)}


def test_stale_preview_no_cross_library_or_stale_database_writes(fixture, tmp_path):
    svc = DesktopService(TaskManager())
    svc.open(str(fixture))
    gen = svc.generation
    status = finish(svc, action(svc, gen, "index-status", {})).result["indexStatus"]
    args = dict(token=status["rebuildToken"], confirmed=True)
    with closing(connect(fixture / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE documents SET title='已改动'")
    failed = finish(svc, action(svc, gen, "confirm", args), "failed")
    assert "变化" in failed.error and svc._read_ready and not svc._maintenance
    root = tmp_path / "another"
    init_library(root)[0].close()
    svc.open(str(root))
    with pytest.raises(ValueError):
        action(svc, svc.generation, "confirm", args)
    assert fts.index_status(fixture)["legacy_pages"] == 3


def test_unindexed_large_open_defers_status_without_claiming_no_pending_pages(fixture, monkeypatch):
    from gui import desktop_service as desktop
    with closing(connect(fixture / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_status='pending' WHERE id=1")
        conn.execute("UPDATE files SET file_ext='.pdf'")
    monkeypatch.setattr(desktop, "_OPEN_QUICK_CHECK_MAX_BYTES", 1)
    queries = []
    original = sqlite3.connect
    def trace(*a, **kw):
        db = original(*a, **kw)
        db.set_trace_callback(queries.append)
        return db
    monkeypatch.setattr(sqlite3, "connect", trace)
    service = DesktopService(TaskManager())
    for result in (service.open(str(fixture)), service.snapshot(), service.task_library_snapshot()):
        assert result["counts"] == {"documents": 1, "files": 1, "pages": 3}
        assert result["deferredCounts"] == ["pending_pages", "pending_ocr_pages"]
        assert len(result["indexWarnings"]) == 2
    assert not any("ocr_status!=" in sql or "quick_check" in sql for sql in queries)
    assert service.task_library_snapshot(require_pending=True)["counts"]["pending_ocr_pages"] == 1
    with pytest.raises(desktop.DesktopError, match="OCR"):
        service.resume(service.generation, "text")
    fts.index_status(fixture, optimize=True)
    result = service.snapshot()
    assert not result["deferredCounts"] and result["counts"]["pending_pages"] == 1
    assert result["counts"]["pending_ocr_pages"] == 1


def test_open_checks_all_registered_files_once_per_dense_directory(tmp_path, monkeypatch):
    from src import library_inspection as inspect
    folder = tmp_path / "storage" / "甲"
    folder.mkdir(parents=True)
    paths = [(f"storage/甲/{i}.txt",) for i in range(100)]
    for i in range(99):
        (folder / f"{i}.txt").write_text(str(i), encoding="utf8")
    (folder / "99.txt").mkdir()
    seen = []
    scan = inspect.os.scandir
    def record(path):
        seen.append(path)
        return scan(path)
    monkeypatch.setattr(inspect.os, "scandir", record)
    rows = paths + [paths[-1], ("storage/乙/missing.pdf",)]
    assert inspect.count_missing_references(tmp_path, rows) == 3
    assert seen == [folder]
    for invalid in ("../outside", "storage/C:/outside", "storage/../outside", "/outside"):
        with pytest.raises(ValueError):
            inspect.count_missing_references(tmp_path, paths + [(invalid,)])


def test_open_never_follows_reparse_point_in_dense_group(tmp_path, monkeypatch):
    from src import library_inspection as inspect
    from types import SimpleNamespace
    import stat
    folder = tmp_path / 'storage'
    folder.mkdir()
    class Link:
        name = 'file-2'
        def stat(self, *, follow_symlinks):
            assert not follow_symlinks
            return SimpleNamespace(st_mode=stat.S_IFLNK)
    from contextlib import nullcontext
    with monkeypatch.context() as patch:
        patch.setattr(inspect.os, 'scandir', lambda _: nullcontext([Link()]))
        with pytest.raises(ValueError, match='重解析点'):
            inspect.count_missing_references(tmp_path, [(f'storage/file-{i}',) for i in range(12)])


def test_cancel_long_sql_preserves_exception_and_releases_handler():
    checks = []
    def cancel():
        checks.append(True)
        if len(checks) == 3:
            raise ProcessingCancelled("stop")
    with closing(sqlite3.connect(":memory:")) as conn:
        with pytest.raises(ProcessingCancelled, match="stop"):
            with cancellable_sql(conn, cancel):
                conn.execute("""WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM n WHERE i < 999999)
                              SELECT SUM(i) FROM n""").fetchone()
        assert conn.execute("SELECT 1").fetchone()[0] == 1


@pytest.mark.parametrize("stage", ["copy", "fulltext", "originals", "snapshot"])
def test_deep_cancel_preserves_source_and_cleans_temp(fixture, stage, tmp_path, monkeypatch):
    work = tmp_path / "staging"
    work.mkdir()
    monkeypatch.setenv("SK_TEMP_DIR", str(work))
    backup(fixture)
    def image():
        return {f.relative_to(fixture): hashlib.sha256(f.read_bytes()).hexdigest()
                for f in fixture.rglob("*") if f.is_file()}
    expected = image()
    events = []
    def cancel():
        if any(s["phase"] == stage for s in events):
            raise ProcessingCancelled("stop")
    with pytest.raises(ProcessingCancelled, match="stop"):
        doctor.doctor(fixture, progress=events.append, cancel=cancel)
    assert image() == expected
    assert not list(work.iterdir())
    assert doctor.doctor(fixture)["ok"]


def test_rebuild_cancellable_after_single_committed_batch(fixture):
    seen = []
    def check():
        if seen:
            raise ProcessingCancelled("stop")
    with pytest.raises(ProcessingCancelled):
        fts.fts_rebuild(fixture, batch_size=1, cancel=check, progress=seen.append)
    assert seen == [1] and fts.index_status(fixture)["legacy_pages"] == 2
    assert fts.fts_rebuild(fixture) == 2 and fts.fts_check(fixture)


def test_fts_integrity_failure_repairs_old_postings_but_io_errors_propagate(fixture, monkeypatch):
    with closing(connect(fixture / LIB_DB_NAME)) as conn, conn:
        text = conn.execute("SELECT ocr_text_seg FROM pages WHERE id=1").fetchone()[0]
        conn.execute("INSERT INTO pages_fts(pages_fts,rowid,ocr_text_seg) VALUES('delete',1,?)", (text,))
    assert fts.fts_check(fixture) is False
    with monkeypatch.context() as patch:
        def unavailable(conn):
            raise sqlite3.OperationalError("disk I/O error")
        patch.setattr(fts, "_check", unavailable)
        for operation in (fts.fts_check, fts.fts_rebuild):
            with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
                operation(fixture)
    assert not fts.fts_check(fixture)
    assert fts.index_status(fixture)["legacy_pages"] == 3
    assert fts.fts_rebuild(fixture) == 3 and fts.fts_check(fixture)


def test_hash_workers_report_every_file_and_damaged_record(fixture):
    with closing(connect(fixture / LIB_DB_NAME)) as conn, conn:
        doc = repo.create_document(conn, "additional")
        for n in range(256):
            file = fixture / "storage/originals" / f"{n}.txt"
            data = str(n).encode()
            file.write_bytes(data)
            repo.add_file(conn, doc, "original", f"storage/originals/{n}.txt", ".txt", hashlib.sha256(data).hexdigest())
    (fixture / "storage/originals/40.txt").unlink()
    (fixture / "storage/originals/200.txt").write_bytes(b"other")
    events = []
    result = doctor.doctor(fixture, progress=events.append)
    assert result["checks"]["missing_storage"] == ["storage/originals/40.txt"]
    assert result["checks"]["mismatched_storage"] == ["storage/originals/200.txt"]
    assert any(e["phase"] == "originals" and e["maintenance_detail"]["completed"] == 257 for e in events)


def test_parallel_scan_detects_the_same_fts_and_foreign_key_errors(fixture, monkeypatch):
    with closing(sqlite3.connect(fixture / LIB_DB_NAME)) as conn, conn:
        text = conn.execute("SELECT ocr_text_seg FROM pages WHERE id=1").fetchone()[0]
        conn.execute("INSERT INTO pages_fts(pages_fts,rowid,ocr_text_seg) VALUES('delete',1,?)", (text,))
        conn.execute("UPDATE pages SET source_file_id=999999 WHERE id=3")
    serial = doctor.doctor(fixture)
    monkeypatch.setattr(doctor, "_PARALLEL_THRESHOLD", 1)
    events = []
    parallel = doctor.doctor(fixture, progress=events.append)
    assert not parallel["ok"] and not parallel["checks"]["fts_consistent"]
    assert parallel["checks"]["foreign_key_violations"] == 1
    assert parallel["checks"] == serial["checks"]
    assert [e["completed"] for e in events if e["phase"].startswith("parallel-")] == [1, 2, 3]


def test_parallel_scan_cancellation_unwinds_workers_and_temporary_image(fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "_PARALLEL_THRESHOLD", 1)
    monkeypatch.setenv("SK_TEMP_DIR", str(tmp_path))
    events = []
    def cancel():
        if any(e["phase"] == "parallel-2" for e in events):
            raise ProcessingCancelled("stop")
    with pytest.raises(ProcessingCancelled):
        doctor.doctor(fixture, progress=events.append, cancel=cancel)
    assert not list(tmp_path.glob("shiliao-doctor-*"))
    assert doctor.doctor(fixture)["ok"]
