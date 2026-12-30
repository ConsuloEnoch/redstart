"""RAG 问答：语义召回 top-k 页 → 组装 prompt（出处+片段）→ LLM 生成带 [n] 标注的回答。

prompt 边界（第 2 轮审阅意见 #7）：允许对史料归纳推理，但不得引入片段之外
的信息——放行"根据以上史料可概括为…"式的串联，保留防幻觉底线。
"""
from __future__ import annotations

import math
import re

from .llm.base import LLMError, LLMProvider
from .log import get_logger
from .vectors import Embedder

_log = get_logger()

SYSTEM_PROMPT = (
    "你是中国近现代史史料研究助手。仅依据下方史料片段回答，"
    "引用处用 [编号] 标注（如 [1][2]）。可以对史料内容进行归纳和推理，"
    "但不得引入片段之外的信息。片段确实不足以回答时，"
    "仅回答「现有史料未覆盖此问题」。每个编号独立用方括号标明，不使用范围或未提供的编号。用简体中文回答。"
)


def build_messages(question: str, hits: list[dict], citations: list[str],
                   *, max_chars: int = 800) -> list[dict]:
    """组装 chat messages：system 边界 + user（问题 + 逐条 [n] 出处/片段）。

    文本块保留原文；旧页级命中截 max_chars（超长加 …，全文可 sk show）。
    """
    parts = [f"问题：{question}", "", "史料片段："]
    for i, (hit, cit) in enumerate(zip(hits, citations), 1):
        frag = (hit.get("ocr_text") or "").strip()
        if not hit.get("chunk_id") and len(frag) > max_chars:
            frag = frag[:max_chars] + "…"
        parts.append(f"[{i}] 出处：{cit}")
        parts.append(frag)
        parts.append("")
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n".join(parts)}]


def _references(answer, count):
    if not isinstance(answer, str) or not answer.strip():
        raise LLMError("回答为空，无法核对出处。")
    normalized = answer.strip()
    if normalized.rstrip("。.!！") == "现有史料未覆盖此问题":
        return []
    groups = re.findall(r"\[([^\[\]]*)\]", normalized)
    if normalized.count("[") != len(groups) or normalized.count("]") != len(groups):
        raise LLMError("回答的出处标注不完整，请核对原页。")
    if not groups or any(not re.fullmatch(r"[1-9][0-9]{0,5}", part) or int(part) > count for part in groups):
        raise LLMError("回答缺少有效出处或引用了未提供的编号，已停止输出。")
    return sorted({int(part) for part in groups})


def _fuse(hits, pages, top_k):
    """RRF by source page. Attribute a lexical vote to the best matching passage once."""
    candidates = [dict(hit, retrieval="vector", fusion_score=1 / (60 + rank))
                  for rank, hit in enumerate(hits, 1)]
    first = {}
    for candidate in candidates:
        for number in candidate.get("page_nos") or [candidate["page_no"]]:
            first.setdefault((candidate["doc_id"], number), candidate)
    for rank, page in enumerate(pages, 1):
        key = page["doc_id"], page["page_no"]
        found = first.get(key)
        if found is not None:
            if found["retrieval"] == "vector":
                found.update(retrieval="hybrid", fusion_score=found["fusion_score"] + 1 / (60 + rank))
        elif (page["ocr_text"] or "").strip():
            candidates.append(dict(page, score=None, retrieval="fulltext", fusion_score=1 / (60 + rank)))
    return sorted(candidates, key=lambda hit: -hit["fusion_score"])[:top_k]


def ask(library, provider: LLMProvider, question: str, *,
        embedder: Embedder | None = None, top_k: int | None = None,
        tag: str | None = None, doc_type: str | None = None,
        doc_ids: list[int] | None = None,
        year: tuple[int, int] | None = None,
        confirmed_only: bool = False, min_score: float | None = None,
        max_context_chars: int | None = None, lexical_query: str | None = None) -> dict:
    """RAG 问答编排。

    返回 {question, answer, sources, embed_model, llm_model, top_k}——
    模型三字段随回答透出（学术可追溯性：--json 携带，CLI 渲染成一行）。
    语义零命中时不调 LLM，answer 为提示语、sources 为空。
    """
    from .cite import citation
    from .config import rag_settings
    from .vectors import get_embedder, semantic_search

    if embedder is None:
        embedder = get_embedder(library)
    cfg = rag_settings(library)
    top_k = cfg.get("top_k", 8) if top_k is None else top_k
    max_chars = cfg.get("max_chars_per_page", 800)
    floor = cfg.get("min_score", 0) if min_score is None else min_score
    budget = cfg.get("max_context_chars", 24000) if max_context_chars is None else max_context_chars
    if type(top_k) is not int or top_k < 1 or type(max_chars) is not int or max_chars < 1:
        raise LLMError("召回数量和单页字符上限必须为正整数。")
    if type(floor) not in (float, int) or not 0 <= floor <= 1:
        raise LLMError("最低相关度须在 0 到 1 之间。")
    if type(budget) is not int or budget < 1:
        raise LLMError("上下文总字符预算必须为正整数。")
    envelope = {"question": question, "sources": [], "embed_model": embedder.name,
                "llm_model": provider.name, "top_k": top_k, "min_score": floor,
                "max_context_chars": budget}
    scope = dict(tag=tag, doc_type=doc_type, doc_ids=doc_ids, year=year, confirmed_only=confirmed_only)
    raw = semantic_search(library, question, embedder=embedder, top_k=top_k, **scope)
    candidates = [h for h in raw if math.isfinite(h["score"]) and h["score"] > 0
                  and h["score"] >= floor and (h.get("ocr_text") or "").strip()]
    if lexical_query and lexical_query.strip():
        from .search import search
        pages = search(library, lexical_query, limit=top_k, **scope)
        candidates = _fuse(candidates, pages, top_k)
    if not candidates:
        return envelope | {"answer": "（检索无命中或有效证据不足，请核对筛选条件与相关度。）",
                           "evidence_status": "insufficient"}
    hits, citations = [], []
    for hit in candidates:
        source = "；".join(citation(library, hit["doc_id"], page)
                          for page in (hit.get("page_nos") or [hit["page_no"]]))
        # Measure the actual prompt including question, attribution and system
        # text. Keep whole chunks and never cite a fragment that did not fit.
        trial = build_messages(question, hits + [hit], citations + [source], max_chars=max_chars)
        if sum(len(m["content"]) for m in trial) <= budget:
            hits.append(hit)
            citations.append(source)
    if not hits:
        return envelope | {"answer": "（输入预算不足以容纳一条完整证据，未发送问答请求。）",
                           "evidence_status": "budget_exhausted"}
    messages = build_messages(question, hits, citations, max_chars=max_chars)
    answer = provider.chat(messages)
    numbers = _references(answer, len(hits))
    sources = [{"seq": i, "doc_id": h["doc_id"], "title": h["title"],
                "page_no": h["page_no"], "page_nos":h.get('page_nos',[h['page_no']]),
                "chunk_id": h.get('chunk_id'), "spans": h.get('spans', []), "citation": c,
                "score": h["score"], "retrieval": h.get("retrieval", "vector"),
                "cited": i in numbers}
               for i, (h, c) in enumerate(zip(hits, citations), 1)]
    _log.info("ask: %d 片段入选，引用 %d 处", len(hits), len(numbers))
    return envelope | {"answer": answer, "sources": sources,
                       "evidence_status": "references_checked" if numbers else "abstained",
                       "prompt_chars": sum(len(m["content"]) for m in messages)}
