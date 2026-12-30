"""Desktop maintenance tasks. Paths are selected and authorised by Electron."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import secrets
import shutil
import time
import zipfile

from src.backup import backup, backup_space, read_manifest, restore, verify_backup
from src.capacity import require_space
from src.doctor import doctor
from src.db import LIB_DB_NAME
from src.fts import fts_check, fts_rebuild, index_status
from src.library_inspection import target_kind
from src.maintenance_gate import access, is_reparse
from src.model_access.contracts import ProcessingCancelled
from src.snapshot_verify import SnapshotError

from .desktop_service import inspect_library


@dataclass
class Preview:
    generation: str
    operation: str
    args: dict
    expires: float


def _cancelled(signal):
    def check():
        if signal.is_set():
            raise ProcessingCancelled("已取消库维护")
    return check


def _regular(path: str) -> Path:
    source = Path(path)
    if not source.is_absolute() or not source.is_file() or is_reparse(source):
        raise ValueError("请选择普通文件")
    return source.resolve(strict=True)


def _identity(path: Path) -> tuple:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _contents(root):
    folder = root / "backups"
    snapshots, recovery = [], []
    if not folder.is_dir() or is_reparse(folder):
        return snapshots, recovery
    for item in folder.rglob("*"):
        if not item.is_file() or is_reparse(item) or not item.resolve().is_relative_to(folder.resolve()):
            continue
        name = item.name
        if item.suffix.lower() == ".zip":
            snapshots.append(item)
        elif name.startswith(("before-confirmed-delete-", "before-delete-field-")) and item.suffix == ".sqlite3":
            recovery.append(item)
    return snapshots, recovery


def _preview_token(service, generation, operation, args):
    token = secrets.token_hex(16)
    previews = getattr(service, "_maintenance_previews", {})
    service._maintenance_previews = previews
    previews[token] = Preview(generation, operation, args, time.monotonic() + 900)
    for stale in list(previews)[:-32]:
        previews.pop(stale)
    return token


def _list(service, root, args):
    direct, recovery = _contents(root)
    verified = getattr(service, "_maintenance_verified", {})
    def info(item):
        st = item.stat()
        relative = item.relative_to(root)
        return {"name": item.name, "relative": relative.as_posix(), "bytes": st.st_size, "modified": st.st_mtime,
                "kind": "恢复前" if "pre_restore" in relative.parts else "升级前" if "release" in relative.parts else "手动",
                "verified": verified.get((str(item), _identity(item)))}
    ordered = sorted(direct, key=lambda item: item.stat().st_mtime_ns, reverse=True)
    offset = args.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ValueError("分页参数无效")
    result = []
    for item in ordered[offset:offset+30]:
        row = info(item)
        try:
            meta = read_manifest(item)
            row.update(note=str(meta.get("note") or "")[:500], schema=meta.get("schema_version"),
                       documents=meta.get("documents"), pages=meta.get("pages"), created=meta.get("created_at"))
        except (ValueError, OSError, zipfile.BadZipFile) as exc:
            row.update(error=str(exc))
        result.append(row)
    return {"snapshots": result,"count": len(direct),"recovery": [info(p) for p in sorted(recovery, reverse=True)[:50]]}


def _selected_snapshot(root, args):
    snapshot = args.get("snapshot")
    if snapshot:
        return _regular(snapshot)
    if root is None:
        raise ValueError("请选择完整快照")
    _path = root / args.get("relative", "")
    selected = _regular(str(_path))
    allowed, _ = _contents(root)
    if selected not in allowed:
        raise ValueError("请选择当前库备份列表中的完整快照")
    return selected


def _activate(service, root):
    import uuid
    info = inspect_library(root) if root is not None else None
    with service._guard:
        service.root = root
        service.demo = False
        service.generation = uuid.uuid4().hex
        service._plans.clear()
        service._deferred_model = None
        service._default_model = None
        service._read_ready = False
        service._checked_library = None
        service._vector_session = None
        if info:
            service._cache_read_session(info)
        return service.snapshot()


def _index_identity(root):
    db = root / LIB_DB_NAME
    wal = db.with_name(db.name + "-wal")
    return _identity(db), _identity(wal) if wal.exists() else None


def _index_preview(service, root, generation, check, *, notify=None, status=None):
    identity = _index_identity(root)
    if status is None:
        status = index_status(root, cancel=check, notify=notify)
    check()
    if _index_identity(root) != identity:
        raise ValueError("检查期间资料库发生变化，请重新检查索引。")
    result = dict(status, free_bytes=shutil.disk_usage(root).free)
    with service._guard:
        if service.generation != generation or service.root != root:
            raise ValueError("资料库已切换，请重新检查索引。")
        for key, old in list(getattr(service, "_maintenance_previews", {}).items()):
            if old.operation.startswith("index-"):
                service._maintenance_previews.pop(key, None)
        cached = service._checked_library[4]
        other = [w for w in cached["warnings"] if w not in cached.get("indexWarnings", ())]
        warnings = []
        if status["missing_indexes"]:
            warnings.append("该库缺少大库索引。")
        if status["legacy_pages"]:
            warnings.append("可能含旧分词，请先检查索引。")
        cached.update(indexWarnings=warnings, warnings=other + warnings)
        for operation in ("optimize", "rebuild"):
            if operation == "optimize" and not status["missing_indexes"]:
                continue
            result[operation + "Token"] = _preview_token(
                service, generation, "index-" + operation, {"identity": identity})
    return result


def _maintain_indexes(service, root, generation, operation, args, check, task):
    def notify(update):
        task.update(**update)

    with access(root, exclusive=True, control=check):
        if _index_identity(root) != args["identity"]:
            raise ValueError("资料库在预检后发生变化，请重新检查索引。")
        if operation == "index-optimize":
            status = index_status(root, optimize=True, cancel=check, notify=notify)
            message = f"已补建 {len(status['created'])} 项大库索引。"
        else:
            changed = fts_rebuild(root, cancel=check, notify=notify)
            status = index_status(root, cancel=check)
            message = f"全文索引已重建并校验，更新了 {changed:,} 页分词。请重新执行原检索。"
        if status["missing_indexes"] or (operation == "index-rebuild" and status["legacy_pages"]):
            raise ValueError("维护后的索引检查未通过，请重新检查。")
        return {"indexStatus": _index_preview(service, root, generation, check, status=status),
                "indexMessage": message}


def _sync_job(service, operation, args, generation, root):
    def run(task, signal):
        check = _cancelled(signal)
        task.update(phase="checking", message="正在检查资料库")
        if operation == "doctor":
            report = doctor(root, quick=args.get("deep") is not True, cancel=check,
                            progress=lambda update: task.update(**update))
            # Large error lists must fit the same event as the summary. CLI
            # reports retain the complete paths for offline investigation.
            for key, items in list(report["checks"].items()):
                if isinstance(items, list) and len(items) > 50:
                    report["checks"][key + "_count"] = len(items)
                    report["checks"][key] = items[:50]
            return {"report": report}
        if operation == "index-status":
            return {"indexStatus": _index_preview(service, root, generation, check,
                                                  notify=lambda update: task.update(**update))}
        if operation == "index-check":
            task.update(phase="check-fts", message="校验全文索引与分词内容")
            return {"ftsValid": fts_check(root, cancel=check)}
        if operation == "backup-space":
            task.update(phase="checking", message="清点原件并估算各盘空间")
            return {"space": backup_space(root, cancel=check)}
        if operation == "backup":
            task.update(phase="backing-up", message="正在打包并验证完整快照")
            stored = backup(root, note=args.get("note"), cancel=check)
            return {"snapshot": stored["snapshot"], "space": stored["space"]}
        snapshot = _selected_snapshot(root, args)
        identity = _identity(snapshot)
        try:
            data = verify_backup(snapshot, cancel=check)
            if _identity(snapshot) != identity:
                raise ValueError("快照在验证期间发生变化，请重新选择")
            summary = {item: data[item] for item in ("valid","checks","warnings","schema_version","target_schema","pending_migrations")}
        except SnapshotError as exc:
            summary={"valid":False,"checks":exc.checks,"error":str(exc)}
        with service._guard:
            verified = getattr(service, "_maintenance_verified", {})
            verified[(str(snapshot), identity)] = summary["valid"]
            service._maintenance_verified = dict(list(verified.items())[-80:])
        result={"validation":summary,"path":str(snapshot)}
        if operation == "prepare-restore" and summary["valid"]:
            target = Path(args["target"]).absolute()
            target_id = target_kind(target)
            if snapshot == target or snapshot.is_relative_to(target) and target_id[0] != "library":
                raise ValueError("快照与目标目录重叠")
            result["target"] = str(target)
            result["targetKind"] = target_id[0]
            from src.snapshot_restore import restore_space
            result["space"] = restore_space(target, snapshot, pre_backup=target_id[0]=="library", cancel=check)
            require_space(result["space"])
            result["preBackupDirectory"] = str(target / "backups" / "pre_restore") if target_id[0]=="library" else None
            with service._guard:
                result["token"] = _preview_token(service,generation,"restore",{
                    "snapshot":snapshot,"snapshotIdentity":identity,"target":target,"targetIdentity":target_id})
        return result
    return service.tasks.start_operation("library-"+operation, run, generation=generation,
                                         title="资料库维护").json()


def _execute_confirmed(service, generation, preview):
    op, args = preview.operation, preview.args
    source = service.root
    service.cancel_reads(wait=True)
    saved_ready = service._read_ready
    service._read_ready = False
    service._maintenance = True
    def run(task, signal):
        check = _cancelled(signal)
        try:
            if op in ("index-optimize", "index-rebuild"):
                return _maintain_indexes(service, source, generation, op, args, check, task)
            if op == "restore":
                if _identity(args["snapshot"]) != args["snapshotIdentity"] or target_kind(args["target"]) != args["targetIdentity"]:
                    raise ValueError("目标或快照在确认前已改变，请重新预检")
                task.update(phase="staging",message="正在验证快照、准备暂存目录和恢复前备份")
                result=restore(args["target"],args["snapshot"],cancel=check,committing=task.begin_commit)
                result["library"]=_activate(service,Path(result["library"]))
                return result
            from src.library_lifecycle import execute
            result=execute(op,source,args,check=check,committing=task.begin_commit)
            if op=="migrate":
                result["library"]=_activate(service,Path(result["path"]))
                result["oldPath"]=str(source)
            elif op=="delete":
                result["library"]=_activate(service,None)
                result["oldPath"]=str(source)
            elif op=="restore-archive":
                result["library"]=_activate(service,Path(result["path"]))
            return result
        finally:
            with service._guard:
                service._maintenance=False
                if service.generation==generation:
                    service._read_ready=saved_ready
    try:
        return service.tasks.start_operation("library-"+op,run,generation=generation,title="资料库维护",
             on_cancel_pending=lambda _: _abort_queued(service, generation, saved_ready)).json()
    except BaseException:
        _abort_queued(service,generation,saved_ready)
        raise


def _abort_queued(service,generation,ready):
    with service._guard:
        if service.generation==generation:
            service._maintenance=False
            service._read_ready=ready


def action(service, generation, operation, args):
    if not isinstance(args,dict):
        raise ValueError("维护参数无效")
    with service._guard:
        if service.generation != generation:
            raise ValueError("资料库已切换，请重新开始")
        root = service.root
        if operation=="list":
            return _list(service,root,args) if root else {"snapshots":[],"count":0,"recovery":[]}
        if operation in ("doctor","backup","backup-space") and root is None:
            raise ValueError("请先打开资料库")
        service._idle()
        if operation in ("index-status", "index-check"):
            root = service._library(generation)
        if operation in ("doctor","backup","backup-space","verify","prepare-restore","index-status","index-check"):
            return _sync_job(service,operation,args,generation,root)
        if operation=="prepare-lifecycle":
            from src.library_lifecycle import preview
            op=args["kind"]
            def inspect(task,signal):
                task.update(phase="checking",message="正在核对源目录和目标盘")
                check=_cancelled(signal)
                body, public=preview(op,root,args,check=check)
                check()
                with service._guard:
                    return public | {"token":_preview_token(service,generation,op,body)}
            return service.tasks.start_operation("library-prepare-lifecycle",inspect,generation=generation,title="资料库预检").json()
        if operation=="confirm":
            ticket=getattr(service,"_maintenance_previews",{}).get(args.get("token"))
            if not ticket or ticket.generation!=generation or ticket.expires<time.monotonic() or args.get("confirmed") is not True:
                raise ValueError("预检凭据已失效，请重新预检并确认")
            if ticket.operation in ("index-optimize", "index-rebuild"):
                service._library(generation)
            result = _execute_confirmed(service,generation,ticket)
            service._maintenance_previews.pop(args["token"], None)
            if ticket.operation.startswith("index-"):
                for key, other in list(service._maintenance_previews.items()):
                    if other.operation.startswith("index-") and other.generation == generation:
                        service._maintenance_previews.pop(key, None)
            return result
        raise ValueError("未知维护操作")
