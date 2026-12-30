"""Real SQLite regressions for search and bounded responses on mixed-version libraries."""
from __future__ import annotations

import base64
from contextlib import closing
import json
import sys

import jieba
import pytest

from gui import catalogue_query, search_analysis
from gui.desktop_service import DesktopService
from gui.reader_service import close_monitor
from gui.tasks import TaskManager
from src import cli, edition_scope, editions, fts, repo, search, textnorm
from src.db import LIB_DB_NAME, PERFORMANCE_INDEXES, connect, init_library


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "library"
    init_library(root)[0].close()
    return root


def add(conn, text, title="合成资料", place="南京"):
    did = repo.create_document(conn, title)
    repo.apply_meta(conn, did, {"pub_place": place}, "manual", commit=False)
    editions.new_manual(conn, did, "采用版", [{"text": text}])
    return did


def test_mixed_indexes_and_resumable_refresh_preserve_evidence(lib):
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        for title in ["中国人民银行总行", "中华人民共和国中央人民政府", "本館精印琴條"]:
            did = add(conn, title)
            # Pre-update OpenCC without the compatibility translation.
            old = textnorm._t2s.convert(title)
            seg = " ".join(w for w in jieba.cut_for_search(old) if w.strip())
            conn.execute("UPDATE pages SET ocr_text_norm=?,ocr_text_seg=? WHERE document_id=?", (old, seg, did))
        add(conn, "新稿：中国人民银行总行")
        for name in PERFORMANCE_INDEXES:
            conn.execute(f"DROP INDEX {name}")
        before = [tuple(r) for r in conn.execute("SELECT uuid,head_revision_id,ocr_text FROM pages ORDER BY id")]
    desktop = DesktopService(TaskManager())
    info = desktop.open(str(lib))
    assert info["mode"] == "ready" and any("索引" in w for w in info["warnings"])
    assert fts.index_status(lib)["legacy_pages"] == 3
    assert fts.index_status(lib)["missing_indexes"]
    assert search.search_total(lib, "中国人民银行") == 2
    assert search.search_total(lib, "中华人民共和国") == 1
    assert not fts.index_status(lib, optimize=True)["missing_indexes"]

    def interrupt(n):
        assert n == 1
        raise InterruptedError

    with pytest.raises(InterruptedError):
        fts.fts_rebuild(lib, batch_size=1, progress=interrupt)
    assert fts.index_status(lib)["legacy_pages"] == 2
    assert search.search_total(lib, "中国人民银行") == 2
    assert fts.fts_rebuild(lib) == 2
    assert fts.index_status(lib)["legacy_pages"] == 0 and fts.fts_check(lib)
    assert search.search_total(lib, "本馆") == search.search_total(lib, "精印") == 1
    with closing(connect(lib / LIB_DB_NAME)) as c:
        assert [tuple(r) for r in c.execute("SELECT uuid,head_revision_id,ocr_text FROM pages ORDER BY id")] == before


def test_fts_maintenance_never_creates_database_in_unrelated_directory(tmp_path):
    for action in (fts.fts_check, fts.fts_rebuild, lambda root: fts.index_status(root, optimize=True)):
        with pytest.raises(ValueError):
            action(tmp_path)
        assert not (tmp_path / LIB_DB_NAME).exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_positional_terms_do_not_see_appended_tokens(lib, legacy):
    distant = "上海海关税则。甲 乙 丙 丁 戊 己 庚 辛 壬 癸 铁路"
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        did = add(conn, distant)
        adjacent = add(conn, "铁路 关税")
        add(conn, "广州")
        if legacy:
            old_tail = " ".join(textnorm.primary_terms(distant) + ["关税"])
            conn.execute("UPDATE pages SET ocr_text_seg=? WHERE document_id=?", (old_tail, did))
    assert search.search_total(lib, "关税") == 2
    for q in ['"铁路 关税"', '铁路 NEAR/1 关税']:
        assert [r["doc_id"] for r in search.search(lib, q)] == [adjacent]
        assert search.search_total(lib, q + " OR 广州") == 2
        assert search.search_total(lib, q) == 1
        groups, total = search.search_grouped(lib, q)
        assert total == 1 and groups[0]["doc_id"] == adjacent
        with closing(connect(lib / LIB_DB_NAME)) as conn:
            edition_scope.read_scope(conn)
            assert catalogue_query.execute(conn, {"keyword": q})["ids"] == [adjacent]
            counts = search_analysis.batch_count_documents(conn, {"keyword": q}, [did, adjacent])
            assert counts[did][0] == 0 and counts[adjacent][0] > 0


def test_long_expressions_and_mixed_literal_prefixes(lib):
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        add(conn, "上海ABCDEF 铁路")
        add(conn, "上海 ABC")
        add(conn, "前期中ABCDE")
    assert search.search_total(lib, "上海abc") == 1
    assert search.search_total(lib, "中ABC") == 1
    for n in (40, 50, 200):
        q = " ".join(["铁路", *(f"上海银行{i}" for i in range(1, n))])
        assert search.search_total(lib, q) == 1
        with closing(connect(lib / LIB_DB_NAME)) as conn:
            edition_scope.read_scope(conn)
            assert catalogue_query.execute(conn, {"keyword": q})["total"] == 1


def test_global_cli_filters_modes_pagination_and_batch_order(lib, monkeypatch, capsys):
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        add(conn, "铁路", title="外地")
        add(conn, "铁路 铁路", title="本地", place="上海")
        add(conn, "银行", title="特刊", place="上海")

    def query(text, *options):
        monkeypatch.setattr(sys, "argv", ["sk", "search", str(lib), text, "--json", *options])
        cli.main()
        return json.loads(capsys.readouterr().out)

    extra = json.dumps([{"field": "title", "op": "eq", "junction": "OR", "value": "特刊"}])
    assert query("铁路", "--conditions-json", extra, "--pub-place", "上海", "--sort", "id")["ids"] == [2, 3]
    assert query("铁路 银行", "--all", "--sort", "id")["total"] == 0
    assert query("铁路 银行", "--near", "1", "--sort", "id")["total"] == 0
    result = query("铁路", "--sort", "occurrences", "--desc", "--limit", "1")
    assert result["ids"] == [2, 1] and [row["id"] for row in result["rows"]] == [2]
    assert set(result["hits"]) == {"2"} and result["statistics"]["totalOccurrences"] == 3


def test_dense_and_sparse_term_batches_and_cache_eviction(lib):
    words = ["甲乙" + "号" * 24 + str(i + 1000) for i in range(180)]
    query = {"keyword": "关税 " + " ".join(words[:18]), "conditions": [
        {"field": "fulltext", "op": "contains", "junction": "OR", "value": " ".join(words[i:i+18])}
        for i in range(18, len(words), 18)]}
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        for i in range(501):
            add(conn, "关税")
    desktop = DesktopService(TaskManager())
    desktop.open(str(lib))
    try:
        rows = desktop.catalogue(desktop.generation, query, limit=20)
        assert rows["total"] == 501
        result = desktop.reader_analysis(desktop.generation, {
            "query": query, "operation": "batch-summary", "epoch": rows["statistics"]["epoch"],
            "doc_ids": rows["ids"][:250],
        })
        assert len(result["counts"]) == 250
        assert all(v["count"] == 1 and len(v["terms"]) == 1 for v in result["counts"].values())
        assert len(json.dumps(result).encode()) < 100000
        dense = {str(i): {"terms": [{"text": word, "count": 1} for word in words]} for i in range(250)}
        vocab = search_analysis.pack_terms(dense)
        assert vocab["termTable"] == words
        assert all([vocab["termTable"][index] for index, _ in item["termRefs"]] == words for item in dense.values())
        cache = search_analysis.cache_for(desktop)
        for n in range(20):
            cache.put_batch("g", "e", str(n), {i: (180, tuple((t, 1) for t in words)) for i in range(500)})
        assert len(cache.batch_counts) <= 16 and cache.batch_bytes < 48 * 1024**2
        assert cache.detail_bytes <= 8 * 1024**2
    finally:
        desktop.cancel_reads(wait=True)
        close_monitor(desktop)


def test_large_pending_mask_uses_result_positions_and_visible_counts():
    from types import SimpleNamespace
    import threading

    host = SimpleNamespace(generation='g', _guard=threading.RLock())
    view = search_analysis.AnalysisView(host, "e", {"keyword": "关税"})
    ids = list(range(200000, 0, -1))
    docs = {i: {"id": i, "readerRevision": 1} for i in ids}
    view.cache.put_batch("g", "e", view.query_hash, {i: (2, (("关税", 2),)) for i in (1, 2, 200000)})
    state = view.status(ids, docs, page_ids=ids[:20])
    mask = base64.b64decode(state["pendingMask"])
    assert [k for i, k in enumerate(ids) if not mask[i // 8] & (1 << (i % 8))] == [200000, 2, 1]
    assert state["completedOccurrences"] == 6
    assert set(state["ready"]) == {"200000"}
    assert "pendingIds" not in state and len(json.dumps(state)) < 40000
