"""Cross-process admission outside the library directory.

Normal work registers a shared lease. Maintenance owns admission exclusively
after all leases are closed, including when the directory itself is renamed.
"""
from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from pathlib import Path


class LibraryBusyError(RuntimeError):
    pass


_owned = threading.local()


def is_reparse(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0)
                                     & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def canonical(path: str | Path) -> str:
    path = Path(path).resolve()
    if os.name != "nt":
        return str(path)
    parent = path
    while not parent.exists():
        if parent == parent.parent:
            raise FileNotFoundError(path)
        parent = parent.parent
    api = _windows()
    handle = api.open_path(parent)
    try:
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        # Local volumes have a canonical GUID independent of SUBST and mounts.
        for flags in (1, 0):
            size = api.final_path(handle, buffer, len(buffer), flags)
            if 0 < size < len(buffer):
                return str(Path(buffer.value, *path.relative_to(parent).parts)).casefold()
        raise ctypes.WinError(ctypes.get_last_error())
    finally:
        api.close(handle)


def disjoint(source: Path, destination: Path) -> None:
    left, right = Path(canonical(source)), Path(canonical(destination))
    if left.is_relative_to(right) or right.is_relative_to(left):
        raise ValueError("源目录与最终目标重叠，请选择库外独立位置。")


def journal_path(root: Path) -> Path:
    root = root.resolve()
    return root.parent / ("." + root.name + ".shiliao-maintenance.json")


def _check_available(root: Path) -> None:
    if journal_path(root).exists():
        raise LibraryBusyError("此路径有未收尾的库维护记录，请先核对恢复状态。")


def _pause(deadline, root, control):
    if control and control() is False:
        from .model_access.contracts import ProcessingCancelled
        raise ProcessingCancelled("等待库维护门禁时已取消。")
    if deadline is not None and time.monotonic() >= deadline:
        raise LibraryBusyError(f"资料库正在使用，请稍后重试：{root}")
    time.sleep(0.025)


@lru_cache(maxsize=1)
def _windows():
    from .win_gate import WindowsGate
    return WindowsGate()


@contextmanager
def _lease(root, key, exclusive, deadline, control):
    if os.name == "nt":
        api = _windows()
        name = "Global\\ShiliaoKB." + api.sid + "." + key
        with api.mutex(name) as mutex:
            while True:
                wait = api.wait(mutex, 0)
                if wait in (0, 0x80):
                    try:
                        if exclusive:
                            if not api.occupied(name + ".active"):
                                yield
                                return
                        else:
                            ticket = api.ticket(name + ".active")
                            break
                    finally:
                        api.release(mutex)
                elif wait != 258:
                    api.fail()
                _pause(deadline, root, control)
            try:
                yield
            finally:
                api.close(ticket)
    else:
        import fcntl
        folder = Path("/tmp") / f"shiliao-kb-locks-{os.getuid()}"
        folder.mkdir(mode=0o700, exist_ok=True)
        st = folder.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise PermissionError("库外锁目录所有者或权限无效")
        fd = os.open(folder / key, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            while True:
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    _pause(deadline, root, control)
            yield
        finally:
            os.close(fd)


@contextmanager
def access(*paths: Path, exclusive=False, timeout=10.0, control=None, recovery=False):
    """Thread-bound exclusive admission, with process-wide shared tickets."""
    ordered = {canonical(p): Path(p).resolve() for p in paths}
    held = getattr(_owned, "paths", None)
    if held is None:
        held = _owned.paths = {}
    deadline = None if timeout is None else time.monotonic() + max(0, timeout)
    with ExitStack() as stack:
        for name, root in sorted(ordered.items()):
            if name in held:
                if exclusive and not held[name]:
                    raise LibraryBusyError("当前操作仍持有共享库会话。")
                continue
            key = hashlib.sha256(name.encode("utf-8")).hexdigest()
            stack.enter_context(_lease(root, key, exclusive, deadline, control))
            held[name] = exclusive
            stack.callback(held.pop, name)
            if not recovery:
                _check_available(root)
        yield
