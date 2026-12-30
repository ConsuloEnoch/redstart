"""PDF → 逐页图片渲染：唯一方案 PyMuPDF（纯 pip，无外部依赖）。

锁定版本的 PyMuPDF 可直接打开 Windows Unicode 路径。只串行调用
MuPDF 原生接口，避免为预检、目录和渲染额外复制整份 PDF。
"""
from __future__ import annotations

import re
import sys
import tempfile
import threading
import unicodedata
from contextlib import contextmanager
from collections.abc import Iterable, Iterator
from pathlib import Path

_PYMUPDF = None


def _pymupdf():
    global _PYMUPDF
    if _PYMUPDF is None:
        try:
            import pymupdf as mod  # PyMuPDF >= 1.26 新包名
        except ImportError:  # pragma: no cover
            import fitz as mod  # type: ignore
        _PYMUPDF = mod
    return _PYMUPDF


def __getattr__(name: str):
    if name == "pymupdf":
        return _pymupdf()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


PDF_IO_LOCK=threading.RLock()


def _tmp_root() -> Path:
    """返回用户可写临时目录；安装到 Program Files 后也不得写包目录。"""
    from ..runtime_paths import temp_dir
    return temp_dir()


@contextmanager
def _document(pdf_path: str | Path):
    mod = _pymupdf()
    with PDF_IO_LOCK:
        doc = mod.open(str(pdf_path))
    try:
        yield doc
    finally:
        with PDF_IO_LOCK:
            doc.close()


def page_count(pdf_path: str | Path) -> int:
    mod = _pymupdf()
    with PDF_IO_LOCK, mod.open(str(pdf_path)) as doc:
        return doc.page_count


def render_pages(pdf_path: str | Path, dpi: int = 300) -> Iterator[tuple[int, str]]:
    """逐页渲染为临时 PNG，产出 (页码从 1 开始, 临时图片路径)。

    调用方负责在处理完后清理临时文件（render_pages 使用 with 上下文自动清理）。
    """
    with tempfile.TemporaryDirectory(prefix="skb_pdf_", dir=str(_tmp_root())) as tmpdir, _document(pdf_path) as doc:
        with PDF_IO_LOCK:
            count = doc.page_count
        for i in range(count):
            img_path = str(Path(tmpdir) / f"page_{i + 1:05d}.png")
            with PDF_IO_LOCK:
                pix = doc.load_page(i).get_pixmap(dpi=dpi)
                pix.save(img_path)
                del pix
            yield i + 1, img_path


def extract_textlayer(pdf_path: str | Path) -> list[str]:
    """提取 PDF 原生文本层，返回逐页文本列表（无文本层的扫描页为空串）。

    供页码映射「文本层来源」使用：非纯扫描 PDF 内嵌的页码标注可零人工提取。
    """
    with _document(pdf_path) as doc:
        with PDF_IO_LOCK:
            count = doc.page_count
        pages = []
        for i in range(count):
            with PDF_IO_LOCK:
                pages.append(doc.load_page(i).get_text() or "")
        return pages


# A page label or a watermark can be the only searchable part of a scan.
# Assess the body separately, but retain the original lines on accepted pages.
_LABEL = re.compile(
    r"\b(?:page|physical|scan)\s*[-.#:]?\s*\d+(?:\s*(?:of|/)\s*\d+)?$"
    r"|第\s*\d+\s*[页頁]$", re.I)
_WATERMARK = re.compile(
    r"\b(?:watermark|confidential|do not (?:copy|distribute)|sample only|draft copy"
    r"|digitized by|scanned (?:by|with)|https?://|www\.)|水印|仅供(?:学习|内部|阅览)|禁止(?:复制|转载)", re.I)
_MISSING = re.compile(r"[\ufffd\u25a1]|\(cid:\d+\)|\?{3,}", re.I)


def _body_text(page) -> str | None:
    # No image bytes. Ask MuPDF to expose unmapped glyphs as U+FFFD instead
    # of substituting glyph IDs that happen to look like valid letters.
    mod = _pymupdf()
    data = page.get_text("dict", flags=mod.TEXTFLAGS_TEXT & ~mod.TEXT_USE_CID_FOR_UNKNOWN_UNICODE)
    body = []
    for block in data["blocks"]:
        for line in block.get("lines", ()):
            value = "".join(span["text"] for span in line["spans"]).rstrip()
            if not value:
                continue
            y = (line["bbox"][1] + line["bbox"][3]) / 2
            if not 0.07 * data["height"] < y < 0.93 * data["height"]:
                continue
            if min(map(abs, line["dir"])) > 0.1:  # diagonal stamp
                continue
            if len(value) < 100 and (_WATERMARK.search(value) or _LABEL.search(value)):
                continue
            body.append(value)
    if not body:
        return None
    # Join filtered body lines only so headers, footers, and watermarks never
    # leak into the indexed body text.
    text = "\n".join(body)
    non_ws = [ch for ch in text if not ch.isspace()]
    if _MISSING.search(text) or any(unicodedata.category(ch) in {"Cs", "Cn", "Cc"} for ch in non_ws):
        return None
    pua_count = sum(1 for ch in non_ws if unicodedata.category(ch) == "Co")
    if pua_count > 2 and pua_count * 10 > len(non_ws):
        return None
    # A short CJK line carries more text per glyph than a Latin line.
    letters = [ch for line in body for ch in line if ch.isalpha()]
    digits = [ch for line in body for ch in line if ch.isdigit()]
    weight = sum(2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1 for ch in letters)
    total_chars = sum(map(len, body))
    is_numeric_table = len(digits) >= 12 and len(set(digits + letters)) >= 4 and (len(letters) + len(digits)) * 2 >= total_chars
    if not is_numeric_table and (weight < 10 or len(set(letters)) < 4 or len(letters) * 3 < total_chars):
        return None
    if len(body) == 1 and weight < 48 and not is_numeric_table:
        # A lone caption over a full-page image is insufficient evidence
        # that the scan itself has an OCR layer.
        for image in page.get_image_info():
            x0, y0, x1, y1 = image["bbox"]
            if (x1 - x0) * (y1 - y0) >= 0.5 * data["width"] * data["height"]:
                return None
    return text


def body_text_pages(pdf_path: str | Path, pages: Iterable[int]) -> Iterator[tuple[int, str]]:
    """Yield reliable text for selected physical pages only, one page at a time."""
    with _document(pdf_path) as doc:
        for number in pages:
            try:
                with PDF_IO_LOCK:
                    text = _body_text(doc.load_page(number - 1))
            except (RuntimeError, ValueError, IndexError):
                # Broken text extraction does not disqualify the page from OCR.
                continue
            if text:
                yield number, text


def extract_toc(pdf_path: str | Path) -> list[tuple[int, str, int]]:
    """提取 PDF 内嵌目录（outline），返回 [(层级, 标题, 物理页码1起)]，无目录返回 []。

    书签导入来源：Z-Library 等渠道的 PDF 大多带 TOC，可零人工生成书签。
    """
    mod = _pymupdf()
    with PDF_IO_LOCK, mod.open(str(pdf_path)) as doc:
        return [(lvl, title, page) for lvl, title, page in doc.get_toc()]
