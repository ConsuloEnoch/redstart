"""Opt-in script variants across catalogue, paragraph and occurrence queries."""
from contextlib import closing

import pytest

from gui import catalogue_query, search_analysis
from src import edition_scope, editions, repo
from src.catalogue_service import validate
from src.db import init_library
from src.search_expression import QuerySyntaxError, compile_expression, expand_script_variants


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    with closing(init_library(tmp_path / "library")[0]) as db, db:
        yield db


def add(conn, *pages):
    did = repo.create_document(conn, "合成报刊")
    editions.new_manual(conn, did, "采用版", [{"text": text} for text in pages])
    return did


def search(conn, query):
    edition_scope.read_scope(conn)
    conn.execute("PRAGMA query_only=ON")
    return catalogue_query.execute(conn, query, analysis=search_analysis.SynchronousAnalysis(conn, query))


def test_normalized_forms_keep_source_offsets_and_count_once(conn):
    did = add(conn, "明朝禮拜一 重印 紙。", "明朝礼拜一 重印 纸。")
    query = {"keyword": "礼拜 OR 禮拜", "scriptVariants": True}
    assert search(conn, {"keyword": "礼拜"})["totalHits"] == 2
    assert search(conn, query)["totalHits"] == 2
    summary, units = search_analysis.analyze_document(conn, query, did)
    assert summary["terms"] == [{"text": "礼拜", "count": 2}]
    assert [unit["range"] for unit in units] == [{"start": 2, "end": 4}] * 2
    assert search_analysis.batch_count_documents(conn, query, [did])[did][0] == 2
    assert conn.execute("SELECT ocr_text FROM pages WHERE page_no=1").fetchone()[0] == "明朝禮拜一 重印 紙。"


def test_single_han_uses_indexed_compounds_but_not_in_positional_expressions(conn):
    did = add(conn, "報紙", "紙張", "纸 甲", "無關")
    editions.new_manual(conn, did, "非采用版", [{"text": "紙"}])
    assert search(conn, {"keyword": "纸"})["hits"][str(did)]["pages"] == [3]
    for form in ("纸", "紙"):
        query = {"keyword": form, "scriptVariants": True}
        assert search(conn, query)["hits"][str(did)]["pages"] == [1, 2, 3]
        summary, units = search_analysis.analyze_document(conn, query, did)
        assert summary["count"] == 3 and units[0]["range"] == {"start": 1, "end": 2}
    for keyword in ('"纸"', "纸 NEAR/1 甲"):
        result = search(conn, {"keyword": keyword, "scriptVariants": True})
        assert result["hits"][str(did)]["pages"] == [3]
    # Unchanged characters should not silently turn into broad prefix searches.
    assert compile_expression(expand_script_variants("火 OR 禁")) == compile_expression("火 OR 禁")


def test_regional_forms_are_symmetric_and_repeating_alternatives_does_not_add_counts(conn):
    did = add(conn, "衛生", "卫生", "衞生", "衞生 卫生 衛生")
    for keyword in ("卫生", "衛生", "衞生", "卫生 OR 衞生 OR 衛生"):
        query = {"keyword": keyword, "scriptVariants": True}
        assert search(conn, query)["hits"][str(did)]["pages"] == [1, 2, 3, 4]
        summary, _ = search_analysis.analyze_document(conn, query, did)
        assert summary["count"] == 6
        assert search_analysis.batch_count_documents(conn, query, [did])[did][0] == 6


@pytest.mark.parametrize("unit", ["page", "paragraph"])
def test_variants_preserve_phrases_proximity_and_boolean_scope(conn, unit):
    did = add(conn, "看著 甲", "看着 甲", "看著 乙 甲", "看著\n\n乙", "乙")
    assert search(conn, {"keyword": '"看着 甲"'})["totalHits"] == 1
    base = {"scriptVariants": True, "matchUnit": unit}
    for keyword in ('"看着 甲"', '"看著 甲"'):
        hit = search(conn, base | {"keyword": keyword})["hits"][str(did)]
        assert hit["pages"] == [1, 2]
    for keyword in ("看着 NEAR/1 甲", "(看著 OR 丙) AND 甲"):
        assert search(conn, base | {"keyword": keyword})["hits"][str(did)]["pages"] == [1, 2, 3]
    expected = [3] if unit == "paragraph" else [3, 4]
    assert search(conn, base | {"keyword": "看着 AND 乙"})["hits"][str(did)]["pages"] == expected


def test_negated_conditions_exclude_whole_document_and_leave_input_unchanged(conn):
    add(conn, "甲", "看著")
    add(conn, "甲", "看着")
    keep = add(conn, "甲")
    condition = {"field": "fulltext", "op": "not", "value": "看着"}
    query = {"keyword": "甲", "conditions": [condition], "scriptVariants": True}
    assert search(conn, query)["ids"] == [keep]
    assert condition["value"] == "看着"
    condition.update(op="contains", junction="NOT")
    assert search(conn, query)["ids"] == [keep]


def test_mixed_script_highlight_and_literal_guard(conn):
    did = add(conn, "abc衞生", "ABC衛生", "abc 等 衞生")
    query = {"keyword": "ABC卫生", "scriptVariants": True}
    hit = search(conn, query)["hits"][str(did)]
    assert hit["pages"] == [1, 2]
    assert [s["text"] for s in hit["segments"] if s["hit"]] in (["abc衞生"], ["ABC衛生"])
    assert search_analysis.batch_count_documents(conn, query, [did])[did][0] == 2


def test_expansion_preserves_validation_and_near_budget():
    with pytest.raises(ValueError, match="布尔"):
        validate({"keyword": "新闻", "scriptVariants": "false"}, None, 0, 20, "id")
    for keyword in ("甲 AND", "NOT 紙", " NEAR ".join(["看着"] * 7)):
        with pytest.raises(QuerySyntaxError):
            validate({"keyword": keyword, "scriptVariants": True}, None, 0, 20, "id")
