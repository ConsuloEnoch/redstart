"""Stage 3 tests: ServiceError, location URIs, CLI-SEARCH-001 fixes, delete safety, CLI parity, and stdio MCP."""
from __future__ import annotations

from argparse import Namespace
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from src import cli, delete, editions, item_time, location_uri, repo
from src.db import LIB_DB_NAME, MIGRATIONS_DIR, connect, init_library, run_migrations
from src.service_errors import ServiceError, map_exception
from src.textnorm import prepare_for_index


def _seed_library(root: Path) -> tuple[int, str]:
    conn, _ = init_library(root)
    try:
        with conn:
            doc_id = repo.create_document(conn, "民国铁路档案")
            repo.apply_meta(conn, doc_id, {"author": "张编者", "doc_type": "档案", "pub_year": "1985"}, "manual")
            f_path = root / "storage" / "originals" / "sample.txt"
            f_path.parent.mkdir(parents=True, exist_ok=True)
            f_path.write_text("沪宁铁路筹款第一页\n", encoding="utf-8")
            fid = repo.add_file(conn, doc_id, "primary", "storage/originals/sample.txt", ".txt", "a" * 64)
            for pno, text in [(1, "沪宁铁路筹款第一页，详细记录借款章程与利息。"), (2, "第二页记载津浦铁路续借银元事宜。")]:
                norm, seg = prepare_for_index(text)
                repo.ensure_page_placeholder(conn, doc_id, pno, fid)
                pg = repo.get_page(conn, doc_id, pno)
                repo.fill_page(conn, pg["id"], text=text, norm=norm, seg=seg, engine="manual", conf=0.98)
            repo.update_document_status(conn, doc_id)
            item_time.set_item_time(conn, doc_id, "1936-03-18")
            # Add a non-adopted second edition to verify multi-edition read isolation.
            v_alt = editions.new_manual(conn, doc_id, "未采用草稿", [{"text": "SECRET_UNADOPTED_TEXT_XYZ", "label": "u1"}])
            # Ensure adopted edition remains the original OCR edition.
            adopted_uuid = conn.execute(
                "SELECT version_uuid FROM document_versions WHERE document_id=? AND is_adopted=1", (doc_id,)
            ).fetchone()[0]
            assert v_alt is not None and adopted_uuid
            return doc_id, adopted_uuid
    finally:
        conn.close()


def test_location_uri_roundtrip_and_validation():
    loc = {
        "libraryUuid": "lib-1",
        "documentUuid": "doc-1",
        "pageUuid": "page-1",
        "docId": 7,
        "pageNo": 2,
        "textVersion": "abc123",
        "bookPageLabel": "p.12",
        "ranges": [{"start": 2, "end": 8}],
    }
    uri = location_uri.build_location_uri(loc)
    assert uri.startswith("shiliao:loc/")
    parsed = location_uri.parse_location_uri(uri)
    assert parsed["kind"] == "loc"
    assert parsed["libraryUuid"] == "lib-1"
    assert parsed["pageUuid"] == "page-1"
    assert parsed["ranges"] == [{"start": 2, "end": 8}]

    ed_uri = 'shiliao:edition/' + json.dumps({
        "libraryUuid": "lib-1", "documentUuid": "doc-1", "versionUuid": "v-1", "pageUuid": "page-1", "revisionId": "rev-1",
    })
    ed_parsed = location_uri.parse_location_uri(ed_uri)
    assert ed_parsed["kind"] == "edition" and ed_parsed["revisionId"] == "rev-1"

    with pytest.raises(ValueError):
        location_uri.parse_location_uri("https://example.com/nope")
    with pytest.raises(ValueError):
        location_uri.parse_location_uri("shiliao:loc/not-valid-base64!!!")


@pytest.mark.parametrize("name", ["Redstart.exe", "ShiliaoKB.exe"])
def test_cli_open_uses_explicit_desktop_path_and_keeps_uri(tmp_path, monkeypatch, name):
    exe = tmp_path / "合成 控制台" / name
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setenv("SK_DESKTOP_EXE", str(exe))
    launches = []
    monkeypatch.setattr(subprocess, "Popen", launches.append)
    uri = location_uri.build_location_uri(dict(libraryUuid="lib", documentUuid="doc", pageUuid="page"))
    cli.cmd_open(Namespace(locate=uri))
    assert launches == [[str(exe), "--locate", uri]]


def test_cli_open_suggests_redstart_when_desktop_is_unconfigured(monkeypatch):
    monkeypatch.delenv("SK_DESKTOP_EXE", raising=False)
    uri = location_uri.build_location_uri(dict(libraryUuid="lib", documentUuid="doc", pageUuid="page"))
    with pytest.raises(SystemExit, match=r"SK_DESKTOP_EXE.*Redstart\.exe"):
        cli.cmd_open(Namespace(locate=uri))


def test_service_error_mapping():
    import sqlite3
    err = map_exception(sqlite3.OperationalError("database is locked"))
    assert err.code == "library_busy" and err.retryable is True
    assert map_exception(InterruptedError("stop")).code == "cancelled"
    assert ServiceError("remote_disabled", "off").to_dict()["code"] == "remote_disabled"


def test_cli_search_001_multiversion_and_json_cleanliness(tmp_path, capsys):
    root = tmp_path / "lib"
    doc_id, _ = _seed_library(root)

    # 1. repo.stats() must exclude non-adopted edition pages.
    with closing(connect(root / LIB_DB_NAME)) as conn:
        st = repo.stats(conn)
        assert st["pages"] == 2

    # 2. cmd_show --json must exclude non-adopted text and emit pure JSON with location_uri.
    cli.cmd_show(Namespace(library=str(root), doc_id=doc_id, page=None, query=None, json=True))
    shown = json.loads(capsys.readouterr().out)
    assert len(shown["pages"]) == 2
    assert all("SECRET_UNADOPTED_TEXT_XYZ" not in p["ocr_text"] for p in shown["pages"])
    assert shown["pages"][0]["location_uri"].startswith("shiliao:loc/")

    # 3. cmd_search --year --json must NOT emit Chinese hint text before JSON.
    cli.cmd_search(Namespace(
        library=str(root), query="铁路", doc=None, docs=None, all=False, near=None,
        tag=None, type=None, year="1930-1940", confirmed_only=False,
        limit=20, offset=0, full=False, interactive=False, json=True, explain=False,
        title=None, author=None, publisher=None, pub_place=None, pub_year=None,
        archive=None, identifier=None, isbn=None, pub_year_unknown=False,
        item_time_from=None, item_time_to=None, conditions_json=None,
        custom_filter=None, match_unit="page", text_source="adopted", sort=None, desc=False,
    ))
    searched = json.loads(capsys.readouterr().out)
    assert "total" in searched and "rows" in searched

    # 4. cmd_search --doc --limit 1 --json must return real total (2), not page length (1).
    cli.cmd_search(Namespace(
        library=str(root), query="铁路", doc=doc_id, docs=None, all=False, near=None,
        tag=None, type=None, year=None, confirmed_only=False,
        limit=1, offset=0, full=False, interactive=False, json=True, explain=False,
        title=None, author=None, publisher=None, pub_place=None, pub_year=None,
        archive=None, identifier=None, isbn=None, pub_year_unknown=False,
        item_time_from=None, item_time_to=None, conditions_json=None,
        custom_filter=None, match_unit="page", text_source="adopted", sort=None, desc=False,
    ))
    paged = json.loads(capsys.readouterr().out)
    assert paged["total"] == 2 and len(paged["rows"]) == 1

    # 5. cmd_search --explain --json emits pure JSON.
    cli.cmd_search(Namespace(
        library=str(root), query="铁路", doc=None, docs=None, all=False, near=None,
        tag=None, type=None, year=None, confirmed_only=False,
        limit=20, offset=0, full=False, interactive=False, json=True, explain=True,
        title=None, author="张编者", publisher=None, pub_place=None, pub_year=None,
        archive=None, identifier=None, isbn=None, pub_year_unknown=False,
        item_time_from=None, item_time_to=None, conditions_json=None,
        custom_filter=None, match_unit="page", text_source="adopted", sort=None, desc=False,
    ))
    exp = json.loads(capsys.readouterr().out)
    assert exp["explain"] is True and exp["matched_count"] == 1

    # 6. cmd_cite --bib --json returns numeric count (not "全部") and single-doc --page includes location_uri.
    cli.cmd_cite(Namespace(library=str(root), doc_id=None, page=None, style="gb", bib=True, out=str(tmp_path / "all.bib"), list_fields=False, json=True))
    bib_out = json.loads(capsys.readouterr().out)
    assert type(bib_out["count"]) is int and bib_out["count"] == 1

    cli.cmd_cite(Namespace(library=str(root), doc_id=doc_id, page=1, style="gb", bib=False, out=None, list_fields=False, json=True))
    cit_out = json.loads(capsys.readouterr().out)
    assert cit_out["location_uri"].startswith("shiliao:loc/")


def test_delete_preview_and_confirm_safety_gate(tmp_path):
    root = tmp_path / "del-lib"
    doc_id, _ = _seed_library(root)
    prev = delete.preview_delete(root, doc_id)
    assert prev["keep_files"] is True and prev["pages"] == 3  # 2 adopted + 1 unadopted edition page
    res = delete.confirm_delete(root, doc_id, prev["token"])
    assert res["deleted"] is True and res["keep_files"] is True
    assert Path(res["recovery_database"]).is_file()
    assert (root / "storage" / "originals" / "sample.txt").is_file()
    with pytest.raises(ValueError, match="不存在或已使用"):
        delete.confirm_delete(root, doc_id, prev["token"])


def test_mcp_stdio_all_readonly_tools_and_guards(tmp_path):
    root = tmp_path / "mcp-lib"
    doc_id, _ = _seed_library(root)

    # Also build a legacy schema-16 library to verify schema_upgrade_required.
    old_root = tmp_path / "legacy16"
    old_root.mkdir()
    scripts = tmp_path / "s16"
    scripts.mkdir()
    for p in MIGRATIONS_DIR.glob("*.sql"):
        if int(p.name[:3]) <= 16:
            shutil.copy2(p, scripts / p.name)
    with closing(connect(old_root / LIB_DB_NAME)) as c:
        run_migrations(c, scripts)

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "library_inspect", "arguments": {"library_id": "synth"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "list_documents", "arguments": {"library_id": "synth", "itemTimeFrom": "1936-03-01", "itemTimeTo": "1936-03-31"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_document", "arguments": {"library_id": "synth", "doc_id": doc_id}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "fulltext_search", "arguments": {"library_id": "synth", "query": "铁路", "matchUnit": "paragraph"}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "get_document_hits", "arguments": {"library_id": "synth", "doc_id": doc_id, "query": "借款章程"}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "vector_search", "arguments": {"library_id": "synth", "query": "铁路", "scope": []}}},
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "vector_search", "arguments": {"library_id": "synth", "query": "铁路"}}},
        {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "read_page", "arguments": {"library_id": "synth", "doc_id": doc_id, "page_no": 1}}},
        {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "cite_source", "arguments": {"library_id": "synth", "doc_id": doc_id, "page_no": 1, "quote": "借款章程与利息"}}},
        {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "cite_source", "arguments": {"library_id": "synth", "doc_id": doc_id, "page_no": 1, "quote": "不存在的编造引文"}}},
        {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "library_inspect", "arguments": {"library_id": "old16"}}},
    ]
    env = os.environ.copy()
    env["SK_RUNTIME_DIR"] = str(tmp_path / "rt")
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "src.mcp_server", "--library", f"synth={root}", "--library", f"old16={old_root}"],
        input="\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n",
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        cwd=str(Path(__file__).resolve().parent.parent),
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    # Every stdout line MUST be valid JSON-RPC (no jieba/opencc noise).
    replies = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines() if line.strip()}
    from src.version import __version__
    assert replies[1]["result"]["serverInfo"]["version"] == __version__
    assert len(replies[2]["result"]["tools"]) == 10
    insp = replies[3]["result"]["structuredContent"]
    assert insp["remoteEnabled"] is False and insp["counts"]["pages"] == 2
    assert str(root) not in proc.stdout  # never leak host paths

    listed = replies[4]["result"]["structuredContent"]
    assert listed["total"] == 1
    doc_info = replies[5]["result"]["structuredContent"]
    assert doc_info["itemTime"]["startIso"] == "1936-03-18"
    assert replies[6]["result"]["structuredContent"]["total"] == 1
    assert replies[7]["result"]["structuredContent"]["totalUnits"] >= 1
    # Empty scope short-circuits even when offline.
    assert replies[8]["result"]["structuredContent"]["egress"]["sent"] is False
    # Non-empty vector search rejected when offline.
    assert replies[9]["result"]["isError"] is True
    assert replies[9]["result"]["structuredContent"]["error"]["code"] == "remote_disabled"
    # Read page & cite_source exact quote verification.
    pg = replies[10]["result"]["structuredContent"]
    assert pg["locationUri"].startswith("shiliao:loc/")
    assert "SECRET_UNADOPTED_TEXT_XYZ" not in pg["text"]
    cit_ok = replies[11]["result"]["structuredContent"]
    assert cit_ok["quoteCheck"]["status"] == "resolved"
    assert cit_ok["locationUri"].startswith("shiliao:loc/")
    cit_bad = replies[12]["result"]["structuredContent"]
    assert cit_bad["quoteCheck"]["status"] == "orphaned"
    # Legacy library refused without implicit upgrade.
    assert replies[13]["result"]["isError"] is True
    assert replies[13]["result"]["structuredContent"]["error"]["code"] == "schema_upgrade_required"


def test_sidecar_cli_dispatch_and_parity_commands(tmp_path):
    root = tmp_path / "cli-lib"
    _seed_library(root)
    env = os.environ.copy()
    env["SK_RUNTIME_DIR"] = str(tmp_path / "rt")
    env["PYTHONUTF8"] = "1"
    repo_root = str(Path(__file__).resolve().parent.parent)
    proc = subprocess.run(
        [sys.executable, "-m", "gui.electron_sidecar", "--cli", "library", str(root), "inspect", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=repo_root, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    info = json.loads(proc.stdout)
    assert info["schemaVersion"] == 19 and info["counts"]["pages"] == 2

    proc2 = subprocess.run(
        [sys.executable, "-m", "gui.electron_sidecar", "--cli", "vector", str(root), "status", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=repo_root, timeout=30,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert "state" in json.loads(proc2.stdout)


def test_stage3_remaining_parity_and_decoupling(tmp_path, capsys):
    import gui.catalogue_service as gui_cs
    import src.catalogue_service as src_cs
    assert gui_cs.metadata is src_cs.metadata
    vs_src = Path(__file__).resolve().parent.parent.joinpath("src", "vector_search.py").read_text(encoding="utf-8")
    assert "from gui.catalogue_service" not in vs_src

    root = tmp_path / "p-lib"
    doc_id, _ = _seed_library(root)

    # --allow-remote enforced on ai-search, meta --fetch, pagetime scan --llm
    with pytest.raises(SystemExit) as ei:
        cli.cmd_ai_search(Namespace(library=str(root), question="铁路", json=True, allow_remote=False))
    assert ei.value.code == 2
    assert "allow-remote" in json.loads(capsys.readouterr().out)["error"]

    with pytest.raises(SystemExit) as ei:
        cli.cmd_meta(Namespace(library=str(root), doc_id=doc_id, fetch="沪宁", json=True, allow_remote=False))
    assert ei.value.code == 2
    assert "allow-remote" in json.loads(capsys.readouterr().out)["error"]

    with pytest.raises(SystemExit) as ei:
        cli.cmd_pagetime(Namespace(library=str(root), action="scan", doc_id=doc_id, llm=True, json=True, allow_remote=False))
    assert ei.value.code == 2
    assert "allow-remote" in json.loads(capsys.readouterr().out)["error"]

    # pagelabel & tag --json
    cli.cmd_pagelabel(Namespace(library=str(root), action="list", doc_id=doc_id, page=None, label=None, file=None, volume=None, issue=None, json=True))
    pl = json.loads(capsys.readouterr().out)
    assert pl["doc_id"] == doc_id and pl["rows"] == []

    cli.cmd_tag(Namespace(library=str(root), action="add", doc_id=doc_id, docs=None, name="铁路史", json=True))
    assert json.loads(capsys.readouterr().out)["tag"] == "铁路史"
    cli.cmd_tag(Namespace(library=str(root), action="list", doc_id=doc_id, docs=None, name=None, json=True))
    assert json.loads(capsys.readouterr().out)["tags"] == ["铁路史"]

    # models service-save --json via CLI
    svc_file = tmp_path / "svc.json"
    svc_file.write_text(json.dumps({
        "schema_version": 3, "id": "cli-emb", "name": "CLI Emb",
        "type": "embedding", "provider": "custom", "protocol": "openai-compatible",
        "model": "synthetic-emb", "base_url": "https://synthetic.invalid/v1",
        "key_env": "SYNTHETIC_CLI_KEY",
    }, ensure_ascii=False), encoding="utf-8")
    env = os.environ.copy()
    env["SK_RUNTIME_DIR"] = str(tmp_path / "rt-models")
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "src.cli", "models", "service-save", str(svc_file), "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env,
        cwd=str(Path(__file__).resolve().parent.parent), timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["id"] == "cli-emb"
