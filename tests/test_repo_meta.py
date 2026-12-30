"""v0.4 repo 元数据 / 源文件路径测试。

P0-4 把 cli.py 里的 _apply_meta 上提到 repo.apply_meta（GUI 的 metadata 表单
要用同一条路径），并新增 list_source_files / find_source_file。
这里锁住行为，防止 GUI 接进来时才发现和 CLI 不一致。

覆盖：
- apply_meta 只写白名单列、值为 None 不改、值为 "" 清空、写 meta_source
- 遗留三列（source_archive / identifier / date_display）与常规列走同一条 UPDATE
- 无有效字段时返回 [] 且不产生 UPDATE（不刷 updated_at）
- list_source_files 的 role 优先排序 + 多卷册缺口仍在（只按 role/id 排序）
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.repo import (META_FIELDS, META_FIELDS_ALL, apply_meta,
                      find_source_file, list_source_files)


@pytest.fixture()
def conn(tmp_path: Path):
    lib = tmp_path / "合成资料库"
    c, ran = init_library(lib)
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    c.execute("INSERT INTO documents(id, title) VALUES (1, '原文标题')")
    # content_hash 是 UNIQUE NOT NULL，测试里给占位值即可
    c.execute("INSERT INTO files(document_id, role, file_path, content_hash)"
              " VALUES (1,'derived','storage/derived/1/p1.txt','h-derived-1')")
    c.execute("INSERT INTO files(document_id, role, file_path, content_hash)"
              " VALUES (1,'original','storage/originals/1/a.pdf','h-original-1')")
    c.commit()
    yield c
    c.close()


def _get(c, col: str, doc_id: int = 1):
    return c.execute(f"SELECT {col} FROM documents WHERE id=?", (doc_id,)).fetchone()[col]


def test_meta_fields_whitelist():
    """常规七列、原档案三列和全宗。其他列仍禁止通过编目接口写入。"""
    assert set(META_FIELDS) == {"title", "author", "doc_type", "publisher",
                                "pub_place", "pub_year", "isbn"}
    assert set(META_FIELDS_ALL) - set(META_FIELDS) == {
        "source_archive", "source_collection", "identifier", "date_display"}


def test_apply_meta_writes_and_sets_source(conn):
    updated = apply_meta(conn, 1, {"author": "張瀾", "publisher": "商務印書館"},
                         "manual")
    assert set(updated) == {"author", "publisher"}
    assert _get(conn, "author") == "張瀾"
    assert _get(conn, "meta_source") == "manual"


def test_apply_meta_none_means_no_change(conn):
    apply_meta(conn, 1, {"author": "張瀾"}, "manual")
    updated = apply_meta(conn, 1, {"author": None, "publisher": "中华书局"},
                         "network")
    assert updated == ["publisher"]           # None 的列不该出现在更新列表里
    assert _get(conn, "author") == "張瀾"      # 且原值不动
    assert _get(conn, "meta_source") == "network"


def test_apply_meta_empty_string_clears(conn):
    apply_meta(conn, 1, {"author": "張瀾"}, "manual")
    assert apply_meta(conn, 1, {"author": ""}, "manual") == ["author"]
    assert _get(conn, "author") == ""


def test_apply_meta_legacy_columns_same_path(conn):
    """遗留三列与常规列必须走同一条 UPDATE（否则 GUI 改档号要再开一条路）。"""
    updated = apply_meta(conn, 1,
                         {"identifier": "A-001", "source_archive": "國史館", "source_collection": "交通全宗",
                          "date_display": "民國三十七年", "author": "張瀾"},
                         "manual")
    assert set(updated) == {"identifier", "source_archive", "source_collection", "date_display", "author"}
    assert _get(conn, "source_collection") == "交通全宗"
    assert _get(conn, "identifier") == "A-001"
    assert _get(conn, "source_archive") == "國史館"


def test_apply_meta_ignores_unknown_columns(conn):
    assert apply_meta(conn, 1, {"不存在的列": "x"}, "manual") == []
    assert _get(conn, "meta_source") is None      # 没有有效字段 → 完全不写


def test_apply_meta_empty_fields_no_write(conn):
    """空 dict / 全 None 都不应触发 UPDATE（避免空转刷新 updated_at）。"""
    before = _get(conn, "updated_at")
    assert apply_meta(conn, 1, {}, "manual") == []
    assert apply_meta(conn, 1, {"author": None}, "manual") == []
    assert _get(conn, "updated_at") == before


def test_list_source_files_role_order(conn):
    """original 优先（derived 是派生物，GUI「打开源文件」要拿原件）。"""
    files = list_source_files(conn, 1)
    assert [f["role"] for f in files] == ["original", "derived"]


def test_find_source_file(conn):
    assert find_source_file(conn, 1)["role"] == "original"
    assert find_source_file(conn, 999) is None
