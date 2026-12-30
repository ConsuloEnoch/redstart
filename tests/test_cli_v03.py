"""v0.3 CLI 层测试：ai-search / embed / ask 的 --json 通道（mock 注入，零网络）。

cmd 函数内局部 `from src.llm import get_provider`——monkeypatch src.llm 模块
属性即可生效。embed/ask 用 --mock 走 MockEmbedder。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.llm.mock import MockLLM
from src.ocr.base import PageResult
from src.vectors import MockEmbedder, embed_missing


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _drop(library: Path, rel: str, content: bytes) -> Path:
    p = library / "consume" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


def _seed(library: Path):
    class AgriEngine:
        name = "mock-agri"

        def ocr_image(self, path):
            return PageResult(text="華北農業試驗場成立，培育小麥新品種。", conf=0.99)

    _drop(library, "農業史料/頁1.jpg", b"img-1")
    ingest(library, AgriEngine())


def _last_json(out: str) -> dict:
    """截取输出中首个 { 到末个 } 的 JSON 块（前面可能有进度条/提示文本）。"""
    return json.loads(out[out.index("{"):out.rindex("}") + 1])


def _args(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_cli_embed_json(library, capsys):
    from src.cli import cmd_embed
    _seed(library)
    args = _args(library=str(library), doc=None, docs=None, rebuild=False,
                 batch=8, mock=True, json=True)
    cmd_embed(args)
    out = _last_json(capsys.readouterr().out)
    assert out["embedded"] == 1
    assert out["model"] == "mock-embed"
    assert out["dim"] == 512


def test_cli_embed_rebuild(library, capsys):
    from src.cli import cmd_embed
    _seed(library)
    args = _args(library=str(library), doc=None, docs=None, rebuild=False,
                 batch=8, mock=True, json=True)
    cmd_embed(args)  # 首次
    capsys.readouterr()  # 消费掉首次输出，防止与后续 JSON 混读
    cmd_embed(args)  # 幂等：0 新增
    out = _last_json(capsys.readouterr().out)
    assert out["embedded"] == 0
    # rebuild → 全量重算
    args2 = _args(library=str(library), doc=None, docs=None, rebuild=True,
                  batch=8, mock=True, json=True)
    cmd_embed(args2)
    out2 = _last_json(capsys.readouterr().out)
    assert out2["embedded"] == 1


def test_cli_ai_search_json(library, capsys, monkeypatch):
    import src.llm as llm_mod
    from src.cli import cmd_ai_search
    _seed(library)
    monkeypatch.setattr(llm_mod, "get_provider",
                        lambda lib: MockLLM([json.dumps(
                            {"terms": ["華北農業試驗場"], "mode": "or",
                             "rationale": "机构名"}, ensure_ascii=False)]))
    args = _args(library=str(library), question="农业试验场",
                 yes=True, no_preview=False, rounds=None,
                 tag=None, type=None, doc=None, docs=None, year=None, confirmed_only=False, limit=50, json=True, allow_remote=True)
    cmd_ai_search(args)
    out = _last_json(capsys.readouterr().out)
    assert out["final_total"] == 1
    assert out["rounds"][0]["terms"] == ["華北農業試驗場"]
    assert "fts_query" in out["rounds"][0]


def test_cli_ask_json(library, capsys, monkeypatch):
    import src.llm as llm_mod
    from src.cli import cmd_ask
    _seed(library)
    embed_missing(library, MockEmbedder())
    monkeypatch.setattr(llm_mod, "get_provider",
                        lambda lib: MockLLM(["回答正文 [1]。"]))
    args = _args(library=str(library), question="农业试验场",
                 top_k=None, tag=None, type=None, doc=None, docs=None, year=None, confirmed_only=False,
                 mock=True, json=True)
    cmd_ask(args)
    out = _last_json(capsys.readouterr().out)
    assert out["answer"] == "回答正文 [1]。"
    assert out["sources"][0]["citation"]
    # 可追溯三字段（意见 #3）
    assert out["embed_model"] == "mock-embed"
    assert out["llm_model"] == "mock-llm"
    assert out["top_k"] == 8


def test_cli_ask_requires_vectors(library, capsys):
    from src.cli import cmd_ask
    _seed(library)  # 未 embed
    args = _args(library=str(library), question="任意",
                 top_k=None, tag=None, type=None, doc=None, docs=None, year=None, confirmed_only=False,
                 mock=True, json=True)
    with pytest.raises(SystemExit, match="sk embed"):
        cmd_ask(args)


def test_cli_ingest_flags_embed_and_time_scan(library, capsys):
    """v0.3.6 ingest --embed --time-scan：入库后自动向量化 + 时间提取；默认关。"""
    from src.cli import cmd_ingest
    # mock 引擎默认文本含「民國二十五年」→ time-scan 有候选
    _drop(library, "年譜/頁1.jpg", b"cli-era-1")
    args = _args(library=str(library), dry_run=False, engine="mock",
                 device="cpu", workers=1, embed=True, time_scan=True)
    cmd_ingest(args)
    out = capsys.readouterr().out
    assert "已向量化 1 页" in out
    assert "新候选 1 页" in out
    # 默认关（不开旗标）→ 无后处理输出
    _drop(library, "年譜二/頁1.jpg", b"cli-era-2")
    args2 = _args(library=str(library), dry_run=False, engine="mock",
                  device="cpu", workers=1, embed=False, time_scan=False)
    cmd_ingest(args2)
    out2 = capsys.readouterr().out
    assert "已向量化" not in out2 and "新候选" not in out2
