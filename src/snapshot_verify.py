"""Validate a snapshot and optionally stage the verified bytes for restore."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import tomllib
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path

from .db import LIB_DB_NAME, run_migrations
from .library_inspection import latest_schema, safe_relative, validate_schema
from .maintenance_progress import cancellable_sql, tune_verification
from .model_access.contracts import ProcessingCancelled
from .version import __version__

BACKUP_DIR = "backups"
FORMAT_VERSION = 2
MAX_UNCOMPRESSED_BYTES = 2 * 1024**4
PARALLEL_CHECK_BYTES = 128 << 20
REDACTED_CONFIG = "config.redacted.toml"
SECRET_PATHS = (("llm", "api_key"), ("bookmeta", "google_books_api_key"))


class SnapshotError(ValueError):
    def __init__(self, message, checks):
        super().__init__(message)
        self.checks = dict(checks)


def _members(archive):
    infos, folded, total = {}, set(), 0
    for entry in archive.infolist():
        name = entry.filename
        try:
            rel = safe_relative(name.rstrip("/"))
        except ValueError as exc:
            raise ValueError(f"快照含不安全路径：{name!r}") from exc
        key = rel.as_posix().casefold()
        if "\\" in name or key in folded:
            raise ValueError(f"快照含重复或不安全路径：{name!r}")
        folded.add(key)
        total += entry.file_size
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("快照解压后体积超过上限")
        infos[name] = entry
    return infos


def _manifest(archive):
    if "manifest.json" not in archive.namelist():
        raise ValueError("快照缺少 manifest.json")
    if archive.getinfo("manifest.json").file_size > 64 << 20:
        raise ValueError("快照清单过大")
    value = json.loads(archive.read("manifest.json").decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("快照清单无效")
    return value


def read_manifest(snapshot):
    with zipfile.ZipFile(snapshot) as archive:
        return _manifest(archive)


def _version_key(value):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?", str(value))
    if not match:
        raise ValueError(f"无法识别快照程序版本：{value}")
    a, b, c, phase, num = match.groups()
    return int(a), int(b), int(c), {"a": 0, "b": 1, "rc": 2, None: 3}[phase], int(num or 0)


def _integrity(conn):
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("快照数据库完整性失败")


def _foreign_keys(conn):
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("快照数据库存在外键违规")


def _parallel_checks(jobs, database, cancel):
    """Only run on the private, closed and hash-verified upgrade image."""
    pool = jobs.enter_context(ThreadPoolExecutor(max_workers=2, thread_name_prefix="snapshot-check"))
    stopped = threading.Event()
    # If a later member fails, interrupt outstanding SQL before joining workers.
    jobs.callback(stopped.set)

    def check():
        if stopped.is_set():
            raise ProcessingCancelled("快照校验已中止")
        if cancel:
            cancel()

    def run(probe):
        # SQLite 3.45 skips CHECK constraints in integrity_check for mode=ro
        # and immutable images. Forbid writes on the connection instead.
        uri = database.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True)) as db, cancellable_sql(db, check):
            db.execute("PRAGMA query_only=ON")
            tune_verification(db)
            probe(db)

    return pool.submit(run, _integrity), pool.submit(run, _foreign_keys)


def _scan(archive, entries, manifest, stage, extract, cancel, progress, upgrade, jobs):
    fmt = manifest.get("format_version", 1)
    if type(fmt) is not int or fmt not in (1, FORMAT_VERSION):
        raise ValueError("程序不支持此快照格式")
    if LIB_DB_NAME not in entries:
        raise ValueError("快照缺少数据库")
    declared = manifest.get("members", {})
    if fmt == 2 and (not isinstance(declared, dict) or REDACTED_CONFIG not in declared
                     or set(entries) != {"manifest.json", *declared}):
        raise ValueError("快照成员集合与清单不一致")
    needed = sum(i.file_size for k, i in entries.items() if extract or k in (LIB_DB_NAME, REDACTED_CONFIG))
    if shutil.disk_usage(stage).free < needed:
        raise OSError("暂存目录空间不足")
    digests = {}
    total = sum(i.file_size for k, i in entries.items() if k != "manifest.json" and not i.is_dir())
    scanned = 0
    readers = ()
    if upgrade is not None:
        upgrade.plan(verify=total, database=entries[LIB_DB_NAME].file_size)
        upgrade.detail(completed=0, total=total, unit="bytes")
    if progress:
        progress.detail("核对快照成员和内容摘要", 0, total, "bytes", force=True)
    for name, info in entries.items():
        if name == "manifest.json" or info.is_dir():
            continue
        keep = name in (LIB_DB_NAME, REDACTED_CONFIG) or extract and name.startswith("storage/")
        digest = hashlib.sha256()
        with ExitStack() as stack:
            stream = stack.enter_context(archive.open(info))
            output = None
            if keep:
                path = stage / safe_relative(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                output = stack.enter_context(path.open("xb"))
            for block in iter(lambda: stream.read(1 << 20), b""):
                if cancel:
                    cancel()
                digest.update(block)
                scanned += len(block)
                if upgrade is not None:
                    upgrade.detail(completed=scanned, total=total, unit="bytes")
                if progress:
                    progress.detail("核对快照成员和内容摘要", scanned, total, "bytes")
                if output:
                    output.write(block)
        digests[name] = digest.hexdigest()
        if fmt == 2:
            meta = declared[name]
            if not isinstance(meta, dict) or meta.get("size") != info.file_size:
                raise ValueError(f"快照成员大小不一致：{name}")
            if digests[name] != meta.get("sha256"):
                raise ValueError(f"快照成员哈希不一致：{name}")
            if (upgrade is not None and not extract and name == LIB_DB_NAME
                    and info.file_size >= PARALLEL_CHECK_BYTES):
                readers = _parallel_checks(jobs, stage / LIB_DB_NAME, cancel)
    if fmt == 2:
        cfg = tomllib.loads((stage / REDACTED_CONFIG).read_text(encoding="utf-8"))
        if any((cfg.get(section) or {}).get(key) for section, key in SECRET_PATHS):
            raise ValueError("快照配置未脱敏")
    return fmt, digests, readers


def verify_into(snapshot, stage, *, extract=False, cancel=None, progress=None, upgrade=None):
    snap = Path(snapshot)
    checks = {"archive_intact": None, "originals_match": None, "restorable": False}
    try:
        with ExitStack() as jobs, zipfile.ZipFile(snap) as archive:
            entries = _members(archive)
            manifest = _manifest(archive)
            fmt, digests, readers = _scan(archive, entries, manifest, stage, extract, cancel, progress,
                                          upgrade, jobs)
            if upgrade is not None:
                upgrade.step("integrity", "检查数据库完整性与外键")
            for reader in readers:
                reader.result()
        with closing(sqlite3.connect(stage / LIB_DB_NAME)) as conn, cancellable_sql(conn, cancel):
            tune_verification(conn)
            if not readers:
                if progress:
                    progress.detail("校验快照数据库完整性", force=True)
                _integrity(conn)
                if progress:
                    progress.detail("核对快照外键和原件记录", force=True)
                _foreign_keys(conn)
            checks["archive_intact"] = True
            if upgrade is not None:
                upgrade.step("rehearse", "核对原件记录并试运行升级")
            for seq, (path, expected) in enumerate(conn.execute("SELECT file_path, content_hash FROM files")):
                if cancel and seq % 128 == 0:
                    cancel()
                name = safe_relative(path).as_posix()
                if not name.startswith("storage/") or digests.get(name) != expected:
                    checks["originals_match"] = False
                    raise ValueError(f"快照缺少登记原件或与入库摘要不一致：{name}")
            checks["originals_match"] = True
            conn.row_factory = sqlite3.Row
            schema = validate_schema(conn, allow_pending=True)
            applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
            pending = sorted(set(range(1, latest_schema() + 1)) - applied)
            if manifest.get("schema_version", schema) != schema:
                raise ValueError("快照清单与数据库实际结构版本不符")
            if pending and not extract:
                run_migrations(conn)
                validate_schema(conn)
        if manifest.get("app_version") and _version_key(manifest["app_version"]) > _version_key(__version__):
            raise ValueError("快照由更高版本程序创建，请使用对应版本恢复")
        checks["restorable"] = True
        return {"valid": True, "snapshot": str(snap), "format_version": fmt, "manifest": manifest,
                "warnings": [] if fmt == 2 else ["旧快照无完整成员哈希清单，已核对 CRC 和登记原件摘要"],
                "checks": checks, "schema_version": schema, "target_schema": latest_schema(), "pending_migrations": pending,
                "members": len(entries), "bytes": snap.stat().st_size}
    except ProcessingCancelled:
        raise
    except (ValueError, TypeError, KeyError, zipfile.BadZipFile, sqlite3.Error) as exc:
        if checks["archive_intact"] is None:
            checks["archive_intact"] = False
        raise SnapshotError(str(exc), checks) from exc


def verify_backup(snapshot, *, cancel=None, progress=None, temp_parent=None, outside=None, upgrade=None):
    if upgrade is not None:
        upgrade.step("verify", "回读快照并核对文件")
    snap = Path(snapshot)
    needed = 0
    try:
        with zipfile.ZipFile(snap) as archive:
            if LIB_DB_NAME in archive.namelist():
                needed = archive.getinfo(LIB_DB_NAME).file_size
    except (OSError, zipfile.BadZipFile):
        needed = 0
    stage_parent = None
    candidates: list[Path] = []
    env_dir = os.environ.get("SK_TEMP_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(Path(tempfile.gettempdir()))
    if snap.parent.is_dir():
        candidates.append(snap.parent)
    if temp_parent is not None:
        candidates = [Path(temp_parent)]
    if outside is not None:
        candidates = [p for p in candidates if not p.resolve().is_relative_to(outside.resolve())]
        candidates.append(outside.resolve().parent)
    margin = needed if temp_parent is not None else needed + (256 << 20)
    for cand in candidates:
        try:
            if cand.is_dir() and shutil.disk_usage(cand).free >= margin:
                stage_parent = cand
                break
        except OSError:
            continue
    if (temp_parent is not None or outside is not None) and stage_parent is None:
        raise OSError(f"快照自校验暂存盘空间不足，至少需要 {needed:,} 字节")
    kwargs = {"dir": str(stage_parent)} if stage_parent is not None else {}
    with tempfile.TemporaryDirectory(prefix="snapshot-verify-", **kwargs) as tmp:
        return verify_into(snapshot, Path(tmp), cancel=cancel, progress=progress, upgrade=upgrade)
