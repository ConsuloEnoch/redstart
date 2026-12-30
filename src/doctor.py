"""Read-only checks on a consistent library snapshot."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
import threading
import hashlib
import json
import re
import stat
import uuid
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from .db import LIB_DB_NAME
from .jobs import unfinished_count
from .library_inspection import library_file, library_file_info, readonly_database, validate_schema, latest_schema
from .library_inspection import managed_files as _files, snapshot_source
from .maintenance_gate import access, is_reparse
from .maintenance_progress import MaintenanceProgress, cancellable_sql, tune_verification
from .model_access.contracts import ProcessingCancelled
from .snapshot_verify import SnapshotError, verify_backup
from .version import __version__


def _sha256(path, cancel=None):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            if cancel:
                cancel()
            digest.update(block)
    return digest.hexdigest()


def _plain_path(root,path):
    if not path.resolve().is_relative_to(root):return False
    return all(not p.is_symlink() and not getattr(p.lstat(),'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0)
               for p in (path,*path.parents) if p!=root and root in p.parents and p.exists())


def detach_originals(library, confirm=None):
    """Preview or detach only registered, hash-matching shared file identities."""
    from .library_lock import library_lock
    from .originals import store_copy, verify_file

    root = Path(library).resolve()
    if not (root / LIB_DB_NAME).is_file():
        raise ValueError("请选择已有资料库。")
    with access(root, exclusive=True), library_lock(root, timeout=2):
        rows = []
        with readonly_database(root) as conn:
            if validate_schema(conn) != latest_schema():
                raise ValueError("请先备份并升级资料库。")
            identity = conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()[0]
            for raw, digest in conn.execute("SELECT file_path,content_hash FROM files ORDER BY id"):
                path = library_file(root, raw)
                info = path.stat()
                if info.st_nlink > 1:
                    verify_file(path, digest)
                    rows.append((raw, digest, info.st_size, info.st_ino, info.st_mtime_ns))
        token = hashlib.sha256(json.dumps([str(root), identity, rows]).encode()).hexdigest()
        result = dict(count=len(rows), bytes=sum(r[2] for r in rows), token=token,
                      sample=[r[0] for r in rows[:20]])
        if confirm is None:
            return result
        if confirm != token:
            raise ValueError("硬链接清单已改变，请重新预览。")
        for raw, digest, *_ in rows:
            source = library_file(root, raw)
            if source.stat().st_nlink < 2:
                raise ValueError("原件状态已改变，请重新预览。")
            store_copy(root, raw, digest, source)
        return result | {"detached": len(rows)}


def storage_orphans(library,confirm=None):
    """Preview unreferenced content-addressed originals and optionally quarantine that exact set."""
    from .library_lock import library_lock
    root=Path(library).resolve()
    database=root/LIB_DB_NAME
    if not database.is_file():raise ValueError('请选择已有资料库。')
    with library_lock(root,timeout=2),closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as conn:
        refs={path.replace('\\','/').casefold() for path, in conn.execute('SELECT file_path FROM files')}
        active=unfinished_count(conn)
        try:
            identity=conn.execute('SELECT library_uuid FROM library_identity WHERE singleton=1').fetchone()
        except sqlite3.OperationalError as exc:
            raise ValueError('请先检查资料库并显式升级，再预览未引用原件。') from exc
        if identity is None:raise ValueError('资料库身份缺失，请先检查资料库。')
        rows=[]
        for role in ('originals','derived'):
            folder=root/'storage'/role
            if not _plain_path(root,folder):raise ValueError('存储目录含链接，请先检查库。')
            for path in sorted(folder.glob('*/*')):
                relative=path.relative_to(root).as_posix()
                if relative.casefold() in refs or not _plain_path(root,path) or not path.is_file():continue
                if not re.fullmatch(r'[0-9a-f]{64}',path.stem) or path.parent.name!=path.stem[:2]:continue
                if _sha256(path)!=path.stem:continue
                info=path.stat()
                rows.append(dict(path=relative,bytes=info.st_size,mtime_ns=info.st_mtime_ns,inode=info.st_ino))
        token=hashlib.sha256(json.dumps([str(root),identity[0],rows],ensure_ascii=False).encode()).hexdigest()
        result={'files':rows,'count':len(rows),'bytes':sum(row['bytes'] for row in rows),'unfinished_jobs':active,'token':token}
        if confirm is None:return result
        if confirm!=token:raise ValueError('孤儿清单已改变，请重新预览后确认。')
        if active:raise ValueError('库内有未收尾作业，请先处理任务再隔离文件。')
        if not rows:return result|{'quarantined':0}
        dest=root/'backups'/('orphan-storage-'+uuid.uuid4().hex)
        if not _plain_path(root,dest):raise ValueError('隔离目录含链接。')
        dest.mkdir(parents=True,exist_ok=False)
        (dest/'manifest.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        moved=[]
        try:
            for row in rows:
                source=root/row['path'];target=dest/row['path']
                target.parent.mkdir(parents=True,exist_ok=True);source.rename(target);moved.append((source,target))
        except BaseException:
            for source,target in reversed(moved):
                if not source.exists():target.rename(source)
            raise
        return result|{'quarantined':len(moved),'directory':str(dest)}


_LARGE_DB_QUICK_THRESHOLD_BYTES = 512 * 1024 * 1024
_INDEXED_FK_TABLES = frozenset({
    "pages", "page_parse_results", "page_labels", "page_source_links", "page_times",
    "edition_parts", "edition_revisions", "chunk_spans", "page_vectors",
})


def _ident(name):
    return '"' + name.replace('"', '""') + '"'


def _large_quick_fk_check(conn, tables: set[str]) -> int:
    """Use the declared relations, including composite keys, without touching OCR blobs.

    For a simple parent rowid SQLite's native FK scan seeks the full pages
    b-tree once per child. A compact ID index avoids those repeated seeks.
    Fall back to the native check for implicit parent keys and other tables.
    """
    from collections import defaultdict

    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    violations = 0
    for table in sorted(tables):
        if table.startswith(("sqlite_", "pages_fts")):
            continue
        child = _ident(table)
        keys = defaultdict(list)
        if table in _INDEXED_FK_TABLES:
            for row in conn.execute(f"PRAGMA foreign_key_list({child})"):
                keys[row[0]].append(row)
        if not keys or any(row[4] is None for rows in keys.values() for row in rows):
            violations += sum(1 for _ in conn.execute(f"PRAGMA foreign_key_check({child})"))
            continue
        for rows in keys.values():
            parent = _ident(rows[0][2])
            child_index = parent_index = ""
            if table == "page_parse_results" and "idx_parse_page" in indexes:
                child_index = " INDEXED BY idx_parse_page"
            if rows[0][2] == "pages" and len(rows) == 1 and rows[0][4] == "id" and "idx_pages_id_doc" in indexes:
                parent_index = " INDEXED BY idx_pages_id_doc"
            # MATCH SIMPLE: a NULL child component exempts the whole key.
            required = " AND ".join(f"c.{_ident(r[3])} IS NOT NULL" for r in rows)
            equal = " AND ".join(f"p.{_ident(r[4])} = +c.{_ident(r[3])}" for r in rows)
            violations += conn.execute(
                f"SELECT COUNT(*) FROM {child} c{child_index} WHERE {required} AND NOT EXISTS "
                f"(SELECT 1 FROM {parent} p{parent_index} WHERE {equal})"
            ).fetchone()[0]
    return violations


_PARALLEL_THRESHOLD = 128 << 20


def _fulltext_error(conn, cancel):
    try:
        conn.execute("INSERT INTO pages_fts(pages_fts,rank) VALUES('integrity-check',1)")
    except sqlite3.DatabaseError as exc:
        if cancel:
            cancel()
        return str(exc)
    return None


def _parallel_checks(conn, progress):
    """Run independent full scans against one stable private copy, never the live DB."""
    path = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    names = {"integrity": "数据库完整性", "references": "外键关联", "fulltext": "全文索引"}

    def scan(kind):
        # FTS5 uses an INSERT command. No connection commits changes.
        mode = "rw" if kind == "fulltext" else "ro"
        with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
            tune_verification(db)
            with cancellable_sql(db, progress.cancel):
                if kind == "integrity":
                    return db.execute("PRAGMA integrity_check").fetchone()[0]
                if kind == "references":
                    return sum(1 for _ in db.execute("PRAGMA foreign_key_check"))
                return _fulltext_error(db, progress.cancel)

    completed = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="check-db") as pool:
        pending = {pool.submit(scan, kind): kind for kind in names}
        for future in as_completed(pending):
            kind = pending[future]
            completed[kind] = future.result()
            if len(completed) < len(names):
                remaining = "、".join(label for key, label in names.items() if key not in completed)
                progress.step(f"parallel-{len(completed) + 1}", f"正在核对{remaining}")
    return completed


def _database_checks(conn, result, quick, cancel, *, db_bytes: int = 0, progress):
    checks, errors, warnings = result["checks"], result["errors"], result["warnings"]
    parallel = not quick and db_bytes >= _PARALLEL_THRESHOLD
    if parallel:
        progress.step("parallel-1", "并行核对数据库完整性、外键关联和全文索引")
    else:
        progress.step("integrity", "检查资料库结构" if quick else "校验数据库和索引的完整性")
    checks["schema_version"] = validate_schema(conn)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    large_quick = bool(quick and db_bytes >= _LARGE_DB_QUICK_THRESHOLD_BYTES)
    if large_quick:
        checks["integrity"] = "skipped_large_db"
        result["not_checked"].extend(["full_btree_quick_check", "full_table_fk_scan"])
        warnings.append("数据库超过 512 MiB，快速体检已跳过全库 B-tree 页扫描与大表全扫外键检查，完整校验请执行深度体检。")
        conn.execute("PRAGMA cache_size=-65536")
        progress.step("references", "核对文献、页与来源关联")
        violations = _large_quick_fk_check(conn, tables)
    else:
        if parallel:
            scanned = _parallel_checks(conn, progress)
            integrity = scanned["integrity"]
            violations = scanned["references"]
        else:
            integrity = conn.execute("PRAGMA quick_check(1)" if quick else "PRAGMA integrity_check").fetchone()[0]
            progress.step("references", "核对全部外键关联")
            violations = sum(1 for _ in conn.execute("PRAGMA foreign_key_check"))
        checks["integrity"] = integrity
        if integrity != "ok":
            errors.append(f"SQLite 完整性异常：{integrity}")
    checks["foreign_key_violations"] = violations
    if violations:
        errors.append(f"外键违规 {violations} 条")
    progress.step("counts", "核对记录数、向量长度与未完成作业")
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("documents", "files", "pages")}
    fts_source = "pages_fts_docsize" if "pages_fts_docsize" in tables else "pages_fts"
    counts["fts"] = conn.execute(f"SELECT COUNT(*) FROM {fts_source}").fetchone()[0]
    checks["counts"] = counts
    for table, field in (("page_vectors", "bad_vector_blobs"), ("chunk_vectors", "bad_chunk_vectors")):
        bad = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE dim<=0 OR length(vec)<>dim*4").fetchone()[0] if table in tables else 0
        checks[field] = bad
        if bad:
            errors.append(f"{table} 向量长度异常 {bad} 条")
    unfinished = unfinished_count(conn) if "jobs" in tables else 0
    checks["unfinished_jobs"] = unfinished
    if unfinished:
        warnings.append(f"存在 {unfinished} 个未收尾作业")
    if not quick:
        if parallel:
            issue = scanned["fulltext"]
        else:
            progress.step("fulltext", "逐项核对全文索引与分词内容")
            issue = _fulltext_error(conn, cancel)
        checks["fts_consistent"] = issue is None
        if issue is not None:
            errors.append(f"全文索引与正文不一致：{issue}")
    progress.check()
    return list(conn.execute("SELECT file_path,content_hash FROM files"))


def _pick_staging_parent(required_bytes: int, fallback_parent: Path | None = None, *, exclude=None) -> Path | None:
    """Choose a staging directory with sufficient free space; never inside the library itself."""
    candidates: list[Path | None] = []
    env_dir = os.environ.get("SK_TEMP_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    sys_tmp = Path(tempfile.gettempdir())
    candidates.append(sys_tmp)
    if fallback_parent is not None and fallback_parent.is_dir():
        candidates.append(fallback_parent)
    if exclude is not None:
        candidates = [cand for cand in candidates if not cand.resolve().is_relative_to(exclude.resolve())]
    margin = required_bytes + (256 << 20)
    for cand in candidates:
        if cand is None or not cand.is_dir():
            continue
        try:
            if shutil.disk_usage(cand).free >= margin:
                return cand
        except OSError:
            continue
    # Retry without safety margin before failing
    for cand in candidates:
        if cand is None or not cand.is_dir():
            continue
        try:
            if shutil.disk_usage(cand).free >= required_bytes:
                return cand
        except OSError:
            continue
    return None


def _copy_image(live, files, target, size, progress):
    """Copy frozen databases sequentially. A live WAL must use the backup API."""
    if live is not None:
        def report(status, remaining, total):
            if status in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY):
                progress.detail("等待数据库释放读取锁")
            else:
                progress.detail(completed=total - remaining, total=total, unit="数据库页")
        with closing(sqlite3.connect(target)) as dst:
            live.backup(dst, pages=1024, progress=report)
        return
    copied = 0
    for source in files:
        with source.open("rb") as inp, (target.parent / source.name).open("xb") as out:
            for block in iter(lambda: inp.read(4 << 20), b""):
                out.write(block)
                copied += len(block)
                progress.detail(completed=copied, total=size, unit="bytes")
    if copied != size:
        raise OSError("复制时数据库大小改变，请关闭其他程序后重试")


@contextmanager
def _verification_copy(root, progress):
    # FTS5 integrity-check is a virtual table INSERT. It must never run on the
    # source. A frozen WAL pair only needs one private copy, not two full DBs.
    progress.step("copy", "准备数据库一致性副本")
    with snapshot_source(root) as (live, files):
        if live is None:
            size = sum(path.stat().st_size for path in files)
        else:
            size = live.execute("PRAGMA page_count").fetchone()[0] * live.execute("PRAGMA page_size").fetchone()[0]
        parent = _pick_staging_parent(size, fallback_parent=root.parent, exclude=root)
        if parent is None:
            raise OSError(f"临时盘与库所在盘均无足够空间，深度体检需至少 {size:,} 字节")
        with tempfile.TemporaryDirectory(prefix="shiliao-doctor-", dir=str(parent)) as tmp:
            target = Path(tmp) / LIB_DB_NAME
            _copy_image(live, files, target, size, progress)
            with closing(sqlite3.connect(target)) as conn:
                conn.row_factory = sqlite3.Row
                tune_verification(conn)
                yield conn


def _check_originals(root, registered, quick, cancel):
    """Overlap small-file IO, keeping the number of queued hashes bounded."""
    worker = threading.local()

    def inspect(row):
        if cancel:
            cancel()
        raw, digest = row
        if not hasattr(worker, "dirs"):
            worker.dirs = set()
        path, info = library_file_info(root, raw, verified_dirs=worker.dirs)
        missing = info is None or not stat.S_ISREG(info.st_mode)
        changed = not (quick or missing) and _sha256(path, cancel) != digest
        return raw, digest, path, missing, changed, not missing and info.st_nlink > 1

    if quick or len(registered) < 128:
        yield from map(inspect, registered)
        return
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="original-check") as pool:
        for start in range(0, len(registered), 128):
            yield from pool.map(inspect, registered[start:start + 128])


def _inspect(root, result, quick, cancel, progress):
    source = readonly_database(root) if quick else _verification_copy(root, progress)
    with source as conn, cancellable_sql(conn, cancel):
        db_bytes = conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
        registered = _database_checks(conn, result, quick, cancel, db_bytes=db_bytes, progress=progress)
    checks, errors, warnings = result["checks"], result["errors"], result["warnings"]
    missing, changed, refs, hashes = [], [], set(), set()
    shared = []
    progress.step("originals", "检查登记原件" if quick else "逐件核对原件内容摘要")
    total = len(registered)
    progress.detail(total=total, unit="件", force=True)
    for i, (raw, digest, path, absent, mismatch, linked) in enumerate(
        _check_originals(root, registered, quick, cancel), 1
    ):
        refs.add(os.path.normcase(str(path)))
        hashes.add(digest)
        if absent:
            missing.append(raw)
        if linked:
            shared.append(raw)
        if mismatch:
            changed.append(raw)
        progress.detail(completed=i, total=total, unit="件")
    checks["shared_storage_count"] = len(shared)
    checks["shared_storage_sample"] = shared[:20]
    if shared:
        warnings.append(f"{len(shared)} 个原件仍有硬链接。请勿原地改写来源，先深检并备份，再用 storage-detach 分离。")
    checks["missing_storage"] = missing
    checks["mismatched_storage"] = None if quick else changed
    if missing or changed:
        errors.append(f"登记原件缺失 {len(missing)} 个，内容与入库摘要不符 {len(changed)} 个")
    progress.step("inventory", "检查未登记文件" if quick else "检查未登记文件与待导入重复项")
    orphans = sorted(p.relative_to(root).as_posix() for p in _files(root / "storage", cancel) if os.path.normcase(str(p)) not in refs)
    checks["orphan_storage"] = orphans
    if orphans:
        warnings.append(f"有 {len(orphans)} 个未登记文件，可能是删除文献时保留的原件")
    if not quick:
        duplicates = [p.relative_to(root).as_posix() for p in _files(root / "consume", cancel) if _sha256(p, cancel) in hashes]
        checks["duplicate_consume"] = duplicates
        if duplicates:
            warnings.append(f"consume 有 {len(duplicates)} 个已入库重复文件")
    progress.step("snapshot", "检查最近快照记录" if quick else "验证最近完整快照")
    latest = max((p for p in _files(root / "backups", cancel) if p.suffix.lower() == ".zip"),
                 key=lambda p: p.stat().st_mtime_ns, default=None)
    checks["latest_backup"] = None
    if latest is None:
        warnings.append("没有完整库快照")
    elif quick:
        checks["latest_backup"] = {"path": str(latest), "valid": None}
    else:
        try:
            info = verify_backup(latest, cancel=cancel, progress=progress, outside=root)
            checks["latest_backup"] = {"path": str(latest), "valid": True, "format_version": info["format_version"],
                                       "schema_version": info["schema_version"], "app_version": info["manifest"].get("app_version"),
                                       "warnings": info["warnings"]}
        except (SnapshotError, OSError) as exc:
            checks["latest_backup"] = {"path": str(latest), "valid": False, "error": str(exc)}
            errors.append("最近完整快照未通过校验")


def doctor(library, *, quick=False, cancel=None, progress=None):
    root = Path(library).resolve()
    result = {"ok": False, "library": str(root), "app_version": __version__, "mode": "quick" if quick else "deep",
              "errors": [], "warnings": [], "checks": {},
              "not_checked": ["original_sha256", "fts_consistency", "duplicate_consume", "backup_contents"] if quick else []}
    if not (root / LIB_DB_NAME).is_file():
        result["errors"].append(f"未找到 {root / LIB_DB_NAME}")
        return result
    try:
        # File hashing and database references belong to the same maintenance operation.
        stages = MaintenanceProgress(6 if quick else 8, progress, cancel)
        with access(root, exclusive=True, control=cancel):
            _inspect(root, result, quick, cancel, stages)
            result["timings"] = stages.finish()
    except ProcessingCancelled:
        raise
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
        result["errors"].append(str(exc))
    result["ok"] = not result["errors"]
    return result
