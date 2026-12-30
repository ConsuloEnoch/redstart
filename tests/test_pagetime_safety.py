"""Calendar precision and model gap filling with synthetic, versioned text only."""
from contextlib import closing
import json

import pytest

from src import editions, pagetime, repo
from src.db import LIB_DB_NAME, connect, init_library
from src.llm.mock import MockLLM


@pytest.fixture
def library(tmp_path):
    conn, _ = init_library(tmp_path)
    with closing(conn), conn:
        doc = repo.create_document(conn, "合成档案")
        editions.new_manual(conn, doc, "采用稿", [{"text": f"合成档案第 {n} 页。"} for n in range(1, 7)])
    return tmp_path, doc


def candidate(page, start="1948", **extra):
    return {"page_no": page, "date_start": start, **extra}


def reply(*items):
    return json.dumps({"pages": list(items)}, ensure_ascii=False)


def test_only_approved_pages_and_existing_text_are_sent(library):
    root, doc = library
    pagetime.set_time(root, doc, 1, 1922)
    pagetime.set_time(root, doc, 2, 1923, confidence="pending")
    model = MockLLM([reply(*(candidate(n) for n in (1, 2, 3, 4, 99, True, 4.0, "4")))])
    result = pagetime.llm_fill(root, doc, model, pages=[
        {"page_no": n, "ocr_text": "禁止外发的注入文本"} for n in [1, 2, 4, 4, 99, -1, False]
    ])
    sent = json.loads(model.calls[0]["messages"][1]["content"])
    assert sent == {"pages": [{"page_no": 4, "text": "合成档案第 4 页。"}]}
    assert result["filled"] == 1
    assert result["rejected"] == {"无效或非本批页码": 7}
    assert [(item["scan_page_no"], item["year_int"], item["confidence"])
            for item in pagetime.get_times(root, doc)] == [
                (1, 1922, "confirmed"), (2, 1923, "pending"), (4, 1948, "pending")]
    assert not pagetime.set_time(root, doc, 1, 1948, source="llm", confidence="pending")["set"]


def test_pages_from_another_batch_rejected_even_if_in_initial_scope(library, monkeypatch):
    root, doc = library
    monkeypatch.setattr(pagetime, "LLM_BATCH", 3)
    model = MockLLM([reply(candidate(4), candidate(2)), reply(candidate(1), candidate(6))])
    result = pagetime.llm_fill(root, doc, model)
    assert result["batches"] == 2
    assert result["filled"] == 2
    assert [x["scan_page_no"] for x in pagetime.get_times(root, doc)] == [2, 6]


@pytest.mark.parametrize("operation", ["human", "pending", "deleted", "renumbered", "edited", "edition", "revision"])
def test_recheck_after_remote_wait(library, operation):
    root, doc = library

    class Model:
        def chat(self, *args, **kwargs):
            if operation in ("human", "pending"):
                pagetime.set_time(root, doc, 1, 1931, "人工", confidence="pending")
                if operation == "human":
                    pagetime.confirm_time(root, doc, 1)
            else:
                with closing(connect(root / LIB_DB_NAME)) as conn, conn:
                    first = repo.get_page(conn, doc, 1)
                    if operation == "edition":
                        old = conn.execute("SELECT version_uuid FROM document_versions WHERE is_adopted=1").fetchone()[0]
                        other = editions.new_manual(conn, doc, "改稿", [{"text": first["ocr_text"]}])
                        row = conn.execute("SELECT * FROM document_versions WHERE id=?", (other,)).fetchone()
                        editions.adopt(conn, doc, row, old)
                    elif operation == "revision":
                        conn.execute("UPDATE pages SET head_revision_id='another' WHERE id=?", (first["id"],))
                    elif operation == "edited":
                        conn.execute("UPDATE pages SET ocr_text='已改写' WHERE id=?", (first["id"],))
                    elif operation == "renumbered":
                        conn.execute("UPDATE pages SET page_no=88 WHERE id=?", (first["id"],))
                    else:
                        conn.execute("DELETE FROM pages WHERE id=?", (first["id"],))
            return reply(candidate(1))

    result = pagetime.llm_fill(root, doc, Model(), pages=[{"page_no": 1}])
    assert result["filled"] == 0 and result["rejected"] == {"页面、版本或标注已改变": 1}
    if operation in ("human", "pending"):
        time = pagetime.lookup_time(root, doc, 1)
        assert time["year_int"] == 1931
        assert time["confidence"] == ("confirmed" if operation == "human" else "pending")
    else:
        assert pagetime.get_times(root, doc) == []


def test_changed_page_is_omitted_from_later_requests_and_corrective_request(library, monkeypatch):
    root, doc = library
    monkeypatch.setattr(pagetime, "LLM_BATCH", 3)

    class Model:
        calls = []

        def chat(self, messages, **kwargs):
            self.calls.append([x["page_no"] for x in json.loads(messages[1]["content"])["pages"]])
            if len(self.calls) == 1:
                pagetime.set_time(root, doc, 2, 1931)
                pagetime.set_time(root, doc, 4, 1933)
                return "invalid"
            return reply()

    model = Model()
    result = pagetime.llm_fill(root, doc, model)
    assert model.calls == [[1, 2, 3], [1, 3], [5, 6]]
    assert result["rejected"] == {"页面、版本或标注已改变": 2}


def test_duplicate_or_malformed_results_are_not_persisted(library):
    root, doc = library
    model = MockLLM([reply(None, candidate(1), candidate(1, "1949"),
                           candidate(2, "1947-02-29"), candidate(3, "1948-05", date_end="1948-04"),
                           candidate(4, date_end="2200"), candidate(5, "1948-02-29"),
                           candidate(6, "1948 <unsafe>"))])
    result = pagetime.llm_fill(root, doc, model)
    assert result["filled"] == 1
    assert result["rejected"] == {"无效或非本批页码": 1, "重复页码": 2, "日期或范围无效": 4}
    assert [r["scan_page_no"] for r in pagetime.get_times(root, doc)] == [5]


def test_calendar_display_preserves_original_labels_and_precision(tmp_path):
    import csv
    expected = [
        ("清光緒三年閏三月初三日", "1877", "lunar"),
        ("民國二十五年 三月 十八日", "1936", "unspecified"),
        ("宣统元年（公历）三月初三日", "1909", "unspecified"),
        ("民國元年陽曆三月十八日", "1912-03-18", "gregorian"),
        ("農曆1947年三月十八日", "1947", "lunar"),
        ("1947年三月十八日", "1947-03-18", "gregorian"),
        ("同治元年冬月初五", "1862", "lunar"),
    ]
    conn, _ = init_library(tmp_path)
    with closing(conn), conn:
        doc = repo.create_document(conn, "日期")
        editions.new_manual(conn, doc, "甲", [{"text": "档案，" + label + "。"} for label, _, _ in expected])
    result = pagetime.scan_times(tmp_path, doc)
    assert result["filled"] == len(expected)
    for records in (result["candidates"], pagetime.get_times(tmp_path, doc)):
        assert [(r["time_label"], r["date_start"], r["calendar"]) for r in records] == expected
    with open(pagetime.export_times_csv(tmp_path, doc), encoding="utf-8-sig") as f:
        assert [(r["time_label"], r["date_start"], r["calendar"]) for r in csv.DictReader(f)] == expected


def test_llm_cannot_promote_traditional_date_to_precise_gregorian_date(tmp_path):
    conn, _ = init_library(tmp_path)
    with closing(conn), conn:
        doc = repo.create_document(conn, "日期")
        editions.new_manual(conn, doc, "甲", [{"text": "来函。宣統三年三月十二日收。"}])
    model = MockLLM([reply(candidate(1, "1911-03-12", label="伪造的公历日期"))])
    assert pagetime.llm_fill(tmp_path, doc, model)["filled"] == 1
    record = pagetime.lookup_time(tmp_path, doc, 1)
    assert record["date_start"] == record["date_end"] == "1911"
    assert record["calendar"] == "unspecified" and record["time_label"] == "宣統三年三月十二日"
