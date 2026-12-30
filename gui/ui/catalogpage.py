"""全目页：只读的书目表 + 加圈定的入口。

**它现在与检索同属一个顶级项「全目」**（子页签：全目 / 检索，见
``ui/mergedpage.py``）——它们本是同一件事的两面：当前**加圈定的唯一入口就在
本页**（工具栏的「圈定所选」），而圈定只在检索里生效。分成两个顶级页时，
「我圈了什么」在两页之间看不见；合并后按「圈定所选」会自动切到检索子页，
范围条就在检索框上面。本页自身**一行没改**（合并只发生在 shell 那一层）。

设计口径：

* **表格而非树**：全目是「编目册」，一栏一部，不做成树；
* 覆盖率用色档（满 / 部分 / 偏低 / 无）而不是把百分比数字堆成一列——
  一眼扫过去要能看出「哪几部没向量」；
* **试验元数据必须可见**：``meta_source='lab-fake'`` 的文献在表里挂警示色，
  并在页脚汇总。开发期填的假数据混进产出是真事故，界面上要拦一道；
* 类型下拉的选项**从数据里现取**，不写死枚举——库里加个新类型，界面自动跟上。

⚠ **列定义必须带「数据键」**，不能只存显示名。
（这里是踩过的坑：排序/渲染按显示名去 ``row.get("出版年")`` 永远取不到值，
表现是「排序按钮点了没反应」，而且不会报错。）
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import theme
from ..core.session import Session
from . import widgets as W
from .workers import make_task, submit

#: 元数据「可信」来源白名单。不在此列且非空 → 试验数据，界面要警示。
META_REAL = {"manual", "user", "bookmeta"}

#: 向量覆盖列的哨兵键（不是 documents 的列，渲染时单独算）
KEY_COVERAGE = "__coverage__"


@dataclass(frozen=True)
class Col:
    """一列：显示名 + **数据键** + 宽度 + 伸缩模式 + 是否数值排序。"""

    title: str
    key: str
    width: int
    mode: Any
    numeric: bool = False


COLUMNS: tuple[Col, ...] = (
    Col("#", "id", 46, QHeaderView.Fixed, True),
    Col("题名", "title", 300, QHeaderView.Interactive),
    Col("类型", "doc_type", 74, QHeaderView.Fixed),
    Col("责任者", "author", 130, QHeaderView.Interactive),
    Col("出版者", "publisher", 130, QHeaderView.Interactive),
    Col("出版年", "pub_year", 72, QHeaderView.Fixed),
    Col("馆藏", "source_archive", 130, QHeaderView.Interactive),
    Col("档号", "identifier", 150, QHeaderView.Interactive),
    Col("页数", "page_count", 62, QHeaderView.Fixed, True),
    Col("向量覆盖", KEY_COVERAGE, 92, QHeaderView.Fixed, True),
    Col("标签", "tags", 160, QHeaderView.Interactive),
)

#: 全文筛选作用的列（简繁归一后「包含」）
FILTER_KEYS = ("title", "author", "publisher", "source_archive", "identifier", "tags")

#: **装档案原文的列** —— 这些列走衬线（史料上印着的字），其余走等宽（编目标识）。
#: 判据见 `gui/README.md`「视觉令牌」一节的字体归属规则。
#:
#: ⚠ 刻意与 ``FILTER_KEYS`` **分开写、不复用**：两者眼下取值相同纯属巧合
#: （「能全文筛的」和「是原文的」不是同一个判据）。复用的话，将来给某个
#: 编目字段加上全文筛选，那一列的字体就会**静默**从等宽变衬线。
ARCHIVE_KEYS = frozenset(
    {"title", "author", "publisher", "source_archive", "identifier", "tags"})


def coverage_ratio(row: dict) -> float:
    total = int(row.get("page_count") or 0)
    if total <= 0:
        return 0.0
    return int(row.get("vector_pages") or 0) / total


def coverage_tier(ratio: float) -> str:
    if ratio >= 0.99:
        return "full"
    if ratio >= 0.5:
        return "part"
    if ratio > 0:
        return "low"
    return "none"


COVERAGE_LABEL = {"full": "满", "part": "部分", "low": "偏低", "none": "无"}
COVERAGE_COLOR = {
    "full": theme.PALETTE["cover_full"],
    "part": theme.PALETTE["cover_part"],
    "low": theme.PALETTE["cover_low"],
    "none": theme.PALETTE["ink_3"],
}


def is_lab_data(row: dict) -> bool:
    """是不是开发期填的试验元数据。空值不算（没标过 ≠ 假数据）。"""
    src = (row.get("meta_source") or "").strip()
    return bool(src) and src not in META_REAL


class CatalogPage(QWidget):
    """全目页主体。"""

    open_doc = Signal(int, object)        # (doc_id, page_no | None)
    scope_request = Signal(list)          # 请求把若干部加入圈定
    status_message = Signal(str)

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._all: list[dict] = []
        self._rows: list[dict] = []
        self._loaded = False
        self._sort_index = 0
        self._sort_desc = False

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(10)

        # 页面标题（见 searchpage 同一处的说明）：本页是「全目」合并页的首个子页。
        self.lbl_title = W.h1("全目")
        box.addWidget(self.lbl_title)

        box.addLayout(self._build_toolbar())
        box.addLayout(self._build_batch_bar())

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(False)          # 自己排，免得和筛选打架
        self.table.doubleClicked.connect(self._on_open)
        self.table.itemSelectionChanged.connect(self._sync_batch_bar)
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._on_header_clicked)
        self.table.setHorizontalHeaderLabels([c.title for c in COLUMNS])
        for idx, col in enumerate(COLUMNS):
            header.setSectionResizeMode(idx, col.mode)
            if col.width:
                self.table.setColumnWidth(idx, col.width)
        box.addWidget(self.table, 1)

        box.addLayout(self._build_footer())

    # ---------- 界面 ----------

    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(
            "筛选：题名 / 责任者 / 出版者 / 馆藏 / 档号 / 标签（简繁归一后包含）")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._refilter)
        self.type_box = QComboBox()
        self.type_box.addItem("全部类型", "")
        self.type_box.setFixedWidth(124)
        self.type_box.currentIndexChanged.connect(self._refilter)
        self.btn_scope = QPushButton("圈定所选")
        self.btn_scope.setProperty("accent", True)
        self.btn_scope.setToolTip(
            "把勾选的文献加进「圈定」；圈定只在「检索」子页里生效，"
            "所以点完会自动切过去让你在原圈内搜")
        self.btn_scope.clicked.connect(self._scope_selected)
        self.btn_cite = QPushButton("复制引注")
        self.btn_cite.setProperty("flat", True)
        self.btn_cite.clicked.connect(self._copy_citation)
        row.addWidget(self.filter, 1)
        row.addWidget(self.type_box)
        row.addWidget(self.btn_scope)
        row.addWidget(self.btn_cite)
        return row

    def _build_batch_bar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.batch_note = W.label("")
        self.batch_note.setVisible(False)
        row.addWidget(self.batch_note)
        row.addWidget(W.spacer())
        return row

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.foot = W.hint("")
        row.addWidget(self.foot, 1)
        self.lab_badge = W.badge("", "warn")
        self.lab_badge.setVisible(False)
        row.addWidget(self.lab_badge)
        return row

    # ---------- 数据 ----------

    def ensure_loaded(self, *, force: bool = False) -> None:
        if self._loaded and not force:
            return
        self._loaded = True
        self.foot.setText("载入全目…")
        task = make_task(self.session.library.catalog)
        task.signals.done.connect(self._on_catalog)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_catalog(self, payload: object) -> None:
        rows, _total = payload                                  # type: ignore[misc]
        self._all = [dict(r) for r in rows]
        self._fill_types()
        self._refilter()

    def _fill_types(self) -> None:
        current = self.type_box.currentData()
        kinds = sorted({(r.get("doc_type") or "").strip()
                        for r in self._all if (r.get("doc_type") or "").strip()})
        self.type_box.blockSignals(True)
        self.type_box.clear()
        self.type_box.addItem("全部类型", "")
        for kind in kinds:
            self.type_box.addItem(kind, kind)
        idx = self.type_box.findData(current)
        self.type_box.setCurrentIndex(max(0, idx))
        self.type_box.blockSignals(False)

    # ---------- 过滤 / 排序 ----------

    def _refilter(self) -> None:
        needle = self.session.library.normalize(self.filter.text().strip())
        kind = self.type_box.currentData() or ""
        rows = self._all
        if kind:
            rows = [r for r in rows if (r.get("doc_type") or "") == kind]
        if needle:
            def hit(r: dict) -> bool:
                for key in FILTER_KEYS:
                    value = self.session.library.normalize(str(r.get(key) or ""))
                    if needle in value:
                        return True
                return False
            rows = [r for r in rows if hit(r)]
        self._rows = self._sorted(rows)
        self._render()

    def _sorted(self, rows: list[dict]) -> list[dict]:
        col = COLUMNS[max(0, min(self._sort_index, len(COLUMNS) - 1))]
        if col.key == "id":
            return sorted(rows, key=lambda r: int(r.get("id") or 0),
                          reverse=self._sort_desc)
        if col.key == KEY_COVERAGE:
            return sorted(rows, key=coverage_ratio, reverse=self._sort_desc)
        if col.numeric:
            def num(r: dict) -> float:
                try:
                    return float(r.get(col.key) or 0)
                except (TypeError, ValueError):
                    return 0.0
            return sorted(rows, key=num, reverse=self._sort_desc)
        # 文本列：空值一律排末尾（不管升降序），否则「无出版年」会挤在最前面骗人
        def text(r: dict) -> str:
            return self.session.library.normalize(str(r.get(col.key) or ""))

        filled = [r for r in rows if text(r).strip()]
        empty = [r for r in rows if not text(r).strip()]
        filled.sort(key=text, reverse=self._sort_desc)
        return filled + empty

    def _on_header_clicked(self, index: int) -> None:
        if index == self._sort_index:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_index = index
            self._sort_desc = False
        self._rows = self._sorted(self._rows)
        self._render()

    # ---------- 渲染 ----------

    def _render(self) -> None:
        rows = self._rows
        self.table.setRowCount(len(rows))
        # 行高按当前字体现算（不再写死 22 —— 判据见 W.row_height_for）
        row_h = W.row_height_for(self.table, "body")
        for i, row in enumerate(rows):
            doc_id = int(row.get("id") or 0)
            for j, col in enumerate(COLUMNS):
                item = QTableWidgetItem()
                # 这一列装的是**档案文本**还是**数字/标识**？—— 决定衬线还是等宽。
                # 只有题名/责任者/出版者/馆藏/档号/标签是「史料上印着的字」，
                # 其余（#id / 类型 / 出版年 / 页数 / 向量覆盖）是编目系统自己的标识。
                item.setFont(W.font_for("body" if col.key in ARCHIVE_KEYS else "mono"))
                if col.key == "id":
                    item.setText(f"#{doc_id}")
                    item.setData(Qt.UserRole, doc_id)
                    item.setToolTip("双击进阅览（M1 只读）")
                elif col.key == KEY_COVERAGE:
                    ratio = coverage_ratio(row)
                    tier = coverage_tier(ratio)
                    item.setText(f"{COVERAGE_LABEL[tier]} {ratio:.0%}")
                    item.setForeground(QBrush(QColor(COVERAGE_COLOR[tier])))
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    item.setToolTip(
                        f"已向量化 {row.get('vector_pages')} / {row.get('page_count')} 页")
                elif col.key == "page_count":
                    item.setText(str(row.get("page_count") or ""))
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                else:
                    item.setText(str(row.get(col.key) or ""))
                if col.key == "title":
                    item.setToolTip(str(row.get("title") or ""))
                    if is_lab_data(row):
                        item.setForeground(QBrush(QColor(theme.PALETTE["warn"])))
                        item.setToolTip(
                            "元数据来源为试验数据（meta_source="
                            f"{row.get('meta_source')}），上线前需重填")
                    bold = item.font()
                    bold.setBold(True)
                    item.setFont(bold)
                self.table.setItem(i, j, item)
            self.table.setRowHeight(i, row_h)

        lab_n = sum(1 for r in rows if is_lab_data(r))
        total_lab = sum(1 for r in self._all if is_lab_data(r))
        col = COLUMNS[max(0, min(self._sort_index, len(COLUMNS) - 1))]
        self.foot.setText(
            f"共 {len(rows)} 部"
            + (f"（全目 {len(self._all)} 部，已筛选）" if len(rows) != len(self._all) else "")
            + f" · 排序：{col.title}"
            + ("↓" if self._sort_desc else "↑")
            + " · 双击进阅览（M1 只读）")
        if lab_n:
            self.lab_badge.setText(f"含 {lab_n} 部试验元数据（lab-fake）")
            self.lab_badge.setToolTip(
                f"全目共 {total_lab} 部的元数据是开发期为了测字段检索填的假数据，"
                f"上线前必须重填：\n"
                f"SELECT id,title FROM documents WHERE meta_source='lab-fake';")
            self.lab_badge.setVisible(True)
        else:
            self.lab_badge.setVisible(False)

    # ---------- 选择与动作 ----------

    def selected_ids(self) -> list[int]:
        ids: list[int] = []
        for index in self.table.selectionModel().selectedRows():
            item = self.table.item(index.row(), 0)
            if item is not None:
                ids.append(int(item.data(Qt.UserRole)))
        return ids

    def _sync_batch_bar(self) -> None:
        ids = self.selected_ids()
        if ids:
            self.batch_note.setText(
                f"已选 {len(ids)} 部：" + "、".join(f"#{i}" for i in ids[:8])
                + ("…" if len(ids) > 8 else ""))
            self.batch_note.setVisible(True)
        else:
            self.batch_note.setVisible(False)

    def _scope_selected(self) -> None:
        ids = self.selected_ids()
        if not ids:
            self.status_message.emit("先在表里选至少一部")
            return
        self.scope_request.emit(ids)

    def _open_current(self) -> None:
        self._on_open()

    def _on_open(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._rows):
            return
        doc_id = int(self._rows[row].get("id") or 0)
        self.open_doc.emit(doc_id, None)

    def _copy_citation(self) -> None:
        ids = self.selected_ids()
        if not ids:
            self.status_message.emit("先选一部再复制引注")
            return
        try:
            text = self.session.library.citation(ids[0], None,
                                                 style=self.session.cite_style)
        except Exception as exc:                                # noqa: BLE001
            self.status_message.emit(f"引注渲染失败：{exc}")
            return
        QGuiApplication.clipboard().setText(text)
        self.status_message.emit(f"已复制引注（选中 {len(ids)} 部）：{text[:56]}…")

    def _on_failed(self, message: str) -> None:
        self.foot.setText(f"载入全目失败：{message}")
        self.status_message.emit(f"出错：{message}")
