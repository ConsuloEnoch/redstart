"""库信息页：只读的库体检 + 备份/恢复。

M1 放这一页的理由很实际——**元数据是假的这件事必须在界面上看得见**。
开发字段检索时给 19 部填了 ``meta_source='lab-fake'`` 的伪造数据，
不摆在显眼处，早晚会带着假数据去做演示或产出。

FTS 一致性检查是这里唯一会「真算」的只读动作（``fts_check`` 执行
``INSERT INTO pages_fts(pages_fts) VALUES('integrity-check')``）。

M3 把**备份 / 恢复**也放进这页，理由同样是「它属于库本身，不属于某一次业务」：
备份跑 ``wal_checkpoint(TRUNCATE)``、恢复要删主库文件，两者都与任何写入**排他**，
是全库级别的动作，和「库体检」放在一起在语义上最顺（也省得再开第六个页面）。
"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QGridLayout, QHBoxLayout, QLabel, QMessageBox,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from .. import theme
from ..core.importjob import IngestState
from ..core.session import Session
from . import widgets as W
from .workers import make_task, submit

#: 元数据可信来源（不在此列且非空 → 试验数据）
META_REAL = {"manual", "user", "bookmeta"}

#: 备份进度轮询间隔（毫秒）
TICK_MS = 200

SNAP_COLUMNS: tuple[tuple[str, int], ...] = (
    ("创建时间", 150), ("大小", 90), ("史料", 60), ("页", 70),
    ("schema", 70), ("备注", 200), ("文件", 260),
)


class InfoPage(QWidget):
    """库信息与体检。"""

    status_message = Signal(str)
    data_changed = Signal(str)          # 恢复完成 → 全库都变了，shell 要整体重载

    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._loaded = False
        self._snap_task = None
        self._op_task = None            # 备份 / 恢复任务
        self._op_state: IngestState | None = None
        self._snaps: list[dict] = []
        self._busy_sub = None

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(12)

        head = QHBoxLayout()
        head.addWidget(W.h1("库信息"))
        head.addWidget(W.spacer())
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setProperty("flat", True)
        self.btn_refresh.clicked.connect(lambda: self.ensure_loaded(force=True))
        head.addWidget(self.btn_refresh)
        self.btn_fts = QPushButton("FTS 一致性检查")
        self.btn_fts.clicked.connect(self._check_fts)
        head.addWidget(self.btn_fts)
        box.addLayout(head)

        self.grid_card = W.Card()
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(26)
        self.grid.setVerticalSpacing(8)
        self.grid_card.body.addLayout(self.grid)
        box.addWidget(self.grid_card)

        self.meta_card = W.Card()
        self.meta_card.body.addWidget(W.card_title("元数据来源"))
        self.meta_note = W.hint("")
        self.meta_card.body.addWidget(self.meta_note)
        self.meta_rows = QVBoxLayout()
        self.meta_rows.setSpacing(2)
        self.meta_card.body.addLayout(self.meta_rows)
        box.addWidget(self.meta_card)

        self.backup_card = W.Card()
        head_b = QHBoxLayout()
        head_b.addWidget(W.card_title("备份与恢复"))
        head_b.addWidget(W.spacer())
        self.btn_backup = QPushButton("立即备份")
        self.btn_backup.setProperty("accent", True)
        self.btn_backup.clicked.connect(self._do_backup)
        head_b.addWidget(self.btn_backup)
        self.btn_restore = QPushButton("恢复所选快照")
        self.btn_restore.setEnabled(False)
        self.btn_restore.clicked.connect(self._do_restore)
        head_b.addWidget(self.btn_restore)
        self.btn_open_backups = QPushButton("打开备份目录")
        self.btn_open_backups.setProperty("flat", True)
        self.btn_open_backups.clicked.connect(self._open_backups)
        head_b.addWidget(self.btn_open_backups)
        self.backup_card.body.addLayout(head_b)

        self.bak_bar = QProgressBar()
        self.bak_bar.setFixedHeight(14)
        self.bak_bar.setRange(0, 1)
        self.bak_bar.setValue(0)
        self.bak_bar.setVisible(False)
        self.backup_card.body.addWidget(self.bak_bar)
        self.bak_note = W.muted("")
        self.backup_card.body.addWidget(self.bak_note)
        #: 非库忙状态下的常规文案（库忙提示退出后要复位成它，否则「库忙…」会滞留）
        self._bak_neutral = "尚无快照。点「立即备份」生成第一个。"

        self.snap_table = QTableWidget(0, len(SNAP_COLUMNS))
        self.snap_table.setHorizontalHeaderLabels([c[0] for c in SNAP_COLUMNS])
        self.snap_table.verticalHeader().setVisible(False)
        self.snap_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.snap_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.snap_table.setSelectionMode(QAbstractItemView.SingleSelection)
        for i, (_n, width) in enumerate(SNAP_COLUMNS):
            self.snap_table.setColumnWidth(i, width)
        self.snap_table.setMaximumHeight(150)
        self.snap_table.itemSelectionChanged.connect(self._on_snap_pick)
        self.backup_card.body.addWidget(self.snap_table)
        self.backup_card.body.addWidget(W.hint(
            "快照 = library.sqlite3 + storage/ + migrations/ 打成一个 zip，"
            "自包含、可异机恢复。恢复会**覆盖当前库**（并自动先做一次"
            "「恢复前备份」放在 backups/pre_restore/），所以选错快照也不会一去不回。"))
        box.addWidget(self.backup_card)

        self.fts_note = W.hint("FTS 一致性检查会真的执行 integrity-check，"
                               "大库上可能耗时几秒。")
        box.addWidget(self.fts_note)
        box.addStretch(1)

        self._bak_timer = QTimer(self)
        self._bak_timer.setInterval(TICK_MS)
        self._bak_timer.timeout.connect(self._bak_tick)

        self._busy_sub = self.session.busy.subscribe(self._on_busy)
        self._set_placeholder()

    # ---------- 数据 ----------

    def ensure_loaded(self, *, force: bool = False) -> None:
        if self._loaded and not force:
            return
        self._loaded = True
        self.status_message.emit("读取库信息…")
        task = make_task(self.session.library.stats)
        self._stats_task = task
        task.signals.done.connect(self._on_stats)
        task.signals.failed.connect(self._on_failed)
        submit(task)
        task2 = make_task(self.session.library.metadata_health)
        task2.signals.done.connect(self._on_meta)
        task2.signals.failed.connect(self._on_failed)
        submit(task2)
        self.reload_snapshots()

    def _set_placeholder(self) -> None:
        self._clear_grid()
        self._add_cell(0, 0, "状态", "载入中…")

    def _clear_grid(self) -> None:
        while self.grid.count():
            child = self.grid.takeAt(0)
            widget = child.widget() if child else None
            if widget is not None:
                widget.setParent(None)

    def _add_cell(self, row: int, col: int, key: str, value: str,
                  *, color: str | None = None) -> None:
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        key_label = QLabel(key)
        key_label.setStyleSheet(f"color:{theme.PALETTE['ink_2']};font-size:12px;")
        val_label = QLabel(value)
        val_label.setStyleSheet(
            f"font-family:{theme.FONT_MONO};font-size:16px;"
            f"color:{color or theme.PALETTE['ink']};")
        lay.addWidget(key_label)
        lay.addWidget(val_label)
        self.grid.addWidget(holder, row, col)

    def _on_stats(self, data: object) -> None:
        s = dict(data or {})                                    # type: ignore[arg-type]
        self._clear_grid()
        vector = s.get("vector") or {}
        done = vector.get("done_pages")
        vec = vector.get("vectorized_pages")
        ratio = (f"{vec / done:.1%}" if done and vec is not None else "—")
        year = s.get("year_range") or {}
        span = (f"{year.get('min')}–{year.get('max')}"
                if year.get("min") is not None else "（无时间标注）")
        cells = [
            (0, 0, "文献", str(s.get("documents", "—"))),
            (0, 1, "页", str(s.get("pages", "—"))),
            (0, 2, "文件", str(s.get("files", "—"))),
            (0, 3, "库体积", f"{s.get('db_size_mb', '—')} MB"),
            (1, 0, "年份跨度", span),
            (1, 1, "向量覆盖", ratio,
             theme.PALETTE["warn"] if vec and done and vec < done else None),
            (1, 2, "低置信页(<0.85)", str(s.get("low_conf_pages", "—"))),
            (1, 3, "入库失败次数", str(s.get("failed_ingests", "—"))),
        ]
        for row, col, key, value, *rest in cells:
            self._add_cell(row, col, key, value,
                           color=rest[0] if rest else None)

        model = vector.get("model") or "未嵌入"
        self.status_message.emit(
            f"库信息就绪 · 向量模型 {model} · {s.get('db_size_mb', '?')} MB")

    def _on_meta(self, data: object) -> None:
        counts = dict(data or {})                               # type: ignore[arg-type]
        while self.meta_rows.count():
            child = self.meta_rows.takeAt(0)
            widget = child.widget() if child else None
            if widget is not None:
                widget.setParent(None)
        total = sum(counts.values()) or 1
        fake = 0
        for src, n in counts.items():
            real = src in META_REAL
            if not real:
                fake += int(n)
            row = QHBoxLayout()
            row.setSpacing(8)
            name = QLabel(src)
            name.setFixedWidth(110)
            name.setStyleSheet(
                f"color:{theme.PALETTE['ink' if real else 'warn']};"
                f"font-family:{theme.FONT_MONO};")
            bar = W.badge(f"{n} 部 · {n / total:.0%}",
                          "soft" if real else "warn")
            row.addWidget(name)
            row.addWidget(bar)
            row.addStretch(1)
            holder = QWidget()
            holder.setLayout(row)
            self.meta_rows.addWidget(holder)
        if fake:
            bad = "、".join(sorted(s for s in counts if s not in META_REAL))
            self.meta_note.setText(
                f"⚠ 有 {fake} 部的元数据是开发期为了测字段检索填的伪造数据"
                f"（来源：{bad}）。上线前必须重填，否则字段检索的命中是假的："
                f"SELECT id,title FROM documents WHERE meta_source='{bad.split('、')[0]}';")
        else:
            self.meta_note.setText("全部元数据来源均为可信来源。")

    # ---------- 备份 / 恢复（M3） ----------

    def rebind_busy(self) -> None:
        """换库后重挂「库忙」订阅（旧 gate 随旧 Library 废弃，无需退订）。"""
        self._busy_sub = self.session.busy.subscribe(self._on_busy)

    def _on_busy(self, busy: bool, reason: str) -> None:
        """别的独占操作在跑时，备份/恢复按钮要让路（两者都撞排他锁）。"""
        running = self._op_task is not None
        self.btn_backup.setEnabled(not busy and not running)
        self.btn_restore.setEnabled(not busy and not running
                                    and self._picked_snapshot() is not None)
        if busy and not running:
            self.bak_note.setText(f"库忙（{reason}）—— 备份/恢复已禁用")
        elif not busy and self.bak_note.text().startswith("库忙"):
            # 库忙提示必须复位：它是**瞬时状态**的说明，滞留会让人以为库一直锁着
            self.bak_note.setText(self._bak_neutral)

    def reload_snapshots(self) -> None:
        if self._snap_task is not None:
            return
        task = make_task(self.session.library.snapshots)
        self._snap_task = task
        task.signals.done.connect(self._on_snapshots)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_snapshots(self, data: object) -> None:
        self._snap_task = None
        rows = list(data or [])                         # type: ignore[arg-type]
        self._snaps = rows
        self.snap_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            size = (row.get("bytes") or 0) / 1024 / 1024
            created = str(row.get("created_at") or "")
            if not created and row.get("mtime"):
                created = datetime.fromtimestamp(row["mtime"]).strftime("%Y-%m-%d %H:%M:%S")
            cells = [
                created,
                f"{size:.1f} MB",
                str(row.get("documents") if row.get("documents") is not None else "—"),
                str(row.get("pages") if row.get("pages") is not None else "—"),
                f"v{row.get('schema_version')}" if row.get("schema_version") else "—",
                str(row.get("note") or ""),
                str(row.get("name") or ""),
            ]
            if row.get("error"):
                cells[5] = f"⚠ 快照损坏：{row['error']}"
            for c, text in enumerate(cells):
                self.snap_table.setItem(r, c, QTableWidgetItem(text))
        if not rows:
            self._bak_neutral = "尚无快照。点「立即备份」生成第一个。"
        else:
            self._bak_neutral = f"共 {len(rows)} 个快照（新→旧）。选中一个即可恢复。"
        self.bak_note.setText(self._bak_neutral)
        self._on_snap_pick()

    def _picked_snapshot(self) -> dict | None:
        model = self.snap_table.selectionModel()
        rows = model.selectedRows() if model else []
        if not rows:
            return None
        r = rows[0].row()
        snaps = getattr(self, "_snaps", [])
        return snaps[r] if r < len(snaps) else None

    def _on_snap_pick(self) -> None:
        snap = self._picked_snapshot()
        self.btn_restore.setEnabled(bool(snap) and not self.session.busy.is_busy
                                    and self._op_task is None)

    def _do_backup(self) -> None:
        if self._op_task is not None:
            return
        state = IngestState(engine="backup", label="备份")
        self._op_state = state
        self.bak_bar.setVisible(True)
        self.bak_bar.setRange(0, 0)                     # 打包前不知文件数 → 不定长
        self.bak_note.setText("正在备份（先做 WAL 检查点，把 -wal 并入主库）…")
        self.btn_backup.setEnabled(False)
        self.btn_restore.setEnabled(False)
        # 备份要 wal_checkpoint(TRUNCATE) —— 与任何写入排他，闸门必须主线程进
        self.session.busy.enter("整库备份")

        note = datetime.now().strftime("GUI 手动备份 %Y-%m-%d %H:%M")
        task = make_task(self.session.library.backup, note=note, progress=state)
        self._op_task = task
        task.signals.done.connect(self._on_backup_done)
        task.signals.failed.connect(self._on_op_failed)
        submit(task)
        self._bak_timer.start()

    def _bak_tick(self) -> None:
        if self._op_state is None:
            return
        snap = self._op_state.snapshot()
        if snap.get("pages_total"):
            self.bak_bar.setRange(0, snap["pages_total"])
            self.bak_bar.setValue(snap.get("pages_done") or 0)
        self.bak_note.setText(
            f"备份中：{snap.get('doc_done', 0)}/{snap.get('doc_total', 0)} 个文件"
            if snap.get("doc_total") else "备份中…")

    def _end_op(self) -> None:
        self._bak_timer.stop()
        self._op_task = None
        self._op_state = None
        self.bak_bar.setVisible(False)
        self.session.busy.leave()

    def _on_backup_done(self, result: object) -> None:
        res = dict(result or {})                        # type: ignore[arg-type]
        self._end_op()
        mb = (res.get("bytes") or 0) / 1024 / 1024
        self.bak_note.setText(
            f"快照已生成：{res.get('files', 0)} 个文件 · {mb:.1f} MB"
            f" · 史料 {res.get('stats', {}).get('documents', '?')}"
            f" / 页 {res.get('stats', {}).get('pages', '?')}")
        self.status_message.emit("备份完成")
        self.reload_snapshots()

    def _on_op_failed(self, message: str) -> None:
        self._end_op()
        self.bak_note.setText(f"操作失败：{message}")
        self.status_message.emit(f"失败：{message}")

    def _do_restore(self) -> None:
        snap = self._picked_snapshot()
        if snap is None or self._op_task is not None:
            return
        # 恢复会覆盖当前库 —— 这是全项目唯一一个「点错了要重来」的操作，必须二次确认
        ok = QMessageBox.warning(
            self, "确认恢复",
            f"将用这个快照覆盖当前库：\n\n{snap.get('created_at') or snap.get('name')}\n"
            f"{snap.get('name')}\n\n"
            f"恢复前会自动做一次「恢复前备份」（放在 backups/pre_restore/），"
            f"但当前库的未备份改动仍会消失。\n\n确定继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ok != QMessageBox.Yes:
            self.bak_note.setText("已取消恢复")
            return

        self.bak_bar.setVisible(True)
        self.bak_bar.setRange(0, 0)                     # restore 无进度回调 → 不定长
        self.bak_note.setText("正在恢复（覆盖主库 + storage/，并补跑迁移）…")
        self.btn_backup.setEnabled(False)
        self.btn_restore.setEnabled(False)
        self.session.busy.enter("整库恢复")

        task = make_task(self.session.library.restore, snap["path"])
        self._op_task = task
        task.signals.done.connect(self._on_restore_done)
        task.signals.failed.connect(self._on_op_failed)
        submit(task)

    def _on_restore_done(self, result: object) -> None:
        res = dict(result or {})                        # type: ignore[arg-type]
        self._end_op()
        stats = res.get("stats") or {}
        self.bak_note.setText(
            f"已恢复：史料 {stats.get('documents', '?')} / 页 {stats.get('pages', '?')}"
            f" · schema v{stats.get('schema_version', '?')}"
            + (f" · 恢复前备份 {res['pre_restore_backup']}"
               if res.get("pre_restore_backup") else ""))
        self.status_message.emit("已从快照恢复")
        # 全库都换了：全目/统计/阅览器全部作废，让 shell 整体重载
        self.data_changed.emit("已从快照恢复，全库已重新载入")
        self.ensure_loaded(force=True)

    def _open_backups(self) -> None:
        from src.backup import BACKUP_DIR
        path = self.session.library.root / BACKUP_DIR
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ---------- 动作 ----------

    def _check_fts(self) -> None:
        self.btn_fts.setEnabled(False)
        self.fts_note.setText("正在执行 integrity-check…")
        task = make_task(self.session.library.fts_check)
        self._fts_task = task
        task.signals.done.connect(self._on_fts)
        task.signals.failed.connect(self._on_failed)
        submit(task)

    def _on_fts(self, ok: object) -> None:
        self.btn_fts.setEnabled(True)
        ms = (self._fts_task.elapsed_ms if self._fts_task else 0) or 0
        # 不用 ✓ / ✗：这两个码位在部分中文字体里缺字，会渲染成方块。
        # 界面上的对错标记一律用文字，别赌字体覆盖。
        if ok:
            self.fts_note.setText(f"FTS 索引一致性：通过（{ms} ms）")
        else:
            self.fts_note.setText(
                f"FTS 索引不一致（{ms} ms）——需执行 `sk fts <库> rebuild`")

    def _on_failed(self, message: str) -> None:
        self.btn_fts.setEnabled(True)
        self.fts_note.setText(f"操作失败：{message}")
        self.status_message.emit(f"出错：{message}")
