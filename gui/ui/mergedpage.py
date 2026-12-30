"""合并页薄壳：一个顶级导航项里装若干子页。

为什么需要它：这一版信息架构把两对页面合了起来 ——

* **全目 / 检索**：它们本是同一件事的两面。当前**加圈定的唯一入口在全目页**
  （``catalogpage`` 的「圈定所选」），而圈定只在检索页生效（由 shell 转手塞进
  ``SearchPage``）。合成一页后，「在书目里圈定 → 切到检索子页在原圈内搜」
  变成一次页签切换，范围条就在上面，不会看不出自己圈了什么。
* **导入 / 作业**：同一条流水线的两端（导入管这趟跑得怎样，作业管历史每一次）。

设计口径：

* **只做壳，内层页一行不改**：内层仍是原来的 ``SearchPage`` / ``CatalogPage`` /
  ``ImportPage`` / ``JobsPage``。shell 照旧持有 ``page_search`` / ``page_catalog``
  这些属性、照旧直接连它们的信号 —— 合并这件事对既有接线与冒烟是零影响。
* ``show_sub`` **必须同时设子页签与栈下标**：``QButtonGroup`` 有「设成当前项就
  不发信号」的行为（M4-A 踩过的同族问题），指望信号驱动栈会漏掉切换。
* ``sub_changed`` **只在用户点页签时发**，由 shell 接去触发内层页的
  ``ensure_loaded``；程序化 ``show_sub`` 默认不发（否则换库等场景会白绕一圈）。
"""
from __future__ import annotations

from typing import Iterable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from . import widgets as W


class MergedPage(QWidget):
    """壳：``SubNav``（子页签）+ ``QStackedWidget``（子页）。"""

    sub_changed = Signal(str)

    def __init__(self, items: Iterable[tuple[str, str]],
                 pages: dict[str, QWidget],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        items = list(items)
        self._pages = dict(pages)
        self._order = [key for key, _ in items]
        missing = [k for k in self._order if k not in self._pages]
        if missing:
            raise ValueError(f"子页缺实现：{missing}")

        # 壳自己不留边距：内层页（SearchPage / CatalogPage…）各自带了 (16,12,16,12)，
        # 壳再加一层就成双层留白。子页签单独套一层左右对齐到 16px。
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        nav_wrap = QWidget()
        nrow = QHBoxLayout(nav_wrap)
        nrow.setContentsMargins(16, 10, 16, 0)
        nrow.setSpacing(0)
        self.subnav = W.SubNav(items)
        self.subnav.changed.connect(self._on_sub)
        nrow.addWidget(self.subnav)
        box.addWidget(nav_wrap)

        self.stack = QStackedWidget()
        for key in self._order:
            self.stack.addWidget(self._pages[key])
        box.addWidget(self.stack, 1)

    # ---------- 查询 ----------

    def page(self, key: str) -> QWidget:
        """取内层页（shell 用它挂 ``page_search`` 之类的属性）。"""
        return self._pages[key]

    def current_sub(self) -> str:
        return self.subnav.current()

    def sub_keys(self) -> list[str]:
        return list(self._order)

    # ---------- 切换 ----------

    def show_sub(self, key: str, *, emit: bool = False) -> None:
        """切子页：**页签与栈一起设**（不能只设一边指望信号）。"""
        if key not in self._pages:
            return
        self.subnav.set_current(key, emit=False)
        self.stack.setCurrentIndex(self._order.index(key))
        if emit:
            self.sub_changed.emit(key)

    def _on_sub(self, key: str) -> None:
        """用户点了子页签。"""
        self.stack.setCurrentIndex(self._order.index(key))
        self.sub_changed.emit(key)
