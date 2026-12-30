"""Bounded Agent replies and literal archive lookup over isolated synthetic data."""
from contextlib import closing
import json

import pytest

from src import catalogue_fields, editions, item_time, repo
from src.db import init_library
from src.mcp_server import ShiliaoMcpServer
from src.service_errors import ServiceError


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "library"
    with closing(init_library(root)[0]) as conn, conn:
        field = catalogue_fields.save_definition(conn, {"name": "目录", "kind": "text"})
        for index in range(1, 44):
            code = {1: "A-001", 2: "A-001", 3: "a-001", 4: "A-0010", 5: "A-1"}.get(index, f"B-{index:03}")
            meta = {"title": "同题档案", "identifier": code, "doc_type": "档案", "pub_year": str(1900 + index)}
            did = catalogue_fields.create_entry(conn, f"synthetic-{index}", meta, {field: str(index)})["id"]
            item_time.set_item_time(conn, did, str(1800 + index))
            if index == 2:
                repo.add_tag(conn, did, "选中")
            if index <= 42:
                pages = [{"text": "铁路筹款办法"}]
                if index == 1:
                    pages.append({"text": "铁路建设经费"})
                editions.new_manual(conn, did, "原稿", pages)
    return ShiliaoMcpServer({"demo": root})


def _invoke(server, method, **params):
    frame = server.handle_message({"jsonrpc": "2.0", "id": 42, "method": "tools/call",
                                   "params": {"name": method, "arguments": {"library_id": "demo", **params}}})
    message = frame["result"]
    assert not message["isError"], message
    assert json.loads(message["content"][0]["text"]) == message["structuredContent"]
    return message["structuredContent"]


@pytest.mark.parametrize("method,filters,total,hits", [
    ("list_documents", {}, 43, 0),
    ("fulltext_search", {"query": "铁路"}, 42, 43),
    ("fulltext_search", {"query": "铁路", "matchUnit": "paragraph"}, 42, 43),
])
def test_compact_pages_reproduce_default_order_without_global_lists(server, method, filters, total, hits):
    defaults = dict(sort="id", descending=True, **filters)
    full = _invoke(server, method, **defaults)
    assert _invoke(server, method, compact=False, **defaults) == full
    assert len(full["ids"]) == total and "publication" in full and "next_offset" not in full
    seen = []
    for offset in (0, 20, 40, 60):
        page = _invoke(server, method, compact=True, offset=offset, **defaults)
        assert set(page) == {"libraryId", "rows", "total", "ids", "identifiers", "offset", "limit",
                             "more", "next_offset", "totalHits", "hits"}
        assert page["offset"] == offset and page["limit"] == 20
        assert page["total"] == total and page["totalHits"] == hits
        assert page["more"] == (offset + 20 < total)
        assert page["next_offset"] == (offset + 20 if page["more"] else None)
        assert page["ids"] == full["ids"][offset:offset + 20] == [r["id"] for r in page["rows"]]
        assert page["identifiers"] == [r["identifier"] for r in page["rows"]]
        assert all(r["uuid"] and "customValues" not in r for r in page["rows"])
        assert set(page["hits"]) <= {str(i) for i in page["ids"]}
        if hits:
            assert len(page["hits"]) == len(page["ids"])
            for key, hit in page["hits"].items():
                assert set(hit) == {"count", "bestPage", "snippet"}
                assert hit["count"] == (2 if key == "1" else 1)
                assert hit["bestPage"] and "铁路" in hit["snippet"]
        seen.extend(page["ids"])
    assert seen == full["ids"]


def test_identifier_literal_intersection_and_metadata_only(server):
    def ids(code="A-001", **params):
        return _invoke(server, "list_documents", identifier=code, **params)["ids"]
    assert ids() == [1, 2]
    assert ids("A-1", compact=True) == [5]
    assert ids("a-001") == [3]
    assert ids("B-043") == [43]
    assert ids(scope=[3, 2, 4]) == [2]
    assert ids(tag="选中", pubFrom="1902", itemTimeTo="1802") == [2]
    assert ids(scope=[1], tag="选中") == []
    assert ids("not-found", compact=True) == ids(scope=[]) == ids(scope=[43]) == []
    assert ids(docType="报纸") == ids(itemTimeFrom="1803") == []
    field_id = _invoke(server, "library_inspect")["customFields"][0]["id"]
    assert ids(customConditions=[{"fieldId": field_id, "op": "eq", "value": "1"}]) == [1]
    assert ids(customConditions=[{"fieldId": field_id, "op": "eq", "value": "3"}]) == []


def test_mcp_schema_and_strict_option_types(server):
    tools = {item["name"]: item["inputSchema"]["properties"] for item in server.tool_definitions()}
    assert len(tools) == 10 and tools["list_documents"]["identifier"]["type"] == "string"
    for method in ("list_documents", "fulltext_search"):
        assert tools[method]["compact"]["type"] == "boolean"
        for value in (1, 0, "true", None, [], {}):
            with pytest.raises(ServiceError) as exc:
                server.call_tool(method, dict(library_id="demo", query="铁路", compact=value))
            assert exc.value.code == "invalid_input"
    for value in ("", " ", "\x00", 1, True, ["A-001"], None, "X" * 2001):
        with pytest.raises(ServiceError) as exc:
            server.call_tool("list_documents", dict(library_id="demo", identifier=value))
        assert exc.value.code == "invalid_input"
