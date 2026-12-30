"""库路径探测与「最近使用」记录。

优先级（先命中先用）：

1. 命令行参数 ``--library``（由 ``gui.__main__`` 传入）
2. 环境变量 ``SK_LIBRARY``（与 CLI 的 ``SK_LLM_API_KEY`` 同一命名族）
3. 上次用过的库（``~/.shiliao/gui.json``）
4. 常见默认位置逐个探测

探测只认「目录下存在 ``library.sqlite3``」。找不到不报错，交给 UI 让用户挑，
GUI 不该因为猜不到路径就拒绝启动。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from src.db import LIB_DB_NAME
from src.runtime_paths import runtime_dir

#: 「最近使用」落盘位置（跟着用户走，不进库目录，避免污染资料库）
SETTINGS_PATH = runtime_dir() / "settings" / "gui.json"

#: 常见默认位置（按可能性排序）
DEFAULT_CANDIDATES = (
    Path.home() / "shiliao",
    Path.home() / "Documents" / "shiliao",
    Path.cwd() / "shiliao",
)


def looks_like_library(root: str | Path) -> bool:
    """目录下有没有 ``library.sqlite3``。"""
    try:
        return (Path(root) / LIB_DB_NAME).is_file()
    except OSError:
        return False


def load_settings() -> dict:
    """读设置文件；坏了就当空的，不让它拦住启动。"""
    try:
        with SETTINGS_PATH.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**patch) -> None:
    """合并写入设置文件（失败静默：存不了偏好不该影响使用）。"""
    data = load_settings()
    data.update(patch)
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with SETTINGS_PATH.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass


def last_library() -> Path | None:
    """上次成功打开过的库（已失效则返回 None）。"""
    raw = load_settings().get("last_library")
    if raw and looks_like_library(raw):
        return Path(raw)
    return None


def remember_library(root: str | Path) -> None:
    save_settings(last_library=str(Path(root).resolve()))


def find_library(explicit: str | Path | None = None) -> Path | None:
    """按优先级找一个可用的库根目录；都没有就返回 None。"""
    if explicit:
        return Path(explicit)
    env = os.environ.get("SK_LIBRARY")
    if env:
        return Path(env)
    remembered = last_library()
    if remembered:
        return remembered
    for cand in DEFAULT_CANDIDATES:
        if looks_like_library(cand):
            return cand
    return None
