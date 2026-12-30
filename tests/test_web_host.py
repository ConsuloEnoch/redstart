from __future__ import annotations

import json
from pathlib import Path
import threading
import time
import uuid
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
import os

import pytest

from gui.web_host.bridge import WebBridge
from gui.web_host.preferences import PreferenceStore, defaults
from gui.web_host.static_server import StaticAssetServer
from gui.web_host.tasks import TaskManager


def _request_id(prefix="req"):
    return f"{prefix}-{uuid.uuid4().hex}"


def test_bridge_whitelist_token_idempotency_and_no_traceback():
    tasks = TaskManager(step_delay=0.02, total=400)
    ready = threading.Event()
    bridge = WebBridge(tasks, renderer=lambda: "edgechromium", tray_ready=lambda: True,
                       single_instance_ready=lambda: True, on_frontend_ready=lambda _d: ready.set())
    bootstrap = bridge.bootstrap({"request_id": "bootstrap", "client": "web0-vue"})
    assert bootstrap["ok"] and bootstrap["data"]["renderer"] == "edgechromium"
    token = bootstrap["data"]["bridge_token"]
    bad = bridge.task_snapshot({"request_id": "bad", "bridge_token": "wrong"})
    assert not bad["ok"] and bad["error"]["code"] == "unauthorized" and "traceback" not in json.dumps(bad).lower()
    payload = {"request_id": _request_id("start"), "bridge_token": token}
    first = bridge.task_start(payload); second = bridge.task_start(payload)
    assert first == second and first["ok"] and first["data"]["state"] == "running"
    other = bridge.task_start({"request_id": _request_id("start"), "bridge_token": token})
    assert not other["ok"] and other["error"]["code"] == "busy"
    report = bridge.report_frontend_ready({"request_id": "ready", "bridge_token": token,
                                           "details": {"title": "test", "nested": {"ignored": True}}})
    assert report["ok"] and ready.is_set() and "nested" not in bridge.frontend_details
    tasks.cancel_and_wait()


def test_preferences_are_whitelisted_atomic_and_corruption_is_preserved(tmp_path: Path):
    path = tmp_path / "web-preferences.json"
    store = PreferenceStore(path)
    initial = store.load()
    assert initial == {"values": defaults(), "warning": ""}

    values = defaults()
    values.update({"previewOpen": True, "previewWidth": 512, "readerFontSize": 20,
                   "pageSize": 100, "hiddenColumns": ["isbn", "archive"],
                   "columnWidths": {"title": 320}, "sortKey": "year", "descending": True})
    assert store.save(values)["saved"]
    assert json.loads(path.read_text(encoding="utf-8"))["previewWidth"] == 512
    assert not path.with_suffix(".partial").exists()
    assert store.load()["values"]["columnWidths"] == {"title": 320}

    original = "{ this is not json"
    path.write_text(original, encoding="utf-8")
    broken = PreferenceStore(path)
    loaded = broken.load()
    assert loaded["values"] == defaults() and "已保留原文件" in loaded["warning"]
    with pytest.raises(ValueError, match="不会自动覆盖"):
        broken.save(values)
    assert path.read_text(encoding="utf-8") == original


def test_preferences_migrate_search_column_orders_without_losing_layout():
    from gui.web_host.preferences import validate_preferences
    for absent in ({"hitPages", "hitSnippet"}, {"hits", "hitPages", "hitSnippet"}, {"occurrences"}, {"hits", "occurrences", "hitPages", "hitSnippet"}):
        values = defaults()
        values["columnOrder"] = [key for key in values["columnOrder"] if key not in absent]
        migrated = validate_preferences(values)
        title = migrated["columnOrder"].index("title")
        assert migrated["columnOrder"][title + 1:title + 5] == ["hits", "occurrences", "hitPages", "hitSnippet"]

    values=defaults()
    values['columnOrder'].remove('occurrences')
    values['columnOrder'].remove('author');values['columnOrder'].insert(2,'author')
    values['columnWidths']['author']=237
    values['occurrenceColumnIndex']=5;values['occurrenceColumnWidth']=140
    values['occurrenceColumnHidden']=True;values['occurrenceSort']=True;values['occurrenceDescending']=True
    migrated=validate_preferences(values)
    assert [key for key in migrated['columnOrder'] if key!='occurrences']==values['columnOrder']
    assert migrated['columnWidths']['author']==237
    assert all(migrated[key]==values[key] for key in ('occurrenceColumnIndex','occurrenceColumnWidth','occurrenceColumnHidden','occurrenceSort','occurrenceDescending'))


def test_bridge_preferences_require_token_and_validate_payload(tmp_path: Path):
    tasks = TaskManager(step_delay=0.01, total=5)
    store = PreferenceStore(tmp_path / "preferences.json")
    bridge = WebBridge(tasks, renderer=lambda: "edgechromium", tray_ready=lambda: True,
                       single_instance_ready=lambda: True, preferences=store)
    bootstrap = bridge.bootstrap({"request_id": "bootstrap-web1", "client": "web1-vue"})
    token = bootstrap["data"]["bridge_token"]
    loaded = bridge.preferences_load({"request_id": "prefs-load", "bridge_token": token})
    assert loaded["ok"] and loaded["data"]["values"] == defaults()
    rejected = bridge.preferences_save({"request_id": "prefs-bad", "bridge_token": token,
                                        "values": {"version": 99}})
    assert not rejected["ok"] and rejected["error"]["code"] == "invalid_preferences"
    unauthorized = bridge.preferences_load({"request_id": "prefs-no-token", "bridge_token": "wrong"})
    assert not unauthorized["ok"] and unauthorized["error"]["code"] == "unauthorized"


def test_task_manager_sequence_cancel_and_terminal():
    tasks = TaskManager(step_delay=0.002, total=200)
    started = tasks.start_probe(); assert started.state == "running"
    # Cancellation can win the race before the runner claims execution.
    assert tasks.cancel().state in {"stopping", "cancelled"}
    finished = tasks.cancel_and_wait()
    assert finished.state == "cancelled" and finished.sequence > started.sequence
    again = tasks.start_probe(); assert again.task_id != started.task_id
    tasks.cancel_and_wait()


def test_static_server_serves_only_capability_path(tmp_path: Path):
    (tmp_path / "index.html").write_text("<h1>web0</h1>", encoding="utf-8")
    (tmp_path / "app.js").write_text("console.log('ok')", encoding="utf-8")
    server = StaticAssetServer(tmp_path); server.start()
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(server.url, timeout=3) as response:
            assert response.status == 200 and b"web0" in response.read()
            assert "default-src 'none'" in response.headers["Content-Security-Policy"]
            assert response.headers["Access-Control-Allow-Origin"] is None
        request = Request(server.url + "app.js", method="HEAD")
        with opener.open(request, timeout=3) as response:
            assert response.status == 200 and int(response.headers["Content-Length"]) > 0
        for suffix in ("../index.html", "%2e%2e/index.html", ".secret"):
            with pytest.raises(HTTPError):
                opener.open(server.url + suffix, timeout=3)
        host_request = Request(server.url, headers={"Host": "evil.example"})
        with pytest.raises(HTTPError) as exc:
            opener.open(host_request, timeout=3)
        assert exc.value.code == 403
    finally:
        server.stop()


def test_web_host_modules_do_not_import_models_or_database():
    script = """
import json, sys
from gui.web_host.bridge import WebBridge
from gui.web_host.tasks import TaskManager
blocked = [name for name in sys.modules if name == 'paddle' or name.startswith(('paddle.', 'fastembed', 'onnxruntime', 'src.db', 'sqlite3'))]
print(json.dumps(blocked))
"""
    import subprocess, sys
    completed = subprocess.run([sys.executable, "-X", "utf8", "-c", script], check=True, capture_output=True, text=True)
    assert json.loads(completed.stdout) == []


@pytest.mark.skipif(os.name != "nt", reason="Web 0 single-instance contract targets Windows")
def test_single_instance_second_process_only_wakes_primary(tmp_path: Path):
    from gui.web_host.single_instance import SingleInstanceCoordinator
    name = f"test-{uuid.uuid4().hex}"
    shown = threading.Event()
    primary = SingleInstanceCoordinator(tmp_path, name=name)
    assert primary.acquire(shown.set)
    deadline = time.monotonic() + 3
    while not primary.ready and time.monotonic() < deadline:
        time.sleep(0.01)
    assert primary.ready
    code = (
        "from gui.web_host.single_instance import SingleInstanceCoordinator; import sys; "
        "c=SingleInstanceCoordinator(sys.argv[1], name=sys.argv[2]); print(c.acquire(lambda: None))")
    import subprocess, sys
    try:
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", code,
                                 str(tmp_path), name], cwd=Path(__file__).resolve().parents[1],
                                check=True, capture_output=True, text=True, timeout=10)
        assert result.stdout.strip() == "False"
        assert shown.wait(3)
    finally:
        primary.stop()
    assert not primary.state_path.exists()


def test_retired_host_has_no_active_entry_or_tray_dependency():
    # Electron 生命周期由真实 Electron E2E 验证，不再测试被移除的宿主控制器。
    root=Path(__file__).resolve().parents[1]
    assert not (root/'gui'/'web_host'/'app.py').exists()
    assert not (root/'gui'/'web_host'/'tray.py').exists()
    entry=(root/'gui'/'web_host'/'__main__.py').read_text(encoding='utf-8')
    assert 'from .app' not in entry and '已退役' in entry
