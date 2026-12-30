"""水渠（Redstart）与 Zotero 的书目关联及 Word 引文桥接核心。

仅依赖 Python 标准库；所有对 Zotero 加载项本机端点的请求显式绕过系统代理，
并放在库锁之外执行。本地关联记录以文献不可变 UUID（documents.uuid）为主键。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

from .db import LIB_DB_NAME, connect
from .library_lock import library_lock

SCHEMA = 1
KEY_ALPHABET = "23456789ABCDEFGHIJKLMNPQRSTUVWXYZ"
KEY_RE = re.compile(r"^[23456789ABCDEFGHIJKLMNPQRSTUVWXYZ]{8}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
DEFAULT_HANDOFF_TTL = 600
PREVIEW_TTL_SECONDS = 900
ACCEPTED_VERIFY_TIMEOUT = 45.0

# Zotero 常见条目类型及其支持的书目字段子集（服务端仍按实际 schema 兜底校验）。
ITEM_TYPE_FIELDS: dict[str, set[str]] = {
    "book": {"title", "publisher", "place", "date", "ISBN", "edition", "archive", "archiveLocation", "callNumber", "extra"},
    "manuscript": {"title", "place", "date", "archive", "archiveLocation", "callNumber", "extra"},
    "document": {"title", "publisher", "date", "archive", "archiveLocation", "callNumber", "extra"},
    "letter": {"title", "date", "archive", "archiveLocation", "callNumber", "extra"},
    "journalArticle": {"title", "date", "archive", "archiveLocation", "callNumber", "extra"},
    "newspaperArticle": {"title", "place", "date", "edition", "archive", "archiveLocation", "callNumber", "extra"},
    "thesis": {"title", "place", "date", "archive", "archiveLocation", "callNumber", "extra"},
    "report": {"title", "place", "date", "archive", "archiveLocation", "callNumber", "extra"},
}

ITEM_TYPE_LABELS: dict[str, str] = {
    "book": "图书 (book)",
    "manuscript": "档案／手稿 (manuscript)",
    "document": "文献 (document)",
    "letter": "信札 (letter)",
    "report": "报告 (report)",
    "thesis": "学位论文 (thesis)",
    "newspaperArticle": "报纸文章 (newspaperArticle)",
    "journalArticle": "期刊文章 (journalArticle)",
}

_DOC_TYPE_DEFAULT = {
    "图书": "book", "book": "book", "monograph": "book",
    "档案": "manuscript", "archives": "manuscript", "手稿": "manuscript", "manuscript": "manuscript",
    "信札": "letter", "letter": "letter",
    "报告": "report", "report": "report",
    "学位论文": "thesis", "thesis": "thesis",
}

_PERIODICAL_TYPES = {"期刊", "journal", "报纸", "newspaper"}
_AUTHOR_SPLIT_HINTS = re.compile(r"[、；;，,/]|(?:^|\s)(?:与|和|等)(?:\s|$)|(?:主编|编著|编|著|辑|译|校注|点校)$")
_INSTITUTION_HINTS = re.compile(
    r"(?:委员会|档案馆|博物馆|图书馆|研究所|研究院|人民政府|市政府|省政府|办公室|联合会|协会|学会|出版社|报社|杂志社|大学|学院|部|局|厅|处|司|署|馆|厂|公司|银行|中心|总会|分会)$"
)
_AMBIGUOUS_DATE_HINTS = re.compile(
    r"(?:清|明|民国|康熙|雍正|乾隆|嘉庆|道光|咸丰|同治|光绪|宣统|洪武|永乐|万历|崇祯|约|年间|左右|前后|至|~|—|–|闰|正月|腊月|初[一二三四五六七八九十])"
)
_MANAGED_EXTRA_PREFIXES = ("ShiliaoKB-Collection:", "ShiliaoKB-Identifier:", "ShiliaoKB-Archive:", "ShiliaoKB-Publisher:")


class ZoteroBridgeError(ValueError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None,
                 retryable: bool = False, uncertain: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}
        self.retryable = retryable
        self.uncertain = uncertain


def default_bridge_dir() -> Path:
    override = os.environ.get("SK_ZOTERO_BRIDGE_DIR", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "shiliao-kb" / "zotero-bridge"


def generate_zotero_key() -> str:
    return "".join(secrets.choice(KEY_ALPHABET) for _ in range(8))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    return (dt or utc_now()).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def normalize_library_target(library: dict[str, Any] | None) -> dict[str, Any]:
    if not library or library.get("type") == "user":
        return {"type": "user", "groupID": None}
    if library.get("type") == "group":
        gid = library.get("groupID")
        if not isinstance(gid, int) or isinstance(gid, bool) or gid < 1:
            raise ZoteroBridgeError("bad_library", "群组库 groupID 无效。")
        return {"type": "group", "groupID": gid}
    raise ZoteroBridgeError("bad_library", "Zotero 目标库类型必须为 user 或 group。")


def _api_library_payload(library: dict[str, Any]) -> dict[str, Any]:
    norm = normalize_library_target(library)
    if norm["type"] == "group":
        return {"type": "group", "groupID": norm["groupID"]}
    return {"type": "user"}


def _collection_target(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("key"), str) or not KEY_RE.fullmatch(value["key"]):
        raise ZoteroBridgeError("bad_collection", "分类标识无效，请刷新后重新选择。")
    path = value.get("path")
    if not isinstance(path, list) or not path or any(not isinstance(name, str) or not name for name in path):
        raise ZoteroBridgeError("bad_collection", "分类路径无效，请刷新后重新选择。")
    return {"key": value["key"], "path": list(path)}


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class BridgeResponse:
    status: int
    body: Any

    @property
    def ok(self) -> bool:
        return self.status == 200 and isinstance(self.body, dict) and self.body.get("ok") is True

    @property
    def error_code(self) -> str | None:
        if isinstance(self.body, dict) and isinstance(self.body.get("error"), dict):
            code = self.body["error"].get("code")
            return str(code) if code is not None else None
        return None

    @property
    def error_message(self) -> str:
        if isinstance(self.body, dict) and isinstance(self.body.get("error"), dict):
            return str(self.body["error"].get("message") or "Zotero 加载项返回错误。")
        return f"HTTP {self.status}"


class ZoteroBridgeClient:
    """与 Zotero 加载项本机端点及交接目录通信的客户端。"""

    def __init__(self, bridge_dir: str | Path | None = None, *, timeout: float = 15.0) -> None:
        self.bridge_dir = Path(bridge_dir) if bridge_dir else default_bridge_dir()
        self.timeout = timeout
        self._lock = threading.Lock()
        self._token_cache: dict[str, Any] | None = None
        # 访问 127.0.0.1 必须显式绕过系统代理，避免被本地代理拦截或返回 502。
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def read_token_info(self, *, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._token_cache is not None and not refresh:
                return dict(self._token_cache)
        token_path = self.bridge_dir / "token.json"
        if not token_path.is_file():
            raise ZoteroBridgeError(
                "bridge_disconnected",
                "未检测到 Zotero 桥接令牌。请启动 Zotero 并确认已安装、启用「水渠桥接（Redstart Bridge）」加载项。",
                retryable=True,
            )
        try:
            data = json.loads(token_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ZoteroBridgeError("bridge_disconnected", f"读取 Zotero 令牌文件失败：{exc}", retryable=True) from exc
        if not isinstance(data, dict) or not data.get("token") or not data.get("instanceId"):
            raise ZoteroBridgeError("bridge_disconnected", "Zotero 令牌文件内容不完整。", retryable=True)
        with self._lock:
            self._token_cache = dict(data)
        return dict(data)

    def clear_token_cache(self) -> None:
        with self._lock:
            self._token_cache = None

    def call(self, endpoint: str, data: dict[str, Any] | None = None, *,
             retry_token: bool = True, expected_instance: str | None = None) -> dict[str, Any]:
        info = self.read_token_info(refresh=False)
        if expected_instance and info["instanceId"] != expected_instance:
            raise ZoteroBridgeError("instance_mismatch", "Zotero 实例已变化，请重新核对目标库。")
        port = int(info.get("port") or 23119)
        url = f"http://127.0.0.1:{port}/shiliao/v1/{endpoint}"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "shiliao-kb-sidecar/1",
            "X-Shiliao-Token": str(info["token"]),
        }
        payload = json.dumps(data or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
                parsed = _parse_json(raw)
                result = BridgeResponse(resp.status, parsed)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            result = BridgeResponse(exc.code, _parse_json(raw))
            if result.status == 401 and retry_token:
                # Zotero 重启后生成了新令牌；只重读一次，不循环。
                self.read_token_info(refresh=True)
                return self.call(endpoint, data, retry_token=False, expected_instance=expected_instance)
            code = result.error_code or f"http_{result.status}"
            details = result.body.get("error") if isinstance(result.body, dict) and isinstance(result.body.get("error"), dict) else {}
            raise ZoteroBridgeError(code, result.error_message, details=details, retryable=result.status >= 500,
                                    uncertain=endpoint in {"item/create", "collections/create-item", "collections/add"}
                                    and result.status >= 500) from None
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
            self.clear_token_cache()
            raise ZoteroBridgeError(
                "bridge_unreachable",
                f"无法连接 Zotero 本机桥接服务：{exc}",
                retryable=True,
                uncertain=True,
            ) from None

        if not result.ok:
            code = result.error_code or "bridge_error"
            details = result.body.get("error") if isinstance(result.body, dict) else {}
            raise ZoteroBridgeError(code, result.error_message, details=details if isinstance(details, dict) else {},
                                    uncertain=endpoint in {"item/create", "collections/create-item", "collections/add"})
        return result.body

    def status(self) -> dict[str, Any]:
        return self.call("status", {})

    def search(self, library: dict[str, Any], *, q: str = "", title: str = "", isbn: str = "", limit: int = 50) -> dict[str, Any]:
        payload: dict[str, Any] = {"library": _api_library_payload(library), "limit": limit}
        if q:
            payload["q"] = q
        if title:
            payload["title"] = title
        if isbn:
            payload["isbn"] = isbn
        return self.call("search", payload)

    def get_item(self, library: dict[str, Any], key: str, *, expected_instance: str | None = None) -> dict[str, Any]:
        return self.call("item/get", {"library": _api_library_payload(library), "key": key},
                         expected_instance=expected_instance)["item"]

    def create_item(self, *, request_id: str, library: dict[str, Any], key: str, item_type: str,
                    fields: dict[str, str], creators: list[dict[str, str]],
                    collection: dict[str, Any] | None = None,
                    expected_instance: str | None = None) -> dict[str, Any]:
        # Older extensions ignore unknown fields on item/create. Never send a folder request there.
        return self.call("collections/create-item" if collection else "item/create", {
            "requestId": request_id,
            "library": _api_library_payload(library),
            **({"collection": collection} if collection else {}),
            "key": key,
            "itemType": item_type,
            "fields": fields,
            "creators": creators,
        }, expected_instance=expected_instance)

    def update_item(self, *, library: dict[str, Any], key: str, expected: dict[str, Any],
                    changes: dict[str, Any]) -> dict[str, Any]:
        return self.call("item/update", {
            "library": _api_library_payload(library),
            "key": key,
            "expected": expected,
            "changes": changes,
        })

    def open_item(self, library: dict[str, Any], key: str) -> dict[str, Any]:
        return self.call("item/open", {"library": _api_library_payload(library), "key": key})

    # ------------------------------------------------------------ handoff ---

    def pending_selection(self) -> dict[str, Any] | None:
        path = self.bridge_dir / "pending.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def _write_local_status(self, request_id: str, state: str, detail: dict[str, Any] | None = None,
                            instance_id: str = "") -> None:
        status_path = self.bridge_dir / "status" / f"{request_id}.json"
        history: list[dict[str, Any]] = []
        if status_path.is_file():
            try:
                old = json.loads(status_path.read_text(encoding="utf-8"))
                if isinstance(old, dict) and isinstance(old.get("history"), list):
                    history = list(old["history"])
            except (OSError, json.JSONDecodeError):
                pass
        entry = {"state": state, "at": utc_iso(), **(detail or {})}
        history.append(entry)
        _atomic_write_json(status_path, {
            "schema": SCHEMA,
            "requestId": request_id,
            "state": state,
            "detail": detail or {},
            "instanceId": instance_id,
            "updatedAt": entry["at"],
            "history": history,
        })

    def prepare_citation(self, items: list[dict[str, Any]], *, instance_id: str,
                         ttl_seconds: int = DEFAULT_HANDOFF_TTL,
                         request_id: str | None = None,
                         now: datetime | None = None) -> dict[str, Any]:
        if not items:
            raise ZoteroBridgeError("empty_items", "至少需要选择一条已关联书目。")
        ttl = max(30, min(int(ttl_seconds), 3600))
        ts = now or utc_now()
        req_id = request_id or uuid.uuid4().hex
        if not REQUEST_ID_RE.fullmatch(req_id):
            raise ZoteroBridgeError("invalid_request", "引用请求 ID 无效。")

        # 替换已有待引用选择时，把旧请求标为 superseded。
        superseded_id: str | None = None
        existing = self.pending_selection()
        if existing and isinstance(existing.get("requestId"), str) and existing["requestId"] != req_id:
            superseded_id = existing["requestId"]
            self._write_local_status(superseded_id, "superseded", {"supersededBy": req_id}, instance_id=instance_id)

        expires = ts + timedelta(seconds=ttl)
        payload = {
            "schema": SCHEMA,
            "requestId": req_id,
            "createdAt": utc_iso(ts),
            "expiresAt": utc_iso(expires),
            "instanceId": instance_id,
            "items": [
                {"library": _api_library_payload(item["library"]), "key": item["key"]}
                for item in items
            ],
        }
        _atomic_write_json(self.bridge_dir / "pending.json", payload)
        return {
            "requestId": req_id,
            "state": "pending",
            "createdAt": payload["createdAt"],
            "expiresAt": payload["expiresAt"],
            "remainingSeconds": ttl,
            "instanceId": instance_id,
            "items": payload["items"],
            "supersededRequestId": superseded_id,
        }

    def revoke_citation(self, request_id: str) -> dict[str, Any]:
        if not REQUEST_ID_RE.fullmatch(request_id):
            raise ZoteroBridgeError("invalid_request", "引用请求 ID 无效。")
        existing = self.pending_selection()
        if existing and existing.get("requestId") == request_id:
            try:
                (self.bridge_dir / "pending.json").unlink()
            except FileNotFoundError:
                pass
            self._write_local_status(request_id, "revoked", {}, instance_id=str(existing.get("instanceId") or ""))
            return {"requestId": request_id, "revoked": True, "state": "revoked"}
        return {"requestId": request_id, "revoked": False, **self.citation_status(request_id)}

    def citation_status(self, request_id: str, *, now: datetime | None = None) -> dict[str, Any]:
        if not REQUEST_ID_RE.fullmatch(request_id):
            raise ZoteroBridgeError("invalid_request", "引用请求 ID 无效。")
        ts = now or utc_now()
        status_path = self.bridge_dir / "status" / f"{request_id}.json"
        raw_status: dict[str, Any] | None = None
        if status_path.is_file():
            try:
                loaded = json.loads(status_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw_status = loaded
            except (OSError, json.JSONDecodeError):
                raw_status = None

        pending = self.pending_selection()
        still_pending = bool(pending and pending.get("requestId") == request_id)
        remaining = 0
        expires_at = pending.get("expiresAt") if still_pending else None
        if still_pending and expires_at:
            exp_dt = parse_iso(expires_at)
            if exp_dt is not None:
                remaining = max(0, int((exp_dt - ts).total_seconds()))

        if raw_status is None:
            if still_pending:
                if remaining <= 0:
                    return {
                        "requestId": request_id,
                        "state": "expired",
                        "rawState": "expired",
                        "expiresAt": expires_at,
                        "remainingSeconds": 0,
                        "detail": {"reason": "ttl_elapsed"},
                        "history": [],
                    }
                return {
                    "requestId": request_id,
                    "state": "pending",
                    "rawState": "pending",
                    "expiresAt": expires_at,
                    "remainingSeconds": remaining,
                    "detail": {},
                    "history": [],
                }
            return {
                "requestId": request_id,
                "state": "pending_verify",
                "rawState": "missing",
                "expiresAt": None,
                "remainingSeconds": 0,
                "detail": {"reason": "status_not_found"},
                "history": [],
            }

        raw_state = str(raw_status.get("state") or "")
        detail = raw_status.get("detail") if isinstance(raw_status.get("detail"), dict) else {}
        history = raw_status.get("history") if isinstance(raw_status.get("history"), list) else []
        updated_at = parse_iso(raw_status.get("updatedAt"))

        # 映射底层回传状态到界面约定状态：
        # pending / prefilled / inserted / canceled / superseded / revoked / expired / pending_verify
        if raw_state == "inserted":
            ui_state = "inserted"
        elif raw_state == "canceled":
            ui_state = "canceled"
        elif raw_state == "superseded":
            ui_state = "superseded"
        elif raw_state == "revoked":
            ui_state = "revoked"
        elif raw_state == "expired":
            ui_state = "expired"
        elif raw_state in {"claimed", "prefilled", "dialog_loaded"}:
            # 若令牌文件已消失说明 Zotero 已退出，进入待核实。
            if not (self.bridge_dir / "token.json").is_file():
                ui_state = "pending_verify"
                detail = {**detail, "reason": "zotero_not_running"}
            else:
                ui_state = "prefilled"
        elif raw_state == "accepted":
            # 确认后超时未收到文档写入完成或 Zotero 退出 → 待核实。
            if not (self.bridge_dir / "token.json").is_file():
                ui_state = "pending_verify"
                detail = {**detail, "reason": "zotero_not_running"}
            elif updated_at and (ts - updated_at).total_seconds() > ACCEPTED_VERIFY_TIMEOUT:
                ui_state = "pending_verify"
                detail = {**detail, "reason": "write_confirm_timeout"}
            else:
                ui_state = "prefilled"
        elif raw_state in {"version_unverified", "interrupted", "failed", "instance_mismatch", "invalid_items", "invalid_request"}:
            ui_state = "pending_verify"
        else:
            ui_state = "pending_verify"

        return {
            "requestId": request_id,
            "state": ui_state,
            "rawState": raw_state,
            "expiresAt": expires_at,
            "remainingSeconds": remaining,
            "updatedAt": raw_status.get("updatedAt"),
            "detail": detail,
            "history": history,
        }


def _parse_json(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return raw.decode("utf-8", "replace")


# ------------------------------------------------------------ field mapper ---

def infer_item_type(doc: dict[str, Any]) -> tuple[str, list[str]]:
    warnings: list[str] = []
    raw_type = str(doc.get("doc_type") or "").strip()
    key = raw_type.lower() if raw_type.isascii() else raw_type
    if key in _DOC_TYPE_DEFAULT:
        return _DOC_TYPE_DEFAULT[key], warnings
    if key in _PERIODICAL_TYPES:
        warnings.append(f"文献类型为「{raw_type}」，整份报刊不自动按单篇文章处理，默认预览为 document，请确认类型。")
        return "document", warnings
    if doc.get("source_archive") or doc.get("source_collection") or doc.get("identifier"):
        return "manuscript", warnings
    if doc.get("publisher") or doc.get("isbn"):
        return "book", warnings
    return "document", warnings


def build_managed_extra(existing_extra: str, managed_lines: list[str]) -> str:
    kept = [
        line for line in (existing_extra or "").splitlines()
        if not any(line.startswith(prefix) for prefix in _MANAGED_EXTRA_PREFIXES)
    ]
    combined = [*kept, *managed_lines]
    return "\n".join(line for line in combined if line.strip())


def map_document_to_zotero(
    doc: dict[str, Any],
    *,
    item_type: str | None = None,
    existing_extra: str = "",
) -> dict[str, Any]:
    """将资料库中的单篇文献映射为 Zotero 条目预览，不凭猜测破坏中文姓名或传统纪年。"""
    default_type, warnings = infer_item_type(doc)
    target_type = item_type or default_type
    if target_type not in ITEM_TYPE_FIELDS:
        raise ZoteroBridgeError("invalid_item_type", f"不支持的 Zotero 条目类型：{target_type}")
    allowed = ITEM_TYPE_FIELDS[target_type]

    fields: dict[str, str] = {"title": str(doc.get("title") or "").strip()}
    if not fields["title"]:
        warnings.append("文献题名为空，写入前请补充题名。")

    # 出版项与 ISBN
    publisher = str(doc.get("publisher") or "").strip()
    pub_place = str(doc.get("pub_place") or "").strip()
    isbn = str(doc.get("isbn") or "").strip()
    managed_extra: list[str] = []

    if publisher:
        if "publisher" in allowed:
            fields["publisher"] = publisher
        else:
            managed_extra.append(f"ShiliaoKB-Publisher: {publisher}")
    if pub_place and "place" in allowed:
        fields["place"] = pub_place
    if isbn:
        if "ISBN" in allowed:
            fields["ISBN"] = isbn
        else:
            warnings.append(f"目标类型 {target_type} 无 ISBN 字段，ISBN（{isbn}）未写入。")

    # 出版年与显示日期：保留传统纪年或范围原文，不强行换算公历。
    date_display = str(doc.get("date_display") or "").strip()
    pub_year = doc.get("pub_year")
    if date_display:
        fields["date"] = date_display
        if _AMBIGUOUS_DATE_HINTS.search(date_display):
            warnings.append("日期含朝代、农历或范围表述，保留原文，请在预览中核对。")
    elif pub_year is not None and str(pub_year).strip():
        fields["date"] = str(pub_year).strip()

    # 馆藏、全宗与档号
    archive = str(doc.get("source_archive") or "").strip()
    collection = str(doc.get("source_collection") or "").strip()
    identifier = str(doc.get("identifier") or "").strip()
    if archive:
        if "archive" in allowed:
            fields["archive"] = archive
        else:
            managed_extra.append(f"ShiliaoKB-Archive: {archive}")
    if collection:
        if "archiveLocation" in allowed:
            fields["archiveLocation"] = collection
        else:
            managed_extra.append(f"ShiliaoKB-Collection: {collection}")
    if identifier:
        if "callNumber" in allowed:
            fields["callNumber"] = identifier
        else:
            managed_extra.append(f"ShiliaoKB-Identifier: {identifier}")

    if managed_extra and "extra" in allowed:
        fields["extra"] = build_managed_extra(existing_extra, managed_extra)

    # 责任者：中文人名与机构默认单字段保留，不凭逗号／顿号盲拆。
    author = str(doc.get("author") or "").strip()
    creators: list[dict[str, str]] = []
    if author:
        creators.append({"creatorType": "author", "name": author})
        if _AUTHOR_SPLIT_HINTS.search(author) and not _INSTITUTION_HINTS.search(author):
            warnings.append("责任者可能包含多位作者或编著后缀，未能可靠拆分，请在预览中核对。")

    return {
        "itemType": target_type,
        "fields": fields,
        "creators": creators,
        "warnings": warnings,
        "managedFields": sorted([*fields.keys(), *(["creators"] if creators else [])]),
    }


def sanitize_creators(creators: Any) -> list[dict[str, str]]:
    if not isinstance(creators, list):
        raise ZoteroBridgeError("invalid_fields", "creators 必须为数组。")
    out: list[dict[str, str]] = []
    for raw in creators:
        if not isinstance(raw, dict):
            raise ZoteroBridgeError("invalid_fields", "责任者条目格式无效。")
        ctype = str(raw.get("creatorType") or "author").strip() or "author"
        name = str(raw.get("name") or "").strip()
        last_name = str(raw.get("lastName") or "").strip()
        first_name = str(raw.get("firstName") or "").strip()
        if name:
            out.append({"creatorType": ctype, "name": name})
        elif last_name:
            out.append({"creatorType": ctype, "lastName": last_name, "firstName": first_name})
    return out


def sanitize_fields(item_type: str, fields: Any) -> dict[str, str]:
    if item_type not in ITEM_TYPE_FIELDS:
        raise ZoteroBridgeError("invalid_item_type", f"不支持的 Zotero 条目类型：{item_type}")
    if not isinstance(fields, dict):
        raise ZoteroBridgeError("invalid_fields", "fields 必须为对象。")
    allowed = ITEM_TYPE_FIELDS[item_type]
    invalid = [k for k in fields if k not in allowed]
    if invalid:
        raise ZoteroBridgeError("invalid_fields", f"以下字段不适用于 {item_type}：{', '.join(invalid)}",
                                details={"invalidFields": invalid})
    clean: dict[str, str] = {}
    for k, v in fields.items():
        if v is None:
            continue
        if not isinstance(v, str):
            raise ZoteroBridgeError("invalid_fields", f"字段 {k} 必须为字符串。")
        if "\0" in v or len(v) > 4000:
            raise ZoteroBridgeError("invalid_fields", f"字段 {k} 长度超限或包含非法字符。")
        clean[k] = v.strip()
    if not clean.get("title"):
        raise ZoteroBridgeError("invalid_fields", "题名不能为空。")
    return clean


# ------------------------------------------------------------ link service ---

class ZoteroLinkService:
    """水渠与 Zotero 的书目关联及 Word 桥接业务服务。"""

    def __init__(self, client: ZoteroBridgeClient | None = None) -> None:
        self.client = client or ZoteroBridgeClient()
        self._previews: dict[str, dict[str, Any]] = {}
        self._preview_lock = threading.Lock()

    # ------------------------------------------------------------ helpers ---

    def _fetch_docs(self, library: Path, doc_ids: list[int]) -> list[dict[str, Any]]:
        if not doc_ids:
            raise ZoteroBridgeError("invalid_request", "至少需要选择一篇文献。")
        unique_ids = list(dict.fromkeys(int(i) for i in doc_ids))
        marks = ",".join("?" for _ in unique_ids)
        conn = connect(library / LIB_DB_NAME)
        try:
            rows = conn.execute(f"SELECT * FROM documents WHERE id IN ({marks})", unique_ids).fetchall()
        finally:
            conn.close()
        by_id = {int(r["id"]): dict(r) for r in rows}
        missing = [i for i in unique_ids if i not in by_id]
        if missing:
            raise ZoteroBridgeError("document_not_found", f"文献不存在或已删除：{missing}")
        result = [by_id[i] for i in unique_ids]
        for d in result:
            if not d.get("uuid"):
                raise ZoteroBridgeError("schema_upgrade_required", "资料库缺少文献 UUID，请先升级资料库。")
        return result

    def _fetch_links_by_uuid(self, library: Path, doc_uuids: list[str]) -> dict[str, dict[str, Any]]:
        if not doc_uuids:
            return {}
        marks = ",".join("?" for _ in doc_uuids)
        conn = connect(library / LIB_DB_NAME)
        try:
            rows = conn.execute(
                f"SELECT * FROM zotero_links WHERE document_uuid IN ({marks})",
                doc_uuids,
            ).fetchall()
        finally:
            conn.close()
        return {str(r["document_uuid"]): _link_row_to_dict(dict(r)) for r in rows}

    def _store_preview(self, record: dict[str, Any]) -> str:
        token = uuid.uuid4().hex
        now = time.monotonic()
        with self._preview_lock:
            # 清理过期预览
            expired = [k for k, v in self._previews.items() if now - v["_created_mono"] > PREVIEW_TTL_SECONDS]
            for k in expired:
                self._previews.pop(k, None)
            record["_created_mono"] = now
            self._previews[token] = record
        return token

    def _take_preview(self, token: str, *, kind: str, library: Path, generation: str) -> dict[str, Any]:
        with self._preview_lock:
            record = self._previews.get(token)
            if record is None:
                raise ZoteroBridgeError("preview_expired", "预览已过期或不存在，请重新预览。")
            if time.monotonic() - record["_created_mono"] > PREVIEW_TTL_SECONDS:
                self._previews.pop(token, None)
                raise ZoteroBridgeError("preview_expired", "预览已超过有效期，请重新预览。")
            if record["kind"] != kind:
                raise ZoteroBridgeError("preview_expired", "预览类型不匹配，请重新预览。")
            if Path(record["library"]).resolve() != Path(library).resolve() or record["generation"] != generation:
                raise ZoteroBridgeError("preview_expired", "资料库会话已变化，请重新预览。")
            if kind == "create":
                self._previews.pop(token)
            return record

    def _discard_preview(self, token: str) -> None:
        with self._preview_lock:
            self._previews.pop(token, None)

    def _require_bridge_status(self, *, need_write: bool = False) -> dict[str, Any]:
        st = self.client.status()
        if need_write:
            if not st.get("verified"):
                raise ZoteroBridgeError(
                    "version_unverified",
                    f"Zotero {st.get('zoteroVersion', '未知')} 未经过版本验证，写入与预填已禁用（仍可查询与绑定）。",
                    details={"zoteroVersion": st.get("zoteroVersion")},
                )
            if not st.get("writeEnabled"):
                raise ZoteroBridgeError("write_disabled", "Zotero 的水渠桥接加载项已关闭写入权限。")
        return st

    # ------------------------------------------------------------ queries ---

    def bridge_status(self) -> dict[str, Any]:
        pending = self.client.pending_selection()
        pending_summary = None
        if pending and isinstance(pending.get("requestId"), str):
            pending_summary = self.client.citation_status(pending["requestId"])
        try:
            st = self.client.status()
            return {
                "connected": True,
                "schema": st.get("schema", SCHEMA),
                "pluginVersion": st.get("pluginVersion"),
                "zoteroVersion": st.get("zoteroVersion"),
                "verified": bool(st.get("verified")),
                "writeEnabled": bool(st.get("writeEnabled")),
                "prefillEnabled": bool(st.get("prefillEnabled")),
                "collectionsEnabled": bool(st.get("collectionsEnabled")),
                "instanceId": st.get("instanceId"),
                "libraries": st.get("libraries", []),
                "pendingHandoff": pending_summary,
                "error": None,
                "errorCode": None,
            }
        except ZoteroBridgeError as exc:
            return {
                "connected": False,
                "schema": SCHEMA,
                "pluginVersion": None,
                "zoteroVersion": None,
                "verified": False,
                "writeEnabled": False,
                "prefillEnabled": False,
                "instanceId": None,
                "libraries": [],
                "pendingHandoff": pending_summary,
                "error": str(exc),
                "errorCode": exc.code,
            }

    def list_collections(self, target: dict[str, Any], instance_id: str) -> dict[str, Any]:
        lib = normalize_library_target(target)
        result = self.client.call("collections/list", {"library": _api_library_payload(lib)},
                                  expected_instance=instance_id)
        if result.get("instanceId") != instance_id or normalize_library_target(result["library"]) != lib:
            raise ZoteroBridgeError("instance_mismatch", "Zotero 目标库已变化，请刷新。")
        folders = [_collection_target(folder) for folder in result["collections"]]
        if len(json.dumps(folders, ensure_ascii=False).encode("utf-8")) > 3 * 1024 * 1024:
            raise ZoteroBridgeError("collections_too_large", "分类列表过大，无法完整显示。")
        return {"library": lib, "instanceId": instance_id, "collections": folders}

    def _collection_members(self, target: dict, folder: dict, keys: list[str], instance_id: str) -> dict:
        result = self.client.call("collections/check", {
            "library": _api_library_payload(target), "collection": folder, "itemKeys": keys,
        }, expected_instance=instance_id)
        members = result.get("members")
        if (result.get("collectionKey") != folder["key"] or not isinstance(members, dict)
                or any(members.get(k) not in ("included", "available", "missing") for k in keys)):
            raise ZoteroBridgeError("collection_changed", "无法核对目标分类，请刷新预览。")
        return members

    def list_links(self, library: Path, doc_ids: list[int], *, current_instance_id: str | None = None) -> dict[str, Any]:
        docs = self._fetch_docs(library, doc_ids)
        links = self._fetch_links_by_uuid(library, [d["uuid"] for d in docs])
        if current_instance_id is None:
            try:
                current_instance_id = str(self.client.read_token_info(refresh=True).get("instanceId") or "") or None
            except ZoteroBridgeError:
                current_instance_id = None

        # 查询未决写入记录（若有）
        conn = connect(library / LIB_DB_NAME)
        try:
            marks = ",".join("?" for _ in docs)
            uncertain_rows = conn.execute(
                f"""SELECT * FROM zotero_write_log WHERE document_uuid IN ({marks})
                    AND (state='uncertain' OR (state='pending' AND operation='create'))
                    ORDER BY updated_at DESC""",
                [d["uuid"] for d in docs],
            ).fetchall()
        finally:
            conn.close()
        uncertain_by_uuid: dict[str, list[dict[str, Any]]] = {}
        for row in uncertain_rows:
            uncertain_by_uuid.setdefault(str(row["document_uuid"]), []).append(dict(row))

        rows: list[dict[str, Any]] = []
        for doc in docs:
            link = links.get(doc["uuid"])
            effective_status = "unlinked"
            review_reason = None
            if link is not None:
                if current_instance_id and link["instanceId"] != current_instance_id:
                    effective_status = "needs_review"
                    review_reason = "instance_mismatch"
                else:
                    effective_status = link["status"]
            rows.append({
                "docId": int(doc["id"]),
                "documentUuid": doc["uuid"],
                "title": doc["title"],
                "author": doc.get("author") or "",
                "pubYear": doc.get("pub_year"),
                "dateDisplay": doc.get("date_display") or "",
                "docType": doc.get("doc_type") or "",
                "publisher": doc.get("publisher") or "",
                "pubPlace": doc.get("pub_place") or "",
                "isbn": doc.get("isbn") or "",
                "sourceArchive": doc.get("source_archive") or "",
                "sourceCollection": doc.get("source_collection") or "",
                "identifier": doc.get("identifier") or "",
                "status": effective_status,
                "reviewReason": review_reason,
                "link": link,
                "uncertainWrites": [
                    {
                        "requestId": u["request_id"],
                        "operation": u["operation"],
                        "itemKey": u["item_key"],
                        "library": {"type": u["library_type"], "groupID": u["group_id"]},
                        "errorMessage": u["error_message"],
                        "updatedAt": u["updated_at"],
                    }
                    for u in uncertain_by_uuid.get(doc["uuid"], [])
                ],
            })
        return {"currentInstanceId": current_instance_id, "rows": rows}

    def search_candidates(self, library: Path, doc_id: int, *, zotero_library: dict[str, Any] | None = None,
                          query: str | None = None, limit: int = 30) -> dict[str, Any]:
        doc = self._fetch_docs(library, [doc_id])[0]
        target_lib = normalize_library_target(zotero_library)
        q = (query if query is not None else doc["title"]).strip()
        isbn = str(doc.get("isbn") or "").strip() if query is None else ""

        # 网络查询在库锁之外执行。
        st = self._require_bridge_status(need_write=False)
        items_by_key: dict[str, dict[str, Any]] = {}
        if isbn:
            res_isbn = self.client.search(target_lib, isbn=isbn, limit=limit)
            for it in res_isbn.get("items", []):
                items_by_key[it["key"]] = {**it, "matchReason": "isbn"}
        if q:
            res_q = self.client.search(target_lib, q=q, limit=limit)
            for it in res_q.get("items", []):
                items_by_key.setdefault(it["key"], {**it, "matchReason": "query"})

        existing = self._fetch_links_by_uuid(library, [doc["uuid"]]).get(doc["uuid"])
        candidates = []
        for it in items_by_key.values():
            is_bound = bool(
                existing
                and existing["instanceId"] == st["instanceId"]
                and existing["library"]["type"] == target_lib["type"]
                and existing["library"]["groupID"] == target_lib["groupID"]
                and existing["itemKey"] == it["key"]
            )
            candidates.append({**it, "alreadyBound": is_bound})
        # 已绑定优先，其余保持原序（同题名不同版本均分别列出）。
        candidates.sort(key=lambda c: (not c["alreadyBound"],))
        return {
            "docId": doc_id,
            "documentUuid": doc["uuid"],
            "instanceId": st["instanceId"],
            "library": target_lib,
            "query": q,
            "candidates": candidates,
        }

    # ------------------------------------------------------------ bind ---

    def bind_existing(self, library: Path, doc_id: int, *, zotero_library: dict[str, Any] | None,
                      item_key: str) -> dict[str, Any]:
        if not isinstance(item_key, str) or not KEY_RE.fullmatch(item_key):
            raise ZoteroBridgeError("bad_key", "Zotero itemKey 格式无效。")
        target_lib = normalize_library_target(zotero_library)
        doc = self._fetch_docs(library, [doc_id])[0]

        # 在锁外验证实例并读取目标条目的完整快照（绑定本身不修改任一侧书目字段）。
        st = self._require_bridge_status(need_write=False)
        snapshot = self.client.get_item(target_lib, item_key)
        if snapshot.get("deleted"):
            raise ZoteroBridgeError("item_deleted", "目标 Zotero 条目位于回收站，不能绑定。")

        with library_lock(library):
            conn = connect(library / LIB_DB_NAME)
            try:
                # 二次确认文献仍存在且 UUID 一致。
                cur = conn.execute("SELECT uuid FROM documents WHERE id=?", (doc_id,)).fetchone()
                if cur is None or cur["uuid"] != doc["uuid"]:
                    raise ZoteroBridgeError("document_not_found", "文献目标已变化。")
                with conn:
                    conn.execute(
                        """INSERT INTO zotero_links(
                             document_uuid, instance_id, library_type, group_id, item_key,
                             item_type, last_snapshot_json, last_date_modified,
                             managed_fields_json, status, updated_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', 'linked', datetime('now'))
                           ON CONFLICT(document_uuid) DO UPDATE SET
                             instance_id=excluded.instance_id,
                             library_type=excluded.library_type,
                             group_id=excluded.group_id,
                             item_key=excluded.item_key,
                             item_type=excluded.item_type,
                             last_snapshot_json=excluded.last_snapshot_json,
                             last_date_modified=excluded.last_date_modified,
                             managed_fields_json='[]',
                             status='linked',
                             updated_at=datetime('now')""",
                        (
                            doc["uuid"],
                            st["instanceId"],
                            target_lib["type"],
                            target_lib["groupID"],
                            snapshot["key"],
                            snapshot["itemType"],
                            json.dumps(snapshot, ensure_ascii=False),
                            snapshot.get("dateModified"),
                        ),
                    )
                saved = conn.execute(
                    "SELECT * FROM zotero_links WHERE document_uuid=?", (doc["uuid"],)
                ).fetchone()
            finally:
                conn.close()
        return {"docId": doc_id, "documentUuid": doc["uuid"], "link": _link_row_to_dict(dict(saved))}

    # ------------------------------------------------------------ create ---

    def _file_linked_item(self, library: Path, entry: dict, target: dict, folder: dict, instance: str) -> dict:
        """Add the live Zotero item by key, keeping all its other collections and metadata."""
        key = entry["existingItemKey"]
        link = self._fetch_links_by_uuid(library, [entry["documentUuid"]]).get(entry["documentUuid"])
        if (not link or link["status"] != "linked" or link["instanceId"] != instance
                or link["library"] != target or link["itemKey"] != key):
            raise ZoteroBridgeError("link_changed", "书目关联已改变，请重新预览。")
        try:
            result = self.client.call("collections/add", {
                "library": _api_library_payload(target), "collection": folder, "key": key,
            }, expected_instance=instance)
            if (result.get("key") != key or result.get("collectionKey") != folder["key"]
                    or type(result.get("added")) is not bool):
                raise ZoteroBridgeError("invalid_receipt", "未收到分类回执。", uncertain=True)
            added = result["added"]
        except ZoteroBridgeError as exc:
            if not exc.uncertain:
                raise
            # This operation is additive and idempotent. Read back before offering a retry.
            try:
                members = self._collection_members(target, folder, [key], instance)
            except ZoteroBridgeError:
                raise exc
            if members[key] != "included":
                raise
            added = True
        return {"status": "filed" if added else "skipped", "itemKey": key,
                "message": "已有书目已加入分类。" if added else "已在目标分类中。"}

    def preview_create(self, library: Path, generation: str, doc_ids: list[int], *,
                       zotero_library: dict[str, Any] | None = None,
                       collection: dict[str, Any] | None = None,
                       overrides: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
        target_lib = normalize_library_target(zotero_library)
        docs = self._fetch_docs(library, doc_ids)
        links = self._fetch_links_by_uuid(library, [d["uuid"] for d in docs])
        st = self._require_bridge_status(need_write=True)

        # 检查目标库是否存在且可写
        lib_info = _find_library_info(st.get("libraries", []), target_lib)
        if lib_info is None:
            raise ZoteroBridgeError("library_not_found", "目标 Zotero 库不存在。")
        if not lib_info.get("editable"):
            raise ZoteroBridgeError("library_read_only", f"目标库「{lib_info.get('name', '')}」为只读，不能新建条目。")

        members = {}
        if collection is not None:
            collection = _collection_target(collection)
            if not st.get("collectionsEnabled"):
                raise ZoteroBridgeError("collection_unsupported", "请更新水渠桥接加载项后选择分类。")
            keys = [link["itemKey"] for link in links.values()
                    if link["instanceId"] == st["instanceId"] and link["status"] == "linked"
                    and link["library"] == target_lib]
            members = self._collection_members(target_lib, collection, keys, st["instanceId"])

        conn = connect(library / LIB_DB_NAME)
        try:
            marks = ",".join("?" for _ in docs)
            unresolved = {row[0] for row in conn.execute(
                f"""SELECT DISTINCT document_uuid FROM zotero_write_log
                    WHERE document_uuid IN ({marks}) AND operation='create' AND state IN ('pending','uncertain')""",
                [doc["uuid"] for doc in docs],
            )}
        finally:
            conn.close()
        overrides = overrides or {}
        items_preview: list[dict[str, Any]] = []
        for doc in docs:
            existing = links.get(doc["uuid"])
            already_linked = bool(existing and existing["instanceId"] == st["instanceId"] and existing["status"] == "linked")
            blocked = None
            membership = None
            if collection and already_linked:
                membership = (members[existing["itemKey"]] if existing["library"] == target_lib else "other_library")
                if membership == "missing":
                    blocked = "已关联的 Zotero 书目不存在或已被删除，请核对绑定。"
            if existing and not already_linked:
                blocked = "原关联需要核对，请在「引用」中检查绑定。"
            elif not already_linked and doc["uuid"] in unresolved:
                blocked = "上次写入结果待核实，请先在「引用」中核实预分配键。"
            ov = overrides.get(str(doc["id"])) or overrides.get(doc["uuid"]) or {}
            mapped = map_document_to_zotero(doc, item_type=ov.get("itemType"))
            fields = sanitize_fields(mapped["itemType"], ov["fields"]) if "fields" in ov else mapped["fields"]
            creators = sanitize_creators(ov["creators"]) if "creators" in ov else mapped["creators"]
            items_preview.append({
                "docId": int(doc["id"]),
                "documentUuid": doc["uuid"],
                "title": doc["title"],
                "alreadyLinked": already_linked,
                "membership": membership,
                "blockedReason": blocked,
                "existingItemKey": existing["itemKey"] if already_linked and existing else None,
                "itemType": mapped["itemType"],
                "fields": fields,
                "creators": creators,
                "warnings": mapped["warnings"],
                "managedFields": sorted([*fields.keys(), *(["creators"] if creators else [])]),
            })

        token = self._store_preview({
            "kind": "create",
            "library": str(Path(library).resolve()),
            "generation": generation,
            "instanceId": st["instanceId"],
            "zoteroLibrary": target_lib,
            "collection": collection,
            "items": items_preview,
        })
        return {
            "previewToken": token,
            "generation": generation,
            "instanceId": st["instanceId"],
            "library": lib_info,
            "collection": collection,
            "syncNotice": "写入 Zotero 后的书目会按用户已有的 Zotero 同步设置上传。",
            "itemTypeLabels": ITEM_TYPE_LABELS,
            "items": items_preview,
        }

    def commit_create(self, library: Path, generation: str, preview_token: str, *,
                      overrides: dict[str, dict[str, Any]] | None = None,
                      selected_ids: list[int] | None = None,
                      cancel_event: threading.Event | None = None) -> dict[str, Any]:
        preview = self._take_preview(preview_token, kind="create", library=library, generation=generation)
        entries = preview["items"]
        if selected_ids is not None:
            selected = set(selected_ids)
            if not selected or not selected.issubset(entry["docId"] for entry in entries):
                raise ZoteroBridgeError("invalid_request", "所选文献超出本次预览范围，请重新预览。")
            entries = [entry for entry in entries if entry["docId"] in selected]
        st = self._require_bridge_status(need_write=True)
        if st["instanceId"] != preview["instanceId"]:
            raise ZoteroBridgeError("instance_mismatch", "Zotero 实例已变化，请重新预览后再提交。")
        target_lib = preview["zoteroLibrary"]
        target = _find_library_info(st.get("libraries", []), target_lib)
        if not target or not target.get("editable"):
            raise ZoteroBridgeError("library_read_only", "目标 Zotero 库已不可写，请重新选择。")
        folder = preview["collection"]
        if folder:
            if not st.get("collectionsEnabled"):
                raise ZoteroBridgeError("collection_unsupported", "请更新 Zotero 桥接加载项后重新预览。")
            self._collection_members(target_lib, folder, [], st["instanceId"])
        overrides = overrides or {}
        results: list[dict[str, Any]] = []
        cancelled = False
        interrupted = False

        for entry in entries:
            doc_id = entry["docId"]
            doc_uuid = entry["documentUuid"]
            identity = {"docId": doc_id, "documentUuid": doc_uuid, "title": entry["title"]}
            if interrupted:
                results.append({**identity, "status": "cancelled", "message": "连接或回执异常，未继续写入。"})
                continue
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                results.append({
                    "docId": doc_id,
                    "documentUuid": doc_uuid,
                    "title": entry["title"],
                    "status": "cancelled",
                    "message": "批量操作已取消，未执行。",
                })
                continue

            if folder and entry["membership"] == "available":
                try:
                    result = self._file_linked_item(library, entry, target_lib, folder, st["instanceId"])
                except ZoteroBridgeError as exc:
                    interrupted = exc.uncertain or exc.code in {"instance_mismatch", "collection_changed",
                                                               "library_read_only", "bridge_disconnected", "write_disabled"}
                    result = {"status": "failed", "errorCode": exc.code,
                              "message": "请重新预览以核对分类归属。" if exc.uncertain else str(exc)}
                results.append({**identity, **result})
                continue
            if entry["alreadyLinked"] or entry["blockedReason"]:
                results.append({**identity, "status": "skipped", "itemKey": entry["existingItemKey"],
                                "message": entry["blockedReason"] or "预览时已有书目关联，已跳过。"})
                continue

            ov = overrides.get(str(doc_id)) or overrides.get(doc_uuid) or {}
            item_type = str(ov.get("itemType") or entry["itemType"])
            try:
                fields = sanitize_fields(item_type, ov.get("fields", entry["fields"]))
                creators = sanitize_creators(ov.get("creators", entry["creators"]))
            except ZoteroBridgeError as exc:
                results.append({
                    "docId": doc_id,
                    "documentUuid": doc_uuid,
                    "title": entry["title"],
                    "status": "failed",
                    "errorCode": exc.code,
                    "message": str(exc),
                })
                continue

            # 1. 新建前先预分配合法 key 并持久记录写入日志（持锁）。
            req_id = uuid.uuid4().hex
            pre_key = generate_zotero_key()
            payload_record = {"itemType": item_type, "fields": fields, "creators": creators}
            if folder:
                payload_record["collection"] = folder
            with library_lock(library):
                conn = connect(library / LIB_DB_NAME)
                try:
                    cur = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
                    if cur is None or cur["uuid"] != doc_uuid:
                        results.append({
                            "docId": doc_id, "documentUuid": doc_uuid, "title": entry["title"],
                            "status": "failed", "errorCode": "document_not_found", "message": "文献已不存在。",
                        })
                        continue
                    # 批量确认只提交勾选 ID。重新映射并核对预览，避免长队列写入旧著录。
                    if selected_ids is not None:
                        current = map_document_to_zotero(dict(cur))
                        if any(current[k] != entry[k] for k in ("fields", "creators", "itemType")):
                            results.append({**identity, "status": "failed", "errorCode": "metadata_changed",
                                            "message": "书目已修改，请重新预览。"})
                            continue
                    # 在预分配键的同一写锁内复查，防止并发预览和断线重试创建第二份。
                    if conn.execute("SELECT 1 FROM zotero_links WHERE document_uuid=?", (doc_uuid,)).fetchone():
                        results.append({**identity, "status": "failed" if folder else "skipped",
                                        "message": "关联已改变，请重新预览。" if folder else "已有书目关联，已跳过。"})
                        continue
                    pending = conn.execute(
                        """SELECT request_id, item_key FROM zotero_write_log WHERE document_uuid=?
                           AND operation='create' AND state IN ('pending','uncertain') LIMIT 1""",
                        (doc_uuid,),
                    ).fetchone()
                    if pending:
                        results.append({**identity, "status": "uncertain", "requestId": pending["request_id"],
                                        "itemKey": pending["item_key"], "message": "已有未决写入，请先核实。"})
                        continue
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        results.append({**identity, "status": "cancelled", "message": "已停止，未执行。"})
                        continue
                    with conn:
                        conn.execute(
                            """INSERT INTO zotero_write_log(
                                 request_id, document_uuid, operation, instance_id,
                                 library_type, group_id, item_key, payload_json, state
                               ) VALUES (?, ?, 'create', ?, ?, ?, ?, ?, 'pending')""",
                            (req_id, doc_uuid, st["instanceId"], target_lib["type"], target_lib["groupID"],
                             pre_key, json.dumps(payload_record, ensure_ascii=False)),
                        )
                finally:
                    conn.close()

            # 2. HTTP 创建放在库锁之外执行。
            snapshot: dict[str, Any] | None = None
            reused_existing = False
            try:
                resp = self.client.create_item(
                    request_id=req_id,
                    expected_instance=st["instanceId"],
                    collection=folder,
                    library=target_lib,
                    key=pre_key,
                    item_type=item_type,
                    fields=fields,
                    creators=creators,
                )
                snapshot = resp.get("item")
                if not self._matches_creation(snapshot, pre_key, item_type, folder):
                    raise ZoteroBridgeError("invalid_receipt", "Zotero 未返回预期的书目。", uncertain=True)
                reused_existing = bool(resp.get("existing"))
            except ZoteroBridgeError as exc:
                if exc.uncertain:
                    # 响应不明时先按预分配键核实，避免盲目重试造成重复条目。
                    verified = self._try_verify_key(target_lib, pre_key, st["instanceId"])
                    if self._matches_creation(verified, pre_key, item_type, folder):
                        snapshot = verified
                        reused_existing = True
                    else:
                        self._update_write_log(library, req_id, "uncertain", exc.code, str(exc))
                        interrupted = True
                        results.append({
                            "docId": doc_id,
                            "documentUuid": doc_uuid,
                            "title": entry["title"],
                            "status": "uncertain",
                            "requestId": req_id,
                            "itemKey": pre_key,
                            "errorCode": exc.code,
                            "message": "Zotero 响应不明，已保留预分配键记录，请待连接恢复后核实，切勿重复新建。",
                        })
                        continue
                else:
                    interrupted = exc.code in {"instance_mismatch", "bridge_disconnected", "version_unverified", "collection_changed",
                                               "library_read_only", "write_disabled"}
                    self._update_write_log(library, req_id, "failed", exc.code, str(exc))
                    results.append({
                        "docId": doc_id,
                        "documentUuid": doc_uuid,
                        "title": entry["title"],
                        "status": "failed",
                        "requestId": req_id,
                        "itemKey": pre_key,
                        "errorCode": exc.code,
                        "message": str(exc),
                    })
                    continue

            # 3. 写入成功，回填关联记录与日志（持锁）。
            managed = sorted([*fields.keys(), *(["creators"] if creators else [])])
            with library_lock(library):
                conn = connect(library / LIB_DB_NAME)
                try:
                    with conn:
                        if (not conn.execute("SELECT 1 FROM documents WHERE id=? AND uuid=?", (doc_id, doc_uuid)).fetchone()
                                or conn.execute("SELECT 1 FROM zotero_links WHERE document_uuid=?", (doc_uuid,)).fetchone()):
                            conn.execute(
                                "UPDATE zotero_write_log SET state='conflict', updated_at=datetime('now') WHERE request_id=?",
                                (req_id,),
                            )
                            results.append({**identity, "status": "conflict", "itemKey": pre_key,
                                            "message": f"Zotero 已有条目 {pre_key}，本地关联已变化，请核对。"})
                            continue
                        conn.execute(
                            """INSERT INTO zotero_links(
                                 document_uuid, instance_id, library_type, group_id, item_key,
                                 item_type, last_snapshot_json, last_date_modified,
                                 managed_fields_json, status, updated_at
                               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'linked', datetime('now'))""",
                            (
                                doc_uuid,
                                st["instanceId"],
                                target_lib["type"],
                                target_lib["groupID"],
                                snapshot["key"],
                                snapshot["itemType"],
                                json.dumps(snapshot, ensure_ascii=False),
                                snapshot.get("dateModified"),
                                json.dumps(managed, ensure_ascii=False),
                            ),
                        )
                        conn.execute(
                            """UPDATE zotero_write_log
                               SET state='succeeded', error_code=NULL, error_message=NULL, updated_at=datetime('now')
                               WHERE request_id=?""",
                            (req_id,),
                        )
                finally:
                    conn.close()
            results.append({
                "docId": doc_id,
                "documentUuid": doc_uuid,
                "title": entry["title"],
                "status": "created",
                "requestId": req_id,
                "itemKey": snapshot["key"],
                "reusedExisting": reused_existing,
                "message": f"已新建并关联条目 {snapshot['key']}。",
            })

        return {"cancelled": cancelled, "interrupted": interrupted, "results": results}

    def reconcile_uncertain(self, library: Path, request_id: str) -> dict[str, Any]:
        """核实响应不明的预分配新建请求；若 Zotero 中已存在则补录关联，否则标明未创建。"""
        conn = connect(library / LIB_DB_NAME)
        try:
            row = conn.execute(
                """SELECT *, updated_at > datetime('now','-2 minutes') AS recent
                   FROM zotero_write_log WHERE request_id=?""", (request_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ZoteroBridgeError("not_found", "未找到该写入记录。")
        rec = dict(row)
        if rec["state"] not in {"uncertain", "pending"}:
            raise ZoteroBridgeError("already_resolved", "这次写入已有结果，请刷新关联状态。")
        if rec["state"] == "pending" and rec["recent"]:
            raise ZoteroBridgeError("write_pending", "书目可能仍在写入，请在提交两分钟后再核实。")
        target_lib = {"type": rec["library_type"], "groupID": rec["group_id"]}
        st = self._require_bridge_status(need_write=False)
        if st["instanceId"] != rec["instance_id"]:
            raise ZoteroBridgeError("instance_mismatch", "当前 Zotero 实例与原请求不一致，无法核实。")
        try:
            snapshot = self.client.get_item(target_lib, rec["item_key"], expected_instance=rec["instance_id"])
        except ZoteroBridgeError as exc:
            if exc.code == "item_not_found":
                self._update_write_log(library, request_id, "failed", "not_created", "核实结果：Zotero 中不存在该预分配键。")
                return {"requestId": request_id, "found": False, "state": "failed", "message": "Zotero 中不存在该条目，可安全重新新建。"}
            raise

        with library_lock(library):
            conn = connect(library / LIB_DB_NAME)
            try:
                with conn:
                    existing = conn.execute(
                        "SELECT * FROM zotero_links WHERE document_uuid=?", (rec["document_uuid"],),
                    ).fetchone()
                    if existing and any(existing[key] != rec[key] for key in (
                            "instance_id", "library_type", "group_id", "item_key")):
                        raise ZoteroBridgeError("conflict", "该文献的关联已变更，请先核对现有条目。")
                    conn.execute(
                        """INSERT INTO zotero_links(
                             document_uuid, instance_id, library_type, group_id, item_key,
                             item_type, last_snapshot_json, last_date_modified,
                             managed_fields_json, status, updated_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', 'linked', datetime('now'))
                           ON CONFLICT(document_uuid) DO UPDATE SET
                             instance_id=excluded.instance_id,
                             library_type=excluded.library_type,
                             group_id=excluded.group_id,
                             item_key=excluded.item_key,
                             item_type=excluded.item_type,
                             last_snapshot_json=excluded.last_snapshot_json,
                             last_date_modified=excluded.last_date_modified,
                             status='linked',
                             updated_at=datetime('now')""",
                        (
                            rec["document_uuid"],
                            st["instanceId"],
                            target_lib["type"],
                            target_lib["groupID"],
                            snapshot["key"],
                            snapshot["itemType"],
                            json.dumps(snapshot, ensure_ascii=False),
                            snapshot.get("dateModified"),
                        ),
                    )
                    conn.execute(
                        "UPDATE zotero_write_log SET state='succeeded', error_code=NULL, error_message=NULL, updated_at=datetime('now') WHERE request_id=?",
                        (request_id,),
                    )
            finally:
                conn.close()
        message = f"已确认条目 {snapshot['key']} 存在并补录关联。"
        if rec["operation"] == "create":
            folder = json.loads(rec["payload_json"]).get("collection")
            if folder and folder["key"] not in snapshot.get("data", {}).get("collections", []):
                message += "原分类归属未确认，请在批量导入中重新选择分类。"
        return {"requestId": request_id, "found": True, "state": "succeeded", "itemKey": snapshot["key"], "message": message}

    # ------------------------------------------------------------ update ---

    def preview_update(self, library: Path, generation: str, doc_ids: list[int]) -> dict[str, Any]:
        docs = self._fetch_docs(library, doc_ids)
        links = self._fetch_links_by_uuid(library, [d["uuid"] for d in docs])
        st = self._require_bridge_status(need_write=True)

        items_preview: list[dict[str, Any]] = []
        for doc in docs:
            link = links.get(doc["uuid"])
            if link is None:
                items_preview.append({
                    "docId": int(doc["id"]), "documentUuid": doc["uuid"], "title": doc["title"],
                    "status": "unlinked", "message": "尚未关联 Zotero 条目。", "diffs": [],
                })
                continue
            if link["instanceId"] != st["instanceId"]:
                items_preview.append({
                    "docId": int(doc["id"]), "documentUuid": doc["uuid"], "title": doc["title"],
                    "status": "needs_review", "message": "Zotero 实例不一致，请先核对或重新绑定。", "diffs": [],
                })
                continue
            target_lib = link["library"]
            lib_info = _find_library_info(st.get("libraries", []), target_lib)
            if lib_info is None or not lib_info.get("editable"):
                items_preview.append({
                    "docId": int(doc["id"]), "documentUuid": doc["uuid"], "title": doc["title"],
                    "status": "read_only", "message": "目标 Zotero 库为只读或不可访问。", "diffs": [],
                })
                continue
            try:
                live = self.client.get_item(target_lib, link["itemKey"])
            except ZoteroBridgeError as exc:
                items_preview.append({
                    "docId": int(doc["id"]), "documentUuid": doc["uuid"], "title": doc["title"],
                    "status": "missing", "message": f"读取 Zotero 条目失败：{exc}", "diffs": [],
                })
                continue
            if live.get("deleted"):
                items_preview.append({
                    "docId": int(doc["id"]), "documentUuid": doc["uuid"], "title": doc["title"],
                    "status": "deleted", "message": "Zotero 条目已移入回收站。", "diffs": [],
                })
                continue

            live_data = live.get("data") or {}
            last_data = (link.get("lastSnapshot") or {}).get("data") or {}
            mapped = map_document_to_zotero(
                doc,
                item_type=live["itemType"] if live["itemType"] in ITEM_TYPE_FIELDS else None,
                existing_extra=str(live_data.get("extra") or ""),
            )
            diffs: list[dict[str, Any]] = []
            for field_name, local_val in mapped["fields"].items():
                live_val = str(live_data.get(field_name) or "")
                last_val = str(last_data.get(field_name) or "")
                if local_val == live_val:
                    continue
                externally_modified = (live_val != last_val)
                diffs.append({
                    "field": field_name,
                    "localValue": local_val,
                    "zoteroValue": live_val,
                    "lastConfirmedValue": last_val,
                    "conflict": externally_modified,
                    # 外部手改值默认保留（不勾选），避免意外覆盖。
                    "selected": not externally_modified,
                })

            # creators 差异比较
            live_creators = live_data.get("creators") or []
            last_creators = last_data.get("creators") or []
            local_creators = mapped["creators"]
            if local_creators and json.dumps(local_creators, sort_keys=True) != json.dumps(live_creators, sort_keys=True):
                externally_modified = json.dumps(live_creators, sort_keys=True) != json.dumps(last_creators, sort_keys=True)
                diffs.append({
                    "field": "creators",
                    "localValue": local_creators,
                    "zoteroValue": live_creators,
                    "lastConfirmedValue": last_creators,
                    "conflict": externally_modified,
                    "selected": not externally_modified,
                })

            items_preview.append({
                "docId": int(doc["id"]),
                "documentUuid": doc["uuid"],
                "title": doc["title"],
                "status": "ready" if diffs else "up_to_date",
                "itemKey": live["key"],
                "itemType": live["itemType"],
                "library": target_lib,
                "dateModified": live.get("dateModified"),
                "liveSnapshot": live,
                "warnings": mapped["warnings"],
                "diffs": diffs,
            })

        token = self._store_preview({
            "kind": "update",
            "library": str(Path(library).resolve()),
            "generation": generation,
            "instanceId": st["instanceId"],
            "items": items_preview,
        })
        return {
            "previewToken": token,
            "generation": generation,
            "instanceId": st["instanceId"],
            "syncNotice": "更新后的书目会按用户已有的 Zotero 同步设置上传；未勾选字段及外部手改值将保留。",
            "items": [
                {k: v for k, v in item.items() if k != "liveSnapshot"}
                for item in items_preview
            ],
        }

    def commit_update(self, library: Path, generation: str, preview_token: str, *,
                      selections: dict[str, list[str]],
                      cancel_event: threading.Event | None = None) -> dict[str, Any]:
        preview = self._take_preview(preview_token, kind="update", library=library, generation=generation)
        st = self._require_bridge_status(need_write=True)
        if st["instanceId"] != preview["instanceId"]:
            raise ZoteroBridgeError("instance_mismatch", "Zotero 实例已变化，请重新预览。")

        results: list[dict[str, Any]] = []
        cancelled = False
        for entry in preview["items"]:
            doc_id = entry["docId"]
            doc_uuid = entry["documentUuid"]
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                results.append({"docId": doc_id, "documentUuid": doc_uuid, "title": entry["title"], "status": "cancelled", "message": "批量操作已取消。"})
                continue
            if entry["status"] != "ready":
                results.append({"docId": doc_id, "documentUuid": doc_uuid, "title": entry["title"], "status": "skipped", "message": entry.get("message") or "无待更新字段。"})
                continue
            chosen = selections.get(str(doc_id))
            if chosen is None:
                chosen = selections.get(doc_uuid)
            if chosen is None:
                chosen = [d["field"] for d in entry["diffs"] if d["selected"]]
            chosen_set = set(chosen)
            if not chosen_set:
                results.append({"docId": doc_id, "documentUuid": doc_uuid, "title": entry["title"], "status": "skipped", "itemKey": entry["itemKey"], "message": "未勾选需要更新的字段，已保留 Zotero 现有值。"})
                continue

            change_fields: dict[str, str] = {}
            expected_fields: dict[str, str] = {}
            change_creators: list[dict[str, str]] | None = None
            expected_creators: list[dict[str, Any]] | None = None
            for diff in entry["diffs"]:
                if diff["field"] not in chosen_set:
                    continue
                if diff["field"] == "creators":
                    change_creators = diff["localValue"]
                    expected_creators = diff["zoteroValue"]
                else:
                    change_fields[diff["field"]] = diff["localValue"]
                    expected_fields[diff["field"]] = diff["zoteroValue"]

            expected_payload: dict[str, Any] = {
                "dateModified": entry["dateModified"],
                "fields": expected_fields,
            }
            changes_payload: dict[str, Any] = {"fields": change_fields}
            if change_creators is not None:
                expected_payload["creators"] = expected_creators
                changes_payload["creators"] = change_creators

            req_id = uuid.uuid4().hex
            target_lib = entry["library"]
            with library_lock(library):
                conn = connect(library / LIB_DB_NAME)
                try:
                    with conn:
                        conn.execute(
                            """INSERT INTO zotero_write_log(
                                 request_id, document_uuid, operation, instance_id,
                                 library_type, group_id, item_key, payload_json, state
                               ) VALUES (?, ?, 'update', ?, ?, ?, ?, ?, 'pending')""",
                            (req_id, doc_uuid, st["instanceId"], target_lib["type"], target_lib["groupID"],
                             entry["itemKey"], json.dumps(changes_payload, ensure_ascii=False)),
                        )
                finally:
                    conn.close()

            try:
                resp = self.client.update_item(
                    library=target_lib,
                    key=entry["itemKey"],
                    expected=expected_payload,
                    changes=changes_payload,
                )
            except ZoteroBridgeError as exc:
                state = "conflict" if exc.code == "conflict" else ("uncertain" if exc.uncertain else "failed")
                self._update_write_log(library, req_id, state, exc.code, str(exc))
                results.append({
                    "docId": doc_id,
                    "documentUuid": doc_uuid,
                    "title": entry["title"],
                    "status": state,
                    "itemKey": entry["itemKey"],
                    "errorCode": exc.code,
                    "conflicts": exc.details.get("conflicts", []) if exc.code == "conflict" else [],
                    "message": "Zotero 条目在预览后已被修改，已中止覆盖，请重新预览核对。" if exc.code == "conflict" else str(exc),
                })
                continue

            snapshot = resp["item"]
            with library_lock(library):
                conn = connect(library / LIB_DB_NAME)
                try:
                    with conn:
                        conn.execute(
                            """UPDATE zotero_links
                               SET last_snapshot_json=?, last_date_modified=?,
                                   managed_fields_json=?, status='linked', updated_at=datetime('now')
                               WHERE document_uuid=?""",
                            (
                                json.dumps(snapshot, ensure_ascii=False),
                                snapshot.get("dateModified"),
                                json.dumps(sorted(chosen_set), ensure_ascii=False),
                                doc_uuid,
                            ),
                        )
                        conn.execute(
                            "UPDATE zotero_write_log SET state='succeeded', error_code=NULL, error_message=NULL, updated_at=datetime('now') WHERE request_id=?",
                            (req_id,),
                        )
                finally:
                    conn.close()
            results.append({
                "docId": doc_id,
                "documentUuid": doc_uuid,
                "title": entry["title"],
                "status": "updated",
                "itemKey": snapshot["key"],
                "updatedFields": sorted(chosen_set),
                "message": f"已更新 {len(chosen_set)} 个字段。",
            })

        self._discard_preview(preview_token)
        return {"cancelled": cancelled, "results": results}

    # ------------------------------------------------------------ open / unlink ---

    def open_in_zotero(self, library: Path, doc_id: int) -> dict[str, Any]:
        doc = self._fetch_docs(library, [doc_id])[0]
        link = self._fetch_links_by_uuid(library, [doc["uuid"]]).get(doc["uuid"])
        if link is None:
            raise ZoteroBridgeError("not_linked", "该文献尚未关联 Zotero 条目。")
        st = self._require_bridge_status(need_write=False)
        if link["instanceId"] != st["instanceId"]:
            raise ZoteroBridgeError("instance_mismatch", "当前 Zotero 实例与该关联不一致，请先核对。")
        self.client.open_item(link["library"], link["itemKey"])
        return {"docId": doc_id, "itemKey": link["itemKey"], "opened": True}

    def unlink(self, library: Path, doc_ids: list[int]) -> dict[str, Any]:
        docs = self._fetch_docs(library, doc_ids)
        uuids = [d["uuid"] for d in docs]
        marks = ",".join("?" for _ in uuids)
        with library_lock(library):
            conn = connect(library / LIB_DB_NAME)
            try:
                with conn:
                    cur = conn.execute(f"DELETE FROM zotero_links WHERE document_uuid IN ({marks})", uuids)
                    removed = cur.rowcount
            finally:
                conn.close()
        return {"removed": removed, "docIds": [int(d["id"]) for d in docs]}

    # ------------------------------------------------------------ Word handoff ---

    def prepare_word_citation(self, library: Path, doc_ids: list[int], *,
                              ttl_seconds: int = DEFAULT_HANDOFF_TTL) -> dict[str, Any]:
        docs = self._fetch_docs(library, doc_ids)
        links = self._fetch_links_by_uuid(library, [d["uuid"] for d in docs])
        st = self._require_bridge_status(need_write=False)
        if not st.get("verified") or not st.get("prefillEnabled"):
            raise ZoteroBridgeError(
                "version_unverified",
                f"Zotero {st.get('zoteroVersion', '未知')} 未经过版本验证，文书引文预填已禁用。",
                details={"zoteroVersion": st.get("zoteroVersion")},
            )

        handoff_items: list[dict[str, Any]] = []
        missing_docs: list[str] = []
        mismatched_docs: list[str] = []
        for doc in docs:
            link = links.get(doc["uuid"])
            if link is None:
                missing_docs.append(doc["title"])
                continue
            if link["instanceId"] != st["instanceId"]:
                mismatched_docs.append(doc["title"])
                continue
            # 确认条目在 Zotero 中仍存在且未删除。
            live = self.client.get_item(link["library"], link["itemKey"])
            if live.get("deleted"):
                raise ZoteroBridgeError("item_deleted", f"文献「{doc['title']}」对应的 Zotero 条目在回收站中，无法引用。")
            handoff_items.append({
                "docId": int(doc["id"]),
                "documentUuid": doc["uuid"],
                "title": doc["title"],
                "library": link["library"],
                "key": link["itemKey"],
            })

        if missing_docs:
            raise ZoteroBridgeError("not_linked", f"以下文献尚未关联 Zotero 条目，请先绑定或新建：{'、'.join(missing_docs[:3])}")
        if mismatched_docs:
            raise ZoteroBridgeError("instance_mismatch", f"以下文献关联的 Zotero 实例与当前不符，请先核对：{'、'.join(mismatched_docs[:3])}")

        prepared = self.client.prepare_citation(
            handoff_items,
            instance_id=st["instanceId"],
            ttl_seconds=ttl_seconds,
        )
        return {
            **prepared,
            "targets": [
                {"docId": h["docId"], "title": h["title"], "key": h["key"], "library": h["library"]}
                for h in handoff_items
            ],
            "instruction": "请切换到 Word 将光标放在目标位置，点击 Zotero 选项卡中的「Add/Edit Citation（添加／编辑引文）」，核对书目并按需手填页码后确认插入。",
        }

    def word_citation_status(self, request_id: str) -> dict[str, Any]:
        return self.client.citation_status(request_id)

    def revoke_word_citation(self, request_id: str) -> dict[str, Any]:
        return self.client.revoke_citation(request_id)

    # ------------------------------------------------------------ internal ---

    @staticmethod
    def _matches_creation(snapshot: Any, key: str, item_type: str, folder: dict | None) -> bool:
        return (isinstance(snapshot, dict) and snapshot.get("key") == key and snapshot.get("itemType") == item_type
                and not snapshot.get("deleted")
                and (not folder or folder["key"] in snapshot.get("data", {}).get("collections", [])))

    def _try_verify_key(self, target_lib: dict[str, Any], key: str, instance_id: str) -> dict[str, Any] | None:
        try:
            return self.client.get_item(target_lib, key, expected_instance=instance_id)
        except ZoteroBridgeError:
            return None

    def _update_write_log(self, library: Path, request_id: str, state: str,
                          error_code: str | None, error_message: str | None) -> None:
        with library_lock(library):
            conn = connect(library / LIB_DB_NAME)
            try:
                with conn:
                    conn.execute(
                        """UPDATE zotero_write_log
                           SET state=?, error_code=?, error_message=?, updated_at=datetime('now')
                           WHERE request_id=?""",
                        (state, error_code, (error_message or "")[:500], request_id),
                    )
            finally:
                conn.close()


def _find_library_info(libraries: list[dict[str, Any]], target: dict[str, Any]) -> dict[str, Any] | None:
    for lib in libraries:
        if target["type"] == "user" and lib.get("type") == "user":
            return lib
        if target["type"] == "group" and lib.get("type") == "group" and lib.get("groupID") == target["groupID"]:
            return lib
    return None


def _link_row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    try:
        snapshot = json.loads(row["last_snapshot_json"])
    except (TypeError, json.JSONDecodeError):
        snapshot = {}
    try:
        managed = json.loads(row["managed_fields_json"])
    except (TypeError, json.JSONDecodeError):
        managed = []
    return {
        "documentUuid": row["document_uuid"],
        "instanceId": row["instance_id"],
        "library": {"type": row["library_type"], "groupID": row["group_id"]},
        "itemKey": row["item_key"],
        "itemType": row["item_type"],
        "lastDateModified": row["last_date_modified"],
        "lastSnapshot": snapshot,
        "managedFields": managed,
        "status": row["status"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }
