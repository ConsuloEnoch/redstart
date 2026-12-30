"""Foreground desktop queue for CLI imports and recovery, with local continuation."""
from __future__ import annotations

from contextlib import closing, ExitStack
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from .cli_previews import library_identity, load_preview, save_preview
from .db import connect, LIB_DB_NAME
from .library_lock import _path_lock
from .maintenance_gate import LibraryBusyError, is_reparse
from .runtime_paths import runtime_dir
from .service_errors import ServiceError, map_exception


def _service(root):
    from gui.desktop_service import DesktopService
    from gui.tasks import TaskManager
    from .config import load_config

    library_identity(root)
    workers = load_config(root).get("processing", {}).get("workers")
    service = DesktopService(TaskManager(cloud_limit=workers))
    service.tasks.foreground = True
    service.open(str(root))
    return service


def _scan(service, source, mode, engine, processing):
    if not source.exists() or is_reparse(source):
        raise ValueError("请选择有效的普通来源文件或目录。")
    if source.suffix.lower() == ".zip" and source.is_file():
        raise ValueError("ZIP 文本语料请用 import bulk --dry-run 预检和 import bulk 导入。")
    job = service.plan_start([{"path": str(source), "kind": "directory" if source.is_dir() else "file",
                               "grant_id": uuid.uuid4().hex}], service.generation, folder_mode=mode)
    while service.tasks.active:
        time.sleep(.04)
    terminal = service.tasks.get(job["task_id"])
    if terminal.state != "done":
        raise ValueError(terminal.error or terminal.message)
    plan_id = terminal.result["plan"]["id"]
    plan = service._plans[plan_id]
    assignments = [{"id": unit["id"], "title": unit["title"]} for unit in plan["units"]]
    from gui.admission import MAX_DOCUMENTS
    if not 1 <= len(assignments) <= MAX_DOCUMENTS:
        raise ValueError(f"单次计划须包含 1–{MAX_DOCUMENTS} 篇文献，更多文本请使用 import bulk。")
    report = service.import_review(plan_id, service.generation, assignments, engine, processing)
    # IDs are private to this preflight. Recheck names and actual digests in
    # the next process, never trust incoming paths, assignments or engine IDs.
    evidence = [[u["title"], [[str(f.path), f.size, f.digest, f.pages, f.status] for f in u["files"]]]
                for u in plan["units"]]
    digest = hashlib.sha256(json.dumps([engine, mode, processing, evidence,
                                        report["ready_count"], report["blocked_count"], report["duplicate_count"]],
                                       ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return report, assignments, digest


def prepare_import(library, source, mode, options):
    if not isinstance(options, dict) or set(options) - {"engine", "processing"}:
        raise ValueError("导入计划只接受 engine 和 processing。")
    engine, processing = options.get("engine", "text"), options.get("processing")
    if engine not in ("text", "store", "profile") or (processing is not None and not isinstance(processing, dict)):
        raise ValueError("请指定 text、store 或已保存的 profile。")
    if engine == "profile" and not (processing and isinstance(processing.get("ingestion"), dict)):
        raise ValueError("使用模型须提供当前业务配置和明确的服务授权。")
    root = Path(library).resolve()
    path = Path(source).absolute()
    service = _service(root)
    report, assignments, revision = _scan(service, path, mode, engine, processing)
    token = report["plan_id"]
    # Store only local references and a digest. No OCR text, profile or credential.
    save_preview(root, "import", token, dict(source=str(path), mode=mode, engine=engine,
                 revision=revision, has_processing=processing is not None), 900)
    # The desktop paginates these rows. A CLI preview must expose the full
    # target list before allowing a batch beyond the first 50 documents.
    for offset in range(len(report["units"]), report["total"], 50):
        cached = service._plans[token]["_review_cache"]
        if cached["revision"] != report["revision"]:
            raise ValueError("预检结果已改变，请重新检查。")
        report["units"].extend(cached["units"][offset:offset + 50])
    # Keep same-titled documents distinguishable without exposing absolute paths.
    base = path if path.is_dir() else path.parent
    names = {unit["id"]: [f.path.relative_to(base).as_posix() for f in unit["files"]]
             for unit in service._plans[token]["units"]}
    for unit in report["units"]:
        unit["relative_files"] = names[unit["id"]]
    return {**report, "revision": revision, "submission_id": token,
            "submit_payload": {"plan_id": token, "revision": revision}, "expires_in": 900}


def _submit(service, payload, *, allow_remote):
    from gui import document_imports
    if not isinstance(payload, dict) or not payload.get("plan_id") or not payload.get("revision"):
        raise ValueError("请提供 import plan 返回的 submit_payload。")
    token = payload["plan_id"]
    ticket, _ = load_preview(service.root, "import", token)
    if (ticket["revision"] != payload["revision"] or payload.get("submission_id", token) != token
            or set(payload) - {"plan_id", "revision", "submission_id", "processing"}):
        raise ValueError("提交内容与预检不一致，请重新预检。")
    prior = document_imports.submission(service, service.generation, token)
    if prior is not None:
        return {**prior, "replayed": True}
    processing = payload.get("processing")
    if ticket["has_processing"] != (processing is not None):
        raise ValueError("请按预检原样提供 processing。")
    if processing and not allow_remote:
        config = processing.get("ingestion", {}) if isinstance(processing, dict) else {}
        if any((config.get(role) or {}).get("enabled") for role in ("parser", "embedding")):
            raise ValueError("此计划启用了模型服务，请核对发送范围后使用 --allow-remote。")
    report, assignments, actual = _scan(service, Path(ticket["source"]), ticket["mode"], ticket["engine"], processing)
    if actual != ticket["revision"]:
        raise ValueError("来源或业务配置已改变，请重新预检。")
    return service.import_submit(report["plan_id"], service.generation, report["revision"], assignments,
                                 ticket["engine"], processing, token)


def _query(service, request):
    from gui import document_imports, recoverable_tasks, task_batches
    action = request["action"]
    generation = service.generation
    if action == "batches":
        return task_batches.batches(service, generation, request["offset"])
    if action == "pending":
        return recoverable_tasks.pending(service, generation, request["offset"], request["limit"])
    if action == "docs":
        return document_imports.documents(service, generation, request["offset"], request["limit"],
                                          request["query"], request["status"], request["sid"])
    if action == "batch-op":
        jobs = [int(x) for x in request["jobs"].split(",") if x.strip()]
        return task_batches.operate(service, generation, request["sid"], request["op"], jobs,
                                    confirmed=request["confirm"] is True)
    raise ValueError("任务操作无效。")


def _local_task(service, args, request):
    from gui import recoverable_tasks
    if args.action == "submit":
        return _submit(service, request, allow_remote=args.allow_remote)
    if args.action == "batch-op" and args.op in ("recover", "retry_failed") and not args.allow_remote:
        selected = [int(n) for n in request["jobs"].split(",") if n.strip()]
        with closing(connect(service.root / LIB_DB_NAME)) as conn:
            cloud = conn.execute("""SELECT 1 FROM pending_jobs
                WHERE submission_id=? AND job_id IN (SELECT value FROM json_each(?))
                AND EXISTS(SELECT 1 FROM json_each(summary,'$.model_business.services')) LIMIT 1""",
                                 (request["sid"], json.dumps(selected))).fetchone()
        if cloud:
            raise ValueError("所选任务包含云端模型，请核对原处理范围后使用 --allow-remote。")
    if args.action == "retry":
        return recoverable_tasks.retry(service, service.generation, args.job_id,
                                       {"remote_confirmed": args.confirm and args.allow_remote})
    if args.action == "dismiss":
        return recoverable_tasks.dismiss(service, service.generation, args.job_id)
    return _query(service, request)


def _send(folder, request):
    """Relay only status and scoped controls to the current CLI owner. Never start work on timeout."""
    if request.get("action") not in ("batches", "pending", "docs", "batch-op") or (
        request["action"] == "batch-op" and request["op"] not in ("pause", "resume", "cancel")
    ):
        raise LibraryBusyError("已有命令行任务在运行，请等待完成。")
    try:
        session = (folder / "active").read_text(encoding="ascii")
    except OSError:
        raise LibraryBusyError("任务会话正在切换，请稍后重试。") from None
    key = uuid.uuid4().hex
    draft, message, reply = (folder / f"{key}.{ext}" for ext in ("tmp", "request", "reply"))
    try:
        envelope = {"session": session, "deadline": time.time() + 10, "request": request}
        draft.write_text(json.dumps(envelope), encoding="utf8")
        draft.replace(message)
        until = time.monotonic() + 12
        while time.monotonic() < until:
            if reply.is_file():
                answer = json.loads(reply.read_text(encoding="utf8"))
                if "error" in answer:
                    raise ServiceError(**answer["error"])
                return answer["result"]
            time.sleep(.05)
        raise LibraryBusyError("任务会话未在时限内回应，请核对任务状态。未自动重发操作。")
    finally:
        for path in (draft, message, reply):
            path.unlink(missing_ok=True)


def _serve(folder, session, service):
    for path in folder.glob("*.request"):
        if (not re.fullmatch(r"[0-9a-f]{32}\.request", path.name)
                or not path.is_file() or is_reparse(path)):
            continue
        try:
            if path.stat().st_size > 128 * 1024:
                continue
            envelope = json.loads(path.read_text(encoding="utf8"))
            path.unlink()
        except (OSError, ValueError):
            continue
        try:
            if envelope["session"] != session or envelope["deadline"] < time.time():
                continue
            request = envelope["request"]
            if request["action"] == "batch-op" and request["op"] not in ("pause", "resume", "cancel"):
                raise ValueError("活动会话只接受暂停、继续和取消。")
            answer = {"result": _query(service, request)}
        except Exception as exc:
            error = map_exception(exc)
            answer = {"error": dict(error.to_dict(), exit_code=error.exit_code)}
        draft = path.with_suffix(".writing")
        try:
            with draft.open("x", encoding="utf8") as stream:
                json.dump(answer, stream, ensure_ascii=False)
            draft.replace(path.with_suffix(".reply"))
        except OSError:
            # A disconnected observer must not stop an accepted document job.
            continue


def _wait(service, folder, session):
    while service.tasks.active:
        _serve(folder, session, service)
        time.sleep(.08)


def execute(args, payload=None):
    """Run a real TaskManager until completion, including jobs created by retries."""
    root = Path(args.library).resolve()
    key = hashlib.sha256(json.dumps(library_identity(root)).encode()).hexdigest()
    folder = runtime_dir() / "cli-tasks" / key
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if is_reparse(folder) or is_reparse(folder.parent):
        raise ValueError("任务会话目录无效。")
    request = {} if args.action == "submit" else dict(
        action=args.action, offset=args.offset, limit=args.limit, query=args.query or "",
        status=args.status or "all", sid=args.submission_id, op=args.op, jobs=args.jobs or "", confirm=args.confirm)
    with ExitStack() as stack:
        try:
            stack.enter_context(_path_lock(folder / "owner", timeout=0))
        except LibraryBusyError:
            return _send(folder, request)
        service = _service(root)
        session = uuid.uuid4().hex
        marker = folder / "active"
        marker.write_text(session, encoding="ascii")
        try:
            result = _local_task(service, args, payload if args.action == "submit" else request)
            _wait(service, folder, session)
            if args.action == "submit" and result.get("accepted_count"):
                with closing(connect(root / LIB_DB_NAME)) as conn:
                    outcomes = dict(conn.execute("""SELECT status,count(*) FROM job_history
                        WHERE submission_id=? AND kind='ingest' GROUP BY status""", (result["submission_id"],)))
                result["outcomes"] = outcomes
                result["state"] = "done" if outcomes.get("done", 0) == result["accepted_count"] else "partial"
            elif args.action == "retry" and result.get("task_id"):
                result = service.tasks.get(result["task_id"]).json()
            return result
        finally:
            if service.tasks.active:
                service.tasks.cancel_and_wait()
            marker.unlink(missing_ok=True)
