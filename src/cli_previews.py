"""Short-lived continuation records for local, separate CLI invocations."""
from __future__ import annotations

import json
import os
import re
import time

from .db import LIB_DB_NAME
from .library_inspection import latest_schema, readonly_database, validate_schema
from .maintenance_gate import is_reparse
from .runtime_paths import runtime_dir


def library_identity(root):
    with readonly_database(root) as conn:
        if validate_schema(conn) != latest_schema():
            raise ValueError("请先备份并升级资料库。")
        uid = conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()[0]
        st = (root / LIB_DB_NAME).stat()
        return [str(root.resolve()), uid, st.st_dev, st.st_ino]


def _directory():
    path = runtime_dir() / "cli-previews"
    path.mkdir(mode=0o700, exist_ok=True)
    if is_reparse(path):
        raise ValueError("预检目录不能使用重解析点。")
    return path


def _file(kind, token):
    if kind not in ("field", "import", "evidence") or not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("预检标识无效，请重新预检。")
    return _directory() / f"{kind}-{token}.json"


def save_preview(root, kind, token, preview, seconds):
    path = _file(kind, token)
    now = time.time()
    for item in path.parent.glob("*.json"):
        if re.fullmatch(r"(?:field|import|evidence)-[0-9a-f]{32}\.json", item.name):
            try:
                if not is_reparse(item) and now - item.stat().st_mtime > 3600:
                    item.unlink()
            except OSError:
                pass
    data = {"library": library_identity(root), "created": now, "expires": now + seconds,
            "kind": kind, "token": token, "preview": preview}
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)


def load_preview(root, kind, token):
    path = _file(kind, token)
    if not path.is_file() or is_reparse(path):
        raise ValueError("预检记录不存在或已使用，请重新预检。")
    data = json.loads(path.read_text(encoding="utf8"))
    now = time.time()
    if (not isinstance(data, dict) or data.get("kind") != kind or data.get("token") != token
            or type(data.get("created")) not in (int, float) or type(data.get("expires")) not in (int, float)
            or not data["created"] <= now < data["expires"] or not isinstance(data.get("preview"), dict)
            or data["expires"] - data["created"] > (300 if kind == "field" else 900)
            or data.get("library") != library_identity(root)):
        raise ValueError("预检已过期或资料库发生变化，请重新预检。")
    return data["preview"], time.monotonic() + data["expires"] - now


def consume_preview(kind, token):
    _file(kind, token).unlink()


def consume_field(host, token, field_id):
    impact, expiry = load_preview(host.root, "field", token)
    if not field_id or impact["id"] != field_id:
        raise ValueError("确认字段与预览不一致，请重新预览。")
    # Only the invocation that consumes the record may perform the operation.
    # catalogue_admin rechecks every affected value under the library lock.
    consume_preview("field", token)
    host._field_previews[token] = host.generation, expiry, impact
