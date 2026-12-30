"""v0.2 CLI 交互层核心测试（分页/全目/批量 tag——只测核心函数，不断言渲染）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src import repo
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.mock import MockEngine
from src.search import search, search_total


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _seed_multi_hits(library: Path) -> None:
    """制造多页命中：PDF 不好造，用多个独立图片史料（每条 1 页命中）。"""
    c = library / "consume"
    c.mkdir(parents=True, exist_ok=True)
    for i in range(1, 6):
        (c / f"多命中史料{i}_1.jpg").write_bytes(f"hit-{i}".encode())


def test_search_offset_pagination(library: Path):
    _seed_multi_hits(library)
    ingest(library, MockEngine())

    total = search_total(library, "关键")
    assert total == 5

    page1 = search(library, "关键", limit=2, offset=0)
    page2 = search(library, "关键", limit=2, offset=2)
    page3 = search(library, "关键", limit=2, offset=4)
    assert len(page1) == 2 and len(page2) == 2 and len(page3) == 1
    # 三页互不重叠，合起来是全部
    ids = [r["doc_id"] for r in page1 + page2 + page3]
    assert len(set(ids)) == 5


def test_list_documents_with_tags_and_progress(library: Path):
    _seed_multi_hits(library)
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    # 给前两个史料打同一个 tag，第三个打另一个
    for did, tag in ((1, "報刊"), (2, "報刊"), (3, "檔案")):
        repo.add_tag(conn, did, tag)
    conn.commit()
    rows, total = repo.list_documents(conn)
    conn.close()
    assert total == 5
    by_id = {r["id"]: r for r in rows}
    assert by_id[1]["tags"] == "報刊"
    assert by_id[2]["tags"] == "報刊"
    assert by_id[3]["tags"] == "檔案"
    assert by_id[4]["tags"] is None
    assert all(r["pages_done"] == 1 and r["page_count"] == 1 for r in rows)

    # 分页
    conn = connect(library / LIB_DB_NAME)
    rows2, _ = repo.list_documents(conn, limit=2, offset=3)
    conn.close()
    assert [r["id"] for r in rows2] == [4, 5]


def test_batch_tag_add_remove(library: Path):
    _seed_multi_hits(library)
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    for did in (1, 2, 3):
        repo.add_tag(conn, did, "民國")
    conn.commit()
    rows = repo.list_tags(conn)  # 全库 tag 清单
    names = {r["name"]: r["n"] for r in rows}
    assert names["民國"] == 3
    # 移除后计数下降
    repo.remove_tag(conn, 2, "民國")
    conn.commit()
    names2 = {r["name"]: r["n"] for r in repo.list_tags(conn)}
    assert names2["民國"] == 2
    conn.close()


def test_search_with_offset_and_doc_type_filter(library: Path):
    _seed_multi_hits(library)
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    with conn:
        conn.execute("UPDATE documents SET doc_type='报纸' WHERE id IN (1,2)")
    conn.close()
    assert search_total(library, "关键", doc_type="报纸") == 2
    rows = search(library, "关键", doc_type="报纸", limit=1, offset=1)
    assert len(rows) == 1
