"""AI 两页的编排件（M4-C，Qt-free）：轮次状态机 + 问答编排 + 前置判据。

**为什么不直接调 ``aisearch.ai_search()``**
----------------------------------------
它的 ``confirm`` 回调是**同步**的（CLI 里就是 ``input()``）。GUI 要的是
「每轮出词 → 停下来等用户点头 → 再执行」，把同步回调搬进工作线程，等于让那个
线程等一个永远不会来的点击。所以 GUI 自己驱动轮次，但**语义逐条照抄**
``ai_search``：

* 最多 ``llm.max_rounds`` 轮（**每轮现读配置**，改了立刻生效，不缓存旧值）；
* **首轮零命中才换词，一旦命中即停**——所以 ``history`` 里只会有零命中轮，
  且命中轮绝不能进 history（进了下一轮就会「已尝试均零命中」地撒谎）；
* ``near`` 用 ``NEAR_WINDOW``（``aisearch`` 的 10，**不是**检索页默认的 5）
  ——两边不一致的话，界面上印的 FTS 表达式与实际跑的检索会对不上。

出词本身仍走 ``aisearch.plan_keywords``（含它那三层防御：``json_mode`` 去参
重发、括号平衡截取、解析失败回发修正一次、再失败降级分词）。所以预览用的
FTS 表达式**直接取 ``KeywordPlan.fts_query`` 原件**——原件就是真源，这里不
port 一份（原型 port 过，那是浏览器里没得选）。

**问答为什么也要写在这里**：``rag.ask`` 之上还有一层业务层语义，
GUI 必须一致地实现它 —— 见 ``run_ask`` 的零向量降级。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from src.aisearch import NEAR_WINDOW, plan_keywords
from src.textnorm import build_match

# ---------------------------------------------------------------- 轮次状态

#: 出词完了、等用户点头（``--yes`` 自动执行时不会出现这个状态）
PENDING = "pending"
#: 正在执行检索
RUNNING = "running"
#: 有命中 → 收工（``ai_search`` 的 ``total > 0: break``）
HIT = "hit"
#: 零命中 → 换词重来
MISS = "miss"
#: 用户点了「退出」
ABORTED = "aborted"

#: 状态 → 文案。**放在这里而不是界面里**：冒烟断言与界面必须读同一份，
#: 否则改文案时「断言还是绿的、界面已经变了」。
STATUS_TEXT = {PENDING: "待确认", RUNNING: "检索中…", ABORTED: "已退出"}

#: 检索模式短标签（near 的数字来自 NEAR_WINDOW，不写死）
MODE_LABEL = {"or": "OR", "all": "ALL", "near": f"NEAR {NEAR_WINDOW}"}


def fts_query(terms: list[str], mode: str) -> str:
    """使用与 KeywordPlan 相同的逻辑表达式预览和近邻距离。"""
    return build_match(" ".join(terms), mode=mode, near=NEAR_WINDOW, preview=True)


def match_args(rec: "RecallRound") -> dict:
    """执行本轮检索的入参 —— **预览与执行共用这一份**。

    ``ai_search`` 传的就是这三个：``" ".join(terms)`` / ``mode`` /
    ``near=NEAR_WINDOW``。看到这个函数就该知道：改这里等于同时改预览与执行。
    """
    return {"query": " ".join(rec.terms), "mode": rec.mode, "near": NEAR_WINDOW}


@dataclass
class RecallRound:
    """一轮的完整记录（界面渲染 + 冒烟断言都读它，不另存一份）。"""

    no: int
    terms: list[str]
    mode: str = "or"
    rationale: str = ""
    fts_query: str = ""
    hits: int | None = None
    status: str = PENDING
    #: 用户改过词 —— 这条方案已不是 LLM 原案，必须留痕
    edited: bool = False
    elapsed_ms: int | None = None

    def state_text(self, max_rounds: int) -> str:
        if self.status in STATUS_TEXT:
            return STATUS_TEXT[self.status]
        if self.hits is None:
            return ""
        if self.hits > 0:
            return "命中 · 停止换词"
        return "零命中 · 继续换词" + ("（已到 max_rounds 上限）"
                                   if self.no >= max_rounds else "")

    def hits_text(self) -> str:
        """命中数文案。未知时写 ``命中 —``，**绝不写 0**（0 是「查过了、没有」）。"""
        return "命中 —" if self.hits is None else f"命中 {self.hits} 本文献"


@dataclass
class RecallRun:
    """一次代检索运行（一个「问题」对应一段轮次时间线）。"""

    question: str
    max_rounds: int
    #: ``True`` = 自动执行（对齐 ``ai_search(confirm=None)``，即 CLI 的 ``--yes``）
    auto: bool = False
    rounds: list[RecallRound] = field(default_factory=list)
    aborted: bool = False
    final_terms: list[str] = field(default_factory=list)
    final_mode: str = "or"
    final_hits: int = 0
    finished: bool = False

    # ---------- 推进 ----------

    @property
    def next_no(self) -> int:
        return len(self.rounds) + 1

    @property
    def hit_round(self) -> RecallRound | None:
        for rec in reversed(self.rounds):
            if rec.status == HIT:
                return rec
        return None

    @property
    def can_plan_more(self) -> bool:
        """还能不能再出一轮词。三个否条件对应 ``ai_search`` 循环的三个出口。"""
        return (not self.aborted and self.hit_round is None
                and len(self.rounds) < self.max_rounds)

    def history(self) -> list[dict]:
        """喂给下一轮 LLM 的「已试过且零命中」清单（``ai_search`` 同形）。"""
        return [{"terms": list(r.terms), "hits": 0}
                for r in self.rounds if r.status == MISS]

    def open_round(self, plan: Any) -> RecallRound:
        """把 ``KeywordPlan`` 收成一轮（``fts_query`` 取原件，不重算）。"""
        rec = RecallRound(no=self.next_no,
                          terms=[str(t) for t in plan.terms],
                          mode=str(plan.mode),
                          rationale=str(plan.rationale),
                          fts_query=plan.fts_query)
        self.rounds.append(rec)
        return rec

    def finish(self) -> None:
        """收尾：定「最终检索词」并标记结束。

        ``ai_search`` 的 ``final_rows`` 取自**最后一个命中轮**——命中即停意味着
        它必然就是最后一轮，这里仍写成「取最后一个命中轮」以免将来语义变化时
        这里悄悄跟着错。
        """
        hit = self.hit_round
        if hit is not None:
            self.final_terms = list(hit.terms)
            self.final_mode = hit.mode
            self.final_hits = int(hit.hits or 0)
        self.finished = True

    def outcome(self) -> str:
        """``hit`` / ``no-hit`` / ``aborted`` / ``running``（给状态栏一句话用）。"""
        if not self.finished:
            return "running"
        if self.hit_round is not None:
            return "hit"
        return "aborted" if self.aborted else "no-hit"

    def summary(self) -> str:
        """一句话结论。**不编造数字**：跑了几轮、命中几部，全是现算的。"""
        n = len(self.rounds)
        if self.outcome() == "aborted":
            return f"已退出代检索（跑了 {n} 轮，未执行的轮次不产生结果）"
        hit = self.hit_round
        if hit is not None:
            return f"代检索完成：第 {hit.no} 轮命中 {hit.hits} 本文献"
        if n:
            return f"已跑满 {n} 轮，均为零命中（max_rounds={self.max_rounds}）"
        return "尚未出词"


# ---------------------------------------------------------------- 运行上下文


class LLMBox:
    """一次运行内**共用同一个 provider** 的盒子。

    为什么需要它：``MockLLM`` 是按序弹响应的，每轮都新建 provider 就等于每轮
    都从第一条响应重来（多轮代检索会永远看到同一份出词——而且**看着很正常**，
    只是轮次内容诡异重复）。真 Provider 也白建一次连接参数。
    **一个 box 对应一次运行**，运行结束就丢。
    """

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._provider: Any = None

    def get(self) -> Any:
        if self._provider is None:
            self._provider = self._factory()
        return self._provider

    @property
    def built(self) -> bool:
        """是否已经真的建过 provider（未配置 key 时第一次 ``get()`` 就会抛）。"""
        return self._provider is not None


# ---------------------------------------------------------------- 后台任务体
#
# 这三个函数是**工作线程的入口**，所以它们只收「数据 + 可注入的依赖」，
# 不碰任何 Qt 对象。信号只连绑定方法（见 gui/README.md 的信号安全须知）。


def plan_round_task(box: LLMBox, question: str,
                    history: list[dict] | None) -> Any:
    """出词（网络调用，必须在后台线程）。返回 ``KeywordPlan``。"""
    return plan_keywords(box.get(), question, history=history or None)


def search_round_task(lib: Any, rec: RecallRound, *,
                      doc_ids: list[int] | None = None,
                      tag: str | None = None, doc_type: str | None = None,
                      fields: Any = None, limit: int = 50) -> dict:
    """按本轮方案执行检索，返回 ``{"rows", "total"}``。

    入参取自 ``match_args(rec)`` —— 与界面印的 FTS 表达式同源。
    统计口径是 ``search_grouped`` 的「命中**文献**数」，不是页数。
    """
    args = match_args(rec)
    rows, total = lib.search_grouped(args["query"], mode=args["mode"],
                                     near=args["near"],
                                     doc_ids=list(doc_ids) if doc_ids else None,
                                     tag=tag, doc_type=doc_type,
                                     fields=fields, limit=limit)
    return {"rows": rows, "total": int(total)}


def run_ask(lib: Any, box: LLMBox, question: str, *,
            doc_ids: list[int], top_k: int | None = None) -> dict:
    """RAG 问答编排（含**业务层的零向量降级**）。

    ``browse.py::_answer`` 的真实语义是：**向量覆盖数为 0 → 自动降级为
    FTS**（``plan_keywords`` 出词 + 圈内检索），并提示「sk embed 可启用语义
    问答」；覆盖数 > 0 就走 ``rag.ask``。**它并不按覆盖率高低拦截**——
    原型里那条「覆盖不足 50% 直接挡下」是原型自创的规则，照抄会凭空丢功能。

    返回 ``{"mode": "rag"|"fts", ...}``，两种模式的键都齐（界面少写分支）。
    """
    setup = lib.ai_setup()
    stats = lib.vector_stats()
    covered = int(stats.get("vectorized_pages") or 0)

    base = {"question": question, "coverage": covered,
            "embed_model": setup.get("embed_model", ""),
            "llm_model": setup.get("llm_model", ""),
            "answer": "", "sources": [], "plan": None, "top_k": 0}

    if covered > 0:
        res = lib.rag_ask(question, box.get(), doc_ids=list(doc_ids),
                          top_k=top_k)
        return {**base, **res, "mode": "rag", "coverage": covered}

    plan = plan_round_task(box, question, None)
    return {**base, "mode": "fts", "top_k": 0,
            "plan": {"terms": list(plan.terms), "mode": plan.mode,
                     "rationale": plan.rationale, "fts_query": plan.fts_query}}


# ---------------------------------------------------------------- 前置判据


def vector_ratio(stats: dict) -> float | None:
    """向量覆盖率；分母为 0 时返回 ``None``（0/0 不是 0%，是「没有可覆盖的页」）。"""
    done = stats.get("done_pages")
    vec = stats.get("vectorized_pages")
    if not done or vec is None:
        return None
    return int(vec) / int(done)


def scope_gate(scope: list[int]) -> str:
    """问答的范围前置条件；满足返回空串。

    文案是 **``browse.py`` 里 ``a`` 命令的原文**——同一个约束在两处必须长得
    一样，否则用户会以为是两个不同的要求。
    """
    if scope:
        return ""
    return "请先用 s <doc_id,…> 圈定文献范围，再提问（a 在圈内做 RAG）"


def budget_warning(budget: dict) -> str:
    """上下文预算超窗时的朱砂提示；不超返回空串。

    ``budget`` 来自 ``configio.ctx_budget``——**同一个算法只有一个实现**，
    配置页与 AI 问答页读的是它。
    """
    if not budget.get("over"):
        return ""
    return (f"⚠ 当前 rag 配置：top_k={budget['top_k']} × "
            f"max_chars_per_page={budget['max_chars']} = 预计 "
            f"{budget['budget']} 字符上下文，超过常见窗口"
            f"（按 {budget['window']} 计）。建议把 top_k 降到 "
            f"{budget['suggest'][0]}–{budget['suggest'][1]}"
            f"（配置页可改）。")


def parse_edited_terms(text: str) -> list[str]:
    """用户改词的解析：空白/中文逗号/英文逗号都当分隔符，最多 6 个。

    与 ``browse.py`` 的 ``k`` 命令同口径（``[:6]``），也与 ``aisearch`` 的
    ``terms[:6]`` 一致——界面上限不能比业务层宽，否则「界面上有 8 个词」
    而实际只用了 6 个。
    """
    cleaned = text.replace("，", " ").replace(",", " ")
    return [t for t in cleaned.split() if t][:6]
