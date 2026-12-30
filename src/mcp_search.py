"""Deadlines for the two read-only MCP text queries.

Keep the tokenizer warm across stdio calls. A wedged extension, a long
Markdown parse or a lock wait need not return to Python for us to stop it.
Only text queries may cross this boundary, never a write or a vector session.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import multiprocessing
import time

from .service_errors import ServiceError, map_exception

DEFAULT_TIMEOUT_MS = 15_000
MAX_TIMEOUT_MS = 60_000
MAX_RESULTS = 100
SEARCH_TOOLS = ("fulltext_search", "get_document_hits")
_worker = ContextVar("mcp_search_worker", default=None)


class Deadline:
    def __init__(self, cancel, timeout_ms):
        self.cancel = cancel
        self.timeout_ms = timeout_ms
        self.end = time.monotonic() + timeout_ms / 1000

    def is_set(self):
        return self.cancel.is_set() or time.monotonic() >= self.end

    def check(self):
        if self.cancel.is_set():
            raise ServiceError("cancelled", "请求已取消。", retryable=True)
        if time.monotonic() >= self.end:
            raise ServiceError("search_timeout", "全文查询超时。请用页级精确短语、缩小范围或拆分 OR 条件。",
                               details={"timeout_ms": self.timeout_ms}, retryable=True)


def run_search(server, name, alias, root, args, cancel):
    timeout = args.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT_MS:
        raise ServiceError("invalid_input", f"timeout_ms 须为 1 至 {MAX_TIMEOUT_MS} 的整数。")
    limit, offset = args.get("limit", 20), args.get("offset", 0)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ServiceError("invalid_input", f"offset 须为非负整数，limit 须为 1 至 {MAX_RESULTS} 的整数。")
    if name == "fulltext_search" and limit not in (20, 50, 100):
        raise ServiceError("invalid_input", "全文检索 limit 须为 20、50 或 100。")
    if args.get("matchUnit", "page") not in ("page", "paragraph") or type(args.get("scriptVariants", False)) is not bool:
        raise ServiceError("invalid_input", "matchUnit 须为 page 或 paragraph，scriptVariants 须为布尔值。")
    deadline = Deadline(cancel, timeout)
    deadline.check()
    worker = _worker.get()
    if worker is not None:
        return worker.run((name, alias, root, args, server.expected_uuid), deadline)
    # Embedded callers and the child still interrupt SQLite and Python loops
    # cooperatively. Translate SQLite's generic 'interrupted' before it escapes.
    try:
        if name == "fulltext_search":
            return server._fulltext_search(alias, root, args, deadline)
        return server._get_document_hits(alias, root, args, deadline)
    finally:
        deadline.check()


def _serve(pipe):
    from .mcp_server import ShiliaoMcpServer
    with pipe:
        pipe.send(None)  # Ready to read even a request larger than the pipe buffer.
        while True:
            try:
                name, alias, root, args, expected_uuid = pipe.recv()
            except EOFError:
                return
            try:
                if name not in SEARCH_TOOLS:
                    raise ServiceError("invalid_input", "未知检索方式。")
                result = ShiliaoMcpServer({alias: root}, expected_uuid=expected_uuid).call_tool(name, args)
            except Exception as exc:
                error = map_exception(exc)
                if error.code == "internal_error" or isinstance(exc, (OSError, RuntimeError)):
                    error = ServiceError(error.code, "无法执行检索，请检查资料库状态。", retryable=error.retryable)
                pipe.send((error.to_dict(), None))
            else:
                pipe.send((None, result))


class _Worker:
    process = None
    pipe = None

    def stop(self):
        if self.process is not None:
            self.pipe.close()
            if self.process.is_alive():
                self.process.kill()
            self.process.join()
            self.process.close()
            self.process = self.pipe = None

    def _receive(self, deadline):
        while True:
            deadline.check()
            if self.pipe.poll(min(0.025, max(0, deadline.end - time.monotonic()))):
                result = self.pipe.recv()
                deadline.check()
                return result

    def run(self, request, deadline):
        try:
            if self.process is None:
                ctx = multiprocessing.get_context("spawn")
                pipe, child = ctx.Pipe()
                process = ctx.Process(target=_serve, args=(child,), daemon=True)
                try:
                    process.start()
                except BaseException:
                    pipe.close()
                    raise
                finally:
                    child.close()
                self.process, self.pipe = process, pipe
                self._receive(deadline)
            self.pipe.send(request)
            error, result = self._receive(deadline)
        except (EOFError, OSError):
            self.stop()
            raise ServiceError("search_failed", "检索进程已中断，请重试。", retryable=True) from None
        except BaseException:
            # Do not let an abandoned result become the next call's reply.
            self.stop()
            raise
        if error:
            raise ServiceError(**error)
        return result


@contextmanager
def isolated_searches():
    """Share one process across a stdio thread's per-library plugin readers."""
    worker = _Worker()
    token = _worker.set(worker)
    try:
        yield
    finally:
        _worker.reset(token)
        worker.stop()
