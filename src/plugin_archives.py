"""Scoped Redstart archive tools. No CLI flags, host paths, or model calls."""
from __future__ import annotations

from copy import deepcopy
import json

from .archive_agent import LIMIT, OFFSET, SCOPES, PreviewRows
from .archive_import import StalePlan, import_archives
from .archive_sources import COLUMNS
from .plugin_operations import _source
from .service_errors import ServiceError


TEXT = {"type": "string", "minLength": 1}
BODY = {
    "identifier": {**TEXT, "maxLength": 2000},
    "title": {**TEXT, "maxLength": 500},
    "text": {**TEXT, "description": "整件正文。与 pages 互斥。"},
    "pages": {"type": "array", "minItems": 1, "maxItems": 10000,
              "items": {"type": "object", "additionalProperties": False, "required": ["text"],
                        "properties": {"text": TEXT, "label": {**TEXT, "maxLength": 200}}}},
}
ITEM = {**{k: {"type": "string"} for k in COLUMNS if k not in ("archive_id", "fonds")}, **BODY}
SUPPLEMENT = {**BODY, "uuid": {"type": "string", "pattern": "^[a-fA-F0-9]{32}$"}}
ROWS = {"scope": {"type": "string", "enum": list(SCOPES)}, "offset": OFFSET, "limit": LIMIT}
SCHEMAS = {
    action: {
        "description": description + " records 与 source 二选一。仅本机处理，不发模型。先查 archive_status。",
        "properties": {
            "source": {**TEXT, "maxLength": 512, "description": "需另有 import 权限。授权目录相对路径，根目录用 .。"},
            "records": {"type": "array", "minItems": 1, "maxItems": 100,
                        "items": {"type": "object", "additionalProperties": False, "properties": fields,
                                  "required": required}},
            "archive": {**TEXT, "maxLength": 2000, "description": "新建时登记档案馆，已有条目核对馆名。"},
            "new_edition": {"type": "boolean", "description": "仅在获准另存未采用版时为 true，不替换采用稿。"},
            "with_backup": {"type": "boolean", "description": "需另有 backup 权限，写入前创建并校验完整快照。"},
            "batch_docs": {"type": "integer", "minimum": 1, "maximum": 1000},
        },
        "required": [],
    }
    for action, fields, required, description in (
        ("archive_import", ITEM, ["identifier", "title"],
         "批量建目，使用四段档号、题名及可选正文，或逐件 Markdown 目录。"),
        ("archive_text", SUPPLEMENT, ["identifier"],
         "按已有档号补录正文。每项给 text 或 pages，建议附 uuid。也接受目录、表格或 JSONL。"),
    )
}


def _public(report):
    # No tracebacks or raw filesystem/SQLite exception strings on the wire.
    safe = {k: v for k, v in report.items() if k not in ("errors", "plan_hash")}
    safe["errors"] = [{k: v for k, v in row.items() if k != "message"} for row in report["errors"][:5]]
    return safe


def prepare(binding, action, params, cancel):
    if ("source" in params) == ("records" in params):
        raise ServiceError("invalid_input", "请提供一个授权目录下的相对路径 source 或一组 records。")
    if any(type(params[k]) is not bool for k in ("new_edition", "with_backup") if k in params):
        raise ValueError("请使用布尔值。")
    if "archive" in params and (not isinstance(params["archive"], str) or not params["archive"].strip()):
        raise ValueError("档案馆须为非空文本。")
    if params.get("with_backup") and "backup" not in binding.grants:
        raise ServiceError("permission_denied", "写入前快照需要此库的 backup 权限。")
    if "source" in params:
        if "import" not in binding.grants:
            raise ServiceError("permission_denied", "按路径读取档案需要 import 及 inbox 授权。")
        source = _source(binding.inbox, params["source"])
    else:
        records = params["records"]
        if (not isinstance(records, list) or not 1 <= len(records) <= 100
                or len(json.dumps(records, ensure_ascii=False).encode("utf8")) > 1 << 20):
            raise ServiceError("invalid_input", "一次请给 1–100 件记录且不超过 1 MiB。大批量请分组或用授权来源。")
        source = deepcopy(records)

    options = dict(archive=params.get("archive", ""), text_only=action == "archive_text",
                   new_edition=params.get("new_edition", False), with_backup=params.get("with_backup", False),
                   batch_docs=params.get("batch_docs", 50))

    def check_cancel():
        if cancel.is_set():
            raise ServiceError("cancelled", "档案预检已取消。")

    rows = PreviewRows()

    def collect(row):
        rows.add({k: v for k, v in row.items() if k != "message"})

    try:
        plan = import_archives(binding.path, source, dry_run=True, **options, on_row=collect, check_cancel=check_cancel)
    except ValueError as exc:
        # Parser-owned messages for inline rows contain ordinals and field names,
        # never the source text or host paths. Do not expose unrelated exceptions.
        if isinstance(source, list) and str(exc).startswith(("records 第 ", "第 ")):
            raise ServiceError("invalid_record", str(exc)) from None
        raise
    preview = dict(_public(plan), remote=False, source=params.get("source"), **options,
                   details=rows.page(limit=5))
    if plan["error_count"] or not plan["submission_id"]:
        return preview, None, rows

    def commit(check, event):
        if "source" in params and _source(binding.inbox, params["source"]) != source:
            raise ServiceError("preview_stale", "来源路径已变化，请重新预检。")
        check()

        def stop():
            if event.is_set():
                raise ServiceError("cancelled", "已停止，按提交编号核对已提交批次。")

        try:
            report = import_archives(binding.path, source, **options, expect_plan=plan["plan_hash"],
                                     before_commit=check, check_cancel=stop)
        except StalePlan:
            raise ServiceError("preview_stale", "来源或目标已变化，请重新预检。") from None
        result = _public(report)
        if report["status"] == "blocked":
            raise ServiceError("archive_blocked", "档案写入受阻，请核对提交结果。", details=result)
        return result

    return preview, commit, rows
