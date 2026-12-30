"""结构与正文的事务、来源映射、校对失效和安全重解析。"""
import json
from pathlib import Path

import pymupdf
import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src import repo
from src.ingest import ingest, reocr
from src.ocr.base import PageResult
from src.ocredit import edit_page_with_text
from src.search import search


class StructuredEngine:
    name = "structured-test"

    def ocr_image(self, path):
        return PageResult("原始識別正文檔號 ZX77", .9, [
            {"type": "text", "text": "原始識別正文檔號 ZX77",
             "bbox": [0.1, 0.2, 0.8, 0.3]},
        ])


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "library"
    conn, _ = init_library(root)
    conn.close()
    (root / "consume" / "文獻_001.jpg").write_bytes(b"synthetic")
    ingest(root, StructuredEngine())
    return root


def stored(root, page=1):
    with connect(root / LIB_DB_NAME) as conn:
        return repo.get_page_parse_result(conn, page)


def test_structure_matches_page_source_and_corrected_text_invalidates(library):
    initial = stored(library)
    assert not initial["stale"]
    assert initial["result"]["blocks"][0]["bbox"] == [0.1, 0.2, 0.8, 0.3]
    assert initial["result"]["source"]["page_no"] == 1
    assert initial["result"]["source"]["file_id"] > 0
    edit_page_with_text(library, 1, 1, "校對後新增檔號 RX88")
    after = stored(library)
    assert after["stale"]
    assert after["result"] == initial["result"]
    assert search(library, "RX88")
    assert not search(library, "ZX77")


def test_noop_text_keeps_structure_and_protects_the_confirmed_page(library):
    before = stored(library)
    edit_page_with_text(library, 1, 1, "原始識別正文檔號 ZX77")
    assert not stored(library)["stale"]
    assert reocr(library, StructuredEngine(), doc_id=1)["processed"] == 0
    assert stored(library) == before
    with connect(library / LIB_DB_NAME) as conn:
        assert repo.get_page(conn, 1, 1)["review_status"] == "corrected"


def test_success_without_blocks_replaces_unconfirmed_structure(library):
    assert stored(library)["result"]["blocks"]

    class TextEngine:
        name = "text-result"
        def ocr_image(self, path):
            return PageResult("新正文", None)

    reocr(library, TextEngine(), doc_id=1)
    result = stored(library)
    assert not result["stale"]
    assert result["result"]["blocks"] == []
    assert result["result"]["text"] == "新正文"


def test_failed_reocr_preserves_previous_text_and_structure(library):
    before = stored(library)

    class FailingEngine:
        name = "failed-test"
        def ocr_image(self, path):
            raise ValueError("synthetic parse failure")

    result = reocr(library, FailingEngine(), doc_id=1)
    assert result["failed_pages"] == 1
    assert stored(library) == before
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute("SELECT ocr_text,ocr_status FROM pages").fetchone()[0] == "原始識別正文檔號 ZX77"


def test_invalid_structure_does_not_update_existing_text(library):
    with connect(library / LIB_DB_NAME) as conn:
        with pytest.raises(ValueError):
            repo.fill_page(conn, 1, text="不能提交", norm="不能提交", seg="不能 提交",
                           engine="bad", conf=None,
                           parse_result=PageResult("不能提交", None, [{"bbox": [float("nan")]}]))
        assert conn.execute("SELECT ocr_text FROM pages WHERE id=1").fetchone()[0] == "原始識別正文檔號 ZX77"


def test_error_result_never_replaces_successful_page(library):
    with connect(library / LIB_DB_NAME) as conn:
        with pytest.raises(ValueError, match="未成功完成"):
            repo.fill_page(conn, 1, text="", norm="", seg="", engine="bad", conf=None,
                           parse_result=PageResult("", status="error", error="synthetic failure"))
        assert conn.execute("SELECT ocr_text FROM pages WHERE id=1").fetchone()[0] == "原始識別正文檔號 ZX77"


def test_parallel_pdf_keeps_source_page_separate_from_document_page(tmp_path):
    root = tmp_path / "pdf-library"
    conn, _ = init_library(root)
    conn.close()
    folder = root / "consume" / "同一文獻"
    folder.mkdir()
    for name in ("a.pdf", "b.pdf"):
        doc = pymupdf.open()
        doc.new_page()
        doc.new_page()
        doc.save(folder / name)
        doc.close()
    ingest(root, StructuredEngine(), engines=[StructuredEngine(), StructuredEngine()])
    with connect(root / LIB_DB_NAME) as conn:
        rows = conn.execute("SELECT result_json FROM page_parse_results ORDER BY page_id").fetchall()
        sources = [json.loads(row[0])["source"] for row in rows]
        assert [source["document_page_no"] for source in sources] == [1, 2, 3, 4]
        assert [source["page_no"] for source in sources] == [1, 2, 1, 2]
        assert sources[0]["file_id"] != sources[2]["file_id"]
        with conn:
            conn.execute("DELETE FROM documents")
        assert conn.execute("SELECT COUNT(*) FROM page_parse_results").fetchone()[0] == 0


def test_parallel_error_status_isolated_without_losing_success(tmp_path):
    root = tmp_path / 'parallel-library'
    conn, _ = init_library(root)
    conn.close()
    folder = root / 'consume' / '同一文献'
    folder.mkdir()
    (folder / 'a.jpg').write_bytes(b'synthetic')
    (folder / 'b.jpg').write_bytes(b'synthetic-other')

    class MixedEngine:
        name = 'mixed-result'
        def ocr_image(self, path):
            if Path(path).read_bytes() == b'synthetic':
                return PageResult('', status='error', error='synthetic failure')
            return PageResult('成功页正文')

    result = ingest(root, MixedEngine(), engines=[MixedEngine(), MixedEngine()])
    assert result['failed_pages'] == 1
    with connect(root / LIB_DB_NAME) as conn:
        rows = conn.execute('SELECT ocr_status,ocr_text FROM pages ORDER BY page_no').fetchall()
        assert [row[0] for row in rows] == ['failed', 'done']
        assert rows[1][1] == '成功页正文'
        assert conn.execute('SELECT COUNT(*) FROM page_parse_results').fetchone()[0] == 1
