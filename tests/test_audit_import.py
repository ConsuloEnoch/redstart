"""High-volume text ingest. Only isolated synthetic libraries are used."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from src import bulk_ingest, doctor
from src.backup import backup
from src.db import LIB_DB_NAME, connect, init_library
from src.snapshot_verify import verify_backup


@pytest.fixture
def lib(tmp_path, monkeypatch):
    root = tmp_path / 'library'
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    init_library(root)[0].close()
    return root


def cli(*args):
    cp = subprocess.run([sys.executable, "-m", "src.cli", *map(str, args), "--json"],
                        capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"}, timeout=60)
    return cp.returncode, json.loads(cp.stdout)


def corpus(tmp_path, n=2):
    path = tmp_path / 'input.zip'
    with zipfile.ZipFile(path, 'w') as z:
        for i in range(n):
            z.writestr(f"{i}.txt", f"档案第{i}号")
    return path


def original(lib):
    with closing(connect(lib / LIB_DB_NAME)) as c:
        return lib / c.execute("SELECT file_path FROM files ORDER BY id LIMIT 1").fetchone()[0]


def test_directory_original_survives_in_place_changes_and_removal(lib, tmp_path):
    folder = tmp_path / "texts"
    folder.mkdir()
    doc = folder / "one.txt"
    raw = "档案第一版".encode()
    doc.write_bytes(raw)
    bulk_ingest.bulk_ingest(lib, folder, workers=1)
    target = original(lib)
    assert not os.path.samefile(doc, target)
    doc.write_bytes("档案第二版".encode())
    doc.unlink()
    assert target.read_bytes() == raw
    assert doctor.doctor(lib)["ok"]
    assert verify_backup(backup(lib)["snapshot"])["valid"]


def test_existing_bad_storage_is_not_reused_or_removed(lib, tmp_path):
    path = corpus(tmp_path, 1)
    digest = hashlib.sha256("档案第0号".encode()).hexdigest()
    orphan = lib / "storage/derived" / digest[:2] / (digest + ".txt")
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"unexpected")
    with pytest.raises(ValueError, match="摘要"):
        bulk_ingest.bulk_ingest(lib, path, workers=1)
    assert orphan.read_bytes() == b"unexpected"
    with closing(connect(lib / LIB_DB_NAME)) as c:
        assert c.execute("select count(*) from files").fetchone()[0] == 0


def test_explicit_detachment_checks_digest_and_confirmation(lib, tmp_path):
    bulk_ingest.bulk_ingest(lib, corpus(tmp_path, 1), workers=1)
    path = original(lib)
    external = tmp_path / "external.txt"
    os.link(path, external)
    assert doctor.doctor(lib, quick=True)["checks"]["shared_storage_count"] == 1
    preview = doctor.detach_originals(lib)
    assert preview['count'] == 1 and external.samefile(path)
    with pytest.raises(ValueError, match="清单"):
        doctor.detach_originals(lib, "wrong")
    expected = path.read_bytes()
    external.write_bytes(b'changed')
    with pytest.raises(ValueError, match="摘要"):
        doctor.detach_originals(lib, preview['token'])
    external.write_bytes(expected)
    preview = doctor.detach_originals(lib)
    assert doctor.detach_originals(lib, preview["token"])["detached"] == 1
    assert not external.samefile(path)
    external.write_bytes(b'another change')
    assert path.read_bytes() == expected and doctor.doctor(lib)["ok"]


def test_large_quick_detects_page_source_and_orphan_parse(lib, tmp_path, monkeypatch):
    bulk_ingest.bulk_ingest(lib, corpus(tmp_path, 1), workers=1)
    with closing(sqlite3.connect(lib / LIB_DB_NAME)) as c, c:
        c.execute('UPDATE pages SET source_file_id=999999 WHERE id=1')
        c.execute('UPDATE page_parse_results SET page_id=999999 WHERE page_id=1')
    monkeypatch.setattr(doctor, "_LARGE_DB_QUICK_THRESHOLD_BYTES", 1)
    for quick in [True, False]:
        report = doctor.doctor(lib, quick=quick)
        assert not report["ok"] and report["checks"]["foreign_key_violations"] == 2


def test_preview_matches_paging_duplicates_unmatched_and_is_readonly(lib, tmp_path):
    path = tmp_path / 'issues.zip'
    with zipfile.ZipFile(path, 'w') as z:
        for i in range(80):
            z.writestr(f"{i}.txt", f"说明\nPage 1\n甲{i//2}\nPage 2\n乙")
    args = dict(recipe_dict={"page_marker_regex": r"^Page (\d+)$", "rules": [{"regex": "never"}]}, workers=1)
    db = lib / LIB_DB_NAME
    with closing(sqlite3.connect(db)) as c:
        c.execute("PRAGMA journal_mode=DELETE")
    before = db.read_bytes()
    dr = bulk_ingest.bulk_ingest(lib, path, dry_run=True, **args)
    assert dr["unmatched_count"] == 80 and len(dr["unmatched_sample"]) == 20
    assert db.read_bytes() == before
    assert not (lib / (LIB_DB_NAME + "-wal")).exists()
    actual = bulk_ingest.bulk_ingest(lib, path, **args)
    assert (dr["new_files"], dr["duplicate_files"], dr["estimated_pages"]) == (40, 40, 120)
    assert (actual["docs_inserted"], actual["skipped_dup"], actual["pages_inserted"]) == (40, 40, 120)


def test_invalid_text_preflight_and_worker_do_not_install_replacement_chars(lib, tmp_path):
    path = tmp_path / 'issue.txt'
    path.write_bytes('上海关税商报'.encode("gb18030"))
    report = bulk_ingest.preflight_source(path)
    assert report["totalFiles"] == 0 and report["invalidTextCount"] == 1
    assert "UTF-8" in report["excludedSample"][0]["reason"]
    rc, dr = cli("import", lib, "bulk", "--source", path, "--dry-run")
    assert rc == 2 and dr["validation_error_count"] == 1
    result = bulk_ingest.bulk_ingest(lib, path, workers=1)
    assert not result["docs_inserted"] and result["failed_count"] == 1
    path.write_bytes("上海关税商报".encode("utf-8-sig"))
    assert bulk_ingest.bulk_ingest(lib, path, workers=1)["docs_inserted"] == 1
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert conn.execute('select ocr_text from pages').fetchone()[0] == '上海关税商报'


@pytest.mark.parametrize("bad,expected", [(1, 0), (3, 2)])
def test_rollback_tracks_real_job_counts_and_resume(lib, tmp_path, bad, expected):
    z = corpus(tmp_path, 4)
    recipe = {"custom_fields": [{"name": "册数", "kind": "number"}],
              "rules": [{"regex": rf"^{bad}\.txt$", "custom_fields": {"册数": "非法"}}]}
    opt = dict(workers=1, batch_docs=2, recipe_dict=recipe)
    dr = bulk_ingest.bulk_ingest(lib, z, dry_run=True, **opt)
    assert dr["validation_error_count"] == 1
    with pytest.raises(ValueError, match="十进制"):
        bulk_ingest.bulk_ingest(lib, z, **opt)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        job = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
        assert job["done_items"] == conn.execute("select count(*) from documents").fetchone()[0] == expected
        assert job["failed_items"] == 2 and "回滚" in job["note"]
    assert len(list((lib / "storage").rglob("*.txt"))) == expected
    resumed = bulk_ingest.bulk_ingest(lib, z, workers=1)
    assert resumed['skipped_dup'] == expected and resumed['docs_inserted'] == 4-expected


def test_meta_batch_row_validation_and_savepoint(lib, tmp_path):
    bulk_ingest.bulk_ingest(lib, corpus(tmp_path, 3), workers=1,
                            recipe_dict={"custom_fields": [{"name": "册数", "kind": "number"}]})
    patch = tmp_path / "data.jsonl"
    rows = [{"doc_id": 1, "author": "错误", "item_time": "1912", "custom_fields": {"册数": "坏值"}},
            {"doc_id": 2, "author": "异常", "item_time": "1913", "tags": ["触发回滚"]},
            {"doc_id": 3, "author": "已更新", "item_time": "1914", "custom_fields": {"册数": "6"}}]
    patch.write_text("\n".join(map(json.dumps, rows)), encoding='utf-8')
    args = ("import", lib, "meta-batch", "--manifest", patch)
    rc, dr = cli(*args, "--dry-run")
    assert rc == 2 and dr["error_count"] == 1
    with closing(connect(lib / LIB_DB_NAME)) as c, c:
        assert not c.execute("SELECT * FROM document_times").fetchall()
        c.execute("""CREATE TRIGGER audit_bad_tag BEFORE INSERT ON tags BEGIN SELECT RAISE(ABORT,'bad tag'); END""")
    rc, result = cli(*args)
    assert rc == 2 and result["updated"] == 1 and result["error_count"] == 2
    with closing(connect(lib / LIB_DB_NAME)) as c:
        assert [r[0] for r in c.execute('select author from documents order by id')] == [None, None, "已更新"]
        assert [r[0] for r in c.execute('select document_id from document_times')] == [3]


def test_manifest_key_and_target_conflicts_fail_closed(lib, tmp_path):
    for suffix, data in [('csv', 'path,author\na.txt,1\na.txt,2\n'),
                         ('jsonl', '{"path":"a.txt"}\n{"filename":"a.txt"}\n')]:
        f = tmp_path / f'manifest.{suffix}'
        f.write_text(data, encoding='utf-8')
        with pytest.raises(ValueError, match="重复"):
            bulk_ingest.load_manifest(f)
    bulk_ingest.bulk_ingest(lib, corpus(tmp_path), workers=1)
    with closing(connect(lib / LIB_DB_NAME)) as c:
        uid = c.execute("SELECT uuid FROM documents WHERE id=2").fetchone()[0]
    rows = [{"doc_id": 1, "uuid": uid, "author": "甲"},
            {"uuid": "0"*32, "title": "0", "author": "乙"},
            {"match_title": "1", "author": "丙"}, {"doc_id": 2, "author": "丁"}]
    patch = tmp_path / 'changes.jsonl'
    patch.write_text("\n".join(map(json.dumps, rows)), encoding='utf-8')
    rc, report = cli("import", lib, "meta-batch", "--manifest", patch)
    assert rc == 2 and report["updated"] == 0 and report["not_found_count"] == 1 and report["error_count"] == 3
    with closing(connect(lib / LIB_DB_NAME)) as c:
        assert not c.execute("SELECT * FROM documents WHERE author IS NOT NULL").fetchall()


@pytest.mark.parametrize("invalid", ["future", "pending", "hash"])
def test_meta_rejects_bad_schema_before_writing(lib, tmp_path, invalid):
    bulk_ingest.bulk_ingest(lib, corpus(tmp_path), workers=1)
    with closing(connect(lib / LIB_DB_NAME)) as c, c:
        c.execute({"future": "INSERT INTO schema_migrations(version) VALUES(9999)",
                   "pending": "DELETE FROM schema_migrations WHERE version=19",
                   "hash": "UPDATE schema_migrations SET script_sha256='bad' WHERE version=19"}[invalid])
    patch = tmp_path / 'patch.csv'
    patch.write_text("doc_id,author\n1,错误\n", encoding="utf-8")
    for dry in [True, False]:
        with pytest.raises(ValueError, match='结构|摘要'):
            bulk_ingest.bulk_update_metadata(lib, patch, dry_run=dry)
    with closing(connect(lib / LIB_DB_NAME)) as c:
        assert c.execute("SELECT author FROM documents WHERE id=1").fetchone()[0] is None


def test_quick_fk_optimization_matches_native_check_for_every_declared_relation(lib, tmp_path):
    bulk_ingest.bulk_ingest(lib, corpus(tmp_path, 2), workers=1)
    with closing(sqlite3.connect(lib / LIB_DB_NAME)) as c, c:
        c.execute("PRAGMA foreign_keys=OFF")
        c.execute("UPDATE pages SET source_file_id=99999, version_id=99999 WHERE id=1")
        c.execute("UPDATE page_parse_results SET page_id=88888 WHERE page_id=1")
        c.execute("UPDATE page_source_links SET page_id=99999,file_id=99999 WHERE page_id=2")
        c.execute("UPDATE edition_parts SET hash='missing'")
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        expected = c.execute("PRAGMA foreign_key_check").fetchall()
        assert len(expected) >= 7
        assert doctor._large_quick_fk_check(c, tables) == len(expected)
        c.execute("DROP INDEX idx_parse_page")
        c.execute("DROP INDEX idx_pages_id_doc")
        assert doctor._large_quick_fk_check(c, tables) == len(expected)


def test_legacy_text_reader_and_bulk_share_strict_decoder(tmp_path):
    from src.ingest import read_text_pages
    path = tmp_path / "text.txt"
    path.write_bytes("上海关税商报".encode("gb18030"))
    with pytest.raises(ValueError, match="UTF-8"):
        read_text_pages(path)
    path.write_bytes("甲\r\n乙\f丙".encode("utf-8-sig"))
    assert read_text_pages(path) == ["甲\n乙", "丙"]


def test_resume_refuses_changed_registered_file_without_replacing_it(lib, tmp_path):
    source = corpus(tmp_path, 1)
    bulk_ingest.bulk_ingest(lib, source, workers=1)
    target = original(lib)
    target.write_bytes(b"changed after first import")
    assert bulk_ingest.bulk_ingest(lib, source, dry_run=True)["validation_error_count"] == 1
    result = bulk_ingest.bulk_ingest(lib, source, workers=1)
    assert result["status"] == "failed" and result["skipped_dup"] == 0
    assert result["failed_count"] == 1 and target.read_bytes() == b"changed after first import"
