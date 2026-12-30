"""v0.2.1 测试：检索片段模式、日志、dry-run 预估、页码批量、书签。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.cli_ui import _mark_plain, highlighted_snippet
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.mock import MockEngine


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


LONG_TEXT = (
    "第一段落是无关内容，" * 40
    + "其中提到民國二十五年華北農業試驗場的關鍵報導，"
    + "后续内容也很长，" * 60
)


def test_snippet_truncates_and_centers_on_hit_rich():
    t = highlighted_snippet(LONG_TEXT, "農業", width=60, rich_out=True)
    plain = t.plain
    # 片段而不是全文：长度远小于原文
    assert len(plain) <= 70
    # 命中词在片段中
    assert "農業" in plain
    # 高亮样式确实存在
    assert t.spans
    # 前后有省略号表示截断
    assert plain.startswith("…") and plain.endswith("…")


def test_snippet_short_text_no_ellipsis_rich():
    t = highlighted_snippet("關鍵報導", "关键", rich_out=True)
    assert t.plain == "關鍵報導"


def test_mark_plain_full_text_all_occurrences():
    text = "民國時期關鍵一舉。另一處也出現關鍵二字。關鍵時刻。"
    marked = _mark_plain(text, "关键")
    # 全文保留（不截断），繁体「關鍵」三处全部被包【】
    assert marked.count("【關鍵】") == 3
    assert marked.startswith("民國時期【關鍵】")
    assert len(marked) > len(text)  # 加了括号，更长


# ---------- 页码批量 ----------

def _seed_doc(library: Path, n_pages: int = 1) -> int:
    d = library / "consume" / "批量史料"
    d.mkdir(parents=True, exist_ok=True)
    for i in range(1, n_pages + 1):
        (d / f"p{i}.jpg").write_bytes(f"b-{i}".encode())
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    did = conn.execute("SELECT id FROM documents").fetchone()["id"]
    conn.close()
    return did


def test_anchor_fill(library: Path):
    from src.pagelabel import anchor_fill, lookup_label
    doc_id = _seed_doc(library, n_pages=5)
    r = anchor_fill(library, doc_id, 3, 1)  # 扫描第3页 = 原书第1页
    assert r["filled"] == 5 and r["offset"] == -2
    assert lookup_label(library, doc_id, 3) == "1"
    assert lookup_label(library, doc_id, 5) == "3"
    # 正文前页（扉页）标 front-N
    assert lookup_label(library, doc_id, 1) == "front-1"


def test_shift_labels(library: Path):
    from src.pagelabel import anchor_fill, lookup_label, set_label, shift_labels
    doc_id = _seed_doc(library, n_pages=3)
    anchor_fill(library, doc_id, 1, 1)      # 1→1, 2→2, 3→3
    set_label(library, doc_id, 3, "附錄A")   # 非数字标签
    r = shift_labels(library, doc_id, 100)
    assert r["moved"] == 2 and r["skipped"] == ["附錄A"]
    assert lookup_label(library, doc_id, 1) == "101"
    assert lookup_label(library, doc_id, 3) == "附錄A"  # 不动


def test_labels_csv_roundtrip(library: Path, tmp_path: Path):
    from src.pagelabel import (anchor_fill, export_labels_csv,
                               import_labels_csv, lookup_label)
    doc_id = _seed_doc(library, n_pages=3)
    anchor_fill(library, doc_id, 1, 1)
    path = tmp_path / "labels.csv"
    export_labels_csv(library, doc_id, path)
    content = path.read_text(encoding="utf-8-sig")
    assert "scan_page_no" in content and "1,1," in content
    # 模拟表格软件批量修改：把页 3 改成 99
    content = content.replace("3,3,", "3,99,")
    path.write_text(content, encoding="utf-8-sig")
    r = import_labels_csv(library, doc_id, path)
    assert r["imported"] == 3
    assert lookup_label(library, doc_id, 3) == "99"


# ---------- 书签 ----------

def test_bookmark_add_list_remove(library: Path):
    from src.bookmark import add_bookmark, list_bookmarks, remove_bookmark
    from src.pagelabel import set_label
    doc_id = _seed_doc(library, n_pages=3)
    set_label(library, doc_id, 2, "45")
    add_bookmark(library, doc_id, "第一章", 1)
    add_bookmark(library, doc_id, "第一节", 2, level=2)
    rows = list_bookmarks(library, doc_id)
    assert [r["title"] for r in rows] == ["第一章", "第一节"]
    assert rows[1]["book_page_label"] == "45"  # 自动换算原书页码
    assert rows[1]["level"] == 2
    r = remove_bookmark(library, doc_id, "第一章")
    assert r["removed"] == 1
    assert len(list_bookmarks(library, doc_id)) == 1


def test_bookmark_import_from_pdf_toc(library: Path):
    """构造带 TOC 的 PDF 入库 → 一键导入书签。"""
    import pymupdf
    from src.bookmark import import_from_pdf, list_bookmarks

    # 造一个 3 页带目录的 PDF（输出到 ASCII 临时路径再移入 consume，绕开 mupdf 中文路径限制）
    tmp_pdf = Path(__file__).resolve().parents[1] / ".tmp" / "toc_test.pdf"
    tmp_pdf.parent.mkdir(exist_ok=True)
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page()
    doc.set_toc([[1, "第一章 緒論", 1], [2, "第一節 背景", 2], [1, "第二章 正文", 3]])
    doc.save(str(tmp_pdf))
    doc.close()

    dst = library / "consume" / "帶目錄史料.pdf"
    dst.parent.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copyfile(tmp_pdf, dst)
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    did = conn.execute("SELECT id FROM documents").fetchone()["id"]
    conn.close()

    r = import_from_pdf(library, did)
    assert r["imported"] == 3
    rows = list_bookmarks(library, did)
    assert [(b["level"], b["title"], b["scan_page_no"]) for b in rows] == [
        (1, "第一章 緒論", 1), (2, "第一節 背景", 2), (1, "第二章 正文", 3)]


def test_bookmark_refresh_backfills_labels(library: Path):
    from src.bookmark import add_bookmark, list_bookmarks, refresh_page_labels
    from src.pagelabel import set_label
    doc_id = _seed_doc(library, n_pages=2)
    add_bookmark(library, doc_id, "章一", 2)
    assert list_bookmarks(library, doc_id)[0]["book_page_label"] is None
    set_label(library, doc_id, 2, "88")  # 事后补标
    r = refresh_page_labels(library, doc_id)
    assert r["refreshed"] == 1
    assert list_bookmarks(library, doc_id)[0]["book_page_label"] == "88"


# ---------- 检索按文献聚合（v0.2.1 反馈 1） ----------

def test_search_grouped_aggregates_per_doc(library: Path):
    """一本书多次命中只占一行：聚合返回 次数+页码清单。"""
    from src.search import search, search_grouped
    d = library / "consume" / "多命中書"
    d.mkdir(parents=True, exist_ok=True)
    for i in range(1, 6):
        (d / f"p{i}.jpg").write_bytes(f"g-{i}".encode())
    ingest(library, MockEngine())

    rows, total = search_grouped(library, "关键")
    assert total == 1                      # 只有 1 本文献命中
    assert len(rows) == 1
    assert rows[0]["hits"] == 5            # 但 5 页全命中
    # 页码口径（v0.3.3）：无标注 = p.N*（N=扫描页序）
    assert rows[0]["pages"] == [f"p.{i}*" for i in range(1, 6)]
    assert rows[0]["snippet"]              # 首个命中片段非空

    # 圈定范围后回到逐页明细
    detail = search(library, "关键", doc_ids=[rows[0]["doc_id"]])
    assert len(detail) == 5
    # 圈定不命中的文献 → 空
    assert search(library, "关键", doc_ids=[999]) == []


def test_search_grouped_page_label_convention(library: Path, capsys):
    """页码口径（v0.3.3）：有标注显示 label，无标注 p.N*；明细页列同步。"""
    from src.cli_ui import render_search_grouped, render_search_table
    from src.pagelabel import set_label
    from src.search import search, search_grouped

    d = library / "consume" / "多命中書"
    d.mkdir(parents=True, exist_ok=True)
    for i in range(1, 4):
        (d / f"p{i}.jpg").write_bytes(f"g-{i}".encode())
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    doc_id = conn.execute("SELECT id FROM documents LIMIT 1").fetchone()["id"]
    conn.close()
    set_label(library, doc_id, 2, "p.88")  # 第 2 页标注原书页码

    rows, total = search_grouped(library, "关键")
    assert rows[0]["pages"] == ["p.1*", "p.88", "p.3*"]

    # capsys 下 isatty()=False → 纯文本渲染路径
    render_search_grouped(rows, "关键", total=total, limit=50)
    out = capsys.readouterr().out
    assert "p.88" in out
    assert "p.1*" in out
    assert "扫描页序" in out          # * 尾注
    assert "關鍵" in out              # 片段列含命中词上下文（原文繁体）

    detail = search(library, "关键", doc_ids=[doc_id])
    render_search_table(detail, "关键")
    out2 = capsys.readouterr().out
    assert "p.88" in out2
    assert "p.1*" in out2
    assert "第2页" not in out2        # 明细不再裸显示扫描页序数字


# ---------- 导入预估 ----------

def test_estimate_report(library: Path):
    from src.estimate import estimate
    c = library / "consume"
    c.mkdir(parents=True, exist_ok=True)
    (c / "預估史料_1.jpg").write_bytes(b"est-1")
    (c / "預估史料_2.jpg").write_bytes(b"est-2")
    est = estimate(library, device="cpu")
    rep = est["preflight"]
    assert rep.est_pages == 2
    assert est["est_seconds"] == pytest.approx(2 * 4.0)  # CPU 默认 4s/页
    assert est["speed_measured"] is False  # 无实测记录
    assert est["disk_free"] > 0
    assert isinstance(est["warnings"], list)


# ---------- 日志 ----------

def test_logging_writes_file(library: Path):
    from src.log import get_logger, setup_logging
    log_file = setup_logging(library, verbose=False)
    assert log_file.exists()
    get_logger().info("測試日誌條目")
    for h in get_logger().handlers:
        h.flush()
    content = log_file.read_text(encoding="utf-8")
    assert "測試日誌條目" in content
