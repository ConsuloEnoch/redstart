"""End-to-end MCP reads of synthetic newspapers, including a persistent plugin."""
from contextlib import closing
import json
import subprocess
import sys
import threading
import time

import pytest

from src import catalogue_fields, codex_plugin, editions, mcp_catalogue, mcp_server
from src.db import LIB_DB_NAME, connect, init_library
from src.maintenance_gate import access
from src.plugin_server import PluginServer
from src.publication_dates import import_publication_dates
from src.service_errors import ServiceError


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "papers"
    with closing(init_library(root)[0]) as db, db:
        for i, (year, title, date) in enumerate([
            ("1912", "晨报 第10期", "1912-02-29"),
            ("1912", "晨报 第2期", "1912-02-19"),
            ("1912", "晨报 第12期", ""),
            ("1913", "晨报 第1期", ""),
            ("1912", "晨报 增刊", ""),
        ], 1):
            doc = catalogue_fields.create_entry(db, f"newspaper-{i}", {
                "title": title, "doc_type": "报纸", "pub_year": year, "date_display": date,
                "identifier": f"A-{i:03}",
            }, {})["id"]
            pages = [{"text": "本日禮拜一 報紙\n\n看著 新聞"}]
            if i == 1:
                pages.extend([{"text": "茶館 禮拜一"}, {"text": "  \t\n"}])
            editions.new_manual(db, doc, "正文", pages)
            editions.new_manual(db, doc, "未采用", [{"text": "隐秘"}])
    path = tmp_path / "dates.csv"
    path.write_text("doc_id,pub_date,issue_no\n3,1912-03-03,13\n", encoding="utf8")
    plan = import_publication_dates(root, path)
    import_publication_dates(root, path, expect_plan=plan["plan_hash"])
    return mcp_server.ShiliaoMcpServer({"papers": root})


def call(server, method="list_documents", **kwargs):
    return server.call_tool(method, {"library_id": "papers", **kwargs})


def test_known_adjacent_issues_ignore_insertion_order_and_gaps(server):
    order = call(server, sort="issue_no")
    assert order["ids"] == [2, 1, 3, 4, 5]
    assert [r["issue_no"] for r in order["rows"]] == [2, 10, 13, 1, None]
    assert call(server, sort="issue_no", descending=True)["ids"] == [4, 3, 1, 2, 5]
    adjacent = call(server, around_doc_id=1, compact=True)
    assert adjacent["ids"] == [2, 1, 3] and adjacent["total"] == 3 and not adjacent["more"]
    assert adjacent["rows"][1]["issue_source"] == "title"
    assert adjacent["rows"][2]["issue_source"] == "issue_no"
    assert call(server, around_doc_id=3, scope=[3, 4, 5])["ids"] == [3, 4]
    assert call(server, around_doc_id=3, sort="pub_date")["ids"] == [1, 3]
    assert call(server, sort="pub_date", descending=True)["ids"] == [3, 1, 2, 4, 5]
    assert call(server, sort="issue_no", offset=5)["rows"] == []
    assert call(server, sort="pub_date", scope=[])["ids"] == []
    with pytest.raises(ServiceError, match="缺少"):
        call(server, around_doc_id=5)
    with pytest.raises(ServiceError, match="缺少"):
        call(server, around_doc_id=3, scope=[1, 2])


def test_exact_dates_intersect_other_filters_and_preserve_evidence(server):
    bounds = dict(pubDateFrom="1912-02-29", pubDateTo="1912-03-03")
    assert call(server, **bounds, identifier="A-003")["ids"] == [3]
    assert call(server, **bounds, scope=[1, 2])["ids"] == [1]
    assert call(server, **bounds, pubFrom="1913")["ids"] == []
    for unit in ("page", "paragraph"):
        page = call(server, "fulltext_search", query="礼拜", sort="pub_date", descending=True,
                    scriptVariants=True, matchUnit=unit, **bounds)
        assert page["ids"] == [3, 1] and page["totalHits"] == 3
        assert [r["id"] for r in page["rows"]] == page["ids"]
        assert [r["pub_date_source"] for r in page["rows"]] == ["pub_date", "date_display"]
        assert page["hits"]["1"]["pages"] == [1, 2]
        assert "禮拜" in page["hits"]["1"]["snippet"]
    doc = call(server, "get_document", doc_id=3)
    assert doc["pub_date"] == "1912-03-03" and doc["issue_no"] == 13
    assert doc["dateDisplay"] == "" and doc["pubYear"] == "1912" and doc["itemTime"] is None
    assert call(server, "get_document", doc_id=4)["pub_date"] is None
    for args in (dict(pubDateFrom="1912-02-30"), dict(pubDateTo="1912"), dict(pubDateFrom=None),
                 dict(pubDateFrom="1912-03-02", pubDateTo="1912-03-01"), dict(around_doc_id=True)):
        with pytest.raises(ServiceError) as error:
            call(server, **args)
        assert error.value.code == "invalid_input"


def test_issue_ties_unknown_years_and_bound_volumes(server):
    with closing(connect(server.libraries["papers"] / LIB_DB_NAME)) as db, db:
        issues = [("晨报 第1期", "1913", "1914-01-01"), ("晨报 第2期", "", ""),
                  ("晨报 第1期", "", ""), ("晨报 晚版 第10期", "1912", "")]
        for index, (title, year, display) in enumerate(issues):
            catalogue_fields.create_entry(db, f"extra-news-{index}",
                                          dict(title=title, pub_year=year, date_display=display), {})
    assert call(server, around_doc_id=6)["ids"] == [4, 6]
    assert call(server, around_doc_id=7)["ids"] == [8, 7]
    for doc_id in (1, 2, 3):
        with pytest.raises(ServiceError) as error:
            call(server, around_doc_id=doc_id)
        assert error.value.code == "ambiguous_issue"
    assert call(server, around_doc_id=1, scope=[1, 2, 3])["ids"] == [2, 1, 3]


def test_empty_text_counts_keep_page_addresses_and_adopted_edition(server):
    for row in (call(server, "get_document", doc_id=1), call(server, compact=True)["rows"][0]):
        assert row["pages"] == row["ocrDone"] == 3
        assert row["textPages"] == 2 and row["emptyTextPages"] == 1
    assert call(server, "read_page", doc_id=1, page_no=3)["emptyText"]
    assert not call(server, "read_page", doc_id=1, page_no=1, offset=500)["emptyText"]


def test_query_guards_and_variant_hits(server, monkeypatch):
    text = "fulltext_search"
    hits = "get_document_hits"
    schema = {t["name"]: t["inputSchema"]["properties"] for t in server.tool_definitions()}
    for name in (text, hits):
        assert schema[name]["matchUnit"]["default"] == "page"
        assert schema[name]["timeout_ms"]["default"] == 15_000
        assert schema[name]["scriptVariants"]["default"] is False
        for option in (dict(limit=-1), dict(limit=101), dict(offset=True), dict(timeout_ms=60_001),
                       dict(timeout_ms=True), dict(timeout_ms=0), dict(scriptVariants="true")):
            with pytest.raises(ServiceError) as exc:
                call(server, name, query="礼拜", doc_id=1, **option)
            assert exc.value.code == "invalid_input"
    assert not call(server, text, query="纸")["total"]
    assert call(server, text, query="纸", scriptVariants=True)["total"] == 5
    units = call(server, hits, doc_id=1, query="纸", scriptVariants=True, limit=1)
    assert units["units"][0]["range"] == {"start": 7, "end": 8}
    assert call(server, text, query="礼拜 AND 看着", scriptVariants=True)["total"] == 5
    monkeypatch.setattr(mcp_catalogue, "MAX_PARAGRAPH_CANDIDATES", 2)
    with pytest.raises(ServiceError) as exc:
        call(server, text, query="礼拜", matchUnit="paragraph")
    assert exc.value.code == "search_limit_exceeded"
    assert call(server, text, query="礼拜", pubFrom="1913", matchUnit="paragraph")["ids"] == [4]
    assert call(server, text, query="礼拜 AND 看着", scope=[1], scriptVariants=True, matchUnit="paragraph")["ids"] == []
    assert call(server, text, query="看著", keywordOp="prefix", scope=[1], matchUnit="paragraph")["ids"] == [1]
    assert call(server, text, query="看著 新聞", keywordOp="eq", scope=[1], matchUnit="paragraph")["ids"] == [1]


def test_large_results_are_bounded_with_complete_counts_and_paging(server):
    with closing(connect(server.libraries["papers"] / LIB_DB_NAME)) as db, db:
        for index in range(6, 104):
            did = catalogue_fields.create_entry(db, f"synthetic-{index}", {
                "title": f"晨报 第{index}期", "pub_year": "1914",
            }, {})["id"]
            editions.new_manual(db, did, "原文", [{"text": "禮拜一"}] * (102 if index == 103 else 1))
    page = call(server, "fulltext_search", query="礼拜", sort="issue_no")
    assert page["autoCompact"] and page["total"] == 103 and page["totalHits"] == 205
    assert len(page["ids"]) == 20 and page["next_offset"] == 20
    assert page["ids"][:4] == [2, 1, 3, 4]
    last = call(server, "fulltext_search", query="礼拜", sort="issue_no", offset=100)
    assert last["ids"] == [102, 103, 5] and not last["more"]
    assert last["hits"]["103"]["count"] == 102 and "pages" not in last["hits"]["103"]
    hits = call(server, "get_document_hits", query="礼拜", doc_id=103, offset=99, limit=2)
    assert hits["totalUnits"] == hits["summary"]["paragraphs"] == hits["summary"]["totalPages"] == 102
    assert hits["summary"]["pagesTruncated"] and len(hits["summary"]["pages"]) == 100
    assert [u["pageNo"] for u in hits["units"]] == [100, 101]
    assert call(server, "get_document_hits", query="礼拜", doc_id=1, offset=2, limit=1)["units"] == []


def test_plugin_checks_bound_uuid_in_actual_search_snapshot(server, tmp_path):
    config = tmp_path / "config.json"
    root = server.libraries["papers"]
    codex_plugin.main(["configure", "--config", str(config), "--library", f"papers={root}"])
    plugin = PluginServer(config)
    root.rename(tmp_path / "original")
    init_library(root)[0].close()
    for tool in ("fulltext_search", "get_document_hits"):
        with pytest.raises(ServiceError) as exc:
            call(plugin, tool, query="礼拜", doc_id=1, expected_uuid="untrusted")
        assert exc.value.code == "configuration_changed"


def test_sql_deadline_and_manual_cancellation_stay_distinct(server, monkeypatch):
    original = mcp_server.execute_catalogue
    def slow_query(db, *args, **kwargs):
        db.execute("""WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<1000000000)
                      SELECT sum(x) FROM n""").fetchone()

    monkeypatch.setattr(mcp_server, "execute_catalogue", slow_query)
    before = time.monotonic()
    with pytest.raises(ServiceError) as timeout:
        call(server, "fulltext_search", query="礼拜", timeout_ms=50)
    assert time.monotonic() - before < 3 and timeout.value.code == "search_timeout"
    event = threading.Event()
    event.set()
    with pytest.raises(ServiceError) as cancelled:
        server.call_tool("fulltext_search", {"library_id": "papers", "query": "礼拜"}, cancel_event=event)
    assert cancelled.value.code == "cancelled"
    monkeypatch.setattr(mcp_server, "execute_catalogue", original)
    assert call(server, "fulltext_search", query="礼拜")["total"] == 5


def test_persistent_plugin_timeout_then_recovery(server, tmp_path):
    config = tmp_path / "config.json"
    codex_plugin.main(["configure", "--config", str(config), "--library", f"papers={server.libraries['papers']}"])
    with subprocess.Popen([sys.executable, "-m", "src.codex_plugin", "serve", "--config", str(config)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf8") as proc:
        timer = threading.Timer(30, proc.kill)
        timer.start()
        try:
            def rpc(rid, method="fulltext_search", **args):
                frame = {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                         "params": {"name": method, "arguments": {"library_id": "papers", **args}}}
                proc.stdin.write(json.dumps(frame) + "\n")
                proc.stdin.flush()
                response = json.loads(proc.stdout.readline())
                assert response["id"] == rid and str(tmp_path) not in str(response)
                return response["result"]["structuredContent"]

            assert rpc(1, query="礼拜", timeout_ms=1)["error"]["code"] == "search_timeout"
            assert rpc(2, query="纸", scriptVariants=True, pubDateFrom="1912-02-29")["total"] == 2
            assert rpc(3, "get_document_hits", doc_id=1, query="礼拜")["totalUnits"] == 2
            assert rpc(4, "list_documents", around_doc_id=1)["ids"] == [2, 1, 3]
            with access(server.libraries["papers"], exclusive=True):
                before = time.monotonic()
                assert rpc(5, query="礼拜", timeout_ms=100)["error"]["code"] == "search_timeout"
                assert time.monotonic() - before < 3
            assert rpc(6, query="礼拜")["totalHits"] == 6
            proc.stdin.close()
            assert proc.wait(timeout=10) == 0
        finally:
            timer.cancel()
            timer.join()
