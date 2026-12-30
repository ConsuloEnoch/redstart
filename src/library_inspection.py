"""Read-only inspection of existing libraries and their storage."""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from .db import LIB_DB_NAME, MIGRATIONS_DIR
from .maintenance_gate import access, is_reparse


def safe_relative(name: str) -> Path:
    parts = name.replace("\\", "/").split("/")
    if any(not p or p in (".", "..") or any(c in p for c in ':<>"|?*') or any(ord(c)<32 for c in p) or p.endswith((" ", "."))
           or Path(p).is_reserved() for p in parts):
        raise ValueError(f"文件路径无效：{name!r}")
    return Path(*parts)


def _check_not_reparse(item: Path, name: str) -> os.stat_result | None:
    try:
        st = os.lstat(item)
    except FileNotFoundError:
        return None
    _reject_link(st, name)
    return st


def _reject_link(st, name):
    if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise ValueError(f"库文件使用重解析点：{name}")


def count_missing_references(root: Path, rows) -> int:
    """Check every registered path. Enumerate dense storage buckets just once."""
    groups = {}
    for row in rows:
        relative = safe_relative(str(row[0]))
        names = groups.setdefault(relative.parent, {})
        name = os.path.normcase(relative.name)
        names[name] = names.get(name, 0) + 1

    checked = set()
    missing = 0
    for folder, names in groups.items():
        directory = root
        for part in folder.parts:
            directory /= part
            if directory in checked:
                continue
            info = _check_not_reparse(directory, str(folder))
            if info is None or not stat.S_ISDIR(info.st_mode):
                missing += sum(names.values())
                break
            checked.add(directory)
        else:
            if len(names) < 8:
                # Do not walk unrelated siblings for a sparse directory.
                for name, count in names.items():
                    info = _check_not_reparse(directory / name, str(folder / name))
                    if info is None or not stat.S_ISREG(info.st_mode):
                        missing += count
                continue
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        key = os.path.normcase(entry.name)
                        if key not in names:
                            continue
                        # Windows already provides these attributes during
                        # enumeration, without another open per original.
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        _reject_link(info, str(folder / entry.name))
                        if stat.S_ISREG(info.st_mode):
                            del names[key]
                        if not names:
                            break
            except FileNotFoundError:
                pass
            missing += sum(names.values())
    return missing


def library_file(root: Path, name: str, *, verified_dirs: set[Path] | None = None) -> Path:
    return library_file_info(root, name, verified_dirs=verified_dirs)[0]


def library_file_info(root: Path, name: str, *, verified_dirs: set[Path] | None = None):
    """Return the same lstat used to reject reparse points, including link count."""
    rel = safe_relative(name)
    if rel.parts[0] != "storage":
        raise ValueError("原件引用必须位于 storage 目录")
    item = root
    last = len(rel.parts) - 1
    for idx, part in enumerate(rel.parts):
        item = item / part
        if idx < last and verified_dirs is not None and item in verified_dirs:
            continue
        st = _check_not_reparse(item, name)
        if idx < last and verified_dirs is not None and st is not None and stat.S_ISDIR(st.st_mode):
            verified_dirs.add(item)
    return item, st


def managed_files(folder, cancel=None):
    if not folder.exists():
        return
    pending = [folder]
    while pending:
        current = pending.pop()
        if is_reparse(current):
            raise ValueError(f"受管目录使用重解析点：{current.name}")
        with os.scandir(current) as entries:
            for entry in entries:
                if cancel:
                    cancel()
                # On Windows these attributes already come from directory
                # enumeration. Never follow a symlink or directory junction.
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or (
                    getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                ):
                    raise ValueError(f"受管目录含重解析点：{entry.name}")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    yield Path(entry.path)
                else:
                    raise ValueError(f"受管目录含特殊文件：{entry.name}")


def validate_schema(conn: sqlite3.Connection, *, allow_pending=False) -> int:
    scripts = {int(p.stem.split("_")[0]): p for p in MIGRATIONS_DIR.glob("*.sql")}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"documents", "files", "pages", "schema_migrations"} <= tables:
        raise ValueError("数据库缺少文献表或迁移记录")
    versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    if not versions:
        raise ValueError("资料库没有结构版本记录。请核对目录或检查备份。")
    if any(type(n) is not int or n < 1 for n in versions):
        raise ValueError("资料库的结构版本记录无效。请检查备份。")
    latest = max(scripts)
    if versions[-1] > latest:
        raise ValueError(f"资料库结构版本为 {versions[-1]}，当前程序最高支持 {latest}。"
                         f"请使用支持结构 {versions[-1]} 的版本打开，请勿降级资料库。")
    if not set(versions) <= scripts.keys() or (not allow_pending and versions != list(range(1, versions[-1] + 1))):
        raise ValueError("资料库迁移记录不连续。请核对资料库或检查备份。")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(schema_migrations)")}
    if "script_sha256" in cols:
        for number, stored in conn.execute("SELECT version,script_sha256 FROM schema_migrations"):
            digest = hashlib.sha256(scripts[number].read_text(encoding="utf-8").encode("utf-8")).hexdigest()
            if stored and stored != digest:
                raise ValueError(f"已应用迁移 {number} 的摘要不匹配")
    return versions[-1]


def latest_schema():
    return max(int(p.stem.split("_")[0]) for p in MIGRATIONS_DIR.glob("*.sql"))


@contextmanager
def _freeze_file(path: Path, *, side_index=False):
    if os.name == "nt":
        from .maintenance_gate import _windows
        api = _windows()
        handle = api.open_path(path, share=1, read=True)
        try:
            yield
        finally:
            api.close(handle)
    else:
        import fcntl
        with path.open("rb") as stream:
            # SQLite's WAL writer/checkpointer locks live in the shm file.
            length, offset = (8, 120) if side_index else (512, 0x40000000)
            fcntl.lockf(stream, fcntl.LOCK_SH | fcntl.LOCK_NB, length, offset)
            yield


@contextmanager
def _open_db(db: Path, *, immutable=False):
    uri = db.resolve().as_uri() + ("?mode=ro&immutable=1" if immutable else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        yield conn


def checked_database_files(root: Path):
    """Reject database and SQLite companion paths that redirect outside the library."""
    db = root / LIB_DB_NAME
    if not db.is_file() or is_reparse(db):
        raise ValueError("库数据库缺失或不是普通文件")
    wal, shm = Path(str(db) + "-wal"), Path(str(db) + "-shm")
    if any(p.is_symlink() or p.exists() and is_reparse(p)
           for p in (wal, shm, Path(str(db) + "-journal"))):
        raise ValueError("数据库附属文件使用重解析点")
    return db, wal, shm


@contextmanager
def snapshot_source(root: Path):
    """Yield a live read transaction or frozen files, including any committed WAL.

    Keep the file handles/locks until the caller has finished taking its copy.
    A live WAL owner requires SQLite's backup API instead of a raw file copy.
    """
    db, wal, shm = checked_database_files(root)
    with access(root), ExitStack() as stack:
        try:
            stack.enter_context(_freeze_file(db))
            if shm.is_file() and os.name != "nt":
                stack.enter_context(_freeze_file(shm, side_index=True))
            has_wal = wal.is_file() and wal.stat().st_size > 0
            if has_wal:
                if os.name != "nt" and not shm.exists() and not os.statvfs(root).f_flag & os.ST_RDONLY:
                    raise ValueError("有效 WAL 缺少共享索引，无法冻结源状态")
                stack.enter_context(_freeze_file(wal))
        except OSError as exc:
            stack.close()
            if not (wal.is_file() and shm.is_file()):
                raise ValueError("无法取得库的一致只读视图，请关闭占用库的进程后重试") from exc
            # Existing live WAL owner. SQLite selects the committed end mark.
            with _open_db(db) as conn:
                yield conn, ()
            return
        if Path(str(db) + "-journal").exists():
            raise ValueError("发现未收尾的回滚日志，请先恢复一致的数据库状态")
        yield None, (db, wal) if has_wal else (db,)


@contextmanager
def readonly_database(root: Path):
    """Avoid creating sidecars in the source. Never disregard committed WAL."""
    with snapshot_source(root) as (live, files), ExitStack() as stack:
        if live is not None:
            yield live
            return
        db = files[0]
        if len(files) == 1:
            with _open_db(db, immutable=True) as conn:
                yield conn
            return
        wal = files[1]
        needed = db.stat().st_size + wal.stat().st_size
        stage_parent = None
        for cand in [
            Path(os.environ["SK_TEMP_DIR"].strip()) if os.environ.get("SK_TEMP_DIR", "").strip() else None,
            Path(tempfile.gettempdir()),
            root.parent,
        ]:
            if cand is None or not cand.is_dir():
                continue
            try:
                if shutil.disk_usage(cand).free > needed:
                    stage_parent = cand
                    break
            except OSError:
                continue
        kwargs = {"dir": str(stage_parent)} if stage_parent is not None else {}
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="shiliao-wal-", **kwargs)))
        if shutil.disk_usage(folder).free <= needed:
            raise OSError("临时目录空间不足，无法检查 WAL 库")
        local = folder / LIB_DB_NAME
        shutil.copyfile(db, local)
        shutil.copyfile(wal, Path(str(local) + "-wal"))
        with closing(sqlite3.connect(local)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            yield conn


def target_kind(root: Path) -> tuple:
    if root.is_symlink() or root.exists() and is_reparse(root):
        raise ValueError("恢复目标不能使用重解析点")
    if not root.exists():
        parent = root.parent
        while not parent.exists():
            if parent == parent.parent:
                raise ValueError("目标卷不可用")
            parent = parent.parent
        if not parent.is_dir():
            raise ValueError("目标父路径不是目录")
        return ("new", str(root.resolve()))
    if not root.is_dir():
        raise ValueError("恢复目标不是目录")
    info = root.stat()
    if next(root.iterdir(), None) is None:
        return ("empty", info.st_dev, info.st_ino)
    if not (root / LIB_DB_NAME).is_file():
        raise ValueError("目标是普通非空目录，请选择新目录、空目录或已有资料库")
    with readonly_database(root) as conn:
        schema = validate_schema(conn)
        identity = conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone() if schema >= 12 else None
    return ("library", info.st_dev, info.st_ino, (root / LIB_DB_NAME).stat().st_ino,
            identity[0] if identity else None)
