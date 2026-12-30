"""Control messages must stay responsive while stdio MCP runs a tool."""
from __future__ import annotations

from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from src import mcp_server as mcp
from src.db import init_library


def _frame(**fields):
    return (json.dumps({"jsonrpc": "2.0", **fields}) + "\n").encode()


def _call(req_id, name="library_inspect"):
    return _frame(id=req_id, method="tools/call", params={"name": name, "arguments": {"library_id": "demo"}})


def _cancel(req_id):
    return _frame(method="notifications/cancelled", params={"requestId": req_id})


def _assert_cancelled(response):
    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "cancelled"
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


def test_stdio_interrupts_running_sql_and_reads_again(tmp_path):
    """Signal from inside a real SQLite statement, then cancel via a real pipe."""
    root = tmp_path / "library"
    conn, _ = init_library(root)
    conn.close()
    started = tmp_path / "started"
    program = """
from pathlib import Path
import sys
from src import mcp_server

stats = mcp_server.repo.stats
def slow_stats(conn):
    mcp_server.repo.stats = stats
    conn.create_function("started", 0, lambda: Path(sys.argv[1]).touch() or 0)
    conn.execute('''WITH RECURSIVE counter(n) AS (
        SELECT started() UNION ALL SELECT n+1 FROM counter WHERE n<1000000000
    ) SELECT sum(n) FROM counter''').fetchone()
    return stats(conn)

mcp_server.repo.stats = slow_stats
raise SystemExit(mcp_server.main(["--library", "demo=" + sys.argv[2]]))
"""
    with subprocess.Popen(
        [sys.executable, "-c", program, str(started), str(root)],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "SK_RUNTIME_DIR": str(tmp_path / "runtime"), "PYTHONUTF8": "1"},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        try:
            proc.stdin.write(_call("slow"))
            proc.stdin.flush()
            deadline = time.monotonic() + 20
            while not started.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert started.exists(), "subprocess never reached the long read-only query"
            out, err = proc.communicate(_cancel("slow") + _call(2), timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    assert proc.returncode == 0, err.decode(errors="replace")
    cancelled, complete = map(json.loads, out.splitlines())
    assert cancelled["id"] == "slow"
    _assert_cancelled(cancelled)
    assert complete["id"] == 2
    assert complete["result"]["structuredContent"]["counts"]["documents"] == 0


def test_queue_full_still_processes_control_and_cancels_before_execution(monkeypatch):
    monkeypatch.setattr(mcp, "MAX_QUEUED_CALLS", 2)
    server = mcp.ShiliaoMcpServer({})
    wire = StringIO()
    started = threading.Event()
    executed = []

    def call_tool(name, args, *, cancel_event):
        executed.append(name)
        if name == "running":
            started.set()
            assert cancel_event.wait(5)
            raise InterruptedError()
        return {"name": name}

    monkeypatch.setattr(server, "call_tool", call_tool)

    def frames():
        yield _call(0, "running")
        assert started.wait(5)
        yield _call(1, "skip")
        yield _call(2, "last")
        yield _call(3, "overflow")
        yield _call(0, "duplicate")
        yield _cancel([])  # Invalid IDs must not stop the reader.
        yield _cancel(False)  # False must not alias integer ID 0.
        yield _frame(method="ping", id=4)
        assert executed == ["running"]
        assert not server._inflight[0].is_set()
        assert json.loads(wire.getvalue().splitlines()[-1])["id"] == 4
        yield _cancel(1)
        yield _cancel(0)
        # EOF must still flush the remaining accepted tool and both errors.

    assert mcp.serve_stdio(server, frames(), wire) == 0
    assert executed == ["running", "last"]
    overflow, duplicate, pong, running, skipped, last = map(json.loads, wire.getvalue().splitlines())
    assert overflow["id"] == 3 and overflow["error"]["code"] == -32000
    assert duplicate["id"] == 0 and duplicate["error"]["code"] == -32600
    assert pong["result"] == {}
    assert [running["id"], skipped["id"], last["id"]] == [0, 1, 2]
    _assert_cancelled(running)
    _assert_cancelled(skipped)
    assert last["result"]["structuredContent"] == {"name": "last"}
    assert not server._inflight


def test_tool_extension_keeps_completed_receipt_on_late_cancel():
    committed = threading.Event()

    class Extension(mcp.ShiliaoMcpServer):
        def tool_definitions(self):
            return super().tool_definitions() + [{"name": "extension"}]

        def call_tool(self, name, args, *, cancel_event):
            committed.set()
            assert cancel_event.wait(5)
            return {"receipt": "done"}

    def frames():
        yield _frame(id=1, method="tools/list")
        yield _call(2, "extension")
        assert committed.wait(5)
        yield _cancel(2)

    wire = StringIO()
    assert mcp.serve_stdio(Extension({}), frames(), wire) == 0
    tools, receipt = map(json.loads, wire.getvalue().splitlines())
    assert tools["result"]["tools"] == mcp.ShiliaoMcpServer({}).tool_definitions() + [{"name": "extension"}]
    assert len(tools["result"]["tools"]) == 11
    assert receipt["result"]["structuredContent"] == {"receipt": "done"}


def test_broken_output_cancels_running_and_discards_waiting_tools(monkeypatch):
    server = mcp.ShiliaoMcpServer({})
    started = threading.Event()
    executed = []

    class BrokenOutput(StringIO):
        def write(self, line):
            raise BrokenPipeError()

    def call_tool(name, args, *, cancel_event):
        executed.append(name)
        started.set()
        if cancel_event.wait(5):
            executed.append("cancelled")
        return {}

    monkeypatch.setattr(server, "call_tool", call_tool)

    def frames():
        yield _call(1, "running")
        assert started.wait(5)
        yield _call(2, "never-run")
        yield _frame(id=3, method="ping")

    assert mcp.serve_stdio(server, frames(), BrokenOutput()) == 1
    assert executed == ["running", "cancelled"]
    assert not server._inflight


def test_invalid_extension_error_cannot_stop_queue_or_break_eof(monkeypatch):
    server = mcp.ShiliaoMcpServer({})

    def call_tool(name, args, *, cancel_event):
        if name == "bad":
            raise mcp.ServiceError("oops", "unserializable", details={"invalid": object()})
        return {"ok": True}

    monkeypatch.setattr(server, "call_tool", call_tool)
    wire = StringIO()
    assert mcp.serve_stdio(server, [_call(1, "bad"), _call(2, "good")], wire) == 0
    failure, success = map(json.loads, wire.getvalue().splitlines())
    assert failure["id"] == 1 and failure["error"]["code"] == -32603
    assert success["id"] == 2 and success["result"]["structuredContent"]["ok"]
    assert not server._inflight
