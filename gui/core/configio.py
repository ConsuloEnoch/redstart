"""配置读写：``<库>/config.toml`` 的安全读写 + 表单字段白名单（Qt-free）。

**与 ``src.config`` 的分工**（不重复实现任何东西）：

* **序列化只有一份** —— 写盘仍走 ``src.config.save_config``，它有两条不能丢的
  硬规矩：「已知节顺序固定」与「**cfg 里其余节也追加写出**」（用户手写的节
  不能因为向导存一次就被吞掉）。本模块不碰 TOML 输出。
* 本模块补的是 ``src`` 那边**刻意不做**的三件事：

  1. ``load_config`` 遇到坏 TOML 抛 ``SystemExit`` —— 那是给 CLI 的
     「配置错误第一时间暴露，不能静默回退默认值连到错误端点」。但 **Qt 槽函数里
     抛 SystemExit 会把事件循环掀翻**（界面直接没了，还不给提示）。这里翻成
     ``ConfigError``，界面接得住、能显示、能继续用。
  2. ``save_config`` 是 ``write_text`` **非原子写**。配置文件只有几百字节、
     失败概率极低，但后果是「库下次直接打不开」。所以写前留 ``.bak``、
     写后回读校验、校验不过就**回滚**。
  3. **表单可写白名单**（``FIELDS``）。界面只改它认识的键，**其余一律原样保留**
     —— 这是「存一次不能吞掉用户手写内容」那条规矩的落地形式，放在 core 里
     才能被单测钉住（放在 UI 里就只是「我记得这么写」）。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src import config as srcconfig

#: 配置文件名 / 备份后缀（与 ``src.config`` 同口径）
CONFIG_NAME = "config.toml"
BACKUP_SUFFIX = ".bak"

#: 存 API Key 的环境变量名（转发 ``src.config``，界面别自己写字面量）
ENV_API_KEY = srcconfig.ENV_API_KEY

#: 自定义引注模板在 ``[cite]`` 里的键前缀（``style_<name>``，与 ``cite.py`` 同款）
CITE_PREFIX = "style_"

#: 模板名允许的字符 —— 它会变成一个 TOML 裸键，紧一点比宽松好
CITE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

#: 常见中文模型的上下文窗口（保守下限，按 32k 计）——只用于给界面算个量级
CTX_WINDOW = 32768

#: 建议的 top_k 区间。不是算出来的理论上限（窗口 ÷ 每页字符），
#: 而是**留出系统提示与回答余量**后的经验值——所以刻意写死一个区间，
#: 不用公式假装精确。
TOP_K_SUGGEST = (8, 20)


class ConfigError(Exception):
    """配置文件读不了 / 写不进去。界面把 ``str(exc)`` 直接显示给用户。"""


@dataclass(frozen=True)
class Field:
    """一个可编辑配置项。

    ``kind`` 决定界面用哪种控件，同时决定取值怎么折算：

    * ``text``   → 字符串，清空即写空串（显式清空是一个意思明确的动作）；
    * ``int``    → 整数（界面用 SpinBox，所以不存在「非法输入」这条路）；
    * ``secret`` → 字符串，界面用密码回显（**存的是真值，不是掩码占位**，
      否则「不改也要能原样保存」就做不到）。
    """

    section: str
    key: str
    label: str
    kind: str
    hint: str = ""
    low: int = 0
    high: int = 99999

    @property
    def path(self) -> tuple[str, str]:
        return (self.section, self.key)


#: **表单可写白名单**。表外的键（用户手写的 ``[bookmeta]``、自建节、未来新增的
#: 节）在保存时原样写回。顺序即界面顺序。
#:
#: 为什么不把 ``bookmeta`` 也放进来：它是 ``sk meta --fetch`` 的落点，界面上
#: 没有对应操作，摆一组只读回显除了占地没有别的用——真正的保证是「它不会被吞掉」，
#: 而那由白名单机制提供，与它在不在表里无关。
FIELDS: tuple[Field, ...] = (
    Field("llm", "provider", "服务商标识", "text",
          "仅作记录；请求一律按 OpenAI 兼容协议发出"),
    Field("llm", "base_url", "接口地址", "text",
          "末尾是否带 /v1 各家不同，按服务商文档填"),
    Field("llm", "model", "模型名", "text",
          "例如 deepseek-chat / glm-4-flash / moonshot-v1-8k"),
    Field("llm", "api_key", "API Key", "secret",
          "明文存在 config.toml；备份快照不含本文件，但整目录拷贝/网盘同步会带上它"),
    Field("llm", "timeout", "请求超时", "int", "单次请求超时（秒）", 5, 3600),
    Field("llm", "max_rounds", "换词轮数上限", "int",
          "AI 代检索「首轮没命中就换词」的总尝试上限", 1, 20),
    Field("embed", "model", "向量模型", "text",
          "改了它，库里已有的向量不再匹配——需要重新嵌入"),
    Field("embed", "batch", "嵌入批大小", "int",
          "显存紧张时调小；真机 8GB 上不建议超过 64", 1, 512),
    Field("embed", "cache_dir", "模型缓存目录", "text",
          "留空 = 自动探测（跳过该键的写出）"),
    Field("rag", "top_k", "召回页数 top_k", "int",
          "每次问答送进模型的页数上限——它 × 每页字符 = 上下文预算", 1, 1000),
    Field("rag", "max_chars_per_page", "每页片段长度", "int",
          "送模型的每页片段上限（字符）", 100, 100000),
)

#: 界面按 section 分卡片，这里给中文名（顺序即卡片顺序）
SECTION_LABELS: tuple[tuple[str, str], ...] = (
    ("llm", "模型服务（LLM）"),
    ("embed", "向量模型（embed）"),
    ("rag", "召回（rag）"),
)


# ---------------------------------------------------------------- 路径与小工具


def config_path(library: str | Path) -> Path:
    return Path(library) / CONFIG_NAME


def backup_path(library: str | Path) -> Path:
    """上次保存前的配置副本（``config.toml.bak``，与主文件同目录）。"""
    return config_path(library).with_name(CONFIG_NAME + BACKUP_SUFFIX)


def env_key_present() -> bool:
    """``SK_LLM_API_KEY`` 是否设了（设了就**压过**文件里的 key）。"""
    return bool(os.environ.get(srcconfig.ENV_API_KEY, "").strip())


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def fingerprint(library: str | Path) -> tuple:
    """配置文件的指纹（存在 / 大小 / mtime / 内容哈希）。

    供测试核对配置是否发生变化。
    """
    p = config_path(library)
    if not p.is_file():
        return (False, 0, 0.0, "")
    st = p.stat()
    return (True, st.st_size, round(st.st_mtime, 3), sha256_of(p))


# ---------------------------------------------------------------- 读


def read_raw(library: str | Path) -> dict:
    """**原样**读 ``config.toml``（不与 DEFAULTS 合并）。

    保存时要拿它当基底 —— 合并过的那份含大量默认值，写回会把默认值固化进文件，
    还会把「用户没设过」这件事抹掉。

    文件不存在 → ``{}``；坏 TOML → ``ConfigError``（**不抛 SystemExit**）。
    """
    path = config_path(library)
    if not path.is_file():
        return {}
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"配置文件语法错误 {path}：{exc}") from exc
    except OSError as exc:
        raise ConfigError(f"配置文件读不了 {path}：{exc}") from exc
    return data


def load_merged(library: str | Path) -> dict:
    """经 DEFAULTS 深合并后的配置（转发 ``src.config.load_config``）。

    只把 ``SystemExit`` 翻成 ``ConfigError``——这两者是同一个事实的两种呈现，
    区别只在于「谁接得住」。
    """
    try:
        return srcconfig.load_config(library)
    except SystemExit as exc:                       # CLI 语义 → 界面语义
        raise ConfigError(str(exc)) from exc


def key_state(raw: dict) -> dict:
    """API Key 的来源（``env`` / ``file`` / ``none``）与文件里的值。

    「环境变量优先」这条规矩必须在界面上**看得见**：用户改了输入框发现没生效，
    否则只能去翻文档（``llm_settings`` 的优先级注释）。
    """
    file_key = ""
    llm = raw.get("llm")
    if isinstance(llm, dict):
        file_key = str(llm.get("api_key") or "")
    env = env_key_present()
    source = "env" if env else ("file" if file_key else "none")
    return {"present": bool(env or file_key), "source": source,
            "file_key": file_key, "env_name": srcconfig.ENV_API_KEY}


def snapshot(library: str | Path) -> dict:
    """一次读齐界面需要的一切。

    坏 TOML **不抛异常**，而是把 ``error`` 填上——配置页要能在「文件坏了」的
    状态下照常打开（否则用户连修都没法修，只能去手改文件）。
    """
    path = config_path(library)
    out: dict[str, Any] = {
        "path": str(path), "exists": path.is_file(), "size": 0,
        "raw": {}, "merged": {}, "error": "",
        "key": {"present": False, "source": "none", "file_key": "",
                "env_name": srcconfig.ENV_API_KEY},
        "backup": "", "backup_exists": backup_path(library).is_file(),
    }
    if out["exists"]:
        out["size"] = path.stat().st_size
    bak = backup_path(library)
    if bak.is_file():
        out["backup"] = str(bak)
    try:
        raw = read_raw(library)
        merged = load_merged(library)
    except ConfigError as exc:
        out["error"] = str(exc)
        return out
    out["raw"] = raw
    out["merged"] = merged
    out["key"] = key_state(raw)
    return out


# ---------------------------------------------------------------- 写


def apply_form(base: dict, values: dict[tuple[str, str], Any]) -> dict:
    """把表单值写进配置副本。

    ``values`` 的键是 ``(section, key)``；**不在 ``FIELDS`` 白名单里的一律拒绝**
    ——宁可在这里响亮地报错，也不要在某天悄悄多写一个键出去。

    ``None`` 表示「删掉这一行」（如 ``cache_dir`` 被清空 → 回到「自动探测」），
    与 ``save_config`` 的「None 跳过」是同一套语义。
    """
    cfg: dict = {k: (dict(v) if isinstance(v, dict) else v)
                 for k, v in base.items()}
    allowed = {f.path for f in FIELDS}
    for (section, key), value in values.items():
        if (section, key) not in allowed:
            raise KeyError(f"不在可写白名单：{section}.{key}")
        sect = cfg.get(section)
        if not isinstance(sect, dict):
            sect = cfg[section] = {}
        if value is None:
            sect.pop(key, None)
        else:
            sect[key] = value
    return cfg


# ---------------------------------------------------------------- 自定义引注模板


def cite_key(name: str) -> str:
    return f"{CITE_PREFIX}{name}"


def valid_cite_name(name: str) -> bool:
    return bool(CITE_NAME_RE.match(name.strip()))


def cite_styles_from(raw: dict) -> dict[str, str]:
    """从 ``[cite]`` 抽出自定义模板（名 → 模板）。

    只认 ``style_`` 前缀且值为非空字符串的键 —— 与 ``cite.citation()`` 的
    ``if tmpl:`` 判断同口径（空模板等于没有，摆进列表只会让人以为它坏了）。
    """
    sect = raw.get("cite")
    if not isinstance(sect, dict):
        return {}
    return {k[len(CITE_PREFIX):]: v.strip()
            for k, v in sect.items()
            if isinstance(k, str) and k.startswith(CITE_PREFIX)
            and isinstance(v, str) and v.strip()}


def apply_cite(base: dict, styles: dict[str, str]) -> dict:
    """用界面里的自定义模板**整体替换** ``[cite]`` 的 ``style_*`` 键。

    两条与原样保留相关的规矩：

    * ``[cite]`` 里**非 ``style_`` 的键原样保留** —— 用户可能在那里写了别的东西，
      界面存一次不能吞掉；
    * ``styles`` 里没有的 ``style_*`` **视为已删除**（界面的列表就是真源）。
    """
    cfg: dict = {k: (dict(v) if isinstance(v, dict) else v)
                 for k, v in base.items()}
    old = cfg.get("cite")
    kept = ({k: v for k, v in old.items()
             if not (isinstance(k, str) and k.startswith(CITE_PREFIX))}
            if isinstance(old, dict) else {})
    kept.update({cite_key(n.strip()): t.strip()
                 for n, t in styles.items() if t.strip()})
    cfg["cite"] = kept
    return cfg


def save(library: str | Path, cfg: dict) -> dict:
    """备份 → 写盘 → 回读校验，任一步失败就回滚。

    返回 ``{"path", "backup", "bytes"}``；失败抛 ``ConfigError``。

    **不做原子写**（临时文件 + ``os.replace``）：那需要绕开 ``src.config``
    的序列化（它直接写固定路径），为了一次几百字节的写引入第二份 TOML 输出
    不划算。取而代之的是「.bak + 回读校验 + 回滚」——它覆盖的是同一个失败模式
    （文件被写坏），且用户额外得到一个可回退的副本。真正的概率风险是进程被
    强杀，那种情况下 ``.bak`` 也照样能救回来。
    """
    path = config_path(library)
    bak = backup_path(library)
    had = path.is_file()
    if had:
        try:
            shutil.copy2(path, bak)
        except OSError as exc:
            raise ConfigError(f"写前备份失败，已放弃保存：{exc}") from exc
    try:
        srcconfig.save_config(library, cfg)
        read_raw(library)                    # 回读：解析得动 = 文件是完整的
    except ConfigError as exc:
        _rollback(path, bak, had)
        raise ConfigError(f"{exc}（已回滚到保存前）") from exc
    except Exception as exc:                 # noqa: BLE001 —— 写盘失败花样多
        _rollback(path, bak, had)
        raise ConfigError(f"写入失败，已回滚到保存前：{exc}") from exc
    return {"path": str(path), "backup": str(bak) if had else "",
            "bytes": path.stat().st_size}


def _rollback(path: Path, bak: Path, had: bool) -> None:
    """把 ``.bak`` 拷回去；原本就没有文件则删掉写坏的半成品。"""
    try:
        if had and bak.is_file():
            shutil.copy2(bak, path)
        elif not had and path.is_file():
            path.unlink()
    except OSError:
        pass            # 回滚都失败了就只能把原异常报出去，别再抛一个


# ---------------------------------------------------------------- 预算


def ctx_budget(top_k: Any, max_chars_per_page: Any,
               window: int = CTX_WINDOW) -> dict:
    """``top_k × 每页字符`` 的上下文预算，用于提示可能超出模型窗口的设置。
    """
    try:
        k = max(0, int(top_k or 0))
    except (TypeError, ValueError):
        k = 0
    try:
        c = max(0, int(max_chars_per_page or 0))
    except (TypeError, ValueError):
        c = 0
    budget = k * c
    return {"top_k": k, "max_chars": c, "budget": budget, "window": window,
            "over": budget > window, "suggest": TOP_K_SUGGEST}
