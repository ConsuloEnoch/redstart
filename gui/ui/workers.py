"""把耗时调用挪到线程池，别冻住界面。

**为什么 M1 就要做**：`sk search` 走 FTS 很快（毫秒级），但一旦带上向量或
碰上 OCR 正在吃满 GPU，单次调用可能到秒级。真机风险清单里第 ⑤ 条
「OCR 吃满 GPU 时检索变慢不报错 → 让变慢可见」只有在**查询不阻塞 UI**、
**耗时能回显**的前提下才谈得上，所以线程化与「耗时常显」一起做。

信号安全须知
------------
``Task`` 的 ``done`` / ``failed`` 由**工作线程**发出。Qt 的 ``AutoConnection``
只在接收方是 QObject 且**亲和线程不同**时才走队列投递；连到一个裸 lambda
会被当作直连，槽函数就在工作线程里跑了 —— 那正是「从非 GUI 线程碰控件」
的经典翻车点。

所以约定：**只把信号连到 QWidget 子类的绑定方法（或 @Slot 方法）上**，
它们天然是 QObject，Qt 会自动排队回主线程。

为什么要抓 ``BaseException`` 而不是 ``Exception``
--------------------------------------------------
``src/`` 是 CLI 的业务层，里面有大量「**报错就 ``SystemExit``**」的语义：
``src.config.load_config`` 遇到坏 TOML、``src.cli`` 的参数校验都这么干。
一旦某个 ``fn`` 走到那条路（例如沙箱里 ``Library.preflight()`` 内部的
``src.estimate`` → ``load_config``），异常就会从 ``QRunnable.run`` 里
**穿过 Qt 的 C++ 调用栈**逃出去 —— 工作线程静默死亡，``done``/``failed``
一个都不发，界面上的任务永远挂着，接着进程还可能段错误。

所以这里必须是 ``except BaseException``：**线程里跑的东西，任何异常都
必须翻译成 ``failed`` 信号回主线程**，绝不允许它掀掉线程。
（``KeyboardInterrupt`` 也一并接住 —— 它跟 ``SystemExit`` 是同一个道理，
见 ``core/importjob.py::Cancelled`` 的注释。）
这条规矩与 ``core/configio.py`` / ``ui/configpage.py`` 里
``except (SystemExit, Exception)`` 的处理口径完全一致，只是补上了
线程池这最后一条漏网的路。
"""
from __future__ import annotations

import time
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot


class TaskSignals(QObject):
    """信号载体（``QRunnable`` 不是 QObject，信号得挂在外面）。"""

    done = Signal(object)      # 任意返回值
    failed = Signal(str)       # "TypeError: xxx" 这样的可读串


def _describe(exc: BaseException) -> str:
    """把异常翻成给用户看的一行串（与 ``configio`` 的口径保持一致）。

    ``SystemExit`` 单独说清楚：它对界面来说是「配置/环境读不出来」这个
    **状态**，而不是「程序要退出」。裸写 ``SystemExit: 1`` 只会让人以为
    是崩溃码。
    """
    if isinstance(exc, SystemExit):
        code = exc.code
        if code in (None, 0):
            return "SystemExit: 任务请求退出（code=0）"
        return f"SystemExit: 配置或环境读不出来（code={code}）"
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


class Task(QRunnable):
    """把一次可调用对象丢进线程池，结果用信号送回。"""

    def __init__(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = TaskSignals()
        self.elapsed_ms: int | None = None
        self.setAutoDelete(True)

    @Slot()
    def run(self) -> None:                      # pragma: no cover - 线程里跑
        started = time.perf_counter()
        try:
            result = self.fn(*self.args, **self.kwargs)
        except BaseException as exc:            # noqa: BLE001 —— 兜住一切并回主线程报错
            self.elapsed_ms = int((time.perf_counter() - started) * 1000)
            self._emit("failed", _describe(exc))
        else:
            self.elapsed_ms = int((time.perf_counter() - started) * 1000)
            self._emit("done", result)

    def _emit(self, name: str, payload: Any) -> None:
        """发信号，但容忍「接收端已消失」。

        窗口关闭 / 换库 / 冒烟里把沙箱窗口丢掉时，线程池里可能还排着队；
        等它跑完，``TaskSignals`` 这个 QObject 可能已被析构，直接 emit 会抛
        ``RuntimeError: Signal source has been deleted`` 并打一堆难看的东西。
        这不是错误状态（结果已经没人要了），静默丢弃即可。
        """
        try:
            getattr(self.signals, name).emit(payload)
        except RuntimeError:
            pass


def submit(task: Task) -> Task:
    """提交任务（连接好信号之后再调这个）。"""
    QThreadPool.globalInstance().start(task)
    return task


def make_task(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Task:
    return Task(fn, *args, **kwargs)
