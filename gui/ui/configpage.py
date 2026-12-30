"""配置页（M4-B）：模型与检索 / 引用格式。

IA 从 Web 原型 v2 的配置页继承，但**只留两个子页**：原型有四个（LLM 与嵌入 /
引用格式 / 备份与迁移 / 库信息），后两个在 M3 已经落进「库信息」页了
（备份与恢复 + 库体检），再摆一份就是两份实现、两处口径。

三条与原型不同的硬约束：

1. **真的写文件**。原型把配置存进 localStorage，这里写的是
   ``<库>/config.toml``——一个会被整目录拷贝 / 网盘同步带走的文件。
   所以「api_key 明文存放」这件事必须写在界面上，而密码框默认回显成圆点
   （**存的是真值不是掩码占位**，否则「不改也要能原样保存」就做不到）；
   顺带的好处是出图时不会把 key 印在评审图上。
2. **配置读不出来时不许存**。``load_config`` 在 CLI 里抛 ``SystemExit``
   （配置错误第一时间暴露），界面若照抄就是「点一下整个窗口没了」。
   这里转成页内错误卡；而且一旦处于「读不出来」的状态，**保存按钮直接禁用**
   ——否则点一下就是拿一份空配置把用户的文件覆盖掉。
3. **只改它认识的键**。表单走 ``configio.FIELDS`` 白名单，``[bookmeta]``
   与用户手写的节原样写回（保证在 ``gui/core/configio.py``，有断言钉着）。

**不进库忙闸门**：配置写的是 config.toml，与库的排他操作（导入 / 备份 / 恢复）
没有交集——备份快照压根不打包这个文件。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QStackedWidget,
    QVBoxLayout, QWidget,
)

from src.config import LLM_PRESETS

from ..core import configio
from ..core.session import Session
from . import widgets as W

#: 子页（key 稳定，文案可改）
SUBPAGES: tuple[tuple[str, str], ...] = (
    ("model", "模型与检索"),
    ("cite", "引用格式"),
)

#: 标签列宽
LABEL_W = 116
#: 输入列宽。**必须给上限**：不给的话文本框会横穿整张卡片，而固定宽的
#: SpinBox 又只能贴在右边 —— 同一页上两种右边界，看着就像没对齐（出图看出来的）。
TEXT_W = 460
SPIN_W = 120
PROVIDER_W = 200
#: 模板编辑器高度（仍按界面的等宽 13px 算，编辑器本身不是档案文本）
EDIT_H = 96
#: 预览框高度。预览里渲染的是**引注串**（档案文本），M5-A 起用衬线 15px，
#: 比原来高，所以高度跟着抬一档：84 → 100。
PREVIEW_H = 100
#: 字段 chips 每行几个
CHIP_COLS = 4
#: 样例文献下拉最多列几部（配置页不该为了一部样例把整库读进来）
DOC_LIMIT = 200

#: 这些字段的说明摆在控件下面，其余走 tooltip。
#: 挑的标准是**填错会静默出事**：key 明文存放（安全）、改了 embed.model
#: 已有向量就不再匹配（静默失效）、cache_dir 的留空是「自动探测」而不是「空串」。
SHOW_HINT = {"llm.api_key", "embed.model", "embed.cache_dir"}

#: 新建模板时的起手式（给个能直接跑的样板，比空白框友好）
DEFAULT_TEMPLATE = "{author_fallback}. {title}[{doc_type}]. {page_label}"


def _lab(text: str, *, width: int = LABEL_W) -> QLabel:
    lab = QLabel(text)
    lab.setProperty("role", "muted")
    lab.setFixedWidth(width)
    return lab


def _repolish(widget: QWidget) -> None:
    """改过 ``setProperty`` 之后必须重新抛光，否则 QSS 不会重算。"""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _scroller(inner: QWidget) -> QScrollArea:
    """整页滚动容器。

    与 ``W.scroll_area()`` 的区别：那个给了 ``maximumHeight``（给抽屉里的一段用），
    这里要的是「撑满页面、多余内容内部滚」，所以不设上限。
    """
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setWidget(inner)
    return area


class ConfigPage(QWidget):
    """配置：模型与检索 + 引用格式。"""

    status_message = Signal(str)

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._loaded = False
        self._snap: dict = {}
        self._dirty = False
        #: 填表单 / 切模板列表期间不把控件变化当成「用户改的」
        self._loading = False
        #: (section, key) → 控件
        self._edits: dict[tuple[str, str], QLineEdit] = {}
        self._spins: dict[tuple[str, str], W.Spin] = {}
        #: 自定义引注模板（内存态；点「保存配置」才落盘）
        self._cite: dict[str, str] = {}
        #: 样例文献下拉的数据源（显示文案与 doc_id 分开存，别把文案当键）
        self._cite_docs: list[dict] = []

        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 8)
        box.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(W.h1("配置"))
        head.addWidget(W.spacer())
        self.lbl_path = W.one_line(QLabel(""))
        self.lbl_path.setProperty("role", "mono")
        head.addWidget(self.lbl_path)
        box.addLayout(head)

        box.addWidget(W.hint(
            "配置随库走（改的是 <库>/config.toml）。界面只改它认识的键 —— "
            "[bookmeta] 等其余节原样写回，保存一次不会吞掉你手写的内容。"))

        # 配置读不出来时显形（此时保存被禁用）
        self.card_error = W.Card()
        self.lbl_error = W.label("", role="danger")
        self.lbl_error.setWordWrap(True)
        self.card_error.body.addWidget(self.lbl_error)
        self.card_error.body.addWidget(W.hint(
            "文件读不出来时不允许保存 —— 那等于拿一份空配置覆盖你的文件。"
            "修好文件后点右下角「重新读取」。"))
        self.card_error.setVisible(False)
        box.addWidget(self.card_error)

        self.subnav = W.SubNav(SUBPAGES)
        self.subnav.changed.connect(self._on_subnav)
        box.addWidget(self.subnav)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_model_page())
        self.stack.addWidget(self._build_cite_page())
        box.addWidget(self.stack, 1)

        box.addWidget(W.rule())
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.lbl_note = W.one_line(W.muted(""))
        foot.addWidget(self.lbl_note, 1)
        self.lbl_dirty = W.badge("未保存", "warn")
        self.lbl_dirty.setVisible(False)
        foot.addWidget(self.lbl_dirty)
        self.btn_reload = QPushButton("重新读取")
        self.btn_reload.setToolTip("丢掉未保存的改动，重新从 config.toml 载入")
        self.btn_reload.clicked.connect(lambda: self._reload(announce=True))
        foot.addWidget(self.btn_reload)
        self.btn_save = QPushButton("保存配置")
        self.btn_save.setProperty("accent", True)
        self.btn_save.clicked.connect(self._on_save)
        foot.addWidget(self.btn_save)
        box.addLayout(foot)

        self._set_note("")
        self._sync_actions()

    # ================================================================ 模型与检索

    def _build_model_page(self) -> QWidget:
        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 2, 8, 2)
        col.setSpacing(10)

        # ---- 快速预设 ----
        preset_card = W.Card()
        preset_card.body.addWidget(W.card_title("快速预设"))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_lab("服务商"))
        self.cmb_preset = QComboBox()
        self.cmb_preset.addItem("（选择后填入接口地址与模型名）", "")
        for key, preset in LLM_PRESETS.items():
            self.cmb_preset.addItem(
                f"{preset['name']} · {preset['model'] or '（自定义）'}", key)
        self.cmb_preset.currentIndexChanged.connect(self._on_preset)
        row.addWidget(self.cmb_preset, 1)
        preset_card.body.addLayout(row)
        preset_card.body.addWidget(W.hint(
            f"预设来自 src/config.py::LLM_PRESETS（{len(LLM_PRESETS)} 项），"
            "只填接口地址与模型名。"))
        col.addWidget(preset_card)

        # ---- 三段表单 ----
        for section, title in configio.SECTION_LABELS:
            card = W.Card()
            card.body.addWidget(W.card_title(title))
            for f in configio.FIELDS:
                if f.section == section:
                    self._add_field(card.body, f)
            if section == "rag":
                # 上下文预算警告
                self.lbl_ctx = W.label("", role="warn")
                self.lbl_ctx.setWordWrap(True)
                card.body.addWidget(self.lbl_ctx)
                self.btn_fix_topk = QPushButton("")
                self.btn_fix_topk.setProperty("flat", True)
                self.btn_fix_topk.clicked.connect(self._on_fix_topk)
                card.body.addWidget(self.btn_fix_topk, 0, Qt.AlignRight)
            col.addWidget(card)

        # ---- 密钥来源 ----
        key_card = W.Card()
        key_card.body.addWidget(W.card_title("密钥来源"))
        self.lbl_key = W.label("")
        self.lbl_key.setWordWrap(True)
        key_card.body.addWidget(self.lbl_key)
        key_card.body.addWidget(W.hint(
            f"优先级：环境变量 {configio.ENV_API_KEY} ＞ 本文件的 llm.api_key —— "
            "设了环境变量，上面输入框里的值就不生效了（但会被原样保存）。"))
        col.addWidget(key_card)

        # ---- 文件 ----
        file_card = W.Card()
        file_card.body.addWidget(W.card_title("文件"))
        self.lbl_file = W.label("")
        self.lbl_file.setWordWrap(True)
        file_card.body.addWidget(self.lbl_file)
        col.addWidget(file_card)
        col.addStretch(1)

        return _scroller(inner)

    def _add_field(self, col: QVBoxLayout, f: configio.Field) -> None:
        """一行 = 标签 + 控件（整数用 SpinBox，密钥带「显示」开关）。

        **行的余量一律给尾部弹簧**（``addStretch``）：这样标签贴左、输入框贴左，
        纵向自然成一列。若把余量交给控件（``addWidget(w, 1)``），文本框会撑满、
        固定宽的 SpinBox 却撑不动，两种情况混在一页上就对不齐了。
        """
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_lab(f.label))

        if f.kind == "int":
            spin = W.Spin()
            spin.setRange(f.low, f.high)
            spin.setFixedWidth(SPIN_W)
            spin.valueChanged.connect(self._touch)
            spin.setToolTip(f.hint)
            self._spins[f.path] = spin
            row.addWidget(spin)
            if f.key in ("top_k", "max_chars_per_page"):
                spin.valueChanged.connect(self._refresh_ctx)
        else:
            edit = QLineEdit()
            if f.kind == "secret":
                edit.setEchoMode(QLineEdit.Password)
            edit.setFixedWidth(PROVIDER_W if f.key == "provider" else TEXT_W)
            edit.textChanged.connect(self._touch)
            edit.setToolTip(f.hint)
            self._edits[f.path] = edit
            row.addWidget(edit)
            if f.kind == "secret":
                self.btn_key_eye = QPushButton("显示")
                self.btn_key_eye.setProperty("flat", True)
                self.btn_key_eye.setCheckable(True)
                self.btn_key_eye.setFixedWidth(48)
                self.btn_key_eye.toggled.connect(self._on_key_eye)
                row.addWidget(self.btn_key_eye)

        row.addStretch(1)
        col.addLayout(row)
        if f"{f.section}.{f.key}" in SHOW_HINT:
            col.addWidget(W.hint(f.hint))

    # ================================================================ 引用格式

    def _build_cite_page(self) -> QWidget:
        lib = self.session.library
        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 2, 8, 2)
        col.setSpacing(10)

        # ---- 内置风格（只读） ----
        builtin_card = W.Card()
        builtin_card.body.addWidget(W.card_title("内置风格（只读）"))
        self.lbl_builtin_n = W.hint("")
        builtin_card.body.addWidget(self.lbl_builtin_n)
        self.builtin_box = QVBoxLayout()
        self.builtin_box.setSpacing(6)
        builtin_card.body.addLayout(self.builtin_box)
        builtin_card.body.addWidget(W.hint(
            "内置体例随刊物微调，改不了；要个性化请在下面自建模板"
            "（写进 config.toml 的 [cite] 节，键名 style_<name>）。"))
        col.addWidget(builtin_card)

        # ---- 自定义模板 ----
        cite_card = W.Card()
        cite_card.body.addWidget(W.card_title("自定义模板"))

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_lab("已有模板"))
        self.cmb_cite = QComboBox()
        self.cmb_cite.currentIndexChanged.connect(self._on_cite_pick)
        row.addWidget(self.cmb_cite, 1)
        cite_card.body.addLayout(row)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_lab("模板名"))
        self.edit_cite_name = QLineEdit()
        self.edit_cite_name.setPlaceholderText("例如 myhist")
        self.edit_cite_name.setFixedWidth(200)
        self.edit_cite_name.textChanged.connect(self._on_cite_text)
        row.addWidget(self.edit_cite_name, 0)
        self.btn_cite_del = QPushButton("删除这个模板")
        self.btn_cite_del.clicked.connect(self._on_cite_del)
        row.addWidget(self.btn_cite_del, 0)
        row.addWidget(W.spacer())
        cite_card.body.addLayout(row)

        self.lbl_cite_state = W.label("")
        self.lbl_cite_state.setWordWrap(True)
        cite_card.body.addWidget(self.lbl_cite_state)

        self.lbl_fields_n = W.hint("")
        cite_card.body.addWidget(self.lbl_fields_n)

        chips = QWidget()
        grid = QGridLayout(chips)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        specs = lib.cite_field_specs()
        for i, (name, desc) in enumerate(specs):
            chip = QPushButton(name)
            # 不能用 flat：那样它会和静态文字长得一模一样，没人会去点。
            chip.setProperty("chip", True)
            chip.setToolTip(desc)
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _=False, n=name: self._insert_field(n))
            grid.addWidget(chip, i // CHIP_COLS, i % CHIP_COLS)
        # 只给「多出来的一列」留弹簧：让 chips 按自身宽度左排，
        # 而不是被拉成四个满宽的大方块（那样一排下去像表格，不像标签）。
        grid.setColumnStretch(CHIP_COLS, 1)
        cite_card.body.addWidget(chips)

        self.edit_tpl = QPlainTextEdit()
        self.edit_tpl.setFixedHeight(EDIT_H)
        self.edit_tpl.setPlaceholderText(DEFAULT_TEMPLATE)
        self.edit_tpl.textChanged.connect(self._on_cite_text)
        cite_card.body.addWidget(self.edit_tpl)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_lab("样例文献"))
        self.cmb_doc = QComboBox()
        self.cmb_doc.currentIndexChanged.connect(self._render_preview)
        row.addWidget(self.cmb_doc, 1)
        row.addWidget(_lab("页码", width=32))
        self.spin_page = W.Spin()
        self.spin_page.setRange(1, 99999)
        self.spin_page.setValue(5)
        self.spin_page.setFixedWidth(76)
        self.spin_page.valueChanged.connect(self._render_preview)
        row.addWidget(self.spin_page, 0)
        self.chk_page = QCheckBox("带页码")
        self.chk_page.setChecked(True)
        self.chk_page.toggled.connect(self._render_preview)
        row.addWidget(self.chk_page)
        cite_card.body.addLayout(row)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_lab("预览", width=48))
        self.lbl_preview_state = W.badge("待渲染", "soft")
        head.addWidget(self.lbl_preview_state, 0)
        head.addWidget(W.spacer())
        cite_card.body.addLayout(head)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        # 预览渲染出来的是**引注串**——档案文本，不是日志。所以走 archive（衬线 15），
        # 不走 log（等宽 11）：它要让人看清成书后那段字长什么样。
        self.preview.setProperty("role", "archive")
        self.preview.setFixedHeight(PREVIEW_H)
        cite_card.body.addWidget(self.preview)

        col.addWidget(cite_card)
        col.addStretch(1)
        return _scroller(inner)

    # ================================================================ 加载

    def ensure_loaded(self, *, force: bool = False) -> None:
        if self._loaded and not force:
            return
        self._loaded = True
        self._reload(announce=False)

    def rebind(self, session: Session) -> None:
        """换库：换 Session、清缓存、下次进页重新读。"""
        self.session = session
        self._loaded = False
        self._snap = {}
        self._cite = {}
        self._cite_docs: list[dict] = []

    def _reload(self, *, announce: bool = False) -> None:
        """读文件 → 填表单 → 建模板列表 → 刷新元信息。

        配置是几百字节的本地文件，同步读完就算（不开线程）。
        """
        self._loading = True
        try:
            self._snap = self.session.library.config_snapshot()
            self._cite = dict(configio.cite_styles_from(self._snap.get("raw") or {}))
            self._fill_form()
            self._fill_docs()
            self._fill_cite_list()
            self._seed_cite_editor()
            self._sync_meta()
        finally:
            self._loading = False
        self._refresh_ctx()
        self._render_preview()
        self._set_dirty(False)
        if announce:
            self._set_note("已重新读取 config.toml（未保存的改动已丢弃）")

    def _seed_cite_editor(self) -> None:
        """编辑器里还没名字时：有自定义模板就载入第一个，否则摆一个能跑的样板。

        「摆一个能跑的样板」比留空白框好——用户第一次进来就能点「预览」看到效果，
        也顺带看懂了模板长什么样。
        """
        if self.edit_cite_name.text().strip():
            return
        self._loading = True
        try:
            if self._cite:
                name = sorted(self._cite)[0]
                self.edit_cite_name.setText(name)
                self.edit_tpl.setPlainText(self._cite[name])
                self.cmb_cite.blockSignals(True)
                self.cmb_cite.setCurrentIndex(self.cmb_cite.findData(name))
                self.cmb_cite.blockSignals(False)
            else:
                self.edit_tpl.setPlainText(DEFAULT_TEMPLATE)
        finally:
            self._loading = False

    def _fill_form(self) -> None:
        merged = self._snap.get("merged") or {}
        bad = bool(self._snap.get("error"))
        for f in configio.FIELDS:
            value = (merged.get(f.section) or {}).get(f.key)
            if f.kind == "int":
                spin = self._spins.get(f.path)
                if spin is None:
                    continue
                try:
                    spin.setValue(max(spin.minimum(),
                                      min(spin.maximum(), int(value))))
                except (TypeError, ValueError):
                    spin.setValue(spin.minimum())
            else:
                edit = self._edits.get(f.path)
                if edit is None:
                    continue
                edit.setText("" if value is None else str(value))
        for w in (*self._edits.values(), *self._spins.values()):
            w.setEnabled(not bad)

    def _fill_docs(self) -> None:
        """样例文献下拉。选项（key, doc_id）——别把显示文案当数据键。"""
        docs: list[dict] = []
        try:
            rows, _total = self.session.library.catalog(limit=DOC_LIMIT)
            docs = [{"id": r["id"], "title": r["title"]} for r in rows]
        except Exception:                                    # noqa: BLE001
            docs = []
        self._cite_docs = docs
        want = self.session.library.cite_sample_doc()
        self.cmb_doc.blockSignals(True)
        self.cmb_doc.clear()
        for d in docs:
            self.cmb_doc.addItem(f"#{d['id']:03d} {d['title']}", d["id"])
        idx = self.cmb_doc.findData(want)
        self.cmb_doc.setCurrentIndex(idx if idx >= 0 else 0)
        self.cmb_doc.blockSignals(False)

    def _fill_builtin(self) -> None:
        """内置风格列表：示例**现算**（不是写死的样板文字）。"""
        lib = self.session.library
        W.clear_layout(self.builtin_box)
        styles = lib.cite_builtin()
        self.lbl_builtin_n.setText(
            f"{len(styles)} 种内置体例；下面的示例是按当前样例文献现渲染的。")
        doc_id = self.cmb_doc.currentData()
        broken = bool(self._snap.get("error"))
        for style in styles:
            row = QHBoxLayout()
            row.setSpacing(8)
            tag = QLabel(style)
            tag.setProperty("role", "mono")
            tag.setFixedWidth(64)
            row.addWidget(tag, 0)
            # 配置读不出来时不去渲染：cite.citation() 读的就是这个坏文件，
            # 五行示例会变成五行同样的报错，没有信息量（还白跑五次库）。
            text = "（配置读不出来，暂不渲染）" if broken else _render(
                lib, doc_id, 5, style, "")
            lab = W.label(text or "（渲染为空）")
            lab.setWordWrap(True)
            row.addWidget(lab, 1)
            self.builtin_box.addLayout(row)

    def _fill_cite_list(self) -> None:
        cur = self.edit_cite_name.text().strip()
        self.cmb_cite.blockSignals(True)
        self.cmb_cite.clear()
        self.cmb_cite.addItem("（新建模板）", "")
        for name in sorted(self._cite):
            self.cmb_cite.addItem(f"style_{name}", name)
        idx = self.cmb_cite.findData(cur)
        self.cmb_cite.setCurrentIndex(idx if idx >= 0 else 0)
        self.cmb_cite.blockSignals(False)

    def _sync_meta(self) -> None:
        """刷新错误卡 / 路径 / 密钥来源 / 文件信息，并同步按钮可用性。"""
        snap = self._snap
        err = snap.get("error") or ""
        self.lbl_error.setText(err)
        self.card_error.setVisible(bool(err))
        self.lbl_path.setText(snap.get("path") or "")
        self.lbl_path.setToolTip(snap.get("path") or "")
        self._refresh_key()
        size = snap.get("size") or 0
        parts = [f"文件{'存在' if snap.get('exists') else '不存在（全部走默认值）'}"
                 f"（{size} 字节）"]
        parts.append("保存前会留一份 config.toml.bak" if snap.get("backup")
                     else "还没有过保存前的副本")
        parts.append("备份快照不含本文件 —— 迁移或恢复后需重新填 API Key")
        self.lbl_file.setText(" · ".join(parts))
        self._fill_builtin()
        self._sync_actions()

    def _refresh_key(self) -> None:
        """把「Key 从哪来」说清。

        这条不是装饰：``llm_settings`` 的优先级是**环境变量 ＞ 文件**，
        用户改了输入框发现不生效时，只能在这里找到原因。
        """
        key = self._snap.get("key") or {}
        source = {"env": f"环境变量 {configio.ENV_API_KEY}",
                  "file": "config.toml 的 llm.api_key",
                  "none": ""}.get(key.get("source"), "")
        if key.get("present"):
            tail = ("环境变量优先，输入框里的值当前不生效"
                    if key.get("source") == "env" else "来自本文件")
            self.lbl_key.setText(f"API Key：已配置 · 来源 {source}（{tail}）")
            self.lbl_key.setProperty("role", "")
        else:
            self.lbl_key.setText(
                "API Key：未配置 —— AI 代检索与问答会先要求填它")
            self.lbl_key.setProperty("role", "warn")
        _repolish(self.lbl_key)

    def _refresh_ctx(self, *_args) -> None:
        """top_k × 每页字符 的预算；超了就显形并给一个一步到位的按钮。"""
        spin_k = self._spins.get(("rag", "top_k"))
        spin_c = self._spins.get(("rag", "max_chars_per_page"))
        if spin_k is None or spin_c is None:
            return
        b = configio.ctx_budget(spin_k.value(), spin_c.value())
        lo, hi = b["suggest"]
        self.lbl_ctx.setText(
            f"⚠ top_k={b['top_k']} × 每页 {b['max_chars']} 字符 ≈ "
            f"{b['budget']:,} 字符上下文，超过常见窗口（按 {b['window']:,} 计）。"
            f"建议把 top_k 降到 {lo}–{hi}。")
        self.btn_fix_topk.setText(f"改为 {hi}")
        self.lbl_ctx.setVisible(b["over"])
        self.btn_fix_topk.setVisible(b["over"])

    # ================================================================ 交互

    def _on_subnav(self, key: str) -> None:
        idx = [k for k, _ in SUBPAGES].index(key) if key in dict(SUBPAGES) else 0
        self.stack.setCurrentIndex(idx)

    def _on_preset(self, idx: int) -> None:
        key = self.cmb_preset.itemData(idx)
        if not key:
            return
        preset = LLM_PRESETS.get(str(key)) or {}
        if not preset.get("base_url"):
            self._set_note("自定义预设：直接填下面的接口地址与模型名")
            return
        self._loading = True
        try:
            self._edits[("llm", "base_url")].setText(preset["base_url"])
            self._edits[("llm", "model")].setText(preset["model"])
        finally:
            self._loading = False
        self._set_dirty(True)
        self._set_note(f"已按预设填入 {preset['name']}（保存后生效）")

    def _on_key_eye(self, on: bool) -> None:
        self._edits[("llm", "api_key")].setEchoMode(
            QLineEdit.Normal if on else QLineEdit.Password)
        self.btn_key_eye.setText("隐藏" if on else "显示")

    def _on_fix_topk(self) -> None:
        spin = self._spins[("rag", "top_k")]
        spin.setValue(configio.TOP_K_SUGGEST[1])

    def _insert_field(self, name: str) -> None:
        cursor = self.edit_tpl.textCursor()
        cursor.insertText("{" + name + "}")
        self.edit_tpl.setTextCursor(cursor)
        self.edit_tpl.setFocus()

    def _on_cite_pick(self, idx: int) -> None:
        """从「已有模板」下拉载入一个模板 —— 会覆盖编辑器里现在的名字与内容。"""
        name = self.cmb_cite.itemData(idx)
        self._loading = True
        try:
            self.edit_cite_name.setText(name or "")
            self.edit_tpl.setPlainText(self._cite.get(name, DEFAULT_TEMPLATE))
        finally:
            self._loading = False
        self._set_dirty(True)
        self._render_preview()

    def _on_cite_text(self) -> None:
        """模板名 / 模板内容变了：立刻写进内存态（落盘要等「保存配置」）。

        不在这里重排下拉：每敲一个字母就换一次列表会把输入框顶得乱跳。
        列表在保存、删除、切换时重建。

        ``_loading`` 期间整个跳过 —— 程序化填表是「名字先改、内容后改」的
        两步，中间那一瞬拿旧内容配新名字会写坏内存态。
        """
        if self._loading:
            return
        name = self.edit_cite_name.text().strip()
        if configio.valid_cite_name(name):
            self._cite[name] = self.edit_tpl.toPlainText().strip()
        self._touch()
        self._render_preview()

    def _on_cite_del(self) -> None:
        name = self.edit_cite_name.text().strip()
        if name not in self._cite:
            self._set_note("当前模板名不在已保存的列表里，没什么可删的")
            return
        self._cite.pop(name, None)
        self._loading = True
        try:
            self.edit_cite_name.setText("")
            self.edit_tpl.setPlainText(DEFAULT_TEMPLATE)
        finally:
            self._loading = False
        self._fill_cite_list()
        self._render_preview()
        self._set_dirty(True)
        self._set_note(f"已从配置里移除 style_{name}（点「保存配置」后生效）")

    def _render_preview(self, *_args) -> None:
        name = self.edit_cite_name.text().strip()
        template = self.edit_tpl.toPlainText().strip()
        doc_id = self.cmb_doc.currentData()
        page_no = self.spin_page.value() if self.chk_page.isChecked() else None
        if doc_id is None:
            self.preview.setPlainText("（库里还没有文献，无法预览）")
            self._preview_state("无样例", "soft")
            self._sync_cite_state()
            return
        if not template:
            self.preview.setPlainText("（模板为空）")
            self._preview_state("模板为空", "soft")
            self._sync_cite_state()
            return
        ok, text = _render_result(
            self.session.library, doc_id, page_no, name, template)
        self.preview.setPlainText(text)
        self._preview_state("预览" if ok else "渲染失败", "soft" if ok else "warn")
        self.preview.setProperty("state", "" if ok else "err")
        _repolish(self.preview)
        self._sync_cite_state()

    def _preview_state(self, text: str, kind: str) -> None:
        self.lbl_preview_state.setText(text)
        self.lbl_preview_state.setProperty("badge", kind)
        _repolish(self.lbl_preview_state)

    def _sync_cite_state(self) -> None:
        """模板名这一行的状态提示 —— 说清「保存会发生什么」。"""
        name = self.edit_cite_name.text().strip()
        saved = configio.cite_styles_from(self._snap.get("raw") or {})
        if not name:
            msg = "模板名不能为空；没有名字的模板不会被保存。"
        elif not configio.valid_cite_name(name):
            msg = "模板名只能用字母、数字、下划线、连字符（它会变成 TOML 的裸键）。"
        elif not self.edit_tpl.toPlainText().strip():
            msg = f"style_{name} 的模板是空的，保存时会被跳过。"
        elif name in saved:
            msg = f"style_{name} 已存在，保存将覆盖它。"
        else:
            msg = f"style_{name} 是新模板，保存后写进 config.toml 的 [cite] 节。"
        self.lbl_cite_state.setText(msg)
        self.lbl_fields_n.setText(
            f"可用字段 {len(self.session.library.cite_field_specs())} 个，"
            "点一下插到光标处。")

    # ================================================================ 保存

    def _on_save(self) -> None:
        if self._snap.get("error"):
            self._set_note("配置文件有语法错误，先修好它再保存（不会用空配置覆盖）")
            return
        lib = self.session.library
        values: dict[tuple[str, str], object] = {}
        for f in configio.FIELDS:
            if f.kind == "int":
                spin = self._spins.get(f.path)
                if spin is not None:
                    values[f.path] = spin.value()
                continue
            edit = self._edits.get(f.path)
            if edit is None:
                continue
            text = edit.text().strip()
            # cache_dir 的「留空」是一个有意义的取值（自动探测），写 None →
            # save_config 跳过这一行，load_config 再从 DEFAULTS 补回 None。
            values[f.path] = (text or None) if f.key == "cache_dir" else text
        styles = {n: t for n, t in self._cite.items()
                  if configio.valid_cite_name(n) and t.strip()}
        bad = self._bad_cite(styles)
        if bad:
            name, msg = bad[0]
            extra = f"（另有 {len(bad) - 1} 个同样有问题）" if len(bad) > 1 else ""
            self._set_note(f"没有保存：style_{name} 渲染不出来 —— {msg}{extra}")
            return
        try:
            res = lib.config_save(self._snap.get("raw") or {}, values, styles)
        except (configio.ConfigError, KeyError) as exc:
            self._set_note(f"保存失败：{exc}")
            return
        self._reload(announce=False)
        bak = " · 已留 config.toml.bak" if res.get("backup") else ""
        self._set_note(f"配置已保存 → {res['path']}（{res['bytes']} 字节）{bak}")
        self.status_message.emit(f"配置已保存（{res['bytes']} 字节）")

    def _bad_cite(self, styles: dict[str, str]) -> list[tuple[str, str]]:
        """渲染一遍，挑出**渲染不出来**的模板。

        存一个渲染不出来的模板 = 让引用功能此后每次调用都抛错（``citation()``
        拿不到好模板就退到内置，但用户以为自己的模板生效了）。原型当初就立了
        「存之前先渲一次」这条规矩，这里照办。

        渲染失败**不是**「字段缺值」那种可接受的情况：``render_custom`` 只在
        「字段名不存在」或「格式串语法错」时才失败，与数据无关，所以今天渲染不出来
        的模板明天照样渲染不出来 —— 挡在保存之前是唯一正确的时机。
        """
        doc_id = self.cmb_doc.currentData()
        if doc_id is None:
            return []
        out: list[tuple[str, str]] = []
        for name, tpl in styles.items():
            ok, text = _render_result(
                self.session.library, doc_id, self.spin_page.value(), name, tpl)
            if not ok:
                out.append((name, text))
        return out

    def _touch(self, *_args) -> None:
        if self._loading:
            return
        self._set_dirty(True)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self.lbl_dirty.setVisible(dirty)
        self.lbl_dirty.setText("未保存")

    def _sync_actions(self) -> None:
        """配置读不出来 → 保存直接禁用（避免拿空配置覆盖用户文件）。"""
        bad = bool(self._snap.get("error"))
        self.btn_save.setEnabled(not bad)
        self.btn_save.setToolTip("配置有语法错误，先修好文件" if bad else "")

    def _set_note(self, text: str) -> None:
        self.lbl_note.setText(text)
        if text:
            self.status_message.emit(text)


# ---------------------------------------------------------------- 局部助手


def _render_result(lib, doc_id, page_no, style: str,
                   template: str) -> tuple[bool, str]:
    """渲染引注，返回 ``(成不成, 文字)``。

    ``cite.render_custom`` 抛的 ``ValueError`` 消息里已经带了全部合法字段名
    （``src`` 侧写好的用户可读文案），所以这里原样带出去就是最好的处理——
    不要换成「渲染失败」四个字，那等于把有用的信息藏起来。

    必须接住的还有 ``SystemExit``：``cite.citation()`` 会读 ``[cite]`` 节拿自定义
    模板，配置文件语法一坏它就走 ``load_config`` 那条 ``SystemExit`` 路径。
    **一次预览不该把整个窗口带走**（探针抓到的：配置页在「文件坏了」的状态下
    打开时，内置风格那五行示例渲染全部命中）。
    """
    try:
        return True, lib.cite_render_preview(doc_id, page_no, style, template)
    except ValueError as exc:
        return False, str(exc)
    except (SystemExit, Exception) as exc:               # noqa: BLE001
        return False, f"（渲染失败：{exc}）"


def _render(lib, doc_id, page_no, style: str, template: str) -> str:
    return _render_result(lib, doc_id, page_no, style, template)[1]
