"""Structured errors shared by CLI, MCP server, and headless service adapters."""
from __future__ import annotations

import sqlite3
from typing import Any


class ServiceError(Exception):
    """Machine-readable error contract across CLI, MCP, and desktop adapters."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
        exit_code: int = 1,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}
        self.exit_code = exit_code

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            payload["details"] = self.details
        return payload


def map_exception(exc: BaseException) -> ServiceError:
    """Convert known domain/SQLite exceptions into stable ServiceError codes."""
    if isinstance(exc, ServiceError):
        return exc
    if isinstance(exc, InterruptedError):
        return ServiceError("cancelled", str(exc) or "操作已取消。", retryable=True, exit_code=130)
    if isinstance(exc, sqlite3.OperationalError):
        msg = str(exc)
        low = msg.lower()
        if "interrupted" in low:
            return ServiceError("cancelled", "查询已取消。", retryable=True, exit_code=130)
        if "locked" in low or "busy" in low:
            return ServiceError("library_busy", "资料库正被其他任务占用或维护中，请稍后重试。", retryable=True, exit_code=75)
        return ServiceError("internal_error", f"数据库操作失败：{msg}", retryable=False)
    if isinstance(exc, FileNotFoundError):
        return ServiceError("not_found", str(exc), retryable=False, exit_code=2)
    name = type(exc).__name__
    msg = str(exc)
    if name == "VectorSearchError":
        code = getattr(exc, "code", "internal_error")
        retryable = bool(getattr(exc, "retryable", False))
        exit_code = 2 if code in ("invalid_filter", "empty_scope") else 1
        return ServiceError(code, msg, retryable=retryable, exit_code=exit_code)
    if name == "QuerySyntaxError":
        return ServiceError("invalid_input", msg, retryable=False, exit_code=2)
    if name in ("TaskBusyError", "MaintenanceBusyError") or "正在维护" in msg or "占用" in msg:
        return ServiceError("library_busy", msg, retryable=True, exit_code=75)
    if name in ("ValueError", "ModelError", "DesktopError"):
        code = "conflict" if ("已由其他操作更新" in msg or "发生变化" in msg or "版本" in msg and "冲突" in msg) else "invalid_input"
        return ServiceError(code, msg, retryable=False, exit_code=2)
    if name == "PermissionError":
        return ServiceError("permission_denied", msg, retryable=False, exit_code=77)
    if "结构版本" in msg or "升级" in msg:
        return ServiceError("schema_upgrade_required", msg, retryable=False, exit_code=3)
    return ServiceError("internal_error", msg or name, retryable=False, exit_code=1)
