"""AI 问答页（顶级页）：先向量召回（page_vectors），再把命中页交给 LLM 作答。

IA 变了（用户口径）：原来是「一个 AI 页 + 两个子页（代检索 / 问答）」，
现在是——

* **代检索**搬进「全目 · 检索」子页（``ui/recallpanel.py``），因为它与一般检索
  共用同一套范围与同一个出口；
* **问答**留在顶级导航，它不依附检索（只要圈定一个范围就能问）。

三处**故意**不照抄原型（M4-C 立下的，这一版继续成立）：

1. **真的调 LLM**。原型的轮次方案是预置脚本（浏览器里没法调），这里走
   ``rag.ask``——答案是模型给的。随之多出三种原型没有的状态：网络失败、
   超时、key 没配。它们各自有明确的界面表达，不共用一句「出错了」。
2. **召回口径由业务层现算**（``rag.ask`` 返回的 ``sources``），不是页面上
   另算一遍——否则屏幕上印的出处与真正喂给模型的那批可能不是同一批。
3. **零向量时降级为 FTS**（``browse.py::_answer`` 的真实语义），而不是像原型
   那样「覆盖率 <50% 直接拦下」——那条是原型自创的规则，照抄会**凭空丢功能**。

还有两条 M4-B 立下的规矩在这里继续成立：

* **前置条件必须看得见**：范围没圈定、key 没配、配置读不出来，三种「不满足」
  各自有卡片说明原因并给出下一步（去圈定 / 去配置页），不是静默失败的按钮；
* **渲染不出来就不许操作**：这三种状态下「提问」直接禁用。
"""
from __future__ import annotations

import html
import re

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit,
    QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from ..core import aijob, configio
from ..core.session import Session
from . import widgets as W
from .aicommon import (
    INK_2, Q_H, WARN, ZHU, gate_text, lab, llm_error_hint, repolish,
    short_title,
)
from .workers import make_task, submit

#: 回答区最小高度（15px 衬线正文比原 13px 高，200 → 220）
ANSWER_H = 220
#: 出处清单宽度
SIDE_W = 380
#: 出处清单的单条行高。
#:
#: **它必须跟着出处清单的字号走**：清单是「两行一条」（主行认页认书 + 次行引注串），
#: 行高写小了 Qt 会把第二行直接裁掉 —— 而断言只读 ``item.text()`` 时**依然全绿**
#: （文本两行都在，只是画不出来）。冒烟的 M26b 就是钉这件事的：
#: ``visualItemRect(item0).height() >= 2 * fontMetrics().height()``。
#:
#: 出处清单在 M5-A 从无衬线 13px 换成**衬线 15px**（引注属于档案文本），
#: 字高从 ≈19 涨到 ≈22，于是 2×22 + 8 = 52。**改字号就要回来改这里。**
SRC_ROW_H = 52
#: 出处清单左右各让出的像素（delegate 内边距 + 竖直滚动条）
SRC_PAD = 24


class AskPage(QWidget):
    """AI 问答：圈定范围 → 提问 → 答案 + 出处。"""

    status_message = Signal(str)
    #: 出处跳转（→ 阅览面板）
    open_doc = Signal(int, object)
    #: 把词灌回检索页并真跑一次（``{"terms": [...], "mode": str, "near": int}``）。
    #: **由 shell 落地**：页面之间不互相调用，跟 M4-A 的导出对话框同一个道理。
    apply_query_requested = Signal(object)
    #: 「去圈定」→ 切到全目页（圈定的唯一入口在那里）
    scope_request = Signal()
    #: 「去配置页」
    goto_config = Signal()

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._loaded = False
        self._setup: dict = {}
        self._ask_task = None
        self._sources: list[dict] = []
        #: 零向量降级时 LLM 给的词（``(terms, mode)``），供「用这些词去检索」
        self._degrade: tuple[list[str], str] | None = None

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(W.h1("AI 问答"))
        head.addWidget(W.spacer())
        self.lbl_llm = W.badge("—", "soft")
        head.addWidget(self.lbl_llm)
        box.addLayout(head)

        box.addWidget(W.hint(
            "先向量召回（page_vectors）再把命中页交给 LLM 作答；"
            "范围由「全目」页的圈定决定，模型与 key 从 <库>/config.toml 读。"))

        # 前置条件卡（三种「不满足」共用一张，文案与按钮各自变）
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

        # ---- 问题卡 ----
        card = W.Card()
        card.body.addWidget(lab("提一个问题"))
        self.askQ = QPlainTextEdit()
        self.askQ.setPlaceholderText(
            "如：张澜在 1949 年前后对土地问题持什么态度？（Ctrl+Enter 提问）")
        self.askQ.setFixedHeight(Q_H)
        card.body.addWidget(self.askQ)

        srow = QHBoxLayout()
        srow.setSpacing(8)
        srow.addWidget(lab("检索范围（必填）"))
        self.lbl_scope = W.hint("")
        srow.addWidget(self.lbl_scope, 1)
        self.btn_scope = QPushButton("去圈定")
        self.btn_scope.setProperty("flat", True)
        self.btn_scope.clicked.connect(self.scope_request.emit)
        srow.addWidget(self.btn_scope)
        card.body.addLayout(srow)

        arow = QHBoxLayout()
        arow.setSpacing(8)
        self.btn_ask = QPushButton("提问")
        self.btn_ask.setProperty("accent", True)
        self.btn_ask.clicked.connect(self._on_ask)
        arow.addWidget(self.btn_ask)
        arow.addWidget(W.spacer())
        self.lbl_cov = W.one_line(W.mono(""))
        arow.addWidget(self.lbl_cov)
        card.body.addLayout(arow)
        card.body.addWidget(W.hint(
            "问答的 prompt 边界是「只依据召回片段作答、可归纳但不得引入片段外信息」"
            "（src/rag.py 的原文口径），零向量时自动降级为 FTS 检索。"))
        box.addWidget(card)

        # ---- 答案 + 出处 ----
        body = QHBoxLayout()
        body.setSpacing(8)
        # 用 **QTextBrowser** 而不是 QTextEdit：回答里的 [n] 要做成可点锚，
        # 而 ``anchorClicked`` 只有 QTextBrowser 有。``setOpenLinks(False)``
        # 关掉它的自动跳转，否则点一下会试图把 ``src:1`` 当 URL 打开。
        self.answer = QTextBrowser()
        self.answer.setObjectName("Answer")
        self.answer.setProperty("role", "answer")
        self.answer.setReadOnly(True)
        self.answer.setOpenLinks(False)
        self.answer.setMinimumHeight(ANSWER_H)
        self.answer.anchorClicked.connect(self._on_anchor)
        body.addWidget(self.answer, 1)

        side = QVBoxLayout()
        side.setSpacing(4)
        side.addWidget(lab("出处清单"))
        self.sources = QListWidget()
        self.sources.setObjectName("SourceList")
        self.sources.setProperty("role", "sources")
        self.sources.setFixedWidth(SIDE_W)
        # 每条自己断行（主行 + 引注行），**不让它自动换行**：一整串引注自动
        # 折行会折成 4 行、断字处还带出孤立标点，8 条挤在一起就成了一团。
        # 两行的字数由 _fill_sources 按像素宽度预先省略，所以关掉换行不会裁字。
        self.sources.setWordWrap(False)
        self.sources.itemDoubleClicked.connect(self._on_source_activated)
        side.addWidget(self.sources, 1)
        body.addLayout(side)
        box.addLayout(body, 1)

        box.addWidget(W.rule())
        frow = QHBoxLayout()
        frow.setSpacing(8)
        self.lbl_models = W.one_line(W.mono(""))
        frow.addWidget(self.lbl_models, 1)
        # 零向量降级时给的「下一步」按钮（只在降级结果上出现）
        self.btn_degrade = QPushButton("用这些词去检索")
        self.btn_degrade.setProperty("flat", True)
        self.btn_degrade.clicked.connect(self._on_degrade)
        self.btn_degrade.setVisible(False)
        frow.addWidget(self.btn_degrade)
        self.lbl_budget = W.one_line(W.label("", role="danger"))
        frow.addWidget(self.lbl_budget)
        self.btn_budget_fix = QPushButton("去配置页")
        self.btn_budget_fix.setProperty("flat", True)
        self.btn_budget_fix.clicked.connect(self.goto_config.emit)
        self.btn_budget_fix.setVisible(False)
        frow.addWidget(self.btn_budget_fix)
        box.addLayout(frow)

        self.askQ.installEventFilter(self)
        self._clear_answer()

    # ================================================================ 生命周期

    def ensure_loaded(self, *, force: bool = False) -> None:
        if self._loaded and not force:
            return
        self._loaded = True
        self._refresh_gate()
        self._refresh_ask_bar()

    def rebind(self, session: Session) -> None:
        """换库：换 Session、清掉上一次的答案。

        **不保留旧答案**：答案里印着上一个库的引注与页码，留着就是错的信息。
        """
        self.session = session
        self._loaded = False
        self._setup = {}
        self._degrade = None
        self._clear_answer()
        self.askQ.clear()

    # ================================================================ 前置条件

    def _refresh_gate(self) -> None:
        """三种「不满足」各自说清原因；满足时只在右上角留一个模型徽章。"""
        setup = self.session.library.ai_setup()
        self._setup = setup
        ready = bool(setup.get("ready"))
        self.card_gate.setVisible(not ready)
        if not ready:
            self.lbl_gate.setText(gate_text(setup))
        if setup.get("error"):
            self.lbl_llm.setText("配置读不出来")
            self.lbl_llm.setProperty("badge", "warn")
        elif ready:
            src = {"env": f"环境变量 {configio.ENV_API_KEY}", "file": "config.toml",
                   "none": "未配置"}.get(str(setup.get("key_source")), "—")
            self.lbl_llm.setText(f"LLM {setup.get('llm_model') or '—'}（key：{src}）")
            self.lbl_llm.setProperty("badge", "soft")
        else:
            self.lbl_llm.setText("LLM 未配置")
            self.lbl_llm.setProperty("badge", "warn")
        repolish(self.lbl_llm)
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        """按钮可用性 = 「能不能真的跑起来」。跑不动就不给点（M4-B 口径）。"""
        self.btn_ask.setEnabled(bool(self._setup.get("ready"))
                                and bool(self.session.scope))

    # ================================================================ 问答

    def _refresh_ask_bar(self) -> None:
        lib = self.session.library
        scope = self.session.scope
        if scope:
            names = [self.session.scope_titles.get(i, f"#{i}") for i in scope[:4]]
            more = f" 等 {len(scope)} 部" if len(scope) > 4 else ""
            self.lbl_scope.setText(f"已圈定 {len(scope)} 部：{'、'.join(names)}{more}")
        else:
            self.lbl_scope.setText("未圈定 —— " + aijob.scope_gate([]))

        stats = lib.vector_stats()
        ratio = aijob.vector_ratio(stats)
        if ratio is None:
            self.lbl_cov.setText("向量覆盖 —")
        else:
            self.lbl_cov.setText(
                f"向量覆盖 {ratio:.1%} · {stats.get('vectorized_pages')}"
                f"/{stats.get('done_pages')} 页")
        self._refresh_models()
        self.btn_ask.setEnabled(bool(self._setup.get("ready")) and bool(scope))

    def _refresh_models(self) -> None:
        """底部元信息回显**真实配置值** ——改了 config.toml 这行就得跟着变。

        三样（嵌入模型 / LLM / top_k）正是 ``rag.ask`` 返回值里透出的那三项，
        学术可追溯性靠它们。
        """
        setup = self._setup or self.session.library.ai_setup()
        budget = configio.ctx_budget(setup.get("top_k"), setup.get("max_chars"))
        self.lbl_models.setText(
            f"嵌入模型 {setup.get('embed_model') or '—'} · LLM "
            f"{setup.get('llm_model') or '—'} · top_k={budget['top_k']} · "
            f"max_chars_per_page={budget['max_chars']}")
        warn = aijob.budget_warning(budget)
        self.lbl_budget.setText(warn)
        self.btn_budget_fix.setVisible(bool(warn))

    def _on_ask(self) -> None:
        question = self.askQ.toPlainText().strip()
        if not question:
            self.status_message.emit("请输入问题")
            self.askQ.setFocus()
            return
        gate = aijob.scope_gate(self.session.scope)
        if gate:
            self._show_answer_empty("未圈定范围", gate)
            self.status_message.emit(gate)
            return
        setup = self.session.library.ai_setup()
        self._setup = setup
        if not setup.get("ready"):
            self._refresh_gate()
            self.status_message.emit(setup.get("reason") or "需要先配置 LLM")
            return
        self.btn_ask.setEnabled(False)
        self.status_message.emit("召回中…")
        box = self.session.library.new_llm_box()
        task = make_task(aijob.run_ask, self.session.library, box, question,
                         doc_ids=list(self.session.scope))
        self._ask_task = task
        task.signals.done.connect(self._on_ask_done)
        task.signals.failed.connect(self._on_ask_failed)
        submit(task)

    def _on_ask_done(self, payload: object) -> None:
        res = dict(payload or {})                       # type: ignore[arg-type]
        self._refresh_ask_bar()
        self._sources = list(res.get("sources") or [])
        self._fill_sources(self._sources)
        if res.get("mode") == "fts":
            plan = dict(res.get("plan") or {})
            self._show_answer_text(_fts_degrade_html(plan))
            self._degrade = (list(plan.get("terms") or []),
                             str(plan.get("mode") or "or"))
            self.btn_degrade.setVisible(bool(self._degrade[0]))
            self.status_message.emit(
                "向量未覆盖，已降级为 FTS 检索；sk embed 可启用语义问答")
            return
        self._degrade = None
        self.btn_degrade.setVisible(False)
        answer = str(res.get("answer") or "")
        self._show_answer_text(self._answer_html(answer, len(self._sources)))
        n = len(self._sources)
        if n:
            self.status_message.emit(f"已回答 · 召回 {n} 段史料（见右栏出处）")
        else:
            self.status_message.emit("语义检索无命中页（未调用 LLM 作答）")

    def _on_ask_failed(self, message: str) -> None:
        self._refresh_ask_bar()
        hint = llm_error_hint(message)
        self._show_answer_empty("问答失败", hint)
        self.status_message.emit(hint)

    # ---- 答案渲染 ----

    def _show_answer_empty(self, title: str, note: str) -> None:
        self._sources = []
        self.sources.clear()
        self.answer.setHtml(
            f'<p style="color:{INK_2};"><b>{html.escape(title)}</b></p>'
            f'<p style="color:{INK_2};">{html.escape(note)}</p>')

    def _show_answer_text(self, html_text: str) -> None:
        self.answer.setHtml(html_text)

    def _on_degrade(self) -> None:
        """降级结果上的「用这些词去检索」——把 LLM 出的词交给检索页真跑。"""
        if self._degrade and self._degrade[0]:
            self._apply_terms(self._degrade[0], self._degrade[1])

    def _clear_answer(self) -> None:
        self._show_answer_empty("尚无问答",
                               "RAG 先向量召回（page_vectors）再把命中页交给 LLM 作答；"
                               "回答里的 [n] 与右侧出处一一对应。")
        self._degrade = None
        self.btn_degrade.setVisible(False)

    def _answer_html(self, answer: str, n_sources: int) -> str:
        """正文 + 把 ``[n]`` 变成可点的锚（点了高亮右栏对应出处）。

        **只把真的存在的编号变成链接**：回答里出现 ``[7]`` 而只有 3 条出处时，
        链接到一个不存在的东西比不链接更糟（用户会以为出处丢了）。

        这里的颜色只能写内联：``QTextBrowser`` 里的 ``<a>`` 与 ``<p>`` 不走 QSS，
        但色值仍从 ``theme.PALETTE`` 取 —— 改主题时不能有第二个来源。
        """
        zhu, ink_2 = ZHU, INK_2
        body = html.escape(answer or "（LLM 返回空回答）")
        if n_sources:
            def repl(m: re.Match) -> str:
                idx = int(m.group(1))
                if 1 <= idx <= n_sources:
                    return (f'<a href="src:{idx}" style="color:{zhu};'
                            f'text-decoration:none;">[{idx}]</a>')
                return m.group(0)
            body = re.sub(r"\[(\d{1,2})\]", repl, body)

        parts = [f'<div style="white-space:pre-wrap;">{body}</div>']
        if n_sources:
            parts.append(
                f'<p style="color:{ink_2};font-size:12px;margin-top:10px;">'
                f'出自 {n_sources} 段召回史料，编号见右栏。'
                f'回答由模型生成，<b>以原文为准</b>。</p>')
        else:
            parts.append(
                f'<p style="color:{ink_2};font-size:12px;margin-top:10px;">'
                '无召回片段，未列出出处。</p>')
        return "".join(parts)

    def _on_anchor(self, url) -> None:
        s = url.toString()
        if not s.startswith("src:"):
            return
        try:
            idx = int(s[4:])
        except ValueError:
            return
        if 1 <= idx <= self.sources.count():
            self.sources.setCurrentRow(idx - 1)
            self.sources.scrollToItem(self.sources.item(idx - 1))

    def _fill_sources(self, sources: list[dict]) -> None:
        """出处清单，**两行一条**：主行认页认书，次行可复制的真引注串。

        主行 ``[n] 第 X 页 · 《短题名》`` —— **页码放最前**。放尾部会被省略
        啃掉（库里题名带责任者括注，一条能占满整行），页码就会时有时无；
        放最前则永远在，而题名被省成 ``《张澜文集…`` 也还认得出。
        次行是 ``cite.py`` 的原样输出，用**中间省略**：引注是「作者．题名．出版项．
        页码引用」的复合串，题名一项主行已经有了、省略掉最不亏；头（作者）与
        尾（``扫描页序，未标注页序页码`` 这类页码口径说明）都比中间有用——
        后者尤其要紧：它说明「第 440 页」是扫描序，不是书上印的页码。
        被掐掉的出版地/出版者/年份在 tooltip 里是完整的。
        两行都按像素预省略——单条行高固定（``SRC_ROW_H``），关掉自动换行之后
        Qt 不会再帮我们省略，算不准就直接裁掉尾巴。
        """
        self.sources.clear()
        fm = self.sources.fontMetrics()
        avail = max(80, SIDE_W - SRC_PAD)
        for s in sources:
            title = s.get("title") or "（无题名）"
            page = s.get("page_no")
            cite = re.sub(r"\s+", " ", str(s.get("citation") or ""))
            frag = re.sub(r"\s+", " ", str(s.get("_frag") or ""))
            head = f"[{s.get('seq')}] "
            if page:
                head += f"第 {page} 页 · "
            head += f"《{short_title(title)}》"
            text = fm.elidedText(head, Qt.ElideRight, avail)
            if cite:
                text += "\n" + fm.elidedText(cite, Qt.ElideMiddle, avail)
            it = QListWidgetItem(text)
            it.setSizeHint(QSize(0, SRC_ROW_H))
            tip = f"《{title}》 第 {page or '—'} 页　相似度 {float(s.get('score') or 0):.4f}"
            if cite:
                tip += f"\n引注：{cite}"
            if frag:
                tip += f"\n{frag}"
            it.setToolTip(tip)
            it.setData(Qt.UserRole, (int(s.get("doc_id") or 0),
                                     int(s.get("page_no") or 0)))
            self.sources.addItem(it)

    def _on_source_activated(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if data:
            self.open_doc.emit(int(data[0]), int(data[1]))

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
                    and (mods & Qt.ControlModifier) and obj is self.askQ):
                self._on_ask()
                return True
        return super().eventFilter(obj, event)


# ---------------------------------------------------------------- 模块助手


def _fts_degrade_html(plan: dict) -> str:
    """零向量降级的展示：说明 + LLM 出的词（**可直接拿去检索**）。"""
    terms = "、".join(str(t) for t in (plan.get("terms") or []))
    return (
        f'<p style="color:{WARN};"><b>向量未覆盖，已降级为 FTS 检索</b></p>'
        f'<p style="color:{INK_2};">库里还没有本模型的页级向量，语义召回无从做起'
        '（sk embed 可启用语义问答）。按 CLI 同口径，这里改用 LLM 出词 + '
        '圈内全文检索。</p>'
        f'<p>LLM 关键词：<code>{html.escape(terms)}</code>'
        f'　模式：<code>{html.escape(str(plan.get("mode") or ""))}</code></p>'
        f'<p style="color:{INK_2};">{html.escape(str(plan.get("rationale") or ""))}</p>'
        f'<p style="color:{INK_2};">FTS 表达式：'
        f'<code>{html.escape(str(plan.get("fts_query") or ""))}</code></p>')
