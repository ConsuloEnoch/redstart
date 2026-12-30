"""OCR 模型缓存管理。"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from .runtime_paths import cache_dir


def status() -> dict:
    cache = cache_dir("paddlex")
    files = [p for p in cache.rglob("*") if p.is_file()]
    program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    packs = program_data / "ShiliaoKB" / "ocr-packs"
    return {"cache": str(cache), "files": len(files),
            "bytes": sum(p.stat().st_size for p in files),
            "cpu_pack": (packs / "cpu" / "ocr-worker.exe").is_file(),
            "cuda126_pack": (packs / "cuda126" / "ocr-worker.exe").is_file()}


def fetch(*, device: str = "cpu") -> dict:
    from .ocr.factory import make_ppocr
    # `fetch` is an explicit download request; normal parsing stays offline.
    engine = make_ppocr(device=device, offline=False)
    try:
        result = status()
        result.update(fetched=True, engine=engine.name)
        return result
    finally:
        close = getattr(engine, "close", None)
        if close:
            close()


def import_cache(source: str | Path) -> dict:
    src = Path(source)
    if not src.is_dir():
        raise FileNotFoundError(f"模型缓存目录不存在: {src}")
    dst = cache_dir("paddlex")
    copied = 0
    for path in src.rglob("*"):
        if not path.is_file():
            continue
        target = dst / path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    result = status()
    result.update(imported=copied, source=str(src))
    return result
