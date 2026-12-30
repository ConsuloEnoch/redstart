"""Agent archive round trips against isolated libraries and local plugin settings."""
from contextlib import closing
import json
import os
import subprocess
import sys
import threading

import pytest

from src import archive_import, codex_plugin
from src.db import LIB_DB_NAME, connect
from src.plugin_server import PluginServer
from src.service_errors import ServiceError
from test_codex_plugin import paths, configure, apply


LIB = {"library_id": "work"}


def item(i, **extra):
    return {"identifier": f"X01-003-0012-{i:04d}", "title": "合成同题", "date": "19520000", **extra}


def inline(server, rows, **params):
    return server.call_tool("preview_archive_import", {**LIB, "records": rows, **params})


def fill(server, rows, **params):
    return server.call_tool("preview_archive_text", {**LIB, "records": rows, **params})


def receipts(server, plan, **params):
    return server.call_tool("archive_receipt", {**LIB, "submission_id": plan["preview"]["submission_id"], **params})


def cli(lib, action, *args, payload=None, rc=0):
    command = [sys.executable, "-m", "src.cli", "import", str(lib), action, *map(str, args), "--json"]
    if payload is not None:
        command += ["--payload-json", "-"]
    result = subprocess.run(command, input=payload, capture_output=True, timeout=60, encoding="utf8")
    assert result.returncode == rc, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_inline_registration_fill_candidate_and_recover_receipts(paths):
    root, _, config = paths
    s = configure(paths, "archive,backup")
    initial = [item(1), item(2, pages=[{"label": "抄本一", "text": "现有摘录"}])]
    plan = inline(s, initial, archive="合成馆", with_backup=True)
    assert plan["requires_confirm"] and plan["preview"]["actions"] == {"create": 2}
    assert "现有摘录" not in json.dumps(plan, ensure_ascii=False)
    assert receipts(s, plan)["status"] == "not_found"
    assert not list((root / "backups").glob("*.zip"))
    result = apply(s, plan)
    assert result["committed"] == 2 and result["backup"]["verified"]
    assert (root / "backups" / result["backup"]["snapshot"]).is_file()
    assert result["submission_id"] == plan["preview"]["submission_id"]
    assert result["job_id"] == s.call_tool("job_status", LIB)["rows"][0]["id"]
    with pytest.raises(ServiceError, match="已使用"):
        apply(s, plan)
    replay = inline(s, initial, archive="合成馆", with_backup=True)
    assert replay["preview"]["actions"] == {"skip": 2} and not replay["requires_confirm"]
    assert not replay["preview"]["submission_id"]
    s = PluginServer(config)
    first = receipts(s, plan, limit=1)
    assert first["status"] == "done" and first["more"] and first["rows"][0]["version_uuid"] is None
    second = receipts(s, plan, limit=1, after=first["next_after"])
    assert not second["more"] and second["rows"][0]["version_uuid"]
    status = s.call_tool("archive_status", dict(LIB, state="missing"))
    assert status["total"] == 1
    row = status["rows"][0]
    assert first["rows"][0]["uuid"] == row["uuid"]
    body = {"identifier": row["identifier"], "uuid": row["uuid"],
            "pages": [{"label": "册一", "text": "火车运输"}, {"text": "轮船运输"}]}
    update = fill(s, [body])
    assert update["preview"]["actions"] == {"fill": 1}
    body["pages"][0]["text"] = "调用方后改"
    assert apply(s, update)["committed"] == 1
    linked = receipts(s, update)["rows"][0]
    assert linked["pages"] == 2 and linked["uuid"] == row["uuid"]
    page = s.call_tool("read_page", dict(LIB, doc_id=row["doc_id"], page_no=1))
    assert page["bookPageLabel"] == "册一" and "火车运输" in str(page)
    extra = {"identifier": row["identifier"], "text": "未采用新稿"}
    protected = fill(s, [extra])
    assert not protected["requires_confirm"] and protected["preview"]["errors"][0]["code"] == "has_text"
    new = fill(s, [extra], new_edition=True)
    apply(s, new)
    candidates = s.call_tool("archive_status", dict(LIB, state="candidate"))
    assert candidates["rows"][0]["candidate_version_uuids"] == [receipts(s, new)["rows"][0]["version_uuid"]]
    assert candidates["rows"][0]["adopted_version_uuid"] == linked["version_uuid"]
    assert not s.call_tool("fulltext_search", dict(LIB, query="未采用新稿"))["total"]
    assert not list((root / "consume").iterdir())


def test_blocked_rows_page_beyond_50_without_host_paths_or_text(paths):
    s = configure(paths, "archive")
    plan = fill(s, [{"identifier": item(i)["identifier"], "text": f"私有材料{i}"} for i in range(85)])
    assert not plan["requires_confirm"] and plan["preview"]["error_count"] == 85
    assert not plan["preview"]["submission_id"]
    page = s.call_tool("archive_preview_rows", dict(LIB, token=plan["token"], scope="blocked", offset=50))
    assert page["total"] == 85 and len(page["rows"]) == 35 and not page["more"]
    assert all(r["code"] == "unknown_identifier" for r in page["rows"])
    for payload in [page, plan]:
        assert "私有材料" not in json.dumps(payload, ensure_ascii=False)
        assert str(paths[0].parent) not in str(payload)
    with pytest.raises(ServiceError):
        apply(s, plan)
    with pytest.raises(ServiceError):
        s.call_tool("archive_preview_rows", dict(library_id="read", token=plan["token"]))
    assert s.call_tool("archive_status", LIB)["total"] == 0


def test_grants_and_typed_params(paths, monkeypatch):
    s = configure(paths, "import,edit")
    defs = {d["name"] for d in s.tool_definitions()}
    assert "archive_status" in defs and "preview_archive_text" not in defs
    with pytest.raises(ServiceError) as exc:
        inline(s, [item(1)])
    assert exc.value.code == "permission_denied"
    s = configure(paths, "archive")
    for args in (dict(source="."), dict(records=[item(1)], with_backup=True)):
        with pytest.raises(ServiceError) as exc:
            s.call_tool("preview_archive_import", {**LIB, **args})
        assert exc.value.code == "permission_denied"
    for params in ({"source": ".", "records": []}, {"records": [item(1)] * 101},
                   {"records": [item(1)], "new_edition": 1}, {"batch_docs": True, "records": [item(1)]},
                   {"records": [item(1)], "allow_remote": True}, {"records": [item(1, unknown=1)]}):
        with pytest.raises(ServiceError):
            s.call_tool("preview_archive_import", {**LIB, **params})
    with pytest.raises(ServiceError):
        s.call_tool("archive_status", dict(LIB, identifiers=None))
    plan = inline(s, [item(1)])
    with pytest.raises(ServiceError):
        apply(s, plan, allow_remote=True)
    with pytest.raises(ServiceError):
        apply(s, plan, action="archive_text")
    with pytest.raises(ServiceError):
        apply(s, plan, library_id="read")
    monkeypatch.setattr("src.plugin_server.TTL", 0)
    expired = inline(s, [item(2)])
    with pytest.raises(ServiceError) as error:
        apply(s, expired)
    assert error.value.code == "preview_stale"
    codex_plugin.main(["configure", "--clear", "--config", str(paths[2])])
    with pytest.raises(ServiceError) as error:
        apply(s, plan)
    assert error.value.code == "configuration_changed"


def test_authorized_jsonl_rechecks_source_and_identity(paths):
    root, inbox, _ = paths
    s = configure(paths, "archive,import")
    folder = inbox / "稿件"
    folder.mkdir()
    code = item(1)["identifier"]
    (folder / (code + ".md")).write_text(
        f"---\narchive_id: {code}\nfonds: X01-003\ntitle: 同题\nstatus: 仅编目\n---\n", encoding="utf8")
    plan = s.call_tool("preview_archive_import", dict(LIB, source="稿件"))
    assert apply(s, plan)["committed"] == 1
    for value in ("../数据.jsonl", str(root), r"..\x", "/abs", "file:stream"):
        with pytest.raises(ServiceError):
            s.call_tool("preview_archive_text", dict(LIB, source=value))
    data = inbox / "稿件.jsonl"
    def write(value, **extra):
        data.write_text(json.dumps(dict(identifier=code, text=value, **extra)), encoding="utf8")
    write("测试正文", uuid="0"*32)
    p = s.call_tool("preview_archive_text", dict(LIB, source=data.name))
    assert not p["requires_confirm"] and p["preview"]["errors"][0]["code"] == "identity_mismatch"
    write("测试正文")
    first = s.call_tool("preview_archive_text", dict(LIB, source=data.name))
    write("替代内容")
    with pytest.raises(ServiceError) as exc:
        apply(s, first)
    assert exc.value.code == "preview_stale"
    next_plan = s.call_tool("preview_archive_text", dict(LIB, source=data.name))
    with closing(connect(root / LIB_DB_NAME)) as db, db:
        db.execute("UPDATE documents SET title='人工改题'")
    with pytest.raises(ServiceError) as exc:
        apply(s, next_plan)
    assert exc.value.code == "preview_stale"
    assert s.call_tool("archive_status", dict(LIB, state="missing"))["total"] == 1


def test_partial_receipt_and_precise_replan(paths, monkeypatch):
    s = configure(paths, "archive")
    source = [item(n, text=f"材料第{n}号") for n in range(4)]
    plan = inline(s, source, batch_docs=2)
    original = archive_import._write
    def fail(*args):
        original(*args)
        if args[3].code.endswith("0003"):
            raise OSError(r"C:\secret\filename.txt")
    with monkeypatch.context() as ctx:
        ctx.setattr(archive_import, "_write", fail)
        with pytest.raises(ServiceError) as err:
            apply(s, plan)
    assert "secret" not in str(err.value.to_dict())
    assert err.value.code == "partial_failure" and err.value.details["committed"] == 2
    receipt = receipts(s, plan)
    assert receipt["status"] == "partial" and len(receipt["rows"]) == 2
    assert receipt["rows"][1]["identifier"] == item(1)["identifier"]
    again = inline(s, source)
    assert again["preview"]["actions"] == {"skip": 2, "create": 2}
    assert apply(s, again)["committed"] == 2
    assert receipts(s, again)["status"] == "done"
    assert s.call_tool("archive_status", LIB)["total"] == 4


def test_cancel_between_batches_does_not_hide_committed_work(paths, monkeypatch):
    s = configure(paths, "archive")
    plan = inline(s, [item(i) for i in range(3)], batch_docs=1)
    original, event = archive_import._write, threading.Event()
    def stop(*args):
        original(*args)
        event.set()
    monkeypatch.setattr(archive_import, "_write", stop)
    with pytest.raises(ServiceError) as err:
        s.call_tool("confirm_change", dict(LIB, action=plan["action"], token=plan["token"], confirm=True),
                    cancel_event=event)
    assert err.value.code == "cancelled" and err.value.details["committed"] == 1
    assert receipts(s, plan)["committed"] == 1


def test_cli_stdin_query_detail_and_receipt(paths):
    root, src, _ = paths
    payload = json.dumps([item(1), item(2)])
    common = ("--with-backup",)
    plan = cli(root, "archives", "--dry-run", "--details", "all", "--limit", 1, *common, payload=payload)
    assert plan["details"]["next_offset"] == 1
    result = cli(root, "archives", "--expect-plan", plan["plan_hash"], *common, payload=payload)
    assert result["backup"]["verified"]
    rows = cli(root, "archive-status", "--state", "missing", "--limit", 1)
    assert rows["total"] == 2 and rows["more"]
    query = {"identifiers": [item(1)["identifier"], "missing"]}
    assert cli(root, "archive-status", payload=json.dumps(query))["not_found"] == ["missing"]
    sid = result["submission_id"]
    first = cli(root, "archive-receipt", "--submission-id", sid, "--limit", 1)
    assert cli(root, "archive-receipt", "--submission-id", sid, "--after",
               first["next_after"])["rows"][0]["identifier"] == item(2)["identifier"]
    source = src / "材料.jsonl"
    source.write_text(json.dumps({"identifier": item(1)["identifier"], "pages": [{"text": "正文"}]}), encoding="utf8")
    assert cli(root, "archive-text", "--source", source)["committed"] == 1
    bad = cli(root, "archive-text", "--dry-run", "--details", "blocked",
              payload=json.dumps([{"identifier": "unknown", "text": "word"}]), rc=2)
    assert bad["details"]["rows"][0]["code"] == "unknown_identifier"
    duplicate = '[{"identifier":"a","text":"first","text":"last"}]'
    assert cli(root, "archive-text", payload=duplicate, rc=2)["error_detail"]["code"] == "invalid_input"


def test_bulk_detail_pagination_and_full_wire_contract(paths):
    server = configure(paths, "archive")
    data = [item(i, text=f"离线抄本{i}") for i in range(100)]
    def call(name, **arguments):
        response = server.handle_message({"jsonrpc": "2.0", "id": 123, "method": "tools/call",
                                          "params": {"name": name, "arguments": {**LIB, **arguments}}})
        result = response["result"]
        assert not result["isError"], result["structuredContent"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        return result["structuredContent"]
    p = call("preview_archive_import", records=data)
    assert p["preview"]["details"]["next_offset"] == 5
    assert len(call("archive_preview_rows", token=p["token"], scope="review", offset=95)["rows"]) == 5
    committed = call("confirm_change", action=p["action"], token=p["token"], confirm=True)["result"]
    assert committed["committed"] == 100
    page = call("archive_receipt", submission_id=committed["submission_id"], limit=100)
    assert len(page["rows"]) == 100 and not page["more"]
    assert "离线抄本" not in json.dumps(page, ensure_ascii=False)
    assert {r["identifier"] for r in page["rows"]} == {r["identifier"] for r in data}


def test_no_backfill_into_unrelated_document_or_reuse_of_stale_plan(paths):
    root, _, _ = paths
    with closing(connect(root / LIB_DB_NAME)) as db, db:
        db.execute("INSERT INTO documents(title,doc_type,identifier) VALUES('合成同题','书籍','book')")
    server = configure(paths, "archive")
    report = fill(server, [{"identifier": "book", "text": "不匹配"}])
    assert report["preview"]["errors"][0]["code"] == "wrong_type"
    plan = archive_import.import_archives(root, [item(1)], dry_run=True)
    error = cli(root, "archives", "--expect-plan", plan["plan_hash"], payload=json.dumps([item(2)]), rc=2)
    assert error["error_detail"]["code"] == "preview_stale"
    assert server.call_tool("archive_status", LIB)["total"] == 0


def test_live_plugin_workbook_preview_replies_before_stdin_eof(paths):
    """A one-shot communicate() closes stdin and hides a Windows import stall."""
    from openpyxl import Workbook
    _, inbox, config = paths
    configure(paths, "archive,import")
    code = item(4)["identifier"]
    folder = inbox / "archives"
    folder.mkdir()
    (folder / (code + ".md")).write_text(
        f"---\narchive_id: {code}\nfonds: X01-003\ntitle: 合成条目\n---\n", encoding="utf8")
    book = Workbook()
    book.active.title = "档案总编目"
    book.active.append(["档号", "题名"])
    book.active.append([code, "合成条目"])
    book.save(inbox / "catalog.xlsx")
    book.close()

    cmd = [sys.executable, "-E", "-X", "utf8", "-m", "src.codex_plugin", "serve", "--config", str(config)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf8") as proc:
        timeout = threading.Timer(30, proc.stdin.close)
        timeout.start()
        try:
            def call(number, name, **arguments):
                request = dict(jsonrpc="2.0", id=number, method="tools/call",
                               params=dict(name=name, arguments=arguments))
                proc.stdin.write(json.dumps(request) + "\n")
                proc.stdin.flush()
                response = json.loads(proc.stdout.readline())
                assert not proc.stdin.closed and response["id"] == number
                assert not response["result"]["isError"]
                return response["result"]["structuredContent"]

            assert call(1, "list_libraries")["default"] == "work"
            assert call(2, "preview_archive_import", **LIB, source=".")["preview"]["actions"] == {"create": 1}
            assert call(3, "archive_status", **LIB)["total"] == 0
        finally:
            timeout.cancel()
            timeout.join()
