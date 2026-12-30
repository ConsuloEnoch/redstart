"""源码模式与打包模式共用的 PP-OCR 引擎选择。"""
from __future__ import annotations

import os
import sys


def make_ppocr(*, device: str = "auto", offline: bool | None = None):
    external = os.environ.get("SK_OCR_MODE", "").lower() == "external"
    external = external or bool(getattr(sys, "frozen", False))
    if external:
        from .external import ExternalOCREngine
        return ExternalOCREngine(device=device)
    from .ppocr import PPOcrEngine
    # Keep the historical Qt/CPU entry's download behavior; model profiles use
    # processing.create_vision and its explicit offline setting.
    return PPOcrEngine(device=device, offline=offline if offline is not None else False)

