"""Local Codex MCP endpoint. Standalone src.mcp_server stays read-only."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Callable

from . import archive_agent, plugin_archives, plugin_catalogue, plugin_maintenance, plugin_operations, plugin_processing
from .codex_plugin import read_config, sidecar
from .library_inspection import latest_schema, readonly_database
from .mcp_server import ShiliaoMcpServer
from .mcp_search import SEARCH_TOOLS
from .plugin_operations import ID, run_cli
from .service_errors import ServiceError

TTL = 300
PERMISSION = {
    "archive_import": "archive", "archive_text": "archive",
    "entry_edit": "edit", "create_entry": "edit", "tag_add": "edit", "add_note": "edit",
    "delete_document": "delete", "import_documents": "import", "export_catalogue": "export",
    "backup": "backup", "task_control": "tasks", "upgrade_library": "upgrade",
    "restore_snapshot": "restore", "migrate_library": "migrate", "embed": "process", "reocr": "process",
}
SCHEMAS = {**plugin_catalogue.SCHEMAS, **plugin_operations.SCHEMAS, **plugin_archives.SCHEMAS,
           **plugin_maintenance.SCHEMAS, **plugin_processing.SCHEMAS}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 100}
READ = {
    "job_status": ("查询最近作业或指定作业的提交编号、进度与结果。", {"job_id": ID, "limit": LIMIT}),
    "ocr_audit": ("离线核对采用版扫描页 OCR 疑点。按 next_after 继续。", {
        "doc_id": ID, "after": {"type": "integer", "minimum": 0}, "limit": LIMIT}),
    "check_library": ("快速体检，不修复。返回错误、警告的数量。", {}),
    "list_snapshots": ("列出本库完整备份候选。恢复前另行校验。", {}),
}


@dataclass
class Ticket:
    alias: str
    identity: tuple
    action: str
    expires: float
    commit: Callable | None
    units: list = field(default_factory=list)
    seen: int = 0
    archive_rows: archive_agent.PreviewRows | None = None

    def next_page(self):
        start = self.seen
        page = self.units[start:start + 50]
        self.seen += len(page)
        return {"units": page, "offset": start, "more": self.seen < len(self.units)}


def _tool(name, description, properties, required, *, readonly=True, external=False):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": required,
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": readonly, "destructiveHint": not readonly,
                            "openWorldHint": external}}


def _status(root, params):
    with readonly_database(root) as db:
        rows = db.execute("""SELECT j.id,j.kind,j.status,j.total_items,j.done_items,j.skipped_items,
                                j.failed_items,j.created_at,h.submission_id
                            FROM jobs j LEFT JOIN job_history h ON h.job_id=j.id
                            WHERE j.kind!='gui-submission' AND j.archived_at IS NULL
                              AND (? IS NULL OR j.id=?) ORDER BY j.id DESC LIMIT ?""",
                          (params.get("job_id"), params.get("job_id"), params.get("limit", 20)))
        return {"rows": [dict(row) for row in rows]}


def _read(root, name, params, cancel):
    if set(params) - READ[name][1].keys():
        raise ValueError("未知查询参数。")
    for key, value in params.items():
        if type(value) is not int or not (0 if key == "after" else 1) <= value <= (100 if key == "limit" else 2**63-1):
            raise ValueError("查询参数超出范围。")
    if name == "job_status":
        return _status(root, params)
    if name == "ocr_audit":
        from .ocr.audit import audit
        return audit(root, **{"limit": 100, **params})
    if name == "check_library":
        from .doctor import doctor
        def check():
            if cancel.is_set():
                raise ServiceError("cancelled", "体检已取消。")
        result = doctor(root, quick=True, cancel=check)
        return {"ok": result["ok"], "error_count": len(result["errors"]),
                "warning_count": len(result["warnings"])}
    return {"snapshots": plugin_maintenance.list_snapshots(root, cancel_event=cancel)}


def _prepare(binding, action, params, cancel):
    schema = SCHEMAS[action]
    if set(params) - schema["properties"].keys() or set(schema["required"]) - params.keys():
        raise ValueError("操作参数缺失或包含未开放字段。")
    if action in plugin_catalogue.SCHEMAS:
        preview, argv = plugin_catalogue.prepare(binding.path, action, params, run_cli)
        def commit(check):
            check()
            return plugin_operations.catalogue_receipt(run_cli(argv))
        return preview, commit
    if action in plugin_maintenance.SCHEMAS:
        return plugin_maintenance.prepare(binding.path, action, params, run_cli, binding.destination,
                                          cancel_event=cancel)
    if action in plugin_processing.SCHEMAS:
        return plugin_processing.prepare(binding.path, action, params, run_cli, cancel_event=cancel)
    return plugin_operations.prepare(binding, action, params, run_cli)


class PluginServer(ShiliaoMcpServer):
    def __init__(self, config: Path):
        self.config = config
        self.bindings, self.default = read_config(config)
        super().__init__({alias: b.path for alias, b in self.bindings.items()})
        # Separate readers keep remote grants and vector sessions local to one alias.
        self.readers = {k: ShiliaoMcpServer({k: b.path}, expected_uuid=b.uuid, allow_remote="remote" in b.grants,
                                             allow_rerank="rerank" in b.grants)
                        for k, b in self.bindings.items()}
        self._research = {t["name"] for t in super().tool_definitions()}
        self._tickets = OrderedDict()

    def tool_definitions(self):
        tools = [_tool("list_libraries", "列出水渠已配置的库别名、默认库及各库授权，不返回本机路径。", {}, [])]
        if not self.bindings:
            return tools
        lib = {"type": "string", "enum": list(self.bindings)}
        for t in super().tool_definitions():
            schema = t["inputSchema"]
            schema["properties"]["library_id"] = lib
            # Codex function tools require an object schema without a top-level oneOf.
            if t["name"] == "vector_search":
                schema.pop("oneOf", None)
                t["description"] = "新查询传 query，需允许远端查询。仅本机重扫时改传 rescan_query_id 和 search_mode。"
            t["annotations"] = {"readOnlyHint": True, "openWorldHint": t["name"] == "vector_search"}
            tools.append(t)
        for name, (description, props) in READ.items():
            tools.append(_tool(name, description, {"library_id": lib, **props}, ["library_id"]))
        for name, schema in archive_agent.QUERIES.items():
            tools.append(_tool(name, schema["description"], {"library_id": lib, **schema["properties"]},
                               ["library_id", *schema["required"]]))
        actions = []
        for action, permission in PERMISSION.items():
            allowed = [alias for alias, b in self.bindings.items() if permission in b.grants]
            if not allowed:
                continue
            actions.append(action)
            s = SCHEMAS[action]
            tools.append(_tool("preview_" + action, "预览，未提交。" + s["description"],
                               {"library_id": {"type": "string", "enum": allowed}, **s["properties"]},
                               ["library_id", *s["required"]]))
        if "import_documents" in actions:
            tools.append(_tool("import_preview_next", "读取同一导入预览的下一批来源。more 为真时继续。",
                               {"library_id": lib, "token": {"type": "string"}}, ["library_id", "token"]))
        if "archive_import" in actions:
            granted = [alias for alias, b in self.bindings.items() if "archive" in b.grants]
            tools.append(_tool("archive_preview_rows", "按范围分页读取档案预检明细。blocked 查冲突，review 查待核项。",
                               {"library_id": {"type": "string", "enum": granted}, "token": {"type": "string"},
                                **plugin_archives.ROWS}, ["library_id", "token"]))
        if actions:
            tools.append(_tool("confirm_change", "仅在用户看过本次预览并明确同意后提交。外发需另传 allow_remote=true。",
                               {"library_id": lib, "action": {"type": "string", "enum": actions},
                                "token": {"type": "string"}, "confirm": {"type": "boolean", "enum": [True]},
                                "allow_remote": {"type": "boolean"}},
                               ["library_id", "action", "token", "confirm"], readonly=False, external=True))
        return tools

    def _check_config(self):
        if read_config(self.config) != (self.bindings, self.default):
            self._tickets.clear()
            raise ServiceError("configuration_changed", "授权配置已改变，请重新连接水渠插件。")

    def call_tool(self, name, args, *, cancel_event=None):
        cancel = cancel_event or threading.Event()
        try:
            return self._dispatch(name, args, cancel)
        except ServiceError:
            raise
        except (OSError, sqlite3.Error, RuntimeError, ValueError, KeyError, TypeError) as exc:
            # Never forward raw system errors, file names, service responses or CLI stderr.
            if cancel.is_set() and name != "confirm_change":
                raise ServiceError("cancelled", "操作已取消。") from None
            code = "library_busy" if type(exc).__name__ == "LibraryBusyError" else "invalid_input"
            raise ServiceError(code, "无法完成操作，请核对库、版本、参数、来源或当前占用状态。") from None

    def _dispatch(self, name, args, cancel):
        self._check_config()
        if not isinstance(name, str) or not isinstance(args, dict):
            raise ValueError("工具输入无效。")
        if name == "list_libraries":
            if args:
                raise ValueError("无需参数。")
            command = (r".\resources\sidecar\shiliao-sidecar.exe --codex-plugin" if sidecar()
                       else "redstart-plugin")
            return {"default": self.default,
                    "libraries": [{"library_id": k, "grants": sorted(b.grants), "read": True}
                                  for k, b in self.bindings.items()],
                    "setup": None if self.bindings else
                        f"尚未接库。使用 {command} configure --library 别名=资料库目录 授权，再重新连接插件。"}
        params = dict(args)
        alias = params.pop("library_id", None)
        if not isinstance(alias, str) or alias not in self.bindings:
            raise ServiceError("not_found", "请用 list_libraries 核对授权别名。")
        binding = self.bindings[alias]
        if name in SEARCH_TOOLS:
            # Check the binding in the actual search snapshot, inside the
            # deadline, without first copying a cold database with a WAL.
            return self.readers[alias].call_tool(name, args, cancel_event=cancel)
        identity = binding.identity()
        if cancel.is_set():
            raise ServiceError("cancelled", "已取消。")
        if name in self._research:
            return self.readers[alias].call_tool(name, args, cancel_event=cancel)
        if identity[1] != latest_schema() and name not in ("preview_upgrade_library", "confirm_change", "list_snapshots"):
            raise ServiceError("schema_upgrade_required", "请先备份升级。")
        if name in READ:
            return _read(binding.path, name, params, cancel)
        if name in archive_agent.QUERIES:
            def check_cancel():
                if cancel.is_set():
                    raise ServiceError("cancelled", "已取消。")
            return archive_agent.query(binding.path, name, params, check_cancel)
        if name == "confirm_change":
            return self._confirm(alias, identity, params, cancel)
        if name == "archive_preview_rows":
            token = params.pop("token", None)
            if "archive" not in binding.grants:
                raise ServiceError("permission_denied", "此库未授权档案操作。")
            if not isinstance(token, str) or params.keys() - plugin_archives.ROWS.keys():
                raise ValueError("档案预检明细参数无效。")
            with self._lock:
                ticket = self._tickets.get(token)
                if (not ticket or ticket.alias != alias or ticket.identity != identity or not ticket.archive_rows
                        or ticket.expires <= time.monotonic()):
                    raise ServiceError("preview_stale", "档案预览已失效，请重新预检。")
                return ticket.archive_rows.page(**params)
        if name == "import_preview_next":
            if set(params) != {"token"} or not isinstance(params["token"], str):
                raise ValueError("预览参数无效。")
            with self._lock:
                ticket = self._tickets.get(params["token"])
                if (not ticket or ticket.alias != alias or ticket.identity != identity or
                        ticket.expires <= time.monotonic() or ticket.action != "import_documents"):
                    raise ServiceError("preview_stale", "导入预览已失效，请重新预览。")
                return ticket.next_page()
        action = name.removeprefix("preview_")
        if not name.startswith("preview_") or action not in PERMISSION:
            raise ServiceError("not_found", "未提供该工具。")
        if PERMISSION[action] not in binding.grants:
            raise ServiceError("permission_denied", "此库未授权该操作。")
        archive_rows = None
        if action in plugin_archives.SCHEMAS:
            if params.keys() - SCHEMAS[action]["properties"].keys():
                raise ValueError("档案参数未知。")
            summary, commit, archive_rows = plugin_archives.prepare(binding, action, params, cancel)
        else:
            summary, commit = _prepare(binding, action, params, cancel)
        result = {"library_id": alias, "action": action, "preview": summary, "requires_confirm": bool(commit)}
        units = summary.pop("units") if action == "import_documents" else []
        if commit or len(units) > 50 or archive_rows:
            self._check_config()
            if cancel.is_set():
                raise ServiceError("cancelled", "预览已取消。")
            token = secrets.token_hex(24)
            with self._lock:
                now = time.monotonic()
                while self._tickets and (len(self._tickets) >= 32 or next(iter(self._tickets.values())).expires <= now):
                    self._tickets.popitem(last=False)
                if archive_rows:
                    while sum(t.archive_rows.size for t in self._tickets.values() if t.archive_rows) + archive_rows.size > 32 << 20:
                        self._tickets.popitem(last=False)
                ticket = Ticket(alias, identity, action, now + TTL, commit, units, archive_rows=archive_rows)
                self._tickets[token] = ticket
                if units:
                    summary.update(ticket.next_page())
            result.update(token=token, expires_in=TTL)
        elif units:
            summary.update(units=units, offset=0, more=False)
        return result

    def _confirm(self, alias, identity, params, cancel):
        action, token = params.get("action"), params.get("token")
        if (set(params) - {"action", "token", "confirm", "allow_remote"}
                or params.get("confirm") is not True or not isinstance(token, str)
                or not isinstance(action, str) or action not in PERMISSION):
            raise ServiceError("invalid_input", "只接受当前预览标识、原操作和明确确认。")
        grants = self.bindings[alias].grants
        if PERMISSION[action] not in grants:
            raise ServiceError("permission_denied", "此库未授权该操作。")
        remote = action in plugin_processing.SCHEMAS
        if params.get("allow_remote", False) is not remote or (remote and "remote" not in grants):
            raise ServiceError("remote_disabled", "请核对本次模型外发授权。")
        with self._lock:
            ticket = self._tickets.get(token)
            if (not ticket or not ticket.commit or ticket.alias != alias or ticket.action != action or ticket.identity != identity
                    or ticket.expires <= time.monotonic()):
                raise ServiceError("preview_stale", "预览已过期、已使用或与本次操作不符。")
            if ticket.seen < len(ticket.units):
                raise ServiceError("preview_incomplete", "请先用 import_preview_next 查看剩余范围。")
            del self._tickets[token]
        def check():
            self._check_config()
            if ticket.expires <= time.monotonic() or self.bindings[alias].identity() != identity:
                raise ServiceError("preview_stale", "预览已失效。")
            if cancel.is_set():
                raise ServiceError("cancelled", "未提交，已取消。")
        # No automatic retries or forced termination of a committing CLI transaction.
        if action in plugin_archives.SCHEMAS:
            receipt = ticket.commit(check, cancel)
        elif remote or action in plugin_maintenance.SCHEMAS:
            check()
            receipt = ticket.commit(cancel_event=cancel)
        else:
            receipt = ticket.commit(check)
        if receipt.get("status") in ("partial", "cancelled"):
            code = "cancelled" if receipt["status"] == "cancelled" else "partial_failure"
            raise ServiceError(code, "已受理但未全部完成。请核对进度，勿自动重试。", details=receipt)
        return {"library_id": alias, "action": action, "result": receipt}
