"""RAG 问答测试（MockLLM + MockEmbedder，零网络零模型）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.llm.mock import MockLLM
from src.ocr.base import PageResult
from src.rag import SYSTEM_PROMPT, ask, build_messages
from src.vectors import MockEmbedder, embed_missing


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _drop(library: Path, rel: str, content: bytes) -> Path:
    p = library / "consume" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


def _seed(library: Path):
    class AgriEngine:
        name = "mock-agri"

        def ocr_image(self, path):
            return PageResult(text="華北農業試驗場民國二十五年成立於天津，"
                                   "培育小麥新品種，推廣農業改良。", conf=0.99)

    _drop(library, "農業史料/頁1.jpg", b"img-1")
    _drop(library, "農業史料/頁2.jpg", b"img-2")
    ingest(library, AgriEngine())
    embed_missing(library, MockEmbedder())


# ---------- build_messages ----------

def test_build_messages_structure():
    hits = [{"ocr_text": "片段一" + "長" * 900},
            {"ocr_text": "片段二"}]
    cits = ["甲書. 1936, 第1页.", "乙書. 1937, 第2页."]
    msgs = build_messages("問題", hits, cits, max_chars=100)
    assert msgs[0]["role"] == "system"
    assert msgs[0]["content"] == SYSTEM_PROMPT
    user = msgs[1]["content"]
    assert "问题：問題" in user  # prompt 前缀为简体「问题：」
    assert "[1] 出处：甲書" in user
    assert "[2] 出处：乙書" in user
    assert "片段二" in user
    # 超长片段截断：保留前 100 字符（3 字前缀 + 97 个「長」）再加 …
    assert "長" * 97 in user
    assert "長" * 98 not in user
    assert "…" in user


def test_system_prompt_allows_inference():
    """意见 #7：允许归纳推理 + 防引入外部信息（不再用「不得编造」一刀切）。"""
    assert "归纳和推理" in SYSTEM_PROMPT
    assert "不得引入片段之外" in SYSTEM_PROMPT


def test_chunk_prompt_keeps_raw_tail_and_all_source_citations():
    text = "第一页原文" * 180 + "\n\n第二页末尾关键证据"
    result = build_messages("问题", [{"chunk_id": "cross-page", "ocr_text": text}],
                            ["甲书，第2页；甲书，第3页"], max_chars=800)
    assert text in result[1]["content"]
    assert "甲书，第2页；甲书，第3页" in result[1]["content"]


# ---------- ask 端到端 ----------

def test_ask_end_to_end(library):
    _seed(library)  # 语义召回需要已向量化的页
    m = MockLLM(["根据史料，华北农业试验场民国二十五年成立于天津 [1]。"])
    result = ask(library, m, "华北农业试验场何时成立？",
                 embedder=MockEmbedder(), top_k=2)
    assert "天津" in result["answer"]
    assert len(result["sources"]) == 2
    # sources 降序 + 结构完整
    scores = [s["score"] for s in result["sources"]]
    assert scores == sorted(scores, reverse=True)
    assert result["sources"][0]["seq"] == 1
    assert "第" in result["sources"][0]["citation"]  # 引用串含页码
    # 可追溯三字段（意见 #3）
    assert result["embed_model"] == "mock-embed"
    assert result["llm_model"] == "mock-llm"
    assert result["top_k"] == 2
    # LLM 收到的 user prompt 含出处标注
    user_msg = m.calls[0]["messages"][1]["content"]
    assert "[1] 出处：" in user_msg


def test_ask_zero_semantic_hits_skips_llm(library):
    """语义零命中（doc_ids 圈定到无向量的文献）→ 不调 LLM。"""
    m = MockLLM([])  # 无预录响应：若被调用会抛 LLMError
    result = ask(library, m, "任意问题", embedder=MockEmbedder(),
                 doc_ids=[999])
    assert result["sources"] == []
    assert "无命中" in result["answer"] or "过滤过严" in result["answer"]
    assert len(m.calls) == 0


def test_ask_empty_library_no_vectors(tmp_path):
    lib = tmp_path / "空库"
    conn, _ = init_library(lib)
    conn.close()
    m = MockLLM([])
    result = ask(lib, m, "问题", embedder=MockEmbedder())
    assert result["sources"] == []
    assert len(m.calls) == 0


def test_unrelated_and_oversized_answers_do_not_call_llm(library, monkeypatch):
    from src import vectors
    _seed(library)
    hits = [dict(doc_id=1, title="样本", page_no=1, ocr_text="证据", score=0.0)]
    monkeypatch.setattr(vectors, "semantic_search", lambda *a, **kw: hits)
    m = MockLLM([])
    for score, options in [(0, {}), (0.1, {"min_score": 0.3}), (1, {"max_context_chars": 4})]:
        hits[0]["score"] = score
        assert not ask(library, m, "合成问题", embedder=MockEmbedder(), **options)["sources"]
    assert not m.calls


@pytest.mark.parametrize("answer", ["伪造出处[99]", "无编号结论", "不完整[1][0]", "未闭合[1"])
def test_unverified_citation_is_not_published(library, answer):
    from src.llm.base import LLMError
    _seed(library)
    with pytest.raises(LLMError, match="出处"):
        ask(library, MockLLM([answer]), "农业试验场", embedder=MockEmbedder())


def test_opt_in_fusion_deduplicates_and_respects_scope(library):
    _seed(library)
    llm = MockLLM(["在天津[1]"])
    result = ask(library, llm, "农业试验场", embedder=MockEmbedder(), lexical_query="天津")
    assert len(result["sources"]) == 2 and result["sources"][0]["retrieval"] == "hybrid"
    assert result["prompt_chars"] == sum(len(m["content"]) for m in llm.calls[0]["messages"])
    assert result["sources"][0]["cited"] and not result["sources"][1]["cited"]
    assert not ask(library, llm, "农业试验场", embedder=MockEmbedder(),
                   lexical_query="天津", doc_ids=[999])["sources"]
    assert len(llm.calls) == 1
