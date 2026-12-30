"""向量层测试（MockEmbedder，fastembed/onnxruntime 永不 import）。

覆盖：005 迁移、字符袋确定性、embed_missing 幂等与 truncated 计数（意见 #1）、
ocr-edit 失效、reocr 级联清空、semantic_search 排序与过滤、换 model 全量缺失。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest, reocr
from src.ocredit import edit_page_with_text
from src.ocr.base import PageResult
from src.ocr.mock import MockEngine
from src.vectors import (TRUNCATE_CHARS, MockEmbedder, embed_missing,
                         get_embedder, semantic_search, vector_stats)


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _drop(library: Path, rel: str, content: str | bytes) -> Path:
    p = library / "consume" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


def _seed(library: Path):
    """两份文本差异明显的史料：农业 vs 报纸新闻。"""
    class AgriEngine:
        name = "mock-agri"

        def ocr_image(self, path):
            from src.ocr.base import PageResult
            return PageResult(text="華北農業試驗場民國二十五年成立，培育小麥新品種，"
                                   "推廣農業改良技術於華北各省。", conf=0.99)

    class NewsEngine:
        name = "mock-news"

        def ocr_image(self, path):
            from src.ocr.base import PageResult
            return PageResult(text="申報今日刊載上海市面金融行情，股票債券漲跌互見，"
                                   "南京路商號雲集。", conf=0.99)

    _drop(library, "農業史料/頁1.jpg", b"img-1")
    ingest(library, AgriEngine())
    _drop(library, "申報新聞/頁1.jpg", b"img-n")
    ingest(library, NewsEngine())


def _count_vectors(library: Path, model: str = "mock-embed") -> int:
    conn = connect(library / LIB_DB_NAME)
    try:
        return conn.execute("SELECT COUNT(*) c FROM page_vectors WHERE model=?",
                            (model,)).fetchone()["c"]
    finally:
        conn.close()


# ---------- MockEmbedder 契约 ----------

def test_mock_embedder_deterministic_and_similar():
    e = MockEmbedder()
    v1 = e.embed_query("華北農業試驗場")
    v1b = e.embed_query("華北農業試驗場")
    v2 = e.embed_query("上海金融行情")
    assert v1.shape == (512,)
    assert abs(float((v1 * v1b).sum()) - 1.0) < 1e-5  # 确定性 + L2 归一
    assert float((v1 * v2).sum()) < 0.9  # 不同文本余弦低


def test_get_embedder_mock():
    assert isinstance(get_embedder(None, mock=True), MockEmbedder)


# ---------- embed_missing ----------

def test_embed_missing_and_idempotent(library):
    _seed(library)
    e = MockEmbedder()
    r1 = embed_missing(library, e, batch=2)
    assert r1["embedded"] == 2
    assert r1["model"] == "mock-embed"
    assert _count_vectors(library) == 2
    # 幂等：二跑无新增
    r2 = embed_missing(library, e)
    assert r2["embedded"] == 0
    assert _count_vectors(library) == 2


def test_embed_missing_truncated_count(library):
    """意见 #1：>400 字页 truncated 计数正确，text_len 记 400。"""
    _drop(library, "長文獻/頁1.jpg", b"img-1")
    ingest(library, MockEngine())  # MockEngine 文本 ~50 字，不截断
    # 用 ocr-edit 造一页 500 字文本
    conn = connect(library / LIB_DB_NAME)
    doc_id = conn.execute("SELECT id FROM documents LIMIT 1").fetchone()["id"]
    conn.close()
    long_text = "華北農業試驗場" * 100  # 700 字
    edit_page_with_text(library, doc_id, 1, long_text)
    r = embed_missing(library, MockEmbedder())
    assert r["truncated"] == 1
    conn = connect(library / LIB_DB_NAME)
    row = conn.execute("SELECT text_len FROM page_vectors LIMIT 1").fetchone()
    conn.close()
    assert row["text_len"] == TRUNCATE_CHARS


def test_embed_missing_skips_empty_pages(library):
    """ocr-edit 清空文本 → norm 为空 → 该页跳过不嵌入。"""
    _drop(library, "史料甲/頁1.jpg", b"img-1")
    _drop(library, "史料甲/頁2.jpg", b"img-2")
    ingest(library, MockEngine())
    edit_page_with_text(library, 1, 1, "")  # 清空第 1 页
    r = embed_missing(library, MockEmbedder())
    assert r["embedded"] == 1  # 只嵌第 2 页
    # 空页无向量行
    conn = connect(library / LIB_DB_NAME)
    n = conn.execute(
        "SELECT COUNT(*) c FROM page_vectors v JOIN pages p ON p.id=v.page_id "
        "WHERE p.ocr_text_norm=''").fetchone()["c"]
    conn.close()
    assert n == 0


def test_embed_missing_doc_ids_scope(library):
    _seed(library)
    r = embed_missing(library, MockEmbedder(), doc_ids=[1])
    assert r["embedded"] == 1
    assert _count_vectors(library) == 1


# ---------- 失效链路 ----------

def test_ocr_edit_invalidates_vector(library):
    _drop(library, "史料乙/頁1.jpg", b"img-1")
    ingest(library, MockEngine())
    embed_missing(library, MockEmbedder())
    assert _count_vectors(library) == 1
    edit_page_with_text(library, 1, 1, "修改后的文本")
    assert _count_vectors(library) == 0  # 向量已删，待重算
    # 重跑 embed 自动补
    embed_missing(library, MockEmbedder())
    assert _count_vectors(library) == 1


def test_reocr_cascades_vector_delete(library):
    _drop(library, "史料丙/頁1.jpg", b"img-1")
    _drop(library, "史料丙/頁2.jpg", b"img-2")
    ingest(library, MockEngine())
    embed_missing(library, MockEmbedder())
    assert _count_vectors(library) == 2
    reocr(library, MockEngine())  # 删 pages 重建 → 向量级联清空
    assert _count_vectors(library) == 0


def test_reocr_failure_preserves_old_text_and_vector(library):
    class AlwaysFail:
        name = "always-fail"

        def ocr_image(self, image_path: str) -> PageResult:
            raise RuntimeError("boom")

    _drop(library, "保留舊文/頁1.jpg", b"img")
    ingest(library, MockEngine())
    embed_missing(library, MockEmbedder())
    conn = connect(library / LIB_DB_NAME)
    before = conn.execute(
        "SELECT id, ocr_text, ocr_status FROM pages LIMIT 1").fetchone()
    conn.close()

    result = reocr(library, AlwaysFail())
    conn = connect(library / LIB_DB_NAME)
    after = conn.execute(
        "SELECT ocr_text, ocr_status FROM pages WHERE id=?", (before["id"],)
    ).fetchone()
    attempt = conn.execute(
        "SELECT status, error FROM page_ocr_attempts WHERE page_id=? ORDER BY id DESC LIMIT 1",
        (before["id"],)).fetchone()
    conn.close()
    assert result["failed_pages"] == 1
    assert after["ocr_text"] == before["ocr_text"]
    assert after["ocr_status"] == "done"
    assert _count_vectors(library) == 1
    assert attempt["status"] == "failed" and "boom" in attempt["error"]


def test_model_isolation(library):
    """换模型名 → LEFT JOIN 按 model 过滤 → 视为全量缺失。"""
    _seed(library)
    embed_missing(library, MockEmbedder())
    assert _count_vectors(library, "mock-embed") == 2

    class OtherEmbedder(MockEmbedder):
        name = "other-model"

    r = embed_missing(library, OtherEmbedder())
    assert r["embedded"] == 2  # 新 model 全量缺失
    assert _count_vectors(library, "mock-embed") == 2  # 旧 model 保留
    assert _count_vectors(library, "other-model") == 2


# ---------- semantic_search ----------

def test_semantic_search_ranks_relevant_first(library):
    _seed(library)
    embed_missing(library, MockEmbedder())
    hits = semantic_search(library, "農業試驗場小麥", embedder=MockEmbedder(), top_k=2)
    assert len(hits) == 2
    # 字符袋：与农业页字符重叠大 → 第一
    assert "農業" in hits[0]["ocr_text"]
    assert hits[0]["score"] >= hits[1]["score"]  # 降序
    assert set(hits[0]) >= {"page_id", "doc_id", "title", "page_no",
                            "ocr_text", "score"}


def test_semantic_search_doc_ids_filter(library):
    _seed(library)
    embed_missing(library, MockEmbedder())
    hits = semantic_search(library, "農業", embedder=MockEmbedder(),
                           top_k=5, doc_ids=[2])
    assert len(hits) == 1
    assert hits[0]["doc_id"] == 2


def test_semantic_search_empty_library(library):
    assert semantic_search(library, "任意", embedder=MockEmbedder()) == []


def test_semantic_search_traditional_query_hits_normalized(library):
    """繁体查询归一后嵌入——与归一库文本对齐（繁体问题可查）。"""
    _seed(library)
    embed_missing(library, MockEmbedder())
    hits = semantic_search(library, "農業試驗場", embedder=MockEmbedder(), top_k=1)
    assert hits and "農業" in hits[0]["ocr_text"]


# ---------- vector_stats ----------

def test_vector_stats(library):
    _seed(library)
    assert vector_stats(library)["vectorized_pages"] == 0
    embed_missing(library, MockEmbedder())
    s = vector_stats(library)
    assert s["done_pages"] == 2
    assert s["vectorized_pages"] == 2
    assert s["model"] == "mock-embed"
    assert s["dim"] == 512
