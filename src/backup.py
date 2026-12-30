"""带哈希校验的整库快照与可回滚恢复。"""
from __future__ import annotations

import copy
from contextlib import ExitStack, closing
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .config import _toml_value, load_config, save_config
from .capacity import backup_plan, require_space
from .db import LIB_DB_NAME
from .library_lock import library_lock
from .library_inspection import readonly_database, library_file_info, managed_files, snapshot_source
from .maintenance_gate import is_reparse
from .log import get_logger
from .version import __version__
from .snapshot_verify import BACKUP_DIR, FORMAT_VERSION, REDACTED_CONFIG, SECRET_PATHS, read_manifest, verify_backup

_log = get_logger()

# Already compressed containers are expensive to deflate again. ZIP_STORED
# keeps the same ZIP64, CRC, manifest and independent SHA-256 verification.
_COMPRESSED = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".jp2", ".djvu",
               ".zip", ".gz", ".epub", ".docx", ".xlsx", ".mp3", ".mp4"}


def _stored(name):
    return os.path.splitext(name)[1].lower() in _COMPRESSED


def _git_commit() -> str | None:
    explicit = os.environ.get("SK_BUILD_COMMIT", "").strip()
    if explicit:
        return explicit
    git = Path(__file__).resolve().parent.parent / ".git"
    try:
        raw = (git / "HEAD").read_text(encoding="ascii").strip()
        if raw.startswith("ref: "):
            return (git / raw[5:]).read_text(encoding="ascii").strip()
        return raw
    except OSError:
        return None


def _db_stats(db_path: Path) -> dict:
    with closing(sqlite3.connect(str(db_path))) as conn:
        return _counts(conn)


def _counts(conn):
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    n_pages = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    n_files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    return {"documents": n_docs, "pages": n_pages, "files": n_files,
            "schema_version": ver}


def _sqlite_copy(source: Path, target: Path, cancel=None, upgrade=None) -> None:
    with readonly_database(source.parent) as src, closing(sqlite3.connect(target)) as dst:
        def copied(status, remaining, total):
            if cancel:
                cancel()
            if upgrade and total > 0:
                upgrade.detail(completed=(total - remaining) * page_size, total=total * page_size, unit="bytes")

        page_size = src.execute("PRAGMA page_size").fetchone()[0]
        src.backup(dst, pages=1024, progress=copied if cancel or upgrade else None)


def _snapshot_image(root, target, handles, cancel, upgrade):
    if upgrade:
        upgrade.step("prepare", "准备数据库一致性快照")
        # Only stream a frozen, standalone image. Keep its freeze and SQLite
        # reader alive until the database member is closed. A live writer or
        # even a frozen, non-empty WAL requires SQLite's committed view.
        live, files = handles.enter_context(snapshot_source(root))
        if live is None and len(files) == 1:
            image = files[0]
            uri = image.resolve().as_uri() + "?mode=ro&immutable=1"
            reader = handles.enter_context(closing(sqlite3.connect(uri, uri=True)))
            return image, _counts(reader)
        handles.close()
    _sqlite_copy(root / LIB_DB_NAME, target, cancel, upgrade)
    return target, _db_stats(target)


def _config_text(cfg: dict) -> str:
    known = ("llm", "embed", "rag", "cite", "bookmeta")
    order = [n for n in known if n in cfg] + [n for n in cfg if n not in known]
    lines = ["# 水渠（Redstart）快照中的脱敏配置",
             "# API key 已移除；恢复后需重新配置或沿用目标库现有密钥。", ""]
    for name in order:
        values = cfg.get(name)
        if not isinstance(values, dict):
            continue
        lines.append(f"[{name}]")
        for key, value in values.items():
            if value is not None:
                lines.append(f"{key} = {_toml_value(value)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _redacted_config(library: Path) -> bytes:
    cfg = copy.deepcopy(load_config(library))
    for section, key in SECRET_PATHS:
        if isinstance(cfg.get(section), dict):
            cfg[section][key] = ""
    return _config_text(cfg).encode("utf-8")


def _storage_sizes(root, cancel=None, upgrade=None):
    dirs = set()
    items = []
    for path in managed_files(root / "storage", cancel):
        relative = path.relative_to(root).as_posix()
        _, info = library_file_info(root, relative, verified_dirs=dirs)
        if info is None:
            raise ValueError("清点期间原件发生变化，请重新检查")
        items.append((relative, info.st_size))
        if upgrade and len(items) % 64 == 0:
            upgrade.detail(completed=len(items), unit="items")
    if upgrade:
        upgrade.detail(completed=len(items), unit="items", force=True)
    return sorted(items)


def backup_space(root, out_dir=None, *, extra=(), cancel=None):
    root = Path(root)
    out = Path(out_dir) if out_dir else root / BACKUP_DIR
    return backup_plan(root, out, _storage_sizes(root, cancel), extra=extra)[0]


def backup(library: str | Path, out_dir: str | Path | None = None, *,
           note: str | None = None, progress=None, cancel=None, _locked: bool = False,
           upgrade=None) -> dict:
    """生成格式 v2 快照；写完并自校验后才从 .partial 原子改名。"""
    root = Path(library)
    if not (root / LIB_DB_NAME).is_file():
        raise FileNotFoundError(f'未找到 {root / LIB_DB_NAME}，无库可备份')
    if not _locked:
        with library_lock(root):
            return backup(root, out_dir, note=note, progress=progress, cancel=cancel,
                          _locked=True, upgrade=upgrade)

    out = Path(out_dir) if out_dir else root / BACKUP_DIR
    if out.resolve().is_relative_to((root / 'storage').resolve()):
        raise ValueError('快照输出不能位于 storage 内')
    for path in (root / 'backups', root / 'storage', root / 'config.toml', out):
        if path.is_symlink() or path.exists() and is_reparse(path):
            raise ValueError('快照路径不能使用重解析点')
    if upgrade:
        upgrade.step("inventory", "清点原件并检查备份空间")
    storage = _storage_sizes(root, cancel, upgrade)
    space, verify_parent = backup_plan(root, out, storage)
    require_space(space)
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S_%fZ")
    token = secrets.token_hex(4)

    with tempfile.TemporaryDirectory(prefix="snapshot-stage-", dir=str(out)) as td, ExitStack() as handles:
        clean_db, stats = _snapshot_image(root, Path(td) / LIB_DB_NAME, handles, cancel, upgrade)
        name = (f"shiliao_backup_v{__version__}_schema{stats['schema_version']}_"
                f"{stamp}_{token}.zip")
        snapshot = out / name
        partial = out / (name + ".partial")
        config_bytes = _redacted_config(root)

        items: list[tuple[str, Path | bytes]] = [
            (LIB_DB_NAME, clean_db), (REDACTED_CONFIG, config_bytes)]
        items.extend((name, root / name) for name, _ in storage)

        members: dict[str, dict] = {}
        manifest = {
            "format_version": FORMAT_VERSION,
            "created_at": now.isoformat(timespec="microseconds"),
            "app_version": __version__, "git_commit": _git_commit(),
            "note": note, "source": str(root),
            "redacted_keys": [".".join(p) for p in SECRET_PATHS],
            "members": members, **stats,
        }

        if progress is not None:
            progress.note("正在生成 SQLite 一致性副本并计算成员哈希…")
            progress.start(1, total_pages=len(items) + 1)
            progress.unit(1, "打包")
            progress.doc_pages("写快照", len(items) + 1)
        if upgrade:
            total = clean_db.stat().st_size
            originals = sum(length for _, length in storage)
            upgrade.plan(database=total, originals=originals,
                         stored=sum(length for name, length in storage if _stored(name)))
            upgrade.step("database", "打包数据库并计算校验值")
            done = 0
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED,
                                 compresslevel=1 if upgrade else None) as zf:
                for arcname, source in items:
                    digest = hashlib.sha256()
                    size = 0
                    member = zipfile.ZipInfo(arcname) if upgrade and _stored(arcname) else arcname
                    with zf.open(member, "w", force_zip64=True) as dest:
                        if isinstance(source, bytes):
                            dest.write(source)
                            digest.update(source)
                            size = len(source)
                        else:
                            with source.open("rb") as stream:
                                for block in iter(lambda: stream.read(1 << 20), b""):
                                    dest.write(block)
                                    digest.update(block)
                                    size += len(block)
                                    if upgrade:
                                        done += len(block)
                                        upgrade.detail(completed=done, total=total, unit="bytes")
                    if upgrade and arcname == LIB_DB_NAME:
                        handles.close()
                        if done != total:
                            raise OSError("打包时数据库大小发生变化，请重新检查")
                        upgrade.step("originals", "打包原件和脱敏配置")
                        done, total = 0, originals
                    members[arcname] = {"size": size, "sha256": digest.hexdigest()}
                    if progress is not None:
                        progress.page_done()
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
                if progress is not None:
                    progress.page_done()
            verified = verify_backup(partial, cancel=cancel, temp_parent=verify_parent, upgrade=upgrade)
            if not verified["valid"]:
                raise ValueError("完整快照未通过验证")
            if cancel:
                cancel()
            partial.replace(snapshot)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise

    result = {"snapshot": str(snapshot), "files": len(items) + 1,
              "bytes": snapshot.stat().st_size, "stats": stats,
              "verified": verified["valid"], "format_version": FORMAT_VERSION, "space": space}
    _log.info("备份完成并校验: %s（%d 个文件，%.1f MB）", snapshot,
              result["files"], result["bytes"] / 1024 / 1024)
    return result




def restore(library, snapshot, *, pre_backup=True, cancel=None, committing=None):
    from .snapshot_restore import restore_snapshot
    return restore_snapshot(library, snapshot, pre_backup=pre_backup, cancel=cancel, committing=committing)
