"""导出运行时（M4-A）：把「导哪些」与「写到哪」从界面里拿出来。

**Qt-free** —— 与 ``core/importjob.py`` 同一条规矩：``core/`` 不 import Qt，
所以这一层能脱离 PySide6 直接单测。界面只负责收集一个 ``ExportScope``、
把 ``run_export`` 丢进线程池、然后每 200ms 取一次 ``snapshot()``。

为什么进度是「轮询快照」而不是跨线程信号
------------------------------------------
与 M3 的 ``IngestState`` 同一条理由：写者唯一（工作线程）+ 读多加锁（主线程）
比「从工作线程 emit 信号」少一个跨线程机制，也就少一类只在真机偶发的崩。
见 ``gui/README.md`` 坑 10。

为什么是**逐本**调 ``src.export.export``
------------------------------------------
``src/export.py`` 的签名只收 ``doc_id`` 或「``query`` + ``fields``」，
**不收 ``doc_ids``**。而检索页显示的命中集合是「圈定 ∩ 字段条件 ∩ 检索词」的交集
——直接把它自己的 ``query``/``fields`` 转手给 ``export()``，会把**圈定之外的文献
也导进去**（导出的比看到的多，是错的那一类 bug，不是少的那一类）。

所以这里先 ``resolve_targets()`` 解析出确切的 ``(doc_id, title)`` 列表，
再逐本 ``export(doc_id=...)``。顺带拿到两个好处：真实进度（第 i/N 部）
与「哪几部没有可导内容」名单。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: 解析范围时的取数上限。用于请求全部文献。
ALL_DOCS = 100_000


@dataclass(frozen=True)
class ExportScope:
    """「要导哪些」的完整描述。

    界面把范围收成一个对象再交出去，运行时就不必再猜界面当前处在哪个视图
    （检索结果 / 下钻 / 阅览中的单部），也不会出现「按钮在 A 视图、导出按 B 视图」
    这类错位。
    """

    #: 给人看的范围描述（对话框标题行）
    label: str
    #: ``"doc"``（单部）| ``"query"``（检索结果）
    kind: str
    doc_id: int | None = None
    query: str = ""
    mode: str = "or"
    #: 字段条件（``filters.DocFilter``）；None = 无
    fields: Any = None
    #: 圈定范围（检索页的 ``session.scope``）；None = 未圈定
    doc_ids: list[int] | None = None

    def note(self) -> str:
        """一句话说明范围是怎么叠加出来的——别让用户猜圈定算不算数。"""
        if self.kind == "doc":
            return "单部文献 · 导出该部全部已识别页"
        conds: list[str] = []
        if self.query:
            conds.append(f"检索词「{self.query}」")
        if self.doc_ids:
            conds.append(f"圈定 {len(self.doc_ids)} 部")
        if self.fields is not None:
            conds.append("字段条件")
        if not conds:
            return "全部文献（未设任何条件）"
        if len(conds) == 1:
            return f"{conds[0]}命中的全部文献"
        return "、".join(conds) + " —— 导出集合 = 这些条件的交集"


@dataclass
class ExportState:
    """进度快照：写者唯一（工作线程），读者加锁（主线程轮询）。"""

    total: int = 0
    done: int = 0
    current: str = ""
    written: int = 0
    files: list[str] = field(default_factory=list)
    #: loading | exporting | done | cancelled | failed
    phase: str = "loading"
    message: str = ""
    error: str = ""
    _cancel: bool = False
    _started: float = field(default_factory=time.monotonic)
    _ended: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ---------- 写者（工作线程） ----------

    def mark_loading(self, message: str = "正在解析导出范围…") -> None:
        with self._lock:
            self.phase = "loading"
            self.message = message

    def start(self, total: int) -> None:
        with self._lock:
            self.phase = "exporting"
            self.total = int(total)
            self.done = 0
            self._started = time.monotonic()

    def doc(self, idx: int, title: str) -> None:
        with self._lock:
            self.done = int(idx)
            self.current = title

    def add(self, paths: list[str]) -> None:
        with self._lock:
            self.files.extend(paths)
            self.written = len(self.files)

    def finish(self, *, phase: str = "done", message: str = "") -> None:
        with self._lock:
            self.phase = phase
            self.done = self.total
            self.message = message
            self._ended = time.monotonic()

    def fail(self, message: str) -> None:
        with self._lock:
            self.phase = "failed"
            self.error = message
            self.message = message
            self._ended = time.monotonic()

    # ---------- 读者（主线程） ----------

    def cancel_it(self) -> None:
        """请求取消：置旗标即可，**不抛异常**（抛了会被工作线程的
        ``except Exception`` 吞成「失败」，那正是 M3 踩过的坑）。"""
        with self._lock:
            self._cancel = True

    def cancelled(self) -> bool:
        with self._lock:
            return self._cancel

    def finished(self) -> bool:
        with self._lock:
            return self.phase in ("done", "cancelled", "failed")

    def elapsed(self) -> float:
        with self._lock:
            end = self._ended if self._ended is not None else time.monotonic()
            return max(0.0, end - self._started)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "phase": self.phase, "total": self.total, "done": self.done,
                "current": self.current, "written": self.written,
                "message": self.message, "error": self.error,
                "files": list(self.files), "cancel": self._cancel,
            }


# ---------- 解析与执行 ----------


def resolve_targets(library, scope: ExportScope) -> list[tuple[int, str]]:
    """把范围解析成确切的 ``(doc_id, title)`` 列表。

    与检索页同口径：``search_grouped`` 吃 ``doc_ids``（圈定）与 ``fields``
    （字段条件），所以解析结果**必然等于界面上列出的那一批**。
    """
    if scope.kind == "doc":
        if not scope.doc_id:
            return []
        row = library.doc(int(scope.doc_id)) or {}
        return [(int(scope.doc_id), str(row.get("title") or ""))]

    rows, _total = library.search_grouped(
        scope.query, mode=scope.mode, near=5,
        doc_ids=list(scope.doc_ids) if scope.doc_ids else None,
        fields=scope.fields, limit=ALL_DOCS, offset=0,
    )
    return [(int(r["doc_id"]), str(r.get("title") or "")) for r in rows]


def run_export(library, scope: ExportScope, out_dir: str | Path | None = None,
               state: ExportState | None = None) -> dict:
    """解析范围 → 逐本导出 → 返回执行摘要。

    返回值：``{"files", "doc_ids", "missing", "cancelled"}``。
    ``missing`` 是「查得到但没有可导页」的部——``src/export.py`` 对这种部
    会静默 ``continue``，界面得把这件事说出来，不然「导了 8 部只出 6 个文件」
    会被当成 bug。
    """
    st = state or ExportState()
    st.mark_loading()
    try:
        targets = resolve_targets(library, scope)
    except Exception as exc:                        # noqa: BLE001 —— 回界面报错
        st.fail(f"{type(exc).__name__}: {exc}")
        return {"files": [], "doc_ids": [], "missing": [], "cancelled": False}

    if not targets:
        st.finish(message="没有可导出的文献")
        return {"files": [], "doc_ids": [], "missing": [], "cancelled": False}

    st.start(len(targets))
    written: list[str] = []
    missing: list[int] = []
    for idx, (did, title) in enumerate(targets, start=1):
        if st.cancelled():
            st.finish(phase="cancelled",
                      message=f"已停止：{len(written)} 个文件已写出（未删除）")
            return {"files": written, "doc_ids": [d for d, _ in targets],
                    "missing": missing, "cancelled": True}
        st.doc(idx, title or f"#{did}")
        got = library.export(out_dir, doc_id=did, query=scope.query or None)
        if not got:
            missing.append(did)
        written.extend(got)
        st.add(got)

    st.finish()
    return {"files": written, "doc_ids": [d for d, _ in targets],
            "missing": missing, "cancelled": False}


def fmt_elapsed(seconds: float | None) -> str:
    """把秒数写成 ``不到 1s`` / ``12s`` / ``1m24s`` —— 状态栏与对话框共用一种写法。

    亚秒级不写 ``0s``：导 11 部只花 0.4 秒是正常的，但「用时 0s」看上去像没跑。
    """
    if seconds is None:
        return "—"
    if 0 <= seconds < 1:
        return "不到 1s"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    return f"{s // 60}m{s % 60:02d}s"


def fmt_eta(done: int, total: int, elapsed: float) -> str:
    """按已完成速率估剩余时间；样本不足就老实说「估算中」。

    只导了 1 部就说「还剩 3s」是编数字——那还不如不显示。
    """
    if done <= 0 or total <= 0 or done >= total:
        return ""
    eta = elapsed / done * (total - done)
    if eta < 1:
        return ""
    return f"剩余约 {fmt_elapsed(eta)}"
