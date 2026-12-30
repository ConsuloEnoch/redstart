"""Disk estimates are sampled from synthetic volumes and disposable libraries."""
from contextlib import closing
import hashlib
from pathlib import Path

import pytest

from src import backup, capacity, db, jobs, repo
from src.bulk_ingest import bulk_ingest
from src.snapshot_restore import restore_space


def make_library(root):
    conn, _ = db.init_library(root)
    with closing(conn), conn:
        doc = repo.create_document(conn, "合成原件")
        data = b"records"
        rel = "storage/originals/record.txt"
        (root / rel).write_bytes(data)
        repo.add_file(conn, doc, "original", rel, ".txt", hashlib.sha256(data).hexdigest())
    return root


def test_preflight_combines_volumes_and_routes_verification(tmp_path, monkeypatch):
    root = make_library(tmp_path / "original")
    out = tmp_path / "output"
    second = tmp_path / "verify"
    second.mkdir()
    monkeypatch.setenv("SK_TEMP_DIR", str(second))
    def volumes(path):
        return (2, "B:", 3 << 30) if path == second else (1, "A:", 3 << 30)
    monkeypatch.setattr(capacity, "_volume", volumes)
    separate = backup.backup_space(root, out)
    assert len(separate) == 2 and separate[1]["parts"] == {"快照自校验": capacity.database_size(root)}
    monkeypatch.setattr(capacity, "_volume", lambda path: (2,"B:",0) if path == second else (1,"A:",3<<30))
    grouped = backup.backup_space(root, out)
    assert len(grouped) == 1 and grouped[0]["enough"]
    assert grouped[0]["required_bytes"] > 3 * capacity.database_size(root)
    assert set(grouped[0]["parts"]) == {"数据库副本","快照压缩包","快照自校验"}


def test_reject_insufficient_space_preserves_restore_and_existing_backup(tmp_path, monkeypatch):
    root = make_library(tmp_path / "target")
    snap = Path(backup.backup(root)["snapshot"])
    sha = hashlib.sha256(snap.read_bytes()).hexdigest()
    current = (root / db.LIB_DB_NAME).read_bytes()
    before = restore_space(root, snap, pre_backup=True)
    assert "恢复暂存" in before[0]["parts"] and "快照压缩包" in before[0]["parts"]
    monkeypatch.setattr(capacity, "_volume", lambda p:(1, "测试盘", 4096))
    with pytest.raises(OSError, match="测试盘.*快照压缩包.*空间不足"):
        backup.backup(root)
    with pytest.raises(OSError, match="测试盘.*恢复暂存.*空间不足"):
        backup.restore(root, snap)
    assert hashlib.sha256(snap.read_bytes()).hexdigest() == sha
    assert (root / db.LIB_DB_NAME).read_bytes() == current
    assert not list(tmp_path.glob(".shiliao-restore-*"))
    assert not list((root / "backups").glob("*.partial"))


def test_bulk_budget_counts_queued_not_completed_bytes(tmp_path, monkeypatch):
    root = make_library(tmp_path / "target")
    jobs.create_job(root, "ingest", params={"file_progress": [
        {"bytes": 5000, "bytes_done": 1500}, {"bytes": 1000, "bytes_done": 0, "file_id": 7},
    ]})
    source = tmp_path / "import"
    source.mkdir()
    (source / "one.txt").write_text("文字资料", encoding="utf8")
    monkeypatch.setattr(capacity, "_volume", lambda p:(1, "库盘", 1024))
    result = bulk_ingest(root, source, dry_run=True)
    assert result["queued_original_bytes"] == 3500
    assert result["space"][0]["parts"]["在途原件"] == 3500 and not result["space"][0]["enough"]
    with pytest.raises(OSError, match="空间不足"):
        bulk_ingest(root, source, workers=1)
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == 1
