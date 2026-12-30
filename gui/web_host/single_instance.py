"""当前 Windows 用户范围的单实例互斥与认证命名管道唤醒。"""
from __future__ import annotations

import ctypes
from hashlib import sha256
import json
from multiprocessing.connection import Client, Listener
import os
from pathlib import Path
import secrets
import threading
import time
import uuid


ERROR_ALREADY_EXISTS = 183


class SingleInstanceCoordinator:
    def __init__(self, runtime_root: str | Path, *, name: str = "shiliao-kb-web") -> None:
        self.runtime_root = Path(runtime_root)
        identity = f"{os.environ.get('USERNAME','')}|{Path.home()}|{name}".encode("utf-8")
        self.identity = sha256(identity).hexdigest()[:20]
        self.state_path = self.runtime_root / "single-instance.json"
        self.mutex_name = f"Local\\ShiliaoKB-{self.identity}"
        self._mutex = None
        self._listener: Listener | None = None
        self._thread: threading.Thread | None = None
        self._authkey = b""
        self._instance_id = ""
        self._callback = lambda: None
        self.ready = False

    def acquire(self, on_show) -> bool:
        if os.name != "nt":
            raise RuntimeError("Web 0 单实例验证当前仅支持 Windows。")
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        self._mutex = kernel32.CreateMutexW(None, False, self.mutex_name)
        if not self._mutex:
            raise OSError("无法创建单实例互斥量。")
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(self._mutex)
            self._mutex = None
            self._notify_existing()
            return False
        self._callback = on_show
        self._start_listener()
        return True

    def _start_listener(self) -> None:
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self._instance_id = uuid.uuid4().hex
        self._authkey = secrets.token_bytes(32)
        address = rf"\\.\pipe\ShiliaoKB-{self.identity}-{self._instance_id}"
        self._listener = Listener(address=address, family="AF_PIPE", authkey=self._authkey)
        payload = {"instance_id": self._instance_id, "address": address,
                   "authkey": self._authkey.hex(), "pid": os.getpid()}
        partial = self.state_path.with_suffix(".partial")
        partial.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(partial, 0o600)
        partial.replace(self.state_path)

        def serve():
            self.ready = True
            while self._listener:
                try:
                    connection = self._listener.accept()
                    message = connection.recv()
                    if message == {"action": "show"}:
                        self._callback()
                        connection.send({"ok": True})
                    elif message == {"action": "shutdown", "instance_id": self._instance_id}:
                        connection.send({"ok": True})
                        connection.close()
                        break
                    else:
                        connection.send({"ok": False})
                    connection.close()
                except (EOFError, OSError):
                    break
            self.ready = False

        self._thread = threading.Thread(target=serve, name="shiliao-single-instance", daemon=True)
        self._thread.start()

    def _notify_existing(self) -> None:
        deadline = time.monotonic() + 4
        last_error = None
        while time.monotonic() < deadline:
            try:
                payload = json.loads(self.state_path.read_text(encoding="utf-8"))
                connection = Client(payload["address"], family="AF_PIPE",
                                    authkey=bytes.fromhex(payload["authkey"]))
                connection.send({"action": "show"})
                response = connection.recv()
                connection.close()
                if response == {"ok": True}:
                    return
            except (OSError, ValueError, KeyError, EOFError) as exc:
                last_error = exc
                time.sleep(0.1)
        raise RuntimeError(f"另一个实例正在启动，但无法唤醒：{last_error}")

    def stop(self) -> None:
        listener = self._listener
        self._listener = None
        if listener:
            try:
                payload = json.loads(self.state_path.read_text(encoding="utf-8"))
                connection = Client(payload["address"], family="AF_PIPE",
                                    authkey=bytes.fromhex(payload["authkey"]))
                connection.send({"action": "shutdown", "instance_id": self._instance_id})
                connection.recv()
                connection.close()
            except Exception:
                try:
                    listener.close()
                except Exception:
                    pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            if payload.get("instance_id") == self._instance_id:
                self.state_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        if self._mutex:
            ctypes.windll.kernel32.CloseHandle(self._mutex)
            self._mutex = None
        self.ready = False
