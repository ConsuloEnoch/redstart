"""文本归一与分词：CJK 兼容表意文字规范化 + OpenCC 简繁归一（繁→简）+ jieba 分词。

索引侧与查询侧共用，保证「简体搜繁体」与兼容汉字（如 裏→里、郎→郎、館→馆、滇→滇）命中。
"""
from __future__ import annotations

import re
import unicodedata

import jieba
from opencc import OpenCC

_t2s = OpenCC("t2s")  # 繁体 → 简体
_CJK_RUN_RE = re.compile(r"[\u3400-\u9fff\U00020000-\U0002ebef]{2,}")
# unicode61 treats U+2063 as a separator and private-use U+E000 as a token
# character. Keep versioning out of the visible OCR text and its offsets.
SEGMENT_VERSION = "\u2063"
SUPPLEMENT = "\ue000"
_MIXED_EDGE = re.compile(r"(?<=[a-zA-Z0-9])[\u3400-\u9fff]|[\u3400-\u9fff](?=[a-zA-Z0-9])")


def _build_compat_trans() -> dict[int, int]:
    """构建 CJK 兼容表意文字（U+F900–U+FAFF、U+2F800–U+2FA1F）到统一汉字的 1 对 1 映射。

    仅收录单码点 → 单码点的 NFC 规范等价项，保证与原文本等长，不破坏偏移与高亮定位。
    """
    mapping: dict[int, int] = {}
    for start, end in ((0xF900, 0xFAFF), (0x2F800, 0x2FA1F)):
        for cp in range(start, end + 1):
            ch = chr(cp)
            nfc = unicodedata.normalize("NFC", ch)
            if nfc != ch and len(nfc) == 1:
                mapping[cp] = ord(nfc)
    return mapping


_COMPAT_TRANS = _build_compat_trans()


def normalize(text: str) -> str:
    """简繁归一：先将 CJK 兼容表意文字 1 对 1 规整为标准汉字，再统一转为简体。"""
    if not text:
        return text
    return _t2s.convert(text.translate(_COMPAT_TRANS))

def find_ranges(text: str,terms:list[str],*,ignore_ascii_case:bool=False)->list[tuple[int,int]]:
    """CLI/GUI 共用简繁归一偏移；ASCII 可忽略大小写而不改变字长。"""
    normalized=normalize(text)
    fold=str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')
    if ignore_ascii_case:normalized=normalized.translate(fold)
    ranges=[]
    for term in terms:
        needle=normalize(term)
        if ignore_ascii_case:needle=needle.translate(fold)
        if not needle:continue
        start=0
        while True:
            pos=normalized.find(needle,start)
            if pos<0:break
            ranges.append((pos,pos+len(needle)));start=pos+len(needle)
    return ranges


def cjk_bigrams(text: str) -> list[str]:
    """返回连续纯 CJK 字串的重叠二元字组（仅用于补充文言/专名跨词边界召回）。"""
    out: list[str] = []
    for m in _CJK_RUN_RE.finditer(text):
        run = m.group(0)
        for i in range(len(run) - 1):
            out.append(run[i : i + 2])
    return out


def mixed_edges(text: str) -> list[str]:
    return _MIXED_EDGE.findall(text)


def primary_terms(text: str) -> list[str]:
    return [w for w in jieba.cut_for_search(text) if w.strip()]


def segment(text: str) -> str:
    """入库分词：cut_for_search（与查询侧 query_terms 同粒度）+ 缺失的 CJK 二元字组。

    主词流保持 cut_for_search 原序与原词距（保障短语与 NEAR 偏移不变）；
    文言文与历史专名（如「点石斋主」「精印琴条」「海关税」「选录京报」）易因现代词典切分
    落入跨词边界，因此在页尾追加本页去重后的缺失 CJK 二元字组，配合查询侧精确字面核对，
    消除跨词边界漏召回。
    """
    base = primary_terms(text)
    seen = set(base)
    extras: list[str] = []
    for m in _CJK_RUN_RE.finditer(text):
        run = m.group(0)
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in seen:
                seen.add(bg)
                extras.append(SUPPLEMENT + bg)
    for ch in mixed_edges(text):
        if ch not in seen:
            seen.add(ch)
            extras.append(SUPPLEMENT + ch)
    if extras:
        return " ".join(base) + " " + " ".join(extras)
    return " ".join(base)


def prepare_for_index(ocr_text: str) -> tuple[str, str]:
    """返回 (归一文本, 分词文本)。"""
    norm = normalize(ocr_text)
    return norm, (SEGMENT_VERSION + segment(norm)) if norm else ""


def query_terms(user_input: str) -> list[str]:
    """查询侧：先归一，再 cut_for_search 取词（召回优先）。"""
    norm = normalize(user_input.strip())
    return [t for t in jieba.cut_for_search(norm) if t.strip()]


def build_match(user_input: str, mode: str = "or", near: int = 5, *, preview: bool = False) -> str:
    """构造共用的 FTS5 表达式，预览时仅显示逻辑词项。"""
    from .search_expression import compile_expression
    return compile_expression(user_input, mode=mode, near=near, preview=preview)
