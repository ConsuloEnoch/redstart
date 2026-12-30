"""检索页：快捷 / 高级双模式 + 分组结果 + 逐页下钻。

与 Web 原型 v2 的对应关系（口径全部照搬，不自创）：

* 快捷模式 = 一个查询框 + or/all/near；
* 高级模式 = 字段构建器，**6 字段 × 4 操作符**（对齐 ``filters.FIELD_COLUMNS``
  × ``filters.OPS``），外加「出版年区间」与「ISBN」两条独立条件；
* 覆盖率角标 = ``filters.field_coverage``，0 覆盖的字段灰显加划线——
  元数据稀疏时「没命中」与「字段本来就没人填」必须能分清；
* 「复制为 CLI」把当前条件拼成等价 ``sk search`` 命令，参数名从
  ``FIELD_COLUMNS`` × ``OPS`` 派生，冒烟里再与 ``cli._FIELD_SPECS`` 对表，
  防止 GUI 与 CLI 的旗标名悄悄分叉。

**线程约定**：所有异步回调用**绑定方法**接信号，不用 lambda。
裸 lambda 会被 Qt 当作直连、在工作线程里执行，那就是「从非 GUI 线程碰控件」。
额外参数（append 等）一律先存到 ``self._pending``，别穿过信号传。
"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from src.filters import FIELD_COLUMNS, OPS, DocFilter, FieldCond

from .. import theme
from ..core.exportjob import ExportScope
from ..core.highlight import splice
from ..core.session import MODES, Session
from . import widgets as W
from .recallpanel import RecallPanel
from .workers import Task, make_task, submit

#: 字段中文名（两个「年」必须写全称消歧：出版年 vs 页面记载年代）
FIELD_LABELS: dict[str, str] = {
    "title": "题名",
    "author": "责任者/作者",
    "publisher": "出版者",
    "pub_place": "出版地",
    "archive": "馆藏机构",
    "identifier": "档号",
}

#: 字段 → CLI 旗标词干
FIELD_FLAG_STEM: dict[str, str] = {
    "title": "title",
    "author": "author",
    "publisher": "publisher",
    "pub_place": "pub-place",
    "archive": "archive",
    "identifier": "identifier",
}

#: 操作符 → CLI 旗标后缀（contains 不带后缀）
OP_FLAG_SUFFIX: dict[str, str] = {
    "contains": "",
    "not": "-not",
    "eq": "-exact",
    "prefix": "-prefix",
}

OP_LABELS: dict[str, str] = {
    "contains": "包含",
    "not": "不包含",
    "eq": "全等于",
    "prefix": "以…开头",
}

#: 分组视图 / 下钻视图的列定义（切换视图要连列头一起换）
GROUPED_COLUMNS = [
    ("#", QHeaderView.Fixed, 52),
    ("文献", QHeaderView.Interactive, 280),
    ("命中", QHeaderView.Fixed, 58),
    ("命中页", QHeaderView.Interactive, 240),
    ("首个命中片段", QHeaderView.Stretch, 0),
]
DRILL_COLUMNS = [
    ("页码", QHeaderView.Fixed, 120),
    ("置信", QHeaderView.Fixed, 66),
    ("原文片段（朱笔为命中）", QHeaderView.Stretch, 0),
]


def cli_flag(field: str, op: str) -> str:
    """派生 CLI 旗标名。**唯一实现**，「复制为 CLI」与冒烟对表共用。"""
    return f"--{FIELD_FLAG_STEM[field]}{OP_FLAG_SUFFIX[op]}"


def _esc(text: str) -> str:
    return escape(text or "").replace("\n", " ")


class CondRow(QWidget):
    """一行字段条件：字段 / 操作符 / 值 / 覆盖率 / 移除。"""

    removed = Signal(object)
    changed = Signal()

    def __init__(self, coverage: dict[str, int],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._coverage = coverage
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        self.field = QComboBox()
        for key in FIELD_COLUMNS:                # 顺序 = filters 里的定义顺序
            self.field.addItem(FIELD_LABELS.get(key, key), key)
        self.field.setFixedWidth(124)

        self.op = QComboBox()
        for op in OPS:
            self.op.addItem(OP_LABELS.get(op, op), op)
        self.op.setFixedWidth(88)

        self.value = QLineEdit()
        self.value.setPlaceholderText("条件值（简繁自动归一）")

        self.cov = QLabel()
        self.cov.setFixedWidth(70)
        self.cov.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.drop = QPushButton("移除")
        self.drop.setProperty("flat", True)
        self.drop.setFixedWidth(52)

        row.addWidget(self.field)
        row.addWidget(self.op)
        row.addWidget(self.value, 1)
        row.addWidget(self.cov)
        row.addWidget(self.drop)

        self.field.currentIndexChanged.connect(self._refresh_coverage)
        self.field.currentIndexChanged.connect(self._emit_changed)
        self.op.currentIndexChanged.connect(self._emit_changed)
        self.value.textChanged.connect(self._emit_changed)
        self.drop.clicked.connect(self._on_drop)
        self._refresh_coverage()

    def _emit_changed(self, *_: object) -> None:
        self.changed.emit()

    def _on_drop(self) -> None:
        self.removed.emit(self)

    def _refresh_coverage(self) -> None:
        key = self.field.currentData()
        total = self._coverage.get("_total") or 0
        have = self._coverage.get(key, 0)
        name = FIELD_LABELS.get(key, key)
        self.cov.setText(f"{have}/{total}")
        if have == 0:
            self.cov.setStyleSheet(
                f"color:{theme.PALETTE['ink_3']};text-decoration:line-through;")
            self.cov.setToolTip(f"本库没有任何文献填过「{name}」——0 命中属于预期，"
                                f"不是检索出错")
        else:
            # 字体族从 theme 取，**别手写 "Consolas"**：等宽栈只有一处定义，
            # 换机器/换主题时它得跟着走（这里曾经硬编码，绕过了字体栈）。
            self.cov.setStyleSheet(
                f"color:{theme.PALETTE['ink_2']};font-family:{theme.FONT_MONO};")
            self.cov.setToolTip(f"「{name}」有 {have} 部文献填了值")

    def cond(self) -> FieldCond | None:
        value = self.value.text().strip()
        if not value:
            return None
        return FieldCond(field=self.field.currentData(), value=value,
                         op=self.op.currentData())

    def summary(self) -> str:
        return (f"{FIELD_LABELS.get(self.field.currentData(), '?')} "
                f"{OP_LABELS.get(self.op.currentData(), '?')} "
                f"「{self.value.text().strip()}」")

    def cli_args(self) -> list[str]:
        value = self.value.text().strip()
        if not value:
            return []
        return [cli_flag(self.field.currentData(), self.op.currentData()), value]


class AdvancedPanel(QWidget):
    """字段构建器（高级模式）。"""

    changed = Signal()

    def __init__(self, coverage: dict[str, int],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._coverage = coverage
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(W.muted("字段条件（条件之间为「且」；空值行不参与）"))
        head.addWidget(W.spacer())
        self.add_btn = QPushButton("＋ 添加条件")
        self.add_btn.setProperty("flat", True)
        self.add_btn.clicked.connect(self.add_row)
        head.addWidget(self.add_btn)
        box.addLayout(head)

        self.rows_box = QVBoxLayout()
        self.rows_box.setContentsMargins(0, 0, 0, 0)
        self.rows_box.setSpacing(4)
        box.addLayout(self.rows_box)
        self.rows: list[CondRow] = []

        # 出版年 / ISBN：语义与文本字段不同（区间 / 去连字符后相等），单独一行
        extra = QHBoxLayout()
        extra.setSpacing(6)
        extra.addWidget(QLabel("出版年"))
        #: ``W.Spin`` = 不带步进箭头的数字框（Windows 11 原生样式画成两个横向
        #: 实心三角方框，与「宣纸 + 墨字」不搭，详见 ``widgets.Spin``）
        self.year_from = W.Spin()
        self.year_from.setRange(0, 9999)
        self.year_from.setSpecialValueText("不限")
        self.year_from.setFixedWidth(86)
        self.year_to = W.Spin()
        self.year_to.setRange(0, 9999)
        self.year_to.setSpecialValueText("不限")
        self.year_to.setFixedWidth(86)
        extra.addWidget(self.year_from)
        extra.addWidget(QLabel("—"))
        extra.addWidget(self.year_to)
        hint = W.label("（书的出版年）", role="hint")
        hint.setToolTip("这是「这本书出版于哪一年」（documents.pub_year），"
                        "与检索页的页面年代过滤（page_times）语义不同")
        extra.addWidget(hint)
        extra.addSpacing(12)
        extra.addWidget(QLabel("ISBN"))
        self.isbn = QLineEdit()
        self.isbn.setPlaceholderText("可省略连字符")
        self.isbn.setFixedWidth(150)
        extra.addWidget(self.isbn)
        extra.addWidget(W.spacer())
        self.cli_btn = QPushButton("复制为 CLI")
        self.cli_btn.setProperty("flat", True)
        self.cli_btn.clicked.connect(self._copy_cli)
        extra.addWidget(self.cli_btn)
        box.addLayout(extra)

        for spin in (self.year_from, self.year_to):
            spin.valueChanged.connect(self._emit_changed)
        self.isbn.textChanged.connect(self._emit_changed)

        self.add_row()                           # 默认给一行，别让面板空着

    # ---------- 行管理 ----------

    def _emit_changed(self, *_: object) -> None:
        self.changed.emit()

    def add_row(self) -> CondRow:
        row = CondRow(self._coverage)
        row.removed.connect(self.remove_row)
        row.changed.connect(self._emit_changed)
        self.rows.append(row)
        self.rows_box.addWidget(row)
        self.changed.emit()
        return row

    def remove_row(self, row: CondRow) -> None:
        if row in self.rows:
            self.rows.remove(row)
            self.rows_box.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
            self.changed.emit()

    def clear(self) -> None:
        for row in list(self.rows):
            self.remove_row(row)
        self.year_from.setValue(0)
        self.year_to.setValue(0)
        self.isbn.clear()
        self.add_row()

    # ---------- 取值 ----------

    def doc_filter(self) -> DocFilter | None:
        conds = [c for c in (r.cond() for r in self.rows) if c is not None]
        lo = self.year_from.value() or None
        hi = self.year_to.value() or None
        isbn = self.isbn.text().strip() or None
        if not conds and lo is None and hi is None and not isbn:
            return None
        return DocFilter(conds=tuple(conds), pub_year_from=lo,
                         pub_year_to=hi, isbn=isbn)

    def condition_count(self) -> int:
        n = sum(1 for r in self.rows if r.cond() is not None)
        if self.year_from.value() or self.year_to.value():
            n += 1
        if self.isbn.text().strip():
            n += 1
        return n

    def summary(self) -> str:
        bits = [r.summary() for r in self.rows if r.cond() is not None]
        lo, hi = self.year_from.value(), self.year_to.value()
        if lo and hi:
            bits.append(f"出版年 {lo}–{hi}")
        elif lo:
            bits.append(f"出版年 ≥ {lo}")
        elif hi:
            bits.append(f"出版年 ≤ {hi}")
        if self.isbn.text().strip():
            bits.append(f"ISBN「{self.isbn.text().strip()}」")
        return "；".join(bits) if bits else "（无条件）"

    def cli_args(self) -> list[str]:
        """当前条件 → ``sk search`` 参数序列。"""
        args: list[str] = []
        for row in self.rows:
            args.extend(row.cli_args())
        lo, hi = self.year_from.value(), self.year_to.value()
        if lo and hi:
            args += ["--pub-year", f"{lo}-{hi}"]
        elif lo:
            args += ["--pub-year", f"{lo}-"]
        elif hi:
            args += ["--pub-year", f"-{hi}"]
        if self.isbn.text().strip():
            args += ["--isbn", self.isbn.text().strip()]
        return args

    def cli_preview(self, query: str = "關鍵詞", library: str = "<库>") -> str:
        parts = ["sk", "search", library, query or "關鍵詞"]
        parts += self.cli_args()
        return " ".join(parts)

    def _copy_cli(self) -> None:
        QGuiApplication.clipboard().setText(self.cli_preview())
        self.cli_btn.setText("已复制")
        W_restore_text_later(self.cli_btn, "复制为 CLI")


def W_restore_text_later(btn: QPushButton, text: str) -> None:
    """按钮文案「已复制」过一会儿自己变回来（用 QTimer，别用 sleep 冻界面）。"""
    from PySide6.QtCore import QTimer
    QTimer.singleShot(1200, lambda: btn.setText(text))


class SearchPage(QWidget):
    """检索页主体。"""

    open_doc = Signal(int, object)        # (doc_id, page_no | None)
    status_message = Signal(str)          # 状态栏主文案
    scope_changed = Signal()              # 圈定范围变化
    query_timing = Signal(int)            # 最近一次检索耗时（ms）—— 状态栏常显「变慢可见」
    #: 请求导出（携带 ``core.exportjob.ExportScope``）。**对话框由 shell 负责开**：
    #: 页面只描述「导哪些」，不自己弹窗——否则检索页与阅览面板会各弹一个，
    #: 还会各自踩一次「对话框跑着时被销毁」的坑。
    export_requested = Signal(object)

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._coverage: dict[str, int] = {}
        self._loaded = False
        self._grouped_rows: list[dict] = []
        self._grouped_total = 0
        self._drill_doc: int | None = None
        # 异步回调要用的上下文（不穿过信号，避免直连到工作线程）
        self._pending_append = False
        self._pending_task: Task | None = None

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(10)

        # 页面标题。本页是「全目」合并页的第二个子页，顶部已有子页签，
        # 但其余六页都有 h1 —— 缺了它会显得这两页「没有站在自己的位置上」，
        # 也拿不到 28px 那一档的层级锚点（结果区的 h2 就没有参照物了）。
        self.lbl_title = W.h1("检索")
        box.addWidget(self.lbl_title)

        box.addLayout(self._build_query_row())
        box.addWidget(self._build_scope_bar())

        # AI 代检索（多轮出词）是**检索的前置步骤**，不是另一个页面 ——
        # 它与本页共用同一套范围（圈定 + 字段条件）与同一个出口（把词灌进检索框
        # 真跑一次），所以按用户口径做成「检索里的一块」，默认收起以免挤掉结果表。
        self.recall_wrap = W.Collapsible("AI 代检索 · 多轮出词")
        recall_layout = QVBoxLayout(self.recall_wrap.panel)
        recall_layout.setContentsMargins(0, 0, 0, 0)
        self.recall = RecallPanel(session)
        recall_layout.addWidget(self.recall)
        # 收起时不查配置（展开才 ensure_loaded）——切到本页就查一次是白等的活
        self.recall_wrap.toggled_open.connect(self._on_recall_toggled)
        box.addWidget(self.recall_wrap)

        self.adv_wrap = W.Collapsible("高级检索 · 字段条件")
        self.adv = AdvancedPanel({})
        wrap_layout = QVBoxLayout(self.adv_wrap.panel)
        wrap_layout.setContentsMargins(0, 0, 0, 0)
        wrap_layout.addWidget(self.adv)
        self.adv.changed.connect(self._refresh_adv_label)
        box.addWidget(self.adv_wrap)

        box.addWidget(self._build_result_head())
        self.table = QTableWidget(0, len(GROUPED_COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.doubleClicked.connect(self._on_row_activated)
        self._apply_columns(GROUPED_COLUMNS)

        # 空态与表格共用一块区域：0 行时把表格整块换掉，
        # 而不是留一大片白（留白会被当成「还在载入」）。
        self.result_stack = QStackedWidget()
        self.result_stack.addWidget(self.table)          # 0
        self.empty_panel = QWidget()
        empty_box = QVBoxLayout(self.empty_panel)
        empty_box.setContentsMargins(0, 0, 0, 0)
        empty_box.addStretch(1)
        self.empty_title = W.empty_title("尚未检索")
        self.empty_title.setAlignment(Qt.AlignCenter)
        self.empty_title.setWordWrap(True)
        empty_box.addWidget(self.empty_title)
        self.empty_note = W.hint("")
        self.empty_note.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.empty_note)
        empty_box.addStretch(1)
        self.result_stack.addWidget(self.empty_panel)     # 1
        box.addWidget(self.result_stack, 1)

        box.addLayout(self._build_footer())

        self.query.returnPressed.connect(self.run_search)
        self.mode.currentIndexChanged.connect(self._on_mode_changed)
        self._show_empty("尚未检索", "输入关键词后回车即可检索；"
                                    "简繁互通，不必手动换形。")

    # ---------- 空态切换 ----------

    def _show_empty(self, title: str, note: str) -> None:
        self.empty_title.setText(title)
        self.empty_note.setText(note)
        self.result_stack.setCurrentIndex(1)

    def _show_table(self) -> None:
        self.result_stack.setCurrentIndex(0)

    # ---------- 界面搭建 ----------

    def _build_query_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.query = QLineEdit()
        self.query.setPlaceholderText("输入关键词（简繁互通，可用双引号做短语）")
        self.query.setClearButtonEnabled(True)
        self.mode = QComboBox()
        for key, text in MODES:
            self.mode.addItem(text, key)
        self.mode.setFixedWidth(158)
        self.btn_search = QPushButton("检索")
        self.btn_search.setProperty("accent", True)
        self.btn_search.setFixedWidth(96)
        self.btn_search.clicked.connect(self.run_search)
        self.btn_clear = QPushButton("重置")
        self.btn_clear.setProperty("flat", True)
        self.btn_clear.clicked.connect(self.reset)
        row.addWidget(self.query, 1)
        row.addWidget(self.mode)
        row.addWidget(self.btn_search)
        row.addWidget(self.btn_clear)
        return row

    def _build_scope_bar(self) -> QWidget:
        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.scope_label = W.label("未圈定 · 在全部文献上检索")
        row.addWidget(self.scope_label)
        row.addWidget(W.spacer())
        self.btn_scope_clear = QPushButton("取消圈定")
        self.btn_scope_clear.setProperty("flat", True)
        self.btn_scope_clear.clicked.connect(self.clear_scope)
        self.btn_scope_clear.setVisible(False)
        row.addWidget(self.btn_scope_clear)
        return bar

    def _build_result_head(self) -> QWidget:
        head = QWidget()
        row = QHBoxLayout(head)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.btn_back = QPushButton("‹ 返回检索结果")
        self.btn_back.setProperty("flat", True)
        self.btn_back.setVisible(False)
        self.btn_back.clicked.connect(self.back_to_grouped)
        row.addWidget(self.btn_back)
        self.result_title = W.h2("检索结果")
        row.addWidget(self.result_title)
        row.addWidget(W.spacer())
        #: 导出当前命中集合（下钻时 = 导出这一部）。无结果时不可见——
        #: 摆一个点了没反应的按钮比不摆更糟。放在命中数徽章**之前**：
        #: 徽章是「结果有 1412 处命中」的状态说明，两个都靠右时挨在一起会读成
        #: 「1412 处命中导出」，中间隔一个带底色的徽章才分得开。
        self.btn_export = QPushButton("导出")
        self.btn_export.setProperty("flat", True)
        self.btn_export.setToolTip("把当前命中集合导出成 Markdown（含圈定与字段条件）")
        self.btn_export.setVisible(False)
        self.btn_export.clicked.connect(self._on_export)
        row.addWidget(self.btn_export)
        # 命中数徽章用**朱**（badge="zhu"）：它表示的是「命中了多少」这个状态，
        # 属于朱的允许语义（激活 / 命中 / 危险）。这也是 badge="zhu" 那条 QSS 规则
        # 目前唯一的落地点 —— 在此之前它声明了却没人用，是一条死样式。
        self.result_note = W.badge("", "zhu")
        self.result_note.setVisible(False)
        row.addWidget(self.result_note)
        return head

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.foot_note = W.hint("")
        row.addWidget(self.foot_note, 1)
        self.btn_more = QPushButton("再取 20 部")
        self.btn_more.setVisible(False)
        self.btn_more.clicked.connect(self.load_more)
        row.addWidget(self.btn_more)
        return row

    def _apply_columns(self, spec: list[tuple[str, object, int]]) -> None:
        table = self.table
        table.setColumnCount(len(spec))
        table.setHorizontalHeaderLabels([c[0] for c in spec])
        header = table.horizontalHeader()
        for idx, (_title, mode, width) in enumerate(spec):
            header.setSectionResizeMode(idx, mode)       # type: ignore[arg-type]
            if width:
                table.setColumnWidth(idx, width)

    # ---------- 生命周期 ----------

    def ensure_loaded(self) -> None:
        """首次切到本页时才拉覆盖率（避免启动时白等一次查询）。"""
        if self._loaded:
            return
        self._loaded = True
        task = make_task(self.session.library.field_coverage)
        task.signals.done.connect(self._on_coverage)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def rebind(self, session: Session) -> None:
        """换库：换 Session，并把代检索块里的运行状态整体作废。

        **不能只换 ``self.session``**：代检索面板自己持着 Session 与一个跑到一半的
        运行（含旧库的 doc_id），旧库的编号在新库里可能是另一本书。
        """
        self.session = session
        self.recall.rebind(session)

    def _on_recall_toggled(self, opened: bool) -> None:
        if opened:
            self.recall.ensure_loaded()

    def _on_coverage(self, coverage: object) -> None:
        self._coverage = dict(coverage or {})            # type: ignore[arg-type]
        self.adv._coverage = self._coverage
        for row in self.adv.rows:
            row._coverage = self._coverage
            row._refresh_coverage()
        self._refresh_adv_label()

    # ---------- 交互 ----------

    def _on_mode_changed(self) -> None:
        self.session.mode = self.mode.currentData() or "or"

    def _refresh_adv_label(self) -> None:
        n = self.adv.condition_count()
        base = "高级检索 · 字段条件"
        self.adv_wrap.set_title(f"{base}（已设 {n} 条）" if n else base)
        self.btn_search.setText("检索" if not n else f"检索 · {n} 条")

    def reset(self) -> None:
        self.query.clear()
        self.adv.clear()
        self.session.clear_scope()
        self._render_scope()
        self._grouped_rows = []
        self._grouped_total = 0
        self.table.setRowCount(0)
        self._apply_columns(GROUPED_COLUMNS)
        self._show_empty("尚未检索", "输入关键词后回车即可检索；简繁互通，不必手动换形。")
        self.btn_back.setVisible(False)
        self.result_title.setText("检索结果")
        self.result_note.setVisible(False)
        self.btn_export.setVisible(False)
        self.foot_note.setText("")
        self.btn_more.setVisible(False)
        self.scope_changed.emit()
        self.status_message.emit("已重置")

    def clear_scope(self) -> None:
        self.session.clear_scope()
        self._render_scope()
        self.scope_changed.emit()
        self.status_message.emit("已取消圈定")

    def add_to_scope(self, doc_id: int, title: str = "") -> bool:
        if self.session.add_scope(doc_id, title):
            self._render_scope()
            self.scope_changed.emit()
            return True
        return False

    def _render_scope(self) -> None:
        self.scope_label.setText(self.session.scope_label())
        has = bool(self.session.scope)
        self.scope_label.setProperty("role", "mono" if has else "muted")
        self.scope_label.style().unpolish(self.scope_label)
        self.scope_label.style().polish(self.scope_label)
        self.btn_scope_clear.setVisible(has)

    def _on_export(self) -> None:
        """把「当前看到的那一批」打包成一个 ExportScope 交给 shell。

        两种视图分开处理，而不是共用一套 query：
        * 下钻视图 = 导出这**一部**（``doc_id``）；
        * 分组视图 = 导出命中集合，且**必须把圈定一起带上**——
          界面显示的命中是「圈定 ∩ 字段条件 ∩ 检索词」的交集，
          只传 query/fields 会导出圈定之外的文献（导出的比看到的多）。
        """
        if self._drill_doc is not None:
            self.export_requested.emit(ExportScope(
                label=f"#{self._drill_doc} · 逐页命中",
                kind="doc", doc_id=self._drill_doc,
                query=self.session.query))
            return
        if not self._grouped_rows:
            self.status_message.emit("没有可导出的结果")
            return
        doc_filter = self.adv.doc_filter() if self.adv_wrap.is_open() else None
        self.export_requested.emit(ExportScope(
            label=f"检索「{self.session.query}」命中的 {self._grouped_total} 部文献",
            kind="query",
            query=self.session.query,
            mode=self.session.mode,
            fields=doc_filter,
            doc_ids=list(self.session.scope) or None,
        ))

    # ---------- 检索 ----------

    def current_filter(self):
        """当前生效的字段条件（``DocFilter`` 或 ``None``）。

        高级面板**收起时视为无**——这与检索页自己的取值一致（``_start_search``
        就是这么判的）。AI 代检索通过它沿用同一个范围：圈定与字段条件都算范围，
        只沿用一半的话，「代检索说命中 3 部、检索页只看到 2 部」而两边都看不出原因。
        """
        return self.adv.doc_filter() if self.adv_wrap.is_open() else None

    def apply_query(self, terms: list[str], mode: str = "or",
                    near: int | None = None) -> None:
        """把外来的检索词灌进来并**真跑一次**（AI 代检索的「用这轮词去检索」）。

        必须真跑而不是把命中数搬过来：搬过来的数字**谁也复现不出**——
        代检索那条链路的统计口径、圈定范围、字段条件都可能与检索页当前状态
        不同，界面上就出现了一个看着合理、实则对不上的数。
        ``near`` 显式跟着走（代检索是 10，检索页默认 5，见 ``Session.near``）。
        """
        text = " ".join(t for t in terms if t)
        if not text:
            self.status_message.emit("没有可用的检索词")
            return
        self.query.setText(text)
        idx = self.mode.findData(mode)
        if idx >= 0:
            self.mode.setCurrentIndex(idx)
        self.session.apply_terms([t for t in terms if t], mode, near=near)
        self.run_search()

    def run_search(self) -> None:
        self._start_search(append=False)

    def load_more(self) -> None:
        self._start_search(append=True)

    def _start_search(self, *, append: bool) -> None:
        query = self.query.text().strip()
        if not query:
            self.status_message.emit("请输入关键词")
            self.query.setFocus()
            return
        self.session.query = query
        self.session.mode = self.mode.currentData() or "or"
        doc_filter = self.adv.doc_filter() if self.adv_wrap.is_open() else None

        self._pending_append = append
        if not append:
            self.result_title.setText(f"检索「{query}」…")
            self.result_note.setVisible(False)
            self._show_empty(f"检索「{query}」…", "正在检索，请稍候。")
        self.btn_search.setEnabled(False)
        self.btn_more.setEnabled(False)
        self.status_message.emit("检索中…")

        task = make_task(
            self.session.library.search_grouped, query,
            mode=self.session.mode,
            near=self.session.near,
            doc_ids=list(self.session.scope) or None,
            fields=doc_filter,
            limit=20,
            offset=len(self._grouped_rows) if append else 0,
        )
        self._pending_task = task
        task.signals.done.connect(self._on_grouped)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_grouped(self, payload: object) -> None:
        rows, total = payload                                   # type: ignore[misc]
        task = self._pending_task
        ms = (task.elapsed_ms if task else 0) or 0
        self.session.last_query_ms = ms
        if self._pending_append:
            self._grouped_rows.extend(rows)
        else:
            self._grouped_rows = list(rows)
        self._grouped_total = int(total)
        self._apply_columns(GROUPED_COLUMNS)
        self.btn_back.setVisible(False)
        self._fill_grouped()
        self._sync_result_head(ms)
        self.btn_search.setEnabled(True)
        self.btn_more.setEnabled(True)
        self.query_timing.emit(ms)
        self.status_message.emit(
            f"「{self.session.query}」命中 {self._grouped_total} 部 · {ms} ms")

    def _sync_result_head(self, ms: int) -> None:
        rows = self._grouped_rows
        self.btn_export.setVisible(bool(rows))
        if not rows:
            self.result_title.setText(f"「{self.session.query}」无命中")
            self.result_note.setVisible(False)
            self.foot_note.setText(self._empty_explain())
            self._show_empty(f"「{self.session.query}」无命中", self._empty_explain())
            self.btn_more.setVisible(False)
        else:
            self._show_table()
            hits = sum(int(r.get("hits") or 0) for r in rows)
            self.result_title.setText(
                f"「{self.session.query}」· {self._grouped_total} 部文献")
            self.result_note.setText(f"{hits} 处命中")
            self.result_note.setVisible(True)
            self.foot_note.setText(
                f"耗时 {ms} ms · 模式 {self.session.mode_label()}"
                f" · 已列 {len(rows)}/{self._grouped_total} 部")
            self.btn_more.setVisible(len(rows) < self._grouped_total)

    def _empty_explain(self) -> str:
        """0 命中时给原因，别只丢一句「没有结果」。"""
        bits: list[str] = []
        if self.session.scope:
            bits.append(f"已圈定 {len(self.session.scope)} 部，命中被限制在圈内")
        n = self.adv.condition_count() if self.adv_wrap.is_open() else 0
        if n:
            bits.append(f"另有 {n} 条字段条件（覆盖率见高级面板右侧角标）")
        if self.session.mode == "all":
            bits.append("当前是 AND 模式，可切「任一命中（OR）」放宽")
        if self.session.mode == "near":
            bits.append(f"NEAR 要求词在 {self.session.near} 词窗口内共现，可切 OR 放宽")
        bits.append("繁简已互通，无需手动换形")
        return "；".join(bits)

    # ---------- 填表 ----------

    def _snippet_label(self, text: str) -> QLabel:
        prefix, hit, suffix = splice(text, self.session.query)
        if hit:
            html = (f"{_esc(prefix)}"
                    f'<span style="background:{theme.PALETTE["zhu_soft"]};'
                    f'color:{theme.PALETTE["zhu"]};'
                    f'border-bottom:1px solid {theme.PALETTE["zhu_line"]};">'
                    f"{_esc(hit)}</span>{_esc(suffix)}")
        else:
            html = _esc(prefix)
        lab = QLabel(html)
        lab.setTextFormat(Qt.RichText)
        lab.setContentsMargins(6, 0, 6, 0)
        # 检索片段 = **档案原文**（带朱笔高亮）→ 衬线 15。
        # 它是 QLabel 而不是控件 role，因为它被塞进表格单元格当 cellWidget；
        # 走 role="archive" 这条 QSS 规则（QLabel 也能挂 role）。
        lab.setProperty("role", "archive")
        lab.setToolTip((text or "")[:400])
        return lab

    def _fill_grouped(self) -> None:
        table = self.table
        table.setRowCount(len(self._grouped_rows))
        # 行高按**当前字体**现算，不写死（见 W.row_height_for 的注释）
        row_h = W.row_height_for(table, "body")
        for i, row in enumerate(self._grouped_rows):
            doc_id = int(row["doc_id"])
            title = str(row.get("title") or "")
            pages = row.get("pages") or []

            item0 = QTableWidgetItem(f"#{doc_id}")
            item0.setData(Qt.UserRole, doc_id)
            item0.setToolTip("双击进入逐页命中清单")
            table.setItem(i, 0, item0)

            # 题名是档案文本 → 衬线；#id 是标识 → 等宽。混排靠 item.setFont，
            # 因为 QSS 的 role 选择器够不着 QTableWidgetItem。
            item1 = QTableWidgetItem(title)
            item1.setFont(W.font_for("body"))
            item1.setToolTip(title)
            table.setItem(i, 1, item1)

            item2 = QTableWidgetItem(str(row.get("hits", "")))
            item2.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            item2.setFont(W.font_for("mono"))
            table.setItem(i, 2, item2)

            pages_txt = "、".join(str(p) for p in pages[:6])
            if len(pages) > 6:
                pages_txt += f" …（共 {len(pages)} 页）"
            item3 = QTableWidgetItem(pages_txt)
            item3.setFont(W.font_for("mono"))
            item3.setToolTip("、".join(str(p) for p in pages))
            table.setItem(i, 3, item3)

            table.setCellWidget(i, 4, self._snippet_label(row.get("snippet") or ""))
            table.setRowHeight(i, row_h)

    # ---------- 下钻 ----------

    def _on_row_activated(self) -> None:
        if self._drill_doc is not None:
            row = self.table.currentRow()
            if row >= 0:
                item = self.table.item(row, 0)
                if item is not None:
                    page_no = item.data(Qt.UserRole)
                    self.open_doc.emit(self._drill_doc, page_no)
            return
        row = self.table.currentRow()
        if row < 0 or row >= len(self._grouped_rows):
            return
        data = self._grouped_rows[row]
        self.drill(int(data["doc_id"]), str(data.get("title") or ""))

    def drill(self, doc_id: int, title: str = "") -> None:
        """中栏就地换成「该文献的逐页命中清单」。"""
        self._drill_doc = doc_id
        self.btn_back.setVisible(True)
        self.result_title.setText(f"#{doc_id} {title} · 逐页命中")
        self.result_note.setVisible(False)
        self.btn_more.setVisible(False)
        self.status_message.emit("载入逐页命中…")

        task = make_task(
            self.session.library.search_pages, self.session.query,
            mode=self.session.mode, doc_ids=[doc_id], limit=500,
        )
        self._pending_task = task
        task.signals.done.connect(self._on_drill)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_drill(self, rows: object) -> None:
        pages = list(rows or [])                                 # type: ignore[arg-type]
        self._apply_columns(DRILL_COLUMNS)
        self.btn_export.setVisible(bool(pages))
        if not pages:
            self._show_empty("本部没有逐页命中",
                             "聚合视图里的命中数来自本部的匹配页；"
                             "若这里为空，说明该文献已被范围或时间条件排除。")
        else:
            self._show_table()
        table = self.table
        table.setRowCount(len(pages))
        row_h = W.row_height_for(table, "body")
        for i, row in enumerate(pages):
            label = row.get("page_label")
            page_no = row.get("page_no")
            page_txt = label if label else f"p.{page_no}*"
            item0 = QTableWidgetItem(str(page_txt))
            item0.setData(Qt.UserRole, int(page_no))
            # 有原书页码标注时是**档案原文**（如「上卷 頁三」）→ 衬线；
            # 没有标注时退化成扫描页序 p.N，那是标识 → 等宽。同一列两种字体，
            # 恰好替读者说出了「这一格是真的还是推的」。
            item0.setFont(W.font_for("body" if label else "mono"))
            item0.setToolTip("有原书页码标注" if label
                             else f"无页码标注，显示扫描页序 p.{page_no}*")
            table.setItem(i, 0, item0)

            conf = row.get("ocr_conf")
            item1 = QTableWidgetItem("—" if conf is None else f"{conf:.0%}")
            item1.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            item1.setFont(W.font_for("mono"))
            if conf is not None and conf < 0.85:
                # 语义色走 PALETTE —— `Qt.darkYellow` 是调色板之外的颜色来源，
                # 主题一换它就留在原地（而且深浅由 Qt 样式定，不由我们定）。
                item1.setForeground(QBrush(QColor(theme.PALETTE["warn"])))
                item1.setToolTip("低置信度页，建议校对（M2）")
            table.setItem(i, 1, item1)

            table.setCellWidget(i, 2, self._snippet_label(row.get("ocr_text") or ""))
            table.setRowHeight(i, row_h)
        ms = (self._pending_task.elapsed_ms if self._pending_task else 0) or 0
        self.session.last_query_ms = ms
        self.query_timing.emit(ms)
        self.foot_note.setText(
            f"共 {len(pages)} 页命中 · {ms} ms · 双击任意行打开阅览器（M1 只读）")

    def back_to_grouped(self) -> None:
        self._drill_doc = None
        self._apply_columns(GROUPED_COLUMNS)
        self._fill_grouped()
        self._sync_result_head(self.session.last_query_ms or 0)
        self.btn_back.setVisible(False)
    def _on_failed(self, message: str) -> None:
        self.result_title.setText("检索失败")
        self.result_note.setVisible(False)
        self.btn_export.setVisible(False)
        self.foot_note.setText(message)
        self._show_empty("检索失败", message)
        self.btn_search.setEnabled(True)
        self.btn_more.setEnabled(True)
        self.status_message.emit(f"出错：{message}")
