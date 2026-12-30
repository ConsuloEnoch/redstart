"""v0.4 `--json` 契约测试（P0-5）。

契约（README §3.11）：
  1. --json 时 stdout **只有一个 JSON 值**（无进度条/提示行）；
  2. 失败时输出 {"error": ...} 并以非 0 码退出；
  3. 中文不被转义（ensure_ascii=False）；
  4. api_key 绝不出现在输出里。

这里全部走 cmd_* 直接调用（不 subprocess），用 capsys 收 stdout 后整体
json.loads —— 只要多打印一行提示，loads 就会失败，契约即被守住。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from src.cli import cmd_backup, cmd_cite, cmd_config, cmd_list, cmd_meta, cmd_stats
from src.cli import cmd_bookmark
from src.db import LIB_DB_NAME, connect, init_library


def test_cli_version_and_help_show_redstart(monkeypatch, capsys):
    from src.cli import main
    from src.version import __version__

    for option in ("--version", "--help"):
        monkeypatch.setattr(sys, "argv", ["sk", option])
        with pytest.raises(SystemExit) as done:
            main()
        assert done.value.code == 0
        text = capsys.readouterr().out
        if option == "--version":
            assert text.strip() == f"水渠（Redstart） {__version__}"
        else:
            assert "水渠（Redstart）" in text and "初始化资料库目录与数据库" in text


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    conn.execute("INSERT INTO documents(id, title) VALUES (1, '申報剪報')")
    conn.commit()
    conn.close()
    return lib


def _A(**kw):
    return type("A", (), kw)()


def _one_json(capsys) -> dict:
    """stdout 必须整体就是一个 JSON 值。"""
    out = capsys.readouterr().out.strip()
    assert out, "stdout 为空"
    return json.loads(out)          # 多一行提示就会在这里炸


# ---------- 正常路径 ----------

def test_list_json(library, capsys):
    cmd_list(_A(library=str(library), limit=50, offset=0, json=True))
    d = _one_json(capsys)
    assert d["total"] == 1 and d["limit"] == 50 and d["offset"] == 0
    row = d["rows"][0]
    assert row["title"] == "申報剪報"                  # 中文不转义
    assert row["id"] == 1
    # 全目管理表要的字段必须齐（少一个 GUI 就得再查一次库）
    for k in ("doc_type", "author", "publisher", "pub_place", "pub_year",
              "isbn", "source_archive", "identifier", "date_display",
              "page_count", "pages_done", "files_count", "pdf_path",
              "vector_ratio", "tags"):
        assert k in row, f"list --json 缺字段 {k}"


def test_list_json_empty_library_is_empty_rows(tmp_path, capsys):
    lib = tmp_path / "空库"
    conn, _ = init_library(lib)
    conn.close()
    cmd_list(_A(library=str(lib), limit=50, offset=0, json=True))
    d = _one_json(capsys)
    assert d == {"total": 0, "offset": 0, "limit": 50, "rows": []}


def test_stats_json(library, capsys):
    cmd_stats(_A(library=str(library), json=True))
    d = _one_json(capsys)
    assert d["documents"] == 1
    assert "pages_by_status" in d and "engines" in d
    # 配置页「库信息」要的项
    assert d["year_range"] == {"min": None, "max": None}   # 无时间标注
    assert isinstance(d["db_size_mb"], (int, float))
    assert d["vector"]["done_pages"] == 0
    assert d["vector"]["model"] is None


def test_cite_json(library, capsys):
    cmd_cite(_A(library=str(library), doc_id=1, page=None, style="gb",
                bib=False, out=None, list_fields=False, json=True))
    d = _one_json(capsys)
    assert d["doc_id"] == 1 and d["style"] == "gb"
    assert "申報剪報" in d["citation"]
    # 未给 --page：无页码标注
    assert d["page_no"] is None
    assert d["page_label"] is None and d["page_is_labeled"] is False
    assert d["fields"]["title"] == "申報剪報"
    assert "page_label" in d["fields"]          # 模板字段齐
    assert "gb" in d["available_styles"]


def test_cite_list_fields_json(library, capsys):
    cmd_cite(_A(library=str(library), doc_id=None, page=None, style="gb",
                bib=False, out=None, list_fields=True, json=True))
    d = _one_json(capsys)
    assert any(f["name"] == "page_label" for f in d["fields"])


def test_config_json_never_leaks_key(library, capsys, monkeypatch):
    monkeypatch.setenv("SK_LLM_API_KEY", "sk-绝不能出现在输出里")
    cmd_config(_A(library=str(library), show=True, no_test=True, json=True))
    d = _one_json(capsys)
    assert d["llm"]["api_key_source"] == "env"
    assert "绝不能出现" not in json.dumps(d, ensure_ascii=False)
    assert set(d) == {"path", "exists", "llm", "embed", "rag", "cite", "bookmeta"}
    assert d["llm"]["api_key_masked"] == "***"
    assert isinstance(d["cite"]["styles"], dict)      # 自定义引注模板 style_<name>


def test_meta_read_json(library, capsys):
    cmd_meta(_A(library=str(library), doc_id=1, title=None, author=None,
                doc_type=None, archive=None, identifier=None, date=None,
                publisher=None, pub_place=None, pub_year=None, isbn=None,
                manual=False, fetch=None, force=False, json=True))
    d = _one_json(capsys)
    assert d["doc_id"] == 1
    assert d["fields"]["title"] == "申報剪報"
    assert "source_archive" in d["fields"]      # 遗留三列也在


def test_meta_edit_json(library, capsys):
    cmd_meta(_A(library=str(library), doc_id=1, title=None, author="張瀾",
                doc_type=None, archive=None, identifier=None, date=None,
                publisher=None, pub_place=None, pub_year=None, isbn=None,
                manual=False, fetch=None, force=False, json=True))
    d = _one_json(capsys)
    assert d == {"doc_id": 1, "updated": ["author"], "fields": {"author": "張瀾"}}
    conn = connect(library / LIB_DB_NAME)
    try:
        assert conn.execute("SELECT author FROM documents WHERE id=1"
                            ).fetchone()[0] == "張瀾"
    finally:
        conn.close()


def test_bookmark_list_json(library, capsys):
    cmd_bookmark(_A(library=str(library), action="list", doc_id=1,
                    title=None, page=None, level=1, json=True))
    d = _one_json(capsys)
    assert d == {"doc_id": 1, "total": 0, "rows": []}


def test_estimate_keeps_existing_backup_contract_and_does_not_write(library, capsys):
    before = set(library.rglob("*"))
    cmd_backup(_A(library=str(library), estimate=True, json=True))
    plan = _one_json(capsys)
    assert plan["enough"] and all(d["required_bytes"] > 0 for d in plan["space"])
    assert set(library.rglob("*")) == before


def test_backup_json(library, capsys):
    cmd_backup(_A(library=str(library), note="契约测试", json=True))
    d = _one_json(capsys)                     # 进度条/耗时行都不许出现
    assert set(d) == {"snapshot", "files", "bytes", "stats",
                      "verified", "format_version"}
    assert Path(d["snapshot"]).exists()
    assert d["stats"]["schema_version"] == 19


# ---------- 失败路径：{"error": ...} + 非 0 退出 ----------

def test_error_shape_and_exit_code(library, capsys):
    with pytest.raises(SystemExit) as ei:
        cmd_meta(_A(library=str(library), doc_id=999, title=None, author=None,
                    doc_type=None, archive=None, identifier=None, date=None,
                    publisher=None, pub_place=None, pub_year=None, isbn=None,
                    manual=False, fetch=None, force=False, json=True))
    assert ei.value.code != 0
    assert _one_json(capsys) == {"error": "史料 999 不存在"}


def test_error_shape_backup_missing_library(tmp_path, capsys):
    with pytest.raises(SystemExit) as ei:
        cmd_backup(_A(library=str(tmp_path / "没有这个库"), note=None, json=True))
    assert ei.value.code != 0
    assert "error" in _one_json(capsys)


def test_error_shape_cite_without_doc_id(library, capsys):
    with pytest.raises(SystemExit):
        cmd_cite(_A(library=str(library), doc_id=None, page=None, style="gb",
                    bib=False, out=None, list_fields=False, json=True))
    assert "error" in _one_json(capsys)
