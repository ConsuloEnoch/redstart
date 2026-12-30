"""通用小件：徽章、分隔线、标题、可折叠区、分段导航。

样式全部走 ``theme.qss()`` 里的选择器（用 ``setProperty`` 挂语义名），
不在 Python 里写内联色值——**颜色只允许有一个来源**，否则改主题必漏。
"""
from __future__ import annotations

from typing import Iterable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractSpinBox, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QSpinBox, QToolButton, QVBoxLayout, QWidget,
)

from .. import theme


def scroll_area(widget: QWidget, *, max_h: int, min_h: int = 80) -> QScrollArea:
    """给内容套一层**有高度上限**的滚动容器。

    为什么必须这么做：控件的最小高度会一路累加进窗口的 ``minimumSizeHint``
    ——元数据表单 10 行 + 校对框会把窗口最小高度顶到 1300（1080p 屏直接超屏），
    而 ``QMainWindow`` 会**真的把窗口撑大**（实测 940 → 1090 → 1300）。
    套一层滚动容器后，窗口最小高度只受容器自身的最小高度约束，多余内容滚动即可
    （实测两区全开时 1300 → ~830）。M2 的阅览面板与 M3 的导入页都用它。

    ``max_h`` 是硬上限、``min_h`` 是保底高度；**别把动作按钮放进滚动区**
    ——卷走了用户就找不到（M2 踩过一次）。
    """
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setMaximumHeight(max_h)
    area.setMinimumHeight(min_h)
    area.setWidget(widget)
    return area


def clear_layout(layout) -> None:
    """清空一个 layout 的全部条目——控件要 ``setParent(None)`` 才会真消失。

    表单是「换数据就重建」的，重建前不清干净会叠出一堆看不见的旧控件
    （旧控件仍在内存里、仍会响应信号，是最难查的一类幽灵 bug）。
    """
    while layout.count():
        child = layout.takeAt(0)
        widget = child.widget() if child else None
        if widget is not None:
            widget.setParent(None)
        elif child is not None and child.layout() is not None:
            clear_layout(child.layout())


def label(text: str = "", *, role: str | None = None) -> QLabel:
    lab = QLabel(text)
    if role:
        lab.setProperty("role", role)
    return lab


def row_height_for(table, *roles: str) -> int:
    """按表格里**实际用到的最大字体**算出一行该有多高（字高 + 上下留白）。

    **别再写死 ``setRowHeight(i, 22)``**：22 是 13px 无衬线时代的数字，
    字号一换（M5-A 把表格里的档案文本换成 15px 衬线）它就成了「字被裁一半」——
    而 ``rowCount()`` / ``item.text()`` 断言**依然全绿**，只有看图能发现。

    ⚠ 必须把该表用到的 role 都传进来（通常是 ``"body"``）：行高是按**行**算的，
    而 ``QTableWidget`` 的默认行高只认**视图自己的字体**（13px 界面字），
    它不知道某个单元格里的 ``QTableWidgetItem`` 挂的是 15px 衬线 ——
    不传就还是裁。同表混排时取最大者。

    不传 role 时等价于「只用视图字体」，适合纯标识/数字表。
    """
    px = table.fontMetrics().height()
    for role in roles:
        px = max(px, QFontMetrics(font_for(role)).height())
    return px + 8


def font_for(role: str) -> QFont:
    """按 ``theme.TYPE`` 造一个 ``QFont``（字族 / 字号 / 字重）。

    **为什么需要它**：表格里的文字是 ``QTableWidgetItem`` 而不是控件，
    QSS 的 role 选择器够不着它们 —— 想让「题名列用衬线、页数列用等宽」
    这种混排成立，只能逐个 ``item.setFont()``。这里把 ``TYPE`` 变成 QFont，
    免得页面里各写一份 ``QFont("Noto Serif SC", 15)``（那又是第二个颜色/字体来源）。

    ``role`` 取 ``h1`` / ``h2`` / ``body`` / ``cardtitle`` / ``label`` /
    ``caption`` / ``empty`` 之一（见 ``theme.TYPE``）；未知 role 回落 13px 界面字。
    """
    family, px, weight = theme.TYPE.get(role, (theme.FONT_UI, 13, 400))
    # 字体栈里的族名可能带引号（CSS 写法），QFont 只要第一个族名
    first = family.split(",")[0].strip().strip('"').strip("'")
    f = QFont(first, px)
    f.setWeight(QFont.Weight(weight))
    return f


# ---------------------------------------------------------------- 标题层级
#
# 设计令牌是五级字阶，页面里对应四个 helper。**判据是「它在层级里的位置」**：
#
#   h1         每页顶部那一个标题（28px 衬线）—— 一页至多一个
#   h2         页内的区组标题（22px 衬线）—— 结果区、对话框范围这种「大分区」
#   card_title 卡片自己的小标题（13px 无衬线 Medium）—— 大多数「XX报告/XX列表」
#   empty_title 空态正中的那句话（20px 衬线、次级墨色）—— 它说的是「还没开始」
#
# ⚠ 别把 card_title 写成 h2：22px 的卡片标题会把卡片顶得很高，
# 而一屏里往往有七八张卡（M5-A 逐页判定过 23 处调用点，理由见 gui/README.md）。


def h1(text: str) -> QLabel:
    """页面标题（28px 衬线）——每页顶部一个，与顶栏「匾额」呼应但不重复。"""
    return label(text, role="h1")


def h2(text: str) -> QLabel:
    """区组标题（22px 衬线）。"""
    return label(text, role="h2")


def card_title(text: str) -> QLabel:
    """卡片小标题（13px 无衬线 Medium）——一屏里可以有好几个。"""
    return label(text, role="cardtitle")


def empty_title(text: str) -> QLabel:
    """空态标题（20px 衬线、次级墨色、居中）。"""
    lab = label(text, role="empty")
    lab.setAlignment(Qt.AlignCenter)
    return lab


def muted(text: str) -> QLabel:
    return label(text, role="muted")


def hint(text: str) -> QLabel:
    lab = label(text, role="hint")
    lab.setWordWrap(True)
    return lab


def mono(text: str = "") -> QLabel:
    return label(text, role="mono")


def badge(text: str, kind: str = "soft") -> QLabel:
    """小徽章。``kind``：``soft``（中性）/ ``zhu``（强调）/ ``warn``（警示）。"""
    lab = QLabel(text)
    lab.setProperty("badge", kind)
    lab.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return lab


def one_line(lab: QLabel) -> QLabel:
    """把单行状态标签钉成「固定高度」。

    ``QLabel`` 默认尺寸策略是 ``Preferred/Preferred``，纵向会被拉满——
    一个还没写文案的标签实测被撑成 **6×77**，出图里就是进度条/动作行旁
    一根又细又高的发白竖条。断言只读文本、全绿，只能靠看图发现（M4-A 踩过）。
    返回原控件，方便写成 ``self.lbl = one_line(QLabel("—"))``。
    """
    lab.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
    return lab


def rule() -> QFrame:
    line = QFrame()
    line.setProperty("role", "rule")
    line.setFrameShape(QFrame.HLine)
    line.setFixedHeight(1)
    return line


def vrule() -> QFrame:
    line = QFrame()
    line.setProperty("role", "vrule")
    line.setFrameShape(QFrame.VLine)
    line.setFixedWidth(1)
    return line


def spacer() -> QWidget:
    """水平弹簧（把后面的控件推到右边）。"""
    w = QWidget()
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return w


class Card(QFrame):
    """带边框的白底分区。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 10, 12, 12)
        self.body.setSpacing(8)


class NavBar(QWidget):
    """分段导航（选中项显示朱砂下边线）。

    ``key`` 是稳定标识，UI 文案可以随便改——切页靠 key，不靠下标。

    ``trailing`` 是**右对齐**的一组项（顶栏的「库信息」用它）：
    布局为「主按钮 → 弹簧 → 竖分隔线 → 尾部按钮」。**仍然只用同一个
    ``QButtonGroup``** —— 拆成两个按钮组会各自互斥，于是能同时高亮两项。
    ``_keys`` 保持「视觉顺序」（主 + 尾），``current()/set_current()`` 不受影响。
    """

    changed = Signal(str)

    def __init__(self, items: Iterable[tuple[str, str]],
                 parent: QWidget | None = None, *,
                 trailing: Iterable[tuple[str, str]] = ()) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._keys: list[str] = []
        #: 尾部（右对齐）那一组的 key，供断言区分「主区 / 尾部」
        self._trailing_keys: list[str] = []
        tail = list(trailing)
        self._add_buttons(row, list(items))
        if tail:
            row.addStretch(1)
            row.addWidget(vrule())
            self._add_buttons(row, tail, tail=True)
        else:
            row.addStretch(1)
        if self._keys:
            self.set_current(self._keys[0], emit=False)

    def _add_buttons(self, row: QHBoxLayout, items: list[tuple[str, str]],
                     *, tail: bool = False) -> None:
        for key, text in items:
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            self._group.addButton(btn)
            row.addWidget(btn)
            self._keys.append(key)
            if tail:
                self._trailing_keys.append(key)
            btn.clicked.connect(lambda _=False, k=key: self.changed.emit(k))

    def trailing_keys(self) -> list[str]:
        """右对齐那一组的 key（顺序同 _keys 尾部）。没有则是空表。"""
        return list(self._trailing_keys)

    def set_current(self, key: str, *, emit: bool = True) -> None:
        for btn, k in zip(self._group.buttons(), self._keys):
            if k == key:
                btn.setChecked(True)
                if emit:
                    self.changed.emit(key)
                return

    def current(self) -> str:
        for btn, k in zip(self._group.buttons(), self._keys):
            if btn.isChecked():
                return k
        return self._keys[0] if self._keys else ""


class SubNav(NavBar):
    """子页签（药丸样式，选中为白底描边）。"""

    def __init__(self, items: Iterable[tuple[str, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(items, parent)
        self.setObjectName("SubNav")


class Collapsible(QWidget):
    """可折叠区（高级检索面板 / 元数据只读区都用它）。"""

    toggled_open = Signal(bool)

    def __init__(self, title: str, *, opened: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)

        self.toggle = QToolButton()
        self.toggle.setText(title)
        self.toggle.setCheckable(True)
        self.toggle.setChecked(opened)
        self.toggle.setArrowType(Qt.NoArrow)
        self.toggle.setCursor(Qt.PointingHandCursor)
        # 样式一律走 QSS（`QToolButton[role="collapsible"]`），**不在这儿写内联样式表**：
        # 内联 QSS 是「颜色有两个来源」的入口，之前这里就藏着一个裸色 `#A8342A`，
        # 改主题时它不会跟着变，而 QSS 里同名颜色已经换了 —— 冒烟扫得出来、
        # 肉眼很难发现。挂语义名，让 theme.py 是颜色的唯一出处。
        self.toggle.setProperty("role", "collapsible")
        outer.addWidget(self.toggle)

        self.panel = QWidget()
        self.panel.setVisible(opened)
        outer.addWidget(self.panel)

        self.toggle.toggled.connect(self._on_toggle)

    def _on_toggle(self, on: bool) -> None:
        self.panel.setVisible(on)
        sign = "▾" if on else "▸"
        base = self.toggle.text().lstrip("▾▸ ").strip()
        self.toggle.setText(f"{sign} {base}")
        self.toggled_open.emit(on)

    def set_title(self, title: str) -> None:
        sign = "▾" if self.toggle.isChecked() else "▸"
        self.toggle.setText(f"{sign} {title}")

    def is_open(self) -> bool:
        return self.toggle.isChecked()


class Spin(QSpinBox):
    """不带上下箭头的数字输入框。

    **为什么要包一层**：Windows 11 的默认样式（``windows11``）把 ``QSpinBox``
    的步进按钮画成**两个横向并排的实心三角方框**（fusion / windowsvista /
    Windows 三个样式都是纵向叠放），而 ``theme.py`` 里没有一条 spinbox 规则，
    等于完全交给原生绘制——观感与「宣纸 + 墨字」这一套完全不搭。

    ⚠ **离屏冒烟跑的是 fusion 样式，永远复现不了这个观感**，所以别指望看图发现，
    断言请直接查 ``buttonSymbols()``（见 ``smoke.py`` 的对应条目）。

    去掉按钮后：滚轮、上下方向键、直接输入照常可用（``NoButtons`` 只影响绘制，
    不改变键盘/滚轮行为）。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setButtonSymbols(QAbstractSpinBox.NoButtons)
