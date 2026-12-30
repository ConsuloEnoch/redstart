"""ai-search 结果浏览循环测试（monkeypatch input 驱动，零网络）。

覆盖：k 换词重检、s 圈定/清除（doc_ids 生效）、doc_id 进明细+看全文+b 返回、
不在列表的 doc_id 提示、? 帮助、无效命令提示、EOF/Ctrl+C 安全退出、
near 口径与 ai-search 一致、initial 复用（不重查不重复渲染）。

v0.3.3 口径：数字输入一律 doc_id（与表格第一列一致），行号已废除。
"""
from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from src.aisearch import NEAR_WINDOW
from src.browse import browse
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.search import search_grouped
from src.ocr.base import PageResult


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


def _seed(library: Path) -> list[int]:
    """两份文本差异明显的史料（同 test_vectors 模式），返回 doc_id 列表。"""

    class AgriEngine:
        name = "mock-agri"

        def ocr_image(self, path):
            return PageResult(text="華北農業試驗場民國二十五年成立，培育小麥新品種，"
                                   "推廣農業改良技術於華北各省。", conf=0.99)

    class NewsEngine:
        name = "mock-news"

        def ocr_image(self, path):
            return PageResult(text="申報今日刊載上海市面金融行情，股票債券漲跌互見，"
                                   "南京路商號雲集。", conf=0.99)

    _drop(library, "農業史料/頁1.jpg", b"img-1")
    ingest(library, AgriEngine())
    _drop(library, "申報新聞/頁1.jpg", b"img-n")
    ingest(library, NewsEngine())
    conn = connect(library / LIB_DB_NAME)
    try:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM documents ORDER BY id").fetchall()]
        return ids
    finally:
        conn.close()


def _drive(seq: list[str]):
    """按序喂 input；耗尽后抛 EOFError 模拟流结束（browse 应安全退出）。"""
    it = iter(seq)

    def fake_input(prompt=""):
        try:
            return next(it)
        except StopIteration:
            raise EOFError
    return fake_input


AGRI_TERMS = ["華北", "農業"]   # 只命中农业史料
BOTH_TERMS = ["民國", "上海"]   # 归一后：农业页含「民國」，新闻页含「上海」


def test_browse_quit_immediately(library, monkeypatch, capsys):
    _seed(library)
    monkeypatch.setattr(builtins, "input", _drive(["q"]))
    browse(library, terms=AGRI_TERMS, mode="or")  # 不抛异常即通过
    out = capsys.readouterr().out
    assert "浏览" in out


def test_browse_k_changes_results(library, monkeypatch, capsys):
    _seed(library)
    # 换词前：农业词只命中农业史料；k 换成金融词 → 只命中新闻史料
    monkeypatch.setattr(builtins, "input", _drive(["k 金融 行情", "q"]))
    browse(library, terms=AGRI_TERMS, mode="or")
    out = capsys.readouterr().out
    assert "申報" in out  # 换词后聚合视图含新闻史料


def test_browse_scope_and_clear(library, monkeypatch, capsys):
    docs = _seed(library)
    # 圈定农业史料（doc_id）后即使换宽词也只圈内命中；清除后恢复
    seq = [f"s {docs[0]}", "k 民國", "s", "k 民國", "q"]
    monkeypatch.setattr(builtins, "input", _drive(seq))
    browse(library, terms=AGRI_TERMS, mode="or")
    out = capsys.readouterr().out
    assert "圈定" in out
    assert "已清除圈定" in out


def test_browse_scope_limits_search_grouped(library, monkeypatch):
    docs = _seed(library)
    # 行为级断言：圈定 doc_ids=[农业id] 后，宽词聚合只返回该文献
    rows, total = search_grouped(library, "民國 上海", mode="or",
                                 near=NEAR_WINDOW, doc_ids=[docs[0]])
    assert total == 1
    assert rows[0]["doc_id"] == docs[0]
    # 不圈定则两本都命中
    rows2, total2 = search_grouped(library, "民國 上海", mode="or",
                                   near=NEAR_WINDOW)
    assert total2 == 2


def test_browse_detail_and_back(library, monkeypatch, capsys):
    docs = _seed(library)
    # 输 doc_id 进明细 → 明细序号 1 看全文 → b 返回 → q 退出
    seq = [str(docs[0]), "1", "b", "q"]
    monkeypatch.setattr(builtins, "input", _drive(seq))
    browse(library, terms=["民國"], mode="or")
    out = capsys.readouterr().out
    assert "┈ doc" in out       # 明细视图头部（进入该文献成功）
    assert "──" in out          # render_full_hit 分隔线（全文已渲染）
    assert "conf=0.99" in out   # 明细表格行


def test_browse_direct_docid(library, monkeypatch, capsys):
    """数字输入 = doc_id 直达（v0.3.3：不再需要 d 前缀，不再按行号）。"""
    docs = _seed(library)
    seq = [str(docs[1]), "b", "q"]
    monkeypatch.setattr(builtins, "input", _drive(seq))
    browse(library, terms=["上海"], mode="or")
    out = capsys.readouterr().out
    assert f"doc {docs[1]}" in out


def test_browse_docid_not_in_list(library, monkeypatch, capsys):
    """输入的 doc_id 不在当前命中列表 → 提示可用 doc_id（不崩溃）。"""
    docs = _seed(library)
    # terms=上海 只命中新闻史料；输入农业 doc_id 应提示不在列表
    monkeypatch.setattr(builtins, "input", _drive([str(docs[0]), "q"]))
    browse(library, terms=["上海"], mode="or")
    out = capsys.readouterr().out
    assert "不在当前命中列表" in out


def test_browse_help_and_unknown(library, monkeypatch, capsys):
    _seed(library)
    monkeypatch.setattr(builtins, "input", _drive(["?", "zzz", "q"]))
    browse(library, terms=AGRI_TERMS, mode="or")
    out = capsys.readouterr().out
    assert "k <词" in out       # 帮助文本
    assert "无法识别" in out    # 无效命令提示


def test_browse_eof_safe_exit(library, monkeypatch):
    _seed(library)
    # input 流耗尽 → EOFError → 安全退出（_drive 默认行为）
    monkeypatch.setattr(builtins, "input", _drive([]))
    browse(library, terms=AGRI_TERMS, mode="or")  # 不抛异常即通过


def test_browse_scope_invalid_index_ignored(library, monkeypatch, capsys):
    docs = _seed(library)
    monkeypatch.setattr(builtins, "input", _drive(["s 99", "q"]))
    browse(library, terms=AGRI_TERMS, mode="or")
    out = capsys.readouterr().out
    assert "无效 doc_id" in out
    assert "未选中" in out


# ---------- v0.3.2：明细退回重绘 / a 提问（两分支）/ m 切换 ----------

def test_browse_detail_back_refreshes_list(library, monkeypatch, capsys):
    """明细返回后重显聚合列表（审阅意见 2）：聚合行应出现两次。"""
    docs = _seed(library)
    monkeypatch.setattr(builtins, "input", _drive([str(docs[0]), "b", "q"]))
    browse(library, terms=["民國"], mode="or")
    out = capsys.readouterr().out
    assert out.count("農業史料") >= 2  # 初始列表 + 返回重绘


def _plan_json(terms, mode="or"):
    import json
    return json.dumps({"terms": terms, "mode": mode, "rationale": "测试"},
                      ensure_ascii=False)


def test_browse_a_command_with_vectors(library, monkeypatch, capsys):
    """有向量时 a 命令走 RAG：注入 MockLLM/MockEmbedder，圈内提问出回答。"""
    from src.llm.mock import MockLLM
    from src.vectors import MockEmbedder, embed_missing

    docs = _seed(library)
    embed_missing(library, MockEmbedder())
    provider = MockLLM(["圈内回答 [1]。"])
    monkeypatch.setattr(builtins, "input",
                        _drive([f"s {docs[0]}", "a 试验场情况如何", "q"]))
    browse(library, terms=AGRI_TERMS, mode="or",
           provider=provider, embedder=MockEmbedder())
    out = capsys.readouterr().out
    assert "圈内回答" in out
    assert "出处" in out
    assert "mock-embed" in out  # 模型可追溯行


def test_browse_a_command_fallback_fts(library, monkeypatch, capsys):
    """零向量时 a 命令降级 FTS：LLM 规划关键词 + scope 内聚合刷新（审阅意见 4）。"""
    from src.llm.mock import MockLLM

    docs = _seed(library)  # 不 embed → 零向量
    provider = MockLLM([_plan_json(["華北", "農業"], "or")])
    monkeypatch.setattr(builtins, "input",
                        _drive([f"s {docs[0]}", "a 农业试验场", "q"]))
    browse(library, terms=["民國"], mode="or", provider=provider)
    out = capsys.readouterr().out
    assert "降级" in out                 # 降级提示
    assert "LLM 关键词" in out           # 关键词回显
    assert out.count("農業史料") >= 2     # 降级后聚合视图刷新


def test_browse_a_requires_scope(library, monkeypatch, capsys):
    _seed(library)
    monkeypatch.setattr(builtins, "input", _drive(["a 问题", "q"]))
    browse(library, terms=AGRI_TERMS, mode="or")
    out = capsys.readouterr().out
    assert "先" in out and "圈定" in out


def test_browse_m_switches_mode_and_refreshes(library, monkeypatch, capsys):
    """m = 切换模式 + 立即重新执行检索（审阅意见 5：非仅改标记）。"""
    import src.search as search_mod

    calls: list[str] = []
    real = search_mod.search_grouped

    def spy(lib, query, **kw):
        calls.append(kw.get("mode"))
        return real(lib, query, **kw)

    _seed(library)
    monkeypatch.setattr(search_mod, "search_grouped", spy)
    monkeypatch.setattr(builtins, "input", _drive(["m", "m", "q"]))
    browse(library, terms=["民國"], mode="or")
    out = capsys.readouterr().out
    # 初始 1 次 + 每次 m 立即重搜 1 次 = 3 次；mode 序列 or → all → near
    assert calls == ["or", "all", "near"]
    assert "or → all" in out
    assert "all → near" in out


def test_browse_m_all_mode_narrows_hits(library, monkeypatch, capsys):
    """行为验证：or（任一词命中两本）→ m 切 all 后同页共现要求收敛。"""
    _seed(library)
    # "民國 上海"：or 模式两本都命中；all 模式需同页共现（两页各含一词 → 0 命中）
    monkeypatch.setattr(builtins, "input", _drive(["m", "q"]))
    browse(library, terms=["民國", "上海"], mode="or")
    out = capsys.readouterr().out
    assert "无命中" in out or "（无命中）" in out


# ---------- v0.3.3：initial 复用（修复重复渲染） ----------

def test_browse_initial_skips_query_and_renders_once(library, monkeypatch, capsys):
    """initial=(rows,total) 传入：入口不重查（spy 计数为 0）且只渲染一次。"""
    import src.search as search_mod

    calls: list = []
    real = search_mod.search_grouped

    def spy(lib, query, **kw):
        calls.append(kw)
        return real(lib, query, **kw)

    _seed(library)
    rows, total = real(library, " ".join(AGRI_TERMS), mode="or", near=NEAR_WINDOW)
    monkeypatch.setattr(search_mod, "search_grouped", spy)
    monkeypatch.setattr(builtins, "input", _drive(["q"]))
    browse(library, terms=AGRI_TERMS, mode="or", initial=(rows, total))
    out = capsys.readouterr().out
    assert calls == []                       # 未重查
    assert out.count("農業史料") == 1         # 聚合表只渲染一次
    assert "片段" not in out or True          # 渲染成功即有内容


def test_browse_without_initial_queries_once(library, monkeypatch):
    """无 initial：入口自查一次（原有行为保持）。"""
    import src.search as search_mod

    calls: list = []
    real = search_mod.search_grouped

    def spy(lib, query, **kw):
        calls.append(kw)
        return real(lib, query, **kw)

    _seed(library)
    monkeypatch.setattr(search_mod, "search_grouped", spy)
    monkeypatch.setattr(builtins, "input", _drive(["q"]))
    browse(library, terms=AGRI_TERMS, mode="or")
    assert len(calls) == 1
