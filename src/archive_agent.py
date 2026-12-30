"""Small offline archive queries and bounded, page-addressable preview diagnostics."""
from __future__ import annotations

from collections import Counter
import json
import zlib

from . import archive_status
from .archive_import import archive_receipt
from .service_errors import ServiceError


LIMIT = {"type": "integer", "minimum": 1, "maximum": 100}
OFFSET = {"type": "integer", "minimum": 0, "maximum": 2**63 - 1}
SCOPES = ("all", "blocked", "review", "create", "fill", "candidate", "skip")
QUERIES = {
    "archive_status": archive_status.SCHEMA,
    "archive_receipt": {
        "description": "按档案预检的 submission_id 查询已持久提交的逐件身份。按 next_after 继续。未找到时先查现状，勿自动重发。",
        "properties": {"submission_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                       "after": OFFSET, "limit": LIMIT},
        "required": ["submission_id"],
    },
}


def query(root, name, params, cancel=None):
    schema = QUERIES[name]
    if (not isinstance(params, dict) or set(params) - schema["properties"].keys()
            or set(schema["required"]) - params.keys() or any(v is None for v in params.values())):
        raise ValueError("请核对档案查询参数。")
    if name == "archive_status":
        return archive_status.archive_status(root, **params, cancel=cancel)
    return archive_receipt(root, **params)


def _match(row, scope):
    return scope == "all" or row["action"] == scope or scope == "review" and row.get("issues")


class PreviewRows:
    """Keep compact blocks in the ticket. Never retain source texts in a row."""
    def __init__(self):
        self._pending = []
        self._blocks = []
        self.size = 0

    def add(self, row):
        self._pending.append(row)
        if len(self._pending) >= 100:
            self._flush()

    def _flush(self):
        if not self._pending:
            return
        counts = Counter(r["action"] for r in self._pending)
        counts["all"] = len(self._pending)
        counts["review"] = sum(bool(r.get("issues")) for r in self._pending)
        data = zlib.compress(json.dumps(self._pending, ensure_ascii=False).encode(), level=1)
        self.size += len(data)
        if self.size > 16 << 20:
            raise ServiceError("preview_too_large", "预检明细过大，请将来源分批。")
        self._blocks.append((counts, data))
        self._pending.clear()

    def page(self, *, scope="all", offset=0, limit=50):
        if (scope not in SCOPES or type(offset) is not int or not 0 <= offset < 2**63
                or type(limit) is not int or not 1 <= limit <= 100):
            raise ValueError("预检明细范围或分页无效。")
        self._flush()
        total, rows = 0, []
        for counts, data in self._blocks:
            if total + counts[scope] > offset and len(rows) < limit:
                matches = [r for r in json.loads(zlib.decompress(data)) if _match(r, scope)]
                start = max(offset - total, 0)
                rows.extend(matches[start:start + limit - len(rows)])
            total += counts[scope]
        end = offset + len(rows)
        return {"scope": scope, "total": total, "offset": offset, "rows": rows, "more": end < total,
                "next_offset": end if end < total else None}
