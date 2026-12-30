"""ai-search 结果浏览循环：聚合 ↔ 明细 ↔ 全文，缩范围不离开检索线程。

设计原则（用户拍板）：tty 下默认进入；管道/--json/--yes 路径零改动。
原有聚合视图（render_search_grouped）表现完全保留，循环做四件事：
1. 下钻：输入 doc_id（与表格第一列一致）→ 该文献逐页命中明细 →（可选）该页全文；
   从明细返回时重新渲染聚合列表（不只剩一个提示符）
2. 换词：k <词…> 替换关键词在当前条件下重新检索（FTS 直查，不调 LLM）
3. 圈定：s <doc_id,doc_id,…> 把若干本文献设为检索范围；s 清除
4. 提问：a <问题…> 在圈定范围内 RAG 问答；零向量时自动降级为
   FTS 检索（LLM 规划关键词 + scope 内聚合），用户不离开循环

交互口径（v0.3.3 用户拍板）：**全部用 doc_id，不用行号**——表格第一列显示
的就是 doc_id，显示什么输什么；doc_id 跨命令稳定（--doc/cite 同源）。
initial 参数：ai-search tty 路径把最后一轮结果直接传入，入口只渲染不重查
（修复 v0.3.2 聚合表渲染两遍的问题）。

查询串构造与 ai_search 执行侧完全一致：" ".join(terms) + mode +
NEAR_WINDOW——保证浏览循环里的结果与 ai-search 最后一轮同口径。
"""
from __future__ import annotations

from .aisearch import NEAR_WINDOW, plan_keywords
from .cite import citation
from .cli_ui import render_full_hit, render_search_grouped, render_search_table

DETAIL_BATCH = 10  # 明细层每批显示条数
MODE_CYCLE = ("or", "all", "near")


def _terms_query(terms: list[str]) -> str:
    return " ".join(terms)


def _help() -> None:
    print("命令（数字一律用表格第一列的 doc_id）：")
    print("  <doc_id>    查看该文献的逐页命中明细（返回时重显列表）")
    print("  k <词…>     替换关键词重新检索（空格或逗号分隔）")
    print("  s <id,id,…> 圈定若干本文献（doc_id，逗号分隔；之后检索限定圈内）")
    print("  s           清除圈定")
    print("  a <问题…>   在圈定范围内 RAG 提问（需先 s 圈定；零向量自动降级 FTS）")
    print("  m           切换检索模式 or→all→near（立即重新检索）")
    print("  q / 回车    退出")


def browse(library, *, terms: list[str], mode: str, tag: str | None = None,
           doc_type: str | None = None, limit: int = 50,
           year: tuple[int, int] | None = None, confirmed_only: bool = False,
           provider=None, embedder=None,
           initial: tuple[list[dict], int] | None = None) -> None:
    """聚合结果浏览主循环。EOF / Ctrl+C 安全退出（等价 q）。

    provider / embedder: 可选注入（测试用）；None 时 a 命令内惰性构建。
    year / confirmed_only: 页面级时间过滤——三处检索（聚合/明细/明细计数）
    全部透传，保证浏览循环内口径一致。
    initial: (rows, total)——ai-search 已拿到的最后一轮聚合结果，入口直接
    渲染不重查（避免表格渲染两遍）；None 时入口自查一次。
    """
    scope: list[int] | None = None
    rows: list[dict] = []
    total = 0

    def _render() -> None:
        title = _terms_query(terms) + (f"（圈定 {len(scope)} 本）" if scope else "")
        render_search_grouped(rows, title, total=total, limit=limit)

    def _refresh() -> None:
        """重新执行检索并渲染聚合视图（非仅重绘——mode/terms/scope 变化后立即生效）。"""
        from .search import search_grouped
        nonlocal rows, total
        rows, total = search_grouped(
            library, _terms_query(terms), mode=mode, near=NEAR_WINDOW,
            tag=tag, doc_type=doc_type, doc_ids=scope, year=year,
            confirmed_only=confirmed_only, limit=limit)
        _render()

    def _pick_docids(arg: str) -> list[int] | None:
        """把用户输入解析为 doc_id 列表；无效输入返回 None。"""
        valid = {r["doc_id"] for r in rows}
        ids: list[int] = []
        for tok in arg.replace("，", ",").replace(",", " ").split():
            if tok.isdigit() and int(tok) in valid:
                ids.append(int(tok))
            else:
                shown = sorted(valid)
                print(f"忽略无效 doc_id: {tok}（当前列表 doc_id: "
                      f"{','.join(str(x) for x in shown[:12])}"
                      f"{'…' if len(shown) > 12 else ''}）")
        if not ids:
            print("（未选中任何文献）")
            return None
        return sorted(set(ids))

    def _ask_deps():
        """惰性获取 (provider, 向量覆盖数)；provider 可注入（测试）。"""
        from .vectors import vector_stats
        if provider is None:
            from .llm import get_provider
            p = get_provider(library)
        else:
            p = provider
        stats = vector_stats(library)
        return p, stats.get("vectorized_pages", 0)

    def _lazy_embedder():
        from .vectors import get_embedder
        return get_embedder(library)

    def _answer(question: str) -> None:
        """a 命令：scope 内 RAG 提问；零向量自动降级 FTS（不离开循环）。"""
        nonlocal terms, mode
        p, covered = _ask_deps()
        if covered > 0:
            from .rag import ask
            emb = embedder if embedder is not None else _lazy_embedder()
            result = ask(library, p, question, embedder=emb,
                         doc_ids=scope, tag=tag, doc_type=doc_type,
                         year=year, confirmed_only=confirmed_only)
            print("\n┈ 回答 ┈")
            print(result["answer"])
            if result["sources"]:
                print("── 出处 ──")
                for s in result["sources"]:
                    print(f"[{s['seq']}] {s['citation']}")
            print(f"（嵌入模型: {result['embed_model']} | LLM: {result['llm_model']} "
                  f"| top_k={result['top_k']}）")
            return
        # 降级：零向量 → LLM 规划关键词 + scope 内 FTS，结果刷新为当前浏览状态
        print("（向量未覆盖，已降级为 FTS 检索；sk embed 可启用语义问答）")
        plan = plan_keywords(p, question)
        print(f"（LLM 关键词: {' / '.join(plan.terms)} [{plan.mode}]）")
        terms, mode = list(plan.terms), plan.mode
        _refresh()

    def _detail(doc_id: int) -> None:
        """单本文献明细循环：逐页片段 → 序号看全文 → b 返回。

        时间过滤（year/confirmed_only）与聚合同口径透传——否则聚合列表
        过滤了但下钻明细不过滤，口径不一致（审阅问题 3）。
        """
        from .search import search, search_total
        offset = 0
        while True:
            hits = search(library, _terms_query(terms), mode=mode, near=NEAR_WINDOW,
                          tag=tag, doc_type=doc_type, doc_ids=[doc_id],
                          year=year, confirmed_only=confirmed_only,
                          limit=DETAIL_BATCH, offset=offset)
            if not hits and offset == 0:
                print("（该文献在当前条件下无逐页命中）")
                return
            n_total = search_total(library, _terms_query(terms), mode=mode,
                                   near=NEAR_WINDOW, tag=tag, doc_type=doc_type,
                                   doc_ids=[doc_id], year=year,
                                   confirmed_only=confirmed_only)
            title = next((r["title"] for r in rows if r["doc_id"] == doc_id), "")
            print(f"\n┈ doc {doc_id} {title} ┈")
            render_search_table(hits, _terms_query(terms), total=n_total,
                                offset=offset, limit=DETAIL_BATCH)
            more = "  m=下一批" if offset + len(hits) < n_total else ""
            try:
                sub = input(f"[明细] 序号看全文{more} b=返回 > ").strip()
            except (EOFError, KeyboardInterrupt):
                return
            if sub in ("", "b", "q", "B"):
                return
            if sub in ("m", "n", " ") and offset + len(hits) < n_total:
                offset += DETAIL_BATCH
                continue
            if sub.isdigit() and 1 <= int(sub) <= len(hits):
                r = hits[int(sub) - 1]
                render_full_hit(r, citation(library, r["doc_id"], r["page_no"]),
                                _terms_query(terms))
                continue

    print("\n进入结果浏览（? 帮助，q 退出）")
    if initial is not None:
        rows, total = initial   # 复用 ai-search 最后一轮结果，不重查不重渲染两遍
        _render()
    else:
        _refresh()
    while True:
        scope_str = f" 圈定{len(scope)}本" if scope else ""
        try:
            line = input(f"[浏览{scope_str} {mode}] > ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if line in ("", "q", "quit", "exit"):
            return
        if line == "?":
            _help()
            continue
        if line == "s":
            if scope:
                scope = None
                print("已清除圈定（恢复全库检索）")
                _refresh()
            continue
        if line.startswith("s "):
            ids = _pick_docids(line[2:])
            if ids:
                scope = ids
                _refresh()
            continue
        if line.startswith("k "):
            new_terms = [t for t in
                         line[2:].replace("，", ",").replace(",", " ").split() if t]
            if new_terms:
                terms = new_terms[:6]
                _refresh()
            continue
        if line.startswith("a "):
            if not scope:
                print("请先用 s <doc_id,…> 圈定文献范围，再提问（a 在圈内做 RAG）")
                continue
            _answer(line[2:].strip())
            continue
        if line == "m":
            new_mode = MODE_CYCLE[(MODE_CYCLE.index(mode) + 1) % len(MODE_CYCLE)]
            print(f"模式已切换 {mode} → {new_mode}，重新检索…")
            mode = new_mode
            _refresh()
            continue
        if line.isdigit():
            doc_id = int(line)
            if any(r["doc_id"] == doc_id for r in rows):
                _detail(doc_id)
                _refresh()  # 明细返回后重显聚合列表（审阅意见 2）
            else:
                shown = [r["doc_id"] for r in rows]
                print(f"doc_id {doc_id} 不在当前命中列表"
                      f"（可用: {','.join(str(x) for x in shown[:12])}"
                      f"{'…' if len(shown) > 12 else ''}）")
            continue
        print("无法识别的命令（? 查看帮助；数字 = doc_id）")
