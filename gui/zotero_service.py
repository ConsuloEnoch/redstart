"""Sidecar 侧的 Zotero 书目关联与 Word 引文桥接窄服务层。

校验库 generation 与参数，把 HTTP 请求与数据库锁严格隔离；支持批量提交取消。
"""
from __future__ import annotations

from pathlib import Path
import threading
from typing import Any

from src.cite import export_bib, export_csl_json
from src.zotero_bridge import ZoteroBridgeClient, ZoteroBridgeError, ZoteroLinkService
from .catalogue_actions import checked_ids


def _service(desktop) -> ZoteroLinkService:
    svc = getattr(desktop, "_zotero_service", None)
    if svc is None:
        svc = ZoteroLinkService(ZoteroBridgeClient())
        desktop._zotero_service = svc
    return svc


def _require_string(value: Any, name: str, max_len: int = 256) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise ZoteroBridgeError("invalid_request", f"参数 {name} 无效。")
    return value.strip()


def dispatch(desktop, method: str, params: dict[str, Any], *,
             cancel_event: threading.Event | None = None) -> dict[str, Any]:
    svc = _service(desktop)

    if method == "zotero.status":
        return svc.bridge_status()

    if method == "zotero.word-status":
        return svc.word_citation_status(_require_string(params.get("request_id"), "request_id", 80))

    if method == "zotero.word-revoke":
        return svc.revoke_word_citation(_require_string(params.get("request_id"), "request_id", 80))

    # 以下操作均绑定已打开的真实资料库 generation。
    generation = _require_string(params.get("generation"), "generation", 128)
    root: Path = desktop._library(generation)

    if method == "zotero.collections":
        instance_id = _require_string(params.get("instance_id"), "instance_id", 128)
        return {"generation": generation, **svc.list_collections(params.get("library"), instance_id)}

    if method == "zotero.links":
        ids = checked_ids(params.get("ids"))
        return {"generation": generation, **svc.list_links(root, ids)}

    if method == "zotero.search":
        ids = checked_ids([params.get("doc_id")])
        query = params.get("query")
        if query is not None and (not isinstance(query, str) or len(query) > 500):
            raise ZoteroBridgeError("invalid_request", "搜索词无效。")
        limit = int(params.get("limit", 30))
        if limit < 1 or limit > 100:
            raise ZoteroBridgeError("invalid_request", "候选数量上限须在 1–100 之间。")
        return svc.search_candidates(
            root, ids[0], zotero_library=params.get("library"), query=query, limit=limit,
        )

    if method == "zotero.bind":
        ids = checked_ids([params.get("doc_id")])
        key = _require_string(params.get("item_key"), "item_key", 16)
        return svc.bind_existing(root, ids[0], zotero_library=params.get("library"), item_key=key)

    if method == "zotero.preview-create":
        ids = checked_ids(params.get("ids"))
        overrides = params.get("overrides")
        if overrides is not None and not isinstance(overrides, dict):
            raise ZoteroBridgeError("invalid_request", "预览覆盖参数无效。")
        return svc.preview_create(
            root, generation, ids, zotero_library=params.get("library"),
            collection=params.get("collection"), overrides=overrides,
        )

    if method == "zotero.commit-create":
        token = _require_string(params.get("preview_token"), "preview_token", 128)
        overrides = params.get("overrides")
        if overrides is not None and not isinstance(overrides, dict):
            raise ZoteroBridgeError("invalid_request", "提交覆盖参数无效。")
        selected = checked_ids(params["selected_ids"]) if "selected_ids" in params else None
        return svc.commit_create(root, generation, token, overrides=overrides, selected_ids=selected,
                                 cancel_event=cancel_event)

    if method == "zotero.preview-update":
        ids = checked_ids(params.get("ids"))
        return svc.preview_update(root, generation, ids)

    if method == "zotero.commit-update":
        token = _require_string(params.get("preview_token"), "preview_token", 128)
        selections = params.get("selections") or {}
        if not isinstance(selections, dict):
            raise ZoteroBridgeError("invalid_request", "字段选择参数无效。")
        return svc.commit_update(root, generation, token, selections=selections, cancel_event=cancel_event)

    if method == "zotero.reconcile":
        req_id = _require_string(params.get("request_id"), "request_id", 80)
        return svc.reconcile_uncertain(root, req_id)

    if method == "zotero.open":
        ids = checked_ids([params.get("doc_id")])
        return svc.open_in_zotero(root, ids[0])

    if method == "zotero.unlink":
        ids = checked_ids(params.get("ids"))
        return svc.unlink(root, ids)

    if method == "zotero.word-prepare":
        ids = checked_ids(params.get("ids"))
        ttl = int(params.get("ttl_seconds", 600))
        return svc.prepare_word_citation(root, ids, ttl_seconds=ttl)

    if method == "zotero.export":
        ids = checked_ids(params.get("ids"))
        fmt = _require_string(params.get("format"), "format", 16)
        if fmt == "bibtex":
            path = export_bib(root, doc_ids=ids)
        elif fmt == "csl-json":
            path = export_csl_json(root, doc_ids=ids)
        else:
            raise ZoteroBridgeError("invalid_request", "导出格式仅支持 bibtex 或 csl-json。")
        return {"format": fmt, "path": path, "count": len(ids)}

    raise ZoteroBridgeError("unknown_method", f"未知 Zotero 方法：{method}")
