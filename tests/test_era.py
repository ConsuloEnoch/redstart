"""纪年换算测试：era.py 纯函数（cn_num 边界 / era_to_year / year_to_era）。"""
from __future__ import annotations

import pytest

from src.era import calendar_kind, cn_num, era_to_date, era_to_year, year_to_era


# ---------- cn_num：汉字数字边界（审阅问题 4 全覆盖） ----------

@pytest.mark.parametrize("text,expect", [
    ("一", 1), ("九", 9), ("两", 2),
    ("10", 10), ("99", 99), ("1931", 1931),
    ("十", 10), ("十一", 11), ("十九", 19),
    ("二十", 20), ("二十一", 21), ("二十九", 29), ("九十九", 99),
    ("廿", 20), ("廿一", 21), ("廿八", 28),
    ("卅", 30), ("卅一", 31), ("卅八", 38),
    ("一百", 100), ("一百零一", 101), ("一百零九", 109),
    ("一百一十", 110), ("一百二十三", 123), ("一百九十九", 199),
])
def test_cn_num_boundaries(text, expect):
    assert cn_num(text) == expect


@pytest.mark.parametrize("text", ["", "  ", "abc", "十甲", "一九三一", "廿卅", "百百"])
def test_cn_num_unparseable(text):
    assert cn_num(text) is None


def test_cn_num_1931_style_not_decimal():
    """逐位年份（一九三一）不是十进制组合——cn_num 应拒绝（era_to_year 单独处理）。"""
    assert cn_num("一九三一") is None


# ---------- era_to_year ----------

@pytest.mark.parametrize("label,expect", [
    ("民国二十年", 1931), ("民國二十五年", 1936), ("民国元年", 1912),  # 元年 = 第 1 年
    ("民國元年", 1912),
    ("民国卅八年", 1949), ("民国一百零一年", 2012), ("民国一百一十年", 2021),
    ("中华民国三十六年", 1947), ("中華民國三十六年", 1947),
    ("光緒三年", 1877), ("光绪三年", 1877), ("宣統三年", 1911), ("宣统元年", 1909),
    ("宣统四年", 1912),                       # 1912 = 民国元年 = 宣统四年
    ("1931年", 1931), ("1931", 1931), ("一九三一年", 1931), ("一九四七年", 1947),
    ("民國 二十 年", 1931),   # OCR 噪声空格容错（era 后空格合法）
])
def test_era_to_year(label, expect):
    assert era_to_year(label) == expect


@pytest.mark.parametrize("label,expect", [
    # 朝代前缀：「清光绪二十年」——剥一个字再匹配（要求剥完确实是年号）
    ("清光绪二十年", 1894), ("清光緒二十年", 1894),
    ("清宣统三年", 1911), ("清宣統三年", 1911), ("清康熙元年", 1662),
    # 清末民初全段（之前只认 民国/光绪/宣统）
    ("同治元年", 1862), ("咸豐十一年", 1861), ("咸丰十一年", 1861),
    ("道光三十年", 1850), ("嘉慶二十五年", 1820), ("嘉庆二十五年", 1820),
    ("乾隆六十年", 1795), ("雍正十三年", 1735),
    ("康熙元年", 1662), ("康熙六十一年", 1722), ("清康熙六十一年", 1722),
    ("順治十八年", 1661), ("顺治十八年", 1661),
    ("崇德元年", 1636), ("崇德八年", 1643), ("天命元年", 1616), ("天命十一年", 1626),
    # 日本年号（日据时期材料）
    ("明治元年", 1868), ("明治四十五年", 1912),
    ("大正元年", 1912), ("大正十五年", 1926),
    ("昭和元年", 1926), ("昭和二十年", 1945), ("昭和六十四年", 1989),
])
def test_era_to_year_eras_and_dynasty_prefix(label, expect):
    assert era_to_year(label) == expect


@pytest.mark.parametrize("label", ["", "唐朝", "民国", "二〇三一年", "1799年", "2200年"])
def test_era_to_year_unparseable(label):
    assert era_to_year(label) is None


def test_era_to_year_range_guard():
    """年号越界（年数超出该年号实际在位区间）→ None，而不是外推到别的年份。"""
    assert era_to_year("民国一百五十年") is None    # 2061 超出民国上限
    assert era_to_year("光绪三十五年") is None      # 光绪只到三十四年（1908）
    assert era_to_year("康熙六十二年") is None      # 康熙只到六十一年（1722）
    assert era_to_year("昭和六十五年") is None      # 昭和只到六十四年（1989）
    assert era_to_year("1799年") is None            # 公元早于 1800
    assert era_to_year("2150年") is None            # 公元晚于 2100


def test_era_to_year_keeps_modern_window():
    """放宽纪年范围后，公元年的 1800–2100 粗筛不受影响（与 pagetime 闸门一致）。"""
    assert era_to_year("1799年") is None
    assert era_to_year("1800年") == 1800
    assert era_to_year("2100年") == 2100


# ---------- year_to_era ----------

@pytest.mark.parametrize("year,expect", [
    (1931, "民国二十年"), (1912, "民国元年"[:0] + "民国一年"), (1949, "民国三十八年"),
    (2012, "民国一百零一年"), (1911, "1911"), (1890, "1890"),
])
def test_year_to_era(year, expect):
    assert year_to_era(year) == expect


def test_roundtrip():
    for y in (1912, 1931, 1936, 1949, 2000):
        assert era_to_year(year_to_era(y)) == y


# ---------- era_to_date（v0.3.6：年月日精度 ISO） ----------

@pytest.mark.parametrize("label,expect", [
    # 精度随原文：年 / 年月 / 年月日
    ("光緒三年", "1877"), ("民國二十五年", "1936"),
    ("公历民國二十五年三月", "1936-03"), ("一九四七年三月", "1947-03"),
    ("1931年9月", "1931-09"), ("1931年9月18日", "1931-09-18"),
    ("宣統三年（陽曆）三月十二日", "1911-03-12"),
    # 元年 = 第 1 年；朝代前缀先剥再匹配
    ("民國元年", "1912"), ("宣统元年", "1909"), ("清光绪二十年公历三月", "1894-03"),
    ("清宣統三年三月十二日（公曆）", "1911-03-12"), ("一九三一年", "1931"),
    ("民國二十五年公曆元月", "1936-01"), ("公历民國二十五年三月十八日", "1936-03-18"),
    ("1947年2月29日", "1947-02"), ("1948年2月29日", "1948-02-29"),
    ("公元1936年4月31日", "1936-04"),
    ("一九三七年七月廿八日", "1937-07-28"),
    # 残尾（季节）忽略；阿拉伯月日零填充保证字典序=时间序
    ("民國二十五年春", "1936"), ("1931年9月8日", "1931-09-08"),
])
def test_era_to_date(label, expect):
    assert era_to_date(label)[0] == expect


@pytest.mark.parametrize("label,year,kind", [
    ("民國二十五年三月", 1936, "unspecified"),
    ("清宣統三年三月十二日", 1911, "unspecified"),
    ("宣統三年三月十二日", 1911, "unspecified"),
    ("清光绪二十年三月", 1894, "unspecified"),
    ("民國二十五年三月十八日", 1936, "unspecified"),
    ("明治四年五月七日", 1871, "unspecified"),
    ("民國二十五年元月", 1936, "unspecified"),
    ("民國二十五年正月", 1936, "lunar"),
    ("民國二十五年冬月", 1936, "lunar"),
    ("民國二十五年臘月", 1936, "lunar"),
    ("农历1936年二月廿一日", 1936, "lunar"),
    ("1936年閏三月初三", 1936, "lunar"),
    ("光緒三年陰曆七月", 1877, "lunar"),
])
def test_non_gregorian_dates_keep_year_only(label, year, kind):
    assert calendar_kind(label) == kind
    assert era_to_date(label) == (str(year), year, None, None)


@pytest.mark.parametrize("label", [
    "", "唐朝", "民國", "民國一百五十年",   # 年份无法解析/越界
    "1931年13月",                          # 月超界 → 降级为仅年
    "民國二十五年阳历三月卅二日",          # 日超界 → 降级为年月
])
def test_era_to_date_degrades_or_none(label):
    """月/日非法时降级到可解析精度；年份本身不可解析返回 None。"""
    r = era_to_date(label)
    if label in ("", "唐朝", "民國", "民國一百五十年"):
        assert r is None
    elif label == "1931年13月":
        assert r[0] == "1931"                    # 月非法 → 当作无月
    else:
        assert r[0] == "1936-03"                 # 日非法 → 保留年月
