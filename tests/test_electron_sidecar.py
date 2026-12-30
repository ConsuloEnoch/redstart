from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import uuid

from gui.electron_sidecar import MAX_FRAME_BYTES, PROTOCOL_VERSION, SidecarProtocol
from gui.tasks import TaskManager


def _request(method: str, **params):
    return {"v": PROTOCOL_VERSION, "id": uuid.uuid4().hex,
            "method": method, "params": params}


def test_sidecar_whitelist_idempotency_and_sanitized_errors(monkeypatch):
    protocol = SidecarProtocol(TaskManager(step_delay=0.01, total=50))
    monkeypatch.setattr(protocol, "emit", lambda *_args: None)
    hello = protocol.handle(_request("host.hello"))
    assert hello["ok"] and hello["result"]["protocol"] == 1
    payload = _request("task.start")
    first = protocol.handle(payload); second = protocol.handle(payload)
    assert first == second and first["result"]["state"] == "running"
    busy = protocol.handle(_request("task.start"))
    assert not busy["ok"] and busy["error"]["code"] == "busy"
    unknown = protocol.handle(_request("os.shell"))
    assert not unknown["ok"] and unknown["error"]["code"] == "unknown_method"
    assert "traceback" not in json.dumps(unknown).lower()
    protocol.tasks.cancel_and_wait()


def test_sidecar_subprocess_jsonl_and_shutdown(tmp_path: Path):
    env = dict(__import__("os").environ, SK_RUNTIME_DIR=str(tmp_path / "runtime"), PYTHONUTF8="1")
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "gui.electron_sidecar"],
                            cwd=Path(__file__).resolve().parents[1], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")
    assert proc.stdin and proc.stdout
    try:
        request = _request("host.hello")
        proc.stdin.write(json.dumps(request) + "\n"); proc.stdin.flush()
        response = json.loads(proc.stdout.readline())
        assert response["id"] == request["id"] and response["ok"]
        shutdown = _request("host.shutdown")
        proc.stdin.write(json.dumps(shutdown) + "\n"); proc.stdin.flush()
        # task event can precede the response, so consume until matching id.
        while True:
            response = json.loads(proc.stdout.readline())
            if response.get("id") == shutdown["id"]:
                break
        assert response["ok"]
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


def test_sidecar_rejects_invalid_json_without_exiting(tmp_path: Path):
    env = dict(__import__("os").environ, SK_RUNTIME_DIR=str(tmp_path / "runtime"), PYTHONUTF8="1")
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "gui.electron_sidecar"],
                            cwd=Path(__file__).resolve().parents[1], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")
    assert proc.stdin and proc.stdout
    try:
        proc.stdin.write("{not-json}\n"); proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["error"]["code"] == "invalid_json"
        proc.stdin.write("x" * (MAX_FRAME_BYTES + 1) + "\n"); proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["error"]["code"] == "frame_too_large"
        request = _request("diagnostics.snapshot")
        proc.stdin.write(json.dumps(request) + "\n"); proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["result"]["real_library_access"] is False
    finally:
        proc.stdin.close(); proc.wait(timeout=10)


def test_model_save_forwards_read_file_revision(monkeypatch):
    protocol = SidecarProtocol(TaskManager())
    calls = []

    def save(profile, keys=None, *, expected_revision=None,clear_keys=None):
        calls.append((profile, keys, expected_revision,clear_keys))
        return profile | {"file_revision": "saved-file-revision"}

    monkeypatch.setattr(protocol.desktop, "save_model", save)
    profile = {"id": "synthetic-profile", "name": "合成配置"}
    response = protocol.handle(_request(
        "models.save", profile=profile, keys={"vision": "synthetic-key"},
        expected_revision="read-file-revision",clear_keys=['embedding']))
    assert response["ok"]
    assert response["result"]["file_revision"] == "saved-file-revision"
    assert calls == [(profile, {"vision": "synthetic-key"}, "read-file-revision",['embedding'])]
    legacy = protocol.handle(_request("models.save", profile=profile))
    assert legacy["ok"] and calls[-1] == (profile, None, None,None)
