"""导入监控的运行时部件（**Qt-free**，可脱离 PySide6 单测）。

三件事，各解决一个真问题：

1. **取消** —— ``CancelToken`` + ``CancellingEngine``：在每页 OCR 前查旗标，
   页级精确取消，已落库的页保留（重跑即续传）。CLI 里中断靠 Ctrl+C，
   GUI 里没有信号量可用，只能这么干。
2. **进度状态** —— ``IngestState``：ingest 线程写、GUI 主线程读**快照**，
   内部加锁；ETA 用页间隔滑动窗口，与 ``src/cli_ui.IngestProgress`` 同口径
   （同一个 ``WINDOW`` 页数），这样两条前端的「还剩多久」不会互相打脸。
3. **编排** —— ``run_ingest``：``create_job`` → ``ingest`` → ``finish_job``，
   把 ``cmd_ingest`` 里那段流程搬到「可被后台线程调用、可被单测」的形状。

为什么不给 GUI 用并发引擎池（``--workers``）
-------------------------------------------
（**M4-E 已解决**，留此段作历史记录 —— 写给未来的自己看「当初为什么不敢开」。）

``src/ingest.py`` 的**并发路径**里，worker 线程原本是 ``except Exception`` 吞掉引擎
异常并把它当「单页失败」投递回主线程的；取消异常一旦被吞，页面会被标成 failed
而不是停下来。若让它穿过去（继承 BaseException），worker 线程会直接死掉、
**不投递结果**，主线程那个「收满 len(tasks) 个结果」的循环就永久阻塞 —— 取消变成死锁。

M4-E 的解法不是「想办法让异常穿过去」，而是**根本不抛异常**：
``src/ingest.py`` 的串行与并发两条路径都接受 ``should_cancel`` 回调（返回 bool），
并发路径的三个阻塞点（producer 的 ``work_q.put``、worker 的 ``work_q.get``、
主线程的 ``done_q.get``）全部改成**带超时的轮询**，超时后查旗标，置位则各自退场。
取消路径上没有任何线程被强行打断，因此当前页永远做完、结果照常投递。

于是 ``CancellingEngine``（抛 ``Cancelled`` 的包装）在**串行**路径下仍然可用
（它是页级检查点，语义等价），但**不再是唯一手段**；并发路径靠 ``should_cancel``。
本模块的 ``run_ingest`` 两个都传：``should_cancel`` 给两条路径兜底，
``CancellingEngine`` 保留是因为 CLI 与既有单测仍依赖它，且它是串行路径的
「最后一道闸门」（在 OCR 真正开跑前再查一次，比页间的检查点更靠后）。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from src.ocr.base import OCREngine, PageResult

__all__ = [
    "Cancelled", "CancelToken", "CancellingEngine", "IngestState",
    "make_engines", "make_engine", "run_ingest", "WINDOW", "MAX_WORKERS",
]

#: ETA 滑动窗口页数（与 ``src/cli_ui.IngestProgress.WINDOW`` 对齐）
WINDOW = 20

#: 日志滚动条保留条数（界面只显示尾部，但快照要够 UI 追增量）
NOTES_MAX = 400

#: 并发路数上限。8GB 显存下每路常驻一个引擎实例，>4 只会争显存不涨吞吐。
MAX_WORKERS = 4


class Cancelled(BaseException):
    """用户主动取消导入。

    **必须继承 ``BaseException``，不能是 ``Exception``。**
    ``src/ingest.py::_process_pending`` 的逐页循环是 ``except Exception``：
    若继承 Exception，取消会被当成「单页 OCR 失败」——该页被标 failed、
    写一条 failed 日志，然后**继续跑下一页**，取消就退化成「把剩下的页
    全污染成失败」。BaseException 能穿过宽泛的 Exception 捕获，
    和 ``KeyboardInterrupt`` / ``SystemExit`` 是同一个道理。
    """


class CancelToken:
    """线程安全的取消旗标（主线程置位，导入线程读）。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def clear(self) -> None:
        self._event.clear()


class CancellingEngine:
    """在每页 OCR 前查取消旗标的引擎包装（``OCREngine`` Protocol 兼容）。

    ``name`` 如实透传内层引擎名 —— 页记录里的 ``engine`` 列不能因为
    「被包了一层」就失真，否则日后查「这页是谁识别的」会查不到。

    仅在**串行路径**安全，理由见模块 docstring。
    """

    def __init__(self, inner: OCREngine, token: CancelToken) -> None:
        self._inner = inner
        self._token = token

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def device(self) -> str:
        return getattr(self._inner, "device", "")

    def ocr_image(self, image_path: str) -> PageResult:
        if self._token.is_set():
            raise Cancelled()
        return self._inner.ocr_image(image_path)


class IngestState:
    """导入进度状态：**写者只有一个**（导入线程），读者可以有多个（GUI 主线程）。

    对外只暴露 ``snapshot()`` 与 ``request_cancel()``；两个都加锁，所以
    「主线程读快照」和「导入线程推进度」不会打架。刻意不暴露可变的裸字段 ——
    免得哪天有人从主线程直接改计数器。

    六事件接口与 ``src/cli_ui.IngestProgress`` **完全一致**
    （``start``/``unit``/``doc_pages``/``page_done``/``note``/``close``），
    所以 ingest 与 backup 共用这一个适配器，不用为备份再写一份。
    """

    def __init__(self, *, engine: str = "", label: str = "导入") -> None:
        self._lock = threading.Lock()
        self.token = CancelToken()
        self.engine = engine
        self.label = label
        self._reset()

    # ---------- 内部 ----------

    def _reset(self) -> None:
        self.phase = "idle"          # idle / loading / running / done / partial / cancelled / failed
        self.units_total = 0
        self.units_done = 0
        self.unit_title = ""
        self.pages_total = 0
        self.pages_done = 0
        self.doc_title = ""
        self.doc_total = 0
        self.doc_done = 0
        self.notes: deque[tuple[int, str]] = deque(maxlen=NOTES_MAX)
        self.note_seq = 0
        self.error: str | None = None
        self.summary: dict | None = None
        self.cancelling = False
        self._intervals: deque[float] = deque(maxlen=WINDOW)
        self._started_at = time.monotonic()
        self._last_page_at = self._started_at

    # ---------- 写：导入线程调用（与 cli_ui 同签名） ----------

    def start(self, total_units: int, total_pages: int | None = None) -> None:
        with self._lock:
            self.phase = "running"
            self.units_total = int(total_units)
            self.pages_total = int(total_pages or 0)
            self.units_done = 0
            self.pages_done = 0
            self._intervals.clear()
            self._started_at = time.monotonic()
            self._last_page_at = self._started_at
            self._push_note(f"开始：{total_units} 个单元"
                            + (f"，约 {total_pages} 页待处理" if total_pages else ""))

    def unit(self, idx: int, title: str) -> None:
        with self._lock:
            self.units_done = int(idx)
            self.unit_title = title
            self.doc_title, self.doc_total, self.doc_done = title, 0, 0
            self._push_note(f"({idx}/{self.units_total}) {title}")

    def doc_pages(self, title: str, total: int) -> None:
        with self._lock:
            self.doc_title = title
            self.doc_total = int(total)
            self.doc_done = 0
            self._last_page_at = time.monotonic()

    def page_done(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._intervals.append(now - self._last_page_at)
            self._last_page_at = now
            self.pages_done += 1
            self.doc_done += 1

    def note(self, msg: str) -> None:
        with self._lock:
            self._push_note(msg)

    def close(self, final: str = "") -> None:
        """收尾。**必须把 ``cancelling`` 复位** —— 这是个真会咬人的细节：

        取消是「尽力而为」的：用户点了停止，但请求可能在最后一页跑完**之后**
        才被检查到（页级粒度，并发路径下已派发的页还会做完）。此时任务正常结束、
        ``phase`` 收成 ``done``，而 ``cancelling`` 若不复位就永远停在 True ——
        界面会一直显示「正在停止」，而进度其实早就满了。两个状态互相打脸。

        同理：日志里那条「已请求取消」也不能孤零零挂着（点过停止却报完成，
        用户会以为界面坏了）→ 这里补一句说明**为什么点了停止却完成了**。
        """
        with self._lock:
            stopped_late = self.cancelling and self.phase not in ("cancelled", "failed", "partial")
            if self.phase not in ("cancelled", "failed", "partial"):
                self.phase = "done"
            self.cancelling = False
            if stopped_late:
                self._push_note("停止请求到达时已无剩余页可停，本次导入已完整完成")
            if final:
                self._push_note(final)

    def _push_note(self, msg: str) -> None:
        """调用方必须已持锁。"""
        self.note_seq += 1
        self.notes.append((self.note_seq, msg))

    # ---------- 控制 ----------

    def mark_loading(self, text: str = "正在加载 OCR 引擎（首次运行需下载模型，请稍候）…") -> None:
        with self._lock:
            self.phase = "loading"
            self._push_note(text)

    def request_cancel(self) -> None:
        """置取消旗标（主线程调）。真正停下发生在**下一页开始前**，页级粒度。"""
        self.token.cancel()
        with self._lock:
            self.cancelling = True
            self._push_note("已请求取消：当前页跑完即停，已入库的页保留")

    def mark_failed(self, message: str) -> None:
        with self._lock:
            self.phase = "failed"
            self.error = message
            self._push_note(f"失败：{message}")

    def mark_cancelled(self, note: str = "已取消（已入库的页保留，重跑即续传）") -> None:
        with self._lock:
            self.phase = "cancelled"
            self._push_note(note)

    def mark_partial(self, note: str) -> None:
        with self._lock:
            self.phase = "partial"
            self._push_note(note)

    def set_summary(self, summary: dict) -> None:
        with self._lock:
            self.summary = dict(summary or {})

    # ---------- 读：GUI 主线程调用 ----------

    def eta_seconds(self) -> float | None:
        """剩余秒数；样本不足或总量未知返回 None（**别编**，UI 显示「估算中」）。"""
        with self._lock:
            if not self._intervals or not self.pages_total:
                return None
            avg = sum(self._intervals) / len(self._intervals)
            left = self.pages_total - self.pages_done
            if left <= 0:
                return 0.0
            return avg * left

    def elapsed_seconds(self) -> float:
        with self._lock:
            return time.monotonic() - self._started_at

    def action(self) -> str:
        """当前动作文案 —— 既给界面显示，也当 ``BusyGate`` 的理由串。"""
        with self._lock:
            if self.phase == "loading":
                return "加载 OCR 引擎"
            if self.phase == "running":
                if self.cancelling:
                    return "正在停止"
                return f"{self.label}中 · {self.unit_title or '准备中'}"
            return self.label

    def snapshot(self) -> dict:
        """一次性拷走所有 UI 需要的字段（加锁，跨线程安全）。"""
        with self._lock:
            if self._intervals and self.pages_total:
                avg = sum(self._intervals) / len(self._intervals)
                eta = max(0.0, avg * max(0, self.pages_total - self.pages_done))
            else:
                eta = None
            return {
                "phase": self.phase,
                "label": self.label,
                "engine": self.engine,
                "units_total": self.units_total,
                "units_done": self.units_done,
                "unit_title": self.unit_title,
                "pages_total": self.pages_total,
                "pages_done": self.pages_done,
                "doc_title": self.doc_title,
                "doc_total": self.doc_total,
                "doc_done": self.doc_done,
                "note_seq": self.note_seq,
                "notes": [t for _, t in self.notes],
                "error": self.error,
                "summary": self.summary,
                "cancelling": self.cancelling,
                "elapsed": time.monotonic() - self._started_at,
                "eta": eta,
            }


def make_engine(name: str, *, device: str = "auto") -> OCREngine:
    """按名字造一个 OCR 引擎。

    ``ppocr`` 要加载模型（首次还要下载，几十秒到几分钟），所以**必须在
    后台线程里调**，否则界面会当场冻住。``mock`` 是纯 Python 假引擎，
    给冒烟与无 GPU 环境用。
    """
    if name == "mock":
        from src.ocr.mock import MockEngine
        return MockEngine()
    if name == "ppocr":
        from src.ocr.factory import make_ppocr
        return make_ppocr(device=device)
    raise ValueError(f"未知 OCR 引擎: {name}（可用：ppocr / mock）")


def make_engines(name: str, workers: int, *, device: str = "auto",
                 on_progress: Callable[[int, int], None] | None = None) -> list[OCREngine]:
    """造 ``workers`` 个**互相独立**的引擎实例（并发 OCR 每线程一个）。

    并发路径下每路必须独占一个实例：Paddle 的预测器不是线程安全的，
    共享一个实例只会得到难查的随机错误。多个实例意味着多份模型常驻显存 ——
    ``workers`` 上限因此由显存决定，见 ``MAX_WORKERS``。

    ``on_progress(i, n)`` 可选：引擎构造很慢（ppocr 首次要下模型），
    逐个上报让界面能显示「初始化并发引擎 2/3…」而不是干等。
    """
    workers = max(1, int(workers))
    engines: list[OCREngine] = []
    for i in range(1, workers + 1):
        if on_progress and workers > 1:
            on_progress(i, workers)
        engines.append(make_engine(name, device=device))
    return engines


def run_ingest(root: str | Path, *, engine_name: str, state: IngestState,
               device: str = "auto", source: str = "gui",
               workers: int = 1) -> dict:
    """在后台线程里跑一次完整导入（作业制），返回 summary。

    取消 / 失败都会**如实收尾作业记录**（``cancelled`` / ``failed``），
    不留一个永远 ``running`` 的孤儿作业——这类记录会让人以为
    「还有任务在跑」，比不记录更糟。

    ``workers > 1`` 走业务层并发路径。取消靠 ``should_cancel``（协作式、
    返回而非抛异常），配合 ``CancellingEngine`` 双保险 —— 后者在串行路径下
    是「OCR 开跑前的最后一道闸门」，并发路径下 worker 捕获不到它抛的
    ``Cancelled``（BaseException 会穿透 worker 的 ``except Exception``），
    真正兜住并发取消的是 ``should_cancel``。
    """
    from src import jobs
    from src.ingest import ingest

    root = Path(root)
    workers = max(1, int(workers))
    # 引擎构造可能很慢（ppocr 首次还要下模型），这句提示必须**在构造之前**给出，
    # 且要区分引擎——mock 是纯 Python 假引擎，说「需下载模型」是假信息。
    state.mark_loading(
        f"正在加载 OCR 引擎（{engine_name}）…"
        + ("首次运行需下载模型，请稍候" if engine_name == "ppocr" else ""))

    def _eng_progress(i: int, n: int) -> None:
        state.note(f"初始化并发引擎 {i}/{n}…")

    engines = make_engines(engine_name, workers, device=device,
                           on_progress=_eng_progress)
    engine = engines[0]
    wrapped = CancellingEngine(engine, state.token)

    job_id = jobs.create_job(
        root, "ingest", engine=engine.name,
        params={"engine": engine_name, "device": device, "workers": workers,
                "source": source, "cancel": "page-level"})

    try:
        summary = ingest(root, wrapped, job_id=job_id, progress=state,
                         engines=engines if workers > 1 else None,
                         should_cancel=state.token.is_set)
    except Cancelled:
        jobs.finish_job(root, job_id, "cancelled", note="GUI 取消（页级精确取消）")
        state.mark_cancelled()
        state.set_summary({"cancelled": True, "job_id": job_id})
        return {"cancelled": True, "job_id": job_id}
    except BaseException as exc:            # noqa: BLE001 —— 含 KeyboardInterrupt，都要收尾
        if isinstance(exc, KeyboardInterrupt):
            jobs.finish_job(root, job_id, "cancelled", note="中断")
        else:
            jobs.finish_job(root, job_id, "failed", note=str(exc)[:500])
        # 取消哨兵不该走到这里（上面已接），但真走到了也不能算「成功」
        if isinstance(exc, Cancelled):      # pragma: no cover - 防御
            state.mark_cancelled()
            return {"cancelled": True, "job_id": job_id}
        state.mark_failed(f"{type(exc).__name__}: {exc}")
        raise
    else:
        summary = dict(summary)
        summary["job_id"] = job_id
        if summary.get("cancelled"):
            # 协作式取消走的是**正常返回**（不抛异常），所以收尾要在 else 分支里判
            jobs.finish_job(root, job_id, "cancelled",
                            note="GUI 停止（页级精确取消）")
            state.mark_cancelled()
        elif summary.get("failed") or summary.get("failed_pages"):
            jobs.finish_job(root, job_id, "partial",
                            note=(f"文件失败 {summary.get('failed', 0)}；"
                                  f"页面失败 {summary.get('failed_pages', 0)}"))
            state.mark_partial("部分完成：存在失败文件或页面，请查看作业明细")
        else:
            jobs.finish_job(root, job_id, "done")
        state.set_summary(summary)
        return summary
    finally:
        state.close()


def fmt_eta(seconds: float | None) -> str:
    """剩余时间文案。``None`` 时**明确说「估算中」**，不编一个数字出来。"""
    if seconds is None:
        return "剩余：估算中"
    if seconds <= 0:
        return "剩余：即将完成"
    from src.estimate import fmt_duration
    return f"剩余：{fmt_duration(seconds)}"


def trim_preflight(est: dict, *, limit: int = 200) -> dict:
    """把 ``src.estimate.estimate`` 的返回值整成 UI 好用的形状（纯数据）。

    清单只留前 ``limit`` 条并附总数 —— 一次导入几千个文件时，
    把整张表塞进界面只会让控件卡死，用户要看的是「有多少、都是谁」，
    真要细看应当去 consume 目录自己翻。
    """
    rep = est["preflight"]
    s = rep.summary()
    return {
        "new": s["new"], "duplicate": s["duplicate"], "unsupported": s["unsupported"],
        "pending_pages_in_library": s["pending_pages_in_library"],
        "est_pages": s["est_pages"], "new_bytes": s["new_bytes"],
        "new_files": [{"unit": u, "path": p} for u, p, _ in rep.new_files[:limit]],
        "dup_files": [{"unit": u, "path": p} for u, p, _ in rep.dup_files[:limit]],
        "unsupported_files": [{"unit": u, "path": p} for u, p in rep.unsupported[:limit]],
        "truncated": max(0, s["new"] - limit),
        "device": est["device"],
        "gpu_available": est["gpu_available"],
        "speed_ms_per_page": est["speed_ms_per_page"],
        "speed_measured": est["speed_measured"],
        "speed_samples": est["speed_samples"],
        "est_seconds": est["est_seconds"],
        "disk_free": est["disk_free"],
        "ram_free": est["ram_free"],
        "warnings": list(est["warnings"]),
    }
