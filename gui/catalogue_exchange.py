"""Desktop review of one or two catalogue files chosen by the native host."""
from __future__ import annotations

import secrets
import time

from src import catalogue_exchange
from src.library_inspection import readonly_database
from src.model_access.contracts import ProcessingCancelled


def _plans(service):
    plans = getattr(service, "_catalogue_plans", {})
    service._catalogue_plans = plans
    for handle, entry in list(plans.items()):
        if entry["generation"] != service.generation or entry["expires"] < time.monotonic():
            del plans[handle]
    return plans


def _page(entry, offset=0, status="all"):
    if type(offset) is not int or offset < 0 or status not in ("all", "conflict", "unmatched", "add", "fill", "same"):
        raise ValueError("题录预览分页无效。")
    plan = entry["review"]
    rows = [row for row in plan["rows"] if status == "all" or row["state"] == status]
    display = []
    for row in rows[offset:offset + 20]:
        patch = row.get("patch", {})
        changes = [f"{entry['labels'].get(name, name)} · {str(value)[:120]}" for name, value in patch.items()]
        display.append({"ref": row["ref"][:260], "title": row.get("title", "")[:200],
                        "identifier": row.get("identifier", "")[:180], "state": row["state"],
                        "reason": row["reason"][:1500], "changes": changes})
    return {"token": entry["token"], "counts": plan["counts"], "total": len(rows),
            "rows": display, "offset": offset, "status": status}


def action(service, root, generation, operation, args):
    handles = _plans(service)
    if operation != "table-select":
        entry = handles.get(args.get("handle"))
        if not entry:
            raise ValueError("目录表预览已失效，请重新选择。")
        if operation in ("table-page", "table-apply"):
            if not entry.get("token") or args.get("token") != entry["token"]:
                raise ValueError("目录表已变化，请重新预检。")
            if operation == "table-page":
                return _page(entry, args.get("offset", 0), args.get("status", "all"))
            if args.get("confirmed") is not True:
                raise ValueError("请核对变更后明确确认。")
    service._idle()

    def run(task, signal):
        def check():
            if signal.is_set():
                raise ProcessingCancelled("已取消批量编目。")
        if operation == "table-select":
            task.update(phase="reading", message="正在读取目录表字段")
            paths = args["paths"]
            info = catalogue_exchange.describe(root, paths, check)
            handle = secrets.token_hex(16)
            with service._guard:
                handles.clear()
                handles[handle] = dict(info, paths=paths, generation=generation, expires=time.monotonic() + 1800)
            return {"handle": handle, **info}
        if operation == "table-review":
            task.update(phase="checking", message="正在比对档号、原件摘要和著录值")
            mappings = args.get("mappings")
            if not isinstance(mappings, list):
                raise ValueError("请选择字段映射。")
            with readonly_database(root) as conn:
                review = catalogue_exchange.compare(conn, entry["paths"], mappings,
                                                      expected_files=entry["files"], cancel=check)
            check()
            with service._guard:
                entry.update(review=review, mappings=mappings, token=secrets.token_hex(16),
                             expires=time.monotonic() + 900)
            return _page(entry)
        task.update(phase="checking", message="正在核对原表和当前资料库")
        return catalogue_exchange.apply(root, entry["paths"], entry["mappings"], entry["review"]["signature"],
                                        cancel=check, committing=task.begin_commit)

    accepted = service.tasks.start_operation("catalogue-" + operation, run, generation=generation, title="批量编目")
    if operation == "table-apply":
        handles.pop(args["handle"], None)
    return accepted.json()
