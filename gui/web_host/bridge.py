"""暴露给 JavaScript 的最小白名单桥接。"""
from __future__ import annotations

from collections import OrderedDict
import re
import secrets
import threading
from typing import Callable

from src.version import __version__
from . import PROTOCOL_VERSION
from .tasks import TaskBusyError, TaskManager
from .preferences import PreferenceError, PreferenceStore


_REQUEST_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class BridgeError(ValueError):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class WebBridge:
    """只有本类显式声明的白名单方法会进入 ``window.pywebview.api``。"""

    def __init__(self, tasks: TaskManager, *, renderer: Callable[[], str],
                 tray_ready: Callable[[], bool], single_instance_ready: Callable[[], bool],
                 preferences: PreferenceStore | None = None,
                 self_test: bool = False, on_frontend_ready: Callable[[dict], None] | None = None) -> None:
        self._tasks = tasks
        self._renderer = renderer
        self._tray_ready = tray_ready
        self._single_instance_ready = single_instance_ready
        self._self_test = self_test
        self._preferences = preferences
        self._on_frontend_ready = on_frontend_ready
        self._token = secrets.token_urlsafe(32)
        self._generation = 1
        self._lock = threading.RLock()
        self._cache: OrderedDict[str, dict] = OrderedDict()
        self.frontend_ready = threading.Event()
        self.frontend_details: dict = {}

    def _request(self, payload) -> tuple[dict, str]:
        if not isinstance(payload, dict):
            raise BridgeError("invalid_request", "请求必须是对象。")
        request_id = payload.get("request_id")
        if not isinstance(request_id, str) or not _REQUEST_RE.fullmatch(request_id):
            raise BridgeError("invalid_request", "request_id 无效。")
        return payload, request_id

    def _authorize(self, payload) -> tuple[dict, str]:
        payload, request_id = self._request(payload)
        if not secrets.compare_digest(str(payload.get("bridge_token") or ""), self._token):
            raise BridgeError("unauthorized", "桌面桥接会话无效，请重新载入页面。")
        return payload, request_id

    def _ok(self, request_id: str, data) -> dict:
        return {"ok": True, "protocol": PROTOCOL_VERSION, "request_id": request_id,
                "generation": self._generation, "data": data}

    def _error(self, request_id: str, exc: BaseException) -> dict:
        if isinstance(exc, BridgeError):
            code, message, retryable = exc.code, str(exc), exc.retryable
        elif isinstance(exc, TaskBusyError):
            code, message, retryable = "busy", str(exc), True
        elif isinstance(exc, PreferenceError):
            code, message, retryable = "invalid_preferences", str(exc), False
        else:
            code, message, retryable = "internal_error", "桌面宿主操作失败，请查看本地日志。", False
        return {"ok": False, "protocol": PROTOCOL_VERSION, "request_id": request_id,
                "generation": self._generation,
                "error": {"code": code, "message": message, "retryable": retryable}}

    def _call(self, payload, operation, *, cache: bool = False) -> dict:
        request_id = "invalid"
        try:
            payload, request_id = self._authorize(payload)
            if cache:
                with self._lock:
                    if request_id in self._cache:
                        return self._cache[request_id]
            response = self._ok(request_id, operation(payload))
            if cache:
                with self._lock:
                    self._cache[request_id] = response
                    self._cache.move_to_end(request_id)
                    while len(self._cache) > 256:
                        self._cache.popitem(last=False)
            return response
        except BaseException as exc:  # pywebview 不应把 traceback 透给前端
            return self._error(request_id, exc)

    def bootstrap(self, payload) -> dict:
        request_id = "invalid"
        try:
            payload, request_id = self._request(payload)
            client = payload.get("client")
            if client not in {"web0-vue", "web1-vue"}:
                raise BridgeError("unsupported_client", "前端协议版本不兼容。")
            return self._ok(request_id, {
                "bridge_token": self._token,
                "app_version": __version__,
                "renderer": self._renderer() or "initializing",
                "webview_ready": True,
                "tray_ready": self._tray_ready(),
                "single_instance_ready": self._single_instance_ready(),
                "self_test": self._self_test,
            })
        except BaseException as exc:
            return self._error(request_id, exc)

    def ping(self, payload) -> dict:
        def operation(data):
            text = data.get("text")
            if not isinstance(text, str) or len(text) > 256:
                raise BridgeError("invalid_input", "ping 文本无效。")
            return {"text": text}
        return self._call(payload, operation)

    def task_start(self, payload) -> dict:
        return self._call(payload, lambda _data: self._tasks.start_probe().json(), cache=True)

    def task_snapshot(self, payload) -> dict:
        return self._call(payload, lambda _data: self._tasks.snapshot().json())

    def task_cancel(self, payload) -> dict:
        return self._call(payload, lambda _data: self._tasks.cancel().json(), cache=True)

    def preferences_load(self, payload) -> dict:
        return self._call(payload, lambda _data: self._preferences.load() if self._preferences else
                          {"values": {}, "warning": "偏好服务未启用。"})

    def preferences_save(self, payload) -> dict:
        def operation(data):
            if not self._preferences:
                raise BridgeError("unavailable", "偏好服务未启用。")
            return self._preferences.save(data.get("values"))
        return self._call(payload, operation)

    def report_frontend_ready(self, payload) -> dict:
        def operation(data):
            details = data.get("details")
            if not isinstance(details, dict):
                raise BridgeError("invalid_input", "前端就绪信息无效。")
            safe = {str(key)[:40]: value for key, value in details.items()
                    if isinstance(value, (str, int, float, bool, list, type(None)))}
            self.frontend_details = safe
            self.frontend_ready.set()
            if self._on_frontend_ready:
                self._on_frontend_ready(safe)
            return {"accepted": True}
        return self._call(payload, operation, cache=True)
