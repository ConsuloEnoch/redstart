"""Estimate additional disk usage per volume before staging a library operation."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

from .db import LIB_DB_NAME

_MIB = 1024 ** 2


def _volume(path):
    folder = Path(path).resolve()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    if not folder.is_dir():
        raise ValueError("预计写入位置不是目录")
    return folder.stat().st_dev, folder.anchor, shutil.disk_usage(folder).free


def plan_space(*allocations):
    """Sum simultaneous allocations. Existing files are already charged to free space."""
    groups = {}
    for path, role, amount in allocations:
        if amount <= 0:
            continue
        device, label, free = _volume(path)
        group = groups.setdefault(device, dict(volume=label, free_bytes=free,
                                              required_bytes=0, parts={}))
        group["free_bytes"] = min(group["free_bytes"], free)
        group["parts"][role] = group["parts"].get(role, 0) + amount
        group["required_bytes"] += amount
    for group in groups.values():
        # Regional peaks (SQLite temp data, metadata, cluster rounding) vary.
        margin = min(256 * _MIB, max(4 * _MIB, group["required_bytes"] // 20))
        group["margin_bytes"] = margin
        group["required_bytes"] += margin
        group["enough"] = group["free_bytes"] >= group["required_bytes"]
    return list(groups.values())


def space_error(groups):
    return "；".join(
        f"{group['volume']}（{'、'.join(group['parts'])}）空间不足，"
        f"预计需 {group['required_bytes'] / _MIB:,.1f} MiB，可用 {group['free_bytes'] / _MIB:,.1f} MiB"
        for group in groups if not group["enough"]
    )


def require_space(groups):
    error = space_error(groups)
    if error:
        raise OSError(error)


def database_size(root):
    db = Path(root) / LIB_DB_NAME
    wal = db.with_name(db.name + "-wal")
    return db.stat().st_size + (wal.stat().st_size if wal.is_file() else 0)


def backup_plan(root, out, items, *, extra=()):
    """Allow for a non-compressible ZIP, staged database and concurrent self-check."""
    size = database_size(root)
    raw = size + sum(length for _, length in items)
    zip_estimate = raw + raw // 100 + sum(2048 + 4 * len(name.encode("utf-8")) for name, _ in items)
    base = [*extra, (out, "数据库副本", size), (out, "快照压缩包", zip_estimate)]
    preferred = os.environ.get("SK_TEMP_DIR", "").strip()
    candidates = [Path(preferred)] if preferred else []
    candidates.extend([Path(tempfile.gettempdir()), Path(out)])
    for folder in candidates:
        if folder != Path(out) and (not folder.is_dir() or folder.resolve().is_relative_to(Path(root).resolve())):
            continue
        plan = plan_space(*base, (folder, "快照自校验", size))
        if not space_error(plan):
            return plan, folder
    return plan, Path(out)


def pending_imports(conn):
    """Count unregistered inputs from active, persisted desktop tasks only."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name='pending_jobs'").fetchone():
        return 0
    row = conn.execute("""
        SELECT coalesce(sum(max(0,coalesce(json_extract(f.value,'$.bytes'),0)
                                  -coalesce(json_extract(f.value,'$.bytes_done'),0))),0)
        FROM pending_jobs h JOIN jobs j ON j.id=h.job_id,
             json_each(CASE WHEN json_valid(j.params) THEN j.params ELSE '{}' END,'$.file_progress') f
        WHERE h.status IN ('pending','running') AND h.kind='ingest'
          AND f.type='object' AND json_extract(f.value,'$.file_id') IS NULL
    """).fetchone()
    return int(row[0])


def import_plan(root, *, originals, text_bytes, pages, reserved=0):
    # Estimates include normalized text, tokenized text, revisions, FTS and
    # journal writes. OCR has no byte count before submission; budget per page.
    growth = 6 * text_bytes + 8192 * pages
    return plan_space((root, "在途原件", reserved), (root, "新增原件", originals),
                      (root, "正文、索引及写入日志", growth))
