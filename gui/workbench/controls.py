"""条件草稿编辑器和共享阅览控件；不调用业务写入。"""
from dataclasses import replace
from html import escape
import re
from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QWidget, QFrame, QLabel, QVBoxLayout, QHBoxLayout, QGridLayout, QLineEdit,
    QComboBox, QPushButton, QCheckBox, QSpinBox, QTextBrowser, QSplitter,
)
from .state import Query, Condition, FIELDS, OPERATORS, Document


def button(text, callback=None, role=None):
    item = QPushButton(text)
    if role: item.setProperty("role", role)
    if callback: item.clicked.connect(lambda _checked=False: callback())
    return item


def label(text, role=None):
    item = QLabel(text); item.setTextFormat(Qt.PlainText); item.setWordWrap(True)
    if role: item.setProperty("role", role)
    return item


class AdvancedEditor(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__(); self.loading = False; self.rows = []
        root = QVBoxLayout(self); root.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout(); top.addWidget(label("字段条件之间为 AND；与全文、年代、圈定范围取交集。", "muted"))
        top.addWidget(button("添加字段条件", self.add_condition)); root.addLayout(top)
        self.row_layout = QVBoxLayout(); root.addLayout(self.row_layout)
        grid = QGridLayout(); root.addLayout(grid)
        self.inputs = {}
        fields = [("pub_from", "出版年起"), ("pub_to", "出版年止"), ("isbn", "ISBN"),
                  ("doc_type", "类型"), ("tag", "标签"), ("time_from", "页面年代起"), ("time_to", "页面年代止")]
        for i, (key, text) in enumerate(fields):
            edit = QLineEdit(); edit.setPlaceholderText("可留空"); edit.setMinimumWidth(65)
            edit.textChanged.connect(self._changed); self.inputs[key] = edit
            row, col = divmod(i, 3)
            grid.addWidget(QLabel(text), row, col*2); grid.addWidget(edit, row, col*2+1)
        self.confirmed = QCheckBox("仅已确认时间标注"); self.confirmed.toggled.connect(self._changed)
        grid.addWidget(self.confirmed, 3, 0, 1, 4)

    def _changed(self, *_):
        if not self.loading: self.changed.emit()

    def add_condition(self, _checked=False, condition=None):
        frame = QFrame(); row = QHBoxLayout(frame); row.setContentsMargins(0, 0, 0, 0)
        fields = QComboBox(); ops = QComboBox(); value = QLineEdit()
        for key, name in FIELDS.items(): fields.addItem(name, key)
        for key, name in OPERATORS.items(): ops.addItem(name, key)
        fields.setMinimumWidth(100); ops.setMinimumWidth(100); value.setPlaceholderText("条件值必填")
        remove = button("移除", lambda: self.remove_condition(frame))
        for widget in (fields, ops, value, remove): row.addWidget(widget, 1 if widget is value else 0)
        self.rows.append((frame, fields, ops, value)); self.row_layout.addWidget(frame)
        if condition:
            fields.setCurrentIndex(fields.findData(condition.field)); ops.setCurrentIndex(ops.findData(condition.op))
            value.setText(condition.value)
        fields.currentIndexChanged.connect(self._changed); ops.currentIndexChanged.connect(self._changed)
        value.textChanged.connect(self._changed); self._changed()

    def remove_condition(self, frame):
        self.rows = [r for r in self.rows if r[0] is not frame]
        self.row_layout.removeWidget(frame); frame.deleteLater(); self._changed()

    def query(self, base: Query) -> Query:
        return replace(base, conditions=tuple(Condition(f.currentData(), o.currentData(), v.text().strip())
                                             for _, f, o, v in self.rows),
                       **{key: edit.text().strip() for key, edit in self.inputs.items()},
                       confirmed=self.confirmed.isChecked())

    def set_query(self, query: Query):
        self.loading = True
        for frame, *_ in list(self.rows): self.remove_condition(frame)
        for c in query.conditions: self.add_condition(condition=c)
        for key, edit in self.inputs.items(): edit.setText(getattr(query, key))
        self.confirmed.setChecked(query.confirmed); self.loading = False


def text_html(text: str, keyword: str, size: int) -> str:
    terms = [re.escape(t) for t in keyword.split() if t]
    parts = []; start = 0
    for hit in re.finditer("|".join(terms), text, re.I) if terms else []:
        parts.extend([escape(text[start:hit.start()]),
                      '<span style="background:#FEF3C7;color:#1F2937">'+escape(hit.group())+'</span>'])
        start = hit.end()
    parts.append(escape(text[start:]))
    return f'<div style="font-family:Noto Serif SC;font-size:{size}px;line-height:160%">'+"".join(parts).replace("\n", "<br>")+"</div>"


class ReaderPane(QFrame):
    page_changed = Signal(int)
    close_requested = Signal()
    expand_requested = Signal()
    return_requested = Signal()

    def __init__(self, expanded=False):
        super().__init__(); self.setProperty("role", "panel"); self.expanded = expanded
        self.doc = None; self.keyword = ""; self.font_size = 18
        root = QVBoxLayout(self); root.setContentsMargins(12, 12, 12, 12)
        top = QHBoxLayout()
        top.addWidget(label("展开阅览" if expanded else "文献预览", "title"), 1)
        if expanded: top.addWidget(button("返回全目", self.return_requested.emit))
        else:
            top.addWidget(button("展开", self.expand_requested.emit)); top.addWidget(button("收起", self.close_requested.emit))
        root.addLayout(top); self.title = label("请先选择文献"); root.addWidget(self.title)
        self.bar = QGridLayout(); self.mode = QComboBox(); self.mode.addItems(["OCR 文本", "原件示意", "同页对照"])
        self.page_spin = QSpinBox(); self.page_spin.setRange(1, 1)
        self.previous = button("上一页", lambda: self.page_spin.stepBy(-1)); self.next = button("下一页", lambda: self.page_spin.stepBy(1))
        self.total = QLabel("/ 0"); root.addLayout(self.bar); self.arrange_bar()
        self.source = QTextBrowser(); self.ocr = QTextBrowser()
        self.content = QSplitter(Qt.Horizontal); self.content.addWidget(self.source); self.content.addWidget(self.ocr)
        self.content.setChildrenCollapsible(False); root.addWidget(self.content, 1)
        root.addWidget(label("合成阅览示意 · 此处页号为扫描序号，尚未接入真实原件。", "muted"))
        self.mode.currentIndexChanged.connect(self.render); self.page_spin.valueChanged.connect(self.page_changed.emit)
        self.render()

    def arrange_bar(self):
        if not hasattr(self, "bar"): return
        items = [self.mode, self.previous, self.page_spin, self.total, self.next]
        for widget in items: self.bar.removeWidget(widget)
        if self.width() >= 520:
            for i, widget in enumerate(items): self.bar.addWidget(widget, 0, i)
            for i in range(5): self.bar.setColumnStretch(i, 1 if i == 0 else 0)
        else:
            self.bar.addWidget(self.mode, 0, 0, 1, 4)
            for i, widget in enumerate(items[1:]): self.bar.addWidget(widget, 1, i)
            for i in range(5): self.bar.setColumnStretch(i, 1 if i == 1 else 0)

    def resizeEvent(self, event):
        super().resizeEvent(event); self.arrange_bar()

    def set_document(self, doc: Document | None, page: int, keyword: str, font_size: int):
        self.doc = doc; self.keyword = keyword; self.font_size = font_size
        with QSignalBlocker(self.page_spin):
            self.page_spin.setRange(1, doc.pages if doc else 1)
            self.page_spin.setValue(page if doc else 1)
        self.title.setText(doc.title if doc else "请先选择文献")
        self.total.setText(f"/ {doc.pages}" if doc else "/ 0"); self.render()

    def render(self, *_):
        index = self.mode.currentIndex(); self.source.setVisible(index != 0); self.ocr.setVisible(index != 1)
        if not self.doc:
            self.source.setPlainText("请选择文献。"); self.ocr.setPlainText("从表格选择文献后查看当前页。"); return
        page = self.page_spin.value()
        self.source.setHtml(text_html(f"合成原件示意\n{self.doc.title}\n源文件内页：{page}\n"
                                     "这是样机排版示意，不是真实史料扫描件。", "", self.font_size))
        text = (f"第 {page} 页 · 合成 OCR 文本\n\n"+self.doc.body if page <= self.doc.ocr_done else
                f"第 {page} 页尚未完成 OCR（合成状态），阶段 2/3 接入真实任务和内容。")
        self.ocr.setHtml(text_html(text, self.keyword, self.font_size))
