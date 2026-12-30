"""集中列定义、原生复选框表头与键盘/Shift 勾选。"""
from dataclasses import dataclass
from PySide6.QtCore import Qt, Signal, QAbstractTableModel, QModelIndex, QRect
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableView, QHeaderView, QStyle, QStyleOptionButton
from .state import Session


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    width: int
    sort_key: str | None
    visible: bool = True


COLUMNS = (
    Column("checked", "本页", 58, None), Column("title", "题名", 250, "title"),
    Column("author", "责任者", 100, "author"), Column("publisher", "出版社", 120, "publisher"),
    Column("pub_place", "出版地", 75, "pub_place"), Column("doc_type", "类型", 75, "doc_type"),
    Column("pub_year", "出版年", 80, "pub_year"), Column("pages", "页数", 60, "pages"),
    Column("ocr_complete", "OCR", 85, "ocr_complete"),
    Column("vector_complete", "向量化", 90, "vector_complete"),
    Column("tags", "标签", 95, "tags"), Column("archive", "馆藏", 120, "archive", False),
    Column("identifier", "档号", 110, "identifier", False),
    Column("isbn", "ISBN", 145, "isbn", False), Column("id", "文献 ID", 85, "id", False),
)


class CatalogModel(QAbstractTableModel):
    checks_changed = Signal()

    def __init__(self, session: Session):
        super().__init__(); self.session = session; self.rows = list(session.page)

    def reload(self):
        self.beginResetModel(); self.rows = list(self.session.page); self.endResetModel()

    def rowCount(self, parent=QModelIndex()): return 0 if parent.isValid() else len(self.rows)
    def columnCount(self, parent=QModelIndex()): return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return COLUMNS[section].label
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid(): return None
        doc = self.rows[index.row()]; key = COLUMNS[index.column()].key
        if role == Qt.BackgroundRole and doc.id in self.session.checked_ids:
            return QColor("#EFF6FF")
        if key == "checked":
            if role == Qt.CheckStateRole:
                return Qt.Checked if doc.id in self.session.checked_ids else Qt.Unchecked
            return None
        value = getattr(doc, key)
        if role == Qt.DisplayRole:
            if key in ("ocr_complete", "vector_complete"): return "已完成" if value else "未完成"
            return "、".join(value) if key == "tags" else str(value)
        if role == Qt.ToolTipRole:
            if key == "ocr_complete": return f"合成示例：{doc.ocr_done}/{doc.pages} 页已处理；不表示校对质量。"
            if key == "vector_complete": return f"合成示例：{doc.vector_done}/{doc.pages} 页已向量化；未加载模型。"
            return str(value)
        if role == Qt.ForegroundRole and key in ("ocr_complete", "vector_complete"):
            return QColor("#15803D" if value else "#64748B")
        return None

    def flags(self, index):
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        return flags | Qt.ItemIsUserCheckable if index.column() == 0 else flags

    def setData(self, index, value, role=Qt.EditRole):
        if index.isValid() and index.column() == 0 and role == Qt.CheckStateRole:
            checked = value in (Qt.Checked, Qt.Checked.value, True)
            self.session.toggle(self.rows[index.row()].id, checked)
            self.refresh_checks(); return True
        return False

    def refresh_checks(self):
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows)-1, len(COLUMNS)-1),
                                  [Qt.CheckStateRole, Qt.BackgroundRole])
        self.checks_changed.emit()


class CheckHeader(QHeaderView):
    page_toggle = Signal()

    def __init__(self, session, parent=None):
        super().__init__(Qt.Horizontal, parent); self.session = session
        self.setSectionsClickable(True); self.setSectionsMovable(True)

    def paintSection(self, painter, rect, logical):
        if logical != 0:
            return super().paintSection(painter, rect, logical)
        painter.save(); painter.fillRect(rect, QColor("#EEF2F6"))
        option = QStyleOptionButton(); option.rect = QRect(rect.x()+8, rect.y()+(rect.height()-18)//2, 18, 18)
        selected = sum(d.id in self.session.checked_ids for d in self.session.page)
        option.state = QStyle.State_Enabled | (QStyle.State_On if selected and selected == len(self.session.page)
                                              else QStyle.State_NoChange if selected else QStyle.State_Off)
        self.style().drawControl(QStyle.CE_CheckBox, option, painter, self)
        painter.setPen(QColor("#475569")); painter.drawText(rect.adjusted(29, 0, -2, 0), Qt.AlignVCenter, "页")
        painter.restore()

    def mousePressEvent(self, event):
        if self.logicalIndexAt(event.position().toPoint()) == 0:
            self.page_toggle.emit(); event.accept()
        else: super().mousePressEvent(event)


class CatalogTable(QTableView):
    document_activated = Signal(int)

    def __init__(self, model: CatalogModel):
        super().__init__(); self.setModel(model); self.anchor = None
        self.setSelectionBehavior(QTableView.SelectRows); self.setSelectionMode(QTableView.SingleSelection)
        self.setEditTriggers(QTableView.NoEditTriggers); self.setAlternatingRowColors(True)
        self.verticalHeader().hide(); self.verticalHeader().setDefaultSectionSize(40)
        self.setMinimumHeight(100)

    def mousePressEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and index.column() == 0 and event.button() == Qt.LeftButton:
            model = self.model(); row = index.row()
            if event.modifiers() & Qt.ShiftModifier and self.anchor is not None:
                lo, hi = sorted((self.anchor, row))
                for doc in model.rows[lo:hi+1]: model.session.toggle(doc.id, True)
            else:
                doc_id = model.rows[row].id
                model.session.toggle(doc_id, doc_id not in model.session.checked_ids)
                self.anchor = row
            model.refresh_checks(); event.accept(); return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and index.column() != 0:
            self.document_activated.emit(self.model().rows[index.row()].id)
        event.accept()

    def keyPressEvent(self, event):
        index = self.currentIndex()
        if event.key() == Qt.Key_Space and index.isValid():
            model = self.model(); doc_id = model.rows[index.row()].id
            model.session.toggle(doc_id, doc_id not in model.session.checked_ids)
            self.anchor = index.row(); model.refresh_checks(); event.accept()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter) and index.isValid():
            self.document_activated.emit(self.model().rows[index.row()].id)
        else: super().keyPressEvent(event)
