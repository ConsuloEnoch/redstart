"""Codec for portable source-location URIs (``shiliao:loc/...`` and ``shiliao:edition/...``).

No OS custom URL protocol is registered. URIs are pasted into the desktop app
or passed via ``Redstart.exe --locate <uri>`` (Electron second-instance).
"""
from __future__ import annotations

import base64
import json
from typing import Any

LOC_PREFIX = "shiliao:loc/"
EDITION_PREFIX = "shiliao:edition/"
MAX_URI_BYTES = 16_384


def _normalize_ranges(raw: Any) -> list[dict[str, int]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 32:
        raise ValueError("定位区间列表无效。")
    out: list[dict[str, int]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("定位区间项无效。")
        start = item.get("start")
        end = item.get("end")
        if type(start) is not int or type(end) is not int or start < 0 or end < start:
            raise ValueError("定位区间起止偏移无效。")
        out.append({"start": start, "end": end})
    return out


def build_location_uri(location: dict[str, Any]) -> str:
    """Encode a validated ReaderLocation dict into ``shiliao:loc/<base64url-json>``."""
    lib_uuid = str(location.get("libraryUuid") or "").strip()
    doc_uuid = str(location.get("documentUuid") or "").strip()
    page_uuid = str(location.get("pageUuid") or "").strip()
    if not lib_uuid or not doc_uuid or not page_uuid:
        raise ValueError("生成定位链接需要 libraryUuid、documentUuid 和 pageUuid。")

    payload: dict[str, Any] = {
        "v": 1,
        "libraryUuid": lib_uuid,
        "documentUuid": doc_uuid,
        "pageUuid": page_uuid,
    }
    for key in ("versionUuid", "revisionId", "textVersion", "bookPageLabel"):
        val = location.get(key)
        if isinstance(val, str) and val.strip():
            payload[key] = val.strip()
    for key in ("docId", "pageNo", "pageId"):
        val = location.get(key)
        if type(val) is int and val >= 1:
            payload[key] = val
    ranges = _normalize_ranges(location.get("ranges"))
    if ranges:
        payload["ranges"] = ranges

    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    uri = LOC_PREFIX + encoded
    if len(uri.encode("utf-8")) > MAX_URI_BYTES:
        raise ValueError("定位链接超过长度上限（16 KiB）。")
    return uri


def with_passage_locations(passage: dict[str, Any]) -> dict[str, Any]:
    """Attach a link per source span without modifying a cached passage."""
    spans = []
    for span in passage.get("spans", []):
        uri = None
        if all(span.get(k) for k in ("libraryUuid", "documentUuid", "pageUuid")):
            uri = build_location_uri(span)
        spans.append({**span, "locationUri": uri})
    return {**passage, "spans": spans}


def parse_location_uri(uri: str) -> dict[str, Any]:
    """Parse ``shiliao:loc/...`` or legacy ``shiliao:edition/...`` into a normalized dict."""
    if not isinstance(uri, str):
        raise ValueError("定位链接须为文本。")
    text = uri.strip()
    if not text or len(text.encode("utf-8")) > MAX_URI_BYTES:
        raise ValueError("定位链接为空或超过长度上限（16 KiB）。")

    if text.startswith(LOC_PREFIX):
        token = text[len(LOC_PREFIX):].strip()
        if not token:
            raise ValueError("定位链接内容为空。")
        padded = token + "=" * (-len(token) % 4)
        try:
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception as exc:
            raise ValueError("定位链接编码或 JSON 无效。") from exc
        if not isinstance(data, dict):
            raise ValueError("定位链接负载无效。")
        lib_uuid = str(data.get("libraryUuid") or "").strip()
        doc_uuid = str(data.get("documentUuid") or "").strip()
        page_uuid = str(data.get("pageUuid") or "").strip()
        if not lib_uuid or not doc_uuid or not page_uuid:
            raise ValueError("定位链接缺少库、文献或页面身份。")
        out: dict[str, Any] = {
            "kind": "loc",
            "libraryUuid": lib_uuid,
            "documentUuid": doc_uuid,
            "pageUuid": page_uuid,
        }
        for key in ("versionUuid", "revisionId", "textVersion", "bookPageLabel"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                out[key] = val.strip()
        for key in ("docId", "pageNo", "pageId"):
            val = data.get(key)
            if type(val) is int and val >= 1:
                out[key] = val
        ranges = _normalize_ranges(data.get("ranges"))
        if ranges:
            out["ranges"] = ranges
        return out

    if text.startswith(EDITION_PREFIX):
        raw_json = text[len(EDITION_PREFIX):].strip()
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError("版本修订链接 JSON 无效。") from exc
        if not isinstance(data, dict):
            raise ValueError("版本修订链接负载无效。")
        lib_uuid = str(data.get("libraryUuid") or "").strip()
        doc_uuid = str(data.get("documentUuid") or "").strip()
        ver_uuid = str(data.get("versionUuid") or "").strip()
        page_uuid = str(data.get("pageUuid") or "").strip()
        if not (lib_uuid and doc_uuid and ver_uuid and page_uuid):
            raise ValueError("版本修订链接缺少必需身份字段。")
        out = {
            "kind": "edition",
            "libraryUuid": lib_uuid,
            "documentUuid": doc_uuid,
            "versionUuid": ver_uuid,
            "pageUuid": page_uuid,
        }
        if isinstance(data.get("revisionId"), str) and data["revisionId"].strip():
            out["revisionId"] = data["revisionId"].strip()
        hl = data.get("highlight")
        if isinstance(hl, dict) and type(hl.get("from")) is int and type(hl.get("to")) is int:
            if hl["from"] >= 0 and hl["to"] >= hl["from"]:
                out["highlight"] = {"from": hl["from"], "to": hl["to"]}
        return out

    raise ValueError("不支持的链接前缀；请粘贴 shiliao:loc/... 或 shiliao:edition/...。")
