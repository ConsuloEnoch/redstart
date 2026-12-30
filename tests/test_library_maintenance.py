"""Maintenance regressions on disposable data. Never use the configured library."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from src import repo
from src.backup import backup, restore
from src.db import init_library, LIB_DB_NAME
from src.doctor import doctor
from src.maintenance_gate import access, disjoint, journal_path
from src.snapshot_verify import SnapshotError


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "合成资料库"
    conn, _ = init_library(root)
    with closing(conn), conn:
        doc = repo.create_document(conn, "临时文献")
        rel = "storage/originals/record.txt"
        data = b"sample-A"
        (root / rel).write_bytes(data)
        fid = repo.add_file(conn, doc, "original", rel, ".txt", hashlib.sha256(data).hexdigest())
        conn.execute("INSERT INTO pages(document_id,source_file_id,page_no,ocr_text_seg) VALUES(?,?,1,'river')", (doc, fid))
    return root


def test_restore_rejects_ordinary_directory_before_any_write(library, tmp_path):
    target = tmp_path / "ordinary"
    (target / "storage").mkdir(parents=True)
    marker = target / "storage" / "keep.txt"
    marker.write_bytes(b"unchanged")
    snap = backup(library)["snapshot"]
    with pytest.raises(ValueError, match="非空目录"):
        restore(target, snap)
    cli = subprocess.run([sys.executable, "-m", "src.cli", "restore", str(target), snap], capture_output=True)
    assert cli.returncode != 0
    assert {p.relative_to(target).as_posix() for p in target.rglob("*")} == {"storage", "storage/keep.txt"}
    assert marker.read_bytes() == b"unchanged"


def test_different_bytes_at_same_path(library):
    (library / "storage/originals/record.txt").write_bytes(b"sample-B")
    report = doctor(library)
    assert not report["ok"] and report["checks"]["mismatched_storage"] == ["storage/originals/record.txt"]
    with pytest.raises(SnapshotError) as error:
        backup(library)
    assert error.value.checks == {"archive_intact": True, "originals_match": False, "restorable": False}
    assert not list((library / "backups").glob("*.zip*"))


def test_restore_damaged_library_to_new_destination(library, tmp_path):
    snap = backup(library)["snapshot"]
    (library / "storage/originals/record.txt").unlink()
    with pytest.raises(ValueError, match="可恢复到新目录"):
        restore(library, snap)
    new = tmp_path / "新库"
    assert restore(new, snap)["restored"]
    assert (new / "storage/originals/record.txt").read_bytes() == b"sample-A"
    assert not (library / "storage/originals/record.txt").exists()


def test_doctor_external_fts_and_chunk_vector(library):
    with closing(sqlite3.connect(library / LIB_DB_NAME)) as c, c:
        c.execute("INSERT INTO pages_fts(pages_fts,rowid,ocr_text_seg) VALUES('delete',1,'river')")
        c.execute("INSERT INTO text_chunk_sets(id,document_id,source_file_id,space_id,scope_json,recipe_json,source_manifest_json) VALUES('set',1,1,'s','{}','{}','{}')")
        c.execute("INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash) VALUES('c','set',0,'river','hash')")
        c.execute("INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES('c','s',2,?)", (bytes(4),))
    deep = doctor(library)
    assert not deep["ok"] and deep["checks"]["fts_consistent"] is False
    assert deep["checks"]["bad_chunk_vectors"] == 1
    quick = doctor(library, quick=True)
    assert "fts_consistency" in quick["not_checked"] and quick["checks"]["bad_chunk_vectors"] == 1
    assert "fts_consistent" not in quick["checks"]


def test_cli_doctor_missing_path_is_readonly(tmp_path):
    target = tmp_path / "missing"
    result = subprocess.run([sys.executable, "-m", "src.cli", "doctor", str(target), "--json", "--quick"], capture_output=True)
    assert result.returncode == 2 and not target.exists()


def test_wal_commit_visible_and_quiescent_copy_no_source_sidecars(library, tmp_path):
    private = tmp_path / "read-only-fixture"
    private.mkdir()
    with closing(sqlite3.connect(library / LIB_DB_NAME)) as c:
        c.execute("PRAGMA wal_autocheckpoint=0")
        c.execute("INSERT INTO documents(title) VALUES('WAL commit')")
        c.commit()
        assert doctor(library, quick=True)["checks"]["counts"]["documents"] == 2
        for name in (LIB_DB_NAME, LIB_DB_NAME + "-wal"):
            shutil.copyfile(library / name, private / name)
    if os.name == "nt":
        assert doctor(private)["checks"]["counts"]["documents"] == 2
        assert {p.name for p in private.iterdir()} == {LIB_DB_NAME, LIB_DB_NAME + "-wal"}


def test_gate_across_runtime_profiles(library, tmp_path):
    other = dict(os.environ, SK_RUNTIME_DIR=str(tmp_path / "other-profile"))
    code = ("from pathlib import Path\nfrom src.maintenance_gate import access,LibraryBusyError\nimport sys\n"
            "try:\n with access(Path(sys.argv[1]),timeout=0): sys.exit(0)\nexcept LibraryBusyError: sys.exit(7)")
    def run():
        return subprocess.run([sys.executable, "-c", code, str(library)], env=other).returncode
    with access(library, exclusive=True):
        assert run() == 7
    assert run() == 0


def test_disjoint_final_paths(library, tmp_path):
    disjoint(library, tmp_path / (library.name + "-copy"))
    for destination in (library, library / "archive", tmp_path):
        with pytest.raises(ValueError):
            disjoint(library, destination)


def test_interrupted_restore_rolls_back_injected_exchange_failure(library, tmp_path, monkeypatch):
    snap = backup(library)["snapshot"]
    with closing(sqlite3.connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE documents SET title='before exchange'")
    rename = Path.rename
    def fail_once(path, target):
        if path.parent.name == "next" and path.name == "storage":
            raise PermissionError("fixture: held storage")
        return rename(path, target)
    monkeypatch.setattr(Path, "rename", fail_once)
    with pytest.raises(PermissionError):
        restore(library, snap)
    with closing(sqlite3.connect(library / LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT title FROM documents").fetchone()[0] == "before exchange"
    assert not journal_path(library).exists()
