"""作业页：批量作业的进度与明细（``sk job list`` / ``sk job status`` 的界面版）。

为什么值得单开一页：导入跑挂了、跑到一半断电、或者「昨天那个作业到底入了多少」，
在 CLI 里要敲两条命令加一个 ID 才能问清楚。GUI 里这是**一屏就能看完**的东西，
而且它是「导入」页的**事后账本** —— 导入页只管这一次跑得怎么样，
作业页管历史上每一次。

页面上有一条容易误解的边界，界面上必须写清楚：
**这里的「取消」是给作业记录打标记（补记 / 纠错），不是中断正在跑的 OCR。**
真要停下正在跑的那次，得去「导入」页点「取消」。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import theme
from ..core.session import Session
from . import widgets as W
from .workers import make_task, submit

#: 作业状态 → 界面文案
JOB_STATUS = {
    "pending": "待运行", "running": "进行中", "done": "已完成",
    "partial": "部分完成", "cancelled": "已取消", "failed": "失败",
}
#: 明细条目状态 → 界面文案
ITEM_STATUS = {
    "pending": "待办", "running": "进行中", "done": "完成",
    "skipped": "跳过", "failed": "失败",
}

JOB_COLUMNS: tuple[tuple[str, int], ...] = (
    ("ID", 50), ("类型", 70), ("状态", 70), ("引擎", 190),
    ("总量", 55), ("完成", 55), ("跳过", 55), ("失败", 55),
    ("创建时间", 140), ("结束时间", 140),
)
ITEM_COLUMNS: tuple[tuple[str, int], ...] = (
    ("状态", 70), ("文件", 520), ("史料", 80), ("备注", 260),
)

#: 有作业在跑时的自动刷新间隔（毫秒）——进度条不动很难判断是「卡住」还是「在跑」
AUTO_MS = 2000


def _status_color(status: str) -> str | None:
    """状态文本取色：成功绿 / 失败朱砂 / 进行中朱砂 / 其余中性。

    **不用 ✓ ✗ 这类符号**：中文字体里经常缺字，会渲染成方块（M1 的老教训）。
    """
    if status == "done":
        return theme.PALETTE["ok"]
    if status in ("failed",):
        return theme.PALETTE["zhu"]
    if status in ("running", "partial", "cancelled"):
        return theme.PALETTE["warn"] if status in ("partial", "cancelled") else theme.PALETTE["zhu"]
    return None


class JobsPage(QWidget):
    """作业列表 + 明细。"""

    status_message = Signal(str)
    open_doc = Signal(int, object)      # 双击明细跳阅览

    def __init__(self, session: Session | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._loaded = False
        self._list_task = None
        self._detail_task = None
        self._jobs: list[dict] = []
        self._current: int | None = None
        self._has_running = False

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(W.h1("作业"))
        head.addWidget(W.spacer())
        self.lbl_hint = W.muted("")
        head.addWidget(self.lbl_hint)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setProperty("flat", True)
        self.btn_refresh.clicked.connect(lambda: self.reload(force=True))
        head.addWidget(self.btn_refresh)
        self.btn_cancel = QPushButton("标记取消")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel_job)
        head.addWidget(self.btn_cancel)
        box.addLayout(head)

        self.jobs_card = W.Card()
        self.jobs_card.body.addWidget(W.card_title("作业列表"))
        self.table = QTableWidget(0, len(JOB_COLUMNS))
        self.table.setHorizontalHeaderLabels([c[0] for c in JOB_COLUMNS])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        for i, (_name, width) in enumerate(JOB_COLUMNS):
            self.table.setColumnWidth(i, width)
        self.table.setMaximumHeight(220)
        self.table.itemSelectionChanged.connect(self._on_pick)
        self.jobs_card.body.addWidget(self.table)
        box.addWidget(self.jobs_card)

        self.detail_card = W.Card()
        self.detail_card.body.addWidget(W.card_title("作业明细"))
        self.detail_title = W.muted("选中一条作业查看明细")
        self.detail_card.body.addWidget(self.detail_title)
        self.items = QTableWidget(0, len(ITEM_COLUMNS))
        self.items.setHorizontalHeaderLabels([c[0] for c in ITEM_COLUMNS])
        self.items.verticalHeader().setVisible(False)
        self.items.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.items.setSelectionBehavior(QAbstractItemView.SelectRows)
        for i, (_name, width) in enumerate(ITEM_COLUMNS):
            self.items.setColumnWidth(i, width)
        self.items.setMaximumHeight(230)
        self.items.cellDoubleClicked.connect(self._on_item_dbl)
        self.detail_card.body.addWidget(self.items)
        self.detail_card.body.addWidget(W.hint(
            "双击明细行可跳到对应史料。这里的「标记取消」只是给作业记录改状态"
            "（补记 / 纠错）——**不会中断正在跑的 OCR**；要停正在跑的那次，"
            "请到「导入」页点「取消」。"))
        box.addWidget(self.detail_card)
        box.addStretch(1)

        self._auto = QTimer(self)
        self._auto.setInterval(AUTO_MS)
        self._auto.timeout.connect(self._auto_tick)

    # ---------- 加载 ----------

    def rebind(self, session: Session) -> None:
        self.session = session
        self._loaded = False
        self._current = None
        self._jobs = []
        self.table.setRowCount(0)
        self.items.setRowCount(0)
        self.detail_title.setText("选中一条作业查看明细")

    def ensure_loaded(self, *, force: bool = False) -> None:
        if self._loaded and not force:
            return
        self._loaded = True
        self.reload()

    def reload(self, *, force: bool = False) -> None:
        if self.session is None or self._list_task is not None:
            return
        del force
        self.lbl_hint.setText("读取作业…")
        task = make_task(self.session.library.jobs, 80)
        self._list_task = task
        task.signals.done.connect(self._on_jobs)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_jobs(self, data: object) -> None:
        self._list_task = None
        rows = list(data or [])                         # type: ignore[arg-type]
        self._jobs = rows
        self._has_running = any(r.get("status") == "running" for r in rows)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            status = str(row.get("status") or "")
            cells = [
                str(row.get("id", "")), str(row.get("kind", "")),
                JOB_STATUS.get(status, status),
                str(row.get("engine") or "—"),
                str(row.get("total_items", "")), str(row.get("done_items", "")),
                str(row.get("skipped_items", "")), str(row.get("failed_items", "")),
                str(row.get("created_at") or ""), str(row.get("finished_at") or "—"),
            ]
            color = _status_color(status)
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 2 and color:
                    item.setForeground(QColor(color))
                self.table.setItem(r, c, item)
            # 状态列用样式着色（QTableWidgetItem 的 setForeground 在 QSS 下不稳，
            # 这里用字体加粗 + 文案已经足够区分；颜色留给徽章类控件）
            if status == "running":
                for c in range(len(cells)):
                    it = self.table.item(r, c)
                    if it is not None:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
        self.lbl_hint.setText(
            f"共 {len(rows)} 条" + ("（有作业在进行中，正在自动刷新）" if self._has_running else ""))
        if self._has_running:
            self._auto.start()
        else:
            self._auto.stop()
        # 保持选中（刷新不该把用户的选中弄丢）
        if self._current is not None:
            for r, row in enumerate(rows):
                if row.get("id") == self._current:
                    self.table.selectRow(r)
                    break

    def _on_failed(self, message: str) -> None:
        self._list_task = None
        self._detail_task = None
        self.lbl_hint.setText(f"读取失败：{message}")
        self.status_message.emit(f"作业读取失败：{message}")

    def _auto_tick(self) -> None:
        """只在「确实有作业在跑」时自动刷新（否则白读库）。"""
        if not self._has_running or not self.isVisible():
            return
        if self._list_task is not None:
            return
        self.reload()

    # ---------- 明细 ----------

    def _on_pick(self) -> None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return
        r = rows[0].row()
        if r >= len(self._jobs):
            return
        job = self._jobs[r]
        job_id = int(job.get("id"))
        self._current = job_id
        self.btn_cancel.setEnabled(str(job.get("status")) in ("pending", "running"))
        if self._detail_task is not None:
            return
        self.detail_title.setText(f"作业 #{job_id} 明细（读取中…）")
        task = make_task(self.session.library.job_items, job_id)
        self._detail_task = task
        task.signals.done.connect(lambda items, jid=job_id: self._on_items(jid, items))
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_items(self, job_id: int, data: object) -> None:
        self._detail_task = None
        rows = list(data or [])                         # type: ignore[arg-type]
        self.detail_title.setText(f"作业 #{job_id} 明细（{len(rows)} 条）")
        self.items.setRowCount(len(rows))
        for r, row in enumerate(rows):
            status = str(row.get("status") or "")
            doc = row.get("document_id")
            note = row.get("reason") or row.get("error") or ""
            cells = [
                ITEM_STATUS.get(status, status),
                str(row.get("item_path") or ""),
                f"#{doc}" if doc else "—",
                str(note),
            ]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 2 and doc:
                    item.setData(Qt.UserRole, int(doc))
                self.items.setItem(r, c, item)

    def _on_item_dbl(self, row: int, _col: int) -> None:
        holder = self.items.item(row, 2)
        if holder is None:
            return
        doc_id = holder.data(Qt.UserRole)
        if doc_id:
            self.open_doc.emit(int(doc_id), None)

    # ---------- 动作 ----------

    def _cancel_job(self) -> None:
        if self.session is None or self._current is None:
            return
        result = self.session.library.cancel_job(self._current)
        if result.get("cancelled"):
            self.lbl_hint.setText(
                f"作业 #{self._current} 已标记为已取消（若它此刻真在跑，"
                f"请到「导入」页点取消才能真停下来）")
            self.status_message.emit(f"作业 #{self._current} 已标记取消")
            self.reload(force=True)
        else:
            self.lbl_hint.setText(result.get("reason") or "无法取消")
            self.status_message.emit(result.get("reason") or "无法取消")
