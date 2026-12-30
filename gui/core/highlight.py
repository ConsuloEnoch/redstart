"""朱笔高亮的区间计算（Qt-free，可直接单测）。

口径与 ``src/search.highlight`` 一致：**先归一，再在归一文本上定位**。
``textnorm.normalize`` 是 OpenCC 的逐字符繁→简替换，长度不变——
所以归一空间里的下标可以原样用到原文上，高亮才不会错位。

既然要「不错位」，这里就**不猜**：万一哪天 ``normalize`` 变成非等长
（例如加了空白折叠），长度不一致时直接返回空区间、放弃高亮，
而不是给出一个看起来对、实际偏移的词。
"""
from __future__ import annotations

from src.textnorm import normalize, query_terms


def terms_for(query: str, *, mode: str = "or") -> list[str]:
    """把用户输入拆成用于高亮的词条：归一后去重，**长词优先**。

    长词优先是为了避免高亮碎片：查「保路运动」时 jieba 会同时给出
    「保路」「运动」「保路运动」，若按短词先匹配，原文里就只剩「保路」
    和「运动」两段亮，中间断开——那是分词器的边界，不是读者的语义。

    带引号的短语（与 ``build_match`` 的短语分支同口径）整条作为一个词条。
    """
    raw = (query or "").strip()
    if not raw:
        return []
    if len(raw) > 2 and raw.startswith('"') and raw.endswith('"'):
        candidates = [raw[1:-1]]
    else:
        candidates = [raw]
        # 连写（无空格）时补 jieba 分词，让「張瀾土地問題」这类长串也能定位
        if len(raw.split()) <= 1:
            candidates.extend(query_terms(raw))
    out: list[str] = []
    seen: set[str] = set()
    for term in sorted({normalize(t).strip() for t in candidates}, key=len, reverse=True):
        if term and term not in seen:
            seen.add(term)
            out.append(term)
    return out


def spans(text: str, query: str) -> list[tuple[int, int]]:
    """返回原文下标空间里的命中区间：不重叠、按出现顺序升序。

    同名一页里出现多次全部返回（阅览器要把整页的每个命中都标上朱笔）。
    """
    if not text or not query:
        return []
    terms = terms_for(query)
    if not terms:
        return []
    norm_text = normalize(text)
    if len(norm_text) != len(text):
        return []                       # 长度不再守恒：宁可不高亮，也不错位

    found: list[tuple[int, int]] = []
    for term in terms:
        start = 0
        while True:
            idx = norm_text.find(term, start)
            if idx < 0:
                break
            found.append((idx, idx + len(term)))
            start = idx + 1             # +1 而非 +len：允许重叠候选，交给下面择优

    # 长词优先 + 左侧优先，贪心挑不重叠的（保证长词不被自己的子词切碎）
    found.sort(key=lambda sp: (-(sp[1] - sp[0]), sp[0]))
    picked: list[tuple[int, int]] = []
    for span in found:
        if not any(span[0] < e and s < span[1] for s, e in picked):
            picked.append(span)
    return sorted(picked)


def first_span(text: str, query: str) -> tuple[int, int] | None:
    got = spans(text[:8000], query)     # 结果列表只需首个命中，不必扫全页
    return got[0] if got else None


def splice(text: str, query: str, width: int = 90) -> tuple[str, str, str]:
    """给结果列表用：把命中处裁成「前文 / 命中 / 后文」三段。

    没有命中时按 ``width`` 截断返回 ``(head, "", "")``——
    调用方照样有内容可显示，不会出现空白行。
    """
    text = (text or "").replace("\n", " ")
    if not text:
        return "", "", ""
    span = first_span(text, query)
    if span is None:
        head = text[:width]
        return head + ("…" if len(text) > width else ""), "", ""
    start, end = span
    lead = width // 2
    lo = max(0, start - lead)
    hi = min(len(text), end + lead)
    prefix = ("…" if lo > 0 else "") + text[lo:start]
    suffix = text[end:hi] + ("…" if hi < len(text) else "")
    return prefix, text[start:end], suffix
