"""Prepare narrowly scoped maintenance operations for plugin confirmation."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from pathlib import Path
import sqlite3
import tempfile
from threading import Event

from . import db, library_lifecycle, snapshot_restore, snapshot_verify
from .capacity import plan_space, require_space
from .library_inspection import latest_schema, readonly_database, safe_relative, validate_schema
from .maintenance_gate import LibraryBusyError, access, is_reparse
from .maintenance_progress import cancellable_sql
from .service_errors import ServiceError
from .upgrade_progress import UpgradeProgress


_SNAPSHOT_DIRS = ("backups", "backups/snapshots", "backups/release", "backups/pre_restore")

SCHEMAS = {
    "upgrade_library": {
        "description": "先创建并校验完整快照，再升级已授权旧库的结构。旧版程序可能无法再打开升级后的库。",
        "properties": {}, "required": [],
    },
    "restore_snapshot": {
        "description": "先核验本库完整快照。确认后自动备份当前库，再原地替换数据库、原件和相关配置。",
        "properties": {"snapshot": {
            "type": "string", "maxLength": 280,
            "description": "从快照列表选取的相对名称，支持 backups 下的 ZIP 及 snapshots、release、pre_restore 中的 ZIP。",
        }},
        "required": ["snapshot"],
    },
    "migrate_library": {
        "description": "将整个库迁移至本机预先指定的新目录，保留库身份并移除旧目录。迁移后须重新配置插件。",
        "properties": {}, "required": [],
    },
}


def _checker(event):
    def check():
        if event is not None and event.is_set():
            raise ServiceError("cancelled", "已在提交前停止本次维护。", retryable=True)
    return check


@contextmanager
def _safe_errors():
    """Core exceptions can contain user paths, archive member names and SQL."""
    try:
        yield
    except LibraryBusyError:
        raise ServiceError("library_busy", "资料库正在使用，请稍后重新预览。", retryable=True) from None
    except (OSError, ValueError, sqlite3.Error, RuntimeError):
        raise ServiceError("conflict", "库、快照或目标未通过核对。请在桌面检查文件和空间后重新预览。") from None


def _snapshot(root: Path, name: str) -> Path:
    if not isinstance(name, str) or len(name) > 280 or "\\" in name:
        raise ValueError("快照名称无效")
    rel = safe_relative(name)
    if rel.parent.as_posix() not in _SNAPSHOT_DIRS or rel.suffix.lower() != ".zip":
        raise ValueError("快照不在允许范围内")
    path = root
    for part in rel.parts:
        path = path / part
        if is_reparse(path):
            raise ValueError("不能使用链接")
    if not path.is_file() or path.stat().st_nlink != 1 or path.resolve(strict=True) != path:
        raise ValueError("请选择独立的常规文件")
    return path


def list_snapshots(root: Path, *, cancel_event: Event | None = None) -> list[dict]:
    """List candidates only. The restore preview verifies the actual ZIP and UUID."""
    rows = []
    check = _checker(cancel_event)
    with _safe_errors(), access(root, control=check):
        check()
        backups = root / "backups"
        if not backups.is_dir() or is_reparse(backups):
            return []
        for relative in _SNAPSHOT_DIRS:
            directory = root / relative
            if not directory.is_dir() or is_reparse(directory):
                continue
            for item in directory.iterdir():
                check()
                name = item.relative_to(root).as_posix()
                try:
                    st = _snapshot(root, name).stat()
                except (OSError, ValueError):
                    continue
                rows.append((st.st_mtime_ns, name, st.st_size))
    return [{"snapshot": name, "bytes": size} for _, name, size in sorted(rows, reverse=True)]


def _counts(conn):
    return {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("documents", "pages", "files")}


@dataclass(frozen=True)
class _Source:
    uuid: str
    schema: int
    database_id: tuple[int, int]
    size: int
    modified: int
    wal: tuple[int, int, int] | None


def _source(root, check):
    """Include the live WAL so changes after a preview cannot be overwritten silently."""
    if not root.is_absolute() or root.resolve(strict=True) != root or is_reparse(root):
        raise ValueError("库目录已改变")
    with readonly_database(root) as conn, cancellable_sql(conn, check):
        schema = validate_schema(conn)
        if schema < 12:
            raise ServiceError("invalid_input", "此旧库没有稳定身份，请在桌面升级。")
        row = conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()
        if not row or not row[0]:
            raise ServiceError("invalid_input", "资料库缺少稳定身份。")
        st = (root / db.LIB_DB_NAME).stat()
        if st.st_nlink != 1:
            raise ValueError("库数据库不是独立文件")
        wal = root / (db.LIB_DB_NAME + "-wal")
        log = wal.stat() if wal.exists() else None
        state = _Source(row[0], schema, (st.st_dev, st.st_ino), st.st_size, st.st_mtime_ns,
                        (log.st_ino, log.st_size, log.st_mtime_ns) if log and log.st_size else None)
        return state, _counts(conn)


def _upgrade(root, state):
    target = latest_schema()
    if state.schema == target:
        raise ServiceError("invalid_input", "当前库已经是最新结构，无需升级。")
    preview = {"schemaVersion": state.schema, "targetSchema": target, "automaticBackup": True}

    def commit(check):
        # Use the desktop upgrade path. It verifies the pre-migration snapshot
        # and checks the original database identity again before changing it.
        conn, ran = db.init_library(root, upgrade=UpgradeProgress(cancel=check), expected_identity=state.database_id)
        conn.close()
        return {"upgraded": True, "schemaVersion": target, "migrations": ran, "backupVerified": True}

    return preview, commit


def _copy_snapshot(root, name, target, check):
    """Pin a private copy. Restore must never reopen a user-replaceable ZIP."""
    path = _snapshot(root, name)
    require_space(plan_space((target.parent, "待核实的快照副本", path.stat().st_size)))
    digest = hashlib.sha256()
    with path.open("rb") as source, target.open("xb") as copy:
        for block in iter(lambda: source.read(1 << 20), b""):
            check()
            digest.update(block)
            copy.write(block)
    return digest.hexdigest()


def _restore(root, state, name, check):
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".redstart-check-") as temp:
        stage = Path(temp)
        archive = stage / "snapshot.zip"
        expected = _copy_snapshot(root, name, archive, check)
        verified = snapshot_verify.verify_into(archive, stage, cancel=check)
        # The manifest's source string is not proof of library identity.
        with readonly_database(stage) as conn, cancellable_sql(conn, check):
            row = conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()
            if verified["schema_version"] < 12 or not row or row[0] != state.uuid:
                raise ServiceError("conflict", "快照来自其他资料库或缺少可核实的库身份。")
            restored = _counts(conn)
    preview = {"snapshot": name, "snapshotCounts": restored, "snapshotSchema": verified["schema_version"],
               "pendingMigrations": verified["pending_migrations"], "bytes": verified["bytes"],
               "automaticBackup": True, "replaceInPlace": True, "verified": True}

    def commit(check):
        with tempfile.TemporaryDirectory(dir=root.parent, prefix=".redstart-restore-") as temp:
            archive = Path(temp) / "snapshot.zip"
            if _copy_snapshot(root, name, archive, check) != expected:
                raise ServiceError("conflict", "快照内容已改变，请重新预览。")
            result = snapshot_restore.restore_snapshot(root, archive, pre_backup=True, cancel=check, committing=check)
        return {"restored": result["restored"], "snapshot": name, "backupVerified": bool(result["pre_restore_backup"]),
                "migrations": result["migrations_applied_after_restore"], "counts": result["stats"]}

    return preview, commit


def _migrate(root, destination, check):
    if (not isinstance(destination, Path) or not destination.is_absolute() or destination.exists()
            or destination.is_symlink() or destination.resolve() != destination):
        raise ServiceError("invalid_input", "请先在本机配置尚不存在的新迁移目录。")
    plan, details = library_lifecycle.preview("migrate", root, {"destination": destination}, check=check)
    if plan["destinationIdentity"][0] != "new":
        raise ServiceError("conflict", "迁移目标已存在，请重新配置。")
    preview = {key: details[key] for key in ("bytes", "backupBytes", "entries", "free")}
    preview.update(destinationName=destination.name, removeSource=True, reconfigureRequired=True)

    def commit(check):
        # The saved plan binds the source tree, destination and its parent.
        result = library_lifecycle.execute("migrate", root, plan, check=check, committing=check)
        return {"migrated": True, "reconfigureRequired": True, "sourceResidue": bool(result.get("residue")),
                "needsAttention": bool(result.get("warning") or result.get("residue"))}

    return preview, commit


def prepare(root: Path, action: str, params: dict, run, destination: Path | None,
            *, cancel_event: Event | None = None) -> tuple[dict, Callable[..., dict]]:
    """Use the core operations directly to retain the identity checked at preview."""
    if (not isinstance(action, str) or action not in SCHEMAS or not isinstance(params, dict)
            or set(params) != set(SCHEMAS[action]["required"])):
        raise ServiceError("invalid_input", "请仅提供维护操作要求的参数。")
    check = _checker(cancel_event)
    check()
    with _safe_errors(), access(root, control=check):
        state, counts = _source(root, check)
        if action == "upgrade_library":
            preview, commit = _upgrade(root, state)
        elif action == "restore_snapshot":
            preview, commit = _restore(root, state, params["snapshot"], check)
        else:
            preview, commit = _migrate(root, destination, check)
        check()

    def confirm(*, cancel_event: Event | None = None):
        check = _checker(cancel_event)
        check()
        paths = [root, destination] if action == "migrate_library" else [root]
        with _safe_errors(), access(*paths, exclusive=True, control=check):
            if _source(root, check) != (state, counts):
                raise ServiceError("conflict", "预览后资料库已改变，请重新核对。")
            check()
            return commit(check)

    return {"currentCounts": dict(counts), **preview}, confirm
