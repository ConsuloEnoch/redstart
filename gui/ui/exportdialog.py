"""导出对话框（M4-A）：把一批文献的全文导出成 Markdown。

三条设计取舍
------------

1. **用 ``show()`` 而不是 ``exec()``**。``exec()`` 会开一个嵌套事件循环，
   冒烟测试就没法在对话框开着的时候继续点按钮（代码停在那行不返回）。
   ``setModal(True) + show()`` 一样挡住父窗口，但调用方立刻返回，
   所以测试能拿到 ``win._export_dlg`` 驱动真实按钮。
2. **边跑边列文件**。``src/export.py`` 没有进度回调，但按「逐本调用」跑之后
   我们天然知道第几部 / 共几部，也能把已写出的文件名一条条打出来——
   这比假装有一个百分比进度条诚实得多。
3. **跑的时候不给关**（只能是「停止」）。定时器在轮询一个属于本对话框的
   状态对象，对话框一旦被销毁、下一次 ``_tick`` 就打到已删除的控件上。
   与其加防御，不如让它跑完/停止——这也是「取消 ≠ 中断」那条规矩的延续：
   停止是**这部跑完就停**，已写出的文件不删。
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QProgressBar, QPushButton, QVBoxLayout,
)

from ..core.exportjob import (
    ExportScope, ExportState, fmt_elapsed, fmt_eta, run_export,
)
from ..core.session import Session
from . import widgets as W
from .workers import make_task, submit

#: 进度轮询间隔（毫秒）——与导入页同为 5fps
TICK_MS = 200

#: 文件清单区的高度上限（导 20 部时不用滚太多次）
LOG_H = 200


class ExportDialog(QDialog):
    """导出范围回显 + 输出目录 + 真实进度 + 文件清单。"""

    status_message = Signal(str)

    def __init__(self, session: Session, scope: ExportScope,
                 parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self.scope = scope
        self._state: ExportState | None = None
        self._task = None
        self._out: str = ""
        self._logged = 0
        self._t0 = time.monotonic()

        self.setWindowTitle("导出史料文本")
        self.setMinimumWidth(600)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        root.addWidget(self._build_scope_card())
        root.addWidget(self._build_progress_card())
        root.addLayout(self._build_actions())

        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)

    # ---------- 界面 ----------

    def _build_scope_card(self) -> W.Card:
        card = W.Card()
        #: 范围标题留个引用：冒烟要断言「界面上写的是哪一批」，
        #: 从一个匿名 QLabel 里捞文本是捞不到的。
        self.lbl_scope = W.h2(self.scope.label)
        card.body.addWidget(self.lbl_scope)
        card.body.addWidget(W.hint(self.scope.note()))
        card.body.addWidget(W.rule())

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("输出目录"))
        self.out_edit = QLineEdit(str(self.session.library.export_dir()))
        self.out_edit.setToolTip("默认写到 <库>/export/，可以改成任意目录")
        row.addWidget(self.out_edit, 1)
        self.btn_pick = QPushButton("选择…")
        self.btn_pick.clicked.connect(self._pick_dir)
        row.addWidget(self.btn_pick)
        self.btn_open = QPushButton("打开目录")
        self.btn_open.setProperty("flat", True)
        self.btn_open.clicked.connect(self._open_dir)
        row.addWidget(self.btn_open)
        card.body.addLayout(row)

        card.body.addWidget(W.hint(
            "一部文献一个 .md：文件名 = 题名_d<史料 ID>.md，内含每页正文。"
            "只导已识别完成（ocr_status='done'）的页——没有可导页的文献会被跳过并单独列出。"))
        return card

    def _build_progress_card(self) -> W.Card:
        card = W.Card()
        self.lbl_phase = W.one_line(W.label("待开始"))
        self.lbl_phase.setWordWrap(True)
        card.body.addWidget(self.lbl_phase)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.bar.setFormat("待开始")
        card.body.addWidget(self.bar)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.lbl_doc = W.one_line(W.muted(""))
        row.addWidget(self.lbl_doc, 1)
        self.lbl_time = W.one_line(W.muted(""))
        row.addWidget(self.lbl_time)
        card.body.addLayout(row)

        self.log = QPlainTextEdit()
        self.log.setProperty("role", "log")
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(LOG_H)
        self.log.setPlaceholderText("导出的文件名会在这里逐条出现")
        card.body.addWidget(self.log)
        return card

    def _build_actions(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.lbl_note = W.hint("")
        row.addWidget(self.lbl_note, 1)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self._stop)
        row.addWidget(self.btn_stop)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setProperty("flat", True)
        self.btn_close.clicked.connect(self.close)
        row.addWidget(self.btn_close)
        self.btn_start = QPushButton("开始导出")
        self.btn_start.setProperty("accent", True)
        self.btn_start.clicked.connect(self._start)
        row.addWidget(self.btn_start)
        return row

    # ---------- 状态 ----------

    def is_running(self) -> bool:
        return self._task is not None

    def _set_note(self, text: str) -> None:
        self.lbl_note.setText(text)

    def _bar_state(self, state: str) -> None:
        self.bar.setProperty("state", state)
        # 属性选择器变了要重新 polish，否则 QSS 不重算（Qt 的已知行为）
        self.bar.style().unpolish(self.bar)
        self.bar.style().polish(self.bar)

    def _busy_ui(self, running: bool) -> None:
        self.btn_start.setEnabled(not running)
        self.btn_stop.setVisible(running)
        self.btn_stop.setEnabled(running)
        self.btn_close.setEnabled(not running)
        self.btn_pick.setEnabled(not running)
        self.out_edit.setEnabled(not running)

    # ---------- 目录 ----------

    def _pick_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "选择导出目录", self.out_edit.text().strip() or str(Path.home()))
        if chosen:
            self.out_edit.setText(chosen)

    def _open_dir(self) -> None:
        target = Path(self._out or self.out_edit.text().strip() or
                      self.session.library.export_dir())
        if not target.is_dir():
            self._set_note(f"目录还不存在：{target}（先导出一次）")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # ---------- 执行 ----------

    def _start(self) -> None:
        if self.is_running():
            return
        if self.session.busy.is_busy:
            self._set_note("库忙（正在导入 / 备份 / 恢复），等它结束再导出。")
            return
        out = self.out_edit.text().strip()
        if not out:
            self._set_note("先填一个输出目录。")
            return
        try:
            Path(out).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # 早失败：与其导 20 部之后报错，不如开跑前就告诉用户目录不可写
            self._set_note(f"目录建不出来或不可写：{exc}")
            return

        self._out = out
        self._logged = 0
        self._t0 = time.monotonic()
        self._state = ExportState()
        self._bar_state("")
        self.bar.setRange(0, 0)                       # 解析阶段：不定进度
        self.bar.setFormat("正在解析范围…")
        self.lbl_phase.setText("准备导出…")
        self.lbl_doc.setText("")
        self.lbl_time.setText("")
        self.log.clear()
        self._set_note("")
        self._busy_ui(True)

        task = make_task(run_export, self.session.library, self.scope,
                         out, self._state)
        self._task = task
        task.signals.done.connect(self._on_done)
        task.signals.failed.connect(self._on_failed)
        submit(task)
        self._timer.start(TICK_MS)

    def _stop(self) -> None:
        if self._state is None:
            return
        self._state.cancel_it()
        self.btn_stop.setEnabled(False)
        self.lbl_phase.setText("正在停止（当前这部写完就停，已写出的文件保留）…")

    def _tick(self) -> None:
        """读一次状态快照并刷新界面。

        **为什么是轮询而不是信号**：进度由后台线程写（``run_export`` 在自己的
        线程里调 ``state.doc()``）。与 M3 导入页同一条理由——``ExportState``
        本来就是「写者唯一、读多加锁」的形状，主线程 200ms 取一次快照最简单，
        少一个跨线程机制就少一类只在真机偶发的崩（见 README 坑 10）。
        """
        if self._state is None:
            return
        snap = self._state.snapshot()
        total = int(snap.get("total") or 0)
        done = int(snap.get("done") or 0)
        if snap.get("phase") == "loading":
            self.bar.setRange(0, 0)
            self.bar.setFormat("正在解析范围…")
        elif total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
            self.bar.setFormat(f"{done}/{total} 部")
        if snap.get("current"):
            self.lbl_doc.setText(f"正在导出：{snap['current']}")
        elapsed = self._state.elapsed()
        eta = fmt_eta(done, total, elapsed)
        self.lbl_time.setText(f"已用 {fmt_elapsed(elapsed)}" + (f" · {eta}" if eta else ""))
        self._flush_log()

    def _flush_log(self) -> None:
        """把新写出的文件名追加进清单（只追加一次）。"""
        if self._state is None:
            return
        files = self._state.snapshot().get("files") or []
        for path in files[self._logged:]:
            self.log.appendPlainText(Path(path).name)
        self._logged = len(files)

    # ---------- 收尾 ----------

    def _on_done(self, payload: object) -> None:
        res = dict(payload or {})                        # type: ignore[arg-type]
        self._flush_log()
        self._timer.stop()
        self._task = None
        self._busy_ui(False)
        self.btn_start.setText("再次导出")
        self.lbl_doc.setText("")

        files = res.get("files") or []
        missing = list(res.get("missing") or [])
        used = self._state.elapsed() if self._state else 0.0
        self.lbl_time.setText(f"用时 {fmt_elapsed(used)}")

        if res.get("cancelled"):
            self._bar_state("cancel")
            self.bar.setRange(0, 1)
            self.bar.setValue(0)
            self.bar.setFormat("已停止")
            self.lbl_phase.setText(
                f"已停止：已写出 {len(files)} 个文件（未删除，可在目录里看到）")
            self.status_message.emit(f"导出已停止，已写出 {len(files)} 个文件")
            return

        self._bar_state("done")
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        self.bar.setFormat("完成")
        msg = f"已导出 {len(files)} 个文件 → {self._out}"
        if missing:
            ids = "、".join(f"#{d}" for d in missing[:8])
            more = f" 等 {len(missing)} 部" if len(missing) > 8 else ""
            msg += f"；{ids}{more}没有已识别页，已跳过"
        self.lbl_phase.setText(msg)
        self.status_message.emit(f"导出完成：{len(files)} 个文件")

    def _on_failed(self, message: str) -> None:
        self._timer.stop()
        self._task = None
        self._busy_ui(False)
        self._bar_state("fail")
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.bar.setFormat("失败")
        self.lbl_phase.setText(f"导出失败：{message}")
        self.lbl_doc.setText("")
        self.status_message.emit(f"导出失败：{message}")

    def closeEvent(self, event) -> None:                 # noqa: N802 —— Qt 命名
        """跑着的时候「关闭」= 请求停止 + 隐藏，**不销毁**。

        销毁后定时器还在跑，下一次 ``_tick`` 会打到已删除的控件上；
        隐藏则让本对象活着把这一轮跑完（此时已不可能有界面交互）。
        """
        if self.is_running():
            self._stop()
            self.hide()
            event.ignore()
            return
        super().closeEvent(event)
