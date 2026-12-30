"""库会话：把 ``src.*`` 的返回值整理成 GUI 好用的形状。

这一层**只有数据**，不 import 任何 Qt —— 所以它能脱离 PySide6 直接单测，
也让「UI 里混进了业务逻辑」这类问题无处藏身。

约定：

* 返回值一律是普通 ``dict`` / ``list``（``sqlite3.Row`` 出了本模块就没法改字段）；
* **M1 只读、M2 起可写、M3 起可导入/备份、M4 起可导出/改配置/跑 AI**：写操作不自己写
  SQL，一律转发 ``src`` 的既有通路（``ocredit`` / ``repo`` / ``bookmark`` /
  ``jobs`` / ``backup`` / ``export`` / ``config`` / ``aisearch`` / ``rag``），
  并统一包在 ``self.busy.guard(...)`` 里；
* 每次方法各自开关连接（与 CLI 同款）。**导入不在这条规矩里**：它由
  ``core.importjob.run_ingest`` 在后台线程跑，``src.ingest`` 自己按需开关连接，
  这里只负责把库路径交出去——sqlite3 的「跨线程」限制是「连接不能跨线程复用」，
  每次新建连接不受影响。
* 备份/恢复、导入这类**跨异步**的独占操作不用 ``guard``（它只能同步持有），
  改由界面在主线程 ``busy.enter()`` / 完成回调里 ``leave()``——见 ``core.busy``。
* **AI 两页的两个外部依赖可注入**（``llm_factory`` / ``embedder_factory``）：
  冒烟用 ``MockLLM`` + ``MockEmbedder`` 跑通**同一条编排代码**，绝不打真 API、
  也不下载 fastembed 模型。这与 M3 的 ``--engine mock`` 是同一个手法。
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any, Iterator

from src import backup as backuplib
from src import cite as citelib
from src import config as srcconfig
from src import export as exportlib
from src import jobs as jobslib
from src import ocredit
from src import pagelabel as pagelabellib
from src import pagetime as pagetimelib
from src import rag as raglib
from src import repo
from src.bookmark import (
    add_bookmark, import_from_pdf, list_bookmarks, refresh_page_labels,
    remove_bookmark,
)
from src.cite import BUILTIN_STYLES, TEMPLATE_FIELDS
from src.db import LIB_DB_NAME, connect
from src.filters import DocFilter, field_coverage
from src.library_lock import library_lock
from src.pagelabel import get_labels
from src.pagetime import get_times
from src.search import search, search_grouped
from src.textnorm import normalize

from . import aijob, configio
from .busy import BusyGate

__all__ = ["EXPORT_DIR", "Library", "low_conf_pages", "META_WRITE_COLUMNS"]

#: 导出目录名（``<库>/export``）—— 唯一的定义处；``core.exportjob`` 与界面
#: 都从这里取，别再各写一份字面量。
EXPORT_DIR = "export"

#: 可写元数据列（顺序即表单顺序）——与 ``repo.META_FIELDS_ALL`` 同口径。
#: 表单的键名必须是**数据库列名**（不是快照的驼峰名），否则 apply_meta
#: 的白名单匹配不上、改了不生效还不报错。
META_WRITE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("title", "题名"),
    ("author", "责任者"),
    ("doc_type", "类型"),
    ("publisher", "出版者"),
    ("pub_place", "出版地"),
    ("pub_year", "出版年"),
    ("isbn", "ISBN"),
    ("source_archive", "馆藏机构"),
    ("identifier", "档号"),
    ("date_display", "纪年原文"),
)


def low_conf_pages(rows: list[dict], threshold: float = 0.85) -> list[dict]:
    """从页行里挑出低置信度页（升序，最差的排前面）——阅览器左栏第三段用。"""
    got = [r for r in rows
           if r.get("ocr_conf") is not None and r["ocr_conf"] < threshold]
    return sorted(got, key=lambda r: r["ocr_conf"])


def _write_locked(fn):
    """让 GUI 写通路与 CLI/备份共享同一把跨进程库锁。"""
    @wraps(fn)
    def wrapped(self, *args, **kwargs):
        with library_lock(self.root):
            return fn(self, *args, **kwargs)
    return wrapped


class Library:
    """一个资料库的会话（M1 只读 → M2 可写 → M3 可导入/备份 → M4 可导出/改配置）。

    只在这里做「路径 → 连接」的折算与返回值整形，业务语义（匹配口径、
    排序、聚合）全部留给 ``src``。
    """

    def __init__(self, root: str | Path, *, llm_factory=None,
                 embedder_factory=None) -> None:
        self.root = Path(root)
        self.db_path = self.root / LIB_DB_NAME
        #: 库忙闸门：写操作独占 + 期间界面禁用写入口（备份/恢复是排他的）。
        self.busy = BusyGate()
        #: AI 依赖注入点（``None`` = 用 ``src`` 的默认工厂）。
        #: 冒烟用它们换成 ``MockLLM`` / ``MockEmbedder``——**只有这两个外部依赖
        #: 被替换**，编排代码（轮次语义、prompt 组装、引注渲染）全是真的。
        self._llm_factory = llm_factory
        self._embedder_factory = embedder_factory

    # ---------- 基本信息 ----------

    def exists(self) -> bool:
        return self.db_path.is_file()

    @property
    def name(self) -> str:
        return self.root.name or str(self.root)

    def __repr__(self) -> str:                      # 调试友好
        return f"<Library {self.root}>"

    @contextmanager
    def _conn(self) -> Iterator[Any]:
        conn = connect(self.db_path)
        try:
            yield conn
        finally:
            conn.close()

    # ---------- 统计 ----------

    def stats(self) -> dict:
        """库信息：``repo.stats`` + 向量覆盖。

        向量那段单独包 try：向量模块依赖 fastembed/numpy，缺一个也不该
        让整个「库信息」打不开（CLI 的 ``cmd_stats`` 同样做了兜底）。
        """
        with self._conn() as conn:
            data = repo.stats(conn)
            data["coverage"] = field_coverage(conn)
        try:
            from src.vectors import vector_stats
            data["vector"] = vector_stats(self.root)
        except Exception as exc:                    # noqa: BLE001 —— 兜底是刻意的
            data["vector"] = {"done_pages": None, "vectorized_pages": None,
                              "model": None, "dim": None, "error": str(exc)}
        return data

    def fts_check(self) -> bool:
        """FTS5 索引一致性检查（真跑 ``'integrity-check'``，不是装样子）。"""
        from src.fts import fts_check
        return fts_check(self.root)

    def metadata_health(self) -> dict[str, int]:
        """元数据来源分布 —— ``lab-fake`` 这类试验数据要在界面上看得见。

        开发字段检索时给 19 部填过伪造元数据（``meta_source='lab-fake'``），
        上线前必须重填；把它摆在「库信息」里，就不会忘。
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT COALESCE(NULLIF(TRIM(meta_source), ''), '(未标注)') AS src,"
                "       COUNT(*) AS n FROM documents GROUP BY src ORDER BY n DESC"
            ).fetchall()
        return {r["src"]: r["n"] for r in rows}

    # ---------- 全目 ----------

    def field_coverage(self) -> dict[str, int]:
        """每个可检索字段的非空文献数（含 ``_total``）。

        高级检索面板要显示「责任者 · 1/20」这类覆盖率：元数据稀疏时
        「0 命中」多半不是 bug，而是字段本来就没人填——先说清，再检索。
        """
        with self._conn() as conn:
            return field_coverage(conn)

    def catalog(self, limit: int = 1_000_000, offset: int = 0) -> tuple[list[dict], int]:
        """史料全目：``(行, 总数)``。

        条数留在 SQL，排序/筛选放到内存里做（本库 20 部，几十部也无感）——
        借 ``repo.list_documents`` 现成的列集，不给它加排序参数，
        免得和 CLI 的调用面分叉。

        ``meta_source`` 是这里**补查**的一列：``repo.list_documents`` 的列集
        是给 ``sk list --json`` 定的契约，不含它；而 GUI 的「全目」必须能标出
        ``lab-fake`` 这类试验数据。补一条 ``id → meta_source`` 的映射比改业务层
        的对外契约便宜，也不会影响 CLI 的 ``--json`` 形状。
        """
        with self._conn() as conn:
            rows, total = repo.list_documents(conn, limit=limit, offset=offset)
            sources = {
                r["id"]: r["meta_source"]
                for r in conn.execute("SELECT id, meta_source FROM documents")
            }
        out: list[dict] = []
        for row in rows:
            data = dict(row)
            data["meta_source"] = sources.get(data.get("id"))
            out.append(data)
        return out, total

    def doc(self, doc_id: int) -> dict | None:
        with self._conn() as conn:
            row = repo.get_document(conn, doc_id)
        return dict(row) if row else None

    # ---------- 检索 ----------

    def search_grouped(self, query: str, *, mode: str = "or", near: int = 5,
                       doc_ids: list[int] | None = None,
                       year: tuple[int, int] | None = None,
                       confirmed_only: bool = False,
                       tag: str | None = None, doc_type: str | None = None,
                       fields: DocFilter | None = None,
                       limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
        """按文献聚合命中：``(行, 命中文献总数)``。"""
        return search_grouped(self.root, query, mode=mode, near=near,
                              doc_ids=doc_ids, year=year,
                              confirmed_only=confirmed_only, tag=tag,
                              doc_type=doc_type, fields=fields,
                              limit=limit, offset=offset)

    def search_pages(self, query: str, *, mode: str = "or", near: int = 5,
                     doc_ids: list[int] | None = None,
                     year: tuple[int, int] | None = None,
                     confirmed_only: bool = False,
                     tag: str | None = None, doc_type: str | None = None,
                     fields: DocFilter | None = None,
                     limit: int = 100, offset: int = 0) -> list[dict]:
        """逐页命中明细（下钻视图用；一般配 ``doc_ids`` 圈定）。"""
        rows = search(self.root, query, mode=mode, near=near, doc_ids=doc_ids,
                      year=year, confirmed_only=confirmed_only, tag=tag,
                      doc_type=doc_type, fields=fields, limit=limit, offset=offset)
        return [dict(r) for r in rows]

    # ---------- 文献级 ----------

    def page_count(self, doc_id: int) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM pages WHERE document_id=?",
                               (doc_id,)).fetchone()
        return int(row["n"]) if row else 0

    def page(self, doc_id: int, page_no: int) -> dict | None:
        """单页（含 ``ocr_text`` / ``ocr_conf`` / ``review_status``）。"""
        with self._conn() as conn:
            row = repo.get_page(conn, doc_id, page_no)
        return dict(row) if row else None

    def pages(self, doc_id: int) -> list[dict]:
        """该文献全部页的轻量清单（不含 ``ocr_text``，左栏导航与翻页用）。"""
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT page_no, ocr_status, review_status, ocr_conf,
                          LENGTH(COALESCE(ocr_text, '')) AS text_len
                   FROM pages WHERE document_id=? ORDER BY page_no""",
                (doc_id,)).fetchall()
        return [dict(r) for r in rows]

    def bookmarks(self, doc_id: int) -> list[dict]:
        """书签树（含 ``level`` 与 ``scan_page_no``，左栏第一段用）。"""
        return list_bookmarks(self.root, doc_id)

    def labels(self, doc_id: int) -> list[dict]:
        """原书页码标注（``scan_page_no → book_page_label``）。"""
        return get_labels(self.root, doc_id)

    def times(self, doc_id: int) -> list[dict]:
        """页面时间标注（``scan_page_no → year_int`` 等）。"""
        return get_times(self.root, doc_id)

    def page_label(self, doc_id: int, page_no: int) -> str | None:
        """单页的原书页码；未标注返回 None（不要自己编 ``p.N``）。"""
        with self._conn() as conn:
            row = conn.execute(
                """SELECT book_page_label FROM page_labels
                   WHERE document_id=? AND scan_page_no=?""",
                (doc_id, page_no)).fetchone()
        return row["book_page_label"] if row else None

    # ---------- 引用 ----------

    def styles(self) -> list[str]:
        """可用引注风格（内置 + ``config.toml`` 里的自定义 ``style_*``）。"""
        return citelib.available_styles(self.root)

    def citation(self, doc_id: int, page_no: int | None = None,
                 style: str | None = None) -> str:
        """渲染引注串。未标注页码时按 ``cite.py`` 的口径如实回退，不编造。"""
        return citelib.citation(self.root, doc_id, page_no, style=style)

    def template_fields(self, doc_id: int, page_no: int | None = None) -> dict:
        """自定义模板可用的字段值（对齐 ``cite.TEMPLATE_FIELDS``）。"""
        return citelib.template_fields(self.root, doc_id, page_no)

    def bib_entry(self, doc_id: int) -> str:
        return citelib.bib_entry(self.root, doc_id)

    # ---- 引用格式子页（M4-B）新增的三条通路 ----

    def cite_builtin(self) -> tuple[str, ...]:
        """内置引注风格（``src.cite`` 是真源，界面不许自己列一份）。"""
        return BUILTIN_STYLES

    def cite_field_specs(self) -> tuple[tuple[str, str], ...]:
        """自定义模板可用的字段（名, 说明）。

        与 ``template_fields()`` 的区别：那个返回**某部文献的取值**，这个返回
        **字段清单**（用来在编辑器里列出来、并决定「N 个字段」这个数字）。
        """
        return tuple(TEMPLATE_FIELDS.items())

    def cite_render_preview(self, doc_id: int, page_no: int | None,
                            style: str, template: str = "") -> str:
        """渲染一条引注，**支持还没保存的模板**。

        ``template`` 非空时用这个模板渲染（不落盘、不碰配置）——预览必须能在
        「正在编、还没存」的状态下工作，否则用户得先存一个错模板才能看到它错在哪。
        渲染失败抛 ``ValueError``，消息里带全部合法字段名 —— 那是 ``src`` 侧
        已经写好的用户可读文案，界面原样显示。
        """
        if template:
            fields = citelib.template_fields(self.root, doc_id, page_no)
            return citelib.render_custom(template, fields)
        return citelib.citation(self.root, doc_id, page_no, style=style)

    def cite_sample_doc(self) -> int | None:
        """挑一部「字段最全」的文献当预览样例。

        优先取有作者的（自定义模板几乎都会用 ``{author}``）：全空的那部会让
        任何模板都渲染出空串，看着像模板坏了。都没有就退回第一部。
        """
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT id FROM documents WHERE COALESCE(author, '') <> ''"
                " ORDER BY id LIMIT 1").fetchone()
            if row:
                return int(row["id"])
            row = conn.execute("SELECT id FROM documents ORDER BY id LIMIT 1"
                               ).fetchone()
            return int(row["id"]) if row else None
        finally:
            conn.close()

    # ---------- 写：校对（M2） ----------

    @_write_locked
    def edit_page(self, doc_id: int, page_no: int, new_text: str) -> dict:
        """校对本页文本 —— 转发 ``ocredit.edit_page_with_text``。

        它会一并重算 ``ocr_text_norm`` / ``ocr_text_seg``、把 ``review_status``
        置 ``corrected``，并**删除该页向量**（文本变了旧向量必失效，
        下次 ``sk embed`` 自动重算）。返回值与 CLI 的 ``--json`` 同形。
        """
        with self.busy.guard("校对本页"):
            return ocredit.edit_page_with_text(self.root, doc_id, page_no, new_text)

    def page_has_vector(self, doc_id: int, page_no: int) -> bool:
        """该页当前是否已有语义向量——校对前用来提示「保存后将失效」。"""
        with self._conn() as conn:
            row = conn.execute(
                """SELECT 1 FROM page_vectors v JOIN pages p ON p.id=v.page_id
                    WHERE p.document_id=? AND p.page_no=? LIMIT 1""",
                (doc_id, page_no)).fetchone()
        return row is not None

    # ---------- 写：元数据（M2） ----------

    @_write_locked
    def save_meta(self, doc_id: int, fields: dict[str, str]) -> dict:
        """把表单字段写进 documents（唯一通路 ``repo.apply_meta``）。

        值为 ``""`` = 清空该列；键不在白名单里会被 ``apply_meta`` 忽略。
        ``meta_source`` 一律写 ``manual`` —— GUI 改过就是人工数据，
        顺带把 ``lab-fake`` 这类试验来源洗掉。
        """
        with self.busy.guard("保存元数据"):
            with self._conn() as conn:
                changed = repo.apply_meta(conn, doc_id, dict(fields), "manual")
                if changed:
                    repo.log(conn, "gui-meta", document_id=doc_id,
                             detail="GUI 保存元数据：" + ",".join(changed))
        return {"doc_id": doc_id, "updated": changed}

    # ---------- 写：书签（M2） ----------

    @_write_locked
    def add_bookmark(self, doc_id: int, title: str, scan_page_no: int,
                     level: int = 1) -> dict:
        with self.busy.guard("添加书签"):
            return add_bookmark(self.root, doc_id, title, scan_page_no,
                                level=level)

    @_write_locked
    def remove_bookmark(self, doc_id: int, title: str) -> dict:
        """按**标题**删（业务层口径：同名书签会一并删掉，UI 要如实提示）。"""
        with self.busy.guard("删除书签"):
            return remove_bookmark(self.root, doc_id, title)

    @_write_locked
    def refresh_bookmark_labels(self, doc_id: int) -> dict:
        with self.busy.guard("回填书签页码"):
            return refresh_page_labels(self.root, doc_id)

    @_write_locked
    def import_bookmarks(self, doc_id: int) -> dict:
        with self.busy.guard("导入 PDF 目录"):
            return import_from_pdf(self.root, doc_id)

    # ---------- 导入：预检 （M3） ----------

    def consume_dir(self) -> Path:
        """待入库目录（``<库>/consume``）——界面要把「文件放哪儿」说清楚。"""
        return self.root / "consume"

    def preflight(self, *, device: str = "auto") -> dict:
        """导入预检：新增 / 重复 / 不支持 清单 + 页数与耗时预估 + 硬件提醒。

        **只读**，所以不进 ``busy`` 闸门（读-写不互斥，没必要挡住写按钮）。
        但它是重活：要给 consume 下每个文件算一次 SHA，大文件目录要等几秒，
        必须丢后台线程跑。
        """
        from src.estimate import estimate

        from .importjob import trim_preflight
        return trim_preflight(estimate(self.root, device=device))

    @staticmethod
    def engine_names() -> list[tuple[str, str]]:
        """可选 OCR 引擎 ``(key, 说明)``。并发（``--workers``）暂不开放，见 core.importjob。"""
        return [
            ("ppocr", "PaddleOCR（真实识别，GPU/CPU，8GB 显存建议串行）"),
            ("mock", "mock 假引擎（不出真文字，只验证流程）"),
        ]

    # ---------- 作业（M3） ----------

    def jobs(self, limit: int = 50) -> list[dict]:
        """作业列表（新→旧）。``sqlite3.Row`` 一律转 dict 再交给界面。"""
        return [dict(r) for r in jobslib.list_jobs(self.root, limit=limit)]

    def job_detail(self, job_id: int) -> dict | None:
        detail = jobslib.job_detail(self.root, job_id)
        if detail is None:
            return None
        return {"job": dict(detail["job"]),
                "items": [dict(i) for i in detail["items"]]}

    def job_items(self, job_id: int) -> list[dict]:
        detail = self.job_detail(job_id)
        return detail["items"] if detail else []

    @_write_locked
    def cancel_job(self, job_id: int) -> dict:
        """把作业标记 cancelled（毫秒级单行写，同步 guard 够了）。"""
        with self.busy.guard("标记作业取消"):
            return jobslib.cancel_job(self.root, job_id)

    # ---------- 备份 / 恢复（M3） ----------

    def snapshots(self) -> list[dict]:
        """已有快照（``<库>/backups/*.zip``），新→旧；顺带读 manifest 拿库统计。

        读 manifest 要开 zip，单个快照也就毫秒级；快照不多（一般个位数），
        直接同步做完再返回，不值得为它开线程。
        """
        out = self.root / backuplib.BACKUP_DIR
        if not out.is_dir():
            return []
        found: list[dict] = []
        for p in sorted(out.glob("*.zip"), reverse=True):
            entry: dict[str, Any] = {
                "path": str(p), "name": p.name,
                "bytes": p.stat().st_size,
                "mtime": p.stat().st_mtime,
                "created_at": "", "note": "", "documents": None, "pages": None,
                "schema_version": None, "error": None,
            }
            try:
                man = backuplib.read_manifest(p)
                entry.update(
                    created_at=man.get("created_at") or "",
                    note=man.get("note") or "",
                    documents=man.get("documents"),
                    pages=man.get("pages"),
                    schema_version=man.get("schema_version"),
                    source=man.get("source"),
                )
            except Exception as exc:                    # noqa: BLE001 —— 坏包不该让列表打不开
                entry["error"] = f"{type(exc).__name__}: {exc}"
            found.append(entry)
        return found

    @_write_locked
    def backup(self, *, note: str | None = None, progress: Any = None) -> dict:
        """整库快照。

        **不在这里 guard**：``wal_checkpoint(TRUNCATE)`` 是排他操作，
        但整段跨了异步（后台线程跑），闸门由界面在主线程 enter/leave
        ——同步 ``guard`` 会在函数返回时就放开，等于没锁。
        """
        return backuplib.backup(self.root, note=note, progress=progress)

    def restore(self, snapshot: str | Path, *, pre_backup: bool = True) -> dict:
        """从快照整体恢复。**排他**：会删主库文件，必须由界面持闸门。"""
        return backuplib.restore(self.root, snapshot, pre_backup=pre_backup)

    # ---------- 配置（M4-B） ----------

    def config_snapshot(self) -> dict:
        """一次读齐配置页要的东西（文件原文 / 合并后 / Key 来源 / 路径）。

        **不进 ``busy`` 闸门**：配置写的是 ``config.toml``，与库的排他操作
        （导入 / 备份 / 恢复）没有交集 —— 备份快照压根不打包这个文件。
        所以库忙时配置页照样可以读、可以存。

        配置**读得再多也是一次几百字节的文件读**，所以同步做，不值得为它开线程。
        """
        return configio.snapshot(self.root)

    @_write_locked
    def config_save(self, raw: dict, values: dict,
                    cite_styles: dict | None = None) -> dict:
        """把表单值并入配置并落盘（``raw`` 必须是 ``config_snapshot()`` 给的原文）。

        ``raw`` 而不是「合并后的配置」：界面只该写回「文件里已经有的 + 这次改的」，
        拿合并结果当基底会把 DEFAULTS 的每一个默认值都固化进用户的文件。

        ``cite_styles`` 给了就整体替换 ``[cite]`` 的 ``style_*``（``None`` = 不动，
        用于「配置读不出来、只能改模型那几项」的场景）。
        """
        cfg = configio.apply_form(raw, values)
        if cite_styles is not None:
            cfg = configio.apply_cite(cfg, cite_styles)
        return configio.save(self.root, cfg)

    def config_reread(self) -> dict:
        """保存后重读——界面要显示「落盘的到底是什么」。"""
        return configio.snapshot(self.root)

    # ---------- 标注：页码（M4-D） ----------

    @_write_locked
    def label_scan(self, doc_id: int) -> dict:
        """扫描页码候选：PDF 文本层优先，退回正则（转发 ``pagelabel.scan_candidates``）。

        **重活**（要打开该文献第一个 ``.pdf`` 取文本层），必须丢后台线程。
        业务层把 PDF 读取包在 ``except Exception`` 里 —— 失败会**静默**退化成
        「0 条正则候选」，界面不能只看 ``candidates`` 为空就报「扫描完成」，
        要同时看 ``textlayer`` 计数与「该文献到底有没有 PDF」来分辨。
        """
        return pagelabellib.scan_candidates(self.root, doc_id)

    @_write_locked
    def label_confirm(self, doc_id: int, scan_page_no: int,
                      book_page_label: str | None = None) -> dict:
        """确认某页页码。无候选且没给标签时返回 ``{"confirmed": False, "reason": …}``
        —— 那是**状态不是异常**，界面要原样显示并指路「用直录」。
        """
        with self.busy.guard("确认页码标注"):
            return pagelabellib.confirm_label(self.root, doc_id, scan_page_no,
                                              book_page_label)

    @_write_locked
    def label_set(self, doc_id: int, scan_page_no: int, book_page_label: str, *,
                  volume: str | None = None, issue: str | None = None,
                  source: str = "manual",
                  confidence: str = "confirmed") -> dict:
        """直接录入/改写某页页码（UPSERT；``volume`` / ``issue`` 传 None 保留旧值）。"""
        with self.busy.guard("录入页码标注"):
            return pagelabellib.set_label(
                self.root, doc_id, scan_page_no, book_page_label,
                volume=volume, issue=issue, source=source,
                confidence=confidence)

    @_write_locked
    def label_anchor(self, doc_id: int, scan_page: int, book_page: int) -> dict:
        """锚点填充：以「扫描页 N = 原书页 M」为基准给全doc按偏移量推平。

        ``num <= 0`` 的页会被标成 ``front-N``（正文前页），**不是负数** ——
        界面在开跑前要预告这批。
        """
        with self.busy.guard("锚点填充页码"):
            return pagelabellib.anchor_fill(self.root, doc_id, scan_page,
                                            book_page)

    @_write_locked
    def label_shift(self, doc_id: int, delta: int) -> dict:
        """整体位移：所有**纯数字**标签加 ``delta``。

        非数字标签（``front-3`` / ``第3卷-88``）原样进 ``skipped``，不改动 ——
        界面必须把 ``skipped`` 显式列出来，不能只报 ``moved``。
        """
        with self.busy.guard("整体位移页码"):
            return pagelabellib.shift_labels(self.root, doc_id, delta)

    def label_export_csv(self, doc_id: int,
                         path: str | Path | None = None) -> str:
        """导出页码标注 CSV（``utf-8-sig``，Excel 不乱码）。返回实际路径。"""
        return pagelabellib.export_labels_csv(self.root, doc_id, path)

    @_write_locked
    def label_import_csv(self, doc_id: int, path: str | Path) -> dict:
        """导入页码标注 CSV。空 label 行**跳过**，写 ``source="csv"``。"""
        with self.busy.guard("导入页码标注"):
            return pagelabellib.import_labels_csv(self.root, doc_id, path)

    # ---------- 标注：页面时间（M4-D） ----------

    @_write_locked
    def time_scan(self, doc_id: int) -> dict:
        """扫描页面时间候选（纯正则，不碰 PDF，快）。写 ``source='regex'``、
        ``pending``；已有的 ``confirmed`` 记录**不动**。"""
        return pagetimelib.scan_times(self.root, doc_id)

    @_write_locked
    def time_confirm(self, doc_id: int, scan_page_no: int,
                     year: int | None = None,
                     label: str | None = None) -> dict:
        """确认某页时间。无候选且没给 year 时返回 ``{"confirmed": False, "reason": …}``。"""
        with self.busy.guard("确认时间标注"):
            return pagetimelib.confirm_time(self.root, doc_id, scan_page_no,
                                            year, label)

    @_write_locked
    def time_set(self, doc_id: int, scan_page_no: int, year: int, *,
                 label: str | None = None, date_start: str | None = None,
                 date_end: str | None = None, source: str = "manual",
                 confidence: str = "confirmed") -> dict:
        """直接录入/改写某页时间。

        **业务层有 1800–2100 闸门**，越界返回 ``{"set": False, "reason": …}``
        （返回值不是异常）。界面表单校验**用同一口径**，不另定边界。
        """
        with self.busy.guard("录入时间标注"):
            return pagetimelib.set_time(
                self.root, doc_id, scan_page_no, year, label,
                date_start=date_start, date_end=date_end, source=source,
                confidence=confidence)

    def time_llm_fill(self, doc_id: int, provider, *,
                      pages: list[dict] | None = None) -> dict:
        """LLM 补漏：给**无任何时间记录**的页批量提时间（转发 ``pagetime.llm_fill``）。

        ``pages=None`` 时业务层自查缺页；按 10 页一批；某批 JSON 解析失败
        重试 1 次，仍失败就 ``skipped += len(batch)`` **继续下一批不中断** ——
        所以进度要按批显示，``skipped`` 要报出来。

        ``pages`` 的形状**不由界面决定**：业务层要的是 ``[{"page_no", "ocr_text"}]``
        （测试注入用），生产路径一律传 ``None`` 让业务层自查。
        ``provider`` 直接传 ``aijob.LLMBox``（M4-C 已打通的通路）。
        必须在后台线程跑。业务层在写回时加锁，网络等待期间允许人工确认。
        """
        return pagetimelib.llm_fill(self.root, doc_id, provider, pages=pages)

    def time_export_csv(self, doc_id: int,
                        path: str | Path | None = None) -> str:
        """导出页面时间 CSV（``utf-8-sig``）。返回实际路径。"""
        return pagetimelib.export_times_csv(self.root, doc_id, path)

    @_write_locked
    def time_import_csv(self, doc_id: int, path: str | Path) -> dict:
        """导入页面时间 CSV。空 ``year_int`` 行跳过，写 ``source="csv"``。"""
        with self.busy.guard("导入时间标注"):
            return pagetimelib.import_times_csv(self.root, doc_id, path)

    def has_pdf(self, doc_id: int) -> bool:
        """该文献是否有 PDF 源文件 —— ``label_scan`` 失败分辨用（无 PDF 必然 0 候选）。

        列名是 ``file_path`` / ``file_ext``（不是 ``path``）——与 ``src.ingest``
        写 ``files`` 表的口径一致。
        """
        with self._conn() as conn:
            row = conn.execute(
                """SELECT 1 FROM files
                    WHERE document_id=?
                      AND (LOWER(COALESCE(file_ext, '')) = '.pdf'
                           OR LOWER(file_path) LIKE '%.pdf')
                    LIMIT 1""",
                (doc_id,)).fetchone()
        return row is not None

    # ---------- AI 两页（M4-C） ----------

    def ai_setup(self) -> dict:
        """AI 两页要的全部依据（一次读齐，**坏 TOML 不抛**）。

        配置读不出来时把 ``error`` 填上、``ready=False``——AI 页要能在
        「文件坏了」的状态下照常打开并**指路去配置页**，而不是整个页面打不开。
        （与配置页同一条口径：坏配置是**状态**，不是异常。）
        """
        snap = configio.snapshot(self.root)
        merged = snap.get("merged") or {}
        llm = dict(merged.get("llm") or {})
        rag = dict(merged.get("rag") or {})
        emb = dict(merged.get("embed") or {})
        key = snap.get("key") or {}

        provider = str(llm.get("provider") or "openai")
        error = str(snap.get("error") or "")
        #: 注入过 factory 就等于「有人喂 provider」——冒烟靠它跑通同一条代码
        injected = self._llm_factory is not None
        has_key = bool(key.get("present"))
        ready = not error and (injected or (has_key and provider == "openai"))

        reason = ""
        if error:
            reason = f"配置读不出来：{error}"
        elif not ready:
            reason = ("未配置 API key：在「配置」页的 [llm].api_key 填写，"
                      f"或设置环境变量 {configio.ENV_API_KEY}（环境变量优先）")
        try:
            top_k = int(rag.get("top_k") or 0)
            max_chars = int(rag.get("max_chars_per_page") or 0)
            max_rounds = max(1, int(llm.get("max_rounds") or 3))
        except (TypeError, ValueError):
            top_k = max_chars = 0
            max_rounds = 3

        return {
            "error": error, "ready": bool(ready), "reason": reason,
            "provider": provider, "model": str(llm.get("model") or ""),
            "base_url": str(llm.get("base_url") or ""),
            "key_source": str(key.get("source") or "none"),
            "llm_model": str(llm.get("model") or ""),
            "embed_model": str(emb.get("model") or ""),
            "max_rounds": max_rounds, "top_k": top_k, "max_chars": max_chars,
            "injected": injected,
        }

    def ai_context_ratio(self) -> float | None:
        """向量覆盖率（问答页的范围栏要显示「已向量化 N/M 页」）。"""
        return aijob.vector_ratio(self.vector_stats())

    def vector_stats(self) -> dict:
        """向量覆盖统计。**惰性 import**：numpy/fastembed 不该在开窗时就被拖进来。"""
        from src.vectors import vector_stats
        return vector_stats(self.root)

    @_write_locked
    def embed_missing(self, embedder=None, *, doc_ids: list[int] | None = None) -> dict:
        """补齐缺失向量（冒烟用 ``MockEmbedder`` 给沙箱播种；真实场景是 ``sk embed``）。"""
        from src.vectors import embed_missing as _embed_missing
        if embedder is None:
            embedder = self.new_embedder()
        return _embed_missing(self.root, embedder, doc_ids=doc_ids)

    # ---- provider / embedder 工厂（唯一的注入点） ----

    def llm_provider(self):
        """LLM Provider。冒烟注入 ``MockLLM`` 时**不读 key、不打网络**。"""
        if self._llm_factory is not None:
            return self._llm_factory()
        from src.llm import get_provider
        return get_provider(self.root)

    def new_llm_box(self) -> aijob.LLMBox:
        """一次运行共用的 provider 盒子（多轮代检索必须共用，见 ``aijob.LLMBox``）。"""
        return aijob.LLMBox(self.llm_provider)

    def new_embedder(self):
        """查询用嵌入器（真实场景是 fastembed，冒烟注入 ``MockEmbedder``）。"""
        if self._embedder_factory is not None:
            return self._embedder_factory()
        from src.vectors import get_embedder
        return get_embedder(self.root)

    def rag_ask(self, question: str, provider, **kw) -> dict:
        """转发 ``rag.ask``（prompt 边界、引注、模型三字段透出全在业务层）。"""
        if self._embedder_factory is not None:
            kw.setdefault("embedder", self._embedder_factory())
        return raglib.ask(self.root, provider, question, **kw)

    # ---------- 导出（M4-A） ----------

    def export_dir(self) -> Path:
        """默认导出目录（``<库>/export``）——与 ``sk export`` 的默认同口径。"""
        return self.root / EXPORT_DIR

    def export(self, out_dir: str | Path | None = None, *,
               doc_id: int | None = None, query: str | None = None,
               mode: str = "or", near: int = 5, tag: str | None = None,
               doc_type: str | None = None, limit: int = 20,
               year: tuple[int, int] | None = None,
               confirmed_only: bool = False,
               fields: DocFilter | None = None) -> list[str]:
        """导出史料全文为 Markdown（转发 ``src.export.export``）。

        **只读库、只写文件**（写到 ``<库>/export/``，不碰数据库文件），
        所以**不进 ``busy`` 闸门**——读写不互斥（WAL），没必要因为一次导出
        就把整个界面的写入口锁上。

        但恢复快照会**删主库**，那条路径下的读会失败，所以界面侧仍要在
        「库忙」时把入口禁掉、并在开跑前做一次检查（见 ``ui/exportdialog.py``）。

        注意 ``doc_ids`` 不在本签名的参数里（``src`` 侧就不收）——
        「圈定范围」的精确导出由 ``core.exportjob`` 逐本调用来实现。
        """
        return exportlib.export(
            self.root, out_dir, doc_id=doc_id, query=query, mode=mode,
            near=near, tag=tag, doc_type=doc_type, limit=limit, year=year,
            confirmed_only=confirmed_only, fields=fields)

    # ---------- 归一（供 UI 显示「归一后查询」） ----------

    @staticmethod
    def normalize(text: str) -> str:
        return normalize(text)
