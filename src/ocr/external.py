"""可选 OCR 包的持久 JSONL 客户端。"""
from __future__ import annotations

import itertools
import json
import logging
import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path

from .base import PageResult
from ..model_access.contracts import Capabilities
from ..model_access.normalizers import normalize_result

PROTOCOL_VERSION = 1
_log = logging.getLogger("shiliao")


def worker_command(device: str) -> list[str]:
    explicit = os.environ.get("SK_OCR_WORKER", "").strip()
    if explicit:
        parts=shlex.split(explicit,posix=False)
        # Windows 的 posix=False 保留引号；Popen(list) 需要未加引号的参数。
        return [part[1:-1] if len(part)>1 and part[0]==part[-1] and part[0] in {'"',"'"} else part for part in parts]
    program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    profile = "cuda126" if device == "gpu" else "cpu"
    exe = program_data / "ShiliaoKB" / "ocr-packs" / profile / "ocr-worker.exe"
    if exe.is_file():
        return [str(exe), "--device", device]
    raise FileNotFoundError(
        f"未安装水渠 OCR {profile} 包。可设置 SK_OCR_WORKER 指向 worker。")


class ExternalOCREngine:
    """一个实例对应一个常驻 worker；多路并发各自持有独立进程。"""

    def __init__(self, *, device: str = "auto", command: list[str] | None = None):
        if device == "auto":
            program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
            gpu = program_data / "ShiliaoKB" / "ocr-packs" / "cuda126" / "ocr-worker.exe"
            resolved = "gpu" if gpu.is_file() else "cpu"
        else:
            resolved = "gpu" if device == "gpu" else "cpu"
        self.device = resolved
        self._command = command or worker_command(resolved)
        self._proc = subprocess.Popen(
            self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="sk-ocr-worker-stderr", daemon=True)
        self._stderr_thread.start()
        hello = self._request("ping")
        if hello.get("protocol") != PROTOCOL_VERSION:
            self.close()
            raise RuntimeError("OCR worker 协议版本不兼容")
        self.name = str(hello.get("engine") or f"external-ppocr-{resolved}")
        self.capabilities=Capabilities.from_dict(hello.get('capabilities')) if hello.get('capabilities') else Capabilities(parse_image=True,blocks=True,thread_safe=True)
        self.diagnostics=hello.get('diagnostics',{})

    def _drain_stderr(self) -> None:
        if self._proc.stderr is None:
            return
        # 原生库可能输出 GBK/任意字节；日志不是协议，不能让 drain 线程退出堵住 pipe。
        for line in self._proc.stderr.buffer:
            _log.debug("OCR worker: %s", line.decode('utf-8',errors='replace').rstrip())

    def _request(self, op: str, **payload) -> dict:
        with self._lock:
            if self._proc.poll() is not None:
                raise RuntimeError(f"OCR worker 已退出: {self._proc.returncode}")
            request_id = next(self._ids)
            request = {"protocol": PROTOCOL_VERSION, "id": request_id,
                       "op": op, **payload}
            assert self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
            line = self._proc.stdout.readline()
            if not line:
                raise RuntimeError("OCR worker 未返回结果")
            response = json.loads(line)
            if response.get("id") != request_id:
                raise RuntimeError("OCR worker 响应序号错乱")
            if not response.get("ok"):
                raise RuntimeError(str(response.get("error") or "OCR worker 失败"))
            return response

    def ocr_image(self, image_path: str) -> PageResult:
        response = self._request("ocr", image_path=str(image_path))
        return normalize_result(response,engine=self.name)

    def close(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is None or proc.poll() is not None:
            return
        try:
            self._request("shutdown")
        except Exception:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    def __del__(self):  # pragma: no cover - 解释器收尾兜底
        try:
            self.close()
        except Exception:
            pass

