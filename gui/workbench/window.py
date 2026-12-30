"""阶段 1 原生工作台：合成服务 + 会话 + 视图；没有真实库写入入口。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import ceil
from PySide6.QtCore import Qt, QRect, QSize, QModelIndex, QByteArray, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QWidget, QFrame, QMainWindow, QLabel, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLayout, QStackedWidget, QPushButton, QButtonGroup, QLineEdit, QComboBox,
    QSpinBox, QToolButton, QMenu, QScrollArea, QSplitter, QTabWidget, QDialog,
    QDialogButtonBox, QTextBrowser, QCheckBox, QProgressBar, QSizePolicy,
)
from .state import DemoCatalog, Session, Query, ReaderMode, Preferences, FIELDS, OPERATORS
from .model import CatalogModel, CatalogTable, CheckHeader, COLUMNS
from .controls import button, label, AdvancedEditor, ReaderPane
from .theme import qss
from src.version import __version__


class FlowLayout(QLayout):
    """条件摘要/批量动作窄屏换行；不依赖固定像素排列。"""
    def __init__(self, parent=None):
        super().__init__(parent); self.items = []; self.setContentsMargins(0, 0, 0, 0); self.setSpacing(6)
    def addItem(self, item): self.items.append(item)
    def count(self): return len(self.items)
    def itemAt(self, index): return self.items[index] if 0 <= index < len(self.items) else None
    def takeAt(self, index): return self.items.pop(index) if 0 <= index < len(self.items) else None
    def expandingDirections(self): return Qt.Orientations()
    def hasHeightForWidth(self): return True
    def heightForWidth(self, width): return self._layout(QRect(0, 0, width, 0), True)
    def setGeometry(self, rect): super().setGeometry(rect); self._layout(rect, False)
    def sizeHint(self): return self.minimumSize()
    def minimumSize(self):
        size = QSize()
        for item in self.items: size = size.expandedTo(item.minimumSize())
        return size
    def _layout(self, rect, test):
        x, y, height = rect.x(), rect.y(), 0
        for item in self.items:
            if item.isEmpty(): continue
            size = item.sizeHint()
            if x > rect.x() and x+size.width() > rect.right()+1:
                x = rect.x(); y += height+self.spacing(); height = 0
            if not test: item.setGeometry(QRect(x, y, size.width(), size.height()))
            x += size.width()+self.spacing(); height = max(height, size.height())
        return y+height-rect.y()


@dataclass(frozen=True)
class ActionSpec:
    key: str
    label: str
    minimum_selection: int = 1
    requires_write: bool = False


BATCH_ACTIONS = (
    ActionSpec("scope", "在所选中检索"), ActionSpec("export", "导出正文"),
    ActionSpec("cite", "引用"), ActionSpec("tags", "编辑标签", requires_write=True),
    ActionSpec("delete", "删除", requires_write=True),
)


class MainWindow(QMainWindow):
    def __init__(self, catalog: DemoCatalog | None = None, preferences: Preferences | None = None):
        super().__init__(); self.setWindowTitle("水渠（Redstart） · 合成交互样机 · GUI 阶段 1")
        self.setMinimumSize(800, 480); self.setStyleSheet(qss())
        self.preferences = preferences or Preferences(); self.session = Session(catalog or DemoCatalog())
        self._refreshing = False; self._advanced_loading = False; self._saved_scroll = (0, 0); self._saved_outer_scroll = 0
        self.last_dialog = None; self.nav_buttons = {}; self.batch_buttons = {}
        self.font_size = self.pref_int("reader_font_size", 12, 32, 18)
        self.preview_width = self.pref_int("preview_width", 250, 800, 400)
        root = QWidget(); root.setObjectName("root"); self.setCentralWidget(root)
        shell = QHBoxLayout(root); shell.setContentsMargins(0, 0, 0, 0); shell.setSpacing(0)
        sidebar = QWidget(); sidebar.setObjectName("sidebar"); sidebar.setFixedWidth(172)
        side = QVBoxLayout(sidebar); side.setContentsMargins(12, 18, 12, 16)
        side.addWidget(label("水渠", "title"))
        picker = QToolButton(); picker.setText("合成演示库"); picker.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(picker); menu.addAction("资料库入口（演示）", lambda: self.show_page("welcome"))
        for text in ("新建资料库…", "打开资料库…", "最近使用记录"):
            action = menu.addAction(text); action.setEnabled(False); action.setToolTip("阶段 2 接入真实资料库")
        picker.setMenu(menu); side.addWidget(picker); side.addSpacing(18)
        self.nav_group = QButtonGroup(self); self.nav_group.setExclusive(True)
        for key, text in (("catalog", "全目"), ("import", "文献管理"), ("library", "库管理")):
            nav = button(text, lambda k=key: self.show_page(k), "nav"); nav.setCheckable(True)
            self.nav_group.addButton(nav); self.nav_buttons[key] = nav; side.addWidget(nav)
        side.addStretch(); nav = button("设置", lambda: self.show_page("settings"), "nav"); nav.setCheckable(True)
        self.nav_group.addButton(nav); self.nav_buttons["settings"] = nav; side.addWidget(nav)
        side.addWidget(label(f"{__version__}\n合成样机，未连接实际库", "muted")); shell.addWidget(sidebar)
        self.stack = QStackedWidget(); shell.addWidget(self.stack, 1); self.pages = {}
        self.build_catalog()
        self.pages["import"] = self.build_import(); self.pages["library"] = self.build_library()
        self.pages["settings"] = self.build_settings(); self.pages["welcome"] = self.build_welcome()
        for key in ("catalog", "import", "library", "settings", "welcome"): self.stack.addWidget(self.pages[key])
        self.expanded_reader = ReaderPane(expanded=True); self.stack.addWidget(self.expanded_reader)
        self.expanded_reader.page_changed.connect(self.change_reader_page)
        self.expanded_reader.return_requested.connect(self.return_reader)
        self.resize(self.pref_int("window_width", 800, 2400, 1440), self.pref_int("window_height", 480, 1600, 900))
        self.show_page("catalog"); self.refresh_results()
        if self.preferences.data.get("preview_open") is True:
            self.session.reader_mode = ReaderMode.PREVIEW
            QTimer.singleShot(0, lambda: self.splitter.setSizes([
                max(100, self.splitter.width()-self.preview_width), self.preview_width]))
        self.update_reader()
        if self.preferences.error: self.statusBar().showMessage(self.preferences.error)

    def pref_int(self, key, lo, hi, default):
        value = self.preferences.data.get(key, default)
        if type(value) is not int or not lo <= value <= hi:
            self.preferences.error = f"界面偏好字段 {key} 无效，保留原文件。"; return default
        return value

    def page_frame(self, title, subtitle):
        page = QWidget(); layout = QVBoxLayout(page); layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(label(title, "title")); layout.addWidget(label(subtitle, "banner"))
        return page, layout

    def show_page(self, key):
        if key in self.nav_buttons: self.nav_buttons[key].setChecked(True)
        if key == "catalog" and self.session.reader_mode == ReaderMode.EXPANDED:
            self.stack.setCurrentWidget(self.expanded_reader)
        else: self.stack.setCurrentWidget(self.pages[key])

    def build_catalog(self):
        page, root = self.page_frame("全目", f"合成交互样机 · {len(self.session.catalog.documents)} 部演示资料，不读取或写入任何实际资料库。")
        root.setSizeConstraint(QLayout.SetMinAndMaxSize)
        self.catalog_content = page
        self.catalog_scroll = QScrollArea(); self.catalog_scroll.setWidgetResizable(True)
        self.catalog_scroll.setFrameShape(QFrame.NoFrame); self.catalog_scroll.setWidget(page)
        self.pages["catalog"] = self.catalog_scroll
        self.keyword = QLineEdit(); self.keyword.setPlaceholderText("输入全文关键词…"); self.keyword.setMinimumWidth(130)
        self.mode = QComboBox()
        for text, key in (("OR 任一词", "or"), ("AND 全部词", "and"), ("NEAR 邻近", "near")): self.mode.addItem(text, key)
        self.mode.setToolTip("合成样机使用包含匹配，NEAR 暂按 AND 演示；真实 FTS/简繁/词距在阶段 3 接入。")
        self.near = QSpinBox(); self.near.setRange(1, 100); self.near.setValue(5); self.near.setPrefix("词距 "); self.near.hide()
        self.search_button = button("检索", self.apply_draft, "primary")
        self.advanced_button = button("高级检索", self.toggle_advanced)
        self.draft_notice = label("", "muted"); self.draft_notice.setMinimumWidth(0)
        self.columns_button = button("列设置", self.open_columns)
        self.preview_button = button("显示预览", self.toggle_preview, "preview")
        self.toolbar = QGridLayout(); root.addLayout(self.toolbar); self.arrange_toolbar()
        self.keyword.returnPressed.connect(self.apply_draft); self.keyword.textChanged.connect(self.draft_changed)
        self.mode.currentIndexChanged.connect(self.mode_changed); self.near.valueChanged.connect(self.draft_changed)
        self.advanced_scroll = QScrollArea(); self.advanced_scroll.setWidgetResizable(True)
        self.advanced = AdvancedEditor(); self.advanced_scroll.setWidget(self.advanced); self.advanced_scroll.hide()
        root.addWidget(self.advanced_scroll)
        self.advanced.changed.connect(self.draft_changed)
        self.advanced_footer = QWidget(); footer = QHBoxLayout(self.advanced_footer); footer.setContentsMargins(0, 0, 0, 0)
        footer.addWidget(button("应用条件", self.apply_draft, "primary")); footer.addWidget(button("清空高级条件", self.clear_advanced))
        footer.addWidget(label("收起面板不取消已应用条件。", "muted"), 1); self.advanced_footer.hide(); root.addWidget(self.advanced_footer)
        self.query_error = label("", "error"); self.query_error.hide(); root.addWidget(self.query_error)
        self.chips = QWidget(); self.chip_layout = FlowLayout(self.chips); root.addWidget(self.chips)
        self.batch = QFrame(); self.batch.setObjectName("batch"); batch = FlowLayout(self.batch)
        self.selection_label = QLabel(); batch.addWidget(self.selection_label)
        for spec in BATCH_ACTIONS:
            callback = self.scope_selected if spec.key == "scope" else lambda k=spec.key: self.preview_targets(k)
            item = button(spec.label, callback, "danger" if spec.key == "delete" else None)
            item.setToolTip("仅作用于勾选文献" if spec.key == "scope" else "合成样机：只预览目标，未接入业务写入")
            self.batch_buttons[spec.key] = item; batch.addWidget(item)
        more = button("更多", self.open_more); batch.addWidget(more)
        batch.addWidget(button("清空选择", self.clear_selection)); root.addWidget(self.batch)
        self.model = CatalogModel(self.session); self.table = CatalogTable(self.model)
        self.header = CheckHeader(self.session, self.table); self.table.setHorizontalHeader(self.header)
        self.header.page_toggle.connect(self.toggle_page_checks); self.header.sectionClicked.connect(self.sort_column)
        self.header.setSortIndicatorShown(True); self.header.setStretchLastSection(False)
        for i, column in enumerate(COLUMNS):
            self.table.setColumnWidth(i, column.width); self.table.setColumnHidden(i, not column.visible)
        hidden = self.preferences.data.get("hidden_columns", [])
        if isinstance(hidden, list):
            for i, c in enumerate(COLUMNS[1:], 1):
                if c.key in hidden: self.table.setColumnHidden(i, True)
        else: self.preferences.error = "列显隐偏好无效，保留原文件。"
        state = self.preferences.data.get("header_state", "")
        if isinstance(state, str) and state:
            try:
                bytes.fromhex(state)
                if not self.header.restoreState(QByteArray.fromHex(state.encode("ascii"))): raise ValueError("列状态无效")
            except (ValueError, UnicodeError): self.preferences.error = "列偏好无效，保留原文件。"
        elif not isinstance(state, str): self.preferences.error = "列偏好无效，保留原文件。"
        sort_key = self.preferences.data.get("sort_key", "id")
        if isinstance(sort_key, str) and sort_key in {c.sort_key for c in COLUMNS if c.sort_key}:
            descending = self.preferences.data.get("sort_descending") is True
            self.session.sort(sort_key, descending)
            column = next(i for i, c in enumerate(COLUMNS) if c.sort_key == sort_key)
            self.header.setSortIndicator(column, Qt.DescendingOrder if descending else Qt.AscendingOrder)
        else: self.preferences.error = "列排序偏好无效，保留原文件。"
        self.model.checks_changed.connect(self.update_selection)
        self.table.selectionModel().currentRowChanged.connect(self.current_row_changed)
        self.table.document_activated.connect(self.expand_reader)
        self.preview_reader = ReaderPane(); self.preview_reader.setMinimumWidth(260)
        self.preview_reader.close_requested.connect(self.close_preview)
        self.preview_reader.expand_requested.connect(self.expand_current)
        self.preview_reader.page_changed.connect(self.change_reader_page)
        self.splitter = QSplitter(Qt.Horizontal); self.splitter.addWidget(self.table); self.splitter.addWidget(self.preview_reader)
        self.splitter.setChildrenCollapsible(False); self.splitter.setMinimumHeight(120)
        self.splitter.setSizes([800, self.preview_width]); root.addWidget(self.splitter, 1)
        self.empty_state = label("当前关键词、条件与范围没有交集，可移除摘要条件或取消圈定。", "muted")
        self.empty_state.hide(); root.addWidget(self.empty_state)
        pager = QHBoxLayout(); self.previous = button("上一页", lambda: self.go_page(-1)); self.next = button("下一页", lambda: self.go_page(1))
        self.page_label = QLabel(); self.page_size = QComboBox(); self.page_size.addItems(["20", "50", "100"]); self.page_size.setCurrentText("50")
        self.page_size.currentTextChanged.connect(self.set_page_size)
        self.select_all_button = button("选择全部检索结果", self.select_all_results)
        pager.addWidget(self.previous); pager.addWidget(self.page_label); pager.addWidget(self.next)
        pager.addStretch(); pager.addWidget(self.select_all_button); pager.addWidget(QLabel("每页")); pager.addWidget(self.page_size)
        root.addLayout(pager)

    def arrange_toolbar(self):
        if not hasattr(self, "toolbar"): return
        widgets = [self.keyword, self.mode, self.near, self.search_button, self.advanced_button,
                   self.draft_notice, self.columns_button, self.preview_button]
        for widget in widgets: self.toolbar.removeWidget(widget)
        wide = self.width() >= 1250
        if wide:
            for i, widget in enumerate(widgets): self.toolbar.addWidget(widget, 0, i)
            for i in range(8): self.toolbar.setColumnStretch(i, 1 if i == 0 else 0)
        else:
            for i, widget in enumerate(widgets[:4]): self.toolbar.addWidget(widget, 0, i)
            for i, widget in enumerate(widgets[4:]): self.toolbar.addWidget(widget, 1, i)
            for i in range(8): self.toolbar.setColumnStretch(i, 1 if i in (0, 1) else 0)

    def resizeEvent(self, event):
        super().resizeEvent(event); self.arrange_toolbar()
        if hasattr(self, "advanced_scroll"): self.advanced_scroll.setMaximumHeight(max(110, min(240, self.height()//4)))

    def mode_changed(self, *_):
        self.near.setVisible(self.mode.currentData() == "near"); self.draft_changed()

    def draft_query(self):
        return self.advanced.query(Query(keyword=self.keyword.text().strip(), mode=self.mode.currentData(), near=self.near.value()))

    def draft_changed(self, *_):
        if self._advanced_loading: return
        self.draft_notice.setText("条件尚未应用" if self.draft_query() != self.session.applied else "")

    def toggle_advanced(self):
        show = self.advanced_scroll.isHidden(); self.advanced_scroll.setVisible(show); self.advanced_footer.setVisible(show)
        self.advanced_button.setText("收起高级检索" if show else "高级检索")

    def sync_draft(self):
        self._advanced_loading = True; query = self.session.applied
        self.keyword.setText(query.keyword); self.mode.setCurrentIndex(self.mode.findData(query.mode)); self.near.setValue(query.near)
        self.advanced.set_query(query); self._advanced_loading = False; self.draft_changed()

    def execute_query(self, query, scope="keep"):
        try:
            cleared = self.session.apply(query) if scope == "keep" else self.session.apply(query, scope)
        except ValueError as exc:
            self.query_error.setText(str(exc)); self.query_error.show(); return False
        self.query_error.hide(); self.sync_draft(); self.refresh_results(); self.update_reader()
        self.statusBar().showMessage(f"新查询已应用；原 {cleared} 部勾选已清空。", 8000); return True

    def apply_draft(self): return self.execute_query(self.draft_query())
    def clear_advanced(self): return self.execute_query(self.session.applied.without_advanced())

    def scope_selected(self):
        if not self.session.checked_ids: return False
        return self.execute_query(self.draft_query(), frozenset(self.session.checked_ids))

    def remove_chip(self, key):
        query = self.session.applied
        if key == "scope": return self.execute_query(query, None)
        if isinstance(key, int): query = replace(query, conditions=tuple(c for i, c in enumerate(query.conditions) if i != key))
        elif key in ("pub", "time"): query = replace(query, **{key+"_from": "", key+"_to": ""})
        elif key == "keyword": query = replace(query, keyword="")
        else: query = replace(query, **{key: False if key == "confirmed" else ""})
        return self.execute_query(query)

    def update_chips(self):
        while self.chip_layout.count():
            item = self.chip_layout.takeAt(0); item.widget().deleteLater()
        scope = self.session.scope_ids
        if scope is None: self.chip_layout.addWidget(label("范围：全部文献", "muted"))
        else: self.chip_layout.addWidget(button(f"圈定范围：{len(scope)} 部 ×", lambda: self.remove_chip("scope")))
        query = self.session.applied; chips = []
        if query.keyword: chips.append(("keyword", f"全文：{query.keyword} · {query.mode.upper()}"))
        chips += [(i, f"{FIELDS[c.field]}{OPERATORS[c.op]} {c.value}") for i, c in enumerate(query.conditions)]
        for prefix, name in (("pub", "出版年"), ("time", "页面年代")):
            lo, hi = getattr(query, prefix+"_from"), getattr(query, prefix+"_to")
            if lo or hi: chips.append((prefix, f"{name} {lo or '不限'}–{hi or '不限'}"))
        for key, name in (("isbn", "ISBN"), ("doc_type", "类型"), ("tag", "标签")):
            if getattr(query, key): chips.append((key, f"{name}：{getattr(query, key)}"))
        if query.confirmed: chips.append(("confirmed", "仅确认年代"))
        for key, text in chips: self.chip_layout.addWidget(button(text+" ×", lambda k=key: self.remove_chip(k)))

    def refresh_results(self):
        self._refreshing = True; self.table.anchor = None; self.model.reload()
        for row, doc in enumerate(self.model.rows):
            if doc.id == self.session.active_id: self.table.setCurrentIndex(self.model.index(row, 1)); break
        else: self.table.setCurrentIndex(QModelIndex())
        self._refreshing = False
        total = len(self.session.results); pages = max(1, ceil(total/self.session.page_size))
        self.empty_state.setVisible(total == 0)
        self.page_label.setText(f"{self.session.page_index+1}/{pages} 页 · {total} 部")
        self.previous.setEnabled(self.session.page_index > 0); self.next.setEnabled(self.session.page_index+1 < pages)
        self.select_all_button.setText(f"选择全部检索结果（{total} 部）"); self.select_all_button.setEnabled(total > 0)
        self.update_chips(); self.update_selection()

    def update_selection(self):
        selected = len(self.session.checked_ids); current = sum(d.id in self.session.checked_ids for d in self.session.page)
        self.selection_label.setText(f"已选 {selected} 部，本页 {current} 部")
        self.batch.setVisible(selected > 0); self.header.viewport().update()
        for spec in BATCH_ACTIONS: self.batch_buttons[spec.key].setEnabled(selected >= spec.minimum_selection)

    def toggle_page_checks(self):
        page = self.session.page; all_checked = bool(page) and all(d.id in self.session.checked_ids for d in page)
        self.session.select_page(not all_checked); self.model.refresh_checks()

    def select_all_results(self): self.session.select_all_results(); self.model.refresh_checks()
    def clear_selection(self): self.session.checked_ids.clear(); self.model.refresh_checks()
    def set_page_size(self, value): self.session.page_size = int(value); self.session.page_index = 0; self.refresh_results()
    def go_page(self, delta):
        last = max(0, ceil(len(self.session.results)/self.session.page_size)-1)
        self.session.page_index = max(0, min(last, self.session.page_index+delta)); self.refresh_results()
    def sort_column(self, column):
        key = COLUMNS[column].sort_key
        if key is None: return
        descending = not self.session.descending if key == self.session.sort_key else False
        self.session.sort(key, descending); self.header.setSortIndicator(column, Qt.DescendingOrder if descending else Qt.AscendingOrder)
        self.refresh_results()

    def current_row_changed(self, index, _previous):
        if self._refreshing or not index.isValid(): return
        self.session.activate(self.model.rows[index.row()].id); self.update_reader()

    def toggle_preview(self):
        if self.session.reader_mode == ReaderMode.PREVIEW: self.close_preview(); return
        self.session.reader_mode = ReaderMode.PREVIEW
        if self.session.active_id is not None: self.session.open_document(self.session.active_id)
        self.update_reader(); self.splitter.setSizes([max(200, self.splitter.width()-self.preview_width), self.preview_width])

    def close_preview(self):
        sizes = self.splitter.sizes()
        if sizes[1] > 0: self.preview_width = max(250, min(800, sizes[1]))
        self.session.reader_mode = ReaderMode.CLOSED; self.update_reader()

    def expand_current(self):
        doc_id = self.session.reader_id or self.session.active_id
        if doc_id is not None: self.expand_reader(doc_id)

    def expand_reader(self, doc_id):
        self._saved_scroll = (self.table.verticalScrollBar().value(), self.table.horizontalScrollBar().value())
        self._saved_outer_scroll = self.catalog_scroll.verticalScrollBar().value()
        self.session.expand(doc_id); self.update_reader(); self.stack.setCurrentWidget(self.expanded_reader)

    def return_reader(self):
        self.session.return_to_catalog(); self.update_reader(); self.stack.setCurrentWidget(self.pages["catalog"])
        def restore():
            self.table.verticalScrollBar().setValue(self._saved_scroll[0]); self.table.horizontalScrollBar().setValue(self._saved_scroll[1])
            self.catalog_scroll.verticalScrollBar().setValue(self._saved_outer_scroll)
        QTimer.singleShot(0, restore)

    def change_reader_page(self, page):
        doc = self.session.catalog.by_id.get(self.session.reader_id)
        if doc: self.session.reader_page = max(1, min(doc.pages, page)); self.update_reader()

    def update_reader(self):
        preview = self.session.reader_mode == ReaderMode.PREVIEW
        self.splitter.setMinimumHeight(320 if preview else 120)
        self.preview_reader.setVisible(preview); self.preview_button.setText("收起预览" if preview else "显示预览")
        doc = self.session.catalog.by_id.get(self.session.reader_id)
        for reader in (self.preview_reader, getattr(self, "expanded_reader", None)):
            if reader: reader.set_document(doc, self.session.reader_page, self.session.applied.keyword, self.font_size)

    def open_columns(self):
        menu = QMenu(self)
        for i, column in enumerate(COLUMNS[1:], 1):
            action = QAction(column.label, menu); action.setCheckable(True); action.setChecked(not self.table.isColumnHidden(i))
            action.toggled.connect(lambda checked, c=i: self.table.setColumnHidden(c, not checked)); menu.addAction(action)
        menu.exec(self.columns_button.mapToGlobal(self.columns_button.rect().bottomLeft()))

    def open_more(self):
        menu = QMenu(self); action = menu.addAction("查看勾选目标清单（演示）")
        action.triggered.connect(lambda: self.preview_targets("list")); menu.exec(self.batch.mapToGlobal(self.batch.rect().bottomLeft()))

    def preview_targets(self, kind):
        targets = self.session.targets()  # 固定快照；不读取当前行、范围或阅览对象。
        if not targets: return None
        names = {"delete": "删除影响预览", "cite": "引用信息预览", "export": "正文导出目标", "tags": "标签编辑目标", "list": "勾选目标"}
        dialog = QDialog(self); dialog.setWindowTitle(names[kind]+" · 合成样机"); dialog.resize(620, 430)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog); layout.addWidget(label(f"仅处理勾选的 {len(targets)} 部文献。此对话框不执行业务写入。", "banner"))
        text = QTextBrowser(); text.setPlainText("\n".join(
            f"[{d.id}] {d.author}：《{d.title}》，{d.pub_place}：{d.publisher}，{d.pub_year}。" if kind == "cite" else
            f"[{d.id}] {d.title} · {d.pages} 页" for d in targets)); layout.addWidget(text)
        if kind == "delete":
            layout.addWidget(label(f"影响 {sum(d.pages for d in targets)} 页；默认保留磁盘原件。", "muted"))
            keep = QCheckBox("保留原件（默认）"); keep.setChecked(True); layout.addWidget(keep)
        execute = button("执行（后续阶段接入）"); execute.setEnabled(False); layout.addWidget(execute)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel); buttons.rejected.connect(dialog.reject); layout.addWidget(buttons)
        dialog.target_ids = tuple(d.id for d in targets); self.last_dialog = dialog
        dialog.setModal(True); dialog.open(); return dialog

    def build_import(self):
        page, root = self.page_frame("文献管理", "合成任务示例，不运行 OCR、不复制或删除任何文件。")
        tabs = QTabWidget(); root.addWidget(tabs, 1)
        current = QWidget(); box = QVBoxLayout(current)
        box.addWidget(label("添加资料与进度", "title"))
        row = QHBoxLayout()
        for text in ("选择文件…", "选择目录…", "刷新预检"):
            item = button(text); item.setEnabled(False); item.setToolTip("阶段 2 接入"); row.addWidget(item)
        row.addStretch(); box.addLayout(row)
        box.addWidget(label("本批演示计划\n铁路资料.pdf → 一部文献\n演示图片目录 → 一部文献\n演示正文.txt → 一部文献"))
        box.addWidget(label("导入选项：CPU · 串行 · 复制源文件入库（业务尚未接入）", "muted"))
        box.addStretch(); box.addWidget(label("当前进度 · 合成运行态", "title"))
        progress = QProgressBar(); progress.setRange(0, 60); progress.setValue(24); box.addWidget(progress)
        box.addWidget(label("示例：已处理 24/60 页，文件失败 0、页失败 0；运行中本批选项锁定。"))
        stop = button("停止导入（阶段 2 接入）"); stop.setEnabled(False); box.addWidget(stop)
        history = QWidget(); hist = QVBoxLayout(history)
        hist.addWidget(label("合成历史记录：成功 / 部分完成 / 失败 / 已取消均需显示文件与页级结果。")); hist.addStretch()
        tabs.addTab(current, "添加资料与进度"); tabs.addTab(history, "历史记录"); return page

    def build_library(self):
        page, root = self.page_frame("库管理", "合成概览，不代表真实库完整性或备份结果。")
        tabs = QTabWidget(); root.addWidget(tabs, 1)
        for name, text, action in (
            ("概览", f"合成资料 {len(self.session.catalog.documents)} 部；当前未连接实际资料库。", None),
            ("完整性检查", "只读检查数据库关联、检索索引、原件、向量异常、未结束任务及最近备份。\n"
             "不评价内容或 OCR 准确率，不自动修复、删除文件。", "开始检查"),
            ("备份与恢复", "选择快照 → 验证 → 自动预备份 → 恢复。\n验证失败不覆盖当前库。", "选择快照")):
            panel = QWidget(); layout = QVBoxLayout(panel); layout.addWidget(label(text))
            if action: item = button(action+"（阶段 5 接入）"); item.setEnabled(False); layout.addWidget(item)
            layout.addStretch(); tabs.addTab(panel, name)
        return page

    def build_settings(self):
        page, root = self.page_frame("设置", "只保存界面偏好，不保存合成库路径、查询或勾选。")
        row = QHBoxLayout(); row.addWidget(QLabel("阅览正文字号")); spin = QSpinBox(); spin.setRange(12, 32); spin.setValue(self.font_size)
        spin.valueChanged.connect(self.set_font_size); row.addWidget(spin); row.addStretch(); root.addLayout(row)
        root.addWidget(label("列显隐/排序宽度与阅览分栏可直接调整，关闭应用时保存。缓存与模型配置在后续阶段接入。", "muted"))
        root.addStretch(); return page

    def set_font_size(self, value): self.font_size = value; self.update_reader()

    def build_welcome(self):
        page, root = self.page_frame("开始整理你的史料", "当前为合成样机，实际建库/打开库在阶段 2 接入。")
        for text in ("新建资料库…", "打开已有资料库…"):
            item = button(text); item.setEnabled(False); root.addWidget(item)
        root.addWidget(button("查看合成交互样机", lambda: self.show_page("catalog"), "primary")); root.addStretch(); return page

    def closeEvent(self, event):
        if self.last_dialog:
            try: self.last_dialog.close()
            except RuntimeError: pass
        sizes = self.splitter.sizes()
        if self.session.reader_mode == ReaderMode.PREVIEW and sizes[1]: self.preview_width = max(250, min(800, sizes[1]))
        preview = self.session.return_mode == ReaderMode.PREVIEW if self.session.reader_mode == ReaderMode.EXPANDED else self.session.reader_mode == ReaderMode.PREVIEW
        self.preferences.save({"version": 1, "preview_open": preview, "preview_width": self.preview_width,
                               "reader_font_size": self.font_size, "window_width": self.width(), "window_height": self.height(),
                               "sort_key": self.session.sort_key, "sort_descending": self.session.descending,
                               "hidden_columns": [c.key for i, c in enumerate(COLUMNS) if self.table.isColumnHidden(i)],
                               "header_state": bytes(self.header.saveState()).hex()})
        super().closeEvent(event)
