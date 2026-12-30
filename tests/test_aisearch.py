"""LLM 代检索测试（MockLLM 预录响应，零网络）。

覆盖：关键词 JSON 解析与命中、fts_query 与执行侧一致性（意见 #5）、
繁体关键词命中简体库链路、零命中换词重试、非法 JSON 降级、confirm 分支。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.aisearch import (KeywordPlan, ai_search, plan_keywords,
                          _extract_json, _parse_plan)
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.llm.mock import MockLLM
from src.ocr.mock import MockEngine
from src.textnorm import build_match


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


def _plan_json(terms: list[str], mode: str = "or", rationale: str = "测试") -> str:
    return json.dumps({"terms": terms, "mode": mode, "rationale": rationale},
                      ensure_ascii=False)


# ---------- JSON 提取与解析 ----------

def test_extract_json_plain():
    assert _extract_json('{"a": 1}') == {"a": 1}


def test_extract_json_with_fence_and_prose():
    raw = '好的，方案如下：\n```json\n{"terms": ["農業"], "mode": "or"}\n```\n请确认'
    assert _extract_json(raw) == {"terms": ["農業"], "mode": "or"}


def test_extract_json_braces_inside_strings():
    raw = '{"rationale": "含 {括号} 的理由", "terms": ["x"]}'
    assert _extract_json(raw)["rationale"] == "含 {括号} 的理由"


def test_extract_json_unbalanced_raises():
    with pytest.raises(ValueError):
        _extract_json("没有对象")
    with pytest.raises(ValueError):
        _extract_json('{"a": 1')


def test_parse_plan_defaults_and_validation():
    p = _parse_plan('{"terms": ["a", "b"], "mode": "bogus"}', "q")
    assert p.terms == ["a", "b"]
    assert p.mode == "or"  # 非法 mode 回退
    with pytest.raises(ValueError):
        _parse_plan('{"terms": []}', "q")


# ---------- KeywordPlan.fts_query（意见 #5：预览=执行） ----------

def test_fts_query_matches_execution_side():
    plan = KeywordPlan(terms=["华北", "农业", "试验场"], mode="near")
    # 执行侧：search_grouped 内部用 build_match(同参数) —— 预览串必须一致
    assert plan.fts_query == build_match("华北 农业 试验场", mode="near", near=10)
    assert plan.fts_query.startswith("NEAR(")
    plan_or = KeywordPlan(terms=["甲", "乙"], mode="or")
    assert " OR " in plan_or.fts_query
    plan_all = KeywordPlan(terms=["甲", "乙"], mode="all")
    assert " OR " not in plan_all.fts_query


# ---------- plan_keywords ----------

def test_plan_keywords_valid_json():
    m = MockLLM([_plan_json(["農業試驗場", "农事试验场"], "or", "机构异写")])
    plan = plan_keywords(m, "民国农业试验机构")
    assert plan.terms == ["農業試驗場", "农事试验场"]
    assert plan.mode == "or"
    assert m.calls[0]["json_mode"] is True


def test_plan_keywords_retry_on_bad_json_then_fallback():
    m = MockLLM(["不是JSON", "还是不是JSON"])
    plan = plan_keywords(m, "华北农业试验场")
    # 两次都失败 → 降级用原问题分词
    assert plan.mode == "or"
    assert plan.terms  # 非空
    assert "降级" in plan.rationale
    assert len(m.calls) == 2  # 首次 + 修正 1 次


def test_plan_keywords_retry_recovers():
    m = MockLLM(["坏的", _plan_json(["好词"], "all")])
    plan = plan_keywords(m, "q")
    assert plan.terms == ["好词"]
    assert plan.mode == "all"
    assert len(m.calls) == 2


# ---------- ai_search 端到端 ----------

def _seed(library: Path):
    """MockEngine 产出的繁体文本含「華北農業試驗場」（归一后=华北农业试验场）。"""
    _drop(library, "農業史料/掃描1.jpg", b"img-1")
    _drop(library, "農業史料/掃描2.jpg", b"img-2")
    ingest(library, MockEngine())


def test_ai_search_hit_first_round(library):
    _seed(library)
    m = MockLLM([_plan_json(["華北農業試驗場"], "or")])
    result = ai_search(library, m, "华北农业试验场", max_rounds=3)
    assert len(result["rounds"]) == 1
    assert result["final_total"] >= 1  # 一本命中
    assert result["aborted"] is False
    # 繁体关键词命中归一简体库文本——链路确认
    assert "華北農業試驗場" in result["rounds"][0]["terms"]
    assert result["final_total"] > 0


def test_ai_search_retry_after_zero_hits(library):
    _seed(library)
    # 第 1 轮零命中词（纯英文 token 不会被单字拆词误命中），第 2 轮命中词
    m = MockLLM([_plan_json(["zzzqqq"], "or"),
                 _plan_json(["華北農業"], "or")])
    result = ai_search(library, m, "农业", max_rounds=3)
    assert len(result["rounds"]) == 2
    assert result["rounds"][0]["hits"] == 0
    assert result["final_total"] >= 1
    # 第 2 轮 user prompt 里带了第 1 轮反馈（history）
    second_call = m.calls[1]["messages"][1]["content"]
    assert "zzzqqq" in second_call


def test_ai_search_rounds_cap(library):
    _seed(library)
    m = MockLLM([_plan_json(["词一"], "or"), _plan_json(["词二"], "or"),
                 _plan_json(["词三"], "or")])
    result = ai_search(library, m, "问题", max_rounds=3)
    assert len(result["rounds"]) == 3
    assert result["final_total"] == 0
    assert len(m.calls) == 3


def test_ai_search_confirm_abort(library):
    _seed(library)
    m = MockLLM([_plan_json(["華北農業"], "or")])
    result = ai_search(library, m, "问题", confirm=lambda plan, n: False)
    assert result["aborted"] is True
    assert result["final_total"] == 0
    assert result["rounds"] == []  # confirm 拒绝发生在执行前：未产生任何轮次记录
    assert result["final_rows"] == []


def test_ai_search_confirm_false_skips_execution(library):
    """confirm 返回 False 时不执行检索（rounds 记录 hits=0，无 final_rows）。"""
    _seed(library)
    m = MockLLM([_plan_json(["華北農業"], "or")])
    result = ai_search(library, m, "问题", confirm=lambda plan, n: False)
    assert result["final_rows"] == []


def test_ai_search_json_round_fields(library):
    _seed(library)
    m = MockLLM([_plan_json(["華北農業試驗場"], "or", "理由X")])
    result = ai_search(library, m, "问题")
    r = result["rounds"][0]
    assert set(r) >= {"round", "terms", "mode", "rationale", "fts_query", "hits"}
    assert "fts_query" in r  # 意见 #5：rounds 携带实际 FTS 查询串


def test_ai_search_near_window_consistent(library, monkeypatch):
    """near 模式下执行侧必须显式传 NEAR_WINDOW（曾默认 5 ≠ 预览 10 的 bug）。"""
    import src.search as search_mod

    captured: dict = {}
    real = search_mod.search_grouped

    def spy(lib, query, **kw):
        captured.update(kw)
        return real(lib, query, **kw)

    monkeypatch.setattr(search_mod, "search_grouped", spy)
    _seed(library)
    m = MockLLM([_plan_json(["華北", "農業"], "near")])
    result = ai_search(library, m, "问题")
    assert result["rounds"][0]["mode"] == "near"
    assert captured.get("near") == 10  # 与 KeywordPlan.fts_query 的 NEAR_WINDOW 一致


# ---------- v0.3.4：SYSTEM_PROMPT 模式选择指引（用户报告：宽问题被压成 near） ----------

def test_system_prompt_guides_wide_questions_to_or_mode():
    """SYSTEM_PROMPT 必须把宽问题引向 or（不再'宁窄勿滥'），并讲清三模式语义。

    用户反馈：v0.3.2 的'宁窄勿滥'让 LLM 把'有关民国上海的史料'用 near 模式
    强压到 2 命中；修复 = 显式告诉 LLM：宽问题用 or 召回，all/near 是收窄用的。
    """
    from src.aisearch import SYSTEM_PROMPT
    # 模式语义都要讲清楚
    assert "or" in SYSTEM_PROMPT and "all" in SYSTEM_PROMPT and "near" in SYSTEM_PROMPT
    # 宽问题用 or（核心修复点）
    assert "or" in SYSTEM_PROMPT and "默认" in SYSTEM_PROMPT
    assert "宽泛" in SYSTEM_PROMPT and "召回" in SYSTEM_PROMPT
    # near 只用于歧义场景（不能再当默认）
    assert "歧义" in SYSTEM_PROMPT
    # 关键词选择要避开通用词
    assert "中国" in SYSTEM_PROMPT or "通用" in SYSTEM_PROMPT
    # FTS 短语规则提示
    assert "短语" in SYSTEM_PROMPT
    # 纪年换算指引（v0.3.5：查询含年份时给民国纪年写法）
    assert "民国纪年" in SYSTEM_PROMPT or "民国二十年" in SYSTEM_PROMPT
    # 不应再保留旧的"宁窄勿滥"强指引（已删除）
    assert "宁窄勿滥" not in SYSTEM_PROMPT


def test_plan_keywords_wide_question_uses_or():
    """端到端：宽问题（'有关民国上海的史料'）→ LLM 应选 or → fts_query 不带 NEAR。

    这是 v0.3.2 prompt 改坏的回归点：之前会让 LLM 选 near 把命中压到 2。
    """
    m = MockLLM([_plan_json(["民國", "上海", "租界"], "or", "宽问题用 or 召回")])
    plan = plan_keywords(m, "有关民国上海的史料")
    assert plan.mode == "or"
    assert "NEAR" not in plan.fts_query
    assert " OR " in plan.fts_query    # FTS 串确认是 OR 拼接


def test_plan_keywords_multi_concept_uses_all():
    """多概念共现（'X 与 Y 的关系'）→ all 模式 → fts_query 是空格拼接（AND 语义）。"""
    m = MockLLM([_plan_json(["铁路", "借款"], "all", "X 与 Y 共现")])
    plan = plan_keywords(m, "铁路与借款的关系")
    assert plan.mode == "all"
    assert "NEAR" not in plan.fts_query
    assert " OR " not in plan.fts_query
    assert plan.fts_query == '"铁路" AND "借款"'


def test_plan_keywords_ambiguous_uses_near():
    """歧义场景（'上海 银行'）→ near → fts_query 带 NEAR 窗口。"""
    m = MockLLM([_plan_json(["上海", "银行"], "near", "歧义收紧")])
    plan = plan_keywords(m, "上海银行")
    assert plan.mode == "near"
    assert "NEAR(" in plan.fts_query
    assert "10" in plan.fts_query  # NEAR_WINDOW
