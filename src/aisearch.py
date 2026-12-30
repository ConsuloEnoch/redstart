"""LLM 代检索：自然语言问题 → LLM 生成关键词方案 → 复用 search_grouped 执行
→ 零命中自动把已试词组反馈给 LLM 换词重试（上限 max_rounds）。

三层防御保证不空手而归：
1. 请求带 json_mode；端点不支持 response_format 时 provider 层自动去参重发
2. 解析容错：截取输出中首个括号平衡的 {...} 块（```json 围栏自动被忽略）
3. 解析失败把错误回发 LLM 修正 1 次；仍失败 → 降级用原问题分词直接 search

简繁链路：LLM 给繁体词也无需处理——build_match → query_terms → normalize
后自动归简，与库侧 ocr_text_norm（入库时已归一）对齐，繁体词直接命中。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .log import get_logger
from .llm.base import LLMProvider

if TYPE_CHECKING:                      # 仅类型注解，避免运行时循环导入
    from .filters import DocFilter

_log = get_logger()

NEAR_WINDOW = 10  # near 模式词距；KeywordPlan.fts_query 与执行侧共用，保证预览=执行

SYSTEM_PROMPT = (
    "你是中国近现代史史料检索专家。根据用户的研究问题，生成中文全文检索关键词方案。"
    '输出 JSON：{"terms": [2-6 个检索关键词], "mode": "or" 或 "all" 或 "near", '
    '"rationale": "一句话理由"}。\n\n'

    "## 检索模式语义（选错会导致零命中或过载，务必区分）\n"
    "- or（默认，召回优先）：任一关键词命中即召回——适合宽泛问题、'全面摸底'。"
    "预期命中 ≥10 本文献属于正常；用户后续可在浏览循环用 m 切 all/near 收窄。\n"
    "- all（精确）：所有关键词都必须命中——适合'同时讨论 A 和 B'的问题。\n"
    "- near（最强约束）：关键词在同 N 词距（默认 10）内共现——只用于'X 词附近"
    "出现 Y'的多义/歧义场景（如 '上海 银行' 在同段共现时才是'上海银行'机构"
    "而非'上海'与'银行'巧合同段）。\n\n"

    "## 模式选择判断流程\n"
    "1. 问题是否宽泛（如'有关 X 的史料''X 的研究'）？→ or\n"
    "2. 问题是否明确要求多概念共现（'X 与 Y 的关系''X 如何影响 Y'）？→ all\n"
    "3. 关键词是否有歧义（如'上海 银行''中央 会议'）？→ near\n"
    "4. 拿不准就用 or——宽问题召回过多不是失败，零命中才是。\n\n"

    "## 关键词选择\n"
    "- 史料原词优先：民国机构/人物的全称、简称、异写（如'中央银行/中行'、"
    "'申報/申报'、'國民政府/国民政府'）\n"
    "- 繁体词也可以——系统自动简繁归一，'農業'与'农业'等价\n"
    "- 查询含年份时，同时给出对应民国纪年写法（1931=民国二十年/民國二十年、"
    "1936=民國二十五年），两种写法并列提高召回——史料原文多用民国纪年\n"
    "- 高区分度 > 覆盖率：避开'中国''社会''经济'等全集都有的通用词"
    "（这类词只会稀释召回，无关命中）\n"
    "- 关键词之间要互补（机构+人物+事件+地域不同维度）\n"
    "- 数量：宽问题给 3-5 个关键词；精准问题给 2-3 个。\n\n"

    "## FTS 短语规则（必要时使用）\n"
    "对强约束短语（如专有名词'北洋军阀''中华苏维埃'）可在 term 里直接给完整短语，"
    "系统在短语级别整体匹配。\n\n"

    "只输出 JSON，不要任何其他内容。"
)


@dataclass
class KeywordPlan:
    terms: list[str]          # 2-6 个关键词
    mode: str = "or"          # "or" / "all" / "near"
    rationale: str = ""       # LLM 一句话理由（预览展示）

    @property
    def fts_query(self) -> str:
        """预览与执行共用解析和词距，界面只展示逻辑词项及运算符。"""
        from .textnorm import build_match
        return build_match(" ".join(self.terms), mode=self.mode, near=NEAR_WINDOW, preview=True)


def _extract_json(text: str) -> dict:
    """从 LLM 输出提取首个括号平衡的 JSON 对象；失败抛 ValueError。

    围栏（```json ... ```）与前后废话自动被忽略——直接找 '{' 起点扫平衡。
    """
    s = text.strip()
    start = s.find("{")
    if start < 0:
        raise ValueError("输出中无 JSON 对象")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                obj = json.loads(s[start:i + 1])
                if not isinstance(obj, dict):
                    raise ValueError("顶层不是对象")
                return obj
    raise ValueError("JSON 括号不平衡")


def _parse_plan(raw: str, question: str) -> KeywordPlan:
    obj = _extract_json(raw)
    terms = [str(t).strip() for t in obj.get("terms", []) if str(t).strip()]
    if not terms:
        raise ValueError("terms 为空")
    mode = str(obj.get("mode", "or")).lower()
    if mode not in ("or", "all", "near"):
        mode = "or"
    return KeywordPlan(terms=terms[:6], mode=mode,
                       rationale=str(obj.get("rationale", ""))[:120])


def _fallback_plan(question: str) -> KeywordPlan:
    """LLM 输出不可解析时的兜底：原问题分词直接检索。"""
    from .textnorm import query_terms
    terms = query_terms(question)[:6] or [question.strip()]
    return KeywordPlan(terms=terms, mode="or",
                       rationale="LLM 输出不可解析，降级用原问题分词")


def _user_prompt(question: str, history: list[dict] | None) -> str:
    if not history:
        return f"问题：{question}"
    tried = "\n".join(
        f"- 第{i}轮: {' / '.join(h['terms'])}（{h['hits']} 命中）"
        for i, h in enumerate(history, 1))
    return (f"问题：{question}\n\n以下方案已尝试均零命中，"
            f"请换角度（同义词 / 上下位词 / 相关事件人物地名）：\n{tried}")


def plan_keywords(provider: LLMProvider, question: str, *,
                  history: list[dict] | None = None) -> KeywordPlan:
    """LLM 生成关键词方案；解析失败回发修正 1 次，再失败降级。"""
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(question, history)}]
    raw = provider.chat(messages, json_mode=True)
    try:
        plan = _parse_plan(raw, question)
        _log.info("关键词方案含 %d 项，模式 %s", len(plan.terms), plan.mode)
        return plan
    except (ValueError, TypeError, RecursionError):
        _log.warning("LLM 输出解析失败，回发修正")
    fix = [*messages, {"role": "assistant", "content": raw},
           {"role": "user",
            "content": "你的输出无法解析为 JSON，请只输出合法 JSON 对象。"}]
    raw2 = provider.chat(fix, json_mode=True)
    try:
        plan = _parse_plan(raw2, question)
        _log.info("修正后的关键词方案含 %d 项，模式 %s", len(plan.terms), plan.mode)
        return plan
    except (ValueError, TypeError, RecursionError):
        _log.warning("LLM 二次输出仍不可解析，降级用原问题分词")
        return _fallback_plan(question)


def ai_search(library, provider: LLMProvider, question: str, *,
              max_rounds: int = 3, tag: str | None = None,
              doc_type: str | None = None, doc_ids: list[int] | None = None,
              year: tuple[int, int] | None = None,
              confirmed_only: bool = False,
              limit: int = 50, confirm=None,
              fields: "DocFilter | None" = None) -> dict:
    """多轮代检索编排。

    confirm: 可选回调 (KeywordPlan, round_no) -> bool；None 视为跳过确认
    （--yes / --json 场景）。返回 False 中止本轮（用户 q 退出）。
    doc_ids: 圈定文献范围（--doc/--docs），各轮检索限定圈内。
    year: 页面级时间过滤（page_times；无标注页被排除）。
    fields: 文献字段条件（filters.DocFilter），各轮同样生效。
    返回 {question, rounds, final_rows, final_total, aborted}。
    """
    from .search import search_grouped

    rounds: list[dict] = []
    history: list[dict] = []
    final_rows: list = []
    final_total = 0
    aborted = False

    for round_no in range(1, max_rounds + 1):
        plan = plan_keywords(provider, question, history=history or None)
        if confirm is not None and not confirm(plan, round_no):
            aborted = True
            break
        # 执行侧参数与 KeywordPlan.fts_query 完全一致（同 build_match 入参）——
        # near 必须显式传 NEAR_WINDOW，否则用 search_grouped 默认 5，预览≠执行
        rows, total = search_grouped(
            library, " ".join(plan.terms), mode=plan.mode, near=NEAR_WINDOW,
            tag=tag, doc_type=doc_type, doc_ids=doc_ids, year=year,
            confirmed_only=confirmed_only, limit=limit, fields=fields)
        rounds.append({"round": round_no, "terms": plan.terms,
                       "mode": plan.mode, "rationale": plan.rationale,
                       "fts_query": plan.fts_query, "hits": total})
        _log.info("ai-search 第 %d/%d 轮，%d 本命中", round_no, max_rounds, total)
        if total > 0:
            final_rows, final_total = rows, total
            break
        history.append({"terms": plan.terms, "hits": 0})

    return {"question": question, "rounds": rounds,
            "final_rows": final_rows, "final_total": final_total,
            "aborted": aborted}
