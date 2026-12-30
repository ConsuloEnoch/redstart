"""AI 代检索面板：把研究问题拆成多轮检索词，首轮命中即停。

**它不是一个页面**。用户口径是「AI 检索与检索直接相关，应该与一般检索放在
一块」，所以它嵌在「全目 · 检索」子页里（``searchpage`` 用一个 Collapsible
装着，默认收起）。随之有两条与 M4-C 那版不同的接线：

1. 出口**不是切页**。原来它在一个独立的 AI 页上，「用这轮词去检索」得先切到
   检索页；现在它就在检索页里，``apply_query_requested`` 由 shell 落到
   ``SearchPage.apply_query``，同一页内灌词 + 真跑一次。
2. 它**沿用宿主的范围**（圈定 + 字段条件），通过 ``filter_supplier`` 取，
   由 shell 接上 ``page_search.current_filter``。只沿用一半的话，
   「代检索说命中 3 部、检索页只看到 2 部」而两边都看不出原因。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from ..core import aijob
from ..core.session import Session
from . import widgets as W
from .aicommon import (
    INK_2, Q_H, gate_text, lab, llm_error_hint, repolish, rich, scroller,
    term_chips,
)
from .workers import make_task, submit

#: 轮次时间线的高度。它现在是**检索页里的一块**，给它 `stretch=1` 会把
#: 结果表顶到屏幕外——所以封顶；同时**有轮次时必须给不小于它的最小高度**
#: （见 ``_render_timeline``：折叠块只按 sizeHint 要地方，只封顶不设底会塌成 2px）。
TIMELINE_H = 320


class RoundCard(QFrame):
    """一轮的卡片：序号 / 模式 / 理由 / 检索词 / FTS 表达式 / 动作。

    **就地更新而不是重建**：整段 timeline 重建会留下一串「已经 setParent(None)
    但还连着信号」的幽灵控件（M2 踩过），而且正在编辑的输入框会被清掉。
    """

    #: 采用（用 LLM 原词）并检索
    accept = Signal(int)
    #: 采用**用户改过的词**并检索（第二个参数是改后的词表）
    accept_edited = Signal(int, object)
    #: 用这轮词去检索（不动运行状态，纯跳转）
    apply_one = Signal(int)
    #: 退出代检索
    abort_run = Signal()

    def __init__(self, rec: aijob.RecallRound, max_rounds: int,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("RoundCard")
        self.no = rec.no
        self._editing = False
        #: 就地更新时要用；``_begin_edit`` / ``_cancel_edit`` 曾经把它写成
        #: ``rec.no``，于是「第 2/3 轮」在点过「改词」之后变成「第 2/2 轮」。
        self._max_rounds = max_rounds

        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.lbl_no = QLabel(str(rec.no))
        self.lbl_no.setProperty("role", "roundno")
        self.lbl_no.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        head.addWidget(self.lbl_no)
        self.lbl_round = W.one_line(W.muted(""))
        head.addWidget(self.lbl_round)
        self.lbl_mode = QLabel("")
        self.lbl_mode.setProperty("chip", "term")
        self.lbl_mode.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        head.addWidget(self.lbl_mode)
        self.lbl_edited = W.badge("用户改词", "warn")
        head.addWidget(self.lbl_edited)
        head.addWidget(W.spacer())
        self.lbl_hits = W.one_line(W.mono(""))
        head.addWidget(self.lbl_hits)
        self.lbl_state = W.one_line(W.muted(""))
        head.addWidget(self.lbl_state)
        box.addLayout(head)

        self.lbl_why = W.hint("")
        box.addWidget(self.lbl_why)

        self.chip_host = QWidget()
        self.chip_box = QVBoxLayout(self.chip_host)
        self.chip_box.setContentsMargins(0, 0, 0, 0)
        self.chip_box.setSpacing(0)
        box.addWidget(self.chip_host)

        self.details = W.Collapsible("FTS 表达式与检索词来源")
        inner = QVBoxLayout(self.details.panel)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(4)
        self.lbl_fts = QLabel("")
        self.lbl_fts.setProperty("role", "roundfts")
        self.lbl_fts.setWordWrap(True)
        self.lbl_fts.setTextInteractionFlags(Qt.TextSelectableByMouse)
        inner.addWidget(self.lbl_fts)
        inner.addWidget(rich(
            f"表达式由 textnorm.build_match 现算，共现窗口 near={aijob.NEAR_WINDOW}"
            "（与 aisearch 同值）——<b>屏幕上这行就是实际执行的检索</b>，"
            "不是另算的预览。"))
        box.addWidget(self.details)

        self.ops = QHBoxLayout()
        self.ops.setSpacing(6)
        self.btn_accept = QPushButton("采用并检索")
        self.btn_accept.setProperty("accent", True)
        self.btn_accept.clicked.connect(lambda: self.accept.emit(self.no))
        self.btn_edit = QPushButton("改词")
        self.btn_edit.setProperty("flat", True)
        self.btn_edit.clicked.connect(self._begin_edit)
        self.btn_abort = QPushButton("退出")
        self.btn_abort.setProperty("flat", True)
        self.btn_abort.clicked.connect(self.abort_run.emit)
        self.btn_apply = QPushButton("用这轮词去检索")
        self.btn_apply.setProperty("flat", True)
        self.btn_apply.clicked.connect(lambda: self.apply_one.emit(self.no))
        for b in (self.btn_accept, self.btn_edit, self.btn_abort, self.btn_apply):
            self.ops.addWidget(b)
        self.ops.addStretch(1)
        box.addLayout(self.ops)

        # 「改词」那一行：默认隐藏，展开时把上面那排按钮藏起来
        self.edit_host = QWidget()
        erow = QHBoxLayout(self.edit_host)
        erow.setContentsMargins(0, 0, 0, 0)
        erow.setSpacing(6)
        self.edit_input = QLineEdit()
        self.edit_input.setPlaceholderText("空格分隔，最多 6 个词")
        self.edit_input.returnPressed.connect(self._commit_edit)
        self.btn_use = QPushButton("用这些词")
        self.btn_use.setProperty("accent", True)
        self.btn_use.clicked.connect(self._commit_edit)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setProperty("flat", True)
        self.btn_cancel.clicked.connect(self._cancel_edit)
        erow.addWidget(self.edit_input, 1)
        erow.addWidget(self.btn_use)
        erow.addWidget(self.btn_cancel)
        self.edit_host.setVisible(False)
        box.addWidget(self.edit_host)

        self.update_from(rec, max_rounds)

    # ---------- 就地更新 ----------

    def update_from(self, rec: aijob.RecallRound, max_rounds: int) -> None:
        self.rec = rec
        self._max_rounds = max_rounds
        self.lbl_round.setText(f"第 {rec.no}/{max_rounds} 轮")
        self.lbl_mode.setText(aijob.MODE_LABEL.get(rec.mode, rec.mode))
        self.lbl_edited.setVisible(rec.edited)
        self.lbl_hits.setText(rec.hits_text())
        self.lbl_state.setText(rec.state_text(max_rounds))
        self.lbl_why.setText(rec.rationale or "（LLM 未给理由）")
        self.lbl_fts.setText(rec.fts_query)
        W.clear_layout(self.chip_box)
        self.chip_box.addWidget(term_chips(rec.terms))

        self.setProperty("state", rec.status)
        repolish(self)

        pending = rec.status == aijob.PENDING
        for b in (self.btn_accept, self.btn_edit, self.btn_abort, self.btn_apply):
            b.setVisible(False)
        if pending and not self._editing:
            self.btn_accept.setVisible(True)
            self.btn_edit.setVisible(True)
            self.btn_abort.setVisible(True)
            self.edit_host.setVisible(False)
        elif pending and self._editing:
            self.edit_host.setVisible(True)
            self.edit_input.setFocus()
        else:
            # 跑完的轮次：只留「用这轮词去检索」（命中与零命中都有用：
            # 零命中的词拿去检索页看一眼，往往能看出是词的问题还是库的问题）
            self.btn_apply.setVisible(bool(rec.terms))
            self.edit_host.setVisible(False)

    # ---------- 改词 ----------

    def _begin_edit(self) -> None:
        self._editing = True
        self.edit_input.setText(" ".join(self.rec.terms))
        self.update_from(self.rec, self._max_rounds)
        self.edit_input.setFocus()
        self.edit_input.selectAll()

    def _cancel_edit(self) -> None:
        self._editing = False
        self.update_from(self.rec, self._max_rounds)

    def _commit_edit(self) -> None:
        terms = aijob.parse_edited_terms(self.edit_input.text())
        if not terms:
            self.lbl_state.setText("改词不能为空")
            return
        self._editing = False
        self.accept_edited.emit(self.no, terms)


class RecallPanel(QWidget):
    """代检索：输入研究问题 → 多轮出词 → 每一轮可确认 / 改词 / 直接用。"""

    status_message = Signal(str)
    #: 把词交给**宿主检索页**真跑一次（``{"terms": [...], "mode": str, "near": int}``）。
    #: 由 shell 落到 ``SearchPage.apply_query``——页面之间不互相调用（M4-A 口径）。
    apply_query_requested = Signal(object)
    #: 「去配置页」
    goto_config = Signal()

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._loaded = False
        self._setup: dict = {}
        self._run: aijob.RecallRun | None = None
        self._box: aijob.LLMBox | None = None
        self._cards: dict[int, RoundCard] = {}
        self._pending_task = None
        self._running_round: aijob.RecallRound | None = None
        #: 宿主检索页「当前生效的字段条件」的取值方式，由 shell 接上。
        #: 代检索沿用同一个范围——否则「检索页里的圈定 + 字段条件」与
        #: 「代检索实际用的范围」会是两回事，而界面上看不出来。
        self.filter_supplier = lambda: None

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 2, 0, 0)
        box.setSpacing(8)

        # 前置条件卡（三种「不满足」共用一张，文案各自变）
        self.card_gate = W.Card()
        self.lbl_gate = W.label("", role="danger")
        self.lbl_gate.setWordWrap(True)
        self.card_gate.body.addWidget(self.lbl_gate)
        grow = QHBoxLayout()
        self.btn_gate_config = QPushButton("去配置页")
        self.btn_gate_config.setProperty("accent", True)
        self.btn_gate_config.clicked.connect(self.goto_config.emit)
        grow.addWidget(self.btn_gate_config)
        grow.addWidget(W.hint("AI 的模型与 key 都在「配置 · 模型与检索」里改。"))
        grow.addStretch(1)
        self.card_gate.body.addLayout(grow)
        self.card_gate.setVisible(False)
        box.addWidget(self.card_gate)

        card = W.Card()
        card.body.addWidget(lab("研究问题 / 主题"))
        self.raQ = QPlainTextEdit()
        self.raQ.setPlaceholderText("如：保路运动中的绅商角色（Ctrl+Enter 开始）")
        self.raQ.setFixedHeight(Q_H)
        card.body.addWidget(self.raQ)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_run = QPushButton("开始代检索")
        self.btn_run.setProperty("accent", True)
        self.btn_run.clicked.connect(self._on_run)
        row.addWidget(self.btn_run)
        self.chk_auto = QCheckBox("自动执行（--yes）")
        self.chk_auto.setToolTip(
            "开启后每轮自动采用 LLM 给的词，不再逐轮确认；"
            "关闭时每轮停下来让你确认 / 改词 / 退出")
        self.chk_auto.toggled.connect(self._on_auto_toggled)
        row.addWidget(self.chk_auto)
        self.btn_abort_all = QPushButton("退出代检索")
        self.btn_abort_all.setProperty("flat", True)
        self.btn_abort_all.clicked.connect(self._on_abort)
        self.btn_abort_all.setVisible(False)
        row.addWidget(self.btn_abort_all)
        row.addWidget(W.spacer())
        self.lbl_meta = W.one_line(W.mono(""))
        row.addWidget(self.lbl_meta)
        card.body.addLayout(row)
        card.body.addWidget(rich(
            f"near 模式的共现窗口固定取 <b>{aijob.NEAR_WINDOW}</b> 词——与 aisearch 同值，"
            "不跟随本页快捷检索的默认值（那里是 5），所以同一组词两处命中数会不同。"))
        box.addWidget(card)

        # 时间线：空态与列表共用一块区域
        self.timeline_stack = QStackedWidget()
        self.timeline_stack.setMaximumHeight(TIMELINE_H)
        empty = QWidget()
        ebox = QVBoxLayout(empty)
        ebox.setContentsMargins(0, 0, 0, 0)
        ebox.addStretch(1)
        et = W.empty_title("尚无轮次")
        et.setAlignment(Qt.AlignCenter)
        ebox.addWidget(et)
        self.lbl_empty = W.hint("")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        ebox.addWidget(self.lbl_empty)
        ebox.addStretch(1)
        self.timeline_stack.addWidget(empty)                         # 0

        self.rounds_host = QWidget()
        self.rounds_col = QVBoxLayout(self.rounds_host)
        self.rounds_col.setContentsMargins(0, 0, 8, 0)
        self.rounds_col.setSpacing(8)
        self.rounds_col.addStretch(1)
        self.timeline_stack.addWidget(scroller(self.rounds_host))    # 1
        box.addWidget(self.timeline_stack, 1)

        box.addWidget(W.rule())
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(lab("最终检索词"))
        self.final_terms_host = QWidget()
        self.final_terms_col = QVBoxLayout(self.final_terms_host)
        self.final_terms_col.setContentsMargins(0, 0, 0, 0)
        self.final_terms_col.setSpacing(0)
        foot.addWidget(self.final_terms_host, 1)
        self.lbl_final = W.one_line(W.muted("—"))
        foot.addWidget(self.lbl_final)
        self.btn_apply_all = QPushButton("用最终词去检索")
        self.btn_apply_all.setProperty("flat", True)
        self.btn_apply_all.clicked.connect(lambda: self._apply_terms(
            self._run.final_terms if self._run else [],
            self._run.final_mode if self._run else "or"))
        foot.addWidget(self.btn_apply_all)
        box.addLayout(foot)

        self.raQ.installEventFilter(self)
        self._render_timeline()

    # ================================================================ 生命周期

    def ensure_loaded(self, *, force: bool = False) -> None:
        """首次展开时才读配置（默认收起，不必在切到检索页时就查一次）。"""
        if self._loaded and not force:
            return
        self._loaded = True
        self._refresh_gate()

    def rebind(self, session: Session) -> None:
        """换库：换 Session、丢掉未跑完的运行（旧库的 doc_id 在别的库里是另一本书）。"""
        self.session = session
        self._loaded = False
        self._setup = {}
        self._run = None
        self._box = None
        self._running_round = None
        self._clear_timeline()
        self.raQ.clear()
        self.chk_auto.setChecked(False)

    # ================================================================ 前置条件

    def _refresh_gate(self) -> None:
        """三种「不满足」各自说清原因；满足时把卡片整块收掉。"""
        setup = self.session.library.ai_setup()
        self._setup = setup
        ready = bool(setup.get("ready"))
        self.card_gate.setVisible(not ready)
        if not ready:
            self.lbl_gate.setText(gate_text(setup))
        self._refresh_actions()
        self._refresh_meta()

    def _refresh_actions(self) -> None:
        """按钮可用性 = 「能不能真的跑起来」。跑不动就不给点（M4-B 口径）。"""
        running = self._run is not None and not self._run.finished
        self.btn_run.setEnabled(bool(self._setup.get("ready")) and not running)
        self.btn_abort_all.setVisible(running)
        self.chk_auto.setEnabled(not running)
        self.raQ.setReadOnly(running)

    def _refresh_meta(self) -> None:
        setup = self._setup or self.session.library.ai_setup()
        bits = [f"max_rounds={setup.get('max_rounds', '—')}（config.toml）",
                "命中数口径=命中文献数"]
        if self.session.scope:
            bits.append(f"已圈定 {len(self.session.scope)} 本")
        if callable(self.filter_supplier) and self.filter_supplier() is not None:
            bits.append("含字段条件")
        if setup.get("llm_model"):
            bits.append(f"LLM {setup['llm_model']}")
        self.lbl_meta.setText(" · ".join(bits))

    # ================================================================ 时间线

    def _render_timeline(self) -> None:
        has = bool(self._cards)
        self.timeline_stack.setCurrentIndex(1 if has else 0)
        # ⚠ 有轮次时**必须给最小高度**（M4-F 栽过）：这块面板从「AI 页的整页子页」
        # 搬进了检索子页里的折叠块，而折叠块只按 sizeHint 要地方 ——
        # ``QStackedWidget`` 的 sizeHint 来自当前子页，``scroller`` 的 sizeHint 很小，
        # 于是整条时间线被压成 **2px 高的一条滑条**：断言全绿（卡片对象、文本都对），
        # 只有出图里能看出轮次根本没显示。空态则不给高度，省下的地方还给结果表。
        self.timeline_stack.setMinimumHeight(TIMELINE_H if has else 0)
        if not has:
            auto = self.chk_auto.isChecked()
            self.lbl_empty.setText(
                "输入问题后点「开始代检索」。"
                + ("已开自动执行：每轮自动采用 LLM 给的词，首轮命中即停。"
                   if auto else
                   "每轮会停下来等你确认或改词；勾上「自动执行」可一路跑完。"))

    def _add_card(self, rec: aijob.RecallRound, max_rounds: int) -> RoundCard:
        card = RoundCard(rec, max_rounds)
        card.accept.connect(self._on_accept)
        card.accept_edited.connect(self._on_accept_edited)
        card.apply_one.connect(self._on_apply_one)
        card.abort_run.connect(self._on_abort)
        # 插在弹簧之前（rounds_col 末尾永远留着一个 stretch）
        self.rounds_col.insertWidget(self.rounds_col.count() - 1, card)
        self._cards[rec.no] = card
        self._render_timeline()
        return card

    def _clear_timeline(self) -> None:
        for card in list(self._cards.values()):
            card.setParent(None)
        self._cards.clear()
        self._run = None
        self._running_round = None
        self._clear_final()
        self._render_timeline()

    def _clear_final(self) -> None:
        W.clear_layout(self.final_terms_col)
        self.lbl_final.setText("—")
        self.btn_apply_all.setEnabled(False)

    def _on_auto_toggled(self, on: bool) -> None:
        self._render_timeline()
        self.status_message.emit(
            "已开启自动执行（对齐 aisearch 的 confirm=None）" if on
            else "已关闭自动执行：每轮都会等你确认或改词")

    # ================================================================ 出词

    def _on_run(self) -> None:
        question = self.raQ.toPlainText().strip()
        if not question:
            self.status_message.emit("先输入研究问题或主题")
            self.raQ.setFocus()
            return
        setup = self.session.library.ai_setup()
        self._setup = setup
        if not setup.get("ready"):
            self._refresh_gate()
            self.status_message.emit(setup.get("reason") or "需要先配置 LLM")
            return
        #: 一次运行共用一个 provider —— MockLLM 按序弹响应，每轮新建就会
        #: 每轮都从第一条重来（见 aijob.LLMBox）
        self._box = self.session.library.new_llm_box()
        self._clear_timeline()
        self._run = aijob.RecallRun(question=question,
                                    max_rounds=int(setup.get("max_rounds") or 3),
                                    auto=self.chk_auto.isChecked())
        self._refresh_actions()
        self._refresh_meta()
        self.status_message.emit(
            "正在让 LLM 出词…" if not self._run.auto
            else f"自动执行（对齐 confirm=None）：最多 {self._run.max_rounds} 轮，首轮命中即停")
        self._plan_round()

    def _plan_round(self) -> None:
        run = self._run
        if run is None:
            return
        if not run.can_plan_more:
            self._finish()
            return
        task = make_task(aijob.plan_round_task, self._box, run.question,
                         run.history())
        self._pending_task = task
        task.signals.done.connect(self._on_plan)
        task.signals.failed.connect(self._on_plan_failed)
        submit(task)

    def _on_plan(self, plan: object) -> None:
        run = self._run
        if run is None:
            return
        rec = run.open_round(plan)
        card = self._add_card(rec, run.max_rounds)
        if run.auto:
            rec.status = aijob.RUNNING
            card.update_from(rec, run.max_rounds)
            self._run_round(rec)
        else:
            self.status_message.emit(
                f"第 {rec.no} 轮方案已出：{' / '.join(rec.terms)}（等你确认或改词）")

    def _on_plan_failed(self, message: str) -> None:
        """出词失败：网络/认证类错误 → 转成「去哪儿修」而不是一句 traceback。

        挂一轮 ``failed`` 状态的卡片而不是只弹状态栏：这一轮的时间线位置是
        用户正在看的地方，把错误写在那儿才不会被下一条状态消息冲掉。
        """
        run = self._run
        if run is None:
            return
        hint = llm_error_hint(message)
        rec = aijob.RecallRound(no=run.next_no, terms=[], status=aijob.ABORTED,
                                rationale=hint)
        run.rounds.append(rec)
        card = self._add_card(rec, run.max_rounds)
        card.update_from(rec, run.max_rounds)
        run.aborted = True
        self._refresh_actions()
        self.status_message.emit(hint)

    # ================================================================ 执行

    def _run_round(self, rec: aijob.RecallRound) -> None:
        self._running_round = rec
        filt = self.filter_supplier() if callable(self.filter_supplier) else None
        task = make_task(aijob.search_round_task, self.session.library, rec,
                         doc_ids=list(self.session.scope) or None, fields=filt)
        self._pending_task = task
        task.signals.done.connect(self._on_round_done)
        task.signals.failed.connect(self._on_round_failed)
        submit(task)

    def _on_round_done(self, payload: object) -> None:
        run = self._run
        rec = self._running_round
        if run is None or rec is None:
            return
        data = dict(payload or {})                      # type: ignore[arg-type]
        rec.hits = int(data.get("total") or 0)
        task = self._pending_task
        rec.elapsed_ms = task.elapsed_ms if task else None
        rec.status = aijob.HIT if rec.hits > 0 else aijob.MISS
        card = self._cards.get(rec.no)
        if card is not None:
            card.update_from(rec, run.max_rounds)
        if rec.status == aijob.HIT:
            self._finish()
            return
        self.status_message.emit(
            f"第 {rec.no} 轮零命中（{' / '.join(rec.terms)}），换词重试…")
        self._plan_round()

    def _on_round_failed(self, message: str) -> None:
        rec = self._running_round
        run = self._run
        if rec is None or run is None:
            return
        rec.status = aijob.ABORTED
        rec.rationale = f"检索失败：{message}"
        card = self._cards.get(rec.no)
        if card is not None:
            card.update_from(rec, run.max_rounds)
        run.aborted = True
        self._refresh_actions()
        self.status_message.emit(f"检索失败：{message}")

    # ================================================================ 用户的三个动作

    def _on_accept(self, no: int) -> None:
        rec = self._round(no)
        if rec is None or rec.status != aijob.PENDING:
            return
        rec.status = aijob.RUNNING
        card = self._cards.get(no)
        if card is not None:
            card.update_from(rec, self._run.max_rounds)   # type: ignore[union-attr]
        self._run_round(rec)

    def _on_accept_edited(self, no: int, terms: object) -> None:
        """用户改词后采用 —— **改过的词要留痕，且 FTS 表达式必须跟着重算**。

        不重算的后果：卡片上印着旧表达式，而执行用的是新词，两边不一致，
        且都「看着正常」。所以这里用 ``aijob.fts_query`` 重算一次
        ——它和 ``KeywordPlan.fts_query`` 是同一个函数、同一组参数。
        """
        rec = self._round(no)
        if rec is None:
            return
        rec.terms = [str(t) for t in terms]              # type: ignore[union-attr]
        rec.fts_query = aijob.fts_query(rec.terms, rec.mode)
        rec.edited = True
        rec.status = aijob.RUNNING
        card = self._cards.get(no)
        if card is not None:
            card.update_from(rec, self._run.max_rounds)   # type: ignore[union-attr]
        self.status_message.emit(f"已改用你的词：{' / '.join(rec.terms)}")
        self._run_round(rec)

    def _on_apply_one(self, no: int) -> None:
        rec = self._round(no)
        if rec is None:
            return
        self._apply_terms(rec.terms, rec.mode)

    def _on_abort(self) -> None:
        run = self._run
        if run is None:
            return
        run.aborted = True
        for rec in run.rounds:
            if rec.status == aijob.PENDING:
                rec.status = aijob.ABORTED
                card = self._cards.get(rec.no)
                if card is not None:
                    card.update_from(rec, run.max_rounds)
        # 已经在飞的检索拦不住（也一样写进界面语义），但**不会再出下一轮词**
        self._finish()

    def _round(self, no: int) -> aijob.RecallRound | None:
        run = self._run
        if run is None:
            return None
        for rec in run.rounds:
            if rec.no == no:
                return rec
        return None

    def _finish(self) -> None:
        run = self._run
        if run is None:
            return
        run.finish()
        W.clear_layout(self.final_terms_col)
        if run.final_terms:
            self.final_terms_col.addWidget(term_chips(run.final_terms))
            self.lbl_final.setText(
                f"第 {run.hit_round.no} 轮 · {aijob.MODE_LABEL.get(run.final_mode, run.final_mode)}"
                f" · 命中 {run.final_hits} 部")                    # type: ignore[union-attr]
        else:
            self.lbl_final.setText("（无命中词）")
        self.btn_apply_all.setEnabled(bool(run.final_terms))
        self._refresh_actions()
        self.status_message.emit(run.summary())

    def _apply_terms(self, terms: list[str], mode: str) -> None:
        if not terms:
            self.status_message.emit("没有可用的检索词")
            return
        self.apply_query_requested.emit(
            {"terms": list(terms), "mode": mode, "near": aijob.NEAR_WINDOW})

    # ---------- 键盘 ----------

    def eventFilter(self, obj, event):                  # noqa: N802 —— Qt 命名
        """Ctrl+Enter 提交（多行输入框里回车是换行，所以另给一个组合键）。"""
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.KeyPress:
            key = event.key()
            mods = event.modifiers()
            if (key in (Qt.Key_Return, Qt.Key_Enter)
                    and (mods & Qt.ControlModifier) and obj is self.raQ):
                self._on_run()
                return True
        return super().eventFilter(obj, event)
