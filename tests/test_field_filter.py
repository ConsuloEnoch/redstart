"""v0.4 字段检索测试（src/filters.py）。

这里只测**业务层**：DocFilter 的匹配语义、resolve_doc_ids 的交集/短路、
explain_filter 的逐条件统计、parse_pub_year 的纪年换算。
CLI 参数 → DocFilter 的映射由 test_cli_v03.py 覆盖，SQL 侧由 test_field_filter.py
的 test_filter_parity 兜底（字段条件折叠成 doc_ids 后与 _filter_sql 结果一致）。

覆盖要点（对应评审意见）：
- 四种操作符每条件独立（不是全局开关）
- 简繁归一互通（「申报」能搜到「申報」）
- NULL 列值语义：contains/eq/prefix 不命中，not 命中
- 空结果必须返回 [] 而不是 None（否则 SQL 变成 d.id IN () 语法错误）
- 与 search 三入口 / semantic_search 的口径一致（parity）
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.filters import (DocFilter, FieldCond, field_coverage,
                         explain_filter, parse_pub_year, resolve_doc_ids)


@pytest.fixture()
def conn(tmp_path: Path):
    """带 6 本文献的连接（直接插 SQL，不走 OCR，快）。"""
    lib = tmp_path / "合成资料库"
    c, ran = init_library(lib)
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    rows = [
        # id, title, author, publisher, pub_place, pub_year, isbn, archive, identifier
        (1, "申報剪報", "張瀾", "商務印書館", "上海", "1948", "978-7-101-05566-3",
         "上海圖書館", "A-001"),
        (2, "申报年鉴", "龙显昭", "中华书局", "北京", "民国三十七年", None,
         None, None),
        (3, "二二八事件檔案彙編", None, None, None, None, None, None, None),
        (4, "臺灣日日新報", "陳儀", "臺灣總督府", "臺北", "1912", "9787101055663",
         "國史館", "B-002"),
        (5, "華北農業試驗場報告", "龍顯昭", "華北農事試驗場", "北平", "1936", None,
         "中國第二歷史檔案館", "C-003"),
        (6, "抗戰文獻輯存", "張瀾", None, "重慶", "光绪三十一年", None, None, "D-004"),
    ]
    c.executemany(
        "INSERT INTO documents(id, title, author, publisher, pub_place, pub_year,"
        " isbn, source_archive, identifier) VALUES (?,?,?,?,?,?,?,?,?)", rows)
    c.commit()
    yield c
    c.close()


def _ids(c, f, doc_ids=None):
    return resolve_doc_ids(c, f, doc_ids)


# ---------- 基本语义 ----------

def test_empty_filter_returns_none(conn):
    """无条件 → None（不加 SQL 条件），传入的 doc_ids 原样透传。"""
    assert _ids(conn, None) is None
    assert _ids(conn, DocFilter()) is None
    assert _ids(conn, None, [1, 2]) == [1, 2]
    assert _ids(conn, DocFilter(), [3]) == [3]


def test_contains_t2s_both_directions(conn):
    """简繁互通：查询简体/繁体都能命中另一侧的馆藏题名。"""
    assert _ids(conn, DocFilter((FieldCond("title", "申报"),))) == [1, 2]
    assert _ids(conn, DocFilter((FieldCond("title", "申報"),))) == [1, 2]


def test_op_not_includes_null(conn):
    """not 对 NULL 算命中（「没有作者」确实「不包含某作者」）。"""
    ids = _ids(conn, DocFilter((FieldCond("author", "張瀾", "not"),)))
    assert ids == [2, 3, 4, 5]          # 3 号 author 为 NULL → 命中


def test_null_never_hits_positive_ops(conn):
    """contains/eq/prefix 对 NULL 一律不命中。"""
    for op in ("contains", "eq", "prefix"):
        assert 3 not in (_ids(conn, DocFilter((FieldCond("author", "張", op),))) or [])


def test_op_eq_and_prefix(conn):
    assert _ids(conn, DocFilter((FieldCond("title", "申報剪報", "eq"),))) == [1]
    assert _ids(conn, DocFilter((FieldCond("title", "申報", "eq"),))) == []
    assert _ids(conn, DocFilter((FieldCond("title", "申報", "prefix"),))) == [1, 2]
    assert _ids(conn, DocFilter((FieldCond("archive", "上海", "prefix"),))) == [1]


def test_ops_are_per_condition(conn):
    """操作符每条件独立：题名包含「報」且责任者不包含「張瀾」。"""
    f = DocFilter((FieldCond("title", "報"), FieldCond("author", "張瀾", "not")))
    # 1 号 author=張瀾 被排除；3/6 号题名无「報」；5 号「…報告」含報但作者是龍顯昭
    assert _ids(conn, f) == [2, 4, 5]


def test_multi_cond_is_and(conn):
    f = DocFilter((FieldCond("author", "張瀾"), FieldCond("pub_place", "上海")))
    assert _ids(conn, f) == [1]
    f2 = DocFilter((FieldCond("author", "張瀾"), FieldCond("pub_place", "北平")))
    assert _ids(conn, f2) == []


def test_intersect_with_doc_ids(conn):
    f = DocFilter((FieldCond("author", "張瀾"),))
    assert _ids(conn, f, [1, 6]) == [1, 6]
    assert _ids(conn, f, [2, 3]) == []
    assert _ids(conn, f, [1, 2]) == [1]


def test_empty_result_is_empty_list_not_none(conn):
    """空集必须返回 [] —— 否则调用方拼出 `d.id IN ()` 语法错误。"""
    ids = _ids(conn, DocFilter((FieldCond("title", "绝对不存在的书名"),)))
    assert ids == [] and ids is not None


# ---------- 出版年 / ISBN ----------

def test_parse_pub_year_arabic_and_era():
    assert parse_pub_year("1948") == 1948
    assert parse_pub_year(" 1948 ") == 1948
    assert parse_pub_year(None) is None
    assert parse_pub_year("") is None
    assert parse_pub_year("查不到") is None      # 解析不出 → None，不当 0 年
    assert parse_pub_year("民国三十七年") == 1948   # 民国+1911
    assert parse_pub_year("光绪三十一年") == 1905


def test_parse_pub_year_eras_extended():
    """v0.4 起的纪年覆盖：朝代前缀 / 清末民初全段 / 日本年号 / 元年。"""
    assert parse_pub_year("清光绪二十年") == 1894        # 带朝代前缀（原 bug）
    assert parse_pub_year("清光緒二十年") == 1894        # 繁体 + 前缀
    assert parse_pub_year("民国元年") == 1912            # 元年 = 第 1 年
    assert parse_pub_year("民國六十五年") == 1976
    assert parse_pub_year("咸丰十一年") == 1861          # 清末全段
    assert parse_pub_year("宣统三年") == 1911
    assert parse_pub_year("昭和二十年") == 1945          # 日据时期材料
    assert parse_pub_year("康熙元年") == 1662
    assert parse_pub_year("光绪三十五年") is None        # 年号越界 ≠ 1909


def test_pub_year_range_and_era_rows(conn):
    """区间过滤对阿拉伯年与纪年写法都生效（都先 parse 成公元年）。"""
    f = DocFilter(pub_year_from=1940, pub_year_to=1949)
    assert _ids(conn, f) == [1, 2]          # 2 号写的是「民国三十七年」=1948
    assert _ids(conn, DocFilter(pub_year_from=1900, pub_year_to=1919)) == [4, 6]
    assert _ids(conn, DocFilter(pub_year_to=1935)) == [4, 6]   # 1912 / 光绪31年=1905


def test_pub_year_excludes_unfilled(conn):
    """pub_year 为 NULL 的文献在区间过滤下必须被排除（不是当成 0 年命中下限）。"""
    assert 3 not in _ids(conn, DocFilter(pub_year_from=1800, pub_year_to=2000))


def test_isbn_ignores_separators(conn):
    f = DocFilter(isbn="9787101055663")
    assert _ids(conn, f) == [1, 4]          # 1 号带连字符，4 号不带
    assert _ids(conn, DocFilter(isbn="978-7-101-05566-3")) == [1, 4]


# ---------- explain / coverage ----------

def test_explain_steps_and_final(conn):
    f = DocFilter((FieldCond("title", "報"), FieldCond("author", "張瀾", "not")))
    ex = explain_filter(conn, f)
    assert ex["total_docs"] == 6
    assert [s["field"] for s in ex["steps"]] == ["title", "author"]
    # 含「報」：1/2/4/5（3、6 无）；再排除 author=張瀾 的 1 号
    assert [s["matched"] for s in ex["steps"]] == [4, 3]
    assert [s["removed"] for s in ex["steps"]] == [2, 1]
    assert ex["final_ids"] == [2, 4, 5]
    assert ex["doc_ids_given"] is None
    assert ex["overlap_with_doc_ids"] is None


def test_explain_overlap_with_doc_ids(conn):
    f = DocFilter((FieldCond("author", "張瀾"),))
    ex = explain_filter(conn, f, doc_ids=[1, 2])
    assert ex["final_ids"] == [1, 6]
    assert ex["doc_ids_given"] == [1, 2]
    assert ex["overlap_with_doc_ids"] == [1]


def test_explain_empty_filter(conn):
    ex = explain_filter(conn, None)
    assert ex["steps"] == []
    assert ex["final_ids"] == [1, 2, 3, 4, 5, 6]


def test_explain_matches_resolve(conn):
    """explain 的 final_ids 必须与 resolve_doc_ids 完全一致，否则诊断会骗人。"""
    for f in (DocFilter((FieldCond("author", "龍"),)),
              DocFilter((FieldCond("title", "報"), FieldCond("pub_place", "北"))),
              DocFilter(pub_year_from=1930, pub_year_to=1940),
              DocFilter(isbn="9787101055663")):
        assert explain_filter(conn, f)["final_ids"] == _ids(conn, f)


def test_field_coverage(conn):
    cov = field_coverage(conn)
    assert cov["_total"] == 6
    assert cov["title"] == 6
    assert cov["author"] == 5          # 3 号无作者
    assert cov["pub_year"] == 5        # 3 号无出版年
    assert cov["isbn"] == 2
    assert cov["archive"] == 3


# ---------- 与 search 的口径一致（parity） ----------

def test_filter_parity_with_search(conn, tmp_path):
    """字段条件折叠成 doc_ids 后，与 search 直接传 doc_ids 的结果一致。

    filters 走 Python 侧归一，_filter_sql 走 SQL；这条测试防止两条路漂移。
    """
    from src.search import search

    lib = tmp_path / "合成资料库"
    from src.textnorm import prepare_for_index   # 与 ingest 同口径：先归一再分词
    for did, text in ((1, "申報剪報 上海市面金融行情"),
                      (2, "年鉴 小麦推广"),
                      (3, "二二八事件檔案 處置"),
                      (6, "抗戰文獻 申報轉載")):      # 6 号作者也是張瀾，应被召回
        norm, seg = prepare_for_index(text)
        conn.execute("INSERT INTO pages(document_id, page_no, ocr_status,"
                     " ocr_text, ocr_text_norm, ocr_text_seg, ocr_conf) "
                     "VALUES (?,1,'done',?,?,?,0.99)", (did, text, norm, seg))
    conn.commit()
    from src.fts import fts_rebuild      # 直接插 pages 不走 OCR 流水线，要手工同步 FTS
    fts_rebuild(str(lib))

    f = DocFilter((FieldCond("author", "張瀾"),))
    ids = _ids(conn, f)
    assert ids == [1, 6]                       # 两本作者都是張瀾
    rows = search(str(lib), "申報", doc_ids=ids, fields=None)
    assert {r["doc_id"] for r in rows} == {1, 6}
    # 带字段条件直接搜，结果必须与「先折叠成 doc_ids 再搜」一致
    rows2 = search(str(lib), "申報", fields=f)
    assert [r["doc_id"] for r in rows2] == [r["doc_id"] for r in rows]
    # 不带字段条件时 2 号（作者龙显昭）不该被作者条件误伤——反证字段确实生效
    assert set(ids) < {1, 2, 3, 4, 5, 6}


def test_filter_parity_empty_shortcircuits(conn, tmp_path):
    """字段条件筛空时，search 必须返回 [] 而不是抛 SQL 语法错误。"""
    from src.search import search

    lib = tmp_path / "合成资料库"
    f = DocFilter((FieldCond("title", "绝对不存在的书名"),))
    assert search(str(lib), "申報", fields=f) == []


# ---------- 参数校验 ----------

def test_unknown_field_or_op_raises():
    with pytest.raises(ValueError):
        FieldCond("不存在的字段", "x")
    with pytest.raises(ValueError):
        FieldCond("title", "x", "like")     # 没有 LIKE，避免 SQL 注入面


def test_column_mapping():
    """archive 映射到 source_archive（GUI 字段名与列名不是一个名字）。"""
    assert FieldCond("archive", "x").column == "source_archive"
    assert FieldCond("title", "x").column == "title"


# ---------- CLI 参数 ↔ DocFilter 映射（24 条）----------
#
# 回归背景：--author-exact 曾把条件静默丢掉——_FIELD_ARG_MAP 按 op 键拼属性名
# 得到 "author_eq"，而 argparse 按旗标文本生成的是 "author_exact"，两者对不上时
# getattr(args, attr, None) 恒为 None，参数等于没传（不报错、不命中，最难发现）。
# 所以这里必须同时钉死「解析器里真的有这个属性」和「赋值后真的变成对应条件」。

def test_field_args_exist_in_argparser():
    """24 条 --xxx 参数必须真的挂在解析器上，属性名与 _FIELD_ARG_MAP 一致。"""
    import argparse

    from src.cli import _add_field_args, _FIELD_ARG_MAP

    ap = argparse.ArgumentParser()
    _add_field_args(ap)
    dests = {a.dest for a in ap._actions}
    missing = [attr for attr, _, _ in _FIELD_ARG_MAP if attr not in dests]
    assert not missing, f"这些字段参数的属性名在解析器里不存在（会被静默忽略）: {missing}"


def test_field_arg_map_is_complete_24():
    from src.cli import _FIELD_ARG_MAP, _FIELD_OPS, _FIELD_SPECS
    assert len(_FIELD_ARG_MAP) == len(_FIELD_SPECS) * len(_FIELD_OPS) == 24
    assert len({a for a, _, _ in _FIELD_ARG_MAP}) == 24        # 无重名
    for fld, _ in _FIELD_SPECS:
        ops = {op for a, f, op in _FIELD_ARG_MAP if f == fld}
        assert ops == {op for op, _, _ in _FIELD_OPS}, f"{fld} 缺操作符"


@pytest.mark.parametrize("attr,field,op", [
    ("title", "title", "contains"),
    ("author", "author", "contains"),
    ("author_exact", "author", "eq"),
    ("author_not", "author", "not"),
    ("author_prefix", "author", "prefix"),
    ("pub_place_exact", "pub_place", "eq"),
    ("archive_exact", "archive", "eq"),
    ("identifier_prefix", "identifier", "prefix"),
])
def test_build_doc_filter_maps_attr(attr, field, op):
    """每个属性名赋值后都要真的产出对应 (field, op) 条件。"""
    from types import SimpleNamespace

    from src.cli import _build_doc_filter

    f = _build_doc_filter(SimpleNamespace(**{attr: "值"}))
    assert f is not None, f"{attr} 没有产出任何条件（被静默忽略）"
    c = f.conds[0]
    assert (c.field, c.op) == (field, op)


def test_build_doc_filter_empty_returns_none():
    """一条字段条件都没有 → None（保持既有行为，不给 SQL 加空条件）。"""
    from types import SimpleNamespace

    from src.cli import _build_doc_filter

    assert _build_doc_filter(SimpleNamespace()) is None


def test_build_doc_filter_pub_year_and_isbn():
    """数值/ISBN 走的是另外两支，同样要能落到 DocFilter 上。"""
    from types import SimpleNamespace

    from src.cli import _YEAR_MAX, _YEAR_MIN, _build_doc_filter

    f = _build_doc_filter(SimpleNamespace(pub_year="-1900"))
    assert (f.pub_year_from, f.pub_year_to) == (_YEAR_MIN, 1900)
    f = _build_doc_filter(SimpleNamespace(isbn="978-7-101-05566-3"))
    assert f.isbn == "978-7-101-05566-3"
