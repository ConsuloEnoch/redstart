"""Cross-page publication, filtering and query-space acceptance boundaries."""
from types import SimpleNamespace

import numpy as np
import pytest

from src import business_pipeline, chunk_index, processing
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.model_access import business, services
from src.model_access.contracts import ModelError
from src.ocr.mock import MockEngine


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("PADDLE_PDX_CACHE_HOME", str(tmp_path / "paddle-cache"))
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "embed-cache"))
    root = tmp_path / "library"
    conn, _ = init_library(root)
    conn.close()
    return root


class Raw:
    def __init__(self):
        self.documents = []
        self.queries = []

    def raw(self, texts, query=False):
        (self.queries if query else self.documents).extend(texts)
        return [[1, 2, 3] for _ in texts]

    def set_control(self, callback):
        self.control = callback

    def close(self):
        pass


def embedder(size=800, overlap=100):
    raw = Raw()
    service = {"id": "synthetic", "name": "Display only", "provider": "custom",
               "protocol": "openai-compatible", "model": "synthetic", "base_url": "https://synthetic.invalid/v1",
               "capabilities": {"max_input_tokens": 8192, "max_batch_size": 1}}
    recipe = {"dimension": 3, "text_chunking": {"mode": "custom", "size": size, "overlap": overlap}}
    return chunk_index.ChunkEmbedder(service, recipe, raw=raw), raw


def add_text(root, text):
    (root / "consume" / "synthetic.txt").write_text(text, encoding="utf-8")
    ingest(root, MockEngine())
    with connect(root / LIB_DB_NAME) as conn:
        return conn.execute("SELECT id FROM files").fetchone()[0]


def test_cross_page_year_filter_requires_every_span_and_excludes_unknown(library):
    add_text(library, "第一页有日期\f第二页也有日期")
    engine, raw = embedder()
    chunk_index.embed_missing(library, engine)
    with connect(library / LIB_DB_NAME) as conn:
        doc = conn.execute("SELECT id FROM documents").fetchone()[0]
        with conn:
            conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence) VALUES(?,1,1937,'confirmed')", (doc,))
    assert len(chunk_index.search(library, "日期", engine)) == 1
    raw.queries.clear()
    assert chunk_index.search(library, "日期", engine, year=(1937, 1937)) == []
    assert raw.queries == [] # No candidate means no unnecessary query API call.
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence) VALUES(?,2,1937,'pending')", (doc,))
    hits = chunk_index.search(library, "日期", engine, year=(1937, 1937))
    assert len(hits) == 1 and hits[0]["page_nos"] == [1, 2]
    assert chunk_index.search(library, "日期", engine, year=(1937, 1937), confirmed_only=True) == []
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            conn.execute("UPDATE page_times SET confidence='confirmed' WHERE scan_page_no=2")
    assert len(chunk_index.search(library, "日期", engine, year=(1937, 1937), confirmed_only=True)) == 1
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            conn.execute("UPDATE page_times SET year_int=1949 WHERE scan_page_no=2")
    assert chunk_index.search(library, "日期", engine, year=(1937, 1937)) == []


def test_partial_scope_replaces_intersections_without_disabling_the_whole_old_set(library):
    fid = add_text(library, "PageOneBody\fPageTwoBody\fPageThreeBody\fPageFourBody")
    engine, raw = embedder(size=18, overlap=2)
    chunk_index.embed_missing(library, engine)
    with connect(library / LIB_DB_NAME) as conn:
        old_set = conn.execute("SELECT id FROM text_chunk_sets").fetchone()[0]
        last_page = conn.execute("SELECT id FROM pages WHERE page_no=4").fetchone()[0]
        old_last = {row[0] for row in conn.execute("SELECT chunk_id FROM chunk_spans WHERE page_id=?", (last_page,))}
        assert old_last
    raw.documents.clear()
    chunk_index.embed_missing(library, engine, page_selection={fid: [1]})
    assert raw.documents and all("PageTwo" not in item and "PageThree" not in item for item in raw.documents)
    with connect(library / LIB_DB_NAME) as conn:
        states = {row[0]: row[1] for row in conn.execute("SELECT id,state FROM text_chunks WHERE set_id=?", (old_set,))}
        assert any(state == "superseded" for state in states.values())
        assert all(states[cid] == "active" for cid in old_last)
        stats = chunk_index.coverage(conn, engine.name)
        assert stats["page_coverage"][last_page] == 1
        assert stats["partial_pages"] >= 1 # A shared boundary vector cannot be split to preserve its other half.
    raw.documents.clear()
    chunk_index.embed_missing(library, engine, page_selection={fid: [1]})
    assert raw.documents == []


def test_deleting_one_page_invalidates_its_shared_vector_before_spans_cascade(library):
    add_text(library, "第一页正文\f第二页正文")
    engine, raw = embedder()
    chunk_index.embed_missing(library, engine)
    with connect(library / LIB_DB_NAME) as conn:
        shared = conn.execute("SELECT id FROM text_chunks").fetchone()[0]
        first = conn.execute("SELECT id FROM pages ORDER BY page_no").fetchone()[0]
        with conn:
            conn.execute("DELETE FROM pages WHERE id=?", (first,))
        assert conn.execute("SELECT state FROM text_chunks WHERE id=?", (shared,)).fetchone()[0] == "stale"
        assert conn.execute("SELECT COUNT(*) FROM chunk_spans WHERE chunk_id=?", (shared,)).fetchone()[0] == 1
        assert chunk_index.coverage(conn, engine.name)["vectorized_pages"] == 0
    raw.queries.clear()
    assert chunk_index.search(library, "正文", engine) == [] and raw.queries == []


def test_blank_failed_and_unselected_pages_are_hard_run_boundaries(library):
    fid = add_text(library, "FIRST\f \n \fTHIRD\fFAILED-NEVER-SEND\fFIFTH\fUNSELECTED-NEVER-SEND\fLAST")
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            conn.execute("UPDATE pages SET ocr_status='failed' WHERE page_no=4")
    engine, raw = embedder()
    chunk_index.embed_missing(library, engine, page_selection={fid: [1, 2, 3, 4, 5, 7]})
    assert raw.documents == ["FIRST", "THIRD", "FIFTH", "LAST"]
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute("SELECT MAX(n) FROM (SELECT COUNT(*) n FROM chunk_spans GROUP BY chunk_id)").fetchone()[0] == 1
        assert chunk_index.coverage(conn, engine.name)["skipped_empty"] == 1


def test_same_document_different_originals_are_never_joined_into_a_chunk(library):
    folder = library / "consume" / "same-document"
    folder.mkdir()
    (folder / "a.txt").write_text("FIRST ORIGINAL", encoding="utf-8")
    (folder / "b.txt").write_text("SECOND ORIGINAL", encoding="utf-8")
    ingest(library, MockEngine())
    engine, raw = embedder()
    chunk_index.embed_missing(library, engine)
    assert raw.documents == ["FIRST ORIGINAL", "SECOND ORIGINAL"]
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM text_chunk_sets").fetchone()[0] == 2


def test_unicode_offsets_are_original_codepoints_across_normalized_pages():
    pages = [{"id": 1, "ocr_text": " \n繁體𠮷與😀正文"}, {"id": 2, "ocr_text": "第二頁𠮷正文 \n"}]
    chunks = chunk_index.make_chunks(pages, size=12, overlap=3, max_tokens=128)
    originals = {row["id"]: row["ocr_text"] for row in pages}
    assert any(len(chunk["spans"]) > 1 for chunk in chunks)
    for chunk in chunks:
        for span in chunk["spans"]:
            assert chunk["text"][span["chunk_start"]:span["chunk_end"]] == originals[span["page_id"]][span["page_start"]:span["page_end"]]


def test_display_and_key_changes_preserve_space_but_semantic_inputs_change_it():
    engine, _ = embedder()
    recipe = engine.business["text_chunking"]
    display = engine.service | {"id": "same-backend-other-label", "name": "Renamed", "provider_label": "Brand",
                                "key_ref": "new-ref", "key_env": "NEW_ENV", "test": {"success": True},
                                "revision": "new-file-version", "timeout": 3, "retries": 2, "concurrency": 8}
    assert chunk_index.space_id(display, 3, recipe) == engine.name
    assert chunk_index.space_id(display | {"model": "different"}, 3, recipe) != engine.name
    assert chunk_index.space_id(display | {"base_url": "https://different.invalid/v1"}, 3, recipe) != engine.name
    assert chunk_index.space_id(display, 4, recipe) != engine.name
    assert chunk_index.space_id(display, 3, recipe | {"overlap": 0}) != engine.name


def test_current_index_uses_effective_qwen_caps_and_rejects_changed_service(library, monkeypatch):
    saved = services.save_service({"schema_version": 3, "id": "qwen", "name": "Qwen",
                                  "type": "embedding", "provider": "qwen", "model": "text-embedding-v4",
                                  "workspace_id": "synthetic", "region": "cn-beijing"})
    snapshot = business.resolve_ingestion_config({"parser": {"enabled": False}, "embedding": {
        "enabled": True, "model_id": saved["id"], "dimension": 1024}}, needs_parser=False)
    with connect(library / LIB_DB_NAME) as conn:
        business_pipeline.accept_job(conn, "ingest", snapshot)
    constructed = []
    def fake_engine(service, recipe):
        constructed.append(service)
        return SimpleNamespace(name=chunk_index.space_id(service, recipe["dimension"], recipe["text_chunking"]))
    monkeypatch.setattr(business_pipeline, "ChunkEmbedder", fake_engine)
    current = business_pipeline.current_embedder(library)
    assert current.name.startswith("space-v3:")
    assert constructed[-1]["capabilities"]["max_input_tokens"] == 8192
    monkeypatch.setattr(processing, "store_secret", lambda value: "new-reference")
    renamed = services.save_service(saved | {"name": "Display rename"}, "SYNTHETIC-KEY")
    assert business_pipeline.current_embedder(library).name == current.name
    services.save_service(renamed | {"model": "qwen3.7-text-embedding"})
    with pytest.raises(ModelError, match="旧索引"):
        business_pipeline.current_embedder(library)
    assert len(constructed) == 2 # No adapter/query was constructed for mismatched semantics.
