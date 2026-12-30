"""Page identity, exact quotes, explicit confirmation and unchanged user corrections."""
from contextlib import closing
import json

import pytest

from src import catalogue_evidence as evidence, editions, repo
from src.db import LIB_DB_NAME, connect, init_library
from src.llm.mock import MockLLM


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    lib = tmp_path / "sample"
    conn, _ = init_library(lib)
    with closing(conn), conn:
        did = repo.create_document(conn, "编目测试")
        editions.new_manual(conn, did, "采用版", [
            {"text": "作者张三。出版社提示，上海出版。上海。1935年出版，1938年重印。次年补录。"},
            {"text": "另页提到李四。"},
        ])
    return lib


def test_wrong_confirmation_path_does_not_create_a_library(library, tmp_path):
    preview = evidence.preview(library, 1, [1])
    other = tmp_path / "wrong"
    with pytest.raises(ValueError):
        evidence.apply(other, 1, preview["token"], [1])
    assert not other.exists()
    assert len(evidence.apply(library, 1, preview["token"], [1])["annotations"]) == 1


def test_selected_page_no_egress_for_supplied_and_exact_metadata_scope(library):
    supplied = [
        dict(field="author", value="张三", role="作者", page=1, quote="作者张三"),
        dict(field="pub_place", value="上海", role="地名", page=1, quote="上海"),
        dict(field="pub_year", value="1938", role="重印", page=1, quote="1938年重印"),
        dict(field="author", value="李四", role="作者", page=2, quote="提到李四"),
        dict(field="time", value="次年", role="补录日", page=1, quote="次年补录", anchor="1938年"),
        dict(field="title", value="编目", role="书名", page=1, quote="作者张三"),
    ]
    result = evidence.preview(library, 1, [1], supplied=supplied)
    assert [r["seq"] for r in result["candidates"]] == [1, 5]
    assert [r["seq"] for r in result["rejected"]] == [2, 3, 4, 6]
    with pytest.raises(ValueError, match="编号"):
        evidence.apply(library, 1, result["token"], [1, 3])
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert not repo.get_document(conn, 1)["author"]
        assert not conn.execute("SELECT 1 FROM reader_annotations").fetchall()
    saved = evidence.apply(library, 1, result["token"], [1, 5])
    assert saved["updated"] == ["author"] and len(saved["annotations"]) == 2
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert repo.get_document(conn, 1)["author"] == "张三"
        assert not conn.execute("SELECT 1 FROM document_times").fetchall()
        assert not conn.execute("SELECT 1 FROM page_times").fetchall()
        assert conn.execute("SELECT COUNT(*) FROM reader_annotations").fetchone()[0] == 2
    with pytest.raises(ValueError, match="使用"):
        evidence.apply(library, 1, result["token"], [1])


def test_multiple_time_candidates_keep_separate_evidence_and_check_version(library):
    proposal = evidence.preview(library, 1, [1])
    assert {r["value"] for r in proposal["candidates"]} == {"1935年", "1938年"}
    assert all(r["precision"] == "year" for r in proposal["candidates"])
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_text='另一版' WHERE page_no=1")
    with pytest.raises(ValueError, match="变化"):
        evidence.apply(library, 1, proposal["token"], [1, 2])


def test_model_cannot_expand_scope_or_overwrite_manual_values(library):
    provider = MockLLM([json.dumps({"items": [
        dict(field="author", page=1, quote="作者张三。", role="作者", value="张三") ]})])
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        repo.apply_meta(conn, 1, {"author": "人工责任者"}, "manual")
    preview = evidence.preview(library, 1, [1], provider=provider)
    assert "李四" not in provider.calls[0]["messages"][1]["content"]
    assert preview["candidates"][0]["action"] == "conflict"
    with pytest.raises(ValueError, match="已有值"):
        evidence.apply(library, 1, preview["token"], [1])
