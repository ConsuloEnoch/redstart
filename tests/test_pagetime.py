"""页面时间标注 + --year 过滤测试（era 纯函数见 test_era.py）。

覆盖：set/lookup/confirm 流转、scan 正则（含纪年 seed）、llm_fill（MockLLM）、
CSV roundtrip、--year 过滤（FTS/向量两路 + confidence 语义 + snippet 口径）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.base import PageResult
from src.pagetime import (confirm_time, export_times_csv, get_times,
                          import_times_csv, llm_fill, lookup_time, scan_times,
                          set_time)
from src.search import search, search_grouped, search_total


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


# 页面文本：含不同纪年写法（繁简/汉字逐位/公元）
_YEAR_PAGES = {
    1: "張瀾先生年譜。民國二十五年春，任四川大學校長。",
    2: "一九四七年三月，南京國民政府召開會議。",
    3: "光緒三年，川省始辦尊經書院。",
    4: "宣統三年秋，武昌起義爆發。",
    5: "1931年9月，瀋陽事變。",
    6: "此頁無任何時間信息，僅敘事而已。",
}


class EraEngine:
    """按页产出含纪年写法的 OCR 文本（_YEAR_PAGES 顺序）。"""
    name = "mock-era"
    _n = 0

    def ocr_image(self, path):
        self._n += 1
        text = _YEAR_PAGES.get(self._n, "後續頁面內容。")
        return PageResult(text=text, conf=0.99)


def _seed(library: Path) -> int:
    """一本 6 页史料，每页含不同纪年写法；返回 doc_id。"""
    d = library / "consume" / "年譜"
    d.mkdir(parents=True, exist_ok=True)
    for i in range(1, 7):
        (d / f"p{i}.jpg").write_bytes(f"g-{i}".encode())
    ingest(library, EraEngine())
    conn = connect(library / LIB_DB_NAME)
    try:
        return conn.execute("SELECT id FROM documents").fetchone()["id"]
    finally:
        conn.close()


# ---------- set / lookup / confirm 流转 ----------

def test_set_and_lookup(library):
    doc = _seed(library)
    r = set_time(library, doc, 5, 1931, "1931年9月")
    assert r["set"] and r["confidence"] == "confirmed"
    t = lookup_time(library, doc, 5)
    assert t["year_int"] == 1931 and t["time_label"] == "1931年9月"
    assert lookup_time(library, doc, 1) is None


def test_set_year_range_guard(library):
    doc = _seed(library)
    assert set_time(library, doc, 1, 1700)["set"] is False
    assert set_time(library, doc, 1, 2200)["set"] is False


def test_confirm_flow(library):
    doc = _seed(library)
    scan_times(library, doc)                       # 产出 pending 候选
    assert lookup_time(library, doc, 1)["confidence"] == "pending"
    r = confirm_time(library, doc, 1, year=1937)   # 顺带修正年份
    assert r["confirmed"] and r["year_int"] == 1937
    assert lookup_time(library, doc, 1)["confidence"] == "confirmed"
    # 无候选且未给年份 → 失败提示
    bad = confirm_time(library, doc, 6)
    assert bad["confirmed"] is False and "set" in bad["reason"]


# ---------- scan 正则 ----------

def test_scan_extracts_era_years(library):
    doc = _seed(library)
    r = scan_times(library, doc)
    # 5 页有纪年（第 6 页无时间）
    assert r["filled"] == 5
    times = {t["scan_page_no"]: t for t in get_times(library, doc)}
    assert times[1]["year_int"] == 1936   # 民國二十五年
    assert times[2]["year_int"] == 1947   # 一九四七年
    assert times[3]["year_int"] == 1877   # 光緒三年
    assert times[4]["year_int"] == 1911   # 宣統三年
    assert times[5]["year_int"] == 1931   # 1931年
    assert 6 not in times
    assert all(t["confidence"] == "pending" and t["source"] == "regex"
               for t in times.values())
    assert times[1]["time_label"] == "民國二十五年"
    # v0.3.6 日期精度：ISO 零填充，单点页 start=end
    assert times[2]["date_start"] == "1947-03"   # 一九四七年三月
    assert times[5]["date_start"] == "1931-09"   # 1931年9月
    assert times[1]["date_start"] == "1936" and times[1]["date_end"] == "1936"
    assert times[1]["year_end_int"] is None       # 单点 → 无跨年


def test_scan_keeps_confirmed(library):
    doc = _seed(library)
    set_time(library, doc, 1, 1900, "人工修正")    # confirmed
    r = scan_times(library, doc)
    assert r["kept_confirmed"] == 1
    assert lookup_time(library, doc, 1)["year_int"] == 1900  # 未被覆盖


# ---------- 范围提取（v0.3.6：一页多日期取最早~最晚） ----------

_RANGE_TEXT = ("抗戰紀事。一九三七年七月七日盧溝橋事變爆發，"
               "戰事延續多年，至一九四五年八月十五日抗戰勝利。")


class RangeEngine:
    """单页含两个日期（1937-07-07 ~ 1945-08-15）的史料。"""
    name = "mock-range"

    def ocr_image(self, path):
        return PageResult(text=_RANGE_TEXT, conf=0.99)


def _seed_range(library: Path) -> int:
    d = library / "consume" / "戰記"
    d.mkdir(parents=True, exist_ok=True)
    (d / "p1.jpg").write_bytes(b"r-1")
    ingest(library, RangeEngine())
    conn = connect(library / LIB_DB_NAME)
    try:
        return conn.execute("SELECT id FROM documents").fetchone()["id"]
    finally:
        conn.close()


def test_scan_page_with_two_dates_becomes_range(library):
    doc = _seed_range(library)
    r = scan_times(library, doc)
    assert r["filled"] == 1
    t = get_times(library, doc)[0]
    assert t["date_start"] == "1937-07-07" and t["date_end"] == "1945-08-15"
    assert t["year_int"] == 1937 and t["year_end_int"] == 1945
    assert t["time_label"] == "一九三七年七月七日~一九四五年八月十五日"


# ---------- llm_fill ----------

def _llm_json(pages):
    return json.dumps({"pages": pages}, ensure_ascii=False)


def test_llm_fill_fills_unannotated_pages(library):
    doc = _seed(library)
    scan_times(library, doc)   # 1-5 页已有 pending；第 6 页无
    from src.llm.mock import MockLLM
    m = MockLLM([_llm_json([{"page_no": 6, "date_start": "1948-03"}])])
    r = llm_fill(library, doc, m)
    assert r["filled"] == 1 and r["skipped"] == 0
    t = lookup_time(library, doc, 6)
    assert t["year_int"] == 1948 and t["source"] == "llm"
    assert t["date_start"] == "1948-03"       # date_end 缺省 = 单点
    assert t["confidence"] == "pending"          # LLM 结果也是 pending
    assert m.calls[0]["json_mode"] is True


def test_llm_fill_skips_bad_json_batch(library):
    doc = _seed(library)
    from src.llm.mock import MockLLM
    m = MockLLM(["不是JSON", "还是不是"])         # 两次都坏 → 跳批不中断
    r = llm_fill(library, doc, m)
    assert r["filled"] == 0 and r["skipped"] == 6
    assert len(m.calls) == 2                       # 首次 + 修正 1 次


def test_llm_fill_rejects_out_of_range(library):
    doc = _seed(library)
    from src.llm.mock import MockLLM
    m = MockLLM([_llm_json([{"page_no": 6, "date_start": "9999"}])])
    r = llm_fill(library, doc, m)
    assert r["filled"] == 0                        # 越界年份拒绝落库
    assert lookup_time(library, doc, 6) is None


# ---------- CSV roundtrip ----------

def test_csv_roundtrip(library):
    doc = _seed(library)
    scan_times(library, doc)
    path = export_times_csv(library, doc)
    content = Path(path).read_text(encoding="utf-8-sig")
    # 模拟表格编辑：把第 1 页年份改成 1937
    content = content.replace("1,1936", "1,1937")
    fixed = Path(path).with_name("edited.csv")
    fixed.write_text(content, encoding="utf-8-sig")
    r = import_times_csv(library, doc, fixed)
    assert r["imported"] == 5
    assert lookup_time(library, doc, 1)["year_int"] == 1937


# ---------- --year 过滤（FTS 路） ----------

def test_year_filter_excludes_unannotated(library):
    doc = _seed(library)
    scan_times(library, doc)
    # 命中词"年譜"在第 1 页（1936）；1930-1940 范围内 → 命中
    rows = search(library, "年譜", year=(1930, 1940))
    assert len(rows) == 1 and rows[0]["page_no"] == 1
    # 范围外（1890-1900）→ 排除
    rows2 = search(library, "年譜", year=(1890, 1900))
    assert rows2 == []


def test_year_filter_confidence_semantics(library):
    """默认含 pending；confirmed_only 时 pending 页被排除。"""
    doc = _seed(library)
    scan_times(library, doc)                          # 第 1 页 pending 1936
    assert search(library, "年譜", year=(1936, 1936))       # 默认：pending 命中
    assert not search(library, "年譜", year=(1936, 1936),
                      confirmed_only=True)             # confirmed-only：pending 排除
    confirm_time(library, doc, 1)
    assert search(library, "年譜", year=(1936, 1936),
                  confirmed_only=True)                 # 确认后命中


def test_year_filter_grouped_and_total(library):
    doc = _seed(library)
    scan_times(library, doc)
    rows, total = search_grouped(library, "國民政府", year=(1940, 1950))
    assert total == 1 and rows[0]["doc_id"] == doc
    assert search_total(library, "國民政府", year=(1870, 1880)) == 0


def test_year_filter_interval_overlap(library):
    """区间相交：页面区间 1937-1945 与查询区间有交集即命中（v0.3.6）。"""
    doc = _seed_range(library)
    scan_times(library, doc)                       # 第 1 页 = 1937~1945 范围页
    # 查询区间落在页面范围内部 → 相交命中
    assert len(search(library, "抗戰", year=(1940, 1940))) == 1
    # 查询区间与页面范围首尾相接（边界年）→ 命中
    assert len(search(library, "抗戰", year=(1945, 1946))) == 1
    # 查询区间完全在范围外 → 排除
    assert search(library, "抗戰", year=(1950, 1960)) == []
    assert search(library, "抗戰", year=(1930, 1936)) == []


def test_year_filter_snippet_same_scope(library):
    """snippet 子查询与聚合同口径：year 过滤下片段来自范围内页。"""
    doc = _seed(library)
    scan_times(library, doc)
    # or 查询「民國 南京」：第 1 页命中"民國"（1936），第 2 页命中"南京"（1947）
    # 限定 1940-1950 → 只第 2 页命中，snippet 必须来自第 2 页（含"南京"/"國民政府"）
    rows, _ = search_grouped(library, "民國 南京", year=(1940, 1950))
    assert len(rows) == 1 and rows[0]["hits"] == 1
    snippet = rows[0]["snippet"] or ""
    assert "南京" in snippet or "國民政府" in snippet
    # 不限年份 → 两页都命中（对照）
    rows_all, _ = search_grouped(library, "民國 南京")
    assert rows_all[0]["hits"] == 2


# ---------- --year 过滤（向量路） ----------

def test_year_filter_semantic_search(library):
    doc = _seed(library)
    scan_times(library, doc)
    from src.vectors import MockEmbedder, embed_missing, semantic_search
    embed_missing(library, MockEmbedder())
    emb = MockEmbedder()
    # 全部 6 页中，1930-1940 范围内的页只有第 1/5 页 → 向量候选集只剩它们
    hits = semantic_search(library, "年譜 內容", embedder=emb, top_k=10,
                           year=(1930, 1940))
    page_nos = {h["page_no"] for h in hits}
    assert page_nos <= {1, 5}                    # 不含范围外页
    # confirmed_only 排除 pending（全部 pending → 空）
    assert semantic_search(library, "年譜", embedder=emb, top_k=10,
                           year=(1930, 1940), confirmed_only=True) == []


# ---------- --year 参数解析（CLI 层） ----------

def test_parse_year():
    from src.cli import _parse_year
    assert _parse_year(None) is None
    assert _parse_year("1937") == (1937, 1937)
    assert _parse_year("1930-1940") == (1930, 1940)
    assert _parse_year("1940-1930") == (1930, 1940)   # 自动交换
    assert _parse_year("1930–1940") == (1930, 1940)   # 全角连接号
    with pytest.raises(SystemExit):
        _parse_year("abc")
    with pytest.raises(SystemExit):
        _parse_year("19-40")


def test_parse_year_open_ended():
    """开口区间（GUI 字段构建器的「大于/小于」要能复制成 CLI）。"""
    from src.cli import _YEAR_MAX, _YEAR_MIN, _parse_year
    assert _parse_year("-1900") == (_YEAR_MIN, 1900)     # 早于等于 1900
    assert _parse_year("1940-") == (1940, _YEAR_MAX)     # 1940 及以后
    assert _parse_year(" -1900 ") == (_YEAR_MIN, 1900)   # 容忍空格
    with pytest.raises(SystemExit):
        _parse_year("-")                                 # 两端都空 = 无意义
