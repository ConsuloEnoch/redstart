"""可选 OCR 包入口：stdin/stdout 上的版本化 JSONL 协议。"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import traceback

from .external import PROTOCOL_VERSION
from .ppocr import PPOcrEngine


_wire=None
def _send(payload: dict) -> None:
    stream=_wire or sys.stdout
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def main(argv: list[str] | None = None) -> int:
    global _wire
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", choices=("cpu", "gpu"), default="cpu")
    ap.add_argument("--offline", action="store_true", help="仅使用已有模型缓存")
    args = ap.parse_args(argv)
    _wire=os.fdopen(os.dup(sys.stdout.fileno()),'w',encoding='utf-8',buffering=1)
    os.dup2(sys.stderr.fileno(),sys.stdout.fileno());sys.stdout=sys.stderr
    with contextlib.redirect_stdout(sys.stderr):
        engine = PPOcrEngine(device=args.device, offline=args.offline)
    for line in sys.stdin:
        try:
            req = json.loads(line)
            rid = req.get("id")
            if req.get("protocol") != PROTOCOL_VERSION:
                raise ValueError("protocol mismatch")
            op = req.get("op")
            if op == "ping":
                _send({"id": rid, "ok": True, "protocol": PROTOCOL_VERSION,
                       "engine": engine.name,'capabilities':engine.capabilities.to_dict(),
                       'diagnostics':engine.diagnostics})
            elif op == "ocr":
                with contextlib.redirect_stdout(sys.stderr):
                    result = engine.ocr_image(req["image_path"])
                _send({"id": rid, "ok": True, **result.to_dict()})
            elif op == "shutdown":
                _send({"id": rid, "ok": True})
                engine.close()
                return 0
            else:
                raise ValueError(f"unknown op: {op}")
        except BaseException as exc:
            _send({"id": locals().get("rid"), "ok": False,
                   "error": f"{type(exc).__name__}: {exc}"})
            traceback.print_exc(file=sys.stderr)
    engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

