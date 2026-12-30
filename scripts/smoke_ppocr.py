"""真实 PaddleOCR 烟雾测试：生成一张繁体中文图，跑 PPOcrEngine，验证 v3 返回解析。"""
from pathlib import Path

import pymupdf  # 用 fitz 画文字到 PDF 再转图，省得依赖 PIL 字体
from src.ocr.ppocr import PPOcrEngine


def make_sample_image(out_png: str, text: str = "民國二十五年申報關鍵報導") -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=200)
    page.insert_text((50, 110), text, fontname="china-s", fontsize=28)
    pix = page.get_pixmap(dpi=200)
    pix.save(out_png)
    doc.close()


if __name__ == "__main__":
    img = Path(__file__).parent / "sample_ppocr.png"
    make_sample_image(str(img))
    print(f"[smoke] 生成样例图: {img}")
    print("[smoke] 初始化 PPOcrEngine（首次会下载模型，请稍候）…")
    engine = PPOcrEngine()
    print(f"[smoke] 引擎: {engine.name}")
    result = engine.ocr_image(str(img))
    # 写到 UTF-8 文件，避免 Windows GBK 控制台把繁体显示成乱码
    out = Path(__file__).parent / "smoke_result.txt"
    out.write_text(
        f"engine={engine.name}\nconf={result.conf}\ntext={result.text}\nblocks={len(result.blocks)}\n",
        encoding="utf-8",
    )
    print(f"[smoke] 结果已写入: {out}")
    print(f"[smoke] 置信度: {result.conf}")
