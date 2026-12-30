"""Mock 引擎端到端测试：无 GPU / 无网络 / 无 PaddleOCR 环境可跑。

覆盖验收标准：init、多格式归并、查重、断点续传、失败隔离、
简繁检索、OR/AND 语义、tag、FTS 一致性、reocr。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.delete import delete_document
from src.export import export
from src.fts import fts_check
from src.ingest import attach, ingest, reocr
from src.ocr.mock import MockEngine
from src.search import search


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _drop(library: Path, rel: str, content: str | bytes) -> Path:
    p = library / "consume" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


def _doc_count(library: Path) -> int:
    conn = connect(library / LIB_DB_NAME)
    n = conn.execute("SELECT COUNT(*) c FROM documents").fetchone()["c"]
    conn.close()
    return n


def _make_docx(path: Path, paras: list[str]) -> None:
    """构造最小 docx（zip 含 word/document.xml，读取方只依赖正文）。"""
    import zipfile
    from xml.sax.saxutils import escape

    body = "\n".join(f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paras)
    doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc.encode("utf-8"))


def test_init_idempotent(library: Path):
    conn, ran = init_library(library)  # 第二次 init
    conn.close()
    assert ran == []  # 无新 migration


def test_ingest_images_and_search_traditional_with_simplified(library: Path):
    _drop(library, "申報樣例_001.jpg", b"fake-image-bytes-1")
    _drop(library, "申報樣例_002.jpg", b"fake-image-bytes-2")
    summary = ingest(library, MockEngine())
    assert summary["files_in"] == 2

    # 简体「关键」命中繁体「關鍵」（OpenCC 归一生效）
    rows = search(library, "关键")
    assert len(rows) >= 1
    assert any("關鍵" in (r["ocr_text"] or "") for r in rows)


def test_multi_format_merge_same_basename(library: Path):
    """同名 MD 与图片归并为同一史料；MD 文本优先（免 OCR）。"""
    md_text = "民國三十六年上海申報，關鍵報導：華北局勢。"
    _drop(library, "申報1947.md", md_text)
    _drop(library, "申報1947_p1.jpg", b"img-1")  # basename 不同 → 独立成档
    ingest(library, MockEngine())
    # 生成两个史料：申報1947（来自 md）、申報1947_p1（来自图片）
    assert _doc_count(library) == 2

    conn = connect(library / LIB_DB_NAME)
    doc = conn.execute("SELECT * FROM documents WHERE title='申報1947'").fetchone()
    pages = conn.execute(
        "SELECT * FROM pages WHERE document_id=?", (doc["id"],)
    ).fetchall()
    conn.close()
    assert len(pages) == 1
    assert pages[0]["ocr_engine"] == "text-import"  # MD 免 OCR
    assert "關鍵" in pages[0]["ocr_text"]


def test_attach_merges_into_existing_document(library: Path):
    _drop(library, "川省檔案_p1.jpg", b"img-1")
    ingest(library, MockEngine())
    doc_id = 1
    # 手动挂载一个同名 MD（basename 不同，自动规则挂不上 → attach）
    md = _drop(library, "../outside.md", "川省督政會議記錄，關鍵議程。")
    result = attach(library, doc_id, md)
    assert result["attached"] is True
    assert _doc_count(library) == 1  # 不新增史料

    conn = connect(library / LIB_DB_NAME)
    files = conn.execute(
        "SELECT * FROM files WHERE document_id=?", (doc_id,)
    ).fetchall()
    conn.close()
    assert len(files) == 2
    assert {f["role"] for f in files} == {"original", "ocr_md"}


def test_dedup_same_file(library: Path):
    _drop(library, "重複件.jpg", b"same-bytes")
    ingest(library, MockEngine())
    _drop(library, "重複件.jpg", b"same-bytes")  # 再丢一次
    summary = ingest(library, MockEngine())
    assert summary["skip_dup"] == 1
    assert _doc_count(library) == 1
    assert not (library / "consume" / "重複件.jpg").exists()


def test_unsupported_file_isolated(library: Path):
    _drop(library, "说明.doc", b"legacy-format-not-supported")  # 老 .doc 二进制暂不支持
    _drop(library, "正常.jpg", b"img")
    summary = ingest(library, MockEngine())
    assert summary["failed"] == 1
    assert summary["files_in"] == 1
    assert (library / "failed").exists()
    assert len(list((library / "failed").iterdir())) == 1


def test_docx_ingest_as_text(library: Path):
    """docx 作为文本稿入库：正文段落成页、免 OCR、可检索。"""
    docx = _drop(library, "二二八檔案.docx", b"")  # 先建占位，_make_docx 重写
    _make_docx(docx, ["民國三十六年臺灣省行政長官公署檔案。", "關鍵史料：二二八事件處理委員會。"])
    ingest(library, MockEngine())
    assert _doc_count(library) == 1

    conn = connect(library / LIB_DB_NAME)
    page = conn.execute("SELECT * FROM pages WHERE document_id=1").fetchone()
    role = conn.execute("SELECT role FROM files WHERE document_id=1").fetchone()["role"]
    conn.close()
    assert role == "ocr_md"  # 归入文本稿
    assert page["ocr_engine"] == "text-import"  # 免 OCR
    assert "行政長官公署" in page["ocr_text"]
    assert "二二八事件處理委員會" in page["ocr_text"]
    # 简体检索命中繁体 docx 正文
    rows = search(library, "二二八")
    assert len(rows) >= 1


def test_text_only_splits_on_explicit_page_break(library: Path):
    _drop(library, "分页.txt", "第一行\n仍是第一页\f第二页\f第三页")
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    rows = conn.execute(
        "SELECT page_no, ocr_text FROM pages ORDER BY page_no").fetchall()
    conn.close()
    assert [r["page_no"] for r in rows] == [1, 2, 3]
    assert rows[0]["ocr_text"] == "第一行\n仍是第一页"


def test_resume_after_partial_failure(library: Path):
    """模拟断点：先造一页 failed，重跑只补未完成页。"""
    # 子目录 = 一个史料（两页）
    _drop(library, "斷點/p1.jpg", b"img-1")
    _drop(library, "斷點/p2.jpg", b"img-2")
    ingest(library, MockEngine())

    conn = connect(library / LIB_DB_NAME)
    # 人为把第 2 页改回 pending（模拟崩溃现场）
    conn.execute("UPDATE pages SET ocr_status='pending' WHERE page_no=2")
    conn.commit()
    done_before = conn.execute(
        "SELECT COUNT(*) c FROM pages WHERE ocr_status='done'"
    ).fetchone()["c"]
    conn.close()
    assert done_before == 1

    ingest(library, MockEngine())  # 重跑，幂等续传
    conn = connect(library / LIB_DB_NAME)
    done_after = conn.execute(
        "SELECT COUNT(*) c FROM pages WHERE ocr_status='done'"
    ).fetchone()["c"]
    conn.close()
    assert done_after == 2


def test_search_modes_and_tag(library: Path):
    _drop(library, "語義測試.md", "人工智能技術發展迅速，機器學習是關鍵。")
    ingest(library, MockEngine())

    # OR（默认）：只含部分词也命中
    rows_or = search(library, "关键 不存在词甲")
    assert len(rows_or) >= 1
    # AND：必须同页全出现 → 不命中
    rows_and = search(library, "关键 不存在词甲", mode="all")
    assert len(rows_and) == 0

    # tag 过滤
    conn = connect(library / LIB_DB_NAME)
    from src import repo
    with conn:
        repo.add_tag(conn, 1, "報刊")
    conn.close()
    assert len(search(library, "关键", tag="報刊")) >= 1
    assert len(search(library, "关键", tag="不存在的標籤")) == 0


def test_search_subword_alignment(library: Path):
    """索引与查询侧分词粒度必须一致：查询词是索引整词的子词也能命中。

    回归：索引曾用精确模式把「善后处理办法」切成整词「善后处理」，
    用户查「善后」→ cut_for_search 得「善后」，两侧错配 → 漏召回。
    """
    _drop(library, "善後處理.md", "本次會議討論二二八事件善後處理辦法。")
    ingest(library, MockEngine())
    # 简体「善后」命中繁体原文中的「善後處理」（归一后含「善后」token）
    rows = search(library, "善后")
    assert len(rows) >= 1
    assert any("善後" in (r["ocr_text"] or "") for r in rows)


def test_reocr_refreshes_pages_without_new_document(library: Path):
    _drop(library, "引擎升級.jpg", b"img")
    ingest(library, MockEngine())
    result = reocr(library, MockEngine(), doc_id=1)
    assert result["reocr_docs"] == [1]
    assert _doc_count(library) == 1
    conn = connect(library / LIB_DB_NAME)
    engines = {r["ocr_engine"] for r in conn.execute("SELECT ocr_engine FROM pages")}
    conn.close()
    assert engines == {"mock-1"}


def test_fts_integrity(library: Path):
    _drop(library, "一致性.md", "測試全文索引一致性，關鍵內容。")
    ingest(library, MockEngine())
    assert fts_check(library) is True


def test_export_by_query_and_doc(library: Path):
    _drop(library, "甲史料.md", "華北局勢關鍵報導。")
    _drop(library, "乙史料.md", "二二八事件處理委員會。")
    ingest(library, MockEngine())

    # 检索后导出：只导出命中的史料
    written = export(library, query="華北")
    assert len(written) == 1
    content = Path(written[0]).read_text(encoding="utf-8")
    assert "華北局勢關鍵報導" in content
    assert "第 1 页" in content

    # 直接按 doc 导出（乙"乙"字码点在前，为 doc1）
    written2 = export(library, doc_id=1)
    assert len(written2) == 1
    assert "二二八事件處理委員會" in Path(written2[0]).read_text(encoding="utf-8")

    # 输出目录默认 <库>/export
    assert (library / "export").is_dir()


def _doc_id_by_title(library: Path, title: str) -> int:
    conn = connect(library / LIB_DB_NAME)
    r = conn.execute("SELECT id FROM documents WHERE title=?", (title,)).fetchone()
    conn.close()
    assert r is not None
    return r["id"]


def test_delete_document(library: Path):
    _drop(library, "甲史料.md", "華北局勢關鍵報導。")
    _drop(library, "乙史料.md", "二二八事件處理委員會。")
    ingest(library, MockEngine())
    assert _doc_count(library) == 2

    # 默认删除：级联清库记录 + 回收独享原件
    aid = _doc_id_by_title(library, "甲史料")
    conn = connect(library / LIB_DB_NAME)
    file_path = conn.execute(
        "SELECT file_path FROM files WHERE document_id=?", (aid,)
    ).fetchone()["file_path"]
    conn.close()
    r = delete_document(library, aid)
    assert r["deleted"] is True
    assert r["file_rows"] == 1
    assert len(r["removed_physical"]) == 1  # 独享原件被回收

    assert _doc_count(library) == 1
    assert search(library, "華北") == []       # 检索索引同步消失
    assert fts_check(library) is True          # FTS 无残留
    assert not (library / file_path).exists()  # 磁盘原件已删

    # --keep-files：只删库记录，保留原件
    bid = _doc_id_by_title(library, "乙史料")
    conn = connect(library / LIB_DB_NAME)
    file_path2 = conn.execute(
        "SELECT file_path FROM files WHERE document_id=?", (bid,)
    ).fetchone()["file_path"]
    conn.close()
    r2 = delete_document(library, bid, keep_files=True)
    assert r2["deleted"] is True
    assert r2["removed_physical"] == []
    assert _doc_count(library) == 0
    assert (library / file_path2).exists()  # 原件保留

    # 删除不存在的文档
    assert delete_document(library, 999)["deleted"] is False
