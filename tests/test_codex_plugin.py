"""Cross-boundary tests. No desktop profile, external model or global Codex install."""
import json
import os
import subprocess

import pytest

from src import codex_plugin as plugin
from src.db import init_library
from src.mcp_server import ShiliaoMcpServer
from src.plugin_server import PluginServer, SCHEMAS, PERMISSION
from src.service_errors import ServiceError


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "isolated"))
    monkeypatch.setenv("PYTHONUTF8", "1")
    root = tmp_path / "合成 库"
    init_library(root)[0].close()
    source = tmp_path / "资料来源"
    source.mkdir()
    (source / "报纸.txt").write_text("铁路筹款。铁路借款与利息。", encoding="utf-8")
    return root, source, tmp_path / "settings.json"


def configure(paths, grants="edit,import,backup,export,delete,tasks"):
    root, inbox, config = paths
    opts = ["configure", "--config", str(config), "--library", f"work={root}",
            "--library", f"read={root}", "--default", "work"]
    if grants:
        opts.extend(["--grant", "work=" + grants])
        if "import" in grants.split(","):
            opts.extend(["--inbox", f"work={inbox}"])
    plugin.main(opts)
    return PluginServer(config)


def apply(server, preview, **extra):
    params = {k: preview[k] for k in ("action", "library_id", "token")}
    return server.call_tool("confirm_change", {**params, "confirm": True, **extra})["result"]


def test_local_marketplace_launch_and_empty_config(paths, tmp_path):
    root, inbox, config = paths
    output = tmp_path / "插件 市场"
    plugin.main(["build", "--config", str(config), "--output", str(output)])
    catalogue = json.loads((output / ".agents/plugins/marketplace.json").read_text("utf8"))
    path = output / catalogue["plugins"][0]["source"]["path"]
    meta = json.loads((path / ".codex-plugin/plugin.json").read_text("utf8"))
    assert meta["name"] + "@" + catalogue["name"] == plugin.PLUGIN_ID
    assert (path / meta["interface"]["logo"]).is_file()
    assert len(list((path / meta["skills"]).glob("*/SKILL.md"))) == 5
    server = json.loads((path / meta["mcpServers"]).read_text("utf8"))["mcpServers"]["redstart"]
    assert str(root) not in str(server) and not config.exists()
    assert server["env"]["SK_RUNTIME_DIR"] == os.environ["SK_RUNTIME_DIR"]
    def probe():
        requests = [
            {"id": 1, "method": "initialize", "params": {}},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": "list_libraries"}},
        ]
        lines = "".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests)
        p = subprocess.run([server["command"], *server["args"]], cwd=server["cwd"],
                           env={**os.environ, **server["env"]}, input=lines,
                           capture_output=True, encoding="utf-8", timeout=30, check=True)
        assert tmp_path.name not in p.stdout
        replies = {r["id"]: r["result"] for r in map(json.loads, p.stdout.splitlines())}
        return {t["name"] for t in replies[2]["tools"]}, replies[3]["structuredContent"]
    names, state = probe()
    assert names == {"list_libraries"} and state["libraries"] == []
    configure(paths, grants="")
    names, state = probe()
    assert "fulltext_search" in names and "confirm_change" not in names
    assert state["default"] == "work" and all(not row["grants"] for row in state["libraries"])


def test_permissions_token_scope_revocation_and_no_arbitrary_cli(paths):
    root, _, config = paths
    server = configure(paths)
    assert set(PERMISSION) == set(SCHEMAS)
    assert len(ShiliaoMcpServer({"work": root}).tool_definitions()) == 10
    with pytest.raises(ServiceError):
        server.call_tool("run_cli", {"library_id": "work", "args": ["delete"]})
    with pytest.raises(ServiceError) as denied:
        server.call_tool("preview_create_entry", dict(library_id="read", metadata={"title": "未授权"}))
    assert denied.value.code == "permission_denied"
    preview = server.call_tool("preview_create_entry", dict(library_id="work", metadata={"title": "建目"}))
    for changes in ({"confirm": 1}, {"library_id": "read"}, {"action": "delete_document"},
                    {"metadata": {}}, {"allow_remote": True}):
        with pytest.raises(ServiceError):
            apply(server, preview, **changes)
    assert server.call_tool("library_inspect", {"library_id": "work"})["counts"]["documents"] == 0
    with pytest.raises(ServiceError):
        apply(PluginServer(config), preview)
    assert apply(server, preview)["id"] == 1
    with pytest.raises(ServiceError) as replay:
        apply(server, preview)
    assert replay.value.code == "preview_stale"
    stale = server.call_tool("preview_delete_document", dict(library_id="work", doc_id=1))
    plugin.main(["configure", "--clear", "--config", str(config)])
    with pytest.raises(ServiceError) as change:
        apply(server, stale)
    assert change.value.code == "configuration_changed"
    assert server._tickets == {}


def test_expiry_identity_and_disabled_remote(paths, monkeypatch):
    root, _, config = paths
    server = configure(paths, "edit,remote")
    assert not server.call_tool("library_inspect", {"library_id": "read"})["remoteEnabled"]
    assert server.call_tool("library_inspect", {"library_id": "work"})["remoteEnabled"]
    with pytest.raises(ServiceError) as offline:
        server.call_tool("vector_search", dict(library_id="read", query="铁路"))
    assert offline.value.code == "remote_disabled"
    monkeypatch.setattr("src.plugin_server.TTL", 0)
    preview = server.call_tool("preview_create_entry", dict(library_id="work", metadata={"title": "过期"}))
    with pytest.raises(ServiceError) as stale:
        apply(server, preview)
    assert stale.value.code == "preview_stale"
    root.rename(root.with_name("original"))
    init_library(root)[0].close()
    with pytest.raises(ServiceError):
        server.call_tool("library_inspect", dict(library_id="work"))


def test_plan_changed_source_and_import_to_citation(paths):
    root, inbox, _ = paths
    server = configure(paths)
    lib = {"library_id": "work"}
    for raw in ("../settings.json", str(root), r"..\报纸.txt", "C:alternate", "./../ambiguous", "file:ads"):
        with pytest.raises(ServiceError):
            server.call_tool("preview_import_documents", dict(lib, source=raw))
    def plan():
        return server.call_tool("preview_import_documents", dict(lib, source="报纸.txt"))
    first = plan()
    assert first["preview"]["ready_count"] == 1 and first["preview"]["remote"] is False
    (inbox / "报纸.txt").write_text("铁路筹款。铁路借款章程与利息。", encoding="utf-8")
    with pytest.raises(ServiceError):
        apply(server, first)
    assert not server.call_tool("list_documents", lib)["total"]
    result = apply(server, plan())
    assert result["state"] == "done" and result["outcomes"] == {"done": 1}
    assert server.call_tool("job_status", lib)["rows"][0]["submission_id"] == result["submission_id"]
    assert server.call_tool("ocr_audit", lib)["scanned"] == 0
    assert server.call_tool("check_library", lib)["ok"]
    hits = server.call_tool("fulltext_search", dict(lib, query="铁路"))
    doc = hits["rows"][0]["id"]
    page = server.call_tool("read_page", dict(lib, doc_id=doc, page_no=1))
    for quote, status in (("借款章程", "resolved"), ("铁路", "needs_review"), ("编造引文", "orphaned")):
        check = server.call_tool("cite_source", dict(lib, doc_id=doc, page_no=1, quote=quote,
                                                    expected_text_version=page["textVersion"]))
        assert check["quoteCheck"]["status"] == status
    export = apply(server, server.call_tool("preview_export_catalogue", dict(lib, doc_ids=[doc])))
    assert export["count"] == 1 and "报纸" in (root / export["file"]).read_text("utf-8-sig")
    snap = apply(server, server.call_tool("preview_backup", lib))
    assert snap["verified"] and snap["snapshot"] == server.call_tool("list_snapshots", lib)["snapshots"][0]["snapshot"]
    assert not plan()["requires_confirm"]


def test_config_fail_closed_and_reject_overlaps(paths):
    root, inbox, config = paths
    server = configure(paths)
    before = config.read_bytes()
    base = ["configure", "--library", f"work={root}", "--config", str(config)]
    for args in (["--grant", "work=all"], ["--grant", "work=rerank"], ["--grant", "work=import"],
                 ["--grant", "work=import", "--inbox", f"work={root}"], ["--grant", "unknown=edit"],
                 ["--library", f"work={root}"], ["--library", f"other={inbox / 'absent'}"]):
        with pytest.raises(SystemExit):
            plugin.main(base + args)
        assert config.read_bytes() == before
    assert server.call_tool("list_libraries", {})["default"] == "work"
    assert not (inbox / "absent").exists()
    other = inbox / "报纸.txt"
    previous = other.read_bytes()
    with pytest.raises(SystemExit):
        plugin.main(["configure", "--clear", "--config", str(other)])
    assert other.read_bytes() == previous


def test_import_all_pages_before_confirmation_and_cancel_recheck(paths, monkeypatch):
    from src import plugin_operations
    from threading import Event
    root, inbox, _ = paths
    server = configure(paths)
    lib = {"library_id": "work"}
    for i in range(50):
        folder = inbox / str(i)
        folder.mkdir()
        (folder / "报纸.txt").write_text(f"合成内容{i}", encoding="utf8")
    plan = server.call_tool("preview_import_documents", dict(lib, source="."))
    first = plan["preview"]
    assert first["total"] == 51 and first["more"]
    with pytest.raises(ServiceError) as incomplete:
        apply(server, plan)
    assert incomplete.value.code == "preview_incomplete"
    last = server.call_tool("import_preview_next", dict(lib, token=plan["token"]))
    assert not last["more"]
    assert len({row["relative_files"][0] for row in first["units"] + last["units"]}) == 51
    stop = Event()
    source = plugin_operations._source
    def cancel_scan(*args):
        stop.set()
        return source(*args)
    monkeypatch.setattr(plugin_operations, "_source", cancel_scan)
    with pytest.raises(ServiceError) as cancelled:
        server.call_tool("confirm_change", dict(lib, action=plan["action"], token=plan["token"], confirm=True),
                         cancel_event=stop)
    assert cancelled.value.code == "cancelled"
    assert not server.call_tool("list_documents", lib)["total"]
