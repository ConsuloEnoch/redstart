"""OCR 校对接口测试：文本修正、索引重算、FTS 同步、低置信清单。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.base import PageResult
from src.ocr.mock import MockEngine
from src.ocredit import edit_page_with_text, list_lowconf
from src.search import search


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _seed(library: Path, engine=MockEngine()) -> None:
    p = library / "consume" / "申報樣例_001.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"fake-image-bytes")
    ingest(library, engine)


class LowConfEngine:
    name = "lowconf-1"

    def ocr_image(self, image_path: str) -> PageResult:
        return PageResult(text="低置信度掃描文本，可能有誤識。", conf=0.42)


def test_edit_page_updates_text_and_index(library: Path):
    _seed(library)
    result = edit_page_with_text(library, 1, 1,
                                 "民國二十六年修正後的準確文本，含罕見檔號 XK-77。")
    assert result["updated"] is True

    conn = connect(library / LIB_DB_NAME)
    page = conn.execute("SELECT * FROM pages").fetchone()
    conn.close()
    assert "修正後的準確文本" in page["ocr_text"]
    assert page["review_status"] == "corrected"
    assert page["ocr_engine"].endswith("+corrected")
    assert page["ocr_text_norm"] and page["ocr_text_seg"]

    # FTS 已同步：能检索到修正后才出现的词
    rows = search(library, "XK-77")
    assert len(rows) == 1
    # 旧 OCR 文本中的词不再命中（该页文本已被替换）
    assert search(library, "試驗場") == []


def test_edit_nonexistent_page(library: Path):
    _seed(library)
    result = edit_page_with_text(library, 1, 99, "不存在")
    assert result["updated"] is False
    result2 = edit_page_with_text(library, 99, 1, "不存在")
    assert result2["updated"] is False


def test_lowconf_lists_and_sorts(library: Path):
    _seed(library, LowConfEngine())
    rows = list_lowconf(library)
    assert len(rows) == 1
    assert rows[0]["ocr_conf"] == 0.42
    assert rows[0]["title"] == "申報樣例_001"

    # 校对后仍列在清单（review_status 标记可见），阈值调低则排除
    edit_page_with_text(library, 1, 1, "校對完成")
    rows = list_lowconf(library)
    assert len(rows) == 1
    assert rows[0]["review_status"] == "corrected"
    assert list_lowconf(library, threshold=0.3) == []


def test_lowconf_excludes_text_import(library: Path):
    # 文本导入页 conf=1.0，不应进低置信清单
    p = library / "consume" / "文本稿.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("純文本史料，免 OCR。", encoding="utf-8")
    ingest(library, MockEngine())
    assert list_lowconf(library) == []
