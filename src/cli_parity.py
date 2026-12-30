"""CLI-to-GUI parity noun-group commands for ``sk`` (Stage 3).

Reuses the existing authoritative ``src/*`` and ``gui/*`` service modules via a
minimal synchronous headless host adapter — zero duplicated business logic.
Every command outputs pure UTF-8 JSON on stdout when ``--json`` is passed and
reports structured ``ServiceError`` payloads on failure.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
import uuid
from typing import Any

from . import cite, edition_scope, item_time, library_inspection, library_lifecycle, location_uri, reader, repo, vector_search
from .db import LIB_DB_NAME, connect
from .library_lock import library_lock
from .maintenance_gate import access
from .service_errors import ServiceError, map_exception


def _emit(data: Any, as_json: bool, text_fallback: str | None = None) -> None:
    if as_json:
        from .cli_json import emit
        emit(data)
        return
    if text_fallback is not None:
        print(text_fallback)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _fail(exc: BaseException, as_json: bool) -> None:
    if as_json and isinstance(exc, KeyboardInterrupt):
        raise exc
    err = exc if isinstance(exc, ServiceError) else map_exception(exc)
    if as_json:
        _emit({"error": err.to_dict()}, True)
    else:
        print(f"✗ [{err.code}] {err.message}", file=sys.stderr)
    raise SystemExit(err.exit_code)


def _read_json_arg(raw: str | None, *, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    text = sys.stdin.read() if raw == "-" else (Path(raw[1:]).read_text(encoding="utf-8") if raw.startswith("@") else raw)
    return json.loads(text)


class _SyncTaskResult:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


class _SyncTaskContext:
    def __init__(self) -> None:
        self.meta: dict[str, Any] = {}

    def update(self, **kwargs: Any) -> None:
        self.meta.update(kwargs)

    def note(self, message: str) -> None:
        self.meta["note"] = message

    def checkpoint(self, _item_id: str) -> bool:
        return True

    def file_update(self, _item_id: str, **kwargs: Any) -> None:
        pass


class _SyncTasks:
    def start_operation(self, kind: str, fn, *, generation: str = "", title: str = "", **_kwargs: Any) -> _SyncTaskResult:
        cancel = threading.Event()
        ctx = _SyncTaskContext()
        result = fn(ctx, cancel)
        return _SyncTaskResult({"kind": kind, "state": "done", "title": title, "generation": generation, "result": result})

    def document_busy(self, _generation: str, _doc_id: int) -> bool:
        return False

    def active_count(self) -> int:
        return 0


class _CliDesktopHost:
    """Minimal synchronous DesktopService-compatible shim for headless CLI calls."""

    def __init__(self, library_path: str | Path, *, allow_implicit_upgrade: bool = False) -> None:
        self.root = Path(library_path).resolve()
        self.generation = "cli-" + uuid.uuid4().hex[:12]
        self._guard = threading.RLock()
        self.tasks = _SyncTasks()
        self.allow_implicit_upgrade = allow_implicit_upgrade
        self._field_previews: dict[str, Any] = {}
        self._edition_uploads: dict[str, Any] = {}
        self._maintenance_previews: dict[str, Any] = {}
        self._label_previews: dict[str, Any] = {}
        self._reader_monitor = None
        self._reader_monitor_root = None

    def _library(self, generation: str | None = None) -> Path:
        if generation is not None and generation != self.generation:
            raise ServiceError("conflict", "会话标识不一致。")
        if not (self.root / LIB_DB_NAME).is_file():
            raise ServiceError("not_found", f"资料库不存在：{self.root}")
        return self.root

    def _idle(self) -> None:
        return None

    def task_library_snapshot(self) -> dict[str, Any]:
        return {"path": str(self.root), "generation": self.generation}

    def close(self) -> None:
        for rec in list(self._edition_uploads.values()):
            try:
                rec["stream"].close()
            except Exception:
                pass
        self._edition_uploads.clear()


def _inspect_ro(root: Path) -> dict[str, Any]:
    db = root / LIB_DB_NAME
    if not db.is_file():
        raise ServiceError("not_found", f"资料库不存在：{root}")
    with access(root, exclusive=False):
        uri = db.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            schema = library_inspection.validate_schema(conn, allow_pending=False)
            target = library_inspection.latest_schema()
            edition_scope.read_scope(conn)
            stats = repo.stats(conn)
            lib_uuid = reader.library_uuid(conn)
            pending = list(range(schema + 1, target + 1))
            return {
                "path": str(root),
                "name": root.name,
                "libraryUuid": lib_uuid,
                "schemaVersion": schema,
                "targetSchema": target,
                "pendingMigrations": pending,
                "mode": "needs_upgrade" if pending else "ready",
                "counts": stats,
            }


# ---------- library ----------

def _cmd_library(args) -> None:
    root = Path(args.library).resolve()
    action = args.action
    try:
        if action == "inspect":
            _emit(_inspect_ro(root), args.json)
            return
        if action == "upgrade":
            if not args.confirm:
                info = _inspect_ro(root)
                raise ServiceError("invalid_input", "升级前请核对备份并显式传入 --confirm。", details=info, exit_code=2)
            from .backup import backup
            from .db import init_library
            info = _inspect_ro(root)
            if not info["pendingMigrations"]:
                _emit({"upgraded": False, "schemaVersion": info["schemaVersion"], "migrations": []}, args.json)
                return
            with access(root, exclusive=True), library_lock(root, timeout=0):
                snap = backup(root, note=f"升级至结构 {info['targetSchema']} 前自动备份")
                conn, ran = init_library(root)
                conn.close()
            _emit({"upgraded": True, "migrations": ran, "backup": snap["snapshot"], "schemaVersion": library_inspection.latest_schema()}, args.json)
            return
        if action == "backup-list":
            bdir = root / "backups"
            rows = []
            if bdir.is_dir():
                for item in sorted(bdir.rglob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
                    st = item.stat()
                    rows.append({"name": item.name, "relative": str(item.relative_to(root)).replace("\\", "/"), "bytes": st.st_size})
            _emit({"backups": rows}, args.json)
            return
        if action in ("migrate", "copy", "archive-delete", "restore-archive"):
            if action == "restore-archive":
                from . import library_archive
                if not args.archive or not args.destination:
                    raise ServiceError("invalid_input", "restore-archive 需要 --archive 和 --destination。", exit_code=2)
                result = library_archive.read_archive(Path(args.archive), Path(args.destination))
                _emit({"restored": True, "result": result}, args.json)
                return
            if action in ("migrate", "copy") and not args.destination:
                raise ServiceError("invalid_input", f"{action} 需要 --destination。", exit_code=2)
            op = "delete" if action == "archive-delete" else action
            op_args = {"destination": args.destination} if args.destination else {}
            body, public = library_lifecycle.preview(op, root, op_args)
            if not args.confirm:
                _emit({"preview": True, "operation": op, "requiresConfirm": True, "details": public}, args.json)
                return
            result = library_lifecycle.execute(op, root, body, check=lambda: None, committing=lambda: None)
            _emit({"executed": True, "operation": op, "result": result}, args.json)
            return
    except BaseException as exc:
        _fail(exc, args.json)


# ---------- entry ----------

def _cmd_entry(args) -> None:
    from gui import catalogue_admin
    host = _CliDesktopHost(args.library)
    try:
        if args.action == "get":
            res = catalogue_admin.action(host, host.generation, "read", {"id": args.doc_id})
            _emit(res, args.json)
            return
        if args.action == "create":
            meta = _read_json_arg(args.meta_json, default={})
            if args.title:
                meta["title"] = args.title
            values = _read_json_arg(args.values_json, default={})
            payload: dict[str, Any] = {
                "requestId": args.request_id or ("cli-" + secrets.token_hex(12)),
                "metadata": meta,
                "values": values,
            }
            if args.item_time is not None:
                payload["itemTime"] = args.item_time
            res = catalogue_admin.action(host, host.generation, "create", payload)
            _emit(res, args.json)
            return
        if args.action == "edit":
            meta = _read_json_arg(args.meta_json, default={})
            values = _read_json_arg(args.values_json, default={})
            payload = {
                "id": args.doc_id,
                "uuid": args.uuid,
                "expected": args.expected,
                "metadata": meta,
                "values": values,
            }
            if args.item_time is not None:
                payload["itemTime"] = args.item_time
            res = catalogue_admin.action(host, host.generation, "edit", payload)
            _emit(res, args.json)
            return
        if args.action == "time":
            with library_lock(host.root, timeout=2), closing(connect(host.root / LIB_DB_NAME)) as conn, conn:
                if repo.get_document(conn, args.doc_id) is None:
                    raise ServiceError("not_found", f"文献 #{args.doc_id} 不存在。")
                if args.clear:
                    item_time.clear_item_time(conn, args.doc_id)
                    value = None
                elif args.value is not None:
                    value = item_time.set_item_time(conn, args.doc_id, args.value)
                else:
                    value = item_time.get_item_time(conn, args.doc_id)
            _emit({"docId": args.doc_id, "itemTime": value}, args.json)
            return
    except BaseException as exc:
        _fail(exc, args.json)
    finally:
        host.close()


# ---------- field ----------

def _cmd_evidence(args) -> None:
    from . import catalogue_evidence
    try:
        if args.action == "apply":
            if not args.accept or not args.confirm_token:
                raise ValueError("请提供 --confirm-token 和 --accept，核对题录并保存所选原文备注。")
            selected = [int(seq) for seq in args.accept.split(",")]
            result = catalogue_evidence.apply(args.library, args.doc_id, args.confirm_token, selected)
        else:
            if not args.pages:
                raise ValueError("请用 --pages 明确指定采用版页码，例如 1,3,5。")
            pages = [int(page) for page in args.pages.split(",")]
            provider = None
            if args.allow_remote:
                from .llm import get_provider
                provider = get_provider(args.library)
            result = catalogue_evidence.preview(args.library, args.doc_id, pages,
                    supplied=_read_json_arg(args.candidates_json), provider=provider)
        _emit(result, args.json)
    except Exception as exc:
        _fail(exc, args.json)


def _cmd_field(args) -> None:
    from gui import catalogue_admin
    host = _CliDesktopHost(args.library)
    try:
        if args.action == "list":
            items = []
            offset = 0
            while True:
                page = catalogue_admin.action(host, host.generation, "fields", {"offset": offset})
                items.extend(page["fields"])
                if page["nextOffset"] is None:
                    break
                offset = page["nextOffset"]
            _emit({"fields": items, "labels": page["labels"]}, args.json)
            return
        if args.action == "save":
            data = _read_json_arg(args.data_json)
            if not isinstance(data, dict):
                raise ServiceError("invalid_input", "field save 需要 --json-data 对象。", exit_code=2)
            _emit(catalogue_admin.action(host, host.generation, "field-save", data), args.json)
            return
        if args.action == "delete":
            from .cli_previews import consume_field, save_preview
            if not args.field_id:
                raise ServiceError("invalid_input", "field delete 需要 --field-id。", exit_code=2)
            if not args.confirm_token:
                prev = catalogue_admin.action(host, host.generation, "field-preview", {"id": args.field_id})
                save_preview(host.root, "field", prev["token"], host._field_previews[prev["token"]][2], 300)
                _emit({"preview": True, "expires_in": 300, **prev}, args.json)
                return
            consume_field(host, args.confirm_token, args.field_id)
            res = catalogue_admin.action(host, host.generation, "field-delete", {"token": args.confirm_token, "confirmed": True})
            _emit(res, args.json)
            return
    except BaseException as exc:
        _fail(exc, args.json)
    finally:
        host.close()


# ---------- catalogue ----------

def _cmd_catalogue(args) -> None:
    from gui import catalogue_admin
    host = _CliDesktopHost(args.library)
    try:
        if args.action == "export":
            out = Path(args.out).resolve()
            identity = None
            if out.exists():
                st = out.stat()
                identity = [st.st_size, int(st.st_mtime_ns // 1_000_000)]
            query = _read_json_arg(args.query_json, default={})
            ids = [int(x) for x in args.docs.split(",") if x.strip()] if args.docs else None
            columns = [c.strip() for c in args.columns.split(",") if c.strip()]
            res = catalogue_admin.action(host, host.generation, "export", {
                "destination": str(out),
                "destinationIdentity": identity,
                "scope": args.scope,
                "query": query,
                "ids": ids,
                "sort": args.sort,
                "descending": bool(args.desc),
                "columns": columns,
                "raw": bool(args.raw),
            })
            _emit(res, args.json)
            return
    except BaseException as exc:
        _fail(exc, args.json)
    finally:
        host.close()


# ---------- edition ----------

def _cmd_edition(args) -> None:
    from gui import catalogue_admin
    host = _CliDesktopHost(args.library)
    try:
        payload = _read_json_arg(args.payload_json, default={})
        if not isinstance(payload, dict):
            raise ServiceError("invalid_input", "--payload-json 须为 JSON 对象。", exit_code=2)
        if args.doc_id is not None:
            payload.setdefault("id", args.doc_id)
        if args.uuid:
            payload.setdefault("uuid", args.uuid)
        res = catalogue_admin.action(host, host.generation, "edition-" + args.action, payload)
        _emit(res, args.json)
    except BaseException as exc:
        _fail(exc, args.json)
    finally:
        host.close()


# ---------- import ----------

def _archive_payload(raw):
    from .archive_records import MAX_TOTAL_BYTES, unique_object
    if raw == "-":
        raw = sys.stdin.read(MAX_TOTAL_BYTES + 1)
    elif raw.startswith("@"):
        path = Path(raw[1:])
        if path.stat().st_size > MAX_TOTAL_BYTES:
            raise ValueError("档案输入超过 64 MiB。")
        raw = path.read_text(encoding="utf-8-sig")
    if len(raw.encode("utf-8")) > MAX_TOTAL_BYTES:
        raise ValueError("档案输入超过 64 MiB。")
    return json.loads(raw.lstrip("\ufeff"), object_pairs_hook=unique_object)


def _archive_command(args):
    from .archive_agent import PreviewRows, query
    from .archive_import import StalePlan, import_archives
    if (args.path or args.manifest or args.recipe or args.include_glob or args.exclude_glob
            or args.page_marker_regex or args.page_label_template or args.drop_preamble
            or args.workers is not None or args.allow_remote or args.split_mode != "by_file"):
        raise ValueError("档案命令不支持其他导入或远端参数。")
    if args.action in ("archive-status", "archive-receipt"):
        if (args.new_edition or args.expect_plan or args.with_backup or args.source or args.details
                or args.offset is not None or args.dry_run or args.batch_docs != 50):
            raise ValueError("档案查询不接受写入参数。")
        params = _archive_payload(args.payload_json) if args.payload_json else {}
        supplied = dict(limit=args.limit, after=args.after, archive=args.archive_name or None,
                        state=args.state, identifiers=args.identifier, submission_id=args.submission_id)
        if not isinstance(params, dict) or any(k in params and v is not None for k, v in supplied.items()):
            raise ValueError("请使用查询对象，且不要重复指定同一参数。")
        params.update({k: v for k, v in supplied.items() if v is not None})
        return query(args.library, args.action.replace("-", "_"), params)
    if args.state or args.identifier or args.submission_id or args.after is not None:
        raise ValueError("请用 archive-status 或 archive-receipt 查询。")
    if (args.source is None) == (args.payload_json is None):
        raise ValueError("请给出 --source 或 --payload-json 记录数组，两者选一。")
    if args.details:
        if not args.dry_run:
            raise ValueError("明细分页仅用于 --dry-run，实写结果请用 archive-receipt。")
    elif args.limit is not None or args.offset is not None:
        raise ValueError("分页须指定 --details 和 --dry-run。")
    source = args.source
    if args.payload_json is not None:
        source = _archive_payload(args.payload_json)
        if not isinstance(source, list):
            raise ValueError("请提供档案记录数组。")

    def archive_progress(stage, done, total):
        if total >= 250:
            print(f"档案{stage} {done}/{total} 件", file=sys.stderr, flush=True)

    details = PreviewRows() if args.details else None
    try:
        result = import_archives(args.library, source, archive=args.archive_name,
                                 text_only=args.action == "archive-text", new_edition=args.new_edition,
                                 dry_run=args.dry_run, batch_docs=args.batch_docs, expect_plan=args.expect_plan,
                                 progress=None if args.json else archive_progress, with_backup=args.with_backup,
                                 on_row=details.add if details else None)
    except StalePlan as exc:
        raise ServiceError("preview_stale", str(exc), exit_code=2) from exc
    if details:
        result["details"] = details.page(scope=args.details, offset=args.offset or 0,
                                         limit=args.limit if args.limit is not None else 50)
    return result


def _cmd_import(args) -> None:
    from . import bulk_ingest, cli_tasks
    try:
        with_vectors = bool(getattr(args, 'embed', False) or getattr(args, 'embedding_model_id', None))
        if with_vectors and args.action != "bulk":
            raise ValueError("此向量参数只适用于 import bulk，其他导入请在 processing 中选择模型。")
        if not with_vectors and (getattr(args, 'vector_dimension', None) is not None or getattr(args, 'ingestion_config', None)):
            raise ValueError("请用 import bulk --embed 明确启用向量化。")
        if args.action in ("archives", "archive-text", "archive-status", "archive-receipt"):
            result = _archive_command(args)
            _emit(result, args.json)
            if result.get("error_count") or result.get("status") == "cancelled":
                raise SystemExit(2)
            return
        if args.action == "publication-dates":
            from .publication_dates import import_publication_dates
            if not args.manifest:
                raise ValueError("import publication-dates 需要 --manifest 指定 UTF-8 CSV 清单。")
            if args.dry_run and args.expect_plan is not None:
                raise ValueError("请分开执行 --dry-run 预检和 --expect-plan 提交。")
            if (args.archive_name or args.new_edition or args.with_backup or args.details or args.state
                    or args.identifier or args.submission_id or args.after is not None or args.offset is not None
                    or args.path or args.source or args.payload_json or args.recipe or args.include_glob
                    or args.exclude_glob or args.page_marker_regex or args.page_label_template or args.drop_preamble
                    or args.workers is not None or args.limit is not None or args.allow_remote
                    or args.split_mode != "by_file" or args.batch_docs != 50):
                raise ValueError("报刊清单仅支持 --manifest、--dry-run、--expect-plan 和 --json。")
            _emit(import_publication_dates(args.library, args.manifest, expect_plan=args.expect_plan), args.json)
            return
        if (args.archive_name or args.new_edition or args.expect_plan or args.with_backup or args.details
                or args.state or args.identifier or args.submission_id or args.after is not None or args.offset is not None):
            raise ValueError("档案参数仅适用于档案预检、写入和查询。")
        if args.action == "plan":
            if not args.path:
                raise ValueError("import plan 需要 --path。")
            if args.include_glob or args.exclude_glob:
                raise ValueError("计划不支持通配符筛选，请用 import bulk。")
            report = cli_tasks.prepare_import(args.library, args.path, args.split_mode,
                                              _read_json_arg(args.payload_json, default={}))
            _emit(report, args.json)
            return
        if args.action == "preflight":
            if not args.path:
                raise ServiceError("invalid_input", "import preflight 需要 --path。", exit_code=2)
            report = bulk_ingest.preflight_source(
                args.path,
                split_mode=args.split_mode,
                include_glob=args.include_glob,
                exclude_glob=args.exclude_glob,
            )
            _emit(report, args.json)
            return
        if args.action == "bulk":
            if not args.source:
                raise ServiceError("invalid_input", "import bulk 需要 --source（目录或 ZIP 文件）。", exit_code=2)
            vector_options = {}
            if with_vectors:
                from . import cli_business
                snapshot, vector_options, preview = cli_business.bulk_vector_options(args)
            def _progress(info: dict[str, Any]) -> None:
                if not args.json:
                    print(
                        f"  已入库 {info['docs_inserted']} 篇 / {info['pages_inserted']} 页"
                        f"（跳过重复 {info['skipped_dup']}，失败 {info['failed']}，耗时 {info['elapsed_seconds']}s）",
                        file=sys.stderr,
                        flush=True,
                    )
            res = bulk_ingest.bulk_ingest(
                args.library,
                args.source,
                recipe_path=args.recipe,
                manifest_path=args.manifest,
                include_glob=args.include_glob,
                exclude_glob=args.exclude_glob,
                page_marker_regex=args.page_marker_regex,
                page_label_template=args.page_label_template,
                drop_preamble=True if args.drop_preamble else None,
                workers=args.workers,
                batch_docs=args.batch_docs,
                limit=args.limit,
                dry_run=bool(args.dry_run),
                progress_cb=_progress,
                **vector_options,
            )
            if with_vectors:
                if args.dry_run:
                    preview["pending_vector_bytes"] = preview["pending_chunks"] * snapshot["config"]["embedding"]["dimension"] * 4
                    res["embedding"] = preview
                else:
                    res["embedding"] = cli_business.embed_bulk_sources(
                        args, snapshot, vector_options["committed_sources"], res["job_id"])
                    if res["embedding"]["status"] in {"partial", "cancelled"}:
                        res["status"] = "partial"
            _emit(res, args.json)
            if res.get("failed_count") or res.get("validation_error_count") or res.get("status") == "partial":
                raise SystemExit(2)
            return
        if args.action == "meta-batch":
            if not args.manifest:
                raise ServiceError("invalid_input", "import meta-batch 需要 --manifest（JSONL 或 CSV）。", exit_code=2)
            res = bulk_ingest.bulk_update_metadata(
                args.library,
                args.manifest,
                dry_run=bool(args.dry_run),
            )
            _emit(res, args.json)
            if res["error_count"] or res["not_found_count"]:
                raise SystemExit(2)
            return
        if args.action == "submit":
            result = cli_tasks.execute(args, _read_json_arg(args.payload_json))
            _emit(result, args.json)
            if result.get("rejected_count") or result.get("state") == "partial":
                raise SystemExit(2)
            return
    except BaseException as exc:
        if isinstance(exc, SystemExit):
            raise
        _fail(exc, args.json)


# ---------- task ----------

def _cmd_task(args) -> None:
    from . import cli_tasks
    try:
        if args.action == "concurrency":
            from .config import load_config, save_config
            from .cli_previews import library_identity
            root = Path(args.library).resolve()
            library_identity(root)
            with library_lock(root):
                cfg = load_config(root)
                if args.value is not None:
                    if not 1 <= args.value <= 4:
                        raise ValueError("并发上限须为 1–4。")
                    cfg.setdefault("processing", {})["workers"] = args.value
                    save_config(root, cfg)
                _emit({"workers": cfg.get("processing", {}).get("workers", 1)}, args.json)
        else:
            result = cli_tasks.execute(args)
            _emit(result, args.json)
            if result.get("state") in ("failed", "partial"):
                raise SystemExit(2)
    except BaseException as exc:
        if isinstance(exc, SystemExit):
            raise
        _fail(exc, args.json)


# ---------- vector ----------

def _cmd_vector(args) -> None:
    root = Path(args.library).resolve()
    try:
        if args.action in ('spaces', 'select', 'fast-status', 'estimate', 'build', 'verify', 'remove'):
            from .vector_maintenance import run
            if args.action in ('select', 'remove') and (not args.confirm or not args.space_id):
                raise ServiceError('invalid_input', '请提供 --space-id 和 --confirm 确认本次操作。', exit_code=2)
            action = 'status' if args.action == 'fast-status' else args.action
            _emit(run(root, action, space_id=args.space_id), args.json)
            return
        filters = {
            "title": args.title or "", "author": args.author or "", "archive": args.archive or "",
            "identifier": args.identifier or "", "publisher": args.publisher or "", "pub_place": args.pub_place or "",
            "customConditions": _read_json_arg(args.custom_json, default=[]),
            "docType": args.doc_type or "",
            "tag": args.tag or "",
            "isbn": args.isbn or "",
            "pubFrom": args.pub_from or "",
            "pubTo": args.pub_to or "",
            "unknownYearOnly": bool(args.pub_year_unknown),
            "itemTimeFrom": args.item_time_from or "",
            "itemTimeTo": args.item_time_to or "",
            "timeFrom": args.time_from or "",
            "timeTo": args.time_to or "",
            "confirmedOnly": bool(args.confirmed_only),
        }
        scope = [int(x) for x in args.docs.split(",") if x.strip()] if args.docs else None
        if args.action == "status":
            with closing(connect(root / LIB_DB_NAME)) as conn:
                status = vector_search.public_status(vector_search.inspect_vector_status(root, filters, scope, conn=conn))
            _emit(status, args.json)
            return
        if args.action == "context":
            if args.doc_id is None or not args.chunk_id:
                raise ServiceError("invalid_input", "vector context 需要 --doc-id 与 --chunk-id。", exit_code=2)
            with closing(connect(root / LIB_DB_NAME)) as conn:
                res = vector_search.get_chunk_context(conn, args.doc_id, args.chunk_id, window=args.window, filters=filters, scope=scope)
            _emit(res, args.json)
            return
        if args.action == "search":
            if not args.query:
                raise ServiceError("invalid_input", "vector search 需要 --query。", exit_code=2)
            rank_by = args.rank_by
            from .vector_retrieval import SearchOptions, finish_rerank, public_ranking
            options = SearchOptions.parse(vars(args), rank_by)
            result = {"rankBy": rank_by, "rows": [], "matchedDocsTotal": 0}
            if rank_by == "passage":
                result["passageGroups"] = {}
            with closing(connect(root / LIB_DB_NAME)) as conn:
                conn.execute("BEGIN")
                prepared = vector_search.prepare_vector_query(conn, root, args.query, filters=filters, scope=scope)
                if prepared.short_circuit_empty and not options.fulltext_only(prepared):
                    _emit(result | {"status": prepared.status,
                                    "egress": {"sent": False, "reason": prepared.empty_reason}}, args.json)
                    return
            if not options.fulltext_only(prepared) and not args.allow_remote:
                raise ServiceError("remote_disabled", "vector search 会将查询文本发送至配置的向量服务；请显式传入 --allow-remote。", exit_code=2)
            qvec, encode_ms = ((None, 0.0) if options.fulltext_only(prepared)
                               else vector_search.encode_query_vector(prepared))
            encoded = qvec is not None
            with closing(connect(root / LIB_DB_NAME)) as conn:
                conn.execute("BEGIN")
                prepared = vector_search.refresh_prepared_query(conn, root, prepared)
                if options.fulltext_only(prepared):
                    qvec = None
                elif prepared.short_circuit_empty:
                    _emit(result | {"status": prepared.status,
                                    "egress": {"sent": encoded, "reason": prepared.empty_reason}}, args.json)
                    return
                elif qvec is None:
                    raise ServiceError('session_stale', '查询范围已改变，请重新检索。')
                ranked = vector_search.scan_ranked_documents(
                    conn, prepared, qvec, max_docs=args.top_k, rank_by=rank_by, options=options)
                if '_rerank' in ranked:
                    # Network waits must not pin the WAL. data_version is only
                    # comparable on the same connection.
                    epoch = conn.execute('PRAGMA data_version').fetchone()[0]
                    conn.rollback()
                    if conn.execute('PRAGMA data_version').fetchone()[0] != epoch:
                        raise ServiceError('session_stale', '候选来源已改变，请重新检索。')
                    finish_rerank(ranked, prepared.query, options)
                    if conn.execute('PRAGMA data_version').fetchone()[0] != epoch:
                        raise ServiceError('session_stale', '重排期间资料库已更新，请重新检索。')
            result.update(public_ranking(ranked))
            result['egress'] = {'sent': encoded, 'rerankCandidates': ranked.get('rerankCandidates', 0)}
            rows = ranked["rankedDocs"]
            if rank_by == "passage":
                # No session survives the CLI invocation. Include the returned
                # groups' folded members and their exact source locations now.
                rows = [{**row, "bestPassage": location_uri.with_passage_locations(row["bestPassage"])}
                        for row in rows]
                result["passageGroups"] = {
                    row["groupId"]: [location_uri.with_passage_locations(p)
                                     for p in ranked["passageGroups"].get(row["groupId"], [])]
                    for row in rows
                }
            result.update(rows=rows, matchedDocsTotal=ranked["matchedDocsTotal"],
                          scannedUnits=ranked["scannedUnits"], status=prepared.status,
                          encodeMs=encode_ms, scanMs=ranked["scanMs"])
            _emit(result, args.json)
            return
        if args.action == "passages":
            raise ServiceError("invalid_input", "无状态 CLI 请使用 sk vector context 扩读片段，或在 MCP 会话中调用 vector_passages。", exit_code=2)
    except BaseException as exc:
        _fail(exc, args.json)


# ---------- reader & mark ----------

def _normalize_reader_params(params: dict[str, Any]) -> dict[str, Any]:
    out = dict(params)
    aliases = (
        ("docId", "doc_id"),
        ("pageNo", "page_no"),
        ("pageId", "page_id"),
        ("fileId", "file_id"),
        ("sourcePageNo", "source_page_no"),
        ("expectedVersion", "expected_version"),
        ("documentUuid", "document_uuid"),
        ("pageUuid", "page_uuid"),
        ("libraryUuid", "library_uuid"),
    )
    for camel, snake in aliases:
        if snake not in out and camel in out:
            out[snake] = out[camel]
    return out


def _cmd_reader(args) -> None:
    from gui import reader_service
    from . import catalogue_service
    host = _CliDesktopHost(args.library)
    try:
        params = _read_json_arg(args.payload_json, default={})
        if not isinstance(params, dict):
            raise ServiceError("invalid_input", "--payload-json 须为 JSON 对象。", exit_code=2)
        params = _normalize_reader_params(params)
        params.setdefault("generation", host.generation)
        if args.action == "read":
            doc_id = params.get("doc_id")
            page_no = params.get("page_no", params.get("page", 1))
            query = params.get("query") or {}
            offset = params.get("offset", 0)
            limit = params.get("limit", 60_000)
            version = params.get("version")
            with access(host.root, exclusive=False), closing(connect(host.root / LIB_DB_NAME)) as conn:
                edition_scope.read_scope(conn)
                res = catalogue_service.read_page(
                    conn, doc_id, page_no, query, offset=offset, limit=limit,
                    version=version, summary_only=True,
                )
            _emit(res, args.json)
            return
        method_map = {
            "sources": "reader.sources",
            "align": "reader.source-alignment",
            "source-map": "reader.source-map",
            "resolve": "reader.resolve",
            "commit": "reader.commit",
            "previous": "reader.previous",
            "restore": "reader.restore",
            "drafts": "reader.draft-list",
            "outline": "reader.outline-list",
        }
        res = reader_service.dispatch(host, method_map[args.action], params)
        _emit(res, args.json)
    except BaseException as exc:
        _fail(exc, args.json)
    finally:
        host.close()


def _cmd_mark(args) -> None:
    from gui import reader_service
    host = _CliDesktopHost(args.library)
    try:
        params = _read_json_arg(args.payload_json, default={})
        if not isinstance(params, dict):
            raise ServiceError("invalid_input", "--payload-json 须为 JSON 对象。", exit_code=2)
        params = _normalize_reader_params(params)
        params.setdefault("generation", host.generation)
        method_map = {
            "list": "reader.annotations-list",
            "upsert": "reader.annotations-upsert",
            "remove": "reader.annotations-remove",
            "resolve": "reader.resolve",
        }
        res = reader_service.dispatch(host, method_map[args.action], params)
        _emit(res, args.json)
    except BaseException as exc:
        _fail(exc, args.json)
    finally:
        host.close()


# ---------- zotero ----------

def _cmd_zotero(args) -> None:
    from gui import zotero_service
    host = _CliDesktopHost(args.library)
    try:
        params = _read_json_arg(args.payload_json, default={})
        if not isinstance(params, dict):
            raise ServiceError("invalid_input", "--payload-json 须为 JSON 对象。", exit_code=2)
        params.setdefault("generation", host.generation)
        res = zotero_service.dispatch(host, "zotero." + args.action, params)
        _emit(res, args.json)
    except BaseException as exc:
        _fail(exc, args.json)
    finally:
        host.close()


def register_commands(sub: argparse._SubParsersAction) -> None:
    """Attach all Stage 3 CLI↔GUI parity noun groups to ``sk`` parser."""
    p = sub.add_parser("library", help="资料库生命周期与只读检查（inspect/upgrade/backup-list/migrate/copy/archive-delete/restore-archive）")
    p.add_argument("library")
    p.add_argument("action", choices=["inspect", "upgrade", "backup-list", "migrate", "copy", "archive-delete", "restore-archive"])
    p.add_argument("--destination", default=None)
    p.add_argument("--archive", default=None)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_library)

    p = sub.add_parser("entry", help="手工建目、乐观锁编目与条目时间（create/get/edit/time）")
    p.add_argument("library")
    p.add_argument("action", choices=["create", "get", "edit", "time"])
    p.add_argument("doc_id", type=int, nargs="?", default=None)
    p.add_argument("value", nargs="?", default=None)
    p.add_argument("--title", default=None)
    p.add_argument("--uuid", default=None)
    p.add_argument("--expected", default=None)
    p.add_argument("--request-id", default=None)
    p.add_argument("--item-time", default=None)
    p.add_argument("--clear", action="store_true")
    p.add_argument("--meta-json", default=None)
    p.add_argument("--values-json", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_entry)

    p = sub.add_parser("evidence", help="核对题录和原文时间候选，确认后补空并保存页内备注")
    p.add_argument("library")
    p.add_argument("action", choices=["preview", "apply"])
    p.add_argument("--doc-id", type=int, required=True)
    p.add_argument("--pages", help="逗号分隔的采用版页码")
    p.add_argument("--candidates-json", help="本地候选对象或 @文件")
    p.add_argument("--allow-remote", action="store_true", help="将指定页正文发送给本库问答模型提取候选")
    p.add_argument("--confirm-token")
    p.add_argument("--accept", help="确认写入的候选编号，逗号分隔")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_evidence)

    p = sub.add_parser("field", help="库级自定义著录字段（list/save/delete）")
    p.add_argument("library")
    p.add_argument("action", choices=["list", "save", "delete"])
    p.add_argument("--field-id", default=None)
    p.add_argument("--data-json", default=None)
    p.add_argument("--confirm-token", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_field)

    p = sub.add_parser("catalogue", help="全目导出（export CSV）")
    p.add_argument("library")
    p.add_argument("action", choices=["export"])
    p.add_argument("--out", required=True)
    p.add_argument("--scope", choices=["all", "filtered", "selected"], default="all")
    p.add_argument("--query-json", default=None)
    p.add_argument("--docs", default=None)
    p.add_argument("--columns", default="id,uuid,title,author,doc_type,pub_year,item_time")
    p.add_argument("--sort", default="id")
    p.add_argument("--desc", action="store_true")
    p.add_argument("--raw", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_catalogue)

    p = sub.add_parser("edition", help="多正文版本与历史修订操作")
    p.add_argument("library")
    p.add_argument("action", choices=[
        "list", "pages", "create-manual", "collate", "ocr", "adopt", "split",
        "attach", "link", "unlink", "revisions", "read", "edit", "restore", "locate", "embed",
    ])
    p.add_argument("--doc-id", type=int, default=None)
    p.add_argument("--uuid", default=None)
    p.add_argument("--payload-json", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_edition)

    p = sub.add_parser("import", help="来源预检、大语料导入、档案建目与按档号补录正文")
    p.add_argument("library")
    p.add_argument("action", choices=["preflight", "plan", "bulk", "meta-batch", "publication-dates", "archives", "archive-text",
                                      "archive-status", "archive-receipt", "submit"])
    p.add_argument("--state", choices=["all", "missing", "text", "candidate", "review"], help="按档案正文状态筛选")
    p.add_argument("--identifier", action="append", help="按完整档号核对，可重复至 100 个")
    p.add_argument("--submission-id", help="archive-receipt 使用预检或提交返回的编号")
    p.add_argument("--after", type=int, help="档案清单或回执的 next_after 游标")
    p.add_argument("--details", choices=["all", "blocked", "review", "create", "fill", "candidate", "skip"],
                   help="档案 --dry-run 的逐件计划，只限制输出，不限制扫描范围")
    p.add_argument("--offset", type=int, help="档案预检明细的 next_offset")
    p.add_argument("--with-backup", action="store_true", help="档案写入前创建并校验快照，预检和实写须一致")
    p.add_argument("--archive-name", default="", help="档案馆名称，新建时登记，已有档号则核对")
    p.add_argument("--new-edition", action="store_true", help="对已有正文的档案允许另存未采用版本")
    p.add_argument("--expect-plan", help="档案或报刊预检返回的 plan_hash，来源或目标变化时拒绝写入")
    p.add_argument("--allow-remote", action="store_true", help="授权按已核对的任务范围使用已选模型服务")
    p.add_argument("--embed", action="store_true", help="bulk 完成后只对本次新增文献生成向量")
    p.add_argument("--embedding-model-id", help="bulk 使用已保存的文本向量服务，同时启用向量化")
    p.add_argument("--vector-dimension", type=int, help="bulk 文本向量维度")
    p.add_argument("--ingestion-config", help="bulk 向量化的业务 TOML 配置")
    p.add_argument("--path", default=None, help="preflight 预检文件、目录或 ZIP，plan 生成文件或目录提交计划")
    p.add_argument("--source", default=None, help="bulk 目录或 ZIP、archives 逐件稿目录、archive-text 纯正文目录、补录表或 JSONL")
    p.add_argument("--split-mode", choices=["by_file", "by_subfolder", "single_doc"], default="by_file")
    p.add_argument("--recipe", default=None, help="bulk 声明式导入配方文件（TOML/JSON）")
    p.add_argument("--manifest", default=None, help="逐文件元数据清单（JSONL/CSV），publication-dates 接受含 doc_id 与 pub_date 或 issue_no 的 CSV，默认仅预检")
    p.add_argument("--include-glob", default=None, help="仅包含匹配通配符的文件（逗号分隔，如 *.txt）")
    p.add_argument("--exclude-glob", default=None, help="排除匹配通配符的文件")
    p.add_argument("--page-marker-regex", default=None, help="按行匹配逻辑页边界的正则（覆盖 \\f 拆页）")
    p.add_argument("--page-label-template", default=None, help="由页边界正则捕获组生成原书页码标签的模板（如 第{1}版）")
    p.add_argument("--drop-preamble", action="store_true", help="丢弃首个页边界标记之前的前置文件头")
    p.add_argument("--workers", type=int, default=None, help="bulk 并行分词/归一进程数（默认自动）")
    p.add_argument("--batch-docs", type=int, default=50, help="每次 SQLite 事务提交的文献数（默认 50）")
    p.add_argument("--limit", type=int, default=None, help="bulk 仅处理前 N 个来源，档案查询或预检明细每页 1–100 件")
    p.add_argument("--dry-run", action="store_true", help="仅预检规则与统计，不写入资料库")
    p.add_argument("--payload-json", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_import)

    p = sub.add_parser("task", help="批次任务与待处理恢复（batches/batch-op/docs/pending/retry/dismiss/concurrency）")
    p.add_argument("library")
    p.add_argument("action", choices=["batches", "batch-op", "docs", "pending", "retry", "dismiss", "concurrency"])
    p.add_argument("--allow-remote", action="store_true", help="授权按原处理范围恢复所选云任务")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--query", default=None)
    p.add_argument("--status", default=None)
    p.add_argument("--submission-id", default=None)
    p.add_argument("--op", default=None)
    p.add_argument("--jobs", default=None)
    p.add_argument("--job-id", type=int, default=None)
    p.add_argument("--value", type=int, default=None)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_task)

    p = sub.add_parser("vector", help="向量检索、上下文扩读、索引空间与本地快速索引维护")
    p.add_argument("library")
    p.add_argument("action", choices=["status", "search", "passages", "context", "spaces", "select",
                                      "fast-status", "estimate", "build", "verify", "remove"])
    p.add_argument("--space-id", help="选择或维护的检索空间标识")
    p.add_argument("--confirm", action="store_true", help="确认切换空间或移除快速副本")
    p.add_argument("--search-mode", choices=['exact', 'fast'], default='exact')
    p.add_argument("--retrieval", choices=['vector', 'hybrid'], default='vector')
    p.add_argument("--lexical-query", help="混合召回的正向关键词，空格分隔")
    p.add_argument("--rerank-service-id", help="已配置的候选重排服务")
    p.add_argument("--rerank-limit", type=int, choices=[20, 50], default=20)
    p.add_argument("--allow-rerank", action="store_true", help="另行允许向重排服务发送问题与候选正文摘要")
    p.add_argument("--query", default=None)
    p.add_argument("--doc-id", type=int, default=None)
    p.add_argument("--chunk-id", default=None)
    p.add_argument("--window", type=int, default=2)
    p.add_argument("--top-k", type=int, choices=[10, 20, 50], default=20)
    p.add_argument("--rank-by", choices=["document", "passage"], default="document",
                   help="search 默认按文献排名。passage 按片段排名，同一文献可返回多组。")
    for name in ("title", "author", "archive", "identifier", "publisher", "pub-place"):
        p.add_argument("--" + name, default=None)
    p.add_argument("--custom-json", help="自定义字段筛选数组，支持 @文件 与 -")
    p.add_argument("--docs", default=None)
    p.add_argument("--type", dest="doc_type", default=None)
    p.add_argument("--tag", default=None)
    p.add_argument("--isbn", default=None)
    p.add_argument("--pub-from", default=None)
    p.add_argument("--pub-to", default=None)
    p.add_argument("--pub-year-unknown", action="store_true")
    p.add_argument("--item-time-from", default=None)
    p.add_argument("--item-time-to", default=None)
    p.add_argument("--time-from", default=None)
    p.add_argument("--time-to", default=None)
    p.add_argument("--confirmed-only", action="store_true")
    p.add_argument("--allow-remote", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_vector)

    p = sub.add_parser("reader", help="阅读、来源对齐与校对修订接口")
    p.add_argument("library")
    p.add_argument("action", choices=["read", "sources", "align", "source-map", "resolve", "commit", "previous", "restore", "drafts", "outline"])
    p.add_argument("--payload-json", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_reader)

    p = sub.add_parser("mark", help="正文标记与批注（list/upsert/remove/resolve）")
    p.add_argument("library")
    p.add_argument("action", choices=["list", "upsert", "remove", "resolve"])
    p.add_argument("--payload-json", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_mark)

    p = sub.add_parser("zotero", help="Zotero 桥接与 Word 交接（status/collections/links/search/bind/create/update/reconcile/open/unlink/word）")
    p.add_argument("library")
    p.add_argument("action", choices=["status", "collections", "links", "search", "bind", "create", "update", "reconcile", "open", "unlink", "word"])
    p.add_argument("--payload-json", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_zotero)
