"""导入页：把 ``<库>/consume`` 里的文件批量入库，并**看着它跑**。

为什么这页是 M3 的核心（而不是「顺手加个按钮」）
-----------------------------------------------
``sk ingest`` 在 CLI 里是一跑几分钟到几小时的命令，用户唯一能看到的反馈是
rich 进度条。GUI 版本必须解决三件 CLI 天然不需要解决的事：

1. **界面不能冻** —— OCR 吃满 GPU 时窗口还得能拖、能翻全目、能搜。
   所以引擎构造（模型加载几十秒）与整段入库都在后台线程跑。
2. **进度要能被主线程读到** —— 进度回调是**后台线程**调用的。这里刻意
   **不用跨线程信号**：主线程用一个 200ms 的 ``QTimer`` 去读
   ``IngestState.snapshot()``（内部加锁）。理由写在 ``_tick`` 上方。
3. **能停** —— 页级精确取消（``CancelToken``）；已入库的页保留，重跑即续传。

界面只做三件事：**说清文件放哪、说清要跑多久、跑的时候让人看得见**。
"""
from __future__ import annotations

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QLabel, QPlainTextEdit,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from ..core.importjob import MAX_WORKERS, IngestState, fmt_eta, run_ingest
from ..core.session import Session
from . import widgets as W
from .workers import make_task, submit

#: 进度轮询间隔（毫秒）。5fps 足够让进度条看起来是连续走的，
#: 又不至于为了画一条进度条把主线程占满。
TICK_MS = 200

#: 预检明细最多展示多少行（再多就让用户去 consume 目录自己翻）
DETAIL_ROWS = 200

PREFLIGHT_COLUMNS = ("单元", "文件", "状态")


class ImportPage(QWidget):
    """导入与导入监控。"""

    status_message = Signal(str)
    data_changed = Signal(str)      # 导入确实改了库 → shell 失效缓存并刷统计

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._loaded = False
        self._preflight_task = None
        self._task = None
        self._state: IngestState | None = None
        self._running = False
        self._last_note_seq = 0
        self._busy_sub = None

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(10)

        # ---------- 标题行 ----------
        head = QHBoxLayout()
        head.addWidget(W.h1("导入"))
        head.addWidget(W.spacer())
        self.btn_preflight = QPushButton("刷新预检")
        self.btn_preflight.setProperty("flat", True)
        self.btn_preflight.clicked.connect(lambda: self.run_preflight(force=True))
        head.addWidget(self.btn_preflight)
        box.addLayout(head)

        # ---------- 待入库目录 ----------
        self.consume_card = W.Card()
        self.consume_card.body.addWidget(W.card_title("待入库目录"))
        row = QHBoxLayout()
        self.lbl_consume = W.mono("")
        row.addWidget(self.lbl_consume, 1)
        self.btn_open = QPushButton("打开目录")
        self.btn_open.setProperty("flat", True)
        self.btn_open.clicked.connect(self._open_consume)
        row.addWidget(self.btn_open)
        self.consume_card.body.addLayout(row)
        self.consume_card.body.addWidget(W.hint(
            "把 PDF / 图片 / txt / docx 放进 consume 目录，然后点「开始导入」。"
            "导入是幂等的：重复文件按内容指纹跳过；原件会被**移动**到 storage/，"
            "所以跑完后 consume 会空 —— 这是正常的。中断过的史料下次点「开始导入」"
            "就会自动接着跑完剩下的页（consume 空着也会续传）。"))
        box.addWidget(self.consume_card)

        # ---------- 预检报告 ----------
        self.rep_card = W.Card()
        self.rep_card.body.addWidget(W.card_title("预检报告"))
        self.rep_line = W.mono("尚未预检")
        self.rep_card.body.addWidget(self.rep_line)
        self.rep_hw = W.muted("")
        self.rep_card.body.addWidget(self.rep_hw)
        self.rep_warn = QVBoxLayout()
        self.rep_warn.setSpacing(2)
        self.rep_card.body.addLayout(self.rep_warn)

        self.detail = QTableWidget(0, len(PREFLIGHT_COLUMNS))
        self.detail.setHorizontalHeaderLabels(list(PREFLIGHT_COLUMNS))
        self.detail.verticalHeader().setVisible(False)
        self.detail.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.detail.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.detail.setColumnWidth(0, 240)
        self.detail.setColumnWidth(1, 520)
        self.detail.setColumnWidth(2, 90)
        self.detail.setMaximumHeight(150)
        self.rep_card.body.addWidget(self.detail)
        self.rep_trunc = W.hint("")
        self.rep_card.body.addWidget(self.rep_trunc)
        box.addWidget(self.rep_card)

        # ---------- 导入控制 + 进度 ----------
        self.run_card = W.Card()
        ctl = QHBoxLayout()
        ctl.setSpacing(8)
        ctl.addWidget(QLabel("OCR 引擎"))
        self.engine = QComboBox()
        for key, desc in self.session.library.engine_names():
            self.engine.addItem(key, key)
        self.engine.setToolTip(
            "ppocr 真引擎（首次使用需下载模型）；mock 是纯 Python 假引擎，"
            "用于无 GPU 环境与冒烟测试。")
        ctl.addWidget(self.engine)
        ctl.addWidget(QLabel("并发路数"))
        self.workers = QComboBox()
        for n in range(1, MAX_WORKERS + 1):
            self.workers.addItem("串行（1 路）" if n == 1 else f"{n} 路", n)
        self.workers.setToolTip(
            "每路常驻一个独立 OCR 引擎实例（Paddle 预测器非线程安全，必须各占一份）。\n"
            "路数越多越吃显存：8GB 显存建议 ≤3，4 路以上通常不涨吞吐。\n"
            "停止是页级精确的——已派发给 worker 的页会做完再停，已入库的页保留。")
        ctl.addWidget(self.workers)
        self.btn_start = QPushButton("开始导入")
        self.btn_start.setProperty("accent", True)
        self.btn_start.clicked.connect(self._start)
        ctl.addWidget(self.btn_start)
        self.btn_cancel = QPushButton("停止")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.setToolTip(
            "页级精确停止：当前页或已派发给 worker 的页会做完，已入库的页保留，"
            "重跑即续传。不会回滚已写入的内容。")
        self.btn_cancel.clicked.connect(self._cancel)
        ctl.addWidget(self.btn_cancel)
        ctl.addWidget(W.spacer())
        self.lbl_phase = W.muted("就绪")
        ctl.addWidget(self.lbl_phase)
        self.run_card.body.addLayout(ctl)

        self.bar_main = QProgressBar()
        self.bar_main.setFixedHeight(16)
        self.bar_main.setRange(0, 1)
        self.bar_main.setValue(0)
        self.bar_main.setTextVisible(True)
        self.run_card.body.addWidget(self.bar_main)

        self.bar_doc = QProgressBar()
        self.bar_doc.setFixedHeight(12)
        self.bar_doc.setRange(0, 1)
        self.bar_doc.setValue(0)
        self.bar_doc.setVisible(False)
        self.run_card.body.addWidget(self.bar_doc)

        self.lbl_time = W.muted("")
        self.run_card.body.addWidget(self.lbl_time)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setProperty("role", "log")
        self.log.setMaximumHeight(120)
        self.log.setPlaceholderText("导入日志（预检 / 入库 / 跳过 / 失败）会实时出现在这里")
        self.run_card.body.addWidget(self.log)
        box.addWidget(self.run_card)
        box.addStretch(1)

        # ---------- 轮询计时器 ----------
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)

        self._busy_sub = self.session.busy.subscribe(self._on_busy)
        self._sync_path()

    # ---------- 库 / 闸门 ----------

    def rebind_busy(self) -> None:
        """换库后重挂「库忙」订阅。

        旧订阅挂在旧 Library 的 gate 上，而旧 gate 已随旧 Library 一起废弃，
        没有东西要退订 —— 直接在新 gate 上重挂即可（订阅时会立刻回调一次，
        界面状态当场对齐）。
        """
        self._busy_sub = self.session.busy.subscribe(self._on_busy)
        self._sync_path()
        self.engine.clear()
        for key, _desc in self.session.library.engine_names():
            self.engine.addItem(key, key)

    def _sync_path(self) -> None:
        self.lbl_consume.setText(str(self.session.library.consume_dir()))

    def _on_busy(self, busy: bool, reason: str) -> None:
        """别人的独占操作在跑时，导入入口要让路（库忙时按钮点下去只会撞锁）。"""
        if busy and not self._running:
            self.btn_start.setEnabled(False)
            self.btn_preflight.setEnabled(False)
            self.lbl_phase.setText(f"库忙（{reason}）—— 导入入口已禁用")
        elif not self._running:
            self.btn_start.setEnabled(True)
            self.btn_preflight.setEnabled(True)
            self.lbl_phase.setText("就绪")

    # ---------- 预检 ----------

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self._loaded = True
            self.run_preflight()

    def run_preflight(self, *, force: bool = False) -> None:
        if self._running or self._preflight_task is not None:
            return
        if not force and not self._loaded:
            return
        self._loaded = True
        self.btn_preflight.setEnabled(False)
        self.rep_line.setText("正在预检（要给每个文件算一次内容指纹，大文件需数秒）…")
        self.status_message.emit("正在预检 consume 目录…")
        task = make_task(self.session.library.preflight)
        self._preflight_task = task
        task.signals.done.connect(self._on_preflight)
        task.signals.failed.connect(self._on_preflight_failed)
        submit(task)

    def _on_preflight(self, data: object) -> None:
        self._preflight_task = None
        self.btn_preflight.setEnabled(True)
        d = dict(data or {})                            # type: ignore[arg-type]
        self._fill_preflight(d)

    def _on_preflight_failed(self, message: str) -> None:
        self._preflight_task = None
        self.btn_preflight.setEnabled(True)
        self.rep_line.setText(f"预检失败：{message}")
        self.status_message.emit(f"预检失败：{message}")

    def _fill_preflight(self, d: dict) -> None:
        from src.estimate import fmt_duration

        self.rep_line.setText(
            f"新增 {d.get('new', 0)} / 重复 {d.get('duplicate', 0)} / "
            f"不支持 {d.get('unsupported', 0)} / "
            f"库内待续传页 {d.get('pending_pages_in_library', 0)}")
        dev = d.get("device", "?")
        speed = d.get("speed_ms_per_page") or 0
        src_note = (f"实测速度 {speed:.0f}ms/页（本库近 {d.get('speed_samples', 0)} 页均值）"
                    if d.get("speed_measured")
                    else f"经验速度 {speed:.0f}ms/页（本库无实测记录）")
        self.rep_hw.setText(
            f"新增约 {d.get('est_pages', 0)} 页 · 预计耗时 "
            f"{fmt_duration(d.get('est_seconds', 0))} · 设备 {dev} · {src_note} · "
            f"磁盘剩余 {(d.get('disk_free') or 0) / 1024 ** 3:.1f}GB")

        W.clear_layout(self.rep_warn)
        for w in d.get("warnings", []):
            lab = W.label("⚠ " + w, role="warn")
            lab.setWordWrap(True)
            self.rep_warn.addWidget(lab)

        rows: list[tuple[str, str, str]] = []
        for item in d.get("new_files", []):
            rows.append((item["unit"], item["path"], "新增"))
        for item in d.get("dup_files", []):
            rows.append((item["unit"], item["path"], "重复"))
        for item in d.get("unsupported_files", []):
            rows.append((item["unit"], item["path"], "不支持"))
        self.detail.setRowCount(len(rows))
        for r, (unit, path, status) in enumerate(rows):
            for c, text in enumerate((unit, path, status)):
                self.detail.setItem(r, c, QTableWidgetItem(text))
        hidden = d.get("truncated", 0)
        self.rep_trunc.setText(
            f"（仅列出前 {DETAIL_ROWS} 条，另有 {hidden} 条新增文件未列出）"
            if hidden else "")
        self.status_message.emit(
            f"预检完成：新增 {d.get('new', 0)} · 重复 {d.get('duplicate', 0)} · "
            f"预计 {fmt_duration(d.get('est_seconds', 0))}")

    # ---------- 导入 ----------

    def _start(self) -> None:
        if self._running:
            return
        engine_key = self.engine.currentData() or "ppocr"
        workers = int(self.workers.currentData() or 1)
        state = IngestState(engine=engine_key, label="导入")
        self._state = state
        self._running = True
        self._last_note_seq = 0
        self.log.clear()
        self.bar_main.setProperty("state", "run")
        self.bar_doc.setVisible(False)
        self.engine.setEnabled(False)
        self.workers.setEnabled(False)
        self.btn_start.setEnabled(False)
        self.btn_preflight.setEnabled(False)
        self.btn_cancel.setEnabled(True)

        # 闸门必须**主线程**进（enter 会直连回调订阅者），完成回调里再 leave
        self.session.busy.enter("导入中")
        mode = "串行" if workers == 1 else f"并发 {workers} 路"
        self.status_message.emit(f"开始导入（{engine_key}，{mode}）…")

        task = make_task(run_ingest, self.session.library.root,
                         engine_name=engine_key, state=state, workers=workers)
        self._task = task
        task.signals.done.connect(self._on_done)
        task.signals.failed.connect(self._on_failed)
        submit(task)
        self._timer.start()
        self._tick()

    def _cancel(self) -> None:
        if not self._running or self._state is None:
            return
        self._state.request_cancel()
        self.btn_cancel.setEnabled(False)
        self.status_message.emit("已请求停止：当前页跑完即停，已入库的页保留")

    def _finish_ui(self) -> None:
        """收尾：停轮询、放闸门、按钮复位（成功 / 失败 / 取消三条路径共用）。"""
        self._timer.stop()
        self._running = False
        self.engine.setEnabled(True)
        self.workers.setEnabled(True)
        self.btn_start.setEnabled(True)
        self.btn_preflight.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.session.busy.leave()

    def _on_done(self, result: object) -> None:
        snap = self._state.snapshot() if self._state else {}
        self._finish_ui()
        self._render(snap)
        res = dict(result or {})                        # type: ignore[arg-type]
        if res.get("cancelled"):
            self._set_bar_state("cancel")
            self.lbl_phase.setText("已停止（已入库的页保留，重跑即续传）")
            self.status_message.emit("导入已停止：已入库的页保留，重跑即续传")
        elif res.get("failed") or res.get("failed_pages"):
            self._set_bar_state("partial")
            self.lbl_phase.setText(
                f"部分完成：文件失败 {res.get('failed', 0)} · "
                f"页面失败 {res.get('failed_pages', 0)} · "
                f"成功处理 {res.get('processed', 0) - res.get('failed_pages', 0)} 页")
            self.status_message.emit("导入部分完成：请查看失败页和作业明细")
        else:
            self._set_bar_state("done")
            self.lbl_phase.setText(
                f"完成：入库 {res.get('files_in', 0)} 个文件 · "
                f"史料 {res.get('docs', 0)} 部 · 跳过重复 {res.get('skip_dup', 0)} · "
                f"文件失败 {res.get('failed', 0)} · 页面失败 {res.get('failed_pages', 0)}")
            self.status_message.emit("导入完成")
        # 库内容变了：让 shell 失效缓存、重取统计（不然全目还是旧的）
        self.data_changed.emit("导入结束，已刷新统计")
        self.run_preflight(force=True)

    def _on_failed(self, message: str) -> None:
        snap = self._state.snapshot() if self._state else {}
        self._finish_ui()
        self._render(snap)
        self._set_bar_state("fail")
        self.lbl_phase.setText(f"失败：{message}")
        self.status_message.emit(f"导入失败：{message}")
        self.data_changed.emit("导入失败但可能已部分入库，已刷新统计")

    def _set_bar_state(self, state: str) -> None:
        self.bar_main.setProperty("state", state)
        # 属性选择器变了要重新 polish，否则 QSS 不重算（Qt 的已知行为）
        self.bar_main.style().unpolish(self.bar_main)
        self.bar_main.style().polish(self.bar_main)

    # ---------- 进度轮询 ----------

    def _tick(self) -> None:
        """读一次状态快照并刷新界面。

        **为什么是轮询而不是信号**：进度回调由**后台线程**触发（ingest 在自己的
        线程里调 ``page_done()``）。Qt 允许跨线程发信号，但代价是要处理节流、
        连接类型、以及「接收方已析构」；而 ``IngestState`` 本来就是
        「写者唯一、读多加锁」的形状，主线程 200ms 取一次快照最简单也最不容易
        出错 —— 少一个跨线程机制，就少一类只在真机上偶发的崩。
        """
        if self._state is None:
            return
        self._render(self._state.snapshot())

    def _render(self, snap: dict) -> None:
        if not snap:
            return
        total = snap.get("pages_total") or 0
        done = snap.get("pages_done") or 0
        if total > 0:
            self.bar_main.setRange(0, total)
            self.bar_main.setValue(done)
            self.bar_main.setFormat(f"{done}/{total} 页  (%p%)")
        else:
            # 总量未知（还没开始 / 纯续传）：不定长条，别假装知道分母
            self.bar_main.setRange(0, 0)
            self.bar_main.setFormat("准备中…")

        doc_total = snap.get("doc_total") or 0
        if doc_total > 0:
            self.bar_doc.setVisible(True)
            self.bar_doc.setRange(0, doc_total)
            self.bar_doc.setValue(snap.get("doc_done") or 0)
            self.bar_doc.setFormat(
                f"{snap.get('doc_title', '')}  {snap.get('doc_done', 0)}/{doc_total} 页")
        else:
            self.bar_doc.setVisible(False)

        units_total = snap.get("units_total") or 0
        unit_txt = (f"单元 {snap.get('units_done', 0)}/{units_total}"
                    if units_total else "")
        self.lbl_time.setText(
            " · ".join(x for x in (
                unit_txt,
                fmt_eta(snap.get("eta")),
                f"已用 {_fmt_elapsed(snap.get('elapsed') or 0)}",
                f"引擎 {snap.get('engine') or '?'}",
            ) if x))

        # 阶段文案：后台线程也会改状态（加载引擎 / 已请求取消），这里统一回显
        phase = snap.get("phase")
        if self._running or phase in ("loading", "running"):
            if snap.get("cancelling"):
                self.lbl_phase.setText("正在停止（当前页跑完后停）")
            elif phase == "loading":
                self.lbl_phase.setText("正在加载 OCR 引擎…")
            else:
                self.lbl_phase.setText(f"导入中 · {snap.get('unit_title') or '预检扫描'}")
            self.session.busy.set_reason(f"导入中 · {snap.get('unit_title') or '预检扫描'}")

        seq = snap.get("note_seq") or 0
        notes = snap.get("notes") or []
        if seq != self._last_note_seq:
            gap = seq - self._last_note_seq
            if 0 < gap <= len(notes):
                for line in notes[-gap:]:
                    self.log.appendPlainText(line)
            else:                                       # 断档（首帧/重置）：整段重画
                self.log.setPlainText("\n".join(notes))
            self._last_note_seq = seq
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())

    # ---------- 杂项 ----------

    def _open_consume(self) -> None:
        path = self.session.library.consume_dir()
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def _fmt_elapsed(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} 秒"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} 分 {s} 秒"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m} 分"
