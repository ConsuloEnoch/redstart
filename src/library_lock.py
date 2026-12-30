"""资料库跨进程独占锁（Windows msvcrt / POSIX fcntl）。"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager,ExitStack
from dataclasses import dataclass,field
from pathlib import Path


from .maintenance_gate import LibraryBusyError, access


_guard = threading.RLock()
_held: dict[str, object] = {}
_thread_locks: dict[str, object] = {}


@dataclass
class _Owner:
    file: object
    thread_id: int
    transactions: object = field(default_factory=threading.RLock)
    active: bool = True


def _key(path):return str(Path(path).resolve()).casefold()


def _library_lock_owner(root):
    """Capture only the calling thread's live legacy library ownership."""
    with _guard:
        owner=_held.get(_key(Path(root)/'.shiliao.lock'))
        return owner if owner and owner.active and owner.thread_id==threading.get_ident() else None


def _continue(control):
    if control is not None and not control():
        from .model_access.contracts import ProcessingCancelled
        raise ProcessingCancelled('等待资料库资源时已取消。')


def _wait(deadline,path):
    if deadline is not None and time.monotonic()>=deadline:
        raise LibraryBusyError(f'资料库资源正被其他任务或进程占用：{path.parent}')
    time.sleep(.05)


def _acquire_local(lock,deadline,path,control):
    while True:
        _continue(control)
        if lock.acquire(blocking=False):return
        _wait(deadline,path)


def _try_lock(fh) -> bool:
    fh.seek(0)
    if os.name == "nt":
        import msvcrt
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    fh.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextmanager
def _path_lock(path,*,timeout,control=None,inherited=None):
    path=Path(path).resolve();key=_key(path)
    deadline=None if timeout is None else time.monotonic()+max(0.0,timeout)
    with _guard:
        local=_thread_locks.setdefault(key,threading.RLock())
        owner=_held.get(key)
        borrowed=owner is inherited and owner is not None and owner.active and owner.thread_id!=threading.get_ident()
    if borrowed:
        # Parser workers belonging to a legacy CLI operation may use its live
        # ownership while the CLI thread waits for their futures. Other tasks
        # cannot borrow it; each borrowed transaction is still serialized.
        _acquire_local(owner.transactions,deadline,path,control)
        try:
            with _guard:valid=_held.get(key) is owner and owner.active
            if valid:
                yield
                return
        finally:owner.transactions.release()
    while True:
        # Never invoke a pause/cancel callback while holding the local gate and
        # waiting for another process: queue acceptance may itself need this gate.
        _continue(control)
        if not local.acquire(blocking=False):
            _wait(deadline,path);continue
        with _guard:owner=_held.get(key)
        if owner and owner.active and owner.thread_id==threading.get_ident():
            # A nested legacy ingest/reocr context can span all HTTP work too;
            # do not hold the worker transaction gate across this user scope.
            try:yield
            finally:local.release()
            return
        fh=None
        try:
            path.parent.mkdir(parents=True,exist_ok=True)
            fh=path.open('a+b')
            if path.stat().st_size==0:fh.write(b'0');fh.flush()
            acquired=_try_lock(fh)
        except BaseException:
            if fh is not None:fh.close()
            local.release();raise
        if acquired:break
        fh.close();local.release();_wait(deadline,path)
    owner=_Owner(fh,threading.get_ident())
    with _guard:_held[key]=owner
    try:yield
    finally:
        try:
            with owner.transactions:
                with _guard:owner.active=False;_held.pop(key,None)
                try:_unlock(fh)
                finally:fh.close()
        finally:local.release()


@contextmanager
def library_lock(root: str | Path, *, timeout: float | None = 10.0,control=None,_owner=None):
    """Exclusive process/thread write gate; same-thread nesting is reentrant.

    control is an optional no-argument positive continue callback, checked while
    waiting. Legacy callers retain their original whole-operation ownership.
    """
    with access(Path(root), timeout=timeout, control=control):
        with _path_lock(Path(root)/'.shiliao.lock',timeout=timeout,control=control,inherited=_owner):yield


@contextmanager
def source_scope_lock(root,file_ids,control=None,*,timeout=None):
    """Lease sorted source IDs across requests, without holding a library gate."""
    values=list(file_ids)
    if any(type(value) is not int or value<1 for value in values):raise ValueError('来源文件 ID 无效。')
    deadline=None if timeout is None else time.monotonic()+max(0.0,timeout)
    coarse_owner=_library_lock_owner(root)
    with ExitStack() as stack:
        stack.enter_context(access(Path(root), timeout=timeout, control=control))
        for fid in sorted(set(values)):
            # Legacy CLI owns the whole library before reaching this function.
            # It must never wait behind a GUI source owner that needs the library
            # for its next short commit. Fail fast and release the CLI coarse gate.
            remaining=0.0 if coarse_owner is not None else None if deadline is None else max(0.0,deadline-time.monotonic())
            stack.enter_context(_path_lock(Path(root)/'.shiliao-source-locks'/f'{fid}.lock',timeout=remaining,control=control))
        _continue(control)
        yield

@contextmanager
def version_scope_lock(root, version_id, *, control=None):
    if type(version_id) is not int or version_id < 1:
        raise ValueError("版本身份无效")
    with access(Path(root),control=control):
        with _path_lock(Path(root)/'.shiliao-source-locks'/f'version-{version_id}.lock',timeout=None,control=control):
            yield
