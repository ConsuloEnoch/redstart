"""One UTF-8 result for a complete CLI invocation, including late failures."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
from contextvars import ContextVar
import json
import os
import sys

from .service_errors import ServiceError, map_exception


# A command may emit counters *before* returning a partial-failure exit code.
# Keep its Python object until lock release, without parsing serialized stdout.
_results: ContextVar[list | None] = ContextVar("cli_results", default=None)


def active() -> bool:
    return _results.get() is not None


def emit(value) -> None:
    pending = _results.get()
    if pending is None:
        print(json.dumps(value, ensure_ascii=False, default=str, indent=2, allow_nan=False))
    else:
        pending.append(value)


def _failure(status: int, result=None, message: str = "") -> dict:
    """Retain legacy error types and any operation-specific report fields."""
    report = dict(result) if isinstance(result, dict) else {}
    error = report.get("error")
    if isinstance(error, dict) and "code" in error:
        detail = error
    elif status == 130:
        detail = ServiceError("cancelled", "操作已取消。", retryable=True).to_dict()
    elif result is not None and not error:
        if report.get("ok") is False:
            detail = ServiceError("check_failed", "检查未通过，请核对检查结果。").to_dict()
        else:
            detail = ServiceError("partial_failure", "操作未全部完成，请核对返回的明细。").to_dict()
    else:
        message = error or message or "命令执行失败。"
        code = {2: "invalid_input", 3: "schema_upgrade_required", 75: "library_busy",
                77: "permission_denied"}.get(status, "command_failed")
        detail = ServiceError(code, message, retryable=status == 75).to_dict()
    # Unknown third-party exceptions can include a request or credential.
    if detail["code"] == "internal_error":
        detail = ServiceError("internal_error", "命令执行失败，请核对资料库和服务状态。").to_dict()
        report["error"] = detail
    report.setdefault("error", detail["message"])
    report["error_detail"] = detail
    return report


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        argv = sys.argv[1:]
        if "--json" in (argv[:argv.index("--")] if "--" in argv else argv):
            # argparse can echo raw arguments, including inline configuration.
            emit(_failure(2, message="命令或参数无效，请用对应命令的 --help 核对。"))
            raise SystemExit(2)
        super().error(message)


@contextmanager
def _quiet_stdout():
    """Keep Python progress banners and native libraries off the JSON pipe."""
    with open(os.devnull, "w", encoding="utf-8") as sink:
        # Only redirect fd 1 in a real CLI process. Respect embedding applications
        # that have replaced sys.stdout with their own stream.
        saved = None
        if sys.stdout is sys.__stdout__ and sys.stdout.fileno() == 1:
            sys.stdout.flush()
            saved = os.dup(1)
        try:
            if saved is not None:
                os.dup2(sink.fileno(), 1)
            with redirect_stdout(sink):
                yield
        finally:
            if saved is not None:
                try:
                    os.dup2(saved, 1)
                finally:
                    os.close(saved)


@contextmanager
def machine_output():
    results = []
    token = _results.set(results)
    status = 0
    try:
        with _quiet_stdout():
            yield
        if len(results) != 1:
            raise RuntimeError("Expected one CLI result")
        value = results[0]
    except SystemExit as exc:
        status = exc.code if isinstance(exc.code, int) else 1
        if status == 0:
            raise
        value = _failure(status, results[0] if results else None,
                         exc.code if isinstance(exc.code, str) else "")
    except KeyboardInterrupt:
        status, value = 130, _failure(130)
    except Exception as exc:
        err = map_exception(exc)
        status = err.exit_code
        value = _failure(status, {"error": err.to_dict()})
    finally:
        _results.reset(token)
    try:
        emit(value)
    except (ValueError, TypeError, OverflowError):
        status = 1
        emit(_failure(status, message="命令结果无法编码为 JSON。"))
    if status:
        raise SystemExit(status)
