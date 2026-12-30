"""入库流水线：consume 扫描、查重、多格式归并、格式路由、断点续传、失败隔离。

归并规则（与大纲一致）：
- consume/<子目录>/  → 一个史料（title=子目录名），目录内全部文件挂到该史料
- consume/<name>.<ext> → 已存在同名史料则挂载为其文件，否则新建史料
- 同一史料内：存在 .md/.txt/.docx 文本文件时，文本直接成页（免 OCR，md 优先）；
  否则对图片/PDF 逐页 OCR
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from . import repo
from .db import LIB_DB_NAME, connect
from .log import get_logger
from .ocr.base import OCREngine
from .model_access.registry import is_file_parser
from .model_access.contracts import ModelError, ProcessingCancelled, ParserDeferred
from .ocr.pdf import page_count as pdf_page_count, render_pages
from .textnorm import prepare_for_index

_log = get_logger()

TEXT_EXTS = {".md", ".txt"}
DOCX_EXTS = {".docx"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
PDF_EXTS = {".pdf"}
SUPPORTED = TEXT_EXTS | DOCX_EXTS | IMAGE_EXTS | PDF_EXTS

# docx 正文命名空间（wordprocessingml 2006 main）
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def read_docx_text(path: Path | BinaryIO) -> str:
    """零依赖提取 docx 正文段落文本（标准库 zipfile + ElementTree）。

    docx 本质是 zip，正文在 word/document.xml：每个 <w:p> 是一个段落，
    段内文本分布在 <w:t> 里。只取正文，忽略样式/批注/页眉页脚。
    每段一行，供入库按文本稿成页。
    """
    with zipfile.ZipFile(path) as z:
        xml_bytes = z.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paras = []
    for p in root.iter(f"{_W}p"):
        pieces: list[str] = []
        for node in p.iter():
            if node.tag == f"{_W}t":
                pieces.append(node.text or "")
            elif (node.tag == f"{_W}br"
                  and node.get(f"{_W}type") == "page"):
                pieces.append("\f")
        paras.append("".join(pieces))
    return "\n".join(paras)


def split_text_pages(text: str) -> list[str]:
    """按显式换页符拆分逻辑页；普通换行/段落不制造伪页码。"""
    return text.split("\f")


def decode_text(raw: bytes) -> str:
    """Validate before committing a formal text page. Never substitute bytes."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"正文不是有效 UTF-8（字节位置 {exc.start}），请先转码再导入。") from exc
    if "\0" in text:
        raise ValueError("正文含空字符，请检查文件编码并转为 UTF-8。")
    return text


def read_text_pages(path: Path) -> list[str]:
    text = decode_text(path.read_bytes())
    if path.suffix.lower() in (".md", ".markdown"):
        from .catalogue_tables import markdown_metadata
        _, text = markdown_metadata(text)
    return split_text_pages(text.replace("\r\n", "\n").replace("\r", "\n"))


def split_text_pages_with_markers(
    text: str,
    *,
    page_marker_regex: str | None = None,
    page_label_template: str | None = None,
    drop_preamble: bool = False,
) -> list[tuple[str, str | None]]:
    """拆分文本逻辑页并可选提取原书页码标签，返回 ``[(page_text, book_page_label), ...]``。

    - 未指定 ``page_marker_regex`` 时与 ``split_text_pages`` 行为完全一致（按 ``\\f`` 拆页，标签为 ``None``）。
    - 指定 ``page_marker_regex``（以 ``re.MULTILINE`` 编译）时，按匹配行切分逻辑页；
      优先使用捕获组或 ``page_label_template``（如 ``"第{1}版"`` / ``"Page {1}"``）生成原书页码标签。
      若原文未命中任何标记，则回退为单页保留全文，避免静默丢字。
    """
    if not page_marker_regex:
        return [(part, None) for part in split_text_pages(text)]
    import re
    pattern = re.compile(page_marker_regex, re.MULTILINE)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    matches = list(pattern.finditer(normalized))
    if not matches:
        return [(normalized.strip(), None)]

    def _format_label(match: re.Match[str]) -> str | None:
        groups = match.groups()
        if page_label_template:
            named = {k: (v or "") for k, v in match.groupdict().items()}
            pos = [match.group(0).strip(), *(g or "" for g in groups)]
            try:
                label = page_label_template.format(*pos, **named).strip()
            except (IndexError, KeyError, ValueError) as exc:
                raise ValueError(f"页码标签模板无效：{page_label_template!r} ({exc})") from exc
            return label or None
        if groups:
            first = next((g for g in groups if g is not None and g.strip()), None)
            if first is not None:
                return first.strip()
        raw = match.group(0).strip()
        return raw or None

    pages: list[tuple[str, str | None]] = []
    preamble = normalized[: matches[0].start()].strip()
    if preamble and not drop_preamble:
        pages.append((preamble, None))
    for idx, match in enumerate(matches):
        body_start = match.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(normalized)
        body = normalized[body_start:body_end].strip()
        pages.append((body, _format_label(match)))
    return pages or [("", None)]


@dataclass
class Unit:
    title: str
    files: list[Path]
    # GUI document tasks explicitly own their document, even when titles match.
    # Legacy CLI imports retain their historical title-based merge semantics.
    new_document: bool = False
    document_id: int | None = None
    metadata: dict | None = None
    attachment_hashes: set[str] | None = None


@dataclass
class PlanEntry:
    """预检扫描产出的单文件条目（哈希只算一次，页数预统计）。"""
    src: Path
    ext: str
    digest: str | None
    status: str          # new / dup / unsupported
    pages: int = 0       # 预估页数（仅 new 有效：PDF=实际页数，其余=1）
    size: int = 0        # 字节


def scan_plan(conn, library: Path, on_file=None, *, units: list[Unit] | None = None,store_all=False) -> list[tuple["Unit", list[PlanEntry]]]:
    """Phase-0 预检：扫 consume → 哈希（一次）→ 分类 new/dup/unsupported → 页数预估。

    on_file(i, n, path) 可选回调（CLI 显示「正在计算指纹 i/N」）。
    ingest / jobs.preflight / --dry-run 预估共用此结果，保证口径一致。
    """
    plan: list[tuple[Unit, list[PlanEntry]]] = []
    units = scan_consume(library) if units is None else units
    n_files = sum(len(u.files) for u in units)
    i = 0
    for unit in units:
        entries: list[PlanEntry] = []
        for src in unit.files:
            i += 1
            if on_file:
                on_file(i, n_files, src)
            ext = src.suffix.lower()
            if ext not in SUPPORTED and not store_all:
                entries.append(PlanEntry(src, ext, None, "unsupported",
                                         size=src.stat().st_size))
                continue
            digest = sha256_of(src)
            if repo.find_file_by_hash(conn, digest):
                entries.append(PlanEntry(src, ext, digest, "dup",
                                         size=src.stat().st_size))
                continue
            if ext in PDF_EXTS:
                try:pages = pdf_page_count(src)
                except Exception:
                    if not store_all:raise
                    pages=0
            elif ext in DOCX_EXTS:
                try:pages = len(split_text_pages(read_docx_text(src)))
                except Exception:
                    if not store_all:raise
                    pages=0
            elif ext in TEXT_EXTS:
                pages = len(read_text_pages(src))
            else:
                pages = 1
            entries.append(PlanEntry(src, ext, digest, "new", pages=pages,
                                     size=src.stat().st_size))
        plan.append((unit, entries))
    return plan


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_consume(library: Path) -> list[Unit]:
    consume = library / "consume"
    units: list[Unit] = []
    for entry in sorted(consume.iterdir()):
        if entry.is_dir():
            marker=entry / ".shiliao-import-unit.json"
            title=entry.name
            if marker.is_file():
                metadata=json.loads(marker.read_text(encoding="utf-8"))
                if metadata.get("version")!=1 or not isinstance(metadata.get("title"),str) or not metadata["title"].strip():
                    raise ValueError("导入归并标记无效")
                title=metadata["title"]
            files = sorted(p for p in entry.rglob("*") if p.is_file() and p!=marker)
            if files:
                units.append(Unit(title=title, files=files))
        elif entry.is_file():
            units.append(Unit(title=entry.stem, files=[entry]))
    return units


def _role_for(ext: str) -> tuple[str, str]:
    """返回 (role, storage 子目录)。"""
    if ext in TEXT_EXTS or ext in DOCX_EXTS:
        return "ocr_md", "derived"
    return "original", "originals"


def _store_file(library: Path, src: Path, content_hash: str, role_dir: str) -> str:
    """移动到 storage，返回库内相对路径。"""
    rel_dir = Path("storage") / role_dir / content_hash[:2]
    abs_dir = library / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    dst = abs_dir / f"{content_hash}{src.suffix.lower()}"
    if not dst.exists():
        shutil.move(str(src), str(dst))
    return str(rel_dir / dst.name)


def _fail_file(library: Path, src: Path) -> None:
    failed_dir = library / "failed"
    failed_dir.mkdir(exist_ok=True)
    dst = failed_dir / src.name
    if dst.exists():
        dst = failed_dir / f"{src.stem}_{int(time.time())}{src.suffix}"
    shutil.move(str(src), str(dst))


def _stage_original(root, entry, role_dir):
    from .originals import store_copy

    if not entry.src.is_file() or entry.src.is_symlink():
        raise ValueError('仅可登记普通原件文件。')
    relative = Path('storage') / role_dir / entry.digest[:2] / (entry.digest + entry.ext)
    return str(relative), store_copy(root, relative.as_posix(), entry.digest, entry.src)


def _remove_empty_consume_parents(library: Path, start: Path) -> None:
    """删除 consume 下因文件移走/删除而留下的空目录，绝不越过 consume。"""
    consume = (library / "consume").resolve()
    cur = start.resolve()
    while cur != consume and consume in cur.parents:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


@dataclass
class PagePlan:
    file_id: int
    doc_page_no: int
    kind: str          # text / image / pdf
    pdf_page_no: int = 0
    text_page_index: int = 0


@dataclass(frozen=True)
class ProcessResult:
    """一次页处理的可审计结果。processed = 成功页 + 失败页。"""

    done_pages: int = 0
    failed_pages: int = 0
    processed: int = 0
    cancelled: bool = False
    deferred_reason: str | None = None


def _build_page_plan(files_rows: list) -> list[PagePlan]:
    """由史料的全部文件确定页面计划（确定性、幂等）。md 优先。"""
    files_rows=[row for row in files_rows if not row.get('_exclude_body') and row.get('role')!='attachment']
    text_files = [f for f in files_rows if f["file_ext"] in TEXT_EXTS or f["file_ext"] in DOCX_EXTS]
    plan: list[PagePlan] = []
    page_no = 0
    if text_files:
        for f in text_files:
            for text_idx, _text in enumerate(f.get("_text_pages", [""])):
                page_no += 1
                plan.append(PagePlan(f["id"], page_no, "text",
                                     text_page_index=text_idx))
        return plan
    for f in files_rows:
        ext = f["file_ext"]
        if ext in IMAGE_EXTS:
            page_no += 1
            plan.append(PagePlan(f["id"], page_no, "image"))
        elif ext in PDF_EXTS:
            # 页数需要从原文件读取；调用方保证 file_path 有效
            n = f["_page_count"]
            for i in range(1, n + 1):
                page_no += 1
                plan.append(PagePlan(f["id"], page_no, "pdf", pdf_page_no=i))
    return plan


def _link_page_plan(conn, doc_id, plan):
    """Persist physical locations at registration, including pages awaiting OCR."""
    from .reader import link_source
    from .edition_scope import adopted
    row = conn.execute(f"SELECT id,source_file_id FROM {adopted(conn,'pages')} WHERE document_id=? AND page_no=?",
                       (doc_id, plan.doc_page_no)).fetchone()
    # Legacy attachments can leave an older body plan. Never guess a new pairing.
    if row and row['source_file_id'] == plan.file_id:
        link_source(conn, row['id'], plan.file_id, plan.pdf_page_no or plan.text_page_index + 1)


def _files_of_document(conn, library: Path, doc_id: int,*,tolerate_errors=False,allowed_hashes=None) -> list:
    rows = conn.execute(
        "SELECT * FROM files WHERE document_id=? ORDER BY id", (doc_id,)
    ).fetchall()
    for r in rows:
        ext = r["file_ext"]
        r = dict(r)
        if r.get('role')=='attachment':continue
        if allowed_hashes is not None and r['content_hash'] not in allowed_hashes:
            stored=conn.execute('SELECT ocr_text FROM pages WHERE document_id=? AND source_file_id=? ORDER BY page_no',(doc_id,r['id'])).fetchall()
            r['_exclude_body']=not stored
            if ext in PDF_EXTS:r['_page_count']=len(stored)
            if ext in TEXT_EXTS|DOCX_EXTS:r['_text_pages']=[row[0] or '' for row in stored]
            yield r
            continue
        if ext in PDF_EXTS:
            try:r["_page_count"] = pdf_page_count(library / r["file_path"])
            except Exception:
                if not tolerate_errors:raise
                r['_page_count']=0
        elif ext in DOCX_EXTS:
            try:r["_text_pages"] = split_text_pages(read_docx_text(library / r["file_path"]))
            except Exception:
                if not tolerate_errors:raise
                r['_text_pages']=[]
        elif ext in TEXT_EXTS:
            r["_text_pages"] = read_text_pages(library / r["file_path"])
        yield r


def _validate_parse_result(result):
    """Reject failed or unserializable responses inside the page failure boundary."""
    from .processing import ModelError
    if getattr(result, 'status', 'done') != 'done':
        raise ModelError('解析结果未成功完成，未将该页标为完成。')
    if not isinstance(result.text, str):
        raise ModelError('解析结果正文必须是字符串。')
    if hasattr(result, 'to_dict'):
        json.dumps(result.to_dict(), ensure_ascii=False, allow_nan=False)


def _registered_plan(library, source, pages, physical):
    """Recover one source using its adopted page links, not all sibling volumes."""
    row = dict(source)
    fid, ext = row['id'], row['file_ext']
    path = library / row['file_path']
    if row.get('role') == 'attachment' or not path.resolve().is_relative_to(library.resolve()):
        raise ValueError('正文来源无效或越界。')
    if ext in PDF_EXTS:
        count = pdf_page_count(path)
    elif ext in IMAGE_EXTS:
        count = 1
    elif ext in TEXT_EXTS | DOCX_EXTS:
        row['_text_pages'] = (split_text_pages(read_docx_text(path)) if ext in DOCX_EXTS
                              else read_text_pages(path))
        count = len(row['_text_pages'])
    else:
        raise ValueError('该原件无法作为正文来源。')
    plan = {}
    for page in pages:
        number = physical[page['id']]
        if page['source_file_id'] != fid or not 1 <= number <= count:
            raise ValueError('确认的物理页码已超出原件。')
        item = PagePlan(fid, page['page_no'], 'pdf' if ext in PDF_EXTS else
                        'image' if ext in IMAGE_EXTS else 'text')
        if item.kind == 'pdf':
            item.pdf_page_no = number
        elif item.kind == 'text':
            item.text_page_index = number - 1
        plan[item.doc_page_no] = item
    return plan, {fid: row}, count


def _process_pending(conn, library: Path, doc_id: int, engine: OCREngine,
                     progress=None, engines: list[OCREngine] | None = None,
                     should_cancel=None, *, pages=None, reocr: bool = False,
                     job_id: int | None = None,cooperative_writes:bool=False,physical_pages:dict[int,int]|None=None,
                     registered_source=None) -> ProcessResult:
    """断点续传核心：只处理 ocr_status != 'done' 的页。

    engines 长度 > 1 时走并发路径（producer 渲染 + worker 池 OCR + 主线程写库），
    否则串行。progress: 可选的 cli_ui.IngestProgress，逐页回调 page_done()。
    PDF 惰性逐页渲染（generator 保持打开，按需拉到目标页），整本大 PDF 不整本预 OCR；
    单页 OCR 失败自动重试一次，仍失败则标记 failed 并继续（失败隔离）。

    should_cancel: 可选 ``Callable[[], bool]``，**协作式取消**的检查点。返回 True 时
    **停在下一页开始之前**（页级粒度，与 ``CancellingEngine`` 同语义），本函数正常返回
    ``ProcessResult(cancelled=True)``；未被取消则返回页级计数。取消**不抛异常**：
    ``ingest`` 的逐页循环是 ``except Exception``，抛异常会被吞成「单页失败」；
    而若继承 ``BaseException`` 穿过并发 worker，线程会直接死掉、不投递结果，
    主线程收数循环就永久阻塞（取消变成死锁）。返回值路线对两条路径都安全。
    """
    if should_cancel is not None and should_cancel():
        return ProcessResult(cancelled=True)
    if engines and len(engines) > 1:
        if cooperative_writes:raise ValueError('云任务使用单一解析管理器；分片并发由协议层控制。')
        return _process_pending_parallel(conn, library, doc_id, engines,
                                         progress=progress,
                                         should_cancel=should_cancel,
                                         pages=pages, reocr=reocr,
                                         job_id=job_id)
    pend = list(pages) if pages is not None else repo.pending_pages(conn, doc_id)
    if not pend:
        return ProcessResult()
    # 重建页计划以定位每页来源
    if registered_source is not None:
        plan,file_by_id,count = _registered_plan(library,registered_source,pend,physical_pages)
        if hasattr(engine,'register_source'):
            engine.register_source(registered_source,count)
    else:
        files_rows = list(_files_of_document(conn, library, doc_id,tolerate_errors=getattr(engine,'skip_ocr',False),allowed_hashes=getattr(engine,'allowed_hashes',None)))
        plan = {p.doc_page_no: p for p in _build_page_plan(files_rows)}
        file_by_id = {f["id"]: f for f in files_rows}
    if physical_pages is not None and registered_source is None:
        for page in pend:
            number=physical_pages[page['id']]
            source=file_by_id.get(page['source_file_id'])
            if source is None:continue
            if source['file_ext'] in PDF_EXTS:
                if number>source['_page_count']:raise ValueError('确认的物理页码已超出原件。')
                plan[page['page_no']]=PagePlan(source['id'],page['page_no'],'pdf',pdf_page_no=number)
            elif source['file_ext'] in IMAGE_EXTS and number==1:
                plan[page['page_no']]=PagePlan(source['id'],page['page_no'],'image')
    # 每个源 PDF 一个保持打开的渲染 generator（惰性逐页，避免整本预渲染/预OCR）
    pdf_gens: dict[int, object] = {}
    deferred_reason = None
    done_pages = 0
    failed_pages = 0
    cancelled = False
    from contextlib import nullcontext
    from .library_lock import library_lock
    def write_scope():return library_lock(library,timeout=60,control=lambda:not bool(should_cancel and should_cancel())) if cooperative_writes else nullcontext()
    def unchanged(page):
        from .edition_scope import adopted
        current=conn.execute(f"SELECT * FROM {adopted(conn,'pages')} WHERE id=?",(page['id'],)).fetchone()
        if current is None or any(current[key]!=page[key] for key in (
            'document_id','page_no','source_file_id','ocr_text','ocr_status','ocr_engine',
            'review_status','uuid','version_id','head_revision_id') if key in page.keys()):
            return False
        if physical_pages is not None and 'link_count' in page.keys():
            links = conn.execute("""SELECT source_page_no FROM page_source_links
                WHERE page_id=? AND file_id=? AND role='body' AND confirmed=1 AND source_hash=?""",
                (page['id'],page['source_file_id'],file_by_id[page['source_file_id']]['content_hash'])).fetchall()
            if len(links)!=page['link_count'] or links and links[0][0]!=physical_pages[page['id']]:
                return False
        return True
    def pending_in_completion_order(remaining):
        # Cooperative processing owns one source at a time. Preserve the page's
        # database identity even when a later HTTP fragment becomes ready first.
        if cooperative_writes and hasattr(engine,'ready_pages'):
            mapped=[plan.get(page['page_no']) for page in remaining]
            if all(p and p.kind!='text' and p.file_id==mapped[0].file_id for p in mapped):
                source=library/file_by_id[mapped[0].file_id]['file_path']
                by_number={p.pdf_page_no or 1:page for p,page in zip(mapped,remaining)}
                try:
                    for number in engine.ready_pages(source,by_number):
                        yield by_number.pop(number)
                except (ProcessingCancelled,ParserDeferred):raise
                except Exception:
                    # Preparation errors still use the normal per-page failure
                    # handling below, including progress and persisted reasons.
                    yield from by_number.values()
                return
        yield from remaining

    def page_inputs():
        # Commit reliable PDF text through the normal page transaction before
        # building any remote fragments. Only page identities stay in memory.
        local = set()
        if is_file_parser(engine):
            for fid, frow in file_by_id.items():
                source = library / frow['file_path']
                by_number = {p.pdf_page_no or 1: row for row in pend
                             if (p := plan.get(row['page_no'])) and p.file_id == fid and p.kind != 'text'}
                if not by_number:
                    continue
                if not reocr and frow['file_ext'] in PDF_EXTS and hasattr(engine, 'pdf_text_pages'):
                    for number, text in engine.pdf_text_pages(source, by_number):
                        page = by_number.pop(number)
                        local.add(page['id'])
                        yield page, text
                if by_number:
                    engine.configure_file(source, list(by_number))
        remaining = [row for row in pend if row['id'] not in local]
        if remaining:
            for page in pending_in_completion_order(remaining):
                yield page, None

    try:
        for page, local_text in page_inputs():
            if should_cancel is not None and should_cancel():
                cancelled = True
                break                 # 页级取消：已落库页保留，剩余页仍 pending
            p = plan.get(page["page_no"])
            if p and hasattr(engine,'allows_source') and not engine.allows_source(library/file_by_id[p.file_id]['file_path']):continue
            if p and progress and hasattr(progress,'before_page') and not progress.before_page(p.file_id):continue
            if p and local_text is None and getattr(engine,'skip_ocr',False) and p.kind!='text':continue
            if p is None:
                exc = RuntimeError(f"page {page['page_no']} 无法映射到源文件")
                with write_scope(),conn:
                    if reocr:repo.record_page_ocr_attempt(conn,page['id'],job_id,getattr(engine,'name','?'),'failed',str(exc))
                    elif not cooperative_writes or unchanged(page):repo.mark_page_failed(conn,page['id'],getattr(engine,'name','?'))
                    repo.log(conn,'failed',document_id=doc_id,engine=getattr(engine,'name','?'),detail=str(exc),
                             file_id=page['source_file_id'],job_id=job_id,page_no=page['page_no'])
                failed_pages += 1
                if progress:
                    progress.page_done()
                continue
            frow = file_by_id[p.file_id]
            if local_text is None and p.kind!='text' and hasattr(engine,'should_process_page') and not engine.should_process_page(library/frow['file_path'],p.pdf_page_no or 1):continue
            started = time.time()
            page_failed=False
            try:
                result = None
                if hasattr(engine,'bind_source'):engine.bind_source(library/frow['file_path'])
                if should_cancel is not None and hasattr(engine,'set_control') and not getattr(engine,'_control',None):
                    engine.set_control(lambda source: not should_cancel())
                if local_text is not None:
                    text, conf, eng = local_text, None, "text-import:pdf"
                elif p.kind == "text":
                    text = frow["_text_pages"][p.text_page_index]
                    conf, eng = 1.0, "text-import"
                elif is_file_parser(engine):
                    result=engine.ocr_file_page(library/frow['file_path'],p.pdf_page_no or 1)
                    text,conf,eng=result.text,result.conf,engine.name
                else:
                    # 取得 OCR 输入（图片路径 / PDF 渲染页），OCR 单独重试
                    if p.kind == "image":
                        ocr_input = str(library / frow["file_path"])
                    else:  # pdf：惰性拉 generator 到目标页
                        if p.file_id not in pdf_gens:
                            pdf_gens[p.file_id] = (render_pages(library / frow["file_path"]) if getattr(engine,'render_dpi',300)==300 else render_pages(library / frow["file_path"],dpi=engine.render_dpi))
                        gen = pdf_gens[p.file_id]
                        ocr_input = None
                        while True:
                            pdf_pno, img = next(gen)
                            if pdf_pno == p.pdf_page_no:
                                ocr_input = img
                                break
                            if pdf_pno > p.pdf_page_no:
                                raise RuntimeError(
                                    f"PDF 页序错乱: 需要 {p.pdf_page_no}，已到 {pdf_pno}")
                        if ocr_input is None:
                            raise RuntimeError("PDF 页不可达")
                    result = None
                    last_exc: Exception | None = None
                    for attempt in ((1,2) if getattr(engine,'retry_safe',True) else (1,)):
                        try:
                            result = engine.ocr_image(ocr_input)
                            last_exc = None
                            break
                        except Exception as exc:
                            last_exc = exc
                    if last_exc is not None:
                        raise last_exc
                    text, conf, eng = result.text, result.conf, engine.name

                if result is not None: _validate_parse_result(result)
                norm, seg = prepare_for_index(text)
                with write_scope(),conn:
                    if cooperative_writes and not unchanged(page):
                        raise ModelError('该页在解析期间已由其他任务更新；保留较新正文，本任务结果未覆盖。')
                    if reocr and cooperative_writes and page['review_status']=='corrected' and (page['ocr_text'] or '')==text:
                        conn.execute("""INSERT INTO page_previous_text(page_id,text) VALUES(?,?)
                            ON CONFLICT(page_id) DO UPDATE SET text=excluded.text,created_at=datetime('now')""",(page['id'],text))
                    repo.fill_page(conn, page["id"], text=text, norm=norm, seg=seg,
                                   engine=eng, conf=conf, parse_result=result,
                                   source={"file_id": p.file_id,
                                           "page_no": p.pdf_page_no or p.text_page_index + 1,
                                           "document_page_no": p.doc_page_no})
                    _link_page_plan(conn, doc_id, p)
                    if result is not None and job_id is not None:
                        from .ocr_usage import record_quality
                        record_quality(conn, job_id, doc_id, page['page_no'], result)
                    if reocr:
                        repo.invalidate_page_vector(conn, page["id"])
                        if cooperative_writes:conn.execute("UPDATE pages SET review_status='pending' WHERE id=?", (page['id'],))
                        repo.record_page_ocr_attempt(
                            conn, page["id"], job_id, eng, "done")
                    repo.log(conn, "reocr" if reocr else "ingest",
                             file_id=p.file_id,job_id=job_id,page_no=page['page_no'],
                             document_id=doc_id, engine=eng,
                             detail=f"page {page['page_no']} done",
                             elapsed_ms=int((time.time() - started) * 1000))
                done_pages += 1
            except ParserDeferred:
                raise
            except ProcessingCancelled:
                if progress and hasattr(progress,'file_stopped') and progress.file_stopped(p.file_id) and not (should_cancel and should_cancel()):continue
                cancelled=True
                break
            except Exception as exc:  # 单页失败不中断批次
                page_failed=True
                _log.warning("页处理失败: doc#%s page %s: %s", doc_id, page["page_no"], exc)
                with write_scope(),conn:
                    if reocr:
                        repo.record_page_ocr_attempt(
                            conn, page["id"], job_id,
                            getattr(engine, "name", "?"), "failed", str(exc))
                    elif not cooperative_writes or unchanged(page):
                        repo.mark_page_failed(conn, page["id"],
                                              getattr(engine, "name", "?"))
                    repo.log(conn, "reocr_failed" if reocr else "failed",
                             file_id=p.file_id,job_id=job_id,page_no=page['page_no'],
                             document_id=doc_id,
                             engine=getattr(engine, "name", "?"),
                             detail=f"page {page['page_no']}: {exc}")
                failed_pages += 1
                if progress and hasattr(progress,'file_page_error'):progress.file_page_error(p.file_id,exc)
            if progress:
                if p and hasattr(progress,'committed_page'):
                    progress.committed_page(conn,p.file_id,page['id'],page_failed)
                elif p and hasattr(progress,'file_page_done'):
                    progress.file_page_done(p.file_id,page_failed,page_id=page['id'])
                progress.page_done()
    except ParserDeferred as exc:
        deferred_reason = str(exc)
        if progress and hasattr(progress,'file_page_error'):
            for fid in file_by_id:
                progress.file_page_error(fid,exc)
    finally:
        if hasattr(engine,'release_source'):
            for row in file_by_id.values():
                engine.release_source(library / row['file_path'])
        for g in pdf_gens.values():
            close = getattr(g, "close", None)
            if close:
                close()
    return ProcessResult(done_pages=done_pages, failed_pages=failed_pages,
                         processed=done_pages + failed_pages,
                         cancelled=cancelled, deferred_reason=deferred_reason)


def _process_pending_parallel(conn, library: Path, doc_id: int,
                              engines: list[OCREngine], progress=None,
                              should_cancel=None, *, pages=None,
                              reocr: bool = False,
                              job_id: int | None = None) -> ProcessResult:
    """有界 Future 池并发 OCR；临时 PDF 图片活到最后一个使用者结束。

    SQLite 仍只在调用线程写入。取消停止提交新页、取消尚未启动的 Future，
    正在运行的页做完后落库；没有任意超时截断，也没有 daemon 线程遗留。
    """
    import queue
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    def cancel_requested() -> bool:
        return should_cancel is not None and bool(should_cancel())

    if cancel_requested():
        return ProcessResult(cancelled=True)
    pend = list(pages) if pages is not None else repo.pending_pages(conn, doc_id)
    if not pend:
        return ProcessResult()

    files_rows = list(_files_of_document(conn, library, doc_id,allowed_hashes=getattr(engines[0],'allowed_hashes',None)))
    plan = {p.doc_page_no: p for p in _build_page_plan(files_rows)}
    file_by_id = {f["id"]: f for f in files_rows}
    if is_file_parser(engines[0]):
        for fid,frow in file_by_id.items():engines[0].configure_file(library/frow['file_path'],[p.pdf_page_no or 1 for row in pend if (p:=plan.get(row['page_no'])) and p.file_id==fid and p.kind!='text'])
    engine_q: "queue.Queue[OCREngine]" = queue.Queue()
    for eng in engines:
        engine_q.put(eng)
    pdf_gens: dict[int, object] = {}
    pending = {}
    max_pending = max(1, len(engines) * 2)
    done_pages = 0
    failed_pages = 0
    cancelled = False

    def prepare(page, p: PagePlan, frow) -> dict:
        item = {"page": page, "kind": p.kind, "src": None,
                "ext": frow["file_ext"], "t0": time.time(),'file_id':p.file_id,'file_path':str(library/frow['file_path']),'file_page':p.pdf_page_no or p.text_page_index + 1}
        if p.kind == "text":
            item["text"] = frow["_text_pages"][p.text_page_index]
        elif p.kind == "image":
            item["src"] = str(library / frow["file_path"])
        elif is_file_parser(engines[0]):pass
        else:
            if p.file_id not in pdf_gens:
                pdf_gens[p.file_id] = (render_pages(library / frow["file_path"]) if getattr(engines[0],'render_dpi',300)==300 else render_pages(library / frow["file_path"],dpi=engines[0].render_dpi))
            gen = pdf_gens[p.file_id]
            while True:
                pdf_pno, img = next(gen)
                if pdf_pno == p.pdf_page_no:
                    item["src"] = img
                    break
                if pdf_pno > p.pdf_page_no:
                    raise RuntimeError(
                        f"PDF 页序错乱: 需要 {p.pdf_page_no}，已到 {pdf_pno}")
        return item

    def run_item(item: dict) -> dict:
        if progress and hasattr(progress,'file_stopped') and progress.file_stopped(item['file_id']):return item|{'skipped':True}
        eng = engine_q.get()
        try:
            if hasattr(eng,'bind_source'):eng.bind_source(item['file_path'])
            if hasattr(eng,'set_control') and not getattr(eng,'_control',None):
                eng.set_control(lambda source: not cancel_requested())
            if item["kind"] == "text":
                item.update(text=item["text"], conf=1.0,
                            engine="text-import")
            else:
                result = None
                last_exc: BaseException | None = None
                for _attempt in ((1,2) if getattr(eng,'retry_safe',True) else (1,)):
                    try:
                        result = eng.ocr_file_page(item['file_path'],item['file_page']) if is_file_parser(eng) else eng.ocr_image(item["src"])
                        _validate_parse_result(result)
                        last_exc = None
                        break
                    except BaseException as exc:       # 线程必须把异常交回协调者
                        last_exc = exc
                if last_exc is not None:
                    raise last_exc
                item.update(text=result.text, conf=result.conf, engine=eng.name,
                            parse_result=result)
        except BaseException as exc:                   # Future 永远返回可审计结果
            item["error"] = exc
        finally:
            engine_q.put(eng)
        return item

    def drain_result(result: dict) -> None:
        nonlocal done_pages, failed_pages, cancelled
        if result.get('skipped'):return
        page = result["page"]
        started = result.get("t0", time.time())
        if "error" in result:
            exc = result["error"]
            if isinstance(exc,ProcessingCancelled):
                if progress and hasattr(progress,'file_stopped') and progress.file_stopped(result['file_id']) and not cancel_requested():return
                cancelled=True
                return
            _log.warning("页处理失败: doc#%s page %s: %s",
                         doc_id, page["page_no"], exc)
            with conn:
                if reocr:
                    repo.record_page_ocr_attempt(
                        conn, page["id"], job_id,
                        getattr(engines[0], "name", "?"), "failed", str(exc))
                else:
                    repo.mark_page_failed(conn, page["id"],
                                          getattr(engines[0], "name", "?"))
                repo.log(conn, "reocr_failed" if reocr else "failed",
                         file_id=page['source_file_id'],job_id=job_id,page_no=page['page_no'],
                         document_id=doc_id,
                         engine=getattr(engines[0], "name", "?"),
                         detail=f"page {page['page_no']}: {exc}")
            failed_pages += 1
        else:
            norm, seg = prepare_for_index(result["text"])
            with conn:
                repo.fill_page(conn, page["id"], text=result["text"], norm=norm,
                               seg=seg, engine=result["engine"], conf=result["conf"],
                               parse_result=result.get("parse_result"),
                               source={"file_id": result["file_id"],
                                       "page_no": result["file_page"],
                                       "document_page_no": page["page_no"]})
                from .reader import link_source
                link_source(conn, page['id'], result['file_id'], result['file_page'])
                if reocr:
                    repo.invalidate_page_vector(conn, page["id"])
                    repo.record_page_ocr_attempt(
                        conn, page["id"], job_id, result["engine"], "done")
                repo.log(conn, "reocr" if reocr else "ingest",
                         file_id=result['file_id'],job_id=job_id,page_no=page['page_no'],
                         document_id=doc_id, engine=result["engine"],
                         detail=f"page {page['page_no']} done",
                         elapsed_ms=int((time.time() - started) * 1000))
            done_pages += 1
        if progress:
            if hasattr(progress,'file_page_done'):progress.file_page_done(result.get('file_id',page['source_file_id']),'error' in result,page_id=page['id'])
            progress.page_done()

    def collect(*, block: bool) -> int:
        if not pending:
            return 0
        timeout = None if block else 0
        completed, _ = wait(tuple(pending), timeout=timeout,
                            return_when=FIRST_COMPLETED)
        for future in completed:
            pending.pop(future, None)
            if future.cancelled():
                continue
            drain_result(future.result())
        return len(completed)

    try:
        with ThreadPoolExecutor(max_workers=len(engines),
                                thread_name_prefix="sk-ocr") as executor:
            for page in pend:
                while len(pending) >= max_pending:
                    if cancel_requested():
                        cancelled = True
                        break
                    collect(block=True)
                if cancelled or cancel_requested():
                    cancelled = True
                    break
                p = plan.get(page["page_no"])
                if p and hasattr(engines[0],'allows_source') and not engines[0].allows_source(library/file_by_id[p.file_id]['file_path']):continue
                if p and getattr(engines[0],'skip_ocr',False) and p.kind!='text':continue
                if p and p.kind!='text' and hasattr(engines[0],'should_process_page') and not engines[0].should_process_page(library/file_by_id[p.file_id]['file_path'],p.pdf_page_no or 1):continue
                if p and progress and hasattr(progress,'before_page'):
                    if progress.pause_requested(p.file_id):
                        while pending:collect(block=True)
                    if not progress.before_page(p.file_id):continue
                if p is None:
                    drain_result({"page": page, "t0": time.time(),
                                  "error": RuntimeError(
                                      f"page {page['page_no']} 无法映射到源文件")})
                    continue
                try:
                    item = prepare(page, p, file_by_id[p.file_id])
                except BaseException as exc:
                    drain_result({"page": page, "t0": time.time(), "error": exc})
                    continue
                future = executor.submit(run_item, item)
                pending[future] = item

            if cancel_requested():
                cancelled = True
            if cancelled:
                for future in tuple(pending):
                    future.cancel()
            while pending:
                collect(block=True)       # running 页完成；cancelled Future 直接移除
    finally:
        for gen in pdf_gens.values():
            close = getattr(gen, "close", None)
            if close:
                close()

    return ProcessResult(done_pages=done_pages, failed_pages=failed_pages,
                         processed=done_pages + failed_pages,
                         cancelled=cancelled)


def ingest(library: str | Path, engine: OCREngine, *,
           job_id: int | None = None, progress=None,
           engines: list[OCREngine] | None = None,
           should_cancel=None, _locked: bool = False,
           units: list[Unit] | None = None,
           resume_doc_ids: list[int] | None = None,register_only:bool=False) -> dict:
    """批量入库。

    job_id: 由 cli 层通过 jobs.create_job() 预先创建的作业号（None 则不记录）。
    progress: 可选 cli_ui.IngestProgress，unit/doc_pages/page_done/note 事件回调。
    engines: 并发引擎池（长度 > 1 启用并发路径；默认 [engine] 串行）。
    should_cancel: 可选 ``Callable[[], bool]``，协作式取消检查点（页级粒度、
        **返回而不抛异常**）。返回 True 后本函数尽快收尾并按当前状态记账：
        已落库的页保留，剩余页仍是 ``pending``，重跑即续传。
        **取消不改变返回值的形状** —— summary 照常给，另加 ``"cancelled": True``
        与 ``"processed"``（本次真正写了多少页），调用方看这个键决定怎么报。
    Ctrl+C 由 cli 层捕获并标记作业 cancelled；本函数保证逐页落库，重跑即续传。
    """
    library = Path(library)
    if not _locked:
        from .library_lock import library_lock
        with library_lock(library):
            return ingest(library, engine, job_id=job_id, progress=progress,
                          engines=engines, should_cancel=should_cancel,
                          _locked=True,units=units,resume_doc_ids=resume_doc_ids,register_only=register_only)
    conn = connect(library / LIB_DB_NAME)
    engines = engines if engines and len(engines) > 1 else None
    summary = {"units": 0, "files_in": 0, "skip_dup": 0, "failed": 0,
               "failed_pages": 0, "processed": 0, "docs": set()}
    cancelled = False

    def _item(path: str, digest, status: str, reason=None, doc_id=None, fid=None):
        if job_id is not None:
            from .jobs import record_item
            record_item(conn, job_id, path, digest, status, reason, doc_id, fid)

    def _sync_job():
        if job_id is not None:
            from .jobs import sync_job_counts
            sync_job_counts(conn, job_id)

    def _stop() -> bool:
        """统一的取消查询：没有注入回调时恒 False（CLI 靠 Ctrl+C 走别的路）。"""
        return should_cancel is not None and bool(should_cancel())

    def _discard_duplicate(e: PlanEntry) -> None:
        # 只有当前数据库已确认同哈希，才允许删除 consume 副本。
        if not repo.find_file_by_hash(conn, e.digest):
            raise RuntimeError('重复文件未经数据库确认，拒绝删除')
        original = str(e.src)
        try:
            e.src.unlink()
            _remove_empty_consume_parents(library, e.src.parent)
        except OSError as exc:
            repo.log(conn, 'failed', job_id=job_id, detail=f'duplicate cleanup: {exc}')
            conn.commit();summary['failed'] += 1
            _item(original, e.digest, 'failed', reason=f'dup-delete-failed: {exc}')
            if progress:progress.note(f'重复文件删除失败，已保留: {e.src.name}: {exc}')
        else:
            repo.log(conn, 'skip_dup', job_id=job_id, detail=f'deleted duplicate: {e.src.name}')
            conn.commit();summary['skip_dup'] += 1
            _item(original, e.digest, 'skipped', reason='dup')
            if progress and hasattr(progress,'file_duplicate'):progress.file_duplicate(e.digest)
            if progress:progress.note(f'重复文件已删除: {e.src.name}')

    try:
        # Phase-0 预检：哈希一次、页数预统计（进度条全局总量由此而来）
        # A newly admitted desktop document passes an explicit empty scope.
        # Never scan the rest of a large library twice to throw that work away.
        pending_where = "ocr_status != 'done'"
        pending_params = ()
        if resume_doc_ids is not None:
            pending_where += " AND document_id IN (SELECT value FROM json_each(?))"
            pending_params = (json.dumps(list(resume_doc_ids)),)
        resume_pending = (conn.execute("SELECT count(*) FROM pages WHERE " + pending_where,
                                      pending_params).fetchone()[0] if resume_doc_ids != [] else 0)

        def _scan_cb(i, n, path):
            if progress:
                progress.note(f"预检 {i}/{n}: {path.name}")
            _log.debug("预检 %d/%d: %s", i, n, path)

        plan = scan_plan(conn, library, on_file=_scan_cb,store_all=register_only,**({"units":units} if units is not None else {}))
        n_units = len(plan)
        est_pages = sum(e.pages for _, entries in plan
                        for e in entries if e.status == "new")
        _log.info("预检完成: %d 个单元，新增页约 %d，库内待续传页 %d",
                  n_units, est_pages, resume_pending)
        if progress:
            progress.start(n_units, total_pages=est_pages + resume_pending)

        for idx, (unit, entries) in enumerate(plan, 1):
            if _stop():
                cancelled = True
                break                 # 单元之间的取消点：这一单元一个文件都还没动
            summary["units"] += 1
            _log.info("单元 %d/%d: %s（%d 个文件）", idx, n_units, unit.title, len(unit.files))
            if progress:
                progress.unit(idx, unit.title)

            # 第一遍：按预检结果分流（文档只在有新文件入库时才创建，避免空壳）
            # 同批次前面的单元可能刚写入相同哈希，不能复用过期的预检分类。
            for e in entries:
                if e.status=='new' and repo.find_file_by_hash(conn,e.digest):e.status='dup'
            new_entries = [e for e in entries if e.status == "new"]
            for e in entries:
                if e.status == "unsupported":
                    _fail_file(library, e.src)
                    repo.log(conn, "failed", job_id=job_id,
                             detail=f"unsupported: {e.src.name}")
                    conn.commit()
                    summary["failed"] += 1
                    _item(str(e.src), None, "failed", reason=f"unsupported: {e.ext}")
                    if progress:
                        progress.note(f"不支持格式 {e.ext}，移入 failed/: {e.src.name}")
                elif e.status == "dup":
                    _discard_duplicate(e)

            if not new_entries:
                _sync_job()
                continue  # 无新文件：不留空壳，待续传页由末尾 resume 兜底

            doc = repo.get_document(conn,unit.document_id) if unit.document_id is not None else None if unit.new_document else repo.find_document_by_title(conn, unit.title)
            if unit.document_id is not None and doc is None:raise ValueError('任务所属文献已不存在。')
            eligible=[entry for entry in new_entries if not progress or not hasattr(progress,'before_file') or progress.before_file(entry.digest)]
            if not eligible:continue
            registered=[];created=[];duplicates=[]
            try:
                with conn:
                    conn.execute('BEGIN IMMEDIATE')
                    doc_id=doc['id'] if doc else repo.create_document(conn,unit.title)
                    # Finish the registration boundary before honouring OCR
                    # cancellation so every committed original has its pages.
                    for e in eligible:
                        if repo.find_file_by_hash(conn,e.digest):
                            duplicates.append(e);continue
                        role,role_dir=_role_for(e.ext)
                        if unit.attachment_hashes and e.digest in unit.attachment_hashes:role='attachment'
                        rel,is_new=_stage_original(library,e,role_dir)
                        if is_new:created.append(library/rel)
                        fid=repo.add_file(conn,doc_id,role,rel,e.ext,e.digest)
                        repo.log(conn,'ingest',document_id=doc_id,file_id=fid,job_id=job_id,detail=f'stored as {role}')
                        if job_id is not None:
                            from .jobs import record_item
                            record_item(conn,job_id,str(e.src),e.digest,'done',document_id=doc_id,file_id=fid,commit=False)
                        registered.append((e,fid,role,library/rel))
                    if doc is None and len(registered) == 1 and registered[0][0].ext in (".md", ".markdown") and registered[0][2] != "attachment":
                        from .catalogue_tables import markdown_metadata
                        from .item_time import set_item_time
                        original = registered[0][3]
                        with original.open("r", encoding="utf-8-sig") as stream:
                            yaml_fields, _ = markdown_metadata(stream.read(65551))
                        if yaml_fields:
                            repo.apply_meta(conn, doc_id, yaml_fields, "markdown", commit=False)
                            if yaml_fields.get("item_time"):
                                set_item_time(conn, doc_id, yaml_fields["item_time"])
                            for tag in yaml_fields.get("tags", []):
                                repo.add_tag(conn, doc_id, tag)
                    if unit.metadata and doc is None:
                        repo.apply_meta(conn,doc_id,unit.metadata,'manual',commit=False)
                        for tag in unit.metadata.get('tags',[]):repo.add_tag(conn,doc_id,tag)
                    files_rows=list(_files_of_document(conn,library,doc_id,tolerate_errors=register_only,allowed_hashes=getattr(engine,'allowed_hashes',None)))
                    for p in _build_page_plan(files_rows):
                        repo.ensure_page_placeholder(conn,doc_id,p.doc_page_no,p.file_id)
                        _link_page_plan(conn,doc_id,p)
                    repo.update_document_status(conn,doc_id)
            except BaseException:
                for target in created:
                    try:target.unlink(missing_ok=True)
                    except OSError:_log.exception('回滚后未能清理存储副本')
                raise
            summary['docs'].add(doc_id)
            summary['files_in']+=len(registered)
            for e,fid,role,target in registered:
                if e.src.resolve()!=target.resolve():
                    try:e.src.unlink(missing_ok=True)
                    except OSError:
                        _log.warning('原件已登记，暂存副本待清理：%s',e.src.name)
                if progress and hasattr(progress,'file_registered'):progress.file_registered(e.digest,fid,doc_id)
                if progress:progress.note(f'入库 {e.src.name} → {role}')
            for e in duplicates:_discard_duplicate(e)
            if (register_only and getattr(engine,'skip_ocr',False)
                    and not any(row['file_ext'] in TEXT_EXTS | DOCX_EXTS for row in files_rows)):
                # The registration transaction already wrote the source links,
                # page placeholders and status. No second PDF plan is needed.
                _sync_job()
                continue
            pend_n = len(repo.pending_pages(conn, doc_id))
            if progress:
                progress.doc_pages(unit.title, pend_n)
            result = _process_pending(conn, library, doc_id, engine, progress=progress,
                                      engines=engines, should_cancel=should_cancel,job_id=job_id)
            summary["failed_pages"] += result.failed_pages
            if result.deferred_reason:
                summary.update(ocr_deferred=result.deferred_reason,failed_stages=1)
            summary["processed"] += result.processed
            repo.update_document_status(conn, doc_id)
            conn.commit()
            _sync_job()
            if result.cancelled:
                cancelled = True
                break             # 已落库页保留，剩余页仍 pending
        # 续传遍历：consume 为空时，仍处理所有有 pending 页的史料（崩溃恢复）
        if not cancelled and resume_doc_ids != []:
            resume_ids = [r["document_id"] for r in conn.execute(
                "SELECT DISTINCT document_id FROM pages WHERE " + pending_where, pending_params)]
            for did in resume_ids:
                if _stop():
                    cancelled = True
                    break
                if did in summary["docs"]:
                    continue  # 本轮已处理过
                summary["docs"].add(did)
                pend_n = len(repo.pending_pages(conn, did))
                if progress:
                    progress.doc_pages(f"续传 doc#{did}", pend_n)
                result = _process_pending(conn, library, did, engine, progress=progress,
                                          engines=engines, should_cancel=should_cancel,job_id=job_id)
                summary["failed_pages"] += result.failed_pages
                if result.deferred_reason:
                    summary.update(ocr_deferred=result.deferred_reason,failed_stages=1)
                summary["processed"] += result.processed
                repo.update_document_status(conn, did)
                conn.commit()
                if result.cancelled:
                    cancelled = True
                    break
        _sync_job()
    finally:
        conn.close()
    summary["doc_ids"] = sorted(summary["docs"])  # 供 --embed/--time-scan 后处理
    summary["docs"] = len(summary["docs"])
    if cancelled:
        summary["cancelled"] = True
        _log.info("ingest 被取消（页级）：已落库页保留，剩余页仍 pending，重跑即续传")
        if progress:
            progress.note("已取消：已入库的页保留，重跑即续传")
    return summary


def attach(library: str | Path, doc_id: int, file_path: str | Path,
           engine: OCREngine | None = None, *, _locked: bool = False, job_id=None) -> dict:
    """手动挂载多格式文件到既有史料。"""
    library = Path(library)
    if not _locked:
        from .library_lock import library_lock
        with library_lock(library):
            return attach(library, doc_id, file_path, engine, _locked=True,job_id=job_id)
    src = Path(file_path)
    conn = connect(library / LIB_DB_NAME)
    try:
        doc = repo.get_document(conn, doc_id)
        if doc is None:
            raise ValueError(f"document {doc_id} 不存在")
        from .edition_sources import managed, attach_file, prepare_ocr, run_ocr
        if managed(conn, doc_id):
            attached=attach_file(library,doc_id,doc["uuid"],src,job_id=job_id)
            if engine is not None and src.suffix.lower() in {".pdf",".jpg",".jpeg",".png",".tif",".tiff"}:
                from .business_pipeline import physical_page_count
                fid=attached["file_id"]
                physical=list(range(1,physical_page_count(src)+1))
                with conn:
                    row=conn.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
                    ident=prepare_ocr(conn,doc_id,row,physical,"OCR "+engine.name,engine.name)
                run_ocr(library,{"file_id":fid,"doc_id":doc_id,"doc_uuid":doc["uuid"],"digest":attached["digest"],
                                 "physical_pages":physical,"version_uuid":ident},engine,job_id=job_id)
                attached["versionUuid"]=ident
            return attached
        ext = src.suffix.lower()
        if ext not in SUPPORTED:
            raise ValueError(f"不支持的格式: {ext}")
        digest = sha256_of(src)
        if repo.find_file_by_hash(conn, digest):
            return {"attached": False, "reason": "duplicate"}
        role, role_dir = _role_for(ext)
        rel = _store_file(library, src, digest, role_dir)
        fid = repo.add_file(conn, doc_id, role, rel, ext, digest)
        repo.log(conn, "attach", document_id=doc_id, file_id=fid, job_id=job_id, detail=src.name)
        files_rows = list(_files_of_document(conn, library, doc_id,allowed_hashes=getattr(engine,'allowed_hashes',None)))
        for p in _build_page_plan(files_rows):
            repo.ensure_page_placeholder(conn, doc_id, p.doc_page_no, p.file_id)
            _link_page_plan(conn, doc_id, p)
        conn.commit()
        if engine is not None:
            _process_pending(conn, library, doc_id, engine,job_id=job_id)
            repo.update_document_status(conn, doc_id)
            conn.commit()
        return {"attached": True, "file_id": fid, "role": role}
    finally:
        conn.close()


def reocr(library: str | Path, engine: OCREngine,
          doc_id: int | None = None, *, progress=None,
          engines: list[OCREngine] | None = None,
          should_cancel=None, job_id: int | None = None,
          _locked: bool = False) -> dict:
    """引擎升级重跑：新结果成功后逐页替换，失败/取消保留旧文本。

    engines: 并发引擎池（长度 > 1 启用并发路径；默认 [engine] 串行）。
    should_cancel: 同 ``ingest``（协作式取消，页级粒度、返回而非抛异常）。
    """
    library = Path(library)
    if not _locked:
        from .library_lock import library_lock
        with library_lock(library):
            return reocr(library, engine, doc_id=doc_id, progress=progress,
                         engines=engines, should_cancel=should_cancel,
                         job_id=job_id, _locked=True)
    conn = connect(library / LIB_DB_NAME)
    engines = engines if engines and len(engines) > 1 else None
    done = []
    cancelled = False
    total_done = 0
    total_failed = 0
    total_processed = 0
    deferred = None
    from .edition_scope import adopted
    from .edition_sources import managed
    try:
        if doc_id is not None:
            doc_ids = [doc_id]
        else:
            doc_ids = [r["id"] for r in conn.execute("SELECT id FROM documents")]
        if progress:
            progress.start(len(doc_ids))
        if doc_id is not None and managed(conn,doc_id):
            raise ValueError("文献存在多个来源或手录正文，请在正文版本窗口指定原件后生成 OCR 版")
        for idx, did in enumerate(doc_ids, 1):
            if managed(conn,did):
                continue
            if should_cancel is not None and should_cancel():
                cancelled = True
                break
            if progress:
                progress.unit(idx, f"doc#{did}")
            files_rows = list(_files_of_document(conn, library, did))
            page_plan = _build_page_plan(files_rows)
            existing = conn.execute(
                f"SELECT * FROM {adopted(conn,'pages')} WHERE document_id=? ORDER BY page_no", (did,)
            ).fetchall()
            planned = [(p.doc_page_no, p.file_id) for p in page_plan]
            current = [(p["page_no"], p["source_file_id"]) for p in existing]
            if planned != current:
                raise RuntimeError(
                    f"doc#{did} 页计划与现有 pages 不一致；为避免覆盖错页，已拒绝 reocr "
                    f"(planned={len(planned)}, existing={len(current)})")
            # A CLI rerun has no confirmation to replace a human correction.
            # A resumed invocation also keeps pages already committed by this job.
            completed = set()
            if job_id is not None:
                completed = {r[0] for r in conn.execute("""SELECT a.page_id
                    FROM page_ocr_attempts a JOIN pages p ON p.id=a.page_id
                    WHERE a.job_id=? AND a.status='done' AND p.document_id=?""", (job_id,did))}
            existing = [page for page in existing if page['review_status'] != 'corrected'
                        and page['id'] not in completed]
            pend_n = len(existing)
            if progress:
                progress.doc_pages(f"doc#{did}", pend_n)
            result = _process_pending(
                conn, library, did, engine, progress=progress, engines=engines,
                should_cancel=should_cancel, pages=existing, reocr=True,
                job_id=job_id)
            repo.update_document_status(conn, did)
            conn.commit()
            done.append(did)
            total_done += result.done_pages
            total_failed += result.failed_pages
            total_processed += result.processed
            if result.deferred_reason:
                deferred=result.deferred_reason
                break
            if result.cancelled:
                cancelled = True
                break
    finally:
        conn.close()
    out = {"reocr_docs": done, "done_pages": total_done,
           "failed_pages": total_failed, "processed": total_processed,
           "preserved_pages": total_failed}
    if deferred:
        out.update(ocr_deferred=deferred,failed_stages=1)
    if cancelled:
        out["cancelled"] = True
    return out
