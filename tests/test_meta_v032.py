"""v0.3.2 meta 命令测试：向导 / --manual / --fetch / meta_source 取值。

全部离线：--fetch 走 monkeypatch src.bookmeta.fetch_meta；
向导用 _FakeTTY 喂输入（同 test_config 模式）。
"""
from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from src.bookmeta.base import BookMeta
from src.cli import _is_isbn, cmd_meta
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.base import PageResult


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


@pytest.fixture()
def doc_id(library: Path) -> int:
    class E:
        name = "mock"

        def ocr_image(self, path):
            return PageResult(text="華北農業試驗場民國二十五年成立。", conf=0.99)

    p = library / "consume" / "史料/頁1.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"img-1")
    ingest(library, E())
    conn = connect(library / LIB_DB_NAME)
    try:
        return conn.execute("SELECT id FROM documents").fetchone()["id"]
    finally:
        conn.close()


def _get(library: Path, doc_id: int, col: str):
    conn = connect(library / LIB_DB_NAME)
    try:
        return conn.execute(f"SELECT {col} FROM documents WHERE id=?",
                            (doc_id,)).fetchone()[col]
    finally:
        conn.close()


def _args(library, doc_id, **kw):
    base = dict(library=str(library), doc_id=doc_id, title=None, author=None,
                doc_type=None, archive=None, identifier=None, date=None,
                publisher=None, pub_place=None, pub_year=None, isbn=None,
                manual=False, fetch=None, force=False, json=False)
    base.update(kw)
    return type("A", (), base)()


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


def _tty(monkeypatch, lines):
    fake = _FakeTTY(lines)
    monkeypatch.setattr("sys.stdin", fake)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(builtins, "input",
                        lambda prompt="": fake.readline().rstrip("\n"))


# ---------- 参数式与 _is_isbn ----------

def test_isbn_detection():
    assert _is_isbn("9787532716654")
    assert _is_isbn("978-7-5327-1665-4")
    assert _is_isbn("7532716654")  # ISBN-10
    assert not _is_isbn("晚清上海")
    assert not _is_isbn("978753271665")  # 12 位


def test_param_edit_sets_manual_source(library, doc_id):
    cmd_meta(_args(library, doc_id, title="新标题", isbn="9787532716654"))
    assert _get(library, doc_id, "title") == "新标题"
    assert _get(library, doc_id, "isbn") == "9787532716654"
    assert _get(library, doc_id, "meta_source") == "manual"


def test_no_args_non_tty_shows_current(library, doc_id, capsys):
    cmd_meta(_args(library, doc_id))
    out = capsys.readouterr().out
    assert "isbn" in out and "meta_source" in out
    assert "向导" in out


def test_manual_non_tty_exits(library, doc_id):
    with pytest.raises(SystemExit, match="终端"):
        cmd_meta(_args(library, doc_id, manual=True))


# ---------- 向导 ----------

def test_wizard_edits_fields(library, doc_id, monkeypatch, capsys):
    _tty(monkeypatch, ["新标题", "李长莉", "", "中华书局", "", "1996", "",
                       "y"])
    cmd_meta(_args(library, doc_id))
    assert _get(library, doc_id, "title") == "新标题"
    assert _get(library, doc_id, "author") == "李长莉"
    assert _get(library, doc_id, "publisher") == "中华书局"
    assert _get(library, doc_id, "pub_year") == "1996"
    assert _get(library, doc_id, "meta_source") == "manual"
    out = capsys.readouterr().out
    assert "等价命令" in out
    assert "✓ 已更新" in out


def test_wizard_x_clears_field(library, doc_id, monkeypatch):
    cmd_meta(_args(library, doc_id, author="旧作者"))
    _tty(monkeypatch, ["x", "", "", "", "", "", "", "y"])  # title 输 x 清空
    cmd_meta(_args(library, doc_id))
    assert _get(library, doc_id, "title") == ""


def test_wizard_cancel_keeps_data(library, doc_id, monkeypatch, capsys):
    _tty(monkeypatch, ["不该写入", "", "", "", "", "", "", "n"])
    cmd_meta(_args(library, doc_id))
    assert _get(library, doc_id, "title") != "不该写入"
    assert "已取消" in capsys.readouterr().out


# ---------- --fetch ----------

def _patch_fetch(monkeypatch, meta=None, tried=("openlibrary", "googlebooks")):
    import src.bookmeta as bm
    monkeypatch.setattr(bm, "fetch_meta",
                        lambda lib, **kw: (meta, list(tried)))


def test_fetch_hit_fills_empty_fields(library, doc_id, monkeypatch, capsys):
    _patch_fetch(monkeypatch, BookMeta(
        title="晚清上海", author="李长莉", publisher="中华书局",
        pub_year="1996", source="openlibrary"))
    _tty(monkeypatch, ["y"])
    cmd_meta(_args(library, doc_id, fetch="晚清上海", allow_remote=True))
    assert _get(library, doc_id, "author") == "李长莉"
    assert _get(library, doc_id, "publisher") == "中华书局"
    assert _get(library, doc_id, "meta_source") == "openlibrary"  # 命中源名
    out = capsys.readouterr().out
    assert "命中" in out and "openlibrary" in out


def test_fetch_all_miss_clear_message(library, doc_id, monkeypatch, capsys):
    """全源未命中：清晰空结果提示（列出试过的源 + 建议 --manual），绝不静默。"""
    _patch_fetch(monkeypatch, None)
    cmd_meta(_args(library, doc_id, fetch="某内部资料汇编", allow_remote=True))
    out = capsys.readouterr().out
    assert "未命中" in out
    assert "openlibrary" in out and "googlebooks" in out
    assert "--manual" in out  # 引导手动录入


def test_fetch_skips_nonempty_without_force(library, doc_id, monkeypatch, capsys):
    cmd_meta(_args(library, doc_id, author="已有作者"))
    _patch_fetch(monkeypatch, BookMeta(
        title="T", author="查得作者", publisher="P", source="googlebooks"))
    _tty(monkeypatch, ["y"])
    cmd_meta(_args(library, doc_id, fetch="T", allow_remote=True))
    # author 已非空且未 --force → 跳过；publisher 空 → 回填
    assert _get(library, doc_id, "author") == "已有作者"
    assert _get(library, doc_id, "publisher") == "P"
    assert "跳过" in capsys.readouterr().out


def test_fetch_force_overwrites(library, doc_id, monkeypatch):
    cmd_meta(_args(library, doc_id, author="已有作者"))
    _patch_fetch(monkeypatch, BookMeta(
        title="T", author="查得作者", source="googlebooks"))
    _tty(monkeypatch, ["y"])
    cmd_meta(_args(library, doc_id, fetch="T", force=True, allow_remote=True))
    assert _get(library, doc_id, "author") == "查得作者"


# ---------- cite --list-fields ----------

def test_cite_list_fields(library, doc_id, capsys):
    from src.cli import cmd_cite
    cmd_meta(_args(library, doc_id, author="某作者"))
    args = type("A", (), {"library": str(library), "doc_id": None,
                          "page": None, "style": "gb", "bib": False,
                          "out": None, "list_fields": True, "json": False})()
    cmd_cite(args)
    out = capsys.readouterr().out
    assert "{title}" in out and "{page_label}" in out
    assert "p.扫描页序" in out          # fallback 说明
    assert "例: 某作者" in out          # 示例值来自库内第一条


# ---------- cite --list-fields ----------

def test_cite_list_fields(library, doc_id, capsys):
    from src.cli import cmd_cite
    cmd_meta(_args(library, doc_id, author="某作者"))
    args = type("A", (), {"library": str(library), "doc_id": None,
                          "page": None, "style": "gb", "bib": False,
                          "out": None, "list_fields": True, "json": False})()
    cmd_cite(args)
    out = capsys.readouterr().out
    assert "{title}" in out and "{page_label}" in out
    assert "p.扫描页序" in out          # fallback 说明
    assert "例: 某作者" in out          # 示例值来自库内第一条
