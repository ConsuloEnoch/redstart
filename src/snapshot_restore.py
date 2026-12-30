"""Recoverable exchange of the managed contents of a library."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tomllib
import zipfile

from .backup import backup, backup_space, _db_stats
from .capacity import plan_space, require_space
from .config import save_config
from .db import LIB_DB_NAME, connect, init_library
from .library_inspection import target_kind, validate_schema
from .maintenance_gate import access, is_reparse, journal_path
from .snapshot_verify import BACKUP_DIR, REDACTED_CONFIG, SECRET_PATHS, SnapshotError, verify_into, _members


def write_record(path, record):
    tmp = path.with_name(path.name + ".partial-" + secrets.token_hex(6))
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _checked_root(root):
    for name in (LIB_DB_NAME, "storage", "backups", "config.toml", "consume", "failed"):
        path = root / name
        if path.is_symlink() or path.exists() and is_reparse(path):
            raise ValueError(f"恢复目标的受管路径使用重解析点：{name}")


def _checkpoint(root):
    with closing(connect(root / LIB_DB_NAME)) as conn:
        if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise ValueError("资料库仍被占用，尚未进入交换阶段")


def _finish(root, work, rec):
    if rec["phase"] == "swapping":
        for name in reversed(rec["install"]):
            installed, staged = root / name, work / "next" / name
            if not staged.exists() and installed.exists():
                installed.rename(staged)
        for name in rec["existing"]:
            saved = work / "old" / name
            if saved.exists():
                saved.rename(root / name)
        if rec["created_root"] and root.is_dir() and not any(root.iterdir()):
            root.rmdir()
    elif rec["phase"] == "committed":
        # Only remove the former database's derived files after the exchange.
        # Recovery of an interrupted swap must keep its original index.
        from .vector_acceleration import discard_indexes
        discard_indexes(root)
    journal_path(root).unlink()
    shutil.rmtree(work, ignore_errors=True)


def recover_restore(root):
    root = Path(root).resolve()
    marker = journal_path(root)
    if not marker.exists():
        return False
    if is_reparse(marker):
        raise ValueError("库维护记录路径无效")
    rec = json.loads(marker.read_text(encoding="utf-8"))
    allowed = {LIB_DB_NAME, LIB_DB_NAME + "-wal", LIB_DB_NAME + "-shm", "storage", "config.toml", "consume", "failed"}
    token = rec.get("token", "")
    if (rec.get("operation") != "restore" or rec.get("target") != str(root) or not re.fullmatch("[0-9a-f]{32}", token)
            or rec.get("phase") not in ("swapping", "committed")
            or not set(rec.get("install", []) + rec.get("existing", [])) <= allowed):
        raise ValueError("维护记录无效或属于其他操作，请核对其源和目标")
    work = root.parent / (".shiliao-restore-" + token)
    if any(not p.is_dir() or is_reparse(p) for p in (work, work / "next", work / "old")):
        raise ValueError("缺少恢复交换所需的暂存目录")
    st = root.stat()
    if [st.st_dev, st.st_ino] != rec.get("directory"):
        raise ValueError("待恢复的目标目录身份已改变，已保留暂存材料")
    _checked_root(root)
    _finish(root, work, rec)
    return True


def _stage_config(root, stage):
    current = {}
    if (root / "config.toml").is_file():
        current = tomllib.loads((root / "config.toml").read_text(encoding="utf-8"))
    redacted = stage / REDACTED_CONFIG
    if not (redacted.is_file() or current):
        return
    cfg = tomllib.loads(redacted.read_text(encoding="utf-8")) if redacted.is_file() else current
    for section, key in SECRET_PATHS:
        secret = (current.get(section) or {}).get(key)
        if secret:
            cfg.setdefault(section, {})[key] = secret
    save_config(stage, cfg)


def _exchange(root, work, identity, committing):
    stage, old = work / "next", work / "old"
    install = [LIB_DB_NAME, "storage"]
    if (stage / "config.toml").exists():
        install.append("config.toml")
    install.extend(name for name in ("consume", "failed") if not (root / name).exists())
    existing = [name for name in (*install, LIB_DB_NAME + "-wal", LIB_DB_NAME + "-shm") if (root / name).exists()]
    if committing:
        committing()
    root.mkdir(exist_ok=True)
    st = root.stat()
    rec = {"operation": "restore", "target": str(root), "directory": [st.st_dev, st.st_ino],
           "token": work.name.removeprefix(".shiliao-restore-"), "phase": "swapping",
           "created_root": identity[0] == "new", "existing": existing, "install": install}
    write_record(journal_path(root), rec)
    try:
        for name in existing:
            (root / name).rename(old / name)
        for name in install:
            (stage / name).rename(root / name)
        rec["phase"] = "committed"
        write_record(journal_path(root), rec)
    except BaseException:
        rec["phase"] = "swapping"
        _finish(root, work, rec)
        raise
    _finish(root, work, rec)


def restore_space(root, snapshot, *, pre_backup, cancel=None):
    root = Path(root)
    try:
        with zipfile.ZipFile(snapshot) as archive:
            entries = _members(archive)
    except (ValueError, zipfile.BadZipFile) as exc:
        raise SnapshotError(str(exc), {"archive_intact": False, "originals_match": None, "restorable": False}) from exc
    staged = sum(item.file_size for item in entries.values())
    extra = [(root.parent, "恢复暂存", staged)]
    if pre_backup:
        return backup_space(root, root / BACKUP_DIR / "pre_restore", extra=extra, cancel=cancel)
    return plan_space(*extra)


def restore_snapshot(library, snapshot, *, pre_backup=True, cancel=None, committing=None):
    root = Path(library).absolute()
    if root.is_symlink() or root.exists() and is_reparse(root):
        raise ValueError("恢复目标不能使用重解析点")
    if journal_path(root).exists():
        with access(root, exclusive=True, recovery=True):
            recover_restore(root)
    identity = target_kind(root)
    root = root.resolve()
    with access(root, exclusive=True):
        if target_kind(root) != identity:
            raise ValueError("恢复目标已改变，请重新选择")
        _checked_root(root)
        space = restore_space(root, snapshot, pre_backup=pre_backup and identity[0] == "library", cancel=cancel)
        require_space(space)
        root.parent.mkdir(parents=True, exist_ok=True)
        work = root.parent / (".shiliao-restore-" + secrets.token_hex(16))
        work.mkdir()
        stage = work / "next"
        stage.mkdir()
        (work / "old").mkdir()
        pre_path = None
        try:
            verified = verify_into(snapshot, stage, extract=True, cancel=cancel)
            _stage_config(root, stage)
            conn, ran = init_library(stage, backup_before_migrate=False, _locked=True)
            with closing(conn):
                validate_schema(conn)
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vector_index_generation'").fetchone():
                    with conn:
                        conn.execute("DELETE FROM vector_index_generation")
                if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("迁移后的数据库完整性失败")
            stats = _db_stats(stage / LIB_DB_NAME)
            if identity[0] == "library":
                if pre_backup:
                    try:
                        pre_path = backup(root, root / BACKUP_DIR / "pre_restore", note="恢复前自动备份", cancel=cancel)["snapshot"]
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        raise ValueError(f"恢复前备份失败，原库仍在原位置。可恢复到新目录。{exc}") from exc
                from .library_lock import library_lock
                with library_lock(root,timeout=0):
                    _checkpoint(root)
            if target_kind(root) != identity:
                raise ValueError("恢复目标在准备期间发生变化")
            if cancel:
                cancel()
            _exchange(root, work, identity, committing)
        finally:
            if not journal_path(root).exists() and work.exists():
                shutil.rmtree(work)
    return {"restored": True, "library": str(root), "snapshot": str(snapshot), "pre_restore_backup": pre_path,
            "migrations_applied_after_restore": ran, "stats": stats, "space": space,
            "verification": {"format_version": verified["format_version"], "warnings": verified["warnings"]},
            "redacted_keys": verified["manifest"].get("redacted_keys", [])}
