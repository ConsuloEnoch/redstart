"""阅览器：右侧文献面板（M1 只读 → M2 可编辑）。

M1 立下的三件事仍然成立，M2 在其上把「只读」改成「可写」：

1. **朱笔高亮复用当前查询词**，不是把整页涂花；
2. **页码分两种口径**（原书标注 / 扫描页序），未标注时如实说清是后者，
   别把 ``p.N*`` 当成原书页码；
3. **低置信页要能被翻到**——左栏第三段列出来，点一下跳过去。

M2 新增的三条写通路（全部经 ``Library`` 的 ``busy.guard``，本文件不碰 SQL）：

* **校对本页**：可折叠区里的 ``QPlainTextEdit`` → ``Library.edit_page``
  （重算 norm/seg、置 ``corrected``、**删除该页向量**）；
* **元数据**：只读区升级为 ``QLineEdit`` 表单 → ``Library.save_meta``
  （唯一通路 ``repo.apply_meta``，``meta_source`` 写 ``manual``）；
* **书签增删**：书签 tab 底部的内联编辑条 → ``Library.add_bookmark`` /
  ``remove_bookmark``。「改」= 删 + 增（业务层没有 update 通路）。

**不开模态对话框**：所有输入都在面板内联完成。无头环境（offscreen）下
``QInputDialog`` / ``QMessageBox`` 会阻塞事件循环，冒烟跑不动；内联输入
也让「取输入」与「落库」分成两步，冒烟可以直接调后者。

M4-A 的导出对话框是这条规矩的**例外，且是有意的**：它由主窗口用
``setModal(True) + show()`` 打开（不是 ``exec()``），不开嵌套事件循环，
所以不阻塞、冒烟能用同一套场景代码驱动它。这条界限要守住——
**要用户输入的一律内联，容器类对话框（无输入、有进度）可以模态**。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea,
    QSplitter, QTabWidget, QTextBrowser, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .. import theme
from ..core.exportjob import ExportScope
from ..core.library import META_WRITE_COLUMNS, low_conf_pages
from ..core.session import Session
from . import widgets as W
from .workers import make_task, submit

#: 只读展示的元数据列（可写字段之外还要显示来源与状态）
META_READONLY_ROWS: list[tuple[str, str]] = [
    ("meta_source", "元数据来源"),
    ("ocr_status", "OCR 状态"),
]

#: 书签树里存「标题」的自定义角色（删除按标题，业务层口径）
ROLE_MARK_TITLE = Qt.UserRole + 1


class ReaderPanel(QWidget):
    """文献阅览 / 编辑面板。"""

    status_message = Signal(str)
    closed = Signal()
    #: 库内数据被改过（校对 / 元数据 / 书签）——主窗口据此让别的页失效
    data_changed = Signal(str)
    #: 请求导出当前文献（携带 ``core.exportjob.ExportScope``）—— 对话框由 shell 开，
    #: 面板只声明「导这一部」，不自己弹窗（理由同检索页）。
    export_requested = Signal(object)
    #: 「去标注页」：携带 ``(doc_id, page_no)`` —— 标注是独立的顶级页（M4-D），
    #: 阅览器只提供带上下文跳过去的快捷入口（面板不自己切页，理由同上）。
    mark_requested = Signal(int, int)

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.doc: dict | None = None
        self.page_no: int = 1
        #: 正文里**实际载入**的页号。``page_no`` 是「当前想要看的页」，
        #: 两者分开：翻页要立刻回显页码，但正文得等线程回来才算数。
        #: 合成一个字段就会在慢载时出现「徽章写 515、正文还是第 1 页」。
        self.loaded_page_no: int | None = None
        self.loading: bool = False
        self.page_count: int = 0
        self.marks: list[dict] = []
        self.lows: list[dict] = []
        #: 全部页的轻量行（page_no → review_status/ocr_conf），低置信页与「已校」标记都靠它
        self.page_rows: list[dict] = []
        #: 元数据表单（列名 → QLineEdit）
        self.meta_fields: dict[str, QLineEdit] = {}
        self._meta_original: dict[str, str] = {}
        #: 校对框里「进入时的原文」，用来判断是否改过
        self._proof_original: str = ""
        self._loaded_doc: int | None = None
        self._pending_task = None

        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(8)

        box.addLayout(self._build_head())
        box.addLayout(self._build_tools())

        split = QSplitter(Qt.Horizontal)
        split.addWidget(self._build_nav())
        self.text = QTextBrowser()
        self.text.setOpenExternalLinks(False)
        self.text.setFrameShape(QTextBrowser.NoFrame)
        # 史料正文：衬线 15px。**字号必须与 theme.TYPE["body"] 一致**——
        # 它是全项目唯一的大段阅读区，「正文读起来是什么样」由这里定义。
        # ⚠ 这里**不写 line-height**：QSS 不支持它，写进去会被 Qt 静默忽略
        # （曾经有一行 `line-height:170%`，一直没生效、也没人发现）。
        # 行高 1.75 由 theme.highlight_html() 外层那个 <div> 承担 —— 见那里的注释。
        self.text.setStyleSheet(
            f"QTextBrowser{{background:{theme.PALETTE['surface']};"
            f"border:1px solid {theme.PALETTE['rule']};border-radius:3px;"
            f"font-family:{theme.FONT_SERIF};font-size:15px;"
            f"padding:10px;}}")
        split.addWidget(self.text)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([210, 520])
        # 阅读区要有高度下限：两个编辑区展开后曾把书签树挤到 62px（等于挤没了）。
        # 15px 正文比原来的 14px 高一点，所以下限也跟着抬一档（300 → 320）。
        split.setMinimumHeight(320)
        box.addWidget(split, 1)

        box.addWidget(self._build_proof())
        box.addWidget(self._build_meta())

        # 库忙时禁用全部写入口（备份/恢复是排他的，写操作也不许叠）
        self._busy_gate = None
        self._busy_sub = None
        self.rebind_busy()
        self._set_empty("从检索结果或全目里选一部文献")

    def rebind_busy(self) -> None:
        """重新订阅忙闸门——**换库后必须调用**：新 Session 带的是新 Library、
        新的 BusyGate，旧订阅还挂在已经废弃的旧 gate 上，不重订就再也收不到通知。
        """
        if self._busy_gate is not None and self._busy_sub is not None:
            self._busy_gate.unsubscribe(self._busy_sub)
        self._busy_gate = self.session.busy
        self._busy_sub = self._busy_gate.subscribe(self._on_busy)

    # ---------- 界面 ----------

    def _build_head(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.title = W.h2("阅览器")
        self.title.setWordWrap(True)
        row.addWidget(self.title, 1)
        self.badge_pos = W.badge("", "soft")
        self.badge_pos.setVisible(False)
        row.addWidget(self.badge_pos)
        self.badge_conf = W.badge("", "soft")
        self.badge_conf.setVisible(False)
        row.addWidget(self.badge_conf)
        self.btn_close = QPushButton("×")
        self.btn_close.setProperty("flat", True)
        self.btn_close.setFixedWidth(28)
        self.btn_close.setToolTip("关闭阅览面板（不等于「返回」：浏览栈不动）")
        self.btn_close.clicked.connect(self.closed.emit)
        row.addWidget(self.btn_close)
        return row

    def _build_tools(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_prev = QPushButton("‹ 上一页")
        self.btn_prev.clicked.connect(lambda: self.goto(self.page_no - 1))
        self.btn_next = QPushButton("下一页 ›")
        self.btn_next.clicked.connect(lambda: self.goto(self.page_no + 1))
        self.spin = W.Spin()
        self.spin.setRange(1, 1)
        self.spin.setFixedWidth(78)
        self.spin.editingFinished.connect(self._on_spin)
        self.btn_source = QPushButton("打开源文件")
        self.btn_source.setProperty("flat", True)
        self.btn_source.clicked.connect(self._show_source)

        row.addWidget(self.btn_prev)
        row.addWidget(self.btn_next)
        row.addWidget(QLabel("跳到"))
        row.addWidget(self.spin)
        row.addWidget(QLabel("页"))
        row.addWidget(W.vrule())
        row.addWidget(QLabel("引注"))
        self.style_box = QComboBox()
        self.style_box.setFixedWidth(132)
        self.style_box.currentIndexChanged.connect(self._on_style_changed)
        row.addWidget(self.style_box)
        self.btn_cite = QPushButton("复制引用")
        self.btn_cite.clicked.connect(self._copy_citation)
        row.addWidget(self.btn_cite)
        row.addWidget(W.spacer())
        self.btn_mark = QPushButton("标注本页…")
        self.btn_mark.setProperty("flat", True)
        self.btn_mark.setToolTip(
            "跳到「标注」页并带上当前文献与页号（批量操作：扫描候选、锚点填充、"
            "整体位移、CSV、LLM 补漏都在那一页）")
        self.btn_mark.setEnabled(False)        # 没打开文献时点了无事发生，不如不可点
        self.btn_mark.clicked.connect(self._on_mark)
        row.addWidget(self.btn_mark)
        self.btn_export = QPushButton("导出")
        self.btn_export.setProperty("flat", True)
        self.btn_export.setToolTip("把本部文献的全文导出成 Markdown（一页一节）")
        self.btn_export.setEnabled(False)      # 没打开文献时点了无事发生，不如不可点
        self.btn_export.clicked.connect(self._on_export)
        row.addWidget(self.btn_export)
        row.addWidget(self.btn_source)
        return row

    def _sync_export_btn(self) -> None:
        """导出按钮的可用性：有文献 **且** 库不忙。

        库忙也要禁，理由和写入口不同：导出是只读的，但**恢复快照会删主库**，
        那条路径下的读会失败——宁可让用户等，也别给一个必失败的按钮。
        """
        btn = getattr(self, "btn_export", None)
        if btn is not None:
            btn.setEnabled(bool(self.doc) and not self.session.busy.is_busy)
        # 「标注本页…」只是切页 + 带上下文，不碰库，库忙时也允许点
        mark = getattr(self, "btn_mark", None)
        if mark is not None:
            mark.setEnabled(bool(self.doc))

    def _on_export(self) -> None:
        if not self.doc:
            self.status_message.emit("还没有打开文献")
            return
        doc_id = int(self.doc["id"])
        title = str(self.doc.get("title") or "")
        self.export_requested.emit(ExportScope(
            label=f"#{doc_id} {title}".rstrip(), kind="doc", doc_id=doc_id))

    def _on_mark(self) -> None:
        """切到标注页，带上当前文献与页号（页号让用户到那边直接录当前页）。"""
        if not self.doc:
            self.status_message.emit("还没有打开文献")
            return
        self.mark_requested.emit(int(self.doc["id"]), int(self.page_no))

    def _build_nav(self) -> QWidget:
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(0, 0, 8, 0)
        box.setSpacing(6)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)

        mark_page = QWidget()
        mark_box = QVBoxLayout(mark_page)
        mark_box.setContentsMargins(0, 0, 0, 0)
        mark_box.setSpacing(4)
        self.mark_tree = QTreeWidget()
        self.mark_tree.setHeaderHidden(True)
        self.mark_tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.mark_tree.setMinimumHeight(120)      # 别被下面的编辑条挤成 0
        self.mark_tree.itemClicked.connect(self._on_mark_clicked)
        mark_box.addWidget(self.mark_tree, 1)
        mark_box.addWidget(W.rule())
        mark_box.addLayout(self._build_mark_editor())
        self.tabs.addTab(mark_page, "书签")

        self.low_list = QListWidget()
        self.low_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.low_list.itemClicked.connect(self._on_low_clicked)
        self.tabs.addTab(self.low_list, "低置信页")

        box.addWidget(self.tabs, 1)
        return panel

    def _build_mark_editor(self) -> QVBoxLayout:
        """书签内联编辑条（M2）：标题 + 扫描页序 + 层级 + 增/删。"""
        box = QVBoxLayout()
        box.setSpacing(4)
        self.mark_title = QLineEdit()
        self.mark_title.setPlaceholderText("书签标题（如「第五章」）")
        box.addWidget(self.mark_title)

        row = QHBoxLayout()
        row.setSpacing(4)
        self.mark_page = W.Spin()
        self.mark_page.setRange(1, 1)
        self.mark_page.setFixedWidth(66)
        self.mark_page.setToolTip("书签指向的**扫描页序**（与翻页徽章同一口径）")
        row.addWidget(self.mark_page)
        self.mark_level = QComboBox()
        self.mark_level.setFixedWidth(58)
        for lv in (1, 2, 3):
            self.mark_level.addItem(f"L{lv}", lv)
        row.addWidget(self.mark_level)
        self.btn_mark_add = QPushButton("＋ 添加")
        self.btn_mark_add.clicked.connect(self._add_mark)
        row.addWidget(self.btn_mark_add, 1)
        box.addLayout(row)

        self.btn_mark_del = QPushButton("删除选中")
        self.btn_mark_del.setProperty("flat", True)
        self.btn_mark_del.clicked.connect(self._del_mark)
        box.addWidget(self.btn_mark_del)
        box.addWidget(W.hint("「改」= 删 + 增（书签没有 update 通路）；删除按标题，同名会一起删。"))
        return box

    def _build_proof(self) -> W.Collapsible:
        """校对本页（M2）：内联 QPlainTextEdit，不开模态框。

        动作行（保存/还原/状态）放在滚动区**外面**：编辑区一旦内部滚动，
        按钮若跟着内容走就会滚出可视范围，用户找不到「保存」。
        """
        self.proof_wrap = W.Collapsible("校对本页（M2）")
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        self.proof_note = W.hint(
            "载入当前页 OCR 原文；保存会重算归一与预分词列，"
            "并让该页语义向量失效（下次 sk embed 自动重算）。")
        box.addWidget(self.proof_note)
        self.proof_edit = QPlainTextEdit()
        self.proof_edit.setPlaceholderText("（本页无文本：OCR 尚未产出内容，或该页为空白页）")
        # OCR 原文是**档案文本** → 衬线 15（与正文同档）。它同时是编辑区，
        # 所以高度跟着字号抬一档：118 → 130（原来是 14px 正文的 7 行）。
        self.proof_edit.setProperty("role", "archive")
        self.proof_edit.setFixedHeight(130)
        self.proof_edit.textChanged.connect(self._on_proof_dirty)
        box.addWidget(self.proof_edit)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_proof_save = QPushButton("保存修改")
        self.btn_proof_save.setEnabled(False)
        self.btn_proof_save.clicked.connect(self._save_proof)
        self.btn_proof_revert = QPushButton("还原")
        self.btn_proof_revert.setProperty("flat", True)
        self.btn_proof_revert.clicked.connect(self._revert_proof)
        row.addWidget(self.btn_proof_save)
        row.addWidget(self.btn_proof_revert)
        row.addWidget(W.spacer())
        self.proof_state = W.muted("（无改动）")
        row.addWidget(self.proof_state)

        self.proof_area = _scrollable(holder, max_h=180)
        wrap = QVBoxLayout(self.proof_wrap.panel)
        wrap.setContentsMargins(0, 0, 0, 0)
        wrap.setSpacing(6)
        wrap.addWidget(self.proof_area)
        wrap.addLayout(row)
        return self.proof_wrap

    def _build_meta(self) -> W.Collapsible:
        """元数据表单（M2）：只读区升级为可编辑。

        10 个字段一屏放不下，所以字段区可滚动；**「保存元数据」固定在滚动区外**——
        改完一个字段还要滚下去找按钮是最烦人的那种交互。
        """
        self.meta_wrap = W.Collapsible("元数据（可编辑 · 保存即写库）")
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)

        self.meta_grid = QVBoxLayout()
        self.meta_grid.setSpacing(3)
        box.addLayout(self.meta_grid)

        self.meta_readonly = QVBoxLayout()
        self.meta_readonly.setSpacing(2)
        box.addLayout(self.meta_readonly)
        box.addStretch(1)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_meta_save = QPushButton("保存元数据")
        self.btn_meta_save.setEnabled(False)
        self.btn_meta_save.clicked.connect(self._save_meta)
        row.addWidget(self.btn_meta_save)
        self.meta_state = W.muted("（无改动）")
        row.addWidget(self.meta_state)
        row.addWidget(W.spacer())

        self.meta_area = _scrollable(holder, max_h=260)
        wrap = QVBoxLayout(self.meta_wrap.panel)
        wrap.setContentsMargins(0, 0, 0, 0)
        wrap.setSpacing(4)
        wrap.addWidget(self.meta_area)
        wrap.addLayout(row)
        wrap.addWidget(W.hint(
            "写库走 repo.apply_meta 唯一通路，来源记为 manual（会洗掉 lab-fake 之类试验来源）。"))
        return self.meta_wrap

    # ---------- 空态 ----------

    def _set_empty(self, text: str) -> None:
        """回到「没有打开文献」的空态。

        ⚠ 这里**必须清 ``self.doc``**：``_sync_export_btn`` 用 ``bool(self.doc)``
        决定「导出」「标注本页…」的可用性，只改提示文字而留着上一条 ``doc``，
        就会在空态下继续给一个**点下去必失败**的按钮（M4-D 的 N27 就栽在这）。
        调用方若想保留 doc（翻页失败、载入中），走 ``_set_body_note``，不走这里。
        """
        self.doc = None
        self.page_count = 0
        self.marks = []
        self.lows = []
        self._set_body_note(text)
        self.badge_pos.setVisible(False)
        self.badge_conf.setVisible(False)
        self.loaded_page_no = None
        self.loading = False
        # 页码控件复位：留着上一部的 515 页会让「空态」看起来仍能翻
        if hasattr(self, "spin"):
            self.spin.blockSignals(True)
            self.spin.setRange(1, 1)
            self.spin.setValue(1)
            self.spin.blockSignals(False)
        if hasattr(self, "tabs"):
            self.mark_tree.clear()
            self.low_list.clear()
        # 空态别留着上一部的校对文本与表单值（否则会误以为还能改）
        if hasattr(self, "proof_edit"):
            self._load_proof("")
        if hasattr(self, "meta_grid"):
            _clear_layout(self.meta_grid)
            _clear_layout(self.meta_readonly)
            self.meta_fields.clear()
            self._meta_original.clear()
        if hasattr(self, "btn_meta_save"):
            self.btn_meta_save.setEnabled(False)
            self.meta_state.setText("（无改动）")
        self._sync_export_btn()

    # ---------- 打开 ----------

    def open_doc(self, doc_id: int, page_no: int | None = None) -> None:
        """打开一部文献（``page_no=None`` 表示从头，或沿用上次所在页）。"""
        if self._loaded_doc != doc_id:
            self._loaded_doc = doc_id
            self.page_no = int(page_no or 1)
            self.loaded_page_no = None
            self.doc = None
            self.marks = []
            self.lows = []
            self.title.setText(f"载入 #{doc_id}…")
            self._set_empty("载入中…")
            self._sync_export_btn()
            task = make_task(self.session.library.doc, doc_id)
            self._pending_task = task
            task.signals.done.connect(self._on_doc)
            task.signals.failed.connect(self._on_failed)
            submit(task)
        elif page_no:
            self.goto(int(page_no))

    def _on_doc(self, row: object) -> None:
        if not row:
            self._set_empty("文献不存在（可能已被删除）")
            return
        self.doc = dict(row)                                    # type: ignore[arg-type]
        doc_id = int(self.doc["id"])
        self.title.setText(f"#{doc_id} {self.doc.get('title') or ''}")
        self.page_count = self.session.library.page_count(doc_id)
        self.spin.setRange(1, max(1, self.page_count))
        self._fill_meta()
        self._fill_styles()
        self._load_nav()
        self._sync_export_btn()
        self.goto(self.page_no, force=True)

    def _load_nav(self) -> None:
        """书签树 + 低置信页（两段各自独立取，别互相拖累）。"""
        if not self.doc:
            return
        doc_id = int(self.doc["id"])
        task = make_task(self.session.library.bookmarks, doc_id)
        self._nav_task = task
        task.signals.done.connect(self._on_marks)
        task.signals.failed.connect(self._on_nav_failed)
        submit(task)

        task2 = make_task(self.session.library.pages, doc_id)
        self._pages_task = task2
        task2.signals.done.connect(self._on_pages)
        task2.signals.failed.connect(self._on_nav_failed)
        submit(task2)

    def _on_marks(self, rows: object) -> None:
        self.marks = [dict(r) for r in (rows or [])]            # type: ignore[arg-type]
        self._fill_marks()

    def _on_pages(self, rows: object) -> None:
        self.page_rows = [dict(r) for r in (rows or [])]        # type: ignore[arg-type]
        self.lows = low_conf_pages(self.page_rows)
        self._fill_lows()
        self.mark_page.setRange(1, max(1, self.page_count))

    def _on_failed(self, message: str) -> None:
        self._set_empty(f"载入失败：{message}")
        self.status_message.emit(f"阅览器出错：{message}")

    def _on_nav_failed(self, message: str) -> None:
        self.status_message.emit(f"左栏载入失败：{message}")

    def _fill_marks(self) -> None:
        self.mark_tree.clear()
        if not self.marks:
            item = QTreeWidgetItem(["（本部无书签）"])
            item.setFlags(Qt.NoItemFlags)
            self.mark_tree.addTopLevelItem(item)
            self.tabs.setTabText(0, "书签")
            return
        self.tabs.setTabText(0, f"书签 {len(self.marks)}")
        last: dict[int, QTreeWidgetItem] = {}
        for mark in self.marks:
            level = int(mark.get("level") or 1)
            label = str(mark.get("title") or "")
            book = mark.get("book_page_label")
            page = mark.get("scan_page_no")
            text = f"{label}  ·  {book or f'p.{page}*'}"
            node = QTreeWidgetItem([text])
            node.setData(0, Qt.UserRole, int(page or 1))
            node.setData(0, ROLE_MARK_TITLE, label)      # 删除按标题（业务层口径）
            node.setToolTip(0, f"原书页码：{book or '未标注'}｜扫描页序：{page}")
            parent = last.get(level - 1)
            if level > 1 and parent is not None:
                parent.addChild(node)
            else:
                self.mark_tree.addTopLevelItem(node)
            last[level] = node
            # 更深的层级遇到新节点就作废
            for deeper in [k for k in last if k > level]:
                last.pop(deeper, None)
        self.mark_tree.expandAll()

    def _fill_lows(self) -> None:
        # 页号 → 校对状态：低置信列表里要能看出哪些已经校过了
        done = {int(r.get("page_no") or 0): (r.get("review_status") or "")
                for r in self.page_rows}
        self.low_list.clear()
        if not self.lows:
            item = QListWidgetItem("（无低置信页）")
            item.setFlags(Qt.NoItemFlags)
            self.low_list.addItem(item)
            self.tabs.setTabText(1, "低置信页")
            return
        n_done = sum(1 for r in self.lows
                     if done.get(int(r.get("page_no") or 0)) == "corrected")
        label = "低置信页" + (f" {len(self.lows)}（已校 {n_done}）" if n_done
                             else f" {len(self.lows)}")
        self.tabs.setTabText(1, label)
        for row in self.lows[:200]:
            conf = row.get("ocr_conf") or 0.0
            page_no = int(row.get("page_no") or 1)
            mark = "已校" if done.get(page_no) == "corrected" else "待校"
            item = QListWidgetItem(f"{mark}  p.{page_no}*   {conf:.1%}")
            item.setData(Qt.UserRole, page_no)
            item.setToolTip("已校对（review_status=corrected）" if mark == "已校"
                            else "置信度低于 85%，建议校对")
            self.low_list.addItem(item)

    def _fill_meta(self) -> None:
        """重建元数据表单（换文献就整体重建，绝不残留上一部的旧值）。"""
        _clear_layout(self.meta_grid)
        _clear_layout(self.meta_readonly)
        self.meta_fields.clear()
        self._meta_original.clear()
        if not self.doc:
            return
        for col, label in META_WRITE_COLUMNS:
            value = str(self.doc.get(col) or "")
            row = QHBoxLayout()
            row.setSpacing(6)
            key_label = QLabel(label)
            key_label.setFixedWidth(66)
            key_label.setStyleSheet(f"color:{theme.PALETTE['ink_2']};")
            edit = QLineEdit(value)
            edit.setPlaceholderText("（空）")
            edit.textChanged.connect(self._on_meta_dirty)
            self.meta_fields[col] = edit
            self._meta_original[col] = value
            row.addWidget(key_label)
            row.addWidget(edit, 1)
            holder = QWidget()
            holder.setLayout(row)
            self.meta_grid.addWidget(holder)

        for col, label in META_READONLY_ROWS:
            value = str(self.doc.get(col) or "").strip()
            row = QHBoxLayout()
            row.setSpacing(6)
            key_label = QLabel(label)
            key_label.setFixedWidth(66)
            key_label.setStyleSheet(f"color:{theme.PALETTE['ink_2']};")
            val_label = QLabel(value or "（空）")
            if not value:
                val_label.setStyleSheet(f"color:{theme.PALETTE['ink_3']};")
            row.addWidget(key_label)
            row.addWidget(val_label, 1)
            holder = QWidget()
            holder.setLayout(row)
            self.meta_readonly.addWidget(holder)

        src = str(self.doc.get("meta_source") or "").strip()
        if src and src not in {"manual", "user", "bookmeta"}:
            self.meta_readonly.addWidget(
                W.badge(f"来源 {src}：试验数据，改动后即写为 manual", "warn"))
        self._on_meta_dirty()

    # ---------- 元数据（写） ----------

    def changed_meta(self) -> dict[str, str]:
        """相对载入值有改动的字段（键 = 数据库列名）。"""
        return {col: edit.text() for col, edit in self.meta_fields.items()
                if edit.text() != self._meta_original.get(col, "")}

    def _on_meta_dirty(self) -> None:
        n = len(self.changed_meta())
        if not hasattr(self, "btn_meta_save"):
            return
        self.btn_meta_save.setEnabled(n > 0 and not self.session.busy.is_busy)
        self.btn_meta_save.setText(f"保存元数据（{n}）" if n else "保存元数据")
        self.meta_state.setText(f"（改动 {n} 项）" if n else "（无改动）")

    def _save_meta(self) -> None:
        if not self.doc:
            return
        fields = self.changed_meta()
        if not fields:
            self.status_message.emit("元数据无改动")
            return
        doc_id = int(self.doc["id"])
        try:
            out = self.session.library.save_meta(doc_id, fields)
        except Exception as exc:                                # noqa: BLE001
            self.status_message.emit(f"保存元数据失败：{exc}")
            return
        updated = out.get("updated") or []
        row = self.session.library.doc(doc_id)
        if row:
            self.doc = row
        self._fill_meta()
        self.data_changed.emit(f"#{doc_id} 元数据已保存（{', '.join(updated)}）")
        self.status_message.emit(
            f"已保存 #{doc_id} 元数据：{', '.join(updated) or '（无列变化）'}")

    # ---------- 校对（写） ----------

    def _load_proof(self, text: str) -> None:
        """把当前页原文灌进校对框（翻页/载入时调用）。"""
        self._proof_original = text
        blocked = self.proof_edit.blockSignals(True)
        self.proof_edit.setPlainText(text)
        self.proof_edit.blockSignals(blocked)
        self._on_proof_dirty()

    def proof_dirty(self) -> bool:
        return self.proof_edit.toPlainText() != self._proof_original

    def _on_proof_dirty(self) -> None:
        if not hasattr(self, "btn_proof_save"):
            return
        dirty = self.proof_dirty()
        self.btn_proof_save.setEnabled(dirty and not self.session.busy.is_busy)
        self.proof_state.setText("（有未保存改动）" if dirty else "（无改动）")

    def _revert_proof(self) -> None:
        self._load_proof(self._proof_original)

    def _save_proof(self) -> None:
        if not self.doc or not self.proof_dirty():
            self.status_message.emit("校对无改动")
            return
        doc_id = int(self.doc["id"])
        page_no = self.page_no
        had_vec = False
        try:
            had_vec = self.session.library.page_has_vector(doc_id, page_no)
            out = self.session.library.edit_page(
                doc_id, page_no, self.proof_edit.toPlainText())
        except Exception as exc:                                # noqa: BLE001
            self.status_message.emit(f"校对保存失败：{exc}")
            return
        if not out.get("updated"):
            self.status_message.emit(f"未落库：{out.get('reason') or '未知原因'}")
            return
        self._load_nav()                                        # 低置信页/已校标记要重算
        self.goto(page_no, force=True)                          # 正文按新文本重渲染高亮
        self.data_changed.emit(f"#{doc_id} 第 {page_no} 页已校对")
        self.status_message.emit(
            f"已校对 #{doc_id} 第 {page_no} 页（{out.get('chars', 0)} 字）"
            + ("；该页向量已失效，下次 sk embed 重算" if had_vec else ""))

    # ---------- 书签（写） ----------

    def _add_mark(self) -> None:
        if not self.doc:
            return
        title = self.mark_title.text().strip()
        if not title:
            self.status_message.emit("书签标题不能为空")
            return
        doc_id = int(self.doc["id"])
        page = int(self.mark_page.value())
        level = int(self.mark_level.currentData() or 1)
        try:
            self.session.library.add_bookmark(doc_id, title, page, level=level)
        except Exception as exc:                                # noqa: BLE001
            self.status_message.emit(f"添加书签失败：{exc}")
            return
        self.mark_title.clear()
        self._load_nav()
        self.data_changed.emit(f"#{doc_id} 新增书签「{title}」")
        self.status_message.emit(f"已添加书签「{title}」（扫描页序 p.{page}，L{level}）")

    def _del_mark(self) -> None:
        if not self.doc:
            return
        item = self.mark_tree.currentItem()
        if item is None:
            self.status_message.emit("先选中一条书签再删除")
            return
        title = item.data(0, ROLE_MARK_TITLE)
        if not title:
            self.status_message.emit("该行不是书签（可能是空态提示）")
            return
        doc_id = int(self.doc["id"])
        try:
            out = self.session.library.remove_bookmark(doc_id, str(title))
        except Exception as exc:                                # noqa: BLE001
            self.status_message.emit(f"删除书签失败：{exc}")
            return
        self._load_nav()
        self.data_changed.emit(f"#{doc_id} 删除书签「{title}」")
        self.status_message.emit(
            f"已删除「{title}」（按标题删，同名 {out.get('removed', 0)} 条）")

    # ---------- 库忙 ----------

    def _on_busy(self, busy: bool, reason: str) -> None:
        """库忙时禁用全部写入口（并在状态栏说明原因）。"""
        for btn in (getattr(self, "btn_proof_save", None),
                    getattr(self, "btn_meta_save", None),
                    getattr(self, "btn_mark_add", None),
                    getattr(self, "btn_mark_del", None)):
            if btn is None:
                continue
            btn.setEnabled(False if busy else True)
        if not busy:
            self._on_proof_dirty()
            self._on_meta_dirty()
        elif reason:
            self.status_message.emit(f"库忙：{reason}（写入口已暂禁）")
        self._sync_export_btn()          # 导出是读入口，但恢复快照会删主库

    def _fill_styles(self) -> None:
        if self.style_box.count():
            return
        try:
            styles = self.session.library.styles()
        except Exception:                                       # noqa: BLE001
            styles = []
        self.style_box.blockSignals(True)
        self.style_box.addItem("（默认）", None)
        for style in styles:
            self.style_box.addItem(style, style)
        self.style_box.blockSignals(False)

    # ---------- 翻页 ----------

    def goto(self, page_no: int, *, force: bool = False) -> None:
        if not self.doc:
            return
        page_no = max(1, min(int(page_no), max(1, self.page_count)))
        if (page_no == self.page_no and not force
                and self.loaded_page_no == page_no):
            return
        self.page_no = page_no
        self.loading = True
        self.badge_pos.setText(f"第 {page_no} / {self.page_count} 页 · 载入中…")
        self.badge_pos.setVisible(True)
        self.spin.blockSignals(True)
        self.spin.setValue(page_no)
        self.spin.blockSignals(False)
        task = make_task(self.session.library.page, int(self.doc["id"]), page_no)
        self._page_task = task
        task.signals.done.connect(self._on_page)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_spin(self) -> None:
        self.goto(self.spin.value())

    def _on_page(self, row: object) -> None:
        page = dict(row) if row else None                   # type: ignore[arg-type]
        # 过期响应要丢掉：连点「下一页」会有多个任务在飞，
        # 先发的可能后回来 —— 不判一下就会把当前页覆盖成旧页。
        if page is None or int(page.get("page_no") or -1) != self.page_no:
            return
        self.loading = False
        self.loaded_page_no = self.page_no
        text = page.get("ocr_text") or ""
        if text.strip():
            self.text.setHtml(theme.highlight_html(text, self.session.query))
        else:
            self._set_body_note("（本页无文本：OCR 尚未产出内容，或该页为空白页）")
        self.text.verticalScrollBar().setValue(0)
        self._load_proof(text)                     # 校对框跟着当前页走

        doc_id = int(self.doc["id"]) if self.doc else 0
        label = self.session.library.page_label(doc_id, self.page_no)
        conf = page.get("ocr_conf")
        self.badge_label = label
        self.badge_pos.setText(f"第 {self.page_no} / {self.page_count} 页")
        if label:
            self.badge_pos.setToolTip(f"原书页码标注：{label}")
        else:
            self.badge_pos.setToolTip(
                f"无原书页码标注，此处显示**扫描页序** p.{self.page_no}*"
                f"（不要当成原书页码）")
        if conf is None:
            self.badge_conf.setVisible(False)
        else:
            self.badge_conf.setText(f"置信 {conf:.1%}")
            self.badge_conf.setProperty("badge", "warn" if conf < 0.85 else "soft")
            self.badge_conf.style().unpolish(self.badge_conf)
            self.badge_conf.style().polish(self.badge_conf)
            self.badge_conf.setToolTip(
                "置信度低于 85%，建议校对" if conf < 0.85 else "OCR 置信度正常")
            self.badge_conf.setVisible(True)
        self.btn_prev.setEnabled(self.page_no > 1)
        self.btn_next.setEnabled(self.page_no < self.page_count)
        self.status_message.emit(
            f"#{doc_id} 第 {self.page_no}/{self.page_count} 页"
            + (f"（原书 {label}）" if label else "（扫描页序，未标注原书页码）")
            + (f" · {len(text)} 字" if text.strip() else " · 本页无文本"))

    def _set_body_note(self, text: str) -> None:
        self.text.setHtml(
            f'<div style="color:{theme.PALETTE["ink_3"]};'
            f'font-family:{theme.FONT_UI};padding:20px 6px;">{text}</div>')

    def _on_mark_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        page = item.data(0, Qt.UserRole)
        if page:
            self.goto(int(page))

    def _on_low_clicked(self, item: QListWidgetItem) -> None:
        page = item.data(Qt.UserRole)
        if page:
            self.goto(int(page))

    # ---------- 引用 / 源文件 ----------

    def _on_style_changed(self) -> None:
        self.session.cite_style = self.style_box.currentData()

    def _copy_citation(self) -> None:
        if not self.doc:
            return
        doc_id = int(self.doc["id"])
        try:
            text = self.session.library.citation(
                doc_id, self.page_no, style=self.session.cite_style)
        except Exception as exc:                                # noqa: BLE001
            self.status_message.emit(f"引注渲染失败：{exc}")
            return
        QGuiApplication.clipboard().setText(text)
        self.status_message.emit(f"已复制引注（{self.page_no} 页）：{text[:60]}…")

    def _show_source(self) -> None:
        """M1 只显示「将打开：路径」——真去调系统打开是 M2 的事（要防误操作）。"""
        if not self.doc:
            return
        doc_id = int(self.doc["id"])
        try:
            with self.session.library._conn() as conn:          # noqa: SLF001
                rows, _n = _source_files(conn, doc_id)
        except Exception as exc:                                # noqa: BLE001
            self.status_message.emit(f"源文件清单读取失败：{exc}")
            return
        if not rows:
            self.status_message.emit("本部没有登记源文件")
            return
        first = rows[0]
        more = f"（另有 {len(rows) - 1} 个候选）" if len(rows) > 1 else ""
        self.status_message.emit(f"将打开：{first}{more}")


def _source_files(conn, doc_id: int) -> tuple[list[str], int]:
    """取源文件候选（按 original → derived 排序，列全部不静默取第一条）。"""
    rows = conn.execute(
        """SELECT file_path FROM files WHERE document_id=?
           ORDER BY CASE role WHEN 'original' THEN 0
                              WHEN 'derived'  THEN 1 ELSE 2 END, id""",
        (doc_id,)).fetchall()
    paths = [r["file_path"] for r in rows]
    return paths, len(paths)


def _scrollable(widget: QWidget, *, max_h: int, min_h: int = 80) -> QScrollArea:
    """兼容别名 —— 实现已提到 ``widgets.scroll_area``（导入页也要用）。

    规矩照旧：``Collapsible`` 展开后内容的最小高度会一路累加进窗口的
    ``minimumSizeHint``，把窗口顶超屏（实测 940 → 1300）。滚动容器是唯一的解，
    **动作按钮一律留在滚动区外**。
    """
    return W.scroll_area(widget, max_h=max_h, min_h=min_h)


def _clear_layout(layout) -> None:
    """兼容别名 —— 实现已提到 ``widgets.clear_layout``（导入页也要用）。"""
    W.clear_layout(layout)
