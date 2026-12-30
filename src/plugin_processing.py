"""Single-document model jobs. Keep the exact CLI service snapshot across admission."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from . import business_pipeline as pipeline, cli_business, edition_sources, ingest, reader
from .library_inspection import library_file
from .library_lock import library_lock, source_scope_lock
from .mcp_server import _open_readonly
from .model_access.business import resolve_ingestion_config
from .model_access.contracts import ModelError, ProcessingCancelled
from .model_access.services import require_endpoint_compatibility
from .service_errors import ServiceError


SCHEMAS = {
    action: {
        "description": description,
        "properties": {
            "doc_id": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1},
            "model_id": {"type": "string", "minLength": 1, "maxLength": 100,
                         "description": "本机已保存且已启用的对应服务 ID"},
        },
        "required": ["doc_id", "model_id"],
    }
    for action, description in {
        "embed": "本地试算单篇补向量。确认后向指定服务发送待编码的正式正文块，沿用库内切块和选页设置。",
        "reocr": "本地核对单篇重做 OCR 的页数。确认后发送原件选中页并替换识别成功的正文，跳过已校页。",
    }.items()
}


def _check_cancel(cancel):
    if cancel.is_set():
        raise ServiceError("cancelled", "本次操作已取消。", retryable=True, exit_code=130)


def _ocr_files(conn, doc_id):
    if edition_sources.managed(conn, doc_id):
        raise ServiceError("invalid_input", "多版本或手录文献请在桌面正文版本窗口明确指定原件。")
    files = [row for row in cli_business._files(conn, doc_ids=[doc_id]) if row["role"] != "attachment"]
    if not files or any(row["file_ext"] not in ingest.PDF_EXTS | ingest.IMAGE_EXTS for row in files):
        raise ServiceError("invalid_input", "重做 OCR 需要以 PDF 或图片作为正文来源。")
    return sorted(files, key=lambda row: row["id"])


def _measure(root, args, action, cancel):
    """Fingerprint input identities, physical page links, text, review state and effective settings."""
    embed = action == "embed"
    doc_id = args.doc_id
    fingerprint = hashlib.sha256()

    def record(value):
        fingerprint.update(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n")

    with _open_readonly(root, cancel) as conn:
        doc = conn.execute("SELECT uuid,title FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not doc or not doc["uuid"]:
            raise ServiceError("not_found", "未找到指定文献或其身份信息。")
        if embed:
            files = cli_business._embedding_files(conn, doc_ids=[doc_id])
            snapshot = cli_business.embedding_snapshot(args)
            expression = pipeline.embedding_scope(snapshot)
        else:
            files = _ocr_files(conn, doc_id)
            config = cli_business._recipe(args, parser=True, embedding=False)
            snapshot = resolve_ingestion_config(config, needs_parser=True, needs_embedding=False)
            expression = snapshot["config"]["parser"]["page_range"]
        service = snapshot["services"]["embedding" if embed else "parser"]
        require_endpoint_compatibility(service)
        record([reader.library_uuid(conn), doc["uuid"], snapshot["service_revisions"],
                snapshot["config"], snapshot["effective"]])
        preview = {"doc_id": doc_id, "title": doc["title"], "model_id": service["id"],
                   "provider": service["provider"], "model": service["model"],
                   "service_revision": service["revision"], "source_files": len(files),
                   "page_range": expression, "dry_run": True}
        file_ids = [row["id"] for row in files]
        hashes = [row["content_hash"] for row in files]
        corrected = eligible = total = 0
        for row in files:
            _check_cancel(cancel)
            record(dict(row))
            locations = pipeline.ocr_page_locations(conn, row["id"])
            if not embed:
                # reocr rebuilds the sequential file plan. Refuse ambiguous,
                # changed or out-of-library sources before creating a job.
                path = library_file(root, row["file_path"])
                if (path.suffix.lower() != row["file_ext"] or ingest.sha256_of(path) != row["content_hash"]
                        or pipeline.physical_page_count(path) != len(locations)):
                    raise ServiceError("conflict", "原件内容或页数已变化，请核对来源。")
                selected = set(pipeline.page_range(expression, len(locations)))
            for index, (page, physical) in enumerate(locations, 1):
                _check_cancel(cancel)
                total += 1
                record([page["uuid"], page["page_no"], physical, pipeline._page_signature(page)])
                if not embed:
                    if page["page_no"] != total or physical != index:
                        raise ServiceError("conflict", "当前页序与原件页码不一致，无法安全重做 OCR。")
                    if physical in selected:
                        if page["review_status"] == "corrected":
                            corrected += 1
                        else:
                            eligible += 1
        if embed:
            pipeline.validate_embedding_pages(conn, file_ids, expression)
            counts = pipeline.preview_business(conn, snapshot, file_ids=file_ids, control=lambda: not cancel.is_set())
            preview.update({k: v for k, v in counts.items() if type(v) is int})
            preview["updates_search_binding"] = bool(preview["eligible_pages"]) and (
                snapshot["config"]["embedding"]["text_chunking"]["mode"] != "structured")
        else:
            if total != conn.execute("SELECT count(*) FROM adopted_pages WHERE document_id=?", (doc_id,)).fetchone()[0]:
                raise ServiceError("conflict", "原件与采用版页面不能一一对应。")
            preview.update(eligible_pages=eligible, skipped_corrected=corrected, total_pages=total)
        record(preview)
        return preview, fingerprint.digest(), snapshot, file_ids, hashes


def _plan(root, args, action, cancel):
    try:
        return _measure(root, args, action, cancel)
    except ProcessingCancelled:
        raise ServiceError("cancelled", "已停止本地试算。", retryable=True, exit_code=130) from None
    except (ValueError, OSError, RuntimeError):
        # Configuration and filesystem diagnostics can include local paths.
        raise ServiceError("invalid_input", "请核对模型服务的 ID、类型、启用状态、文献原件与页码范围。") from None


def _execute(args, action, snapshot, file_ids, hashes, cancel):
    embed = action == "embed"
    target = {"doc_ids": [args.doc_id]} if embed else {"doc_id": args.doc_id}
    _check_cancel(cancel)
    job = cli_business._accept(args, action, snapshot, {**target, "source_hashes": hashes},
                               remember=False, update_index=embed)
    try:
        if embed:
            result = pipeline.embed_business(args.library, snapshot, job_id=job, doc_ids=[args.doc_id],
                                             file_ids=file_ids, should_cancel=cancel.is_set,
                                             stop_on_service_failure=True)
        else:
            engine = pipeline.BusinessParser(args.library, snapshot, job_id=job, allowed_hashes=hashes,
                                             control=lambda *_: not cancel.is_set())
            with closing(engine):
                result = ingest.reocr(args.library, engine, doc_id=args.doc_id, job_id=job, should_cancel=cancel.is_set)
    except ProcessingCancelled:
        result = {"cancelled": True}
    except Exception as exc:
        try:
            cli_business._failed(args, job, exc, partial=embed)
        except ModelError:
            raise ServiceError("processing_failed", "模型处理未完成，请核对任务记录，勿自动重发。",
                               details={"job_id": job}) from None
    cli_business._finish(args, job, result, emit=False)
    return {"status": result["status"], "doc_id": args.doc_id,
            **{k: v for k, v in result.items() if type(v) in (bool, int)}}


def prepare(root: Path, action: str, params: dict, run, *, cancel_event: Event | None = None):
    """Use the CLI's business functions so a child process cannot reselect a changed service."""
    if (not isinstance(action, str) or action not in SCHEMAS or not isinstance(params, dict)
            or set(params) != {"doc_id", "model_id"} or type(params["doc_id"]) is not int
            or not 1 <= params["doc_id"] < 2**63 or not isinstance(params["model_id"], str)
            or not params["model_id"].strip() or len(params["model_id"]) > 100 or "\0" in params["model_id"]):
        raise ServiceError("invalid_input", "请指定单篇文献编号和模型服务 ID。")
    args = SimpleNamespace(library=root, doc_id=params["doc_id"], dry_run=True, allow_remote=False,
                           **{("embedding_model_id" if action == "embed" else "parser_model_id"): params["model_id"]})
    initial = cancel_event or Event()
    preview, expected, *_ = _plan(root, args, action, initial)
    if not preview["eligible_pages"]:
        return preview, None

    def confirm(*, cancel_event: Event | None = None):
        cancel = cancel_event or initial
        _check_cancel(cancel)
        # Recheck under the same reentrant write gate used by CLI reocr. No
        # document can change between the comparison and a model request.
        with library_lock(root, timeout=0):
            _, actual, snapshot, file_ids, hashes = _plan(root, args, action, cancel)
            if actual != expected:
                raise ServiceError("conflict", "模型、原件、正文或处理范围已变化，请重新试算。")
            with source_scope_lock(root, file_ids, timeout=0):
                accepted = SimpleNamespace(**(vars(args) | {"dry_run": False, "allow_remote": True}))
                return _execute(accepted, action, snapshot, file_ids, hashes, cancel)

    return preview, confirm
