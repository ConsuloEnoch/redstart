"""配置加载：<库>/config.toml（TOML，Python 3.11 标准库 tomllib 只读解析）。

优先级：CLI 参数 > 环境变量（仅 SK_LLM_API_KEY）> config.toml > DEFAULTS。
配置随库走（库是迁移单元）；backup 快照只打包 db+storage+migrations，
**config.toml 不进快照**——API key 无随备份泄漏风险，但整目录拷贝/网盘同步
会带上 key，config.toml 文件头注释已明示。
"""
from __future__ import annotations

import os
import copy
import hashlib
import shutil
import tomllib
import uuid
from pathlib import Path

import tomlkit

ENV_API_KEY = "SK_LLM_API_KEY"

# 常用 OpenAI 兼容服务商预设（sk config 向导用；也可完全自定义）
LLM_PRESETS: dict[str, dict] = {
    "1": {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1",
          "model": "deepseek-chat"},
    "2": {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4",
          "model": "glm-4-flash"},
    "3": {"name": "Kimi (Moonshot)", "base_url": "https://api.moonshot.cn/v1",
          "model": "moonshot-v1-8k"},
    "4": {"name": "自定义", "base_url": "", "model": ""},
}

DEFAULTS: dict = {
    "llm": {
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "",
        "timeout": 60,
        "max_rounds": 3,           # ai-search 换词总尝试上限
    },
    "embed": {
        "model": "bge-small-zh-v1.5",
        "batch": 16,
        "cache_dir": None,         # None → vectors._ensure_ascii_cache() 自动探测
    },
    "rag": {
        "top_k": 8,
        "max_chars_per_page": 800,  # 送 LLM 的每页片段长度
    },
    # 引注自定义模板（用户在 [cite] 节写 style_<name> = "<template>"；
    # DEFAULTS 给空节——citation() 直接 cfg["cite"] 不 KeyError）
    "cite": {},
    # 图书元数据源（sk meta --fetch 自动注入，多源回退）
    "bookmeta": {
        "sources": ["openlibrary", "googlebooks"],
        "google_books_api_key": "",   # 空 = googlebooks 源跳过（OpenLibrary 兜底）
    },
}


def load_config(library: str | Path) -> dict:
    """读 <库>/config.toml 并与 DEFAULTS 深合并（段落级）。

    缺文件 → 返回 DEFAULTS 副本；坏 TOML → SystemExit 带错误信息
    （配置错误应第一时间暴露，不能静默回退默认值连到错误的端点）。
    """
    cfg = {k: {kk: (list(vv) if isinstance(vv, list) else vv)
               for kk, vv in v.items()} for k, v in DEFAULTS.items()}
    path = Path(library) / "config.toml"
    if not path.exists():
        return cfg
    try:
        with open(path, "rb") as f:
            user = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"配置文件语法错误 {path}: {e}")
    for section, values in user.items():
        if isinstance(values, dict) and section in cfg:
            cfg[section].update(values)
        else:
            cfg[section] = values
    return cfg


def llm_settings(library: str | Path) -> dict:
    """{provider, base_url, model, api_key, timeout, max_rounds}。

    api_key 解析优先级：环境变量 SK_LLM_API_KEY > config [llm].api_key > ""。
    （环境变量优先——key 不落盘、不进命令历史。）
    """
    s = dict(load_config(library)["llm"])
    env_key = os.environ.get(ENV_API_KEY, "").strip()
    if env_key:
        s["api_key"] = env_key
    return s


def embed_settings(library: str | Path) -> dict:
    return dict(load_config(library)["embed"])


def rag_settings(library: str | Path) -> dict:
    return dict(load_config(library)["rag"])


def _toml_escape(s: str) -> str:
    """TOML 基本字符串转义（写 config.toml 用）：反斜杠/引号/控制字符。"""
    out = s.replace("\\", "\\\\").replace('"', '\\"')
    out = "".join(c if ord(c) >= 0x20 else f"\\u{ord(c):04X}" for c in out)
    return f'"{out}"'


def _toml_value(v) -> str:
    """单值 TOML 序列化：str 转义 / bool / int / float / list（数组）。"""
    if v is None:
        raise ValueError("None 应由调用方跳过")
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return _toml_escape(str(v))


def _clean_toml(value):
    """TOML 没有 null；递归省略未配置项，其他值保持真实类型。"""
    if isinstance(value, dict):
        return {key: _clean_toml(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_clean_toml(item) for item in value]
    return copy.deepcopy(value)


def _update_toml_document(document, values: dict):
    """按键更新现有文档，保留未编辑值的注释、空行和嵌套表。"""
    for key in list(document):
        if key not in values:
            del document[key]
    for key, value in values.items():
        current = document.get(key)
        unwrapped = current.unwrap() if hasattr(current, "unwrap") else current
        if unwrapped == value:
            continue
        if isinstance(value, dict) and isinstance(unwrapped, dict):
            _update_toml_document(current, value)
        else:
            document[key] = value
    return document


def _file_revision(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _atomic_toml(path: Path, document, expected: dict, *, expected_revision=None,
                 validator=None) -> None:
    """临时文件预检 → 备份 → 原子替换 → 回读语义校验。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if expected_revision is not None and _file_revision(path) != expected_revision:
        raise ValueError("配置文件已被修改，请重新读取后保存。")
    text = tomlkit.dumps(document)
    partial = path.with_name(path.name + "." + uuid.uuid4().hex + ".partial")
    backup = path.with_name(path.name + ".bak")
    had_file = path.is_file()
    replaced = False
    try:
        with partial.open("x", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        parsed = tomllib.loads(partial.read_text("utf-8"))
        if parsed != expected:
            raise ValueError("配置保存语义校验失败，原文件未改动。")
        if validator is not None:
            validator(parsed)
        if expected_revision is not None and _file_revision(path) != expected_revision:
            raise ValueError("配置文件已被修改，请重新读取后保存。")
        if had_file:
            shutil.copy2(path, backup)
        os.replace(partial, path)
        replaced = True
        parsed = tomllib.loads(path.read_text("utf-8"))
        if parsed != expected:
            raise ValueError("配置回读语义校验失败。")
        if validator is not None:
            validator(parsed)
    except BaseException:
        if replaced:
            if had_file:
                os.replace(backup, path)
            else:
                path.unlink(missing_ok=True)
        raise
    finally:
        partial.unlink(missing_ok=True)


def save_config(library: str | Path, cfg: dict) -> Path:
    """保存库配置；保留注释和嵌套表，原子更新并留下 .bak。"""
    from .library_lock import library_lock

    path = Path(library) / "config.toml"
    values = _clean_toml(cfg)
    with library_lock(path.parent):
        revision = _file_revision(path)
        if path.is_file():
            document = tomlkit.parse(path.read_text("utf-8"))
        else:
            document = tomlkit.parse(
                "# 水渠（Redstart）配置，由 sk config 生成。\n"
                "# 注意：api_key 明文存放；backup 快照不含本文件，\n"
                "# 但整目录拷贝/网盘同步会带上 key，请妥善保管。\n\n"
            )
        _update_toml_document(document, values)
        _atomic_toml(path, document, values, expected_revision=revision)
    return path
