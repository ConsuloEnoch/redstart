"""测试用 Mock 引擎：不读图片内容，返回确定的繁体文本。

保证无 GPU / 无网络 / 未装 PaddleOCR 环境下，全流程（含简繁检索）可测。
"""
from __future__ import annotations

from pathlib import Path

from .base import PageResult


class MockEngine:
    name = "mock-1"

    def ocr_image(self, image_path: str) -> PageResult:
        stem = Path(image_path).stem
        text = (
            f"這是{stem}的測試文本。民國二十五年，申報刊載重要新聞，"
            "關鍵史料內容如下：華北農業試驗場成立，川省督政會議召開。"
        )
        return PageResult(text=text, conf=0.99)
