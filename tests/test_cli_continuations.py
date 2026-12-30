"""Operate on separate processes with disposable local files and no model credentials."""
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from src.db import LIB_DB_NAME, init_library


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "private"))
    monkeypatch.setenv("PYTHONUTF8", "1")
    library = tmp_path / "合成 库"
    init_library(library)[0].close()
    return library


def run(command, root, *args, data=None, rc=0):
    result = subprocess.run([sys.executable, "-X", "utf8", "-m", "src.cli", command, str(root), *args, "--json"],
                            input=json.dumps(data, ensure_ascii=False) if data is not None else None,
                            capture_output=True, encoding="utf8", timeout=60)
    assert result.returncode == rc, (result.stdout[:900], result.stderr[-600:])
    return json.loads(result.stdout)


def test_field_token_one_use_scope_and_backup(root, tmp_path):
    field = run("field", root, "save", "--data-json", "-", data={"name": "合成分类", "kind": "text"})["id"]
    preview = run("field", root, "delete", "--field-id", field)
    assert preview["affected"] == 0 and preview["expires_in"] == 300
    other = tmp_path / "other"
    init_library(other)[0].close()
    args = ["delete", "--field-id", field, "--confirm-token", preview["token"]]
    assert "资料库" in run("field", other, *args, rc=2)["error"]["message"]
    assert "不一致" in run("field", root, "delete", "--field-id", "x", "--confirm-token", preview["token"], rc=2)["error"]["message"]
    assert Path(run("field", root, *args)["recoveryDatabase"]).is_file()
    assert not run("field", root, "list")["fields"]
    assert "已使用" in run("field", root, *args, rc=2)["error"]["message"]


def test_submit_receipt_after_restart_does_not_repeat(root, tmp_path):
    folder = tmp_path / "text"
    folder.mkdir()
    for seq in range(3):
        (folder / f"{seq}.txt").write_text("江南春" + str(seq), encoding="utf8")
    plan = run("import", root, "plan", "--path", str(folder))
    assert plan["ready_count"] == 3
    data = plan["submit_payload"]
    submitted = run("import", root, "submit", "--payload-json", "-", data=data)
    assert submitted["outcomes"] == {"done": 3} and submitted["accepted_count"] == 3
    replayed = run("import", root, "submit", "--payload-json", "-", data=data)
    assert replayed["replayed"] and replayed["submission_id"] == submitted["submission_id"]
    assert run("library", root, "inspect")["counts"]["documents"] == 3
    assert run("task", root, "docs", "--query", "江南")["total"] == 0
    assert run("task", root, "batches")["rows"] == []
    assert run("task", root, "pending")["rows"] == []


def test_cli_evidence_apply_rechecks_and_consumes_preview_under_writer(root, tmp_path):
    source = tmp_path / "合成题录.md"
    source.write_text('---\ntitle: 合成刊物\nidentifier: "007"\n---\n作者张三。1935年出版。', encoding="utf8")
    plan = run("import", root, "plan", "--path", str(source))
    result = run("import", root, "submit", "--payload-json", "-", data=plan["submit_payload"])
    assert result["outcomes"] == {"done": 1}
    data = {"items": [dict(field="author", value="张三", page=1, quote="作者张三", role="作者")]}
    preview = run("evidence", root, "preview", "--doc-id", "1", "--pages", "1",
                  "--candidates-json", "-", data=data)
    assert len(preview["candidates"]) == 1
    options = ["apply", "--doc-id", "1", "--confirm-token", preview["token"], "--accept", "1"]
    receipt = run("evidence", root, *options)
    assert receipt["updated"] == ["author"] and len(receipt["annotations"]) == 1
    assert "使用" in run("evidence", root, *options, rc=2)["error"]["message"]
    dates = run("evidence", root, "preview", "--doc-id", "1", "--pages", "1")
    assert dates["candidates"][0]["field"] == "time"


def test_modified_file_cannot_ride_preflight(root, tmp_path):
    file = tmp_path / "a.txt"
    file.write_text("原始证据", encoding="utf8")
    preview = run("import", root, "plan", "--path", str(file))
    file.write_text("另份证据", encoding="utf8")
    error = run("import", root, "submit", "--payload-json", "-", data=preview["submit_payload"], rc=2)
    assert "改变" in error["error"]["message"]
    assert run("library", root, "inspect")["counts"]["documents"] == 0


def test_cli_preview_includes_all_documents_and_expires(root, tmp_path, monkeypatch):
    from src.cli_tasks import prepare_import
    from src import cli_previews
    source = tmp_path / "documents"
    source.mkdir()
    for seq in range(55):
        (source / f"{seq}.txt").write_text(f"合成记录 {seq}", encoding="utf8")
    plan = prepare_import(root, source, "by_file", {})
    assert len(plan["units"]) == plan["ready_count"] == 55
    assert len({row["id"] for row in plan["units"]}) == 55
    then = cli_previews.time.time() + 901
    monkeypatch.setattr(cli_previews.time, "time", lambda: then)
    with pytest.raises(ValueError, match="过期"):
        cli_previews.load_preview(root, "import", plan["plan_id"])


def test_no_implicit_upgrade_on_newer_library(root):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(root / LIB_DB_NAME)) as conn, conn:
        conn.execute("INSERT INTO schema_migrations(version) VALUES(999)")
    assert "版本" in run("task", root, "docs", rc=2)["error"]["message"]


def test_task_controls_reach_only_current_foreground_queue(root, tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("合成文字", encoding="utf8")
    plan = run("import", root, "plan", "--path", str(path))
    # The child waits at real scheduler checkpoints, no service is contacted.
    held = tmp_path / "held"
    release = tmp_path / "release"
    code = """
import time,sys
from pathlib import Path
from gui.desktop_service import DesktopService
from src.cli import main
held,release=map(Path,sys.argv[1:3])
del sys.argv[1:3]
real=DesktopService._import
def wrapped(self,root,units,engine,task,cancel,*rest,**kw):
    held.touch()
    end=time.monotonic()+45
    while not release.exists():
        if not task.checkpoint():return {'cancelled': True}
        if time.monotonic()>end:raise RuntimeError('test deadline')
        time.sleep(.02)
    return real(self,root,units,engine,task,cancel,*rest,**kw)
DesktopService._import=wrapped
main()
"""
    command = [sys.executable, "-B", "-X", "utf8", "-c", code, str(held), str(release),
               "import", str(root), "submit", "--payload-json", json.dumps(plan["submit_payload"]), "--json"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf8") as worker:
        try:
            deadline = time.monotonic() + 15
            while not held.exists() and worker.poll() is None and time.monotonic() < deadline:
                time.sleep(.04)
            assert held.exists()
            batch = run("task", root, "batches")["rows"][0]
            assert batch["submission_id"] == plan["submission_id"] and batch["running"] == 1
            job = batch["targets"]["pause"][0]
            base = ["batch-op", "--submission-id", plan["submission_id"], "--jobs", str(job)]
            assert run("task", root, *base, "--op", "pause")["applied"] == 1
            assert run("task", root, "docs", "--status", "paused")["total"] == 1
            assert run("task", root, *base, "--op", "resume")["applied"] == 1
            assert run("task", root, *base, "--op", "cancel", rc=2)["error"]["code"] == "invalid_input"
        finally:
            release.touch()
            try:
                stdout, stderr = worker.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.communicate()
                raise
    assert worker.returncode == 0, (stdout, stderr)
    assert json.loads(stdout)["outcomes"] == {"done": 1}
