"""OCR 引擎接口定义（可插拔）。"""
from __future__ import annotations

from ..model_access.contracts import Capabilities, ParseResult, Parser

PageResult = ParseResult
OCREngine = Parser

__all__ = ['Capabilities', 'ParseResult', 'PageResult', 'OCREngine']
