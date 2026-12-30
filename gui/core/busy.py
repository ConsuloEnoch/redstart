"""库忙闸门（Qt-free）：一次只允许一个写操作独占，期间界面禁用写入口。

为什么要有它 —— SQLite 的 WAL 下**读-写不互斥、写-写互斥**。GUI 自己写
（校对 / 元数据 / 书签）都是毫秒级单行事务，`busy_timeout = 10s`（`src/db.py`）
足够兜住偶发撞车；但**备份**要跑 `wal_checkpoint(TRUNCATE)`、**恢复**要
删主库文件，这两类操作与任何写入都是**排他**的，**导入**则要跑几分钟。

两种持有方式，按「是否跨异步」分：

* ``guard(reason)`` —— ``with`` 块内同步持有（M2 的写操作）；
* ``enter(reason)`` / ``leave()`` —— 主线程进入、完成回调里退出，
  给跨异步的导入 / 备份 / 恢复用（M3）。

这一层不 import Qt：状态是「谁都能读、只有守卫能改」的东西，
订阅者只是回调函数列表，由 UI 侧（shell）决定怎么把它画出来。
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Iterator

__all__ = ["BusyGate", "BusyError"]

#: 订阅者签名：(is_busy: bool, reason: str) -> None
Subscriber = Callable[[bool, str], None]


class BusyError(RuntimeError):
    """在库忙期间试图写库（不该发生——UI 应已禁用入口）。"""


class BusyGate:
    """可重入的「库忙」闸门。

    * ``guard(reason)`` 作上下文管理器用；可重入（嵌套时只记最外层的原因）；
    * ``is_busy`` / ``reason`` 随时可读；
    * ``subscribe(fn)`` 立即回调一次当前状态，之后每次状态翻转再回调。

    重入为什么需要：M2 的「保存元数据」内部可能再调一层写（比如刷新书签
    原书页码），不该因此把状态翻回「不忙」——那会让界面在写库中途重新
    启用保存按钮。
    """

    def __init__(self) -> None:
        self._depth = 0
        self._reason = ""
        self._subs: list[Subscriber] = []

    # ---------- 查询 ----------

    @property
    def is_busy(self) -> bool:
        return self._depth > 0

    @property
    def reason(self) -> str:
        return self._reason

    # ---------- 订阅 ----------

    def subscribe(self, fn: Subscriber) -> Subscriber:
        """登记订阅者并**立即**回调一次（界面不用等第一次翻转才对齐）。"""
        self._subs.append(fn)
        fn(self.is_busy, self._reason)
        return fn

    def unsubscribe(self, fn: Subscriber) -> None:
        try:
            self._subs.remove(fn)
        except ValueError:
            pass

    def _notify(self) -> None:
        for fn in list(self._subs):
            try:
                fn(self.is_busy, self._reason)
            except Exception:                               # noqa: BLE001
                # 某个订阅者画崩了不该把写操作带崩——闸门只负责通知。
                pass

    # ---------- 守卫 ----------

    @contextmanager
    def guard(self, reason: str = "") -> Iterator["BusyGate"]:
        self.enter(reason)
        try:
            yield self
        finally:
            self.leave()

    # ---------- 跨异步持有（M3 导入 / 备份 / 恢复） ----------

    def enter(self, reason: str = "") -> None:
        """进入「库忙」。**必须与 ``leave()`` 成对，且两者都要在订阅者所在线程调用。**

        与 ``guard`` 的分工：``guard`` 只能在 ``with`` 块里**同步**持有，适合
        毫秒级的写（校对/元数据/书签）；导入、备份、恢复是「主线程起任务 →
        后台线程跑几分钟 → 回主线程收尾」，跨了异步边界，只能主线程
        ``enter()``、在完成回调里 ``leave()``。

        ⚠ **绝不能在后台线程里 enter/leave**：``_notify`` 是直连回调，
        在后台线程调它等于在后台线程里碰控件——这正是 M1/M2 反复强调的翻车点。
        """
        self._depth += 1
        if reason:
            self._reason = reason
        self._notify()

    def leave(self) -> None:
        self._depth -= 1
        if self._depth <= 0:
            self._depth = 0
            self._reason = ""
        self._notify()

    def set_reason(self, reason: str) -> None:
        """库忙期间更新理由文案（导入推进到下一个单元时用）。不翻转忙闲状态。"""
        if not self.is_busy or not reason or reason == self._reason:
            return
        self._reason = reason
        self._notify()
