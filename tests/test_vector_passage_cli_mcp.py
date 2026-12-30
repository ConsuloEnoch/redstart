"""Offline contracts for passage ranking in the CLI and read-only MCP server."""
from __future__ import annotations

from contextlib import closing
import json
import socket
import sys

import pytest

from src import chunk_index, cli, location_uri, vector_search
from src.db import LIB_DB_NAME, connect
from src.mcp_server import ShiliaoMcpServer
from src.service_errors import ServiceError
from test_vector_search import DeterministicRaw, _add_doc, _bind, env


@pytest.fixture
def issue(env, monkeypatch):
    lib, service, business = env
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("offline only"))
    # Several overlapping windows per group and more than 10 groups per issue.
    business = {**business, "text_chunking": {"mode": "custom", "size": 40, "overlap": 37}}
    raw = DeterministicRaw(16, mapping={"铁路": [1.0] + [0.0] * 15})
    engine = chunk_index.ChunkEmbedder(service, business, raw=raw)
    _bind(lib, service, business)
    text = "".join(f"铁路{i:02d}；" for i in range(50))
    doc_id = _add_doc(lib, "合成报第一期", [text], page_labels={1: "第2版"})
    _add_doc(lib, "合成报第二期", [text])
    chunk_index.embed_missing(lib, engine)
    monkeypatch.setattr(vector_search, "_build_interactive_embedder", lambda *_: engine)
    return lib, doc_id, raw


def _cli(monkeypatch, capsys, lib, *options):
    monkeypatch.setattr(sys, "argv", ["sk", "vector", str(lib), "search", "--json", "--query", "铁路", *options])
    cli.main()
    return json.loads(capsys.readouterr().out)


def test_passage_cli_and_mcp_same_prefix_and_folded_locations(issue, monkeypatch, capsys):
    lib, doc_id, raw = issue
    result = _cli(monkeypatch, capsys, lib, "--allow-remote", "--docs", str(doc_id),
                  "--top-k", "10", "--rank-by", "passage")
    assert result["rankBy"] == "passage" and result["matchedDocsTotal"] == 1
    assert {row["docId"] for row in result["rows"]} == {doc_id}
    assert len({row["hitId"] for row in result["rows"]}) == len(result["rows"]) == 10
    assert set(result["passageGroups"]) == {row["groupId"] for row in result["rows"]}

    server = ShiliaoMcpServer({"papers": lib}, allow_remote=True)
    search = {"library_id": "papers", "query": "铁路", "rank_by": "passage", "scope": [doc_id]}
    reply = server.call_tool("vector_search", search | {"top_k": 10})
    assert reply["rankBy"] == "passage" and reply["matchedDocsTotal"] == 1
    assert reply["rows"] == result["rows"] and "passageGroups" not in reply
    assert reply["egress"]["sent"] is True
    row = reply["rows"][0]
    members = result["passageGroups"][row["groupId"]]
    assert row["passageCount"] == len(members) + 1 >= 3
    assert row["bestPassage"]["chunkId"] not in {p["chunkId"] for p in members}
    args = {"library_id": "papers", "query_id": reply["queryId"], "group_id": row["groupId"], "limit": 1}
    first = server.call_tool("vector_passages", args)
    second = server.call_tool("vector_passages", args | {"offset": 1})
    assert first["docId"] == doc_id and first["groupId"] == row["groupId"]
    assert first["hasMore"] and first["total"] == len(members)
    assert first["passages"] + second["passages"] == members[:2]
    assert server.call_tool("vector_passages", args) == first
    for passage in [row["bestPassage"], *members]:
        span = passage["spans"][0]
        loc = location_uri.parse_location_uri(span["locationUri"])
        assert loc["docId"] == doc_id and loc["bookPageLabel"] == "第2版"
        assert loc["textVersion"] == span["textVersion"] and loc["ranges"] == span["ranges"]
    assert raw.query_calls == ["铁路", "铁路"]
    # Group 11 is real, but is not a target of the first top-10 session.
    wider = server.call_tool("vector_search", search | {"top_k": 20})
    assert wider["rows"][:10] == reply["rows"]
    eleventh = args | {"group_id": wider["rows"][10]["groupId"]}
    with pytest.raises(ServiceError) as outside:
        server.call_tool("vector_passages", eleventh)
    assert outside.value.code == "not_found"
    valid = server.call_tool("vector_passages", eleventh | {"query_id": wider["queryId"]})
    assert valid["groupId"] == eleventh["group_id"] and len(raw.query_calls) == 3


def test_group_members_bound_to_session_and_library(issue):
    lib, doc_id, raw = issue
    server = ShiliaoMcpServer({"papers": lib, "alias": lib}, allow_remote=True)
    search = {"library_id": "papers", "query": "铁路", "scope": [doc_id]}
    doc = server.call_tool("vector_search", search)
    assert doc["rankBy"] == "document" and len(doc["rows"]) == 1
    result = server.call_tool("vector_search", search | {"rank_by": "passage"})
    args = {"library_id": "papers", "query_id": result["queryId"]}
    target = args | {"group_id": result["rows"][0]["groupId"]}
    for invalid in (args, args | {"doc_id": doc_id}, target | {"doc_id": doc_id},
                    target | {"group_id": ""}, target | {"limit": 21}, target | {"offset": -1},
                    target | {"query_id": doc["queryId"]}):
        with pytest.raises(ServiceError) as bad:
            server.call_tool("vector_passages", invalid)
        assert bad.value.code == "invalid_input"
    with pytest.raises(ServiceError) as missing:
        server.call_tool("vector_passages", args | {"group_id": "unranked"})
    assert missing.value.code == "not_found"
    for mismatch in (target | {"library_id": "alias"}, target | {"query_id": "expired"}):
        with pytest.raises(ServiceError) as stale:
            server.call_tool("vector_passages", mismatch)
        assert stale.value.code == "session_stale"
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_text='修订后的正文' WHERE document_id=?", (doc_id,))
    with pytest.raises(ServiceError) as stale:
        server.call_tool("vector_passages", target)
    assert stale.value.code == "session_stale" and len(raw.query_calls) == 2


def test_passage_validation_and_empty_scope_do_not_encode(issue, monkeypatch, capsys):
    lib, _, raw = issue
    server = ShiliaoMcpServer({"papers": lib})
    tools = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    schemas = {t["name"]: t["inputSchema"] for t in tools}
    assert schemas["vector_search"]["properties"]["rank_by"]["default"] == "document"
    assert {"required": ["group_id"]} in schemas["vector_passages"]["oneOf"]
    search = {"library_id": "papers", "query": "铁路", "rank_by": "passage"}
    empty = server.call_tool("vector_search", search | {"scope": []})
    assert empty["rankBy"] == "passage" and empty["rows"] == [] and not empty["egress"]["sent"]
    with pytest.raises(ServiceError) as offline:
        server.call_tool("vector_search", search)
    assert offline.value.code == "remote_disabled"
    online = ShiliaoMcpServer({"papers": lib}, allow_remote=True)
    bad = online.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                 "params": {"name": "vector_search", "arguments": search | {"rank_by": "other"}}})
    assert bad["result"]["structuredContent"]["error"]["code"] == "invalid_filter"
    with pytest.raises(SystemExit) as denied:
        _cli(monkeypatch, capsys, lib, "--rank-by", "passage")
    assert denied.value.code == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "remote_disabled"
    result = _cli(monkeypatch, capsys, lib, "--rank-by", "passage", "--title", "范围外")
    assert result["rankBy"] == "passage" and result["passageGroups"] == {} and not result["egress"]["sent"]
    assert raw.query_calls == []
