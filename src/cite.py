"""引用生成：GB/T 7714（优先）/ Chicago 备选 / Zotero BibTeX 导出。

出处串 = 责任者 + 题名 + 文献类型 + 馆藏/档号 + 年 + 原书页码（page_labels 映射，
未标注时回退扫描页序并注明）。--full 检索输出头部内嵌的引用串与此同源（cli_ui 调用）。
"""
from __future__ import annotations

from pathlib import Path

from . import repo
from .db import LIB_DB_NAME, connect
from .pagelabel import lookup_label

# GB/T 7714 文献类型标识（简化映射：按 doc_type 猜，默认档案/其他）
_GB_TYPE_CODES = {
    "档案": "A", "archives": "A",
    "图书": "M", "book": "M", "monograph": "M",
    "期刊": "J", "journal": "J", "报纸": "N", "newspaper": "N",
    "手稿": "A", "manuscript": "A",
    "会议录": "C", "学位论文": "D", "报告": "R", "标准": "S",
}


def _doc_row(library: Path, doc_id: int) -> dict | None:
    conn = connect(library / LIB_DB_NAME)
    try:
        row = conn.execute(
            "SELECT * FROM documents WHERE id=?", (doc_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _format_page_label_cn(label: str) -> str:
    """规范化中文页码/版面出处：已有「第…版/页/頁」时不再套叠「第 … 页」。"""
    s = label.strip()
    if s.startswith("第") and s.endswith(("版", "页", "頁")):
        return s
    return f"第 {s} 页"


def _page_ref(library: Path, doc_id: int, page_no: int | None) -> str:
    """页码出处：有映射用原书页码，无则回退扫描页序（注明）。"""
    if page_no is None:
        return ""
    label = lookup_label(library, doc_id, page_no)
    if label:
        return _format_page_label_cn(label)
    return f"第 {page_no} 页（扫描页序，未标注原书页码）"


def citation_gbt(library: str | Path, doc_id: int,
                 page_no: int | None = None) -> str:
    """GB/T 7714 顺序编码制条目。"""
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    author = d.get("author") or "佚名"
    title = d["title"]
    code = _GB_TYPE_CODES.get((d.get("doc_type") or "").strip(), "Z")
    parts = [f"{author}. {title}[{code}]"]
    seg_publish = []
    if d.get("pub_place"):
        seg_publish.append(d["pub_place"])
    if d.get("publisher"):
        seg_publish.append(d["publisher"])
    if seg_publish:
        parts.append("：" + "：".join(seg_publish))
    year = d.get("pub_year") or (d.get("date_display") or "").strip()
    if year:
        parts.append(f"，{year}")
    ref = _page_ref(library, doc_id, page_no)
    head = "".join(parts) + "."
    tail = []
    if d.get("source_archive"):
        tail.append(f"藏{d['source_archive']}")
    if d.get("identifier"):
        tail.append(f"档号 {d['identifier']}")
    if ref:
        tail.append(ref)
    return head + ("（" + "，".join(tail) + "）" if tail else "")


def citation_chicago(library: str | Path, doc_id: int,
                     page_no: int | None = None) -> str:
    """Chicago 注释体（notes-bibliography 简版）。"""
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    author = d.get("author") or "佚名"
    year = d.get("pub_year") or (d.get("date_display") or "").strip() or "n.d."
    ref = _page_ref(library, doc_id, page_no)
    seg_archive = []
    if d.get("source_archive"):
        seg_archive.append(d["source_archive"])
    if d.get("identifier"):
        seg_archive.append(d["identifier"])
    s = f"{author}, 《{d['title']}》, {year}"
    if seg_archive:
        s += f"（{', '.join(seg_archive)}）"
    if ref:
        s += f", {ref}"
    return s + "."


def citation(library: str | Path, doc_id: int, page_no: int | None = None,
             style: str = "gb") -> str:
    """统一入口：自定义模板（config [cite].style_<name>）优先，再查内置。"""
    library = Path(library)
    from .config import load_config
    cite_cfg = load_config(library).get("cite") or {}
    tmpl = cite_cfg.get(f"style_{style}")
    if tmpl:
        return render_custom(tmpl, template_fields(library, doc_id, page_no))
    if style == "chicago":
        return citation_chicago(library, doc_id, page_no)
    if style == "lsyj":
        return citation_lsyj(library, doc_id, page_no)
    if style == "mla":
        return citation_mla(library, doc_id, page_no)
    if style == "apa":
        return citation_apa(library, doc_id, page_no)
    return citation_gbt(library, doc_id, page_no)


BUILTIN_STYLES = ("gb", "chicago", "lsyj", "mla", "apa")


def available_styles(library: str | Path) -> list[str]:
    """内置 + config 自定义（sk cite --style choices 用）。"""
    from .config import load_config
    cite_cfg = load_config(library).get("cite") or {}
    customs = sorted(k[len("style_"):] for k in cite_cfg if k.startswith("style_"))
    return [*BUILTIN_STYLES, *customs]


# ---------- 自定义模板（v0.3.2） ----------

# 模板可用字段：documents 元数据列 + 页码相关派生字段（--list-fields 同源）
TEMPLATE_FIELDS: dict[str, str] = {
    "title": "标题",
    "author": "作者（空则输出空串）",
    "author_fallback": "作者（空 → 佚名）",
    "doc_type": "文献类型",
    "source_archive": "馆藏机构",
    "source_collection": "馆藏全宗",
    "identifier": "档号",
    "date_display": "日期（显示用）",
    "publisher": "出版社",
    "pub_place": "出版地",
    "pub_year": "出版年",
    "isbn": "ISBN",
    "page": "扫描页序（物理页）",
    "page_label": "原书页码（未标注 → p.扫描页序，保留定位依据）",
}


def template_fields(library: str | Path, doc_id: int,
                    page_no: int | None = None) -> dict:
    """构造模板渲染字段（str.format_map 用）。"""
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    fields = {k: (d.get(k) or "") for k in TEMPLATE_FIELDS
              if k not in ("page", "page_label")}
    fields["author_fallback"] = d.get("author") or "佚名"
    fields["page"] = str(page_no) if page_no is not None else ""
    label = lookup_label(library, doc_id, page_no) if page_no is not None else None
    # 未标注 fallback：p.{扫描页序}——不劣于内置 _page_ref（保留翻书定位依据）
    fields["page_label"] = label or (f"p.{page_no}" if page_no is not None else "")
    return fields


def render_custom(template: str, fields: dict) -> str:
    """渲染自定义模板；缺字段/语法错误报错并给出全部合法字段名（不崩溃由
    调用方捕获 ValueError 决定）。"""
    try:
        return template.format_map(fields)
    except (KeyError, ValueError, IndexError) as e:
        bad = e.args[0] if isinstance(e, KeyError) else str(e)
        legal = ", ".join(k for k in fields)
        raise ValueError(f"模板渲染失败: {bad}（合法字段: {legal}）")


def citation_lsyj(library: str | Path, doc_id: int,
                  page_no: int | None = None) -> str:
    """《历史研究》通行注释体（编辑部体例随刊物微调，个性化用自定义模板兜底）。"""
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    author = d.get("author") or "佚名"
    year = d.get("pub_year") or (d.get("date_display") or "").strip()
    if d.get("source_archive") or d.get("identifier"):
        # 档案类：《题名》，馆藏藏，档号 X。
        s = f"《{d['title']}》"
        seg = []
        if d.get("source_archive"):
            seg.append(f"{d['source_archive']}藏")
        if d.get("identifier"):
            seg.append(f"档号：{d['identifier']}")
        s += "，" + "，".join(seg) + "。"
    else:
        # 出版物：作者：《题名》（出版地：出版社，年），第 X 页。
        pub = [x for x in (d.get("pub_place"), d.get("publisher")) if x]
        inner = "：".join(pub) + (f"，{year}" if year else "")
        s = f"{author}：《{d['title']}》"
        if inner:
            s += f"（{inner}）"
        s += "。"
    if page_no is not None:
        label = lookup_label(library, doc_id, page_no)
        ref = _format_page_label_cn(label) if label else f"第 p.{page_no} 页"
        s = s[:-1] + f"，{ref}。"
    return s


def citation_mla(library: str | Path, doc_id: int,
                 page_no: int | None = None) -> str:
    """MLA 9 简版（中文出版语境）。"""
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    author = d.get("author") or "佚名"
    s = f"{author}. 《{d['title']}》."
    pub = [x for x in (d.get("pub_place"), d.get("publisher")) if x]
    year = d.get("pub_year") or (d.get("date_display") or "").strip()
    if pub:
        s += " " + ": ".join(pub) + (f", {year}." if year else ".")
    elif year:
        s += f" {year}."
    if page_no is not None:
        label = lookup_label(library, doc_id, page_no)
        s += f" pp. {label or page_no}."
    return s


def citation_apa(library: str | Path, doc_id: int,
                 page_no: int | None = None) -> str:
    """APA 7 简版。"""
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    author = d.get("author") or "佚名"
    year = d.get("pub_year") or (d.get("date_display") or "").strip() or "n.d."
    s = f"{author}. ({year}). 《{d['title']}》."
    pub = [x for x in (d.get("pub_place"), d.get("publisher")) if x]
    if pub:
        s += " " + ": ".join(pub) + "."
    if page_no is not None:
        label = lookup_label(library, doc_id, page_no)
        s += f" p. {label or page_no}."
    return s


# ---------- Zotero BibTeX ----------

def _bib_key(d: dict, doc_id: int) -> str:
    base = (d.get("author") or d["title"]).strip()
    for ch in " ,;:{}[]@\\":
        base = base.replace(ch, "")
    year = d.get("pub_year") or "nd"
    return f"{base[:20]}_{year}_{doc_id}"


def bib_entry(library: str | Path, doc_id: int) -> str:
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    fields = [
        ("title", d["title"]),
        ("author", d.get("author") or ""),
        ("year", d.get("pub_year") or ""),
        ("publisher", d.get("publisher") or ""),
        ("address", d.get("pub_place") or ""),
        ("note", "；".join(x for x in [
            f"馆藏: {d['source_archive']}" if d.get("source_archive") else "",
            f"档号: {d['identifier']}" if d.get("identifier") else "",
            f"史料类型: {d['doc_type']}" if d.get("doc_type") else "",
        ] if x)),
    ]
    lines = [f"@misc{{{_bib_key(d, doc_id)},"]
    for key, val in fields:
        if val:
            lines.append(f"  {key} = {{{val}}},")
    lines.append("}")
    return "\n".join(lines)


def export_bib(library: str | Path, out: str | Path | None = None,
               doc_ids: list[int] | None = None) -> str:
    """导出 .bib（默认全部史料 → <库>/export/shiliao.bib），返回文件路径。"""
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        if doc_ids is None:
            doc_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM documents ORDER BY id")]
    finally:
        conn.close()
    entries = [bib_entry(library, did) for did in doc_ids]
    out_path = Path(out) if out else library / "export" / "shiliao.bib"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n\n".join(entries) + "\n", encoding="utf-8")
    return str(out_path)


# ---------- CSL JSON 导出 ----------

_CSL_TYPE_MAP = {
    "图书": "book", "book": "book", "monograph": "book",
    "档案": "manuscript", "archives": "manuscript", "手稿": "manuscript", "manuscript": "manuscript",
    "期刊": "document", "journal": "document", "报纸": "document", "newspaper": "document",
    "会议录": "paper-conference", "学位论文": "thesis", "报告": "report", "信札": "personal_communication",
}


def csl_json_entry(library: str | Path, doc_id: int) -> dict:
    """构造单篇史料的 CSL JSON 对象（供 Zotero 等标准书目工具导入）。"""
    library = Path(library)
    d = _doc_row(library, doc_id)
    if d is None:
        raise ValueError(f"史料 {doc_id} 不存在")
    doc_type = (d.get("doc_type") or "").strip()
    csl_type = _CSL_TYPE_MAP.get(doc_type.lower() if doc_type.isascii() else doc_type)
    if not csl_type:
        if d.get("source_archive") or d.get("source_collection") or d.get("identifier"):
            csl_type = "manuscript"
        elif d.get("publisher") or d.get("isbn"):
            csl_type = "book"
        else:
            csl_type = "document"
    entry: dict = {
        "id": d.get("uuid") or f"shiliao-doc-{doc_id}",
        "type": csl_type,
        "title": d["title"],
    }
    author = (d.get("author") or "").strip()
    if author:
        entry["author"] = [{"literal": author}]
    if d.get("publisher"):
        entry["publisher"] = d["publisher"]
    if d.get("pub_place"):
        entry["publisher-place"] = d["pub_place"]
    if d.get("isbn"):
        entry["ISBN"] = d["isbn"]
    date_display = (d.get("date_display") or "").strip()
    pub_year = d.get("pub_year")
    if date_display:
        entry["issued"] = {"raw": date_display}
    elif pub_year:
        entry["issued"] = {"date-parts": [[int(pub_year)]]}
    if d.get("source_archive"):
        entry["archive"] = d["source_archive"]
    if d.get("source_collection"):
        entry["archive_location"] = d["source_collection"]
    if d.get("identifier"):
        entry["call-number"] = d["identifier"]
    return entry


def export_csl_json(library: str | Path, out: str | Path | None = None,
                    doc_ids: list[int] | None = None) -> str:
    """导出 CSL JSON（默认全部史料 → <库>/export/shiliao.csl.json），返回文件路径。"""
    import json
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        if doc_ids is None:
            doc_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM documents ORDER BY id")]
    finally:
        conn.close()
    entries = [csl_json_entry(library, did) for did in doc_ids]
    out_path = Path(out) if out else library / "export" / "shiliao.csl.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(out_path)
