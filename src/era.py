"""纪年换算：中国近现代史常见纪年 ↔ 公元（史料的时间桥梁）。

纯函数零依赖。核心场景：
- 标注侧：pagetime scan 从正文抽到"民國二十五年"→ 换算 1936 存 page_times.year_int
- 出词侧：ai-search prompt 用 year_to_era 提示 LLM 同时给两种写法
- 字段侧：filters.py 把 pub_year 的"清光绪二十年"归一成 1894，再比区间

覆盖范围：
- 中国纪年：民国（含中华民国）／清末民初全段——宣统 光绪 同治 咸丰 道光
  嘉庆 乾隆 雍正 康熙 顺治 崇德 天命
- 日本纪年：明治 大正 昭和（日据时期台湾、满洲材料里常见）
- 朝代前缀：「清光绪二十年」「明万历十年」——剥掉一个前缀字再匹配
- 年序写法：基数一~九、十、廿（=20）、卅（=30）、百；组合十一~十九 /
  二十一~九十九（含廿一、卅一）/ 一百零一~一百零九 / 一百一十~一百九十九；
  **元年**（= 第 1 年）
- 公元：阿拉伯（1931年）与汉字逐位（一九三一年）

**本模块不负责判断"这个年份合不合常理"**：公元年只做 1800–2100 的粗筛
（用来把现代年份和"唐朝"这类词区分开）；纪年则按各自年号的实际起止卡范围
（"光绪三十五年"不存在 → None）。像 pagetime 那种"页面时间必须落在某段
历史区间内"的判断，由调用方自己再筛——pagetime.py 另有自己的 1800–2100 闸门。
"""
from __future__ import annotations

from datetime import date
import re

_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
           "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_VALID = set(_DIGITS) | {"零", "十", "廿", "卅", "百"}

# 纪年表：(名称, 元年, 末年)。元年 = 第 1 年。
# 末年只用来卡范围：「光绪三十五年」不存在，该返回 None 而不是 1909；
# 也防止把「康熙」这类早期年号算成 20 世纪。
# 同一个公元年可能有多个年号（1912 = 民国元年 = 宣统四年 = 大正元年），各记各的。
# 有前缀包含关系的名字，长的必须排在前面（中华民国 → 民国）。
_ERA_SPAN = [
    ("中华民国", 1912, 2021), ("中華民國", 1912, 2021),
    ("民国", 1912, 2021), ("民國", 1912, 2021),
    ("宣统", 1909, 1912), ("宣統", 1909, 1912),
    ("光绪", 1875, 1908), ("光緒", 1875, 1908),
    ("同治", 1862, 1874),
    ("咸丰", 1851, 1861), ("咸豐", 1851, 1861),
    ("道光", 1821, 1850),
    ("嘉庆", 1796, 1820), ("嘉慶", 1796, 1820),
    ("乾隆", 1736, 1795),
    ("雍正", 1723, 1735),
    ("康熙", 1662, 1722),
    ("顺治", 1644, 1661), ("順治", 1644, 1661),
    ("崇德", 1636, 1643),
    ("天命", 1616, 1626),
    # 日本年号（日据时期材料）
    ("昭和", 1926, 1989),
    ("大正", 1912, 1926),
    ("明治", 1868, 1912),
]

# 朝代前缀：史料常写「清光绪二十年」「明万历十年」。只剥**一个**字，
# 而且要求剥完确实紧跟一个已知年号——否则「唐朝」会被剥成「朝」而误判。
_DYNASTY = "清明元宋唐汉漢隋晋晉魏周秦辽遼金"

_NUM_CHARS = r"\d{1,3}|元|[零一两二三四五六七八九十廿卅百]+"


def _strip_dynasty(s: str) -> str:
    """剥掉一个朝代前缀字（仅当其后紧跟已知年号）。"""
    if s and s[0] in _DYNASTY:
        rest = s[1:]
        if any(rest.startswith(era) for era, _, _ in _ERA_SPAN):
            return rest
    return s


def _era_count(tok: str) -> int | None:
    """纪年序数：`元` → 1（元年），其余走 cn_num。"""
    t = tok.strip()
    if t == "元":
        return 1
    return cn_num(t)


def _match_era(s: str):
    """从串首匹配纪年，返回 (公元年, 剩余串)；不匹配或越界返回 None。

    越界（如「光绪三十五年」）返回 None 而不是往下继续找别的年号——
    同一串首已确定是哪个年号，只是年数不合法，再匹配别的只会误判。
    """
    for era, y0, y1 in _ERA_SPAN:
        m = re.match(rf"^{era}\s*({_NUM_CHARS})\s*年", s)
        if not m:
            continue
        n = _era_count(m.group(1))
        if n is None:
            return None
        y = y0 + n - 1
        if not (y0 <= y <= y1):
            return None
        return y, s[m.end():]
    return None


def _digit(s: str) -> int | None:
    """单字个位（一~九/两）；其他返回 None。"""
    return _DIGITS.get(s) if len(s) == 1 else None


def _under_hundred(s: str) -> int | None:
    """0~99 层解析（不含百）：个位 / 十组合 / 廿卅快捷。非法组合（廿卅、十十）返回 None。"""
    if not s or any(ch not in _VALID - {"百"} for ch in s):
        return None
    if s.startswith("廿"):
        tail = _digit(s[1:]) if len(s) > 1 else 0
        return 20 + tail if tail is not None else None
    if s.startswith("卅"):
        tail = _digit(s[1:]) if len(s) > 1 else 0
        return 30 + tail if tail is not None else None
    if "十" in s:
        if s.count("十") > 1:
            return None
        head, _, rest = s.partition("十")
        if head and head not in _DIGITS:
            return None
        if rest and (len(rest) > 1 or rest not in _DIGITS):
            return None
        tens = _DIGITS[head] if head else 1
        ones = _DIGITS[rest] if rest else 0
        return tens * 10 + ones
    if len(s) == 1 and s in _DIGITS:
        return _DIGITS[s]
    return None


def _hundreds(s: str) -> int | None:
    """100~199 层：X百 / X百零Y / X百YZ（尾部允许廿卅，如"一百廿三"=123）。"""
    head, _, rest = s.partition("百")
    if s.count("百") > 1:
        return None
    if head and head not in _DIGITS:
        return None
    hundreds = _DIGITS[head] if head else 1
    rest = rest.lstrip("零")
    if not rest:
        return hundreds * 100
    tail = _under_hundred(rest)
    return hundreds * 100 + tail if tail is not None else None


def cn_num(text: str) -> int | None:
    """汉字/阿拉伯数字解析。支持廿卅快捷、十/百组合、一百零X；无法解析返回 None。"""
    s = text.strip()
    if not s:
        return None
    if s.isdigit():
        n = int(s)
        return n if n < 10000 else None
    if any(ch not in _VALID for ch in s):
        return None
    if "百" in s:
        return _hundreds(s)
    return _under_hundred(s)   # 如"一九三一"（逐位形式）在此返回 None，交给公元分支


def era_to_year(label: str) -> int | None:
    """时间串 → 公元年。支持皇帝年号/民国/日本纪年、公元年（阿拉伯/汉字逐位）。

    "民国二十年"→1931、"民國二十五年"→1936、"清光绪二十年"→1894、
    "昭和二十年"→1945、"康熙元年"→1662、"1931年"→1931、"一九三一年"→1931。
    年号本身越界（"光绪三十五年"）或无法解析返回 None。
    """
    s = _strip_dynasty(label.strip())
    if not s:
        return None

    # 公元年（阿拉伯）：1931 / 1931年 —— 限近现代合理范围
    m = re.match(r"^(\d{4})\s*年?$", s)
    if m:
        y = int(m.group(1))
        return y if 1800 <= y <= 2100 else None

    # 公元年（汉字逐位）：一九三一年 → 1931（"两"不用于逐位年份）
    m = re.match(r"^([一二三四五六七八九零]{3,4})\s*年$", s)
    if m:
        digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                  "六": 6, "七": 7, "八": 8, "九": 9, "零": 0}
        y = int("".join(str(digits[ch]) for ch in m.group(1)))
        return y if 1800 <= y <= 2100 else None

    # 纪年：{era}{num}年（长 era 名在前，防"民国"吞掉"中华民国"前缀）
    # 范围按各年号的实际起止卡（见 _ERA_SPAN），不再统一套 1800–2100——
    # 否则「康熙元年」=1662 这种合法纪年会被 1800 下限误杀。
    hit = _match_era(s)
    return hit[0] if hit else None


def _num_to_cn(n: int) -> str:
    """1~199 → 汉字（year_to_era 辅助；与 cn_num 互逆）。"""
    units = "一二三四五六七八九"
    if 1 <= n <= 9:
        return units[n - 1]
    if n == 10:
        return "十"
    if 11 <= n <= 19:
        return "十" + units[n - 11]
    if 20 <= n <= 99:
        t, o = divmod(n, 10)
        return units[t - 1] + "十" + (units[o - 1] if o else "")
    if n == 100:
        return "一百"
    if 101 <= n <= 109:
        return "一百零" + units[n - 101]
    if 110 <= n <= 199:
        return "一百" + _num_to_cn(n - 100)
    raise ValueError(f"超出范围: {n}")


def year_to_era(year: int) -> str:
    """公元年 → 民国纪年（1931 → "民国二十年"；非民国区间返回原数字串）。"""
    n = year - 1911
    if 1 <= n <= 199:
        return f"民国{_num_to_cn(n)}年"
    return str(year)


# ---------- 年月日解析（v0.3.6：页面时间精确到日 + 范围） ----------

_MONTHS = {"正": 1, "元": 1, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11,
           "十二": 12, "冬": 11, "腊": 12, "臘": 12}
_POS_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
               "六": 6, "七": 7, "八": 8, "九": 9, "零": 0}


def _parse_month(tok: str | None) -> int | None:
    if tok is None:
        return None
    t = tok.strip()
    if t.isdigit():
        return int(t) if 1 <= int(t) <= 12 else None
    return _MONTHS.get(t)


def _parse_day(tok: str | None) -> int | None:
    if tok is None:
        return None
    t = tok.strip()
    n = int(t) if t.isdigit() else cn_num(t)
    return n if n is not None and 1 <= n <= 31 else None


def _mk_date(y: int, mo: int | None, d: int | None):
    """校验并组装 (ISO, 年, 月, 日)；ISO 按精度取 '1931' / '1931-09' / '1931-09-18'。"""
    if not (1800 <= y <= 2100):
        return None
    if mo is not None and not (1 <= mo <= 12):
        return None
    if d is not None and mo is not None:
        try:
            date(y, mo, d)
        except ValueError:
            d = None   # 不产生 2 月 30 日等无效 ISO 日期，保留已知月份
    iso = str(y) + (f"-{mo:02d}" if mo is not None else "") \
        + (f"-{d:02d}" if d is not None else "")
    return iso, y, mo, d


_LUNAR = r"[农農阴陰夏旧舊][历曆]"
_SOLAR = r"(?:[公阳陽西新][历曆]|格里[历曆])"
_MARKER = rf"(?:{_LUNAR}|{_SOLAR})"
_BRACKETED = rf"(?:[（(]\s*{_MARKER}\s*[）)])"
_CALENDAR = rf"(?:{_MARKER}|{_BRACKETED})"
_ERA_NAMES = "|".join(re.escape(name) for name, _, _ in _ERA_SPAN)
# Keep the original month and day even when they cannot be converted. Calendar
# markers may precede the year or occur between the year and month.
TIME_EXPRESSION = re.compile(
    rf"(?:{_CALENDAR}\s*)?"
    rf"(?:清?(?:{_ERA_NAMES})\s*(?:{_NUM_CHARS})|(?:公元|西元)?(?:\d{{4}}|[一二三四五六七八九零〇]{{4}}))\s*年"
    rf"(?:\s*(?:{_CALENDAR}\s*)?(?:[闰閏]\s*)?(?:正|元|冬|腊|臘|[一二三四五六七八九十]{{1,2}}|\d{{1,2}})\s*月"
    r"(?:\s*(?:初\s*[一二三四五六七八九十\d]{1,2}(?:\s*[日号號])?|"
    r"(?:\d{1,2}|[一二三四五六七八九十廿卅]{1,3})\s*[日号號]))?)?"
    rf"(?:\s*{_BRACKETED})?"
)


def calendar_kind(label: str) -> str:
    """Classify a source expression, without inferring a calendar from a reign."""
    compact = "".join(label.split())
    lunar = re.search(rf"{_LUNAR}|[闰閏]|[正冬腊臘]月|月初[一二三四五六七八九十\d]", compact)
    solar = re.search(_SOLAR, compact)
    if lunar:
        return "unspecified" if solar else "lunar"
    if solar:
        return "gregorian"
    if re.search(_ERA_NAMES, compact):
        return "unspecified"
    if re.match(r"(?:公元|西元)?(?:\d{4}|[一二三四五六七八九零〇]{4})(?:年|-|$)", compact):
        return "gregorian"
    return "unspecified"


def era_to_date(label: str):
    """返回 (ISO, 年, 月, 日)，限 1800–2100 年。年号本身只确定年。

    对明确使用公历的日期及通常的四位公元年表示保留有效月日。
    对阴历、闰月及历法不明的纪年仅返回年份，不伪造公历月日。
    """
    s = re.sub(_CALENDAR, "", "".join(label.split())).replace("〇", "零")
    s = _strip_dynasty(re.sub(r"^(公元|西元)", "", s))
    if not s:
        return None

    y: int | None = None
    rest = ""
    m = re.match(r"^(\d{4})年(.*)$", s)
    if m:
        y, rest = int(m.group(1)), m.group(2)
    else:
        m = re.match(r"^([一二三四五六七八九零]{3,4})年(.*)$", s)
        if m:
            y = int("".join(str(_POS_DIGITS[c]) for c in m.group(1)))
            rest = m.group(2)
        else:
            hit = _match_era(s)
            if hit:
                y, rest = hit
    if y is None:
        return None
    if calendar_kind(label) != "gregorian":
        return _mk_date(y, None, None)

    mo = d = None
    m = re.match(r"^(正|元|一|二|三|四|五|六|七|八|九|十|十一|十二|冬|腊|臘|\d{1,2})月(.*)$", rest)
    if m:
        mo = _parse_month(m.group(1))
        if mo is not None:
            rest = m.group(2)
            m2 = re.match(r"^(\d{1,2}|[一二三四五六七八九十廿卅]{1,3})[日号號](.*)$", rest)
            if m2:
                dv = _parse_day(m2.group(1))
                if dv is not None:
                    d = dv
    return _mk_date(y, mo, d)
