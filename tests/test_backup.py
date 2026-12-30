"""备份 / 恢复测试：快照生成、manifest、误删后恢复、恢复前自动备份。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.backup import backup, read_manifest, restore, verify_backup
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.mock import MockEngine
from src.search import search
from src.version import __version__


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _seed(library: Path) -> None:
    p = library / "consume" / "申報樣例_001.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"fake-image-bytes-1")
    ingest(library, MockEngine())


def _doc_count(library: Path) -> int:
    conn = connect(library / LIB_DB_NAME)
    n = conn.execute("SELECT COUNT(*) c FROM documents").fetchone()["c"]
    conn.close()
    return n


def test_backup_creates_snapshot_with_manifest(library: Path):
    _seed(library)
    result = backup(library, note="验收前")
    snap = Path(result["snapshot"])
    assert snap.exists()
    assert snap.parent == library / "backups"

    m = read_manifest(snap)
    assert m["app_version"] == __version__
    assert m["documents"] == 1
    assert m["schema_version"] == 19
    assert m["note"] == "验收前"
    # 快照内容：一致性数据库 + storage + 脱敏配置；代码由 Git 标签/bundle 负责
    import zipfile
    with zipfile.ZipFile(snap) as zf:
        names = set(zf.namelist())
    assert LIB_DB_NAME in names
    assert "config.redacted.toml" in names
    assert any(n.startswith("storage/") for n in names)
    # 排除项不进快照
    assert not any(n.startswith(("consume/", "failed/", "export/", "backups/")) for n in names)
    assert verify_backup(snap)["valid"] is True


def test_backup_names_are_unique_and_config_is_redacted(library: Path):
    (library / "config.toml").write_text(
        '[llm]\napi_key="secret"\nmodel="m"\n'
        '[bookmeta]\ngoogle_books_api_key="also-secret"\n', encoding="utf-8")
    a = backup(library)["snapshot"]
    b = backup(library)["snapshot"]
    assert a != b
    import zipfile
    with zipfile.ZipFile(a) as zf:
        cfg = zf.read("config.redacted.toml").decode("utf-8")
    assert "secret" not in cfg
    assert 'api_key = ""' in cfg


def test_verify_rejects_path_traversal(library: Path, tmp_path: Path):
    import json
    import zipfile
    bad = tmp_path / "traversal.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("manifest.json", json.dumps({}))
        zf.writestr("../escape", b"x")
        zf.writestr("library.sqlite3", b"not-db")
    with pytest.raises(ValueError, match="不安全路径"):
        verify_backup(bad)


def test_verify_rejects_member_hash_tamper(library: Path, tmp_path: Path):
    import zipfile
    snap = Path(backup(library)["snapshot"])
    bad = tmp_path / "tampered.zip"
    with zipfile.ZipFile(snap) as src, zipfile.ZipFile(bad, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "config.redacted.toml":
                data += b"# tampered\n"
            dst.writestr(info.filename, data)
    with pytest.raises(ValueError, match="大小不一致|哈希不一致"):
        verify_backup(bad)


def test_restore_applies_redacted_config_but_preserves_target_secrets(
        library: Path, tmp_path: Path):
    from src.config import load_config
    (library / "config.toml").write_text(
        '[llm]\nmodel="snapshot-model"\napi_key="source-secret"\n'
        '[bookmeta]\ngoogle_books_api_key="source-google"\n', encoding="utf-8")
    snap = backup(library)["snapshot"]
    target = tmp_path / "target"
    conn, _ = init_library(target)
    conn.close()
    (target / "config.toml").write_text(
        '[llm]\nmodel="target-model"\napi_key="target-secret"\n'
        '[bookmeta]\ngoogle_books_api_key="target-google"\n', encoding="utf-8")
    restore(target, snap, pre_backup=False)
    cfg = load_config(target)
    assert cfg["llm"]["model"] == "snapshot-model"
    assert cfg["llm"]["api_key"] == "target-secret"
    assert cfg["bookmeta"]["google_books_api_key"] == "target-google"


def test_restore_recovers_deleted_docs_and_files(library: Path):
    _seed(library)
    result = backup(library)
    snap = result["snapshot"]

    # 破坏：删掉全部史料（级联清库）+ 抹掉 storage
    from src.delete import delete_document
    delete_document(library, 1)
    (library / "storage").exists() and __import__("shutil").rmtree(library / "storage")
    assert _doc_count(library) == 0

    r = restore(library, snap)
    assert r["restored"] is True
    assert r["pre_restore_backup"] is not None  # 恢复前自动备份
    assert _doc_count(library) == 1
    assert (library / "storage" / "originals").is_dir()
    # 检索能力随库恢复
    assert len(search(library, "关键")) >= 1


def test_restore_to_fresh_directory(library: Path, tmp_path: Path):
    _seed(library)
    snap = backup(library)["snapshot"]

    fresh = tmp_path / "新库"
    r = restore(fresh, snap)
    assert r["restored"] is True
    assert r["pre_restore_backup"] is None  # 空目录恢复无需恢复前备份
    assert _doc_count(fresh) == 1
    # 子目录补齐
    for sub in ("consume", "failed", "storage/originals"):
        assert (fresh / sub).is_dir()


def test_restore_rejects_invalid_snapshot(library: Path, tmp_path: Path):
    fake = tmp_path / "fake.zip"
    import zipfile
    with zipfile.ZipFile(fake, "w") as zf:
        zf.writestr("hello.txt", "not a snapshot")
    with pytest.raises(ValueError):
        restore(library, fake)
