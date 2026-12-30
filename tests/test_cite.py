"""页码映射 + 引用生成测试：三级来源、确认保护、GB/T 7714 / Chicago / BibTeX、元数据。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.cite import bib_entry, citation, citation_chicago, export_bib
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.mock import MockEngine
from src.pagelabel import (confirm_label, get_labels, lookup_label,
                           scan_candidates, set_label)


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]  # 含重 OCR 审计迁移
    return lib


def _seed(library: Path) -> int:
    p = library / "consume" / "申報彙訂本_1.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"fake-image")
    ingest(library, MockEngine())
    conn = connect(library / LIB_DB_NAME)
    doc_id = conn.execute("SELECT id FROM documents").fetchone()["id"]
    conn.close()
    return doc_id


def _set_meta(library: Path, doc_id: int) -> None:
    conn = connect(library / LIB_DB_NAME)
    with conn:
        conn.execute(
            """UPDATE documents SET title='申報彙訂本', author='申報館', doc_type='报纸',
                 source_archive='上海圖書館', identifier='SB-1937-001',
                 pub_year='1937', publisher='申報館' WHERE id=?""",
            (doc_id,))
    conn.close()


# ---------- 页码映射 ----------

def test_set_and_lookup_label(library: Path):
    doc_id = _seed(library)
    set_label(library, doc_id, 1, "p.45", volume="第2卷")
    lb = get_labels(library, doc_id)[0]
    assert lb["book_page_label"] == "p.45"
    assert lb["volume"] == "第2卷"
    assert lb["source"] == "manual" and lb["confidence"] == "confirmed"
    assert lookup_label(library, doc_id, 1) == "p.45"
    assert lookup_label(library, doc_id, 99) is None  # 未标注页


def test_scan_regex_candidates_and_confirm_protection(library: Path):
    doc_id = _seed(library)
    # 给 OCR 文本注入页码样式 → 正则候选
    conn = connect(library / LIB_DB_NAME)
    with conn:
        conn.execute(
            "UPDATE pages SET ocr_text='申報頭版要聞。- 123 -' WHERE document_id=?",
            (doc_id,))
    conn.close()

    r = scan_candidates(library, doc_id)
    assert r["regex"] == 1
    cand = r["candidates"][0]
    assert cand["scan_page_no"] == 1
    assert "123" in cand["book_page_label"]
    # 候选是 pending，未确认前 lookup 可见（作为提示）
    assert lookup_label(library, doc_id, 1) == cand["book_page_label"]

    # 确认后再 scan 不覆盖
    confirm_label(library, doc_id, 1, "p.123")
    r2 = scan_candidates(library, doc_id)
    assert r2["kept_confirmed"] == 1
    assert lookup_label(library, doc_id, 1) == "p.123"


def test_scan_ignores_pages_without_pattern(library: Path):
    doc_id = _seed(library)
    r = scan_candidates(library, doc_id)  # MockEngine 文本无页码模式
    assert r["regex"] == 0 and r["textlayer"] == 0
    assert get_labels(library, doc_id) == []


# ---------- 引用 ----------

def test_citation_gbt_with_and_without_page_label(library: Path):
    doc_id = _seed(library)
    _set_meta(library, doc_id)

    # 未标注页码 → 回退扫描页序并注明
    s = citation(library, doc_id, page_no=1)
    assert "申報館. 申報彙訂本[N]" in s
    assert "1937" in s
    assert "上海圖書館" in s and "SB-1937-001" in s
    assert "扫描页序" in s

    # 标注后 → 原书页码
    set_label(library, doc_id, 1, "p.45")
    s2 = citation(library, doc_id, page_no=1)
    assert "第 p.45 页" in s2
    assert "扫描页序" not in s2

    # 无页码引用
    assert "第" not in citation(library, doc_id)


def test_citation_chicago_and_bib(library: Path):
    doc_id = _seed(library)
    _set_meta(library, doc_id)
    s = citation_chicago(library, doc_id, page_no=1)
    assert s.startswith("申報館, 《申報彙訂本》, 1937")
    assert s.endswith("第 1 页（扫描页序，未标注原书页码）.")

    entry = bib_entry(library, doc_id)
    assert entry.startswith("@misc{")
    assert "title = {申報彙訂本}" in entry
    assert "档号: SB-1937-001" in entry

    path = export_bib(library)
    content = Path(path).read_text(encoding="utf-8")
    assert "@misc{" in content
    assert path.endswith("shiliao.bib")


def test_citation_nonexistent_doc(library: Path):
    with pytest.raises(ValueError):
        citation(library, 999)


# ---------- v0.3.2：golden 锁定 + 新内置格式 + 自定义模板 ----------

from src.cite import (available_styles, citation_apa, citation_gbt,
                      citation_lsyj, citation_mla, render_custom,
                      template_fields)


def _seed_full(library: Path) -> int:
    """含全部元数据的史料（golden 与模板测试的数据基座）。"""
    did = _seed(library)
    _set_meta(library, did)
    return did


def test_golden_gbt_unchanged(library: Path):
    """golden：重构后 citation_gbt 输出与重构前逐字节一致（rag/cli_ui 依赖此格式）。"""
    did = _seed_full(library)
    assert citation_gbt(library, did, 1) == (
        "申報館. 申報彙訂本[N]：申報館，1937."
        "（藏上海圖書館，档号 SB-1937-001，第 1 页（扫描页序，未标注原书页码））")


def test_golden_chicago_unchanged(library: Path):
    did = _seed_full(library)
    assert citation_chicago(library, did, 1) == (
        "申報館, 《申報彙訂本》, 1937（上海圖書館, SB-1937-001）, "
        "第 1 页（扫描页序，未标注原书页码）.")


def test_lsyj_archive_style(library: Path):
    """《历史研究》档案体：《题名》，馆藏藏，档号：X。"""
    did = _seed_full(library)  # _set_meta 带 source_archive → 档案分支
    s = citation_lsyj(library, did)
    assert s == "《申報彙訂本》，上海圖書館藏，档号：SB-1937-001。"
    s2 = citation_lsyj(library, did, 1)
    assert s2.endswith("，第 p.1 页。")  # 未标注 → p.扫描页序


def test_lsyj_publication_style(library: Path):
    """出版物体：作者：《题名》（出版地：出版社，年），第 X 页。"""
    did = _seed_full(library)
    conn = connect(library / LIB_DB_NAME)
    with conn:
        conn.execute(
            "UPDATE documents SET source_archive=NULL, identifier=NULL, "
            "pub_place='上海' WHERE id=?", (did,))
    conn.close()
    s = citation_lsyj(library, did, 1)
    assert s == "申報館：《申報彙訂本》（上海：申報館，1937），第 p.1 页。"


def test_mla_and_apa(library: Path):
    did = _seed_full(library)
    conn = connect(library / LIB_DB_NAME)
    with conn:
        conn.execute("UPDATE documents SET source_archive=NULL, identifier=NULL, "
                     "pub_place='上海' WHERE id=?", (did,))
    conn.close()
    assert citation_mla(library, did, 1) == "申報館. 《申報彙訂本》. 上海: 申報館, 1937. pp. 1."
    assert citation_apa(library, did, 1) == "申報館. (1937). 《申報彙訂本》. 上海: 申報館. p. 1."


def test_custom_template_via_config(library: Path):
    """config [cite] 自定义模板 → citation(style=名) 优先走模板。"""
    did = _seed_full(library)
    (library / "config.toml").write_text(
        '[cite]\nstyle_lsyj = "{author_fallback}：《{title}》，'
        '第{page_label}页。"\n', encoding="utf-8")
    from src.cite import citation as cite_fn
    s = cite_fn(library, did, 1, style="lsyj")
    assert s == "申報館：《申報彙訂本》，第p.1页。"
    # 未定义的自定义键回落内置
    assert cite_fn(library, did, 1, style="gb").startswith("申報館.")


def test_page_label_fallback_keeps_scan_page(library: Path):
    """{page_label} 未标注 fallback = p.扫描页序（不劣于内置 _page_ref）。"""
    did = _seed_full(library)
    f = template_fields(library, did, 1)
    assert f["page_label"] == "p.1"
    assert f["page"] == "1"
    # 标注后走原书页码
    set_label(library, did, 1, "45")
    assert template_fields(library, did, 1)["page_label"] == "45"


def test_render_custom_error_lists_legal_fields(library: Path):
    """缺字段/语法错误：报错并给出全部合法字段名。"""
    did = _seed_full(library)
    f = template_fields(library, did, 1)
    with pytest.raises(ValueError, match="合法字段"):
        render_custom("{不存在的字段}", f)
    with pytest.raises(ValueError, match="合法字段"):
        render_custom("{title", f)  # 语法错误
    # 正常渲染
    assert render_custom("{title}|{page_label}", f) == "申報彙訂本|p.1"


def test_available_styles_builtin_plus_custom(library: Path):
    assert available_styles(library) == ["gb", "chicago", "lsyj", "mla", "apa"]
    (library / "config.toml").write_text(
        '[cite]\nstyle_mynote = "{title}"\n', encoding="utf-8")
    assert available_styles(library) == ["gb", "chicago", "lsyj", "mla", "apa", "mynote"]


# ---------- v0.3.2：golden 锁定 + 新内置格式 + 自定义模板 ----------

from src.cite import (available_styles, citation_apa, citation_gbt,
                      citation_lsyj, citation_mla, render_custom,
                      template_fields)


def _seed_full(library: Path) -> int:
    """含全部元数据的史料（golden 与模板测试的数据基座）。"""
    did = _seed(library)
    _set_meta(library, did)
    return did


def test_golden_gbt_unchanged(library: Path):
    """golden：重构后 citation_gbt 输出与重构前逐字节一致（rag/cli_ui 依赖此格式）。"""
    did = _seed_full(library)
    assert citation_gbt(library, did, 1) == (
        "申報館. 申報彙訂本[N]：申報館，1937."
        "（藏上海圖書館，档号 SB-1937-001，第 1 页（扫描页序，未标注原书页码））")


def test_golden_chicago_unchanged(library: Path):
    did = _seed_full(library)
    assert citation_chicago(library, did, 1) == (
        "申報館, 《申報彙訂本》, 1937（上海圖書館, SB-1937-001）, "
        "第 1 页（扫描页序，未标注原书页码）.")


def test_lsyj_archive_style(library: Path):
    """《历史研究》档案体：《题名》，馆藏藏，档号：X。"""
    did = _seed_full(library)  # _set_meta 带 source_archive → 档案分支
    s = citation_lsyj(library, did)
    assert s == "《申報彙訂本》，上海圖書館藏，档号：SB-1937-001。"
    s2 = citation_lsyj(library, did, 1)
    assert s2.endswith("，第 p.1 页。")  # 未标注 → p.扫描页序


def test_lsyj_publication_style(library: Path):
    """出版物体：作者：《题名》（出版地：出版社，年），第 X 页。"""
    did = _seed_full(library)
    conn = connect(library / LIB_DB_NAME)
    with conn:
        conn.execute(
            "UPDATE documents SET source_archive=NULL, identifier=NULL, "
            "pub_place='上海' WHERE id=?", (did,))
    conn.close()
    s = citation_lsyj(library, did, 1)
    assert s == "申報館：《申報彙訂本》（上海：申報館，1937），第 p.1 页。"


def test_mla_and_apa(library: Path):
    did = _seed_full(library)
    conn = connect(library / LIB_DB_NAME)
    with conn:
        conn.execute("UPDATE documents SET source_archive=NULL, identifier=NULL, "
                     "pub_place='上海' WHERE id=?", (did,))
    conn.close()
    assert citation_mla(library, did, 1) == "申報館. 《申報彙訂本》. 上海: 申報館, 1937. pp. 1."
    assert citation_apa(library, did, 1) == "申報館. (1937). 《申報彙訂本》. 上海: 申報館. p. 1."


def test_custom_template_via_config(library: Path):
    """config [cite] 自定义模板 → citation(style=名) 优先走模板。"""
    did = _seed_full(library)
    (library / "config.toml").write_text(
        '[cite]\nstyle_lsyj = "{author_fallback}：《{title}》，'
        '第{page_label}页。"\n', encoding="utf-8")
    from src.cite import citation as cite_fn
    s = cite_fn(library, did, 1, style="lsyj")
    assert s == "申報館：《申報彙訂本》，第p.1页。"
    # 未定义的自定义键回落内置
    assert cite_fn(library, did, 1, style="gb").startswith("申報館.")


def test_page_label_fallback_keeps_scan_page(library: Path):
    """{page_label} 未标注 fallback = p.扫描页序（不劣于内置 _page_ref）。"""
    did = _seed_full(library)
    f = template_fields(library, did, 1)
    assert f["page_label"] == "p.1"
    assert f["page"] == "1"
    # 标注后走原书页码
    set_label(library, did, 1, "45")
    assert template_fields(library, did, 1)["page_label"] == "45"


def test_render_custom_error_lists_legal_fields(library: Path):
    """缺字段/语法错误：报错并给出全部合法字段名。"""
    did = _seed_full(library)
    f = template_fields(library, did, 1)
    with pytest.raises(ValueError, match="合法字段"):
        render_custom("{不存在的字段}", f)
    with pytest.raises(ValueError, match="合法字段"):
        render_custom("{title", f)  # 语法错误
    # 正常渲染
    assert render_custom("{title}|{page_label}", f) == "申報彙訂本|p.1"


def test_available_styles_builtin_plus_custom(library: Path):
    assert available_styles(library) == ["gb", "chicago", "lsyj", "mla", "apa"]
    (library / "config.toml").write_text(
        '[cite]\nstyle_mynote = "{title}"\n', encoding="utf-8")
    assert available_styles(library) == ["gb", "chicago", "lsyj", "mla", "apa", "mynote"]
