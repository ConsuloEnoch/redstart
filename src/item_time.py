"""条目时间标注解析与持久化（每篇文献 0..1 条明确起止日／年）。

与 ``documents.pub_year``（出版年）、``documents.date_display``（书目引用与
Zotero 同步日期）和 ``page_times``（按正文版本隔离的扫描页年代）严格分离。
本模块不改变 ``src.era`` 对 ``pagetime`` 的既有契约。

首期规则（2026-12-25 确认）：
- 仅接受可解析为明确起止日／年的表达，拒绝“清末”“民国初年”“约1930年前后”等
  无明确起止边界的纯原文表达。
- 支持公元前／公元年、年月、精确日、起止区间，以及清代（天命—宣统）、民国（不设
  2021 上限）和日本明治／大正／昭和常见年号；其余年号暂未内置。
- 严格区分 ``gregorian``、``lunar`` 与 ``unspecified``：阴历和未注明历法的传统纪年
  仅归一到年份起止区间，绝不伪造公历月日；同时保留 ``raw_text`` 原文。
- 使用格里高利历 Proleptic Rata Die（复用 ``catalogue_fields._day``）作为整数
  排序与区间相交坐标，支持公元前至公元 9999 年。
"""
from __future__ import annotations

import calendar as _calendar
from collections.abc import Iterable
from dataclasses import dataclass
import json
import re
import sqlite3
from typing import Any

from . import catalogue_fields, era

MAX_RAW_LEN = 120
_HINT = (
    "条目时间须为可解析的明确起止日或年份（例如 1936、1936-03-18、"
    "民国二十五年、公历民国二十五年三月十八日、1936–1938 或公元前221年），"
    "暂不接受“清末”等无明确起止的表达。"
)

# 沿用 era.py 的年号表，但解除民国 2021 年上限以支持当代纪年标注。
_ITEM_ERAS: list[tuple[str, int, int]] = [
    (name, y0, 9999 if name in ("中华民国", "中華民國", "民国", "民國") else y1)
    for name, y0, y1 in era._ERA_SPAN
]
_ERA_NAMES_RE = "|".join(re.escape(name) for name, _, _ in _ITEM_ERAS)
_NUM_CHARS = era._NUM_CHARS
_DYNASTY = era._DYNASTY

_LUNAR_RE = re.compile(r"[农農阴陰夏旧舊][历曆]|[闰閏]|[正冬腊臘]月|月初[一二三四五六七八九十\d]")
_SOLAR_RE = re.compile(r"(?:[公阳陽西新][历曆]|格里[历曆])")
_CAL_STRIP_RE = re.compile(
    r"(?:[（(]\s*(?:[农農阴陰夏旧舊][历曆]|[公阳陽西新][历曆]|格里[历曆])\s*[）)]"
    r"|[农農阴陰夏旧舊][历曆]|[公阳陽西新][历曆]|格里[历曆])"
)
_POS_DIGITS = era._POS_DIGITS


@dataclass(frozen=True)
class ParsedItemTime:
    raw_text: str
    calendar: str
    precision: str
    start_day: int
    end_day: int
    start_iso: str
    end_iso: str


def _format_iso(year: int, month: int | None = None, day: int | None = None) -> str:
    if year < 0:
        head = f"-{abs(year):04d}"
    else:
        head = f"{year:04d}"
    if month is None:
        return head
    if day is None:
        return f"{head}-{month:02d}"
    return f"{head}-{month:02d}-{day:02d}"


def _validate_ymd(year: int, month: int | None, day: int | None, *, raw: str) -> tuple[int, int, str, str]:
    if not (-9998 <= year <= 9999):
        raise ValueError(f"年份超出支持范围（公元前9999年至公元9999年）：{raw}")
    if month is None:
        return (
            catalogue_fields._day(year, 1, 1),
            catalogue_fields._day(year, 12, 31),
            _format_iso(year),
            _format_iso(year),
        )
    if not (1 <= month <= 12):
        raise ValueError(f"月份无效（须为 1–12）：{raw}")
    max_day = _calendar.monthrange(year, month)[1]
    if day is None:
        return (
            catalogue_fields._day(year, month, 1),
            catalogue_fields._day(year, month, max_day),
            _format_iso(year, month),
            _format_iso(year, month),
        )
    if not (1 <= day <= max_day):
        raise ValueError(f"公历日期无效：{raw}")
    rd = catalogue_fields._day(year, month, day)
    iso = _format_iso(year, month, day)
    return rd, rd, iso, iso


def _classify_calendar(raw: str, *, is_reign: bool) -> str:
    compact = "".join(raw.split())
    has_lunar = bool(_LUNAR_RE.search(compact))
    has_solar = bool(_SOLAR_RE.search(compact))
    if has_lunar and has_solar:
        return "unspecified"
    if has_lunar:
        return "lunar"
    if has_solar:
        return "gregorian"
    if is_reign:
        return "unspecified"
    return "gregorian"


def _strip_dynasty(s: str) -> str:
    if s and s[0] in _DYNASTY:
        rest = s[1:]
        if any(rest.startswith(name) for name, _, _ in _ITEM_ERAS):
            return rest
    return s


def _match_item_era(s: str) -> tuple[str, int, str] | None:
    """Match a reign era prefix; raise ValueError when reign year is out of span."""
    for name, y0, y1 in _ITEM_ERAS:
        m = re.match(rf"^{re.escape(name)}\s*({_NUM_CHARS})(?:\s*年)?(.*)$", s)
        if not m:
            continue
        tok = m.group(1).strip()
        n = 1 if tok == "元" else era.cn_num(tok)
        if n is None or n < 1:
            raise ValueError(f"无法解析年号序数：{s}")
        year = y0 + n - 1
        if year > y1:
            span = f"1–{y1 - y0 + 1} 年（{y0}–{y1}）"
            raise ValueError(f"年号“{name}”的合法范围是 {span}：{s}")
        return name, year, m.group(2)
    return None


def _parse_lunar_month_day(rest: str, *, raw: str) -> None:
    """Validate optional month/day tail for non-Gregorian records without inventing solar dates."""
    if not rest:
        return
    m = re.match(
        r"^(?:[闰閏])?(?:正|元|冬|腊|臘|十二|十一|十|[一二三四五六七八九]|\d{1,2})月"
        r"(?:(?:初\s*[一二三四五六七八九十\d]{1,2}|廿[一二三四五六七八九]?|卅[一]?|"
        r"[一二三四五六七八九十]{1,3}|\d{1,2})(?:[日号號])?)?$",
        rest,
    )
    if not m:
        raise ValueError(f"无法解析月日部分：{raw}")


def _parse_gregorian_month_day(rest: str, *, raw: str) -> tuple[int | None, int | None]:
    if not rest:
        return None, None
    m = re.match(
        r"^(正|元|冬|腊|臘|十二|十一|十|[一二三四五六七八九]|\d{1,2})月(.*)$",
        rest,
    )
    if not m:
        raise ValueError(f"无法解析月日部分：{raw}")
    month = era._parse_month(m.group(1))
    if month is None:
        raise ValueError(f"月份无效：{raw}")
    tail = m.group(2)
    if not tail:
        return month, None
    m2 = re.match(r"^(\d{1,2}|[一二三四五六七八九十廿卅]{1,3})[日号號]?$", tail)
    if not m2:
        raise ValueError(f"无法解析日期部分：{raw}")
    day = era._parse_day(m2.group(1))
    if day is None:
        raise ValueError(f"日期无效：{raw}")
    return month, day


def _parse_endpoint(raw: str, *, default_era: str | None = None) -> tuple[ParsedItemTime, str | None]:
    text = raw.strip()
    if not text:
        raise ValueError(_HINT)
    compact = "".join(text.split()).replace("〇", "零")
    if not compact:
        raise ValueError(_HINT)
    stripped = _CAL_STRIP_RE.sub("", compact)
    if not stripped:
        raise ValueError(_HINT)

    # 1. Explicit BCE / CE forms with Arabic digits: 公元前221年, 221 BCE, BCE 221, 1936 CE
    m = re.fullmatch(
        r"(公元前|前|西元前|BCE)\s*(\d{1,4})(?:年(?:(.*))?|[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?",
        stripped,
        re.I,
    )
    if not m:
        m_post = re.fullmatch(r"(\d{1,4})\s*(BCE|CE)", stripped, re.I)
        if m_post:
            era_tag = m_post.group(2).upper()
            year_num = int(m_post.group(1))
            if year_num < 1:
                raise ValueError(f"年份须为正整数：{text}")
            year = 1 - year_num if era_tag == "BCE" else year_num
            cal = _classify_calendar(text, is_reign=False)
            start_day, end_day, s_iso, e_iso = _validate_ymd(year, None, None, raw=text)
            return ParsedItemTime(text, cal, "year", start_day, end_day, s_iso, e_iso), None

    if m:
        year_num = int(m.group(2))
        if year_num < 1:
            raise ValueError(f"公元前年份须为正整数：{text}")
        year = 1 - year_num
        cal = _classify_calendar(text, is_reign=False)
        if m.group(4):
            month = int(m.group(4))
            day = int(m.group(5)) if m.group(5) else None
            if cal != "gregorian":
                month = day = None
        elif m.group(3):
            if cal == "gregorian":
                month, day = _parse_gregorian_month_day(m.group(3), raw=text)
            else:
                _parse_lunar_month_day(m.group(3), raw=text)
                month = day = None
        else:
            month = day = None
        precision = "day" if day is not None else "month" if month is not None else "year"
        start_day, end_day, s_iso, e_iso = _validate_ymd(year, month, day, raw=text)
        return ParsedItemTime(text, cal, precision, start_day, end_day, s_iso, e_iso), None

    # 2. Numeric CE forms: 1936, 1936-03, 1936-03-18, 1936/03/18, 1936.03.18
    ce_body = re.sub(r"^(?:公元|西元|CE)", "", stripped, flags=re.I)
    m = re.fullmatch(r"(\d{1,4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?", ce_body)
    if m:
        year = int(m.group(1))
        if year < 1:
            raise ValueError(f"公元年份须为正整数：{text}")
        cal = _classify_calendar(text, is_reign=False)
        if m.group(2):
            month = int(m.group(2))
            day = int(m.group(3)) if m.group(3) else None
            if cal != "gregorian":
                month = day = None
        else:
            month = day = None
        precision = "day" if day is not None else "month" if month is not None else "year"
        start_day, end_day, s_iso, e_iso = _validate_ymd(year, month, day, raw=text)
        return ParsedItemTime(text, cal, precision, start_day, end_day, s_iso, e_iso), None

    # 3. Chinese year with optional month/day: 1936年3月18日, 一九三六年三月十八日
    m = re.fullmatch(r"(\d{1,4})年(.*)", ce_body)
    if m:
        year = int(m.group(1))
        if year < 1:
            raise ValueError(f"公元年份须为正整数：{text}")
        cal = _classify_calendar(text, is_reign=False)
        if cal == "gregorian":
            month, day = _parse_gregorian_month_day(m.group(2), raw=text)
        else:
            _parse_lunar_month_day(m.group(2), raw=text)
            month = day = None
        precision = "day" if day is not None else "month" if month is not None else "year"
        start_day, end_day, s_iso, e_iso = _validate_ymd(year, month, day, raw=text)
        return ParsedItemTime(text, cal, precision, start_day, end_day, s_iso, e_iso), None

    m = re.fullmatch(r"([一二三四五六七八九零]{3,4})年(.*)", ce_body)
    if m:
        year = int("".join(str(_POS_DIGITS[ch]) for ch in m.group(1)))
        if year < 1:
            raise ValueError(f"公元年份须为正整数：{text}")
        cal = _classify_calendar(text, is_reign=False)
        if cal == "gregorian":
            month, day = _parse_gregorian_month_day(m.group(2), raw=text)
        else:
            _parse_lunar_month_day(m.group(2), raw=text)
            month = day = None
        precision = "day" if day is not None else "month" if month is not None else "year"
        start_day, end_day, s_iso, e_iso = _validate_ymd(year, month, day, raw=text)
        return ParsedItemTime(text, cal, precision, start_day, end_day, s_iso, e_iso), None

    # 4. Traditional reign era: 民国二十五年, 清光绪二十年, 公历民国二十五年三月十八日
    reign_body = _strip_dynasty(stripped)
    hit = _match_item_era(reign_body)
    if hit is None and default_era and re.fullmatch(rf"({_NUM_CHARS})\s*年.*", reign_body):
        hit = _match_item_era(default_era + reign_body)
    if hit is not None:
        era_name, year, rest = hit
        # Reject vague suffixes like 民国初年 / 康熙末年 that didn't match clean month/day.
        cal = _classify_calendar(text, is_reign=True)
        if cal == "gregorian":
            month, day = _parse_gregorian_month_day(rest, raw=text)
        else:
            _parse_lunar_month_day(rest, raw=text)
            month = day = None
        precision = "day" if day is not None else "month" if month is not None else "year"
        start_day, end_day, s_iso, e_iso = _validate_ymd(year, month, day, raw=text)
        return ParsedItemTime(text, cal, precision, start_day, end_day, s_iso, e_iso), era_name

    raise ValueError(_HINT)


def _split_range(text: str) -> tuple[str, str] | None:
    parts = re.split(r"\s*(?:至|到|—+|–+|~|～)\s*", text)
    if len(parts) == 2:
        return parts[0], parts[1]
    if len(parts) > 2:
        raise ValueError(f"时间区间格式无效（只能包含一个起止分隔符）：{text}")
    # Only split ASCII hyphen for explicit spaced ranges or two bare year tokens.
    m = re.fullmatch(r"(.+?)\s+-\s+(.+)", text)
    if m:
        return m.group(1), m.group(2)
    m = re.fullmatch(r"((?:公元前|前)?\d{1,4}年?)-((?:公元前|前)?\d{1,4}年?)", text)
    if m:
        first, second = m.group(1), m.group(2)
        # Preserve YYYY-MM (1936-03) and YYYY-M (1936-3) as year-month dates!
        if (
            not first.endswith("年")
            and not second.endswith("年")
            and re.fullmatch(r"\d{4}", first)
            and re.fullmatch(r"\d{1,2}", second)
        ):
            return None
        return first, second
    return None


def parse_item_time(raw: str) -> ParsedItemTime:
    """Parse one explicit item time string (point or closed range)."""
    if not isinstance(raw, str) or "\0" in raw or "\n" in raw or "\r" in raw:
        raise ValueError("条目时间格式无效。")
    text = raw.strip()
    if not text:
        raise ValueError("条目时间不能为空。")
    if len(text) > MAX_RAW_LEN:
        raise ValueError(f"条目时间长度不能超过 {MAX_RAW_LEN} 个字符。")

    pair = _split_range(text)
    if pair is None:
        parsed, _ = _parse_endpoint(text)
        return parsed

    left_raw, right_raw = pair
    left, left_era = _parse_endpoint(left_raw)
    right, _ = _parse_endpoint(right_raw, default_era=left_era)
    if left.start_day > right.start_day or left.end_day > right.end_day:
        raise ValueError(f"条目时间起止顺序倒置：{text}")
    if left.calendar == right.calendar:
        cal = left.calendar
    else:
        cal = "unspecified"
    return ParsedItemTime(
        raw_text=text,
        calendar=cal,
        precision="range",
        start_day=left.start_day,
        end_day=right.end_day,
        start_iso=left.start_iso,
        end_iso=right.end_iso,
    )


def parse_item_time_filter(raw_from: str = "", raw_to: str = "") -> tuple[int | None, int | None]:
    """Parse optional item time filter bounds into inclusive Rata Die [lo, hi]."""
    lo: int | None = None
    hi: int | None = None
    left = str(raw_from or "").strip()
    right = str(raw_to or "").strip()
    if left:
        if _split_range(left) is not None:
            raise ValueError("条目时间筛选起值请填写单一日期或年份。")
        lo = _parse_endpoint(left)[0].start_day
    if right:
        if _split_range(right) is not None:
            raise ValueError("条目时间筛选止值请填写单一日期或年份。")
        hi = _parse_endpoint(right)[0].end_day
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("条目时间起始不能晚于结束。")
    return lo, hi


def has_table(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_times'"
        ).fetchone()
        is not None
    )


def _row_to_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "rawText": row["raw_text"],
        "calendar": row["calendar"],
        "precision": row["precision"],
        "startDay": int(row["start_day"]),
        "endDay": int(row["end_day"]),
        "startIso": row["start_iso"],
        "endIso": row["end_iso"],
        "source": row["source"],
        "updatedAt": row["updated_at"],
    }


def get_item_time(conn: sqlite3.Connection, doc_id: int) -> dict[str, Any] | None:
    if not has_table(conn):
        return None
    row = conn.execute(
        "SELECT * FROM document_times WHERE document_id=?",
        (doc_id,),
    ).fetchone()
    return _row_to_json(row) if row else None


def get_item_times(conn: sqlite3.Connection, doc_ids: Iterable[int] | None = None) -> dict[int, dict[str, Any]]:
    if not has_table(conn):
        return {}
    if doc_ids is None:
        rows = conn.execute("SELECT * FROM document_times").fetchall()
    else:
        ids = [int(i) for i in doc_ids]
        if not ids:
            return {}
        rows = conn.execute(
            "SELECT * FROM document_times WHERE document_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        ).fetchall()
    return {int(row["document_id"]): _row_to_json(row) for row in rows}


def set_item_time(conn: sqlite3.Connection, doc_id: int, raw_text: str | None) -> dict[str, Any] | None:
    if raw_text is None or (isinstance(raw_text, str) and not raw_text.strip()):
        clear_item_time(conn, doc_id)
        return None
    parsed = parse_item_time(raw_text)
    conn.execute(
        """INSERT INTO document_times(
               document_id, raw_text, calendar, precision,
               start_day, end_day, start_iso, end_iso, source, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,'manual',strftime('%Y-%m-%dT%H:%M:%fZ','now'))
           ON CONFLICT(document_id) DO UPDATE SET
               raw_text=excluded.raw_text,
               calendar=excluded.calendar,
               precision=excluded.precision,
               start_day=excluded.start_day,
               end_day=excluded.end_day,
               start_iso=excluded.start_iso,
               end_iso=excluded.end_iso,
               source='manual',
               updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
           WHERE raw_text IS NOT excluded.raw_text
              OR calendar IS NOT excluded.calendar
              OR precision IS NOT excluded.precision
              OR start_day IS NOT excluded.start_day
              OR end_day IS NOT excluded.end_day
              OR start_iso IS NOT excluded.start_iso
              OR end_iso IS NOT excluded.end_iso""",
        (
            doc_id,
            parsed.raw_text,
            parsed.calendar,
            parsed.precision,
            parsed.start_day,
            parsed.end_day,
            parsed.start_iso,
            parsed.end_iso,
        ),
    )
    return get_item_time(conn, doc_id)


def clear_item_time(conn: sqlite3.Connection, doc_id: int) -> bool:
    cur = conn.execute("DELETE FROM document_times WHERE document_id=?", (doc_id,))
    return cur.rowcount > 0


def matching_doc_ids(conn: sqlite3.Connection, raw_from: str = "", raw_to: str = "") -> set[int]:
    lo, hi = parse_item_time_filter(raw_from, raw_to)
    if lo is None and hi is None:
        return {int(r[0]) for r in conn.execute("SELECT id FROM documents")}
    if not has_table(conn):
        return set()
    where: list[str] = []
    params: list[int] = []
    if hi is not None:
        where.append("start_day <= ?")
        params.append(hi)
    if lo is not None:
        where.append("end_day >= ?")
        params.append(lo)
    sql = "SELECT document_id FROM document_times WHERE " + " AND ".join(where)
    return {int(r[0]) for r in conn.execute(sql, params)}


def sort_doc_ids(conn: sqlite3.Connection, doc_ids: Iterable[int], descending: bool = False) -> list[int]:
    """Sort doc_ids by item time bounds, always keeping unannotated docs last."""
    ids = sorted({int(i) for i in doc_ids})
    if not ids:
        return []
    times = get_item_times(conn, ids)
    present = [i for i in ids if i in times]
    missing = [i for i in ids if i not in times]
    if descending:
        present.sort(key=lambda i: (-times[i]["endDay"], -times[i]["startDay"], i))
    else:
        present.sort(key=lambda i: (times[i]["startDay"], times[i]["endDay"], i))
    return present + missing
