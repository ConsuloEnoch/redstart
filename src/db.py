"""数据库连接与 migration 执行器。"""
from __future__ import annotations

import hashlib
import sqlite3
from importlib.resources import files
from pathlib import Path

LIB_DB_NAME = "library.sqlite3"
MIGRATIONS_DIR = Path(str(files("migrations")))

SUBDIRS = ["storage/originals", "storage/derived", "storage/thumbs", "consume", "failed"]

# 等锁超时（毫秒）。WAL 下读-写不互斥，但**写-写仍互斥**：导入/重 OCR 的长事务
# 与 GUI 的 metadata 写入、备份的 checkpoint 撞上时，没有这个 PRAGMA 会立刻抛
# SQLITE_BUSY。10s 足以覆盖单页事务（毫秒级），又不会让界面看起来卡死。
BUSY_TIMEOUT_MS = 10_000


def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _applied_versions(conn: sqlite3.Connection) -> set[int]:
    try:
        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        return {r[0] for r in rows}
    except sqlite3.OperationalError:
        return set()


def run_migrations(conn: sqlite3.Connection, migrations_dir: Path | None = None) -> list[int]:
    """原子执行未应用迁移，并校验已记录脚本的 SHA-256。"""
    mdir = migrations_dir or MIGRATIONS_DIR
    ran: list[int] = []
    scripts: list[tuple[int, Path, str]] = []
    for script in sorted(mdir.glob("*.sql")):
        try:
            version = int(script.stem.split("_")[0])
        except ValueError:
            continue
        # Git 在 Windows 可能把 LF checkout 成 CRLF；迁移语义不应因行尾变化失效。
        canonical = script.read_text(encoding="utf-8").replace("\r\n", "\n")
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        scripts.append((version, script, digest))

    applied = _applied_versions(conn)
    columns: set[str] = set()
    if applied:
        columns = {r[1] for r in conn.execute(
            "PRAGMA table_info(schema_migrations)").fetchall()}
    has_hash = "script_sha256" in columns
    if has_hash:
        stored = {
            int(r["version"]): r["script_sha256"]
            for r in conn.execute(
                "SELECT version, script_sha256 FROM schema_migrations")
        }
        for version, script, digest in scripts:
            old = stored.get(version)
            if old and old != digest:
                raise RuntimeError(
                    f"已应用迁移 {version} 的内容已变化: {script.name}")

    for version, script, digest in scripts:
        if version in applied:
            continue
        sql = script.read_text(encoding="utf-8")
        # 009 首次引入 script_sha256；新库与旧库都必须在同一事务里登记版本。
        will_have_hash = has_hash or version >= 9
        if will_have_hash:
            insert = (
                "INSERT INTO schema_migrations(version, script_sha256) "
                f"VALUES ({version}, '{digest}');")
        else:
            insert = f"INSERT INTO schema_migrations(version) VALUES ({version});"
        edition_migration = script.name == "015_document_versions.sql"
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        if edition_migration:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("PRAGMA legacy_alter_table=ON")
        wrapped = f"BEGIN IMMEDIATE;\n{sql}\n{insert}"
        try:
            conn.executescript(wrapped)
            if edition_migration:
                from .editions import bind_legacy_jobs, migrate_history
                factory=conn.row_factory
                try:
                    conn.row_factory=sqlite3.Row
                    migrate_history(conn)
                    bind_legacy_jobs(conn)
                finally:
                    conn.row_factory=factory
                if conn.execute('PRAGMA foreign_key_check').fetchone():
                    raise RuntimeError('版本迁移后的外键检查失败')
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            if edition_migration:
                conn.execute('PRAGMA legacy_alter_table=OFF')
                conn.execute(f'PRAGMA foreign_keys={int(foreign_keys)}')
        ran.append(version)
        applied.add(version)
        has_hash = will_have_hash

    # 009 之前的历史行没有摘要；迁移成功后一次性回填当前基线。
    if has_hash:
        by_version = {version: digest for version, _script, digest in scripts}
        with conn:
            for version in applied:
                digest = by_version.get(version)
                if digest:
                    conn.execute(
                        """UPDATE schema_migrations SET script_sha256=?
                           WHERE version=? AND script_sha256 IS NULL""",
                        (digest, version))
    return ran


LEGACY_SEGMENTS = ("ocr_text IS NOT NULL AND ocr_text<>'' AND "
                   "coalesce(substr(ocr_text_seg,1,1),'')<>char(8291)")
# Keep the SQL and Python strip() boundaries identical. A built-in expression
# can be used by a partial index even on connections without Python callbacks.
WHITESPACE = "".join(map(chr, (9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160,
                                5760, *range(8192, 8203), 8232, 8233, 8239, 8287, 12288)))
NONBLANK_TEXT = "trim(coalesce(ocr_text,''),char(" + ",".join(str(ord(c)) for c in WHITESPACE) + "))<>''"
PERFORMANCE_INDEXES = {
    'idx_pages_meta': ('pages', '(version_id, ocr_status, ocr_engine, ocr_conf, document_id, page_no)'),
    'idx_pages_id_doc': ('pages', '(id, document_id, page_no, version_id)'),
    'idx_pages_source': ('pages', '(source_file_id, page_no, document_id, version_id)'),
    'idx_pages_legacy_seg': ('pages', '(id) WHERE ' + LEGACY_SEGMENTS),
    'idx_pages_eligible': ('pages', "(version_id, document_id, source_file_id) WHERE ocr_status='done' AND " + NONBLANK_TEXT),
    'idx_chunk_sets_document': ('text_chunk_sets', '(document_id, space_id, version_id)'),
    # Both sides of the large-library FK probe should fit in the page cache.
    'idx_parse_page': ('page_parse_results', '(page_id)'),
    'idx_parse_source_history': ('parse_requests', '(source_sha256, service_id, service_revision, updated_at, id)'),
}


def missing_performance_indexes(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type='index'")}
    return sorted(PERFORMANCE_INDEXES.keys() - names)


def has_legacy_segments(conn):
    # A pre-optimization read-only library must not scan all OCR to decide
    # which candidate expression to use. The partial index is empty on new data.
    if not conn.execute("SELECT 1 FROM main.sqlite_master WHERE name='idx_pages_legacy_seg'").fetchone():
        return True
    return conn.execute(f"SELECT 1 FROM main.pages WHERE {LEGACY_SEGMENTS} LIMIT 1").fetchone() is not None


def ensure_performance_indexes(conn: sqlite3.Connection, *, progress=None) -> None:
    """Create non-breaking covering indexes for large-library metadata/status/FTS queries.

    Safe across schema 15+ without altering schema_migrations or table definitions.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(pages)").fetchall()}
    if {"version_id", "ocr_status", "ocr_engine", "ocr_conf", "document_id", "page_no", "source_file_id",
        "ocr_text", "ocr_text_seg"} <= cols:
        with conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing = [name for name in missing_performance_indexes(conn) if PERFORMANCE_INDEXES[name][0] in tables]
            for i, name in enumerate(missing):
                if progress:
                    progress(i, len(missing))
                table, definition = PERFORMANCE_INDEXES[name]
                conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table}{definition}")
            if progress and missing:
                progress(len(missing), len(missing))


def _database_identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino


def init_library(root: str | Path, *, backup_before_migrate: bool = True,
                 _locked: bool = False, upgrade=None,
                 expected_identity: tuple[int, int] | None = None) -> tuple[sqlite3.Connection, list[int]]:
    """初始化/升级库；已有库升级前必须先生成并验证完整快照。"""
    root = Path(root)
    if not _locked:
        from .library_lock import library_lock
        with library_lock(root):
            return init_library(root, backup_before_migrate=backup_before_migrate,
                                _locked=True, upgrade=upgrade, expected_identity=expected_identity)
    db_path = root / LIB_DB_NAME
    existed = db_path.is_file()
    if (upgrade is not None or expected_identity is not None) and not existed:
        raise FileNotFoundError("待升级的数据库已不存在，请重新打开资料库")
    identity = _database_identity(db_path) if existed else None
    if expected_identity is not None and identity != expected_identity:
        raise ValueError("待升级的数据库已替换，请重新打开资料库")
    root.mkdir(parents=True, exist_ok=True)
    for sub in SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    applied = _applied_versions(conn)
    available = {
        int(p.stem.split("_")[0]) for p in MIGRATIONS_DIR.glob("*.sql")
        if p.stem.split("_")[0].isdigit()
    }
    pending = sorted(available - applied)
    needs_backup = existed and applied and pending and backup_before_migrate
    if upgrade is not None and not needs_backup:
        conn.close()
        raise ValueError("资料库已变化或无需升级，请重新打开资料库")
    if needs_backup:
        conn.close()
        from .backup import backup
        from .upgrade_progress import UpgradeProgress
        upgrade = upgrade or UpgradeProgress()
        backup(root, out_dir=root / "backups" / "release",
               note=(f"schema {max(applied)} → {max(available)} 自动迁移前快照"),
               _locked=True, upgrade=upgrade, cancel=upgrade.cancel)
        if _database_identity(db_path) != identity:
            raise ValueError("备份期间数据库已替换，请重新打开资料库")
        upgrade.begin_commit()
        conn = connect(db_path)
    try:
        if upgrade:
            upgrade.step("migrate", "升级原库结构")
        ran = run_migrations(conn)
        if upgrade:
            upgrade.step("indexes", "检查并补建缺失索引")

        def indexes(done, total):
            upgrade.detail(completed=done, total=total, unit="indexes", force=True)

        ensure_performance_indexes(conn, progress=indexes if upgrade else None)
    except BaseException:
        conn.close()
        raise
    return conn, ran
