"""标注页（M4-D）：原书页码标注 + 页面时间标注。

**为什么是新开的顶级页，而不是并进阅览器**：

原型 v2 把「本页标注」放在阅览器右栏的折叠区里，只能**看**和**确认当前页**。
但这一轮要做的是**一整套批量流程**：扫描候选 / 锚点填充 / 整体位移 /
CSV 往返 / LLM 补漏。塞进阅览器那 210px 宽的左栏会丢掉其中五类功能。

两套接口几乎完全同构（``scan → 候选 → confirm`` 流转、``set`` 直录、
``export|import`` CSV、``pending/confirmed`` 双态），所以 IA 沿用 M4-C 的
``SubNav`` + ``QStackedWidget`` 范式：**一个「标注」页 + 两个子页**
（页码 / 页面时间）；``library.labels/page_label/times`` 是真源。

读代码才知道、写界面**必须**遵守的六条（都在 .tmp/m4d_probe.py 里验过）：

1. ``scan_candidates`` **保留** ``confirmed``（``kept_confirmed`` 计数）；
   而 ``anchor_fill`` **无条件覆盖**全部标注 —— 两个按钮的提示语必须分开写，
   不能都说成「不动手标」。
2. ``anchor_fill`` 把 ``num <= 0`` 的页标成 ``front-{扫描页号}``，
   不是负数、也不是 ``front-|num|`` —— 开跑前要预告这批。
3. ``shift_labels`` 只动 ``label.isdigit()`` 的标签，非数字进 ``skipped``
   —— **``skipped`` 必须显式列出来**，不能只报 ``moved``。
4. ``set_time`` 有 1800–2100 闸门，越界是**返回值** ``{"set": False, "reason"}``
   而不是异常 —— 表单校验用同一口径，不另定边界。
5. ``scan_candidates`` 要打开 PDF 取文本层（可能慢、失败**静默成 0 条**），
   ``llm_fill`` 要打网络 —— 两者都必须后台线程。
6. 「渲染不出来就不许操作」：没选文献就没有任何按钮可点；
   LLM 前置不满足就不给「LLM 补漏」点（沿用 M4-C 的 ``ai_setup`` 闸门）。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QStackedWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core import aijob
from ..core.session import Session
from . import widgets as W
from .aicommon import lab, repolish, rich, short_title
from .workers import make_task, submit

#: 子页（key 稳定，文案可改）
SUBPAGES: tuple[tuple[str, str], ...] = (
    ("label", "原书页码"),
    ("time", "页面时间"),
)

#: 年份闸门 —— 与 ``src.pagetime.set_time`` 同一个口径，**不许另定边界**
YEAR_MIN = 1800
YEAR_MAX = 2100

#: 候选表高度上限（要够看十来行，又不能把窗口顶高）
CAND_H = 250
#: 编辑区高度上限
EDIT_H = 190
#: 变更对照区高度上限。对照里印的是**原书页码原文**（档案文本），
#: M5-A 起用衬线 15px，行变高，所以上限也跟着抬：150 → 170。
DIFF_H = 170
#: LLM 输出区高度。它印的是**每批填充/跳过情况**（过程报告，不是档案文本），
#: 所以走 role="log"（等宽 11）而不是衬线 —— 高度也就不必跟着正文涨。
LLM_H = 120

#: 各表里**装档案原文**的列下标（其余列走等宽）。判据同 `_fill_row`。
#: 页码表：`[扫描页, 原书页码原文, 来源, 置信]` → 第 1 列。
ARCHIVE_COLS_LABEL = frozenset({1})
#: 时间表：`[扫描页, 起始年, 结束年, 时间原文, 来源·置信]` → 第 3 列。
#: 两个年份是**换算出来的**公元年（等宽），只有 time_label 是史料上的字（衬线）。
ARCHIVE_COLS_TIME = frozenset({3})


def _src_badge(source: str) -> str:
    """来源的中文名（``pagelabel``/``pagetime`` 的 source 取值）。"""
    return {
        "textlayer": "PDF 文本层", "regex": "正则", "anchor": "锚点",
        "manual": "手工", "csv": "CSV", "llm": "LLM",
    }.get(str(source or ""), str(source or "—"))


def _conf_badge(conf: str) -> str:
    return {"confirmed": "已确认", "pending": "待确认"}.get(str(conf or ""), str(conf or "—"))


class MarkPage(QWidget):
    """标注：原书页码 + 页面时间。"""

    status_message = Signal(str)
    #: 要求主窗口开启「库忙」（跨异步的长任务：扫描 / LLM）
    busy_requested = Signal(str)
    busy_released = Signal()
    #: 「去配置页」（LLM 前置不满足时）
    goto_config = Signal()

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._loaded = False
        self._docs: list[dict] = []
        #: 当前选中的文献 id（两个子页共用同一部，切子页不丢）
        self._doc_id: int | None = None
        #: 页码侧：扫描候选 / 已存标注
        self._cands: list[dict] = []
        self._labels: list[dict] = []
        #: 时间侧
        self._tcands: list[dict] = []
        self._times: list[dict] = []
        #: 位移的「前一状态」，用于变更前后对照
        self._shift_before: dict[int, str] | None = None
        #: 运行中的后台任务
        self._task = None
        self._busy_held = False
        #: 后台任务启动时的 doc_id（信号只连绑定方法，额外参数走这里）
        self._pending_doc: int | None = None
        #: 最近一条状态消息（断言用：状态栏会被后续操作覆盖）
        self._status_seen: str = ""
        #: LLM provider 盒子（惰性建；与 M4-C 共用 aijob.LLMBox 通路）
        self._box: aijob.LLMBox | None = None
        self._setup: dict = {}

        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 8)
        box.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(W.h1("标注"))
        head.addWidget(W.spacer())
        self.lbl_doc = W.badge("未选文献", "warn")
        head.addWidget(self.lbl_doc)
        box.addLayout(head)

        box.addWidget(W.hint(
            "把扫描页序对应到原书页码、把页面上的纪年换算成公元年。"
            "两者都支持：扫描候选 → 逐页确认，以及批量手段（锚点填充 / 整体位移 / CSV / LLM）。"
            "改的是 page_labels 与 page_times 两张表，不动正文。"))

        # 选文献（两个子页共用）
        pick = W.Card()
        prow = QHBoxLayout()
        prow.setSpacing(8)
        prow.addWidget(lab("文献"))
        self.doc_box = QComboBox()
        self.doc_box.setMinimumWidth(360)
        self.doc_box.currentIndexChanged.connect(self._on_doc_changed)
        prow.addWidget(self.doc_box, 1)
        prow.addWidget(W.hint("标注按文献进行；切子页不会丢当前选择。"))
        pick.body.addLayout(prow)
        box.addWidget(pick)

        self.subnav = W.SubNav(SUBPAGES)
        self.subnav.changed.connect(self._on_subnav)
        box.addWidget(self.subnav)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_label_page())
        self.stack.addWidget(self._build_time_page())
        box.addWidget(self.stack, 1)

    # ============================================================ 页码子页

    def _build_label_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 2, 0, 0)
        box.setSpacing(8)

        # ---- 扫描 / 锚点 / 位移 / CSV 动作行 ----
        card = W.Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_lscan = QPushButton("扫描页码候选")
        self.btn_lscan.setProperty("accent", True)
        self.btn_lscan.setToolTip(
            "从该文献的 PDF 文本层提取页码（无文本层时退回正则）。"
            "**已确认的手工标注不会被改动** —— 扫描只补 pending 的页。")
        self.btn_lscan.clicked.connect(self._on_label_scan)
        row.addWidget(self.btn_lscan)

        # 按钮文字**不用省略号**：离屏字体缺「…」字形时会被渲染成「...」并挤占
        # 宽度，出图里看着像被截断（实测「锚点填充…」→「锚点填充...」）。
        # 弹窗/二次确认的语义靠 tooltip 与点击后的对话框说明，不靠这几个点。
        self.btn_lanchor = QPushButton("锚点填充")
        # 给足宽度：中文 + 省略号的 sizeHint 在离屏字体会被算窄，出图里被截成
        # 「锚点填充...」——按钮上的字被截是最没必要的观感损失。
        self.btn_lanchor.setMinimumWidth(104)
        self.btn_lanchor.setToolTip(
            "声明「扫描第 N 页 = 原书第 M 页」，按偏移量一次标完整部。"
            "⚠ 与「扫描」不同：锚点填充会**覆盖该文献的全部标注**（含手工标注），"
            "偏移量推出 <=0 的页会标成 front-扫描页号。")
        self.btn_lanchor.clicked.connect(self._on_label_anchor_prompt)
        row.addWidget(self.btn_lanchor)

        self.btn_lshift = QPushButton("整体位移")
        self.btn_lshift.setMinimumWidth(96)
        self.btn_lshift.setToolTip(
            "把所有**纯数字**页码 ±N。非数字标注（front-3、第3卷-88）不动，会列出来。")
        self.btn_lshift.clicked.connect(self._on_label_shift_prompt)
        row.addWidget(self.btn_lshift)
        row.addWidget(W.vrule())
        self.btn_lexport = QPushButton("导出 CSV")
        self.btn_lexport.setProperty("flat", True)
        self.btn_lexport.clicked.connect(self._on_label_export)
        row.addWidget(self.btn_lexport)
        self.btn_limport = QPushButton("导入 CSV")
        self.btn_limport.setProperty("flat", True)
        self.btn_limport.setToolTip(
            "从 CSV 批量灌入（utf-8-sig，Excel 直接存即可）。空页码行会跳过。")
        self.btn_limport.clicked.connect(self._on_label_import)
        row.addWidget(self.btn_limport)
        row.addWidget(W.spacer())
        self.lbl_lstat = W.one_line(W.mono(""))
        row.addWidget(self.lbl_lstat)
        card.body.addLayout(row)
        box.addWidget(card)

        # ---- 候选 / 已标 双表 ----
        split = QHBoxLayout()
        split.setSpacing(8)

        left = W.Card()
        left.body.addWidget(lab("扫描候选（未确认）"))
        self.tbl_cand = QTableWidget(0, 4)
        self.tbl_cand.setHorizontalHeaderLabels(
            ["扫描页", "原书页码", "来源", "操作"])
        self._tidy_table(self.tbl_cand)
        self.tbl_cand.itemSelectionChanged.connect(self._on_cand_pick)
        # 滚动区引用**存下来**：靠 tbl.parentWidget() 反推不可靠
        # （setWidget 的重父时序 + QScrollArea 内部还隔着一层 viewport）。
        self.sc_cand = W.scroll_area(self.tbl_cand, max_h=CAND_H, min_h=140)
        left.body.addWidget(self.sc_cand)
        split.addWidget(left, 1)

        right = W.Card()
        right.body.addWidget(lab("已存标注（前 200 条）"))
        self.tbl_label = QTableWidget(0, 4)
        self.tbl_label.setHorizontalHeaderLabels(
            ["扫描页", "原书页码", "来源", "置信"])
        self._tidy_table(self.tbl_label)
        self.tbl_label.itemSelectionChanged.connect(self._on_label_pick)
        self.sc_label = W.scroll_area(self.tbl_label, max_h=CAND_H, min_h=140)
        right.body.addWidget(self.sc_label)
        split.addWidget(right, 1)
        # ⚠ 三件事一起做才能让双表区「按内容收口、不被拉满」：
        #   ① 不给 stretch（给了会拉满一整屏）；
        #   ② 卡片自身跟表格走（QVBoxLayout 会把多余纵向空间分给还能长大的项）；
        #   ③ 表格按行数自适应（_fit_table）。
        # 卡片高度由 _fit_scroll 跟着表格现算（见那里的 docstring）。
        box.addLayout(split)

        # ---- 录入 / 确认（单页） ----
        edit = W.Card()
        edit.body.addWidget(lab("单页录入 / 确认"))
        erow = QHBoxLayout()
        erow.setSpacing(6)
        erow.addWidget(QLabel("扫描页"))
        self.sp_lpage = W.Spin()
        self.sp_lpage.setRange(1, 1)
        self.sp_lpage.setFixedWidth(88)
        erow.addWidget(self.sp_lpage)
        erow.addWidget(QLabel("原书页码"))
        self.ed_llabel = QLineEdit()
        self.ed_llabel.setPlaceholderText("如 12 / p.12 / 上卷 p.45")
        self.ed_llabel.setMinimumWidth(180)
        self.ed_llabel.returnPressed.connect(self._on_label_set)
        erow.addWidget(self.ed_llabel)
        erow.addWidget(QLabel("卷"))
        self.ed_lvol = QLineEdit()
        self.ed_lvol.setFixedWidth(64)
        self.ed_lvol.setPlaceholderText("可空")
        erow.addWidget(self.ed_lvol)
        erow.addWidget(QLabel("册"))
        self.ed_lissue = QLineEdit()
        self.ed_lissue.setFixedWidth(64)
        self.ed_lissue.setPlaceholderText("可空")
        erow.addWidget(self.ed_lissue)
        erow.addWidget(W.spacer())
        self.btn_lset = QPushButton("录入（直写）")
        self.btn_lset.setProperty("accent", True)
        self.btn_lset.clicked.connect(self._on_label_set)
        erow.addWidget(self.btn_lset)
        self.btn_lconfirm = QPushButton("确认该页")
        self.btn_lconfirm.clicked.connect(self._on_label_confirm)
        erow.addWidget(self.btn_lconfirm)
        edit.body.addLayout(erow)
        edit.body.addWidget(rich(
            "「录入」直接写库（source=manual、confidence=confirmed），"
            "「确认」只把候选的 confidence 置为 confirmed。"
            "卷/册留空表示<b>保留原值</b>（不是清空）。"))
        box.addWidget(edit)

        # ---- 变更对照（位移前后） ----
        self.card_diff = W.Card()
        self.card_diff.body.addWidget(lab("变更对照"))
        self.txt_diff = QPlainTextEdit()
        self.txt_diff.setReadOnly(True)
        # 逐页对照里印的是**原书页码原文**（如「上卷 頁三」）→ 档案文本，走衬线。
        self.txt_diff.setProperty("role", "archive")
        self.txt_diff.setFixedHeight(DIFF_H)
        self.txt_diff.setPlaceholderText("整体位移前后会在这里列出逐页对照")
        self.card_diff.body.addWidget(self.txt_diff)
        self.card_diff.setVisible(False)
        box.addWidget(self.card_diff)
        # 弹性项**放最后**：把多余纵向空间全吃掉，上面的双表与录入卡就按内容
        # 紧挨排布。放在双表之后、录入卡之前会把录入卡推到窗口底部，
        # 中间空一大块（出图 28 第一版就是这样）。
        box.addWidget(W.spacer(), 1)

        return page

    # ============================================================ 时间子页

    def _build_time_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 2, 0, 0)
        box.setSpacing(8)

        card = W.Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_tscan = QPushButton("扫描时间候选")
        self.btn_tscan.setProperty("accent", True)
        self.btn_tscan.setToolTip(
            "正则扫描页面上的纪年（民国N年 / 光绪N年 / 公元年）并换算。"
            "已确认的记录不会被改动。")
        self.btn_tscan.clicked.connect(self._on_time_scan)
        row.addWidget(self.btn_tscan)

        self.btn_tllm = QPushButton("LLM 补漏")
        self.btn_tllm.setMinimumWidth(104)
        self.btn_tllm.setToolTip(
            "对**没有任何时间记录**的页分批调模型提取（10 页一批、每页取 300 字）。"
            "某批输出不是合法 JSON 会跳过该批继续跑，跳过的页数会报出来。")
        self.btn_tllm.clicked.connect(self._on_time_llm)
        row.addWidget(self.btn_tllm)
        row.addWidget(W.vrule())
        self.btn_texport = QPushButton("导出 CSV")
        self.btn_texport.setProperty("flat", True)
        self.btn_texport.clicked.connect(self._on_time_export)
        row.addWidget(self.btn_texport)
        self.btn_timport = QPushButton("导入 CSV")
        self.btn_timport.setProperty("flat", True)
        self.btn_timport.setToolTip("空 year_int 行会跳过。")
        self.btn_timport.clicked.connect(self._on_time_import)
        row.addWidget(self.btn_timport)
        row.addWidget(W.spacer())
        self.lbl_tstat = W.one_line(W.mono(""))
        row.addWidget(self.lbl_tstat)
        card.body.addLayout(row)
        # LLM 前置（沿用 M4-C 的 ai_setup 闸门）
        self.lbl_tgate = W.label("", role="danger")
        self.lbl_tgate.setWordWrap(True)
        self.lbl_tgate.setVisible(False)
        card.body.addWidget(self.lbl_tgate)
        grow = QHBoxLayout()
        self.btn_tgate_config = QPushButton("去配置页")
        self.btn_tgate_config.setProperty("flat", True)
        self.btn_tgate_config.clicked.connect(self.goto_config.emit)
        self.btn_tgate_config.setVisible(False)
        grow.addWidget(self.btn_tgate_config)
        grow.addStretch(1)
        card.body.addLayout(grow)
        box.addWidget(card)

        split = QHBoxLayout()
        split.setSpacing(8)

        left = W.Card()
        left.body.addWidget(lab("扫描候选（未确认）"))
        self.tbl_tcand = QTableWidget(0, 5)
        self.tbl_tcand.setHorizontalHeaderLabels(
            ["扫描页", "公元年", "原文", "来源", "操作"])
        self._tidy_table(self.tbl_tcand)
        self.tbl_tcand.itemSelectionChanged.connect(self._on_tcand_pick)
        self.sc_tcand = W.scroll_area(self.tbl_tcand, max_h=CAND_H, min_h=140)
        left.body.addWidget(self.sc_tcand)
        split.addWidget(left, 1)

        right = W.Card()
        right.body.addWidget(lab("已存时间（前 200 条）"))
        self.tbl_time = QTableWidget(0, 5)
        self.tbl_time.setHorizontalHeaderLabels(
            ["扫描页", "公元年", "止年", "原文", "来源/置信"])
        self._tidy_table(self.tbl_time)
        self.tbl_time.itemSelectionChanged.connect(self._on_time_pick)
        self.sc_time = W.scroll_area(self.tbl_time, max_h=CAND_H, min_h=140)
        right.body.addWidget(self.sc_time)
        split.addWidget(right, 1)
        # ⚠ 三件事一起做才能让双表区「按内容收口、不被拉满」：
        #   ① 不给 stretch（给了会拉满一整屏）；
        #   ② 卡片自身跟表格走（QVBoxLayout 会把多余纵向空间分给还能长大的项）；
        #   ③ 表格按行数自适应（_fit_table）。
        # 卡片高度由 _fit_scroll 跟着表格现算（见那里的 docstring）。
        box.addLayout(split)

        edit = W.Card()
        edit.body.addWidget(lab("单页录入 / 确认"))
        erow = QHBoxLayout()
        erow.setSpacing(6)
        erow.addWidget(QLabel("扫描页"))
        self.sp_tpage = W.Spin()
        self.sp_tpage.setRange(1, 1)
        self.sp_tpage.setFixedWidth(88)
        erow.addWidget(self.sp_tpage)
        erow.addWidget(QLabel("公元年"))
        self.sp_tyear = W.Spin()
        self.sp_tyear.setRange(YEAR_MIN, YEAR_MAX)
        self.sp_tyear.setValue(1931)
        self.sp_tyear.setFixedWidth(96)
        self.sp_tyear.valueChanged.connect(self._validate_year)
        erow.addWidget(self.sp_tyear)
        erow.addWidget(QLabel("原文"))
        self.ed_tlabel = QLineEdit()
        self.ed_tlabel.setPlaceholderText("如 民国二十年一月（可空）")
        self.ed_tlabel.setMinimumWidth(170)
        erow.addWidget(self.ed_tlabel)
        erow.addWidget(W.spacer())
        self.btn_tset = QPushButton("录入（直写）")
        self.btn_tset.setProperty("accent", True)
        self.btn_tset.clicked.connect(self._on_time_set)
        erow.addWidget(self.btn_tset)
        self.btn_tconfirm = QPushButton("确认该页")
        self.btn_tconfirm.clicked.connect(self._on_time_confirm)
        erow.addWidget(self.btn_tconfirm)
        edit.body.addLayout(erow)
        self.lbl_tyear_warn = W.label("", role="danger")
        self.lbl_tyear_warn.setVisible(False)
        edit.body.addWidget(self.lbl_tyear_warn)
        edit.body.addWidget(rich(
            f"年份闸门：<b>{YEAR_MIN}–{YEAR_MAX}</b>（与 CLI 同一个口径，"
            "越界会被业务层拒绝并说明原因）。日期范围留空 = 单点时间。"))
        box.addWidget(edit)

        # LLM 输出
        self.card_llm = W.Card()
        self.card_llm.body.addWidget(lab("LLM 补漏结果"))
        self.txt_llm = QPlainTextEdit()
        self.txt_llm.setReadOnly(True)
        # 这里印的是**过程报告**（每批填充 / 跳过 / 重试），不是档案文本 ——
        # 所以它是 log（等宽 11），不是 archive（衬线 15）。
        # 判据始终是「这段字是史料，还是关于史料的运行状态」。
        self.txt_llm.setProperty("role", "log")
        self.txt_llm.setFixedHeight(LLM_H)
        self.txt_llm.setPlaceholderText("运行后显示每批的填充 / 跳过情况")
        self.card_llm.body.addWidget(self.txt_llm)
        self.card_llm.setVisible(False)
        box.addWidget(self.card_llm)
        # 弹性项放最后（理由同页码子页）
        box.addWidget(W.spacer(), 1)

        return page

    @staticmethod
    def _tidy_table(tbl: QTableWidget) -> None:
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        tbl.setSelectionMode(QAbstractItemView.SingleSelection)
        tbl.verticalHeader().setVisible(False)
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        tbl.setMinimumHeight(140)

    @staticmethod
    def _fit_scroll(area, tbl: QTableWidget, *, pad: int = 8) -> None:
        """把表格外面的 ``QScrollArea``（连同它所在的卡片）收到表格实际高度。

        ``setWidgetResizable(True)`` 会让表格按 **viewport** 高度布局，而 viewport
        比滚动区自身少掉边框与滚动条——只调表格高度时，滚动区仍停在旧上限，
        表格就被按小一圈的 viewport 排布，**最后一行切一半**（出图 28 实测第 6 行）。
        两边一起收才对齐，``pad`` 补偿边框/滚动条那几像素。
        """
        if area is None:
            return
        want = min(tbl.minimumHeight() + pad, CAND_H)
        area.setMinimumHeight(want)
        area.setMaximumHeight(want)
        card = area.parentWidget()
        if card is not None:
            # 卡片也要跟着收：QVBoxLayout 会把多余纵向空间分给还能长大的项，
            # 卡片不封顶的话表格贴着顶、卡片底下一片白，看起来和「空膛」一样。
            card.setMaximumHeight(want + 62)
            card.setMinimumHeight(0)

    @staticmethod
    def _fit_table(tbl: QTableWidget, *, min_h: int = 140, max_h: int = CAND_H) -> None:
        """让表格高度跟着行数走，别在滚动区里被拉满留空膛。

        ``scroll_area`` 内部是 ``setWidgetResizable(True)``，表格会被拉满滚动区
        的高度——6 行数据的表也撑成 250px，下方 100px 纯空白（出图 27/28 实测）。
        这里按「表头 + 行高 × 行数 + 一点余量」算一个内容高度，夹在 [min_h, max_h]。
        ``QTableWidget`` 不给行高给 total，只能逐行累加。
        """
        head = tbl.horizontalHeader().height()
        rows = sum(tbl.rowHeight(r) for r in range(tbl.rowCount()))
        # 余量要够：表头也算进去了，但表格边框 / 末行下沿还会各吃 1~2px，
        # 给少了会在最后一行**切一半**（出图 28 实测第 6 行被裁）。
        want = head + rows + (10 if tbl.rowCount() else 0)
        tbl.setMinimumHeight(max(min_h, min(want, max_h)))
        tbl.setMaximumHeight(max_h)

    # ============================================================ 生命周期

    def ensure_loaded(self, *, force: bool = False) -> None:
        if self._loaded and not force:
            return
        self._loaded = True
        self._reload_docs()
        self._refresh_gate()
        self._refresh_actions()

    def rebind(self, session: Session) -> None:
        """换库：换 Session、清掉全部缓存与选中。

        **不保留旧文献选择**：上一个库的 doc_id 在新库里可能是另一本书。
        """
        self.session = session
        self._loaded = False
        self._task = None
        self._pending_doc = None
        self._box = None
        self._docs = []
        self._doc_id = None
        self._cands = []
        self._labels = []
        self._tcands = []
        self._times = []
        self._shift_before = None
        self._setup = {}
        self.tbl_cand.setRowCount(0)
        self.tbl_label.setRowCount(0)
        self.tbl_tcand.setRowCount(0)
        self.tbl_time.setRowCount(0)
        self.txt_diff.clear()
        self.txt_llm.clear()
        self.card_diff.setVisible(False)
        self.card_llm.setVisible(False)
        self.doc_box.blockSignals(True)
        self.doc_box.clear()
        self.doc_box.blockSignals(False)
        if self._busy_held:
            self.busy_released.emit()
            self._busy_held = False

    def _on_subnav(self, key: str) -> None:
        self.stack.setCurrentIndex(0 if key == "label" else 1)
        self._refresh_gate()

    def focus_doc(self, doc_id: int, page_no: int = 1) -> None:
        """外部入口（阅览器的「标注本页…」）：选中某文献并把两个页号输入框带上。

        由 shell 调用——页面之间不互相调用（M4-A/M4-C 同一条规矩）。
        """
        self.ensure_loaded()
        for i in range(self.doc_box.count()):
            if int(self.doc_box.itemData(i)) == int(doc_id):
                if self.doc_box.currentIndex() != i:
                    self.doc_box.setCurrentIndex(i)   # 触发 _on_doc_changed
                break
        if self._doc_id == int(doc_id):
            for sp in (self.sp_lpage, self.sp_tpage):
                sp.setValue(max(1, int(page_no)))

    # ============================================================ 文献列表

    def _reload_docs(self) -> None:
        """填充文献下拉。**只列库里真有页的**，空文献没法标。"""
        rows, _total = self.session.library.catalog()
        self._docs = [dict(r) for r in rows]
        self.doc_box.blockSignals(True)
        self.doc_box.clear()
        for d in self._docs:
            title = short_title(str(d.get("title") or "")) or f"#{d['id']}"
            self.doc_box.addItem(f"#{d['id']}  {title}", int(d["id"]))
        self.doc_box.blockSignals(False)
        if self.doc_box.count():
            self.doc_box.setCurrentIndex(0)
        self._on_doc_changed()

    def _on_doc_changed(self, *_a) -> None:
        doc_id = self.doc_box.currentData()
        self._doc_id = int(doc_id) if doc_id is not None else None
        if self._doc_id is None:
            self._set_no_doc()
            return
        n = self._page_count(self._doc_id)
        self.lbl_doc.setText(f"#{self._doc_id} · {n} 页")
        self.lbl_doc.setProperty("badge", "soft")
        repolish(self.lbl_doc)
        for sp in (self.sp_lpage, self.sp_tpage):
            sp.setRange(1, max(1, n))
        self._reload_labels()
        self._reload_times()
        self._refresh_actions()

    def _set_no_doc(self) -> None:
        """清成「未选文献」态：徽章转警示、两张表清空、整排按钮禁用。"""
        self._doc_id = None
        self._cands = []
        self._labels = []
        self._tcands = []
        self._times = []
        self.tbl_cand.setRowCount(0)
        self.tbl_label.setRowCount(0)
        self.tbl_tcand.setRowCount(0)
        self.tbl_time.setRowCount(0)
        self.lbl_lstat.setText("")
        self.lbl_tstat.setText("")
        self.lbl_doc.setText("未选文献")
        self.lbl_doc.setProperty("badge", "warn")
        repolish(self.lbl_doc)
        self._refresh_actions()

    def _page_count(self, doc_id: int) -> int:
        """页数 —— 走 ``library.page_count``（真源），不在本地猜。"""
        try:
            return int(self.session.library.page_count(doc_id))
        except Exception:                                   # noqa: BLE001
            return 0

    # ---- 供断言与「录入后回显」用的两个薄查询 ----

    def _say(self, text: str) -> None:
        """发状态消息，同时留一份在 ``self._status_seen``。

        留痕是为了断言：状态栏文案会被后续操作覆盖（M2 的坑），
        而「扫描 0 候选时到底说了什么」正是 M4-D 要钉住的诚实性行为。
        """
        self._status_seen = text
        self.status_message.emit(text)

    def labels_lookup(self, scan_page_no: int) -> str | None:
        """当前文献某扫描页的原书页码（未标返回 None，**不编造 p.N**）。"""
        if self._doc_id is None:
            return None
        return self.session.library.page_label(self._doc_id, scan_page_no)

    def times_lookup(self, scan_page_no: int) -> int | None:
        """当前文献某扫描页的公元年（未标返回 None）。"""
        if self._doc_id is None:
            return None
        for t in self._times:
            if int(t["scan_page_no"]) == int(scan_page_no):
                return t.get("year_int")
        return None

    # ============================================================ 前置 / 可用性

    def _refresh_gate(self) -> None:
        """LLM 前置（只影响时间子页的「LLM 补漏」）。"""
        self._setup = self.session.library.ai_setup()
        ready = bool(self._setup.get("ready"))
        page_is_time = self.subnav.current() == "time"
        self.lbl_tgate.setVisible(not ready and page_is_time)
        self.btn_tgate_config.setVisible(not ready and page_is_time)
        if not ready:
            self.lbl_tgate.setText(_llm_gate_text(self._setup))
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        """**渲染不出来就不许操作**：没选文献就整排按钮不可点。"""
        has_doc = self._doc_id is not None
        running = self._task is not None
        ready = bool(self._setup.get("ready"))
        for btn in (self.btn_lscan, self.btn_lanchor, self.btn_lshift,
                    self.btn_lexport, self.btn_limport, self.btn_lset,
                    self.btn_lconfirm, self.btn_tscan, self.btn_tset,
                    self.btn_tconfirm, self.btn_texport, self.btn_timport):
            btn.setEnabled(has_doc and not running)
        self.btn_tllm.setEnabled(has_doc and not running and ready)
        self.doc_box.setEnabled(not running)
        self.btn_tllm.setToolTip(
            "对没有任何时间记录的页分批调模型提取（10 页一批）。"
            "某批 JSON 不合法会跳过该批并继续。"
            if ready else f"需要先配置 LLM：{_llm_gate_text(self._setup) if self._setup else '正在读取配置…'}")

    # ============================================================ 页码：读

    def _reload_labels(self) -> None:
        if self._doc_id is None:
            return
        self._labels = self.session.library.labels(self._doc_id)
        self._fill_label_table()

    @staticmethod
    def _fill_row(tbl: QTableWidget, i: int, cells: list[str],
                  archive_cols: frozenset[int]) -> None:
        """按**列角色**写一行：档案原文列走衬线，其余走等宽。

        标注页四张表都是同一个形状：``扫描页`` / ``原文`` / ``徽章`` ——
        只有中间那格是史料上印着的字（原书页码如「上卷 頁三」、时间如「民國二十年」），
        扫描页序是编目标识、年份是换算结果、来源与置信是徽章，都走等宽。
        同一张表里两种字体，读的人一眼就能分出「哪格是抄来的、哪格是算出来的」。

        行高也在这里设：这几张表**从不调 setRowHeight**，行高就一直是
        ``QTableView`` 的默认值 —— 那个值只认**视图自己的字体**（13px 界面字），
        根本不知道单元格里挂的是 15px 衬线，于是衬线一上来字就被裁一半。
        """
        tbl.setRowHeight(i, W.row_height_for(tbl, "body"))
        for j, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setFont(W.font_for("body" if j in archive_cols else "mono"))
            tbl.setItem(i, j, item)

    def _fill_label_table(self) -> None:
        rows = self._labels[:200]
        self.tbl_label.setRowCount(len(rows))
        for i, r in enumerate(rows):
            cells = [str(r["scan_page_no"]), str(r.get("book_page_label") or ""),
                     _src_badge(r.get("source")), _conf_badge(r.get("confidence"))]
            self._fill_row(self.tbl_label, i, cells, ARCHIVE_COLS_LABEL)
        n = len(self._labels)
        conf = sum(1 for r in self._labels if r.get("confidence") == "confirmed")
        self.lbl_lstat.setText(
            f"共 {n} 条（已确认 {conf}）" + ("· 表内只显示前 200 条" if n > 200 else ""))
        self._fit_table(self.tbl_label)
        self._fit_scroll(self.sc_label, self.tbl_label)

    def _reload_times(self) -> None:
        if self._doc_id is None:
            return
        self._times = self.session.library.times(self._doc_id)
        self._fill_time_table()

    def _fill_time_table(self) -> None:
        rows = self._times[:200]
        self.tbl_time.setRowCount(len(rows))
        for i, r in enumerate(rows):
            cells = [str(r["scan_page_no"]), str(r.get("year_int") or ""),
                     str(r.get("year_end_int") or ""),
                     str(r.get("time_label") or "")[:28],
                     f"{_src_badge(r.get('source'))} · {_conf_badge(r.get('confidence'))}"]
            self._fill_row(self.tbl_time, i, cells, ARCHIVE_COLS_TIME)
        n = len(self._times)
        conf = sum(1 for r in self._times if r.get("confidence") == "confirmed")
        self.lbl_tstat.setText(
            f"共 {n} 条（已确认 {conf}）" + ("· 表内只显示前 200 条" if n > 200 else ""))
        self._fit_table(self.tbl_time)
        self._fit_scroll(self.sc_time, self.tbl_time)

    # ============================================================ 页码：动作

    def _on_label_scan(self) -> None:
        """扫描候选 —— **后台线程**（要开 PDF 取文本层，可能慢）。"""
        if self._doc_id is None or self._task is not None:
            return
        doc_id = self._doc_id
        self._say("正在扫描页码候选…")
        self._start_busy("扫描页码候选")
        #: ⚠ 信号**只连 QObject 的绑定方法**：连裸 lambda 会被 Qt 当直连，
        #: 槽函数在**工作线程**里跑，于是从非 GUI 线程碰控件。
        #: 需要额外参数就先存到 ``self._pending_*``（M1 立下的规矩）。
        self._pending_doc = doc_id
        task = make_task(lambda: self.session.library.label_scan(doc_id))
        task.signals.done.connect(self._on_label_scan_done)
        task.signals.failed.connect(self._on_label_scan_failed)
        self._task = task
        self._refresh_actions()
        submit(task)

    def _on_label_scan_done(self, payload: object) -> None:
        self._task = None
        self._release_busy()
        doc_id = self._pending_doc
        if doc_id is None or doc_id != self._doc_id:
            return
        got = dict(payload or {})
        self._cands = list(got.get("candidates") or [])
        self._fill_cand_table()
        # 扫描结果也要刷新「已存标注」——pending 被覆盖了
        self._reload_labels()
        self._refresh_actions()
        tl, rx = got.get("textlayer", 0), got.get("regex", 0)
        kept = got.get("kept_confirmed", 0)
        n = len(self._cands)
        if n == 0:
            # ⚠ 空候选要分清三种原因，**不许一律报「扫描完成 0 条」**：
            # ① 没有 PDF（连文本层都读不到）② 有 PDF 但取不出文本层
            #（扫描图像 / 文件读不了 —— 业务层是**静默**吞掉异常的）
            # ③ 有文本层但没匹配到页码模式（这本就没印页码）。
            if not self.session.library.has_pdf(doc_id):
                why = "该文献没有 PDF 源文件，既取不到文本层、正文里也没匹配到页码"
            elif tl == 0:
                why = ("该文献有 PDF 但没能取出文本层（可能是扫描图像、"
                       "无文本层，或文件读不了），正文里也没匹配到页码")
            else:
                why = "读到了 PDF 文本层，但没匹配到页码模式"
            self._say(
                f"扫描完成：候选 0 条（文本层 {tl} 处、正则 {rx} 处）。{why}——"
                "这种情况请用锚点填充或 CSV。")
        else:
            self._say(
                f"扫描完成：候选 {n} 条（文本层 {tl}、正则 {rx}）；"
                f"已确认的 {kept} 页未改动。")

    def _on_label_scan_failed(self, message: str) -> None:
        self._fail("扫描页码候选失败", message)

    def _fill_cand_table(self) -> None:
        self.tbl_cand.setRowCount(len(self._cands))
        for i, c in enumerate(self._cands):
            cells = [str(c["scan_page_no"]), str(c.get("book_page_label") or ""),
                     _src_badge(c.get("source")), "确认"]
            self._fill_row(self.tbl_cand, i, cells, ARCHIVE_COLS_LABEL)
        self._fit_table(self.tbl_cand)
        self._fit_scroll(self.sc_cand, self.tbl_cand)

    def _on_cand_pick(self) -> None:
        r = self.tbl_cand.currentRow()
        if 0 <= r < len(self._cands):
            c = self._cands[r]
            self.sp_lpage.setValue(int(c["scan_page_no"]))
            self.ed_llabel.setText(str(c.get("book_page_label") or ""))

    def _on_label_pick(self) -> None:
        r = self.tbl_label.currentRow()
        if 0 <= r < len(self._labels):
            row = self._labels[r]
            self.sp_lpage.setValue(int(row["scan_page_no"]))
            self.ed_llabel.setText(str(row.get("book_page_label") or ""))
            self.ed_lvol.setText(str(row.get("volume") or ""))
            self.ed_lissue.setText(str(row.get("issue") or ""))

    def _on_label_confirm(self) -> None:
        if self._doc_id is None:
            return
        page = int(self.sp_lpage.value())
        text = self.ed_llabel.text().strip()
        got = self.session.library.label_confirm(self._doc_id, page, text or None)
        if got.get("confirmed") is False:
            self._say(got.get("reason") or "确认失败")
        else:
            self._say(
                f"第 {page} 页页码已确认：{got.get('book_page_label') or ''}")
        self._reload_labels()

    def _on_label_set(self) -> None:
        if self._doc_id is None:
            return
        page = int(self.sp_lpage.value())
        text = self.ed_llabel.text().strip()
        if not text:
            self._say("原书页码不能为空（要清除请用 CSV 或设成空值再导入）")
            return
        self.session.library.label_set(
            self._doc_id, page, text,
            volume=self.ed_lvol.text().strip() or None,
            issue=self.ed_lissue.text().strip() or None)
        self._say(f"第 {page} 页已录入：{text}")
        self._reload_labels()

    # ---- 锚点填充（二次确认） ----

    def _on_label_anchor_prompt(self) -> None:
        if self._doc_id is None:
            return

        def go(values: dict) -> None:
            scan = int(values["scan"])
            book = int(values["book"])
            offset = book - scan
            page_count = self._page_count(self._doc_id)
            warn = (f"⚠ 锚点填充会**覆盖该文献全部 {page_count} 页的标注**"
                    "（含手工标注与已确认的），这一点与「扫描」不同。\n"
                    f"偏移量 = {book} - {scan} = {offset}。")
            if offset < 0:
                warn += (f"\n按此偏移，扫描第 1–{min(page_count, -offset)} 页"
                         "会标成 front-扫描页号（正文前页）。")
            self._open_confirm(
                "锚点填充",
                warn,
                f"确认填充：扫描页 {scan} = 原书页 {book}",
                lambda: self._do_anchor(scan, book))

        self._open_two_numbers("锚点填充", "扫描页", "原书页码", go)

    def _do_anchor(self, scan: int, book: int) -> None:
        if self._doc_id is None:
            return
        # 抓变更前快照：锚点填充是**无条件覆盖**（连手工标注也覆盖），
        # 属于破坏性写，必须留逐页痕迹——业务层只回 filled/offset，
        # 前后对照只能在界面侧抓（与整体位移同一套路）。
        before = {int(r["scan_page_no"]): str(r.get("book_page_label") or "")
                  for r in self._labels}
        got = self.session.library.label_anchor(self._doc_id, scan, book)
        if got.get("filled", 0) == 0:
            self._say(got.get("reason") or "锚点填充：0 页")
        else:
            self._say(
                f"锚点填充完成：{got['filled']} 页，偏移 {got['offset']:+d}。")
        self._reload_labels()
        self._show_anchor_diff(before, got)

    def _show_anchor_diff(self, before: dict[int, str], got: dict) -> None:
        """锚点填充的逐页对照（新增 / 覆盖 / 未变的都分开说）。"""
        after = {int(r["scan_page_no"]): str(r.get("book_page_label") or "")
                 for r in self._labels}
        added = sorted(k for k in after if k not in before)
        changed = sorted(k for k in after if k in before and before[k] != after[k])
        same = sorted(k for k in after if k in before and before[k] == after[k])
        lines = [f"锚点填充：偏移 {got.get('offset', 0):+d}，"
                 f"共 {len(after)} 条（新增 {len(added)}、覆盖 {len(changed)}、"
                 f"未变 {len(same)}）", ""]
        if added:
            lines.append("新增：")
            lines += [f"  扫描页 {k}: {after[k]}" for k in added[:120]]
        if changed:
            lines.append("覆盖（原值 → 新值）：")
            lines += [f"  扫描页 {k}: {before[k] or '(空)'} → {after[k]}"
                      for k in changed[:120]]
        if same:
            lines.append(f"未变：{len(same)} 页（{same[0]}…{same[-1]}）")
        self.txt_diff.setPlainText("\n".join(lines))
        self.card_diff.setVisible(True)

    # ---- 整体位移（二次确认 + 变更前后对照） ----

    def _on_label_shift_prompt(self) -> None:
        if self._doc_id is None:
            return
        if not self._labels:
            self._say("该文献还没有任何页码标注，先扫描或锚点填充")
            return

        def go(values: dict) -> None:
            delta = int(values["delta"])
            n_num = sum(1 for r in self._labels
                        if str(r.get("book_page_label") or "").strip().isdigit())
            n_skip = len(self._labels) - n_num
            msg = (f"把所有**纯数字**页码 ±{delta}。\n"
                   f"当前 {len(self._labels)} 条标注：{n_num} 条纯数字会被位移，"
                   f"{n_skip} 条非数字会被跳过（列在下方对照里）。\n"
                   "位移后仍可用反向位移撤销，但**不记得原值时请先导出 CSV**。")
            self._open_confirm("整体位移", msg, f"确认位移 {delta:+d}",
                               lambda: self._do_shift(delta))

        self._open_one_number("整体位移", "位移量（可负）", go)

    def _do_shift(self, delta: int) -> None:
        if self._doc_id is None:
            return
        before = {int(r["scan_page_no"]): str(r.get("book_page_label") or "")
                  for r in self._labels}
        got = self.session.library.label_shift(self._doc_id, delta)
        self._reload_labels()
        after = {int(r["scan_page_no"]): str(r.get("book_page_label") or "")
                 for r in self._labels}
        # 变更前后对照：只列真变了的 + 被跳过的
        skipped = set(got.get("skipped") or [])
        lines = [f"位移 {delta:+d}：moved={got.get('moved', 0)}、"
                 f"skipped={len(skipped)}", ""]
        changed = 0
        for pno in sorted(set(before) | set(after)):
            b, a = before.get(pno, ""), after.get(pno, "")
            if b != a:
                lines.append(f"  扫描页 {pno}: {b} → {a}")
                changed += 1
        for pno in sorted(before):
            if before[pno] in skipped and before[pno] == after.get(pno, ""):
                lines.append(f"  扫描页 {pno}: {before[pno]} （非数字，已跳过）")
        if not changed and not skipped:
            lines.append("  没有任何标注发生变化。")
        if len(lines) > 200:
            lines = lines[:200] + [f"  … 还有 {changed - 198} 条"]
        self.txt_diff.setPlainText("\n".join(lines))
        self.card_diff.setVisible(True)
        tail = f"，跳过非数字 {len(skipped)} 条" if skipped else ""
        self._say(f"位移完成：改动 {got.get('moved', 0)} 条{tail}。")

    # ---- CSV 往返 ----

    def _on_label_export(self) -> None:
        if self._doc_id is None:
            return
        path = self.session.library.label_export_csv(self._doc_id)
        self._say(f"页码标注已导出：{path}")

    def _on_label_import(self) -> None:
        if self._doc_id is None:
            return
        path = self._pick_csv("导入页码标注 CSV")
        if not path:
            return
        try:
            got = self.session.library.label_import_csv(self._doc_id, path)
        except Exception as exc:                            # noqa: BLE001
            self._say(f"导入失败：{type(exc).__name__}: {exc}")
            return
        self._reload_labels()
        self._say(
            f"导入完成：{got.get('imported', 0)} 条（source=csv；空页码行已跳过）。")

    # ============================================================ 时间：动作

    def _on_time_scan(self) -> None:
        if self._doc_id is None:
            return
        doc_id = self._doc_id
        got = self.session.library.time_scan(doc_id)
        self._tcands = list(got.get("candidates") or [])
        self._fill_tcand_table()
        self._reload_times()
        self._say(
            f"时间扫描完成：候选 {len(self._tcands)} 条；"
            f"已确认的 {got.get('kept_confirmed', 0)} 页未改动。")

    def _fill_tcand_table(self) -> None:
        self.tbl_tcand.setRowCount(len(self._tcands))
        for i, c in enumerate(self._tcands):
            cells = [str(c["scan_page_no"]), str(c.get("year_int") or ""),
                     str(c.get("time_label") or "")[:28],
                     _src_badge(c.get("source")), "确认"]
            self._fill_row(self.tbl_tcand, i, cells, ARCHIVE_COLS_TIME)
        self._fit_table(self.tbl_tcand)
        self._fit_scroll(self.sc_tcand, self.tbl_tcand)

    def _on_tcand_pick(self) -> None:
        r = self.tbl_tcand.currentRow()
        if 0 <= r < len(self._tcands):
            c = self._tcands[r]
            self.sp_tpage.setValue(int(c["scan_page_no"]))
            y = c.get("year_int")
            if y is not None and YEAR_MIN <= int(y) <= YEAR_MAX:
                self.sp_tyear.setValue(int(y))
            self.ed_tlabel.setText(str(c.get("time_label") or ""))

    def _on_time_pick(self) -> None:
        r = self.tbl_time.currentRow()
        if 0 <= r < len(self._times):
            row = self._times[r]
            self.sp_tpage.setValue(int(row["scan_page_no"]))
            y = row.get("year_int")
            if y is not None and YEAR_MIN <= int(y) <= YEAR_MAX:
                self.sp_tyear.setValue(int(y))
            self.ed_tlabel.setText(str(row.get("time_label") or ""))

    def _validate_year(self) -> bool:
        """表单校验 —— 与业务层闸门**同一口径**（不另定边界）。"""
        y = int(self.sp_tyear.value())
        ok = YEAR_MIN <= y <= YEAR_MAX
        self.lbl_tyear_warn.setVisible(not ok)
        if not ok:
            self.lbl_tyear_warn.setText(
                f"年份 {y} 超出合理范围（{YEAR_MIN}–{YEAR_MAX}）")
        return ok

    def _on_time_set(self) -> None:
        if self._doc_id is None:
            return
        if not self._validate_year():
            self._say(
                f"年份超出 {YEAR_MIN}–{YEAR_MAX}，未写入"
                "（与 CLI 同一个闸门口径）。")
            return
        page = int(self.sp_tpage.value())
        year = int(self.sp_tyear.value())
        label = self.ed_tlabel.text().strip() or None
        got = self.session.library.time_set(self._doc_id, page, year, label=label)
        if got.get("set") is False:
            self._say(got.get("reason") or "写入被拒绝")
            return
        self._say(f"第 {page} 页时间已录入：{year}")
        self._reload_times()

    def _on_time_confirm(self) -> None:
        if self._doc_id is None:
            return
        page = int(self.sp_tpage.value())
        year = int(self.sp_tyear.value()) if self._validate_year() else None
        label = self.ed_tlabel.text().strip() or None
        got = self.session.library.time_confirm(self._doc_id, page, year, label)
        if got.get("confirmed") is False:
            self._say(got.get("reason") or "确认失败")
        else:
            self._say(f"第 {page} 页时间已确认。")
        self._reload_times()

    # ---- LLM 补漏（后台线程 + 跨异步持锁） ----

    def _on_time_llm(self) -> None:
        if self._doc_id is None or self._task is not None:
            return
        if not self._setup.get("ready"):
            self._say("LLM 前置不满足，请先去配置页。")
            return
        doc_id = self._doc_id
        self.txt_llm.setPlainText(
            "正在按无标注页分批调用模型（10 页/批）…\n"
            "某批输出不是合法 JSON 会重试一次，仍失败则跳过该批继续。")
        self.card_llm.setVisible(True)
        self._say("LLM 补漏运行中…")
        self._start_busy("LLM 补漏")
        box = self.session.library.new_llm_box()
        self._box = box
        self._pending_doc = doc_id
        task = make_task(
            lambda: self.session.library.time_llm_fill(doc_id, box.get()))
        task.signals.done.connect(self._on_time_llm_done)
        task.signals.failed.connect(self._on_time_llm_failed)
        self._task = task
        self._refresh_actions()
        submit(task)

    def _on_time_llm_done(self, payload: object) -> None:
        self._task = None
        self._release_busy()
        doc_id = self._pending_doc
        if doc_id is None or doc_id != self._doc_id:
            return
        got = dict(payload or {})
        filled = int(got.get("filled", 0))
        batches = int(got.get("batches", 0))
        skipped = int(got.get("skipped", 0))
        lines = [f"共 {batches} 批：填充 {filled} 页、跳过 {skipped} 页。"]
        if skipped:
            lines.append(
                "跳过的页多半是模型输出不是合法 JSON（重试一次后放弃该批）。"
                "可重跑——已有记录的页不会再被扫（已写入的为 pending，"
                "确认请在左侧「已存时间」里逐页确认）。")
        if batches == 0:
            lines.append("没有任何「无时间记录」的页，无需补漏。")
        self.txt_llm.setPlainText("\n".join(lines))
        self._reload_times()
        self._refresh_actions()
        self._say(
            f"LLM 补漏完成：{batches} 批，填充 {filled} 页，跳过 {skipped} 页。")

    def _on_time_llm_failed(self, message: str) -> None:
        self._fail("LLM 补漏失败", message)

    # ---- CSV ----

    def _on_time_export(self) -> None:
        if self._doc_id is None:
            return
        path = self.session.library.time_export_csv(self._doc_id)
        self._say(f"页面时间已导出：{path}")

    def _on_time_import(self) -> None:
        if self._doc_id is None:
            return
        path = self._pick_csv("导入页面时间 CSV")
        if not path:
            return
        try:
            got = self.session.library.time_import_csv(self._doc_id, path)
        except Exception as exc:                            # noqa: BLE001
            self._say(f"导入失败：{type(exc).__name__}: {exc}")
            return
        self._reload_times()
        self._say(
            f"导入完成：{got.get('imported', 0)} 条（source=csv；空年份行已跳过）。")

    # ============================================================ 对话框（内联，不用 prompt）

    def _open_two_numbers(self, title: str, lab1: str, lab2: str, go) -> None:
        self._open_modal_numbers(title, [(lab1, "scan", 1), (lab2, "book", 1)], go)

    def _open_one_number(self, title: str, lab1: str, go) -> None:
        self._open_modal_numbers(title, [(lab1, "delta", 0)], go)

    def _open_modal_numbers(self, title: str, specs: list[tuple[str, str, int]],
                            go) -> None:
        """一个带 N 个数字输入的小模态。

        **不用 ``window.prompt``**（无头下返回 None 会卡死）——M4-C 立下的规矩。
        也**不用 ``exec()``**：嵌套事件循环会让冒烟没法在它开着时点按钮。
        """
        from PySide6.QtWidgets import QDialog, QDialogButtonBox

        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setModal(True)
        vbox = QVBoxLayout(dlg)
        spins: dict[str, W.Spin] = {}
        for label, key, init in specs:
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            sp = W.Spin()
            sp.setRange(-99999, 99999)
            sp.setValue(init)
            sp.setFixedWidth(110)
            row.addWidget(sp)
            row.addStretch(1)
            vbox.addLayout(row)
            spins[key] = sp
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("下一步")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        vbox.addWidget(buttons)
        self._dlg_input = dlg
        self._dlg_spins = spins
        if dlg.exec() == QDialog.Accepted:
            go({k: sp.value() for k, sp in spins.items()})

    def _open_confirm(self, title: str, message: str, ok_text: str, go) -> None:
        """二次确认（整体位移 / 锚点填充）——**纯内联模态**。"""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox

        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setModal(True)
        vbox = QVBoxLayout(dlg)
        lab = QLabel(message)
        lab.setWordWrap(True)
        lab.setMinimumWidth(430)
        vbox.addWidget(lab)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(ok_text)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        # Cancel 默认 → 防止回车误触破坏性操作
        buttons.button(QDialogButtonBox.Cancel).setDefault(True)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        vbox.addWidget(buttons)
        self._dlg_confirm = dlg
        if dlg.exec() == QDialog.Accepted:
            go()

    def _pick_csv(self, caption: str) -> str:
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(
            self, caption, str(self.session.library.export_dir()), "CSV (*.csv)")
        return path or ""

    # ============================================================ 忙闸门（跨异步）

    def _start_busy(self, reason: str) -> None:
        """跨异步的独占操作 → 主线程 ``enter()``（同步 guard 一返回就放开，
        对跑几十秒的扫描等于没锁）。"""
        if not self._busy_held:
            self.busy_requested.emit(reason)
            self._busy_held = True

    def _release_busy(self) -> None:
        if self._busy_held:
            self.busy_released.emit()
            self._busy_held = False

    def _fail(self, prefix: str, message: str) -> None:
        self._task = None
        self._pending_doc = None
        self._release_busy()
        self._refresh_actions()
        self._say(f"{prefix}：{message}")


def _llm_gate_text(setup: dict) -> str:
    """LLM 前置不满足时的说明（与 M4-C ``_gate_text`` 同口径，但只讲补漏这一件事）。"""
    if setup.get("error"):
        return f"配置读不出来：{setup['error']}——LLM 补漏不可用。"
    return ("LLM 未配置（需要在「配置 · 模型与检索」填 api_key）："
            "「扫描时间候选」仍可用，LLM 补漏不可用。")
