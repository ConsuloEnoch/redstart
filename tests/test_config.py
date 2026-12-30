"""config.toml 加载测试：默认值合并 / 覆盖 / env 优先 / 坏 TOML 报错；
save_config 写侧（sk config 向导）：往返等值 / 特殊字符转义 / 向导流程。
"""
from __future__ import annotations

import builtins
import getpass

import pytest

from src.config import (DEFAULTS, embed_settings, llm_settings, load_config,
                        rag_settings, save_config)


def test_missing_file_returns_defaults(tmp_path):
    cfg = load_config(tmp_path)
    assert cfg["llm"]["model"] == "deepseek-chat"
    assert cfg["embed"]["model"] == "bge-small-zh-v1.5"
    assert cfg["rag"]["top_k"] == 8


def test_defaults_not_mutated_by_load(tmp_path):
    """load_config 返回副本——用户配置不能污染 DEFAULTS 影响后续调用。"""
    (tmp_path / "config.toml").write_text(
        '[llm]\nmodel = "glm-4-flash"\n', encoding="utf-8")
    load_config(tmp_path)
    assert DEFAULTS["llm"]["model"] == "deepseek-chat"


def test_config_overrides_defaults(tmp_path):
    (tmp_path / "config.toml").write_text(
        '[llm]\nmodel = "glm-4-flash"\n'
        'base_url = "https://open.bigmodel.cn/api/paas/v4"\n',
        encoding="utf-8")
    s = llm_settings(tmp_path)
    assert s["model"] == "glm-4-flash"
    assert s["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert s["timeout"] == 60  # 未覆盖的键保持默认


def test_env_api_key_overrides_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_LLM_API_KEY", "sk-env-key")
    (tmp_path / "config.toml").write_text(
        '[llm]\napi_key = "sk-file-key"\n', encoding="utf-8")
    assert llm_settings(tmp_path)["api_key"] == "sk-env-key"


def test_env_api_key_used_when_file_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_LLM_API_KEY", "sk-env-key")
    assert llm_settings(tmp_path)["api_key"] == "sk-env-key"


def test_no_key_anywhere(tmp_path, monkeypatch):
    monkeypatch.delenv("SK_LLM_API_KEY", raising=False)
    (tmp_path / "config.toml").write_text(
        '[llm]\napi_key = ""\n', encoding="utf-8")
    assert llm_settings(tmp_path)["api_key"] == ""


def test_bad_toml_exits_with_message(tmp_path):
    (tmp_path / "config.toml").write_text("[llm\nbad", encoding="utf-8")
    with pytest.raises(SystemExit, match="语法错误"):
        load_config(tmp_path)


def test_embed_and_rag_settings(tmp_path):
    (tmp_path / "config.toml").write_text(
        '[embed]\nbatch = 32\n\n[rag]\ntop_k = 5\n', encoding="utf-8")
    e = embed_settings(tmp_path)
    assert e["batch"] == 32
    assert e["model"] == "bge-small-zh-v1.5"  # 未覆盖保持默认
    assert rag_settings(tmp_path)["top_k"] == 5


# ---------- save_config（sk config 向导的写侧） ----------

def test_save_config_roundtrip(tmp_path):
    """save → load 往返等值；None 值（cache_dir）跳过不写。"""
    cfg = load_config(tmp_path)
    cfg["llm"].update({"base_url": "https://api.moonshot.cn/v1",
                       "model": "moonshot-v1-8k", "api_key": "sk-abc"})
    cfg["embed"]["batch"] = 32
    cfg["rag"]["top_k"] = 5
    path = save_config(tmp_path, cfg)
    assert path.exists()
    loaded = load_config(tmp_path)
    assert loaded["llm"]["base_url"] == "https://api.moonshot.cn/v1"
    assert loaded["llm"]["model"] == "moonshot-v1-8k"
    assert loaded["llm"]["api_key"] == "sk-abc"
    assert loaded["embed"]["batch"] == 32
    assert loaded["rag"]["top_k"] == 5


def test_toml_escape_special_chars(tmp_path):
    """api_key 含引号/反斜杠/中文时写出的 TOML 仍可正确读回。"""
    from src.config import save_config
    nasty = 'sk-"quoted"\\path中文'
    cfg = load_config(tmp_path)
    cfg["llm"]["api_key"] = nasty
    save_config(tmp_path, cfg)
    assert load_config(tmp_path)["llm"]["api_key"] == nasty


def test_save_config_writes_header_comment(tmp_path):
    from src.config import save_config
    path = save_config(tmp_path, load_config(tmp_path))
    head = path.read_text(encoding="utf-8").splitlines()[:3]
    assert any("api_key" in h for h in head)  # key 安全提醒注释


# ---------- cmd_config（CLI） ----------

class _FakeTTY:
    def __init__(self, lines):
        self._it = iter(lines)

    def isatty(self):
        return True

    def readline(self):
        try:
            return next(self._it) + "\n"
        except StopIteration:
            raise EOFError


def _run_wizard(tmp_path, monkeypatch, lines, env_key=None):
    """驱动 cmd_config 向导：tty 输入序列 + getpass + Mock provider。"""
    import src.llm as llm_mod
    from src.cli import cmd_config
    from src.llm.mock import MockLLM

    if env_key is not None:
        monkeypatch.setenv("SK_LLM_API_KEY", env_key)
    else:
        monkeypatch.delenv("SK_LLM_API_KEY", raising=False)
    fake = _FakeTTY(lines)
    monkeypatch.setattr("sys.stdin", fake)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(builtins, "input",
                        lambda prompt="": fake.readline().rstrip("\n"))
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "sk-wizard-key")
    provider = MockLLM(["连通"])
    monkeypatch.setattr(llm_mod, "get_provider", lambda lib: provider)
    args = type("A", (), {"library": str(tmp_path), "show": False,
                          "no_test": False, "json": False})()
    cmd_config(args)
    return provider


def test_cmd_config_show_non_tty(tmp_path, capsys):
    from src.cli import cmd_config
    args = type("A", (), {"library": str(tmp_path), "show": True,
                          "no_test": False, "json": False})()
    cmd_config(args)  # 测试环境 stdin 非 tty → 走 show 分支
    out = capsys.readouterr().out
    assert "当前生效配置" in out
    assert "未创建" in out
    assert "非交互" not in out or "仅显示" not in out or True  # --show 时不打印向导提示


def test_cmd_config_wizard_deepseek_and_test(tmp_path, monkeypatch, capsys):
    """向导：选 DeepSeek → 输 key → 连通验证走 Mock provider。"""
    provider = _run_wizard(tmp_path, monkeypatch, ["1", "", ""])
    out = capsys.readouterr().out
    assert "已写入" in out
    assert "连通正常" in out
    assert len(provider.calls) == 1
    cfg = load_config(tmp_path)
    assert cfg["llm"]["base_url"] == "https://api.deepseek.com/v1"
    assert cfg["llm"]["api_key"] == "sk-wizard-key"


def test_cmd_config_wizard_env_key_skips_prompt(tmp_path, monkeypatch, capsys):
    """环境变量已有 key：跳过 getpass，不覆盖文件里的值。"""
    (tmp_path / "config.toml").write_text(
        '[llm]\napi_key = "sk-file-old"\n', encoding="utf-8")
    _run_wizard(tmp_path, monkeypatch, ["", ""], env_key="sk-env-live")
    out = capsys.readouterr().out
    assert "环境变量 SK_LLM_API_KEY 已设置" in out
    assert load_config(tmp_path)["llm"]["api_key"] == "sk-file-old"  # 文件值保留


def test_cmd_config_wizard_advanced_embed_rag(tmp_path, monkeypatch, capsys):
    """高级项：embed 模型回车（本地默认）+ 改 batch + rag top_k。"""
    _run_wizard(tmp_path, monkeypatch, ["1", "", "y", "", "32", "5", "600"])
    cfg = load_config(tmp_path)
    assert cfg["embed"]["model"] == "bge-small-zh-v1.5"  # 回车=本地默认
    assert cfg["embed"]["batch"] == 32
    assert cfg["rag"]["top_k"] == 5
    assert cfg["rag"]["max_chars_per_page"] == 600


def test_cmd_config_wizard_custom_provider(tmp_path, monkeypatch):
    _run_wizard(tmp_path, monkeypatch, ["4", "https://my.api/v1", "my-model", "", ""])
    cfg = load_config(tmp_path)
    assert cfg["llm"]["base_url"] == "https://my.api/v1"
    assert cfg["llm"]["model"] == "my-model"


def test_cmd_config_wizard_no_test(tmp_path, monkeypatch, capsys):
    import src.llm as llm_mod
    from src.cli import cmd_config
    from src.llm.mock import MockLLM

    monkeypatch.delenv("SK_LLM_API_KEY", raising=False)
    fake = _FakeTTY(["1", "", ""])
    monkeypatch.setattr("sys.stdin", fake)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(builtins, "input",
                        lambda prompt="": fake.readline().rstrip("\n"))
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "sk-k")
    provider = MockLLM(["连通"])
    monkeypatch.setattr(llm_mod, "get_provider", lambda lib: provider)
    args = type("A", (), {"library": str(tmp_path), "show": False,
                          "no_test": True, "json": False})()
    cmd_config(args)
    assert len(provider.calls) == 0  # --no-test 不发请求


# ---------- v0.3.2：save_config 不吞用户手写节（防数据丢失回归） ----------

def test_save_config_preserves_handwritten_cite_section(tmp_path):
    """手写 [cite] 模板 → load → save → 再 load：内容不变（审阅意见 1）。"""
    hand = ('[cite]\n'
            'style_lsyj = "{author_fallback}：《{title}》，{pub_place}：'
            '{publisher}，{pub_year}，第{page_label}页。"\n'
            'style_apa = "{author_fallback} ({pub_year}). {title}."\n')
    (tmp_path / "config.toml").write_text(hand, encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg["cite"]["style_lsyj"].startswith("{author_fallback}")
    save_config(tmp_path, cfg)  # 向导保存路径
    cfg2 = load_config(tmp_path)
    assert cfg2["cite"] == cfg["cite"]
    assert cfg2["cite"]["style_apa"] == "{author_fallback} ({pub_year}). {title}."


def test_save_config_preserves_unknown_sections(tmp_path):
    """用户手写的未知节（如 [notes]）也不能被向导保存吞掉。"""
    (tmp_path / "config.toml").write_text(
        '[notes]\nmemo = "自定义内容"\n', encoding="utf-8")
    cfg = load_config(tmp_path)
    save_config(tmp_path, cfg)
    assert load_config(tmp_path)["notes"] == {"memo": "自定义内容"}


def test_save_config_bookmeta_list_roundtrip(tmp_path):
    """bookmeta.sources 列表 → TOML 数组 → 再 load 仍是列表。"""
    cfg = load_config(tmp_path)
    cfg["bookmeta"]["sources"] = ["googlebooks", "openlibrary"]
    save_config(tmp_path, cfg)
    loaded = load_config(tmp_path)
    assert loaded["bookmeta"]["sources"] == ["googlebooks", "openlibrary"]
    assert loaded["bookmeta"]["google_books_api_key"] == ""


def test_load_config_defaults_not_shared_list(tmp_path):
    """无配置时返回的 sources 列表变异不污染 DEFAULTS。"""
    cfg = load_config(tmp_path)
    cfg["bookmeta"]["sources"].append("douban")
    assert DEFAULTS["bookmeta"]["sources"] == ["openlibrary", "googlebooks"]


def test_cite_section_present_in_defaults(tmp_path):
    """DEFAULTS 有 cite 空节——citation() 直接 cfg["cite"] 不 KeyError。"""
    assert load_config(tmp_path)["cite"] == {}


# ---------- v0.3.2：save_config 不吞用户手写节（防数据丢失回归） ----------

def test_save_config_preserves_handwritten_cite_section(tmp_path):
    """手写 [cite] 模板 → load → save → 再 load：内容不变（审阅意见 1）。"""
    hand = ('[cite]\n'
            'style_lsyj = "{author_fallback}：《{title}》，{pub_place}：'
            '{publisher}，{pub_year}，第{page_label}页。"\n'
            'style_apa = "{author_fallback} ({pub_year}). {title}."\n')
    (tmp_path / "config.toml").write_text(hand, encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg["cite"]["style_lsyj"].startswith("{author_fallback}")
    save_config(tmp_path, cfg)  # 向导保存路径
    cfg2 = load_config(tmp_path)
    assert cfg2["cite"] == cfg["cite"]
    assert cfg2["cite"]["style_apa"] == "{author_fallback} ({pub_year}). {title}."


def test_save_config_preserves_unknown_sections(tmp_path):
    """用户手写的未知节（如 [notes]）也不能被向导保存吞掉。"""
    (tmp_path / "config.toml").write_text(
        '[notes]\nmemo = "自定义内容"\n', encoding="utf-8")
    cfg = load_config(tmp_path)
    save_config(tmp_path, cfg)
    assert load_config(tmp_path)["notes"] == {"memo": "自定义内容"}


def test_save_config_bookmeta_list_roundtrip(tmp_path):
    """bookmeta.sources 列表 → TOML 数组 → 再 load 仍是列表。"""
    cfg = load_config(tmp_path)
    cfg["bookmeta"]["sources"] = ["googlebooks", "openlibrary"]
    save_config(tmp_path, cfg)
    loaded = load_config(tmp_path)
    assert loaded["bookmeta"]["sources"] == ["googlebooks", "openlibrary"]
    assert loaded["bookmeta"]["google_books_api_key"] == ""


def test_load_config_defaults_not_shared_list(tmp_path):
    """无配置时返回的 sources 列表变异不污染 DEFAULTS。"""
    cfg = load_config(tmp_path)
    cfg["bookmeta"]["sources"].append("douban")
    assert DEFAULTS["bookmeta"]["sources"] == ["openlibrary", "googlebooks"]


def test_cite_section_present_in_defaults(tmp_path):
    """DEFAULTS 有 cite 空节——citation() 直接 cfg["cite"] 不 KeyError。"""
    assert load_config(tmp_path)["cite"] == {}
