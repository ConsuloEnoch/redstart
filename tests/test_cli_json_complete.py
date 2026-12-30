"""Single-result CLI protocol on isolated, synthetic libraries."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from src import cli
from src.db import LIB_DB_NAME, connect


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("SK_LLM_API_KEY", "mock-secret-never-print")

    def invoke(*args, rc=0):
        monkeypatch.setattr(sys, "argv", ["sk", *map(str, args), "--json"])
        if rc:
            with pytest.raises(SystemExit) as exc:
                cli.main()
            assert exc.value.code == rc
        else:
            cli.main()
        result = capsys.readouterr()
        assert "mock-secret-never-print" not in result.out + result.err
        data = json.loads(result.out)
        if rc:
            assert data["error"]
            assert {"code", "message", "retryable"} <= data["error_detail"].keys()
        return data

    return invoke


@pytest.fixture
def root(tmp_path, run):
    path = tmp_path / "合成 库"
    data = run("init", path)
    assert data["library"] == str(path)
    assert data["schema_version"] == data["migrations"][-1]
    assert run("init", path)["migrations"] == []
    return path


@pytest.fixture
def document(root, run, monkeypatch):
    monkeypatch.setattr("src.ocr.ppocr._detect_device", lambda: "cpu")
    source = root / "consume" / "合成报刊.jpg"
    source.write_bytes(b"mock-image")
    summary = run("ingest", root, "--engine", "mock", "--dry-run")
    assert summary["dry_run"] and summary["new"] == 1 and source.exists()
    job = run("-v", "ingest", root, "--engine", "mock", "--embed", "--time-scan")
    assert job["job_id"] and job["status"] == "done" and job["docs"] == 1
    assert job["embedding"]["embedded"] == 1 and job["time_scan"][0]["filled"] == 1
    return job["doc_ids"][0]


def test_every_command_advertises_json(monkeypatch):
    def check(parser):
        commands = parser._subparsers._group_actions[0].choices
        assert len(commands) >= 46
        for name, command in commands.items():
            assert "--json" in command.format_help(), name
        raise SystemExit(0)

    monkeypatch.setattr(cli.cli_json.ArgumentParser, "parse_args", check)
    with pytest.raises(SystemExit) as done:
        cli.main()
    assert done.value.code == 0


def test_new_business_ingest_with_no_ocr(root, run):
    (root / "consume" / "合成资料.txt").write_text("1935年，水利工程。", encoding="utf8")
    preview = run("ingest", root, "--no-ocr", "--dry-run")
    assert preview["dry_run"] and preview["source_files"] == 1
    data = run("ingest", root, "--no-ocr")
    assert data["status"] == "done" and data["job_id"] and data["processed"] == 1


def test_legacy_ocr_attachment_and_edit(root, run, document, tmp_path, monkeypatch):
    job = run("reocr", root, document, "--engine", "mock")
    assert job["job_id"] and job["status"] == "done" and job["done_pages"] == 1
    low = run("lowconf", root, "--threshold", 1)
    assert low["total"] == 1 and low["rows"][0]["document_id"] == document
    monkeypatch.setattr("src.ocredit.edit_page_with_editor", lambda *a: pytest.fail("editor"))
    run("ocr-edit", root, document, 1, rc=2)
    run("ocr-edit", root, document, 99, "--text", "无此页", rc=2)
    assert run("ocr-edit", root, document, 1, "--text", "合成甲")["updated"]
    source = tmp_path / "校对.txt"
    source.write_text("合成乙", encoding="utf8")
    assert run("ocr-edit", root, document, 1, "--file", source)["chars"] == 3
    assert run("show", root, document, 1)["pages"][0]["ocr_text"] == "合成乙"
    extra = tmp_path / "原件.jpg"
    extra.write_bytes(b"mock-second-image")
    assert run("attach", root, document, extra, "--engine", "mock")["attached"]


def test_open_only_sends_requested_action(root, run, document, monkeypatch):
    calls = []
    monkeypatch.setattr(os, "startfile", calls.append, raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda command, **kwargs: calls.append(command))
    monkeypatch.setenv("SK_DESKTOP_EXE", sys.executable)
    item = run("open", root, document, "--list")["files"][0]
    assert item["exists"] and not calls
    assert run("open", root, document)["sent"] and calls == [item["path"]]
    uri = run("show", root, document, 1)["pages"][0]["location_uri"]
    run("open", root, "--list", "--locate", uri, rc=2)
    assert len(calls) == 1
    assert run("open", root, "--locate", uri)["location_uri"] == uri
    assert calls[-1] == [sys.executable, "--locate", uri]


def test_all_page_time_actions_and_filtered_export(root, run, document, tmp_path):
    args = ("pagetime", root)
    assert run(*args, "scan", document)["filled"] == 1
    assert run(*args, "confirm", document, 1)["confirmed"]
    assert run(*args, "set", document, 1, 1937)["set"]
    rows = run(*args, "list", document)["rows"]
    assert rows[0]["year_int"] == 1937
    file = run(*args, "export", document, "--file", tmp_path / "时间.csv")["file"]
    assert run(*args, "import", document, "--file", file)["imported"] == 1
    assert "--allow-remote" in run(*args, "scan", document, "--llm", rc=2)["error"]
    data = run("export", root, "农业", "--year", "1937")
    assert data["count"] == 1 and Path(data["files"][0]).exists()
    assert run("export", root, "农业", "--year", "1936") == {"files": [], "count": 0}


def test_restore_to_empty_target(root, run, document, tmp_path):
    snapshot = run("backup", root)["snapshot"]
    target = tmp_path / "恢复"
    result = run("restore", target, snapshot)
    assert result["restored"] and result["stats"]["documents"] == 1
    assert result["pre_restore_backup"] is None
    assert run("show", target, document)["title"] == "合成报刊"
    run("restore", tmp_path / "缺失", tmp_path / "不存在.zip", rc=1)


def test_failure_shapes_and_safe_unhandled_errors(root, run, monkeypatch):
    data = run("show", root, 999, rc=1)
    assert isinstance(data["error"], str) and data["error_detail"]["message"] == data["error"]
    data = run("vector", root, "passages", rc=2)
    assert data["error_detail"] == data["error"]
    assert run("show", root, "mock-secret-never-print", rc=2)["error_detail"]["code"] == "invalid_input"
    assert run("open", root, rc=1)["error_detail"]["message"]
    assert run("lowconf", root, "--threshold", "nan", rc=2)["error_detail"]["code"] == "invalid_input"

    def failure(*args):
        print("third-party stdout")
        raise RuntimeError("mock-secret-never-print")

    monkeypatch.setattr(cli, "cmd_stats", failure)
    assert run("stats", root, rc=1)["error_detail"]["code"] == "internal_error"


def test_partial_failure_retains_counts_and_interruption(root, run, monkeypatch):
    monkeypatch.setattr(cli, "ingest", lambda *a, **kw: {"failed": 1, "processed": 3, "doc_ids": []})
    partial = run("ingest", root, "--engine", "mock", rc=2)
    assert partial["status"] == "partial" and partial["processed"] == 3
    assert partial["error_detail"]["code"] == "partial_failure"

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(cli, "reocr", interrupt)
    cancelled = run("reocr", root, 1, "--engine", "mock", rc=130)
    assert cancelled["job_id"] and cancelled["error_detail"]["code"] == "cancelled"
    monkeypatch.setattr("src.doctor.doctor", lambda *a, **kw: {"ok": False, "checks": {"sqlite": False}})
    check = run("doctor", root, "--quick", rc=2)
    assert check["error_detail"]["code"] == "check_failed" and check["checks"] == {"sqlite": False}


def test_tag_optimistic_identity_guard(root, run, document):
    conn = connect(root / LIB_DB_NAME)
    try:
        uuid = conn.execute("SELECT uuid FROM documents WHERE id=?", (document,)).fetchone()[0]
    finally:
        conn.close()
    args = ("tag", root)
    assert run(*args, "add", document, "合成", "--uuid", uuid)["doc_ids"] == [document]
    error = run(*args, "remove", document, "合成", "--uuid", "changed", rc=2)
    assert error["error_detail"]["code"] == "conflict"
    run(*args, "remove", document, "合成", "--uuid", uuid, "--docs", document, rc=2)
    assert run(*args, "list", document)["tags"] == ["合成"]
    run(*args, "remove", document, "合成", "--uuid", uuid)
    assert run(*args, "list", document)["tags"] == []


def test_subprocess_json_is_utf8_even_with_legacy_console_encoding(tmp_path):
    env = dict(os.environ, SK_RUNTIME_DIR=str(tmp_path / "runtime"), PYTHONIOENCODING="ascii")
    proc = subprocess.run([sys.executable, "-m", "gui.electron_sidecar", "--cli", "init",
                           str(tmp_path / "水渠"), "--json"], env=env, capture_output=True,
                          timeout=45, encoding="utf8")
    assert proc.returncode == 0 and "水渠" in json.loads(proc.stdout)["library"]


def test_subprocess_native_output_does_not_corrupt_json(tmp_path):
    code = """
import os, sys
from src import cli
def synthetic(args):
    os.write(1, b'noise')
    print('banner')
    cli._json_out({'ok': True})
cli.cmd_stats = synthetic
cli.main()
"""
    proc = subprocess.run([sys.executable, "-c", code, "stats", str(tmp_path / "lib"), "--json"],
                          env=dict(os.environ, SK_RUNTIME_DIR=str(tmp_path / "runtime")),
                          capture_output=True, timeout=45, encoding="utf8")
    assert proc.returncode == 0 and json.loads(proc.stdout) == {"ok": True}
