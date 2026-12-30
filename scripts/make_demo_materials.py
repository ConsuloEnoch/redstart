"""向 <库路径>/consume 生成一套覆盖全部格式的演示史料。

四种格式 + 两种组织方式：
- consume/申報剪報/剪報_p1.png     子目录=一份史料；图片 1 页，真实 OCR
- consume/行政長官公署會議記錄.pdf  顶层 PDF=独立史料；N 页真实 OCR
- consume/二二八事件檔案說明.txt    顶层文本=独立史料；免 OCR
- consume/申報史料整理稿.docx       顶层 Word=独立史料；免 OCR（正文段落成页）

用法：python scripts/make_demo_materials.py <库路径>
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pymupdf

# mupdf C 库无法写中文路径 → 先渲染到 ASCII 临时目录，再 move 到 consume
_TMP = Path(__file__).resolve().parent / ".tmp_gen"


def _png(text: str) -> Path:
    _TMP.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".png", dir=_TMP, delete=False) as f:
        out = Path(f.name)
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=200)
    page.insert_text((50, 110), text, fontname="china-s", fontsize=28)
    pix = page.get_pixmap(dpi=200)
    pix.save(str(out))
    doc.close()
    return out


def _pdf(pages: list[str]) -> Path:
    _TMP.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".pdf", dir=_TMP, delete=False) as f:
        out = Path(f.name)
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page(width=600, height=300)
        page.insert_text((50, 100), text, fontname="china-s", fontsize=24)
    doc.save(str(out))
    doc.close()
    return out


def _docx(path: Path, paras: list[str]) -> None:
    body = "\n".join(f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paras)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", xml.encode("utf-8"))


def _move(tmp: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp), str(dest))
    return dest


def build(consume: Path) -> list[Path]:
    consume.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []

    # 1) 子目录史料：一张繁体扫描图
    dest = consume / "申報剪報" / "剪報_p1.png"
    made.append(_move(_png("民國二十五年申報關鍵報導"), dest))

    # 2) 顶层 PDF：两页繁体
    dest = consume / "行政長官公署會議記錄.pdf"
    made.append(_move(_pdf(["民國三十六年三月，臺灣省行政長官公署會議。",
                            "本次會議討論二二八事件善後處理辦法。"]), dest))

    # 3) 顶层文本：txt 一行一页
    dest = consume / "二二八事件檔案說明.txt"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("本檔案為二二八事件處理委員會相關史料之整理說明。\n"
                    "原始文件藏於國史館臺灣文獻館。", encoding="utf-8")
    made.append(dest)

    # 4) 顶层 Word：正文段落成页
    dest = consume / "申報史料整理稿.docx"
    _docx(dest, ["申報為近代中國重要報刊。",
                 "其關鍵報導涵蓋民國二十年至三十八年間之華北局勢。"])
    made.append(dest)

    return made


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("用法：python scripts/make_demo_materials.py <库路径>")
    consume = Path(sys.argv[1]) / "consume"
    for f in build(consume):
        print(f"已生成: {f}")
