"""Cloud service catalogue: one model and one capability per TOML file.

This module never imports a model SDK or calls an endpoint. Connection tests
are executed by the runtime; only their safe metadata is recorded here.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tomllib
from urllib.parse import urlparse
import uuid

import tomlkit

from ..config import _atomic_toml, _clean_toml, _file_revision, _update_toml_document
from ..library_lock import library_lock
from ..runtime_paths import runtime_dir
from .concurrency import runtime_defaults
from .contracts import ModelError
from .preset_catalog import (ASYNC_PAGE_OCR, EXTRA_PROTOCOL_TYPES, connection_templates,
                             embedding_limits)

SCHEMA_VERSION = 3
PROTOCOLS = {"paddleocr": "paddleocr-api", "mineru": "mineru-api",
             "qwen": "dashscope", "custom": "openai-compatible"}
# Only the four legacy providers above infer a protocol from the display name.
_PROTOCOL_PROVIDERS = {wire: name for name, wire in PROTOCOLS.items()} | {"dashscope-ocr": "qwen-ocr"}
_PROTOCOL_PROVIDERS.update({wire: wire for wire in EXTRA_PROTOCOL_TYPES})
SUPPORTED_PROTOCOLS = frozenset(_PROTOCOL_PROVIDERS)
_BAILIAN = {"dashscope", "dashscope-ocr"}
_OCR_MODELS = {
    "cn-beijing": ("qwen3.5-ocr", "qwen-vl-ocr"),
    "ap-southeast-1": ("qwen-vl-ocr",),
}
_FIELDS = {"schema_version", "id", "name", "type", "provider", "protocol", "model",
           "base_url", "workspace_id", "region", "enabled", "archived", "key_ref",
           "key_env", "capabilities", "test", "created_at", "updated_at", "legacy",
           "provider_label", "bailian_direct", "mineru_direct", "query_prefix", "document_prefix"}
_PUBLIC = {"source_path", "file_revision", "revision", "key_set", "credential_present",
           "credential_source", "paused", "read_only", "status_message", "test_status",
           "endpoint_advisory"}
_ORIGINS: dict[str, tuple[Path, str]] = {}
_LEGACY_NAMESPACE = uuid.UUID("a4822694-a241-523d-96ac-fb42adb1119b")
_QWEN = {
    "qwen3.7-text-embedding": ([2560, 2048, 1536, 1024, 768, 512, 256], 128000, 20),
    "qwen3.7-text-embedding-flash": ([1024, 768, 512, 256], 128000, 20),
    "text-embedding-v4": ([2048, 1536, 1024, 768, 512, 256, 128, 64], 8192, 10),
}
_LEGACY_PARAMETERS = {"timeout", "retries", "concurrency", "lang", "chunk_pages", "chunk_mb",
                      "render_dpi", "max_tokens", "batch_size", "query_prefix", "document_prefix",
                      "ocr_mode", "page_range", "enable_table", "enable_formula", "options"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def services_dir() -> Path:
    return runtime_dir() / "models" / "services"


def _path(reference: str) -> Path:
    from .profiles import _filename
    return services_dir() / _filename(reference)


def _base_revision(value: dict) -> str:
    core = {key: item for key, item in value.items()
            if key in _FIELDS - {"test", "created_at", "updated_at", "name", "provider_label",
                                 "enabled", "archived"}}
    if isinstance(core.get("legacy"), dict):
        core["legacy"] = {key: item for key, item in core["legacy"].items() if key != "dimension_revision"}
    # Provider is a display brand now. Use the historical routing token in the
    # hash so old schema3 revisions survive and brand edits do not revoke tests.
    core["provider"] = _PROTOCOL_PROVIDERS[service_protocol(value)]
    return hashlib.sha256(json.dumps(core, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def service_protocol(service: dict) -> str:
    """The wire protocol is independent of the user-facing provider brand.

    Old schema3 files omitted protocol for four historical provider identifiers.
    Their inference stays stable; all other brands default to OpenAI compatibility.
    """
    protocol = service.get("protocol")
    if protocol is None:
        provider = service.get("provider")
        protocol = PROTOCOLS.get(provider, "openai-compatible") if isinstance(provider, str) else "openai-compatible"
    if not isinstance(protocol, str) or protocol not in SUPPORTED_PROTOCOLS:
        raise ModelError("模型协议暂未接入，请选择已支持的平台。")
    return protocol


def endpoint_advisory(service: dict) -> dict | None:
    """Describe known official-host protocol conflicts without hiding old files.

    A proxy may intentionally expose any path, so only Alibaba's official API
    host families are recognized. Messages never include a user URL or workspace.
    """
    address = service.get("base_url")
    if not isinstance(address, str):return None
    try:
        parsed = urlparse(address)
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    official = (host == "maas.aliyuncs.com" or host.endswith(".maas.aliyuncs.com")
                or re.fullmatch(r"dashscope(?:-[a-z0-9]+)*\.aliyuncs\.com", host) is not None)
    if not official:return None
    protocol = service_protocol(service)
    path = parsed.path.lower().rstrip("/")
    if protocol in _BAILIAN and (path == "/compatible-mode/v1" or path.startswith("/compatible-mode/v1/")):
        return {"code": "dashscope-compatible-endpoint", "suggested_path": "/api/v1",
                "message": "模型平台与 Base URL 不匹配：百炼原生使用 DashScope 协议，当前地址是 OpenAI 兼容路径 /compatible-mode/v1。请保留原主机，将 Base URL 路径改为 /api/v1，保存后重新测试；不会自动切换协议或修改地址。"}
    if protocol == "openai-compatible" and (path == "/api/v1" or path.startswith("/api/v1/")):
        return {"code": "openai-native-endpoint", "suggested_path": "/compatible-mode/v1",
                "message": "模型平台与 Base URL 不匹配：OpenAI 兼容平台不能使用百炼原生路径 /api/v1。请核对平台；使用兼容接口时保留原主机并将路径改为 /compatible-mode/v1，或明确选择百炼原生平台后再测试；不会自动切换。"}
    return None


def require_endpoint_compatibility(service: dict) -> None:
    advisory = endpoint_advisory(service)
    if advisory:raise ModelError(advisory["message"])


def service_capabilities(service: dict) -> dict:
    protocol, kind = service_protocol(service), service["type"]
    if kind in {"llm", "rerank", "multimodal_embedding"}:
        return {"max_input_tokens": service.get("capabilities", {}).get("max_input_tokens"),
                "runtime_defaults": runtime_defaults()}
    cap = {"supports_ocr_mode": False, "supported_ocr_modes": ["auto"],
           "supports_language": False, "languages": [], "supports_table": False,
           "supports_formula": False, "supports_page_range": False,
           "recommended_pages_per_request": 1, "max_pages_per_request": 1,
           "max_bytes": 32 * 1024 * 1024, "supported_dimensions": [],
           "default_dimension": None, "max_input_tokens": 512, "max_batch": 16,
           "runtime_defaults": runtime_defaults()}
    if protocol in {"paddleocr-api", "mineru-api", *ASYNC_PAGE_OCR}:
        try:poll_timeout=int(os.environ.get('SK_OCR_POLL_TIMEOUT_SECONDS','1800'))
        except ValueError:raise ModelError('SK_OCR_POLL_TIMEOUT_SECONDS 须为 1–86400 秒的整数。') from None
        if not 1<=poll_timeout<=86400:raise ModelError('SK_OCR_POLL_TIMEOUT_SECONDS 须为 1–86400 秒的整数。')
        cap['runtime_defaults']['poll_timeout']=poll_timeout
    if protocol in {"paddleocr-api", "mineru-api"}:
        cap.update(supports_page_range=True, recommended_pages_per_request=20,
                   max_pages_per_request=1000 if protocol == "paddleocr-api" else 200,
                   max_bytes=50_000_000 if protocol == "paddleocr-api" else 200_000_000)
        if protocol == "mineru-api":
            cap.update(supports_ocr_mode=True,
                       supported_ocr_modes=["auto", "force"],
                       supports_language=True, languages=["ch", "en"],
                       supports_table=True, supports_formula=True)
        else:
            structure = service["model"] == "PP-StructureV3"
            cap.update(supports_table=structure, supports_formula=structure)
    elif EXTRA_PROTOCOL_TYPES.get(protocol) == "ocr":
        cap.update(supports_page_range=True, max_batch=1)
        if protocol == "baidu-cloud-ocr":
            cap["max_bytes"] = 50_000_000
    elif protocol == "dashscope-ocr":
        cap.update(supports_page_range=True, max_batch=1,
                   max_input_tokens=49152 if service["model"] == "qwen3.5-ocr" else 30000)
    elif protocol == "dashscope":
        dimensions, tokens, batch = _QWEN[service["model"]]
        cap.update(supported_dimensions=list(dimensions), default_dimension=1024,
                   max_input_tokens=tokens, max_batch=batch)
    if protocol == "openai-compatible" or EXTRA_PROTOCOL_TYPES.get(protocol) == "embedding":
        if kind == "ocr":
            model = service.get("model", "").lower()
            if model in {"paddlepaddle/paddleocr-vl-1.5", "paddlepaddle/paddleocr-vl", "paddleocr-vl"}:
                cap["ocr_task"] = "paddle-text"
            elif model == "deepseek-ai/deepseek-ocr":
                cap["ocr_task"] = "deepseek-text"
        limit, batch = embedding_limits(service) if kind == "embedding" else (512, 16)
        cap["max_input_tokens"] = service.get("capabilities", {}).get("max_input_tokens", limit)
        cap["max_batch"] = batch
        test = service.get("test") or {}
        measured = test.get("actual_dim")
        if (kind == "embedding" and test.get("success") is True
                and test.get("tested_revision") == _base_revision(service)
                and type(measured) is int and 1 <= measured <= 8192):
            cap.update(supported_dimensions=[measured], default_dimension=measured)
        legacy_dim = (service.get("legacy") or {}).get("dimension")
        if (kind == "embedding" and not cap["supported_dimensions"] and type(legacy_dim) is int
                and service.get("legacy", {}).get("dimension_revision") == _base_revision(service)):
            cap.update(supported_dimensions=[legacy_dim], default_dimension=legacy_dim)
    cap["supported_languages"] = list(cap["languages"])
    cap["per_file_pages"] = cap["max_pages_per_request"]
    return cap


def _revision(value):
    # Tests and timestamps cannot invalidate a still-current connection form.
    return _base_revision(value)


def same_parser_connection(previous: dict | None, current: dict | None) -> bool:
    """A route toggle can reconnect to an existing batch, never change its owner."""
    if not previous or not current:
        return not previous and not current
    if previous["id"] != current["id"]:
        return False
    if previous.get("revision") == current.get("revision"):
        return True
    route = {"mineru-api": "mineru_direct", "dashscope-ocr": "bailian_direct"}.get(current.get("protocol"))
    if not route or bool(previous.get(route)) == bool(current.get(route)):
        return False
    # Restore only the old flag, then compare against the accepted revision.
    # Revalidation removes derived capabilities from the business snapshot.
    return _base_revision(validate_service(current | {route: bool(previous.get(route))})) == previous.get("revision")


def _text(value, label, *, empty=False, limit=32768):
    if not isinstance(value, str) or len(value) > limit or "\0" in value or (not empty and not value.strip()):
        raise ModelError(f"{label} 无效。")
    return value.strip()


def validate_service(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ModelError("模型服务配置必须是对象。")
    p = copy.deepcopy(value)
    for key in _PUBLIC:
        p.pop(key, None)
    unknown = set(p) - _FIELDS
    if unknown:
        raise ModelError("模型服务含不支持的字段：" + ", ".join(sorted(unknown)) + "。密钥须单独输入或使用凭据引用。")
    if p.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ModelError("单模型服务使用 schema_version = 3；旧配置请使用导入迁移。")
    p["schema_version"] = SCHEMA_VERSION
    p.setdefault("id", "model_" + uuid.uuid4().hex)
    p["id"] = _text(p["id"], "模型 ID", limit=100)
    p["name"] = _text(p.get("name"), "模型显示名称", limit=100)
    if p.get("type") not in {"ocr", "embedding", "llm", "multimodal_embedding", "rerank"}:
        raise ModelError("不支持该模型类型。")
    p["provider"] = _text(p.get("provider"), "服务商", limit=100)
    protocol = p["protocol"] = service_protocol(p)
    if (protocol in {"paddleocr-api", "mineru-api", "dashscope-ocr"} and p["type"] != "ocr"
            or protocol == "dashscope" and p["type"] != "embedding"
            or protocol == "openai-compatible" and p["type"] not in {"ocr", "embedding", "llm"}
            or protocol in EXTRA_PROTOCOL_TYPES and EXTRA_PROTOCOL_TYPES[protocol] != p["type"]):
        raise ModelError("所选协议与模型类型不匹配。")
    p["model"] = _text(p.get("model"), "模型名称", limit=200)
    if protocol == "deepseek-ocr" and p["model"] not in {"text_recognition", "rich_layout_recognition"}:
        raise ModelError("DeepSeek 官方 OCR 请选择文字识别或版面识别用途。")
    if protocol in ASYNC_PAGE_OCR and p["model"] not in ASYNC_PAGE_OCR[protocol]["models"]:
        raise ModelError("该平台不支持此解析型号或档位，请从模型候选中选择。")
    p.setdefault("enabled", True)
    p.setdefault("archived", False)
    for key in ("enabled", "archived"):
        if type(p[key]) is not bool:
            raise ModelError(f"{key} 必须是布尔值。")
    legacy = p.get("legacy", {})
    if not isinstance(legacy, dict) or set(legacy) - {"profile_id", "role", "source_path", "adapter", "paused", "dimension", "dimension_revision", "parameters"}:
        raise ModelError("旧服务映射元数据无效。")
    parameters = legacy.get("parameters", {})
    if not isinstance(parameters, dict) or set(parameters) - _LEGACY_PARAMETERS:
        raise ModelError("旧业务参数元数据含不支持的字段。")
    if "options" in parameters and (not isinstance(parameters["options"], dict)
            or set(parameters["options"]) - {"temperature", "max_tokens"}):
        raise ModelError("旧 OCR 输出参数元数据无效。")
    for key,item in legacy.items():
        if key in {'parameters','dimension'}:continue
        if key=='paused':
            if type(item) is not bool:raise ModelError('旧本地暂停标记必须是布尔值。')
        elif not isinstance(item,str) or len(item)>32768 or '\0' in item:
            raise ModelError('旧服务映射字段必须是字符串。')
    if 'dimension' in legacy and (type(legacy['dimension']) is not int or not 1<=legacy['dimension']<=8192):
        raise ModelError('旧向量维度无效。')
    for key,item in parameters.items():
        if key=='options':
            for option,value in item.items():
                if type(value) not in (int,float) or not math.isfinite(value):raise ModelError('旧输出参数必须是有限数值。')
                if option=='temperature' and not 0<=value<=2 or option=='max_tokens' and (type(value) is not int or not 1<=value<=32768):
                    raise ModelError('旧输出参数超出范围。')
        elif key in {'enable_table','enable_formula'}:
            if type(item) is not bool:raise ModelError('旧业务开关必须是布尔值。')
        elif key in {'query_prefix','document_prefix','lang','ocr_mode','page_range'}:
            if key=='page_range' and item is None:continue
            if not isinstance(item,str) or len(item)>32768 or '\0' in item:raise ModelError('旧业务文本参数必须是字符串。')
        elif type(item) not in (int,float) or not math.isfinite(item) or item<0:
            raise ModelError('旧业务技术参数必须是非负有限数值。')
    if legacy.get("paused") or p["archived"]:
        p["enabled"] = False
    for key in ("key_ref", "key_env", "workspace_id", "region", "provider_label"):
        if key in p:
            p[key] = _text(p[key], key, empty=True)
    if protocol == "textin-ocr" and (p["model"] != "xParse" or
            not re.fullmatch(r"[a-zA-Z0-9._-]+", p.get("workspace_id", ""))):
        raise ModelError("TextIn 请选择 xParse 并填写有效的 App ID。")
    p.setdefault("region", "cn-beijing" if protocol in _BAILIAN else "")
    if protocol in _BAILIAN:
        if p["region"] not in {"cn-beijing", "ap-southeast-1"}:
            raise ModelError("Qwen Region 仅支持 cn-beijing／ap-southeast-1。")
        if protocol == "dashscope-ocr" and p["model"] not in _OCR_MODELS[p["region"]]:
            raise ModelError("该地域不支持所选百炼 OCR 模型，请核对模型和地域。")
        if protocol == "dashscope" and p["model"] not in _QWEN:
            raise ModelError("Qwen 模型不在当前已验证的能力表中。")
        if p["region"] == "ap-southeast-1" and p["model"] == "qwen3.7-text-embedding-flash":
            raise ModelError("新加坡当前不提供 qwen3.7-text-embedding-flash。")
    if not p.get("base_url"):
        if protocol == "paddleocr-api":
            p["base_url"] = "https://paddleocr.aistudio-app.com"
        elif protocol == "mineru-api":
            p["base_url"] = "https://mineru.net/api/v4"
        elif protocol in _BAILIAN and p.get("workspace_id"):
            workspace = p["workspace_id"]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", workspace):
                raise ModelError("Workspace 必须是有效工作空间标识。")
            p["base_url"] = f"https://{workspace}.{p['region']}.maas.aliyuncs.com/api/v1"
        elif not legacy.get("paused"):
            raise ModelError("请填写 Base URL；Qwen 也可填写 Workspace 以生成地址。")
        else:
            p["base_url"] = ""
    if p["base_url"]:
        p["base_url"] = _text(p["base_url"], "Base URL").rstrip("/")
        try:
            url = urlparse(p["base_url"])
            port = url.port
        except ValueError:
            raise ModelError("Base URL 的主机或端口无效。") from None
        if port == 0 or "\\" in p["base_url"] or any(ch.isspace() for ch in p["base_url"]):
            raise ModelError("Base URL 含无效字符或端口。")
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username
                or url.password or url.query or url.fragment):
            raise ModelError("Base URL 无效，不得携带凭据、查询参数或片段。")
        if url.scheme == "http" and url.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ModelError("非本机 API 地址必须使用 HTTPS。")
    if type(p.get("bailian_direct", False)) is not bool:
        raise ModelError("百炼直连开关必须是布尔值。")
    if p.get("bailian_direct"):
        from .bailian_direct import official_host
        if protocol not in _BAILIAN:
            raise ModelError("仅百炼原生向量或 OCR 服务可启用百炼直连。")
        official_host(p["base_url"])
    else:
        # Preserve the connection revision for pre-existing system-route services.
        p.pop("bailian_direct", None)
    if type(p.get("mineru_direct", False)) is not bool:
        raise ModelError("MinerU 直连开关必须是布尔值。")
    if p.get("mineru_direct"):
        from .bailian_direct import mineru_host
        if protocol != "mineru-api":
            raise ModelError("仅 MinerU 官方 OCR 服务可启用 MinerU 直连。")
        mineru_host(p["base_url"])
    else:
        p.pop("mineru_direct", None)
    raw_caps = p.get("capabilities") or {}
    if not isinstance(raw_caps, dict):
        raise ModelError("模型能力必须是对象。")
    # Public descriptors may round-trip through an editor; only the explicitly
    # supported custom technical limit is user-editable.
    p["capabilities"] = {}
    if protocol == "openai-compatible" or EXTRA_PROTOCOL_TYPES.get(protocol) == "embedding":
        default_limit = embedding_limits(p)[0] if p["type"] == "embedding" else 512
        limit = raw_caps.get("max_input_tokens", None if p["type"] == "llm" else default_limit)
        if limit is not None or p["type"] != "llm":
            if type(limit) is not int or not 32 <= limit <= 128000:
                raise ModelError("自定义模型 max_input_tokens 必须为 32–128000。")
            p["capabilities"]["max_input_tokens"] = limit
    for key in ("query_prefix", "document_prefix"):
        if key not in p:
            continue
        if p["type"] != "embedding" or protocol != "openai-compatible":
            raise ModelError("仅 OpenAI 兼容文本向量服务支持查询和正文前缀。")
        prefix = p[key]
        if not isinstance(prefix, str) or "\0" in prefix or len(prefix) > 4096:
            raise ModelError("向量前缀应为不超过 4096 字符的文本。")
        if len(prefix.encode("utf8")) + 20 > p["capabilities"]["max_input_tokens"]:
            raise ModelError("向量前缀未给正文或查询留出输入预算，请缩短前缀。")
    test = p.get("test") or {}
    if not isinstance(test, dict) or set(test) - {"success", "cancelled", "inconclusive", "pending_recovery", "tested_at", "tested_revision", "actual_dim", "latency_ms", "message"}:
        raise ModelError("连接测试元数据无效。")
    if 'success' in test and type(test['success']) is not bool:raise ModelError('连接测试状态无效。')
    if 'cancelled' in test and type(test['cancelled']) is not bool:raise ModelError('连接测试取消标记无效。')
    for key in ('inconclusive','pending_recovery'):
        if key in test and type(test[key]) is not bool:raise ModelError('连接测试恢复标记无效。')
    for key in ('tested_at','tested_revision','message'):
        if key in test and (not isinstance(test[key],str) or len(test[key])>1000):raise ModelError('连接测试说明必须是字符串。')
    if 'actual_dim' in test and (type(test['actual_dim']) is not int or not 1<=test['actual_dim']<=8192):raise ModelError('连接测试维度无效。')
    if 'latency_ms' in test and (type(test['latency_ms']) not in (int,float) or not math.isfinite(test['latency_ms']) or test['latency_ms']<0):raise ModelError('连接测试耗时无效。')
    p["test"] = test
    return p


def _read(path):
    file = Path(path).resolve()
    try:
        if file.stat().st_size > 1024 * 1024:
            raise ModelError("模型服务 TOML 超过 1 MiB。")
        data = file.read_bytes()
        raw = tomllib.loads(data.decode("utf-8"))
        raw.setdefault("id", file.stem)
        p = validate_service(raw)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise ModelError(f"模型服务 TOML 读不了或语法错误：{file}") from None
    p["revision"] = _revision(p)
    _ORIGINS[p["revision"]] = (file, hashlib.sha256(data).hexdigest())
    return p


load_service = _read


def legacy_service_id(profile_id: str, role: str) -> str:
    role = "ocr" if role == "vision" else role
    return "model_" + uuid.uuid5(_LEGACY_NAMESPACE, profile_id + "\0" + role).hex


def _legacy_service(profile: dict, role: str) -> dict:
    from .profiles import public_file_metadata
    from .registry import canonical_adapter
    settings = profile[role]
    adapter = canonical_adapter(settings["adapter"], role)
    supported = adapter == ("openai-vision" if role == "vision" else "openai-embed") and settings.get("deployment") == "cloud"
    legacy = {"profile_id": profile["id"], "role": "ocr" if role == "vision" else role,
              "source_path": public_file_metadata(profile)["source_path"],
              "adapter": adapter, "paused": not supported}
    parameters = {key: copy.deepcopy(settings[key]) for key in _LEGACY_PARAMETERS - {"options"}
                  if key in settings}
    options = {key: item for key, item in settings.get("options", {}).items()
               if key in {"temperature", "max_tokens"}}
    if options:parameters["options"] = options
    if parameters:legacy["parameters"] = parameters
    if role == "embedding" and type(settings.get("dim")) is int:
        legacy["dimension"] = settings["dim"]
    p = {"schema_version": 3, "id": legacy_service_id(profile["id"], role),
         "name": (profile["name"] + (" · OCR" if role == "vision" else " · Embedding"))[:100],
         "type": "ocr" if role == "vision" else "embedding", "provider": "custom",
         "provider_label": settings.get("provider", adapter), "model": settings["model"],
         "base_url": settings.get("base_url", ""), "enabled": supported, "legacy": legacy,
         "capabilities": {"max_input_tokens": settings.get("max_tokens", 512)},
         "created_at": _now(), "updated_at": _now()}
    for key in ("key_ref", "key_env"):
        if settings.get(key):p[key] = settings[key]
    p = validate_service(p)
    if "dimension" in legacy:p["legacy"]["dimension_revision"] = _base_revision(p)
    return p


def _write(file: Path, value: dict, *, expected_revision=None, document=None):
    values = _clean_toml({key: item for key, item in value.items() if key in _FIELDS})
    before = _file_revision(file)
    if expected_revision is not None and before != expected_revision:
        raise ModelError("模型服务已在外部修改，请重新载入后保存。")
    if document is None:
        document = tomlkit.parse(file.read_text("utf-8")) if file.exists() else tomlkit.parse(
            "# 单模型云端服务；业务参数保存在资料库中。\n# 凭据只保存引用，不保存明文密钥。\n\n")
    _update_toml_document(document, values)
    _atomic_toml(file, document, values, expected_revision=before, validator=validate_service)
    return _read(file)


def _migrate_legacy():
    root = services_dir()
    marker = root / ".legacy-v2-complete"
    if marker.exists():return
    with library_lock(root):
        if marker.exists():return
        from .profiles import profiles
        for old in profiles():
            for role in ("vision", "embedding"):
                if role not in old:continue
                value = _legacy_service(old, role)
                path = _path(value["id"])
                if not path.exists():_write(path, value)
        marker.write_text("schema_version=3\n", encoding="utf-8")


def _catalogue():
    _migrate_legacy()
    values, errors, locations = [], [], {}
    for path in sorted(services_dir().glob("*.toml")):
        try:
            p = _read(path)
            values.append(p)
            locations.setdefault(p["id"], []).append(path)
        except (ValueError, TypeError) as exc:
            reference = path.stem
            try:
                raw_id = tomllib.loads(path.read_text("utf-8")).get("id")
                if isinstance(raw_id, str) and len(raw_id) <= 100:reference = raw_id
            except (OSError, UnicodeError, ValueError):pass
            errors.append({"id": reference, "source_path": str(path), "message": str(exc)})
    duplicate = {key for key, paths in locations.items() if len(paths) > 1}
    for reference in duplicate:
        errors.extend({"id": reference, "source_path": str(path), "message": "模型服务 ID 重复。"}
                      for path in locations[reference])
    return [p for p in values if p["id"] not in duplicate], errors


def list_services(include_archived=False) -> list[dict]:
    return [public_service(p) for p in _catalogue()[0] if include_archived or not p["archived"]]


def service_errors() -> list[dict]:
    from .profiles import profile_errors
    return _catalogue()[1] + profile_errors()


def get_service(reference: str, *, include_archived=False) -> dict:
    if not reference:raise ModelError("尚未选择模型服务。")
    values, errors = _catalogue()
    for p in values:
        if p["id"] == reference:
            if p["archived"] and not include_archived:raise ModelError("所选模型服务已归档。")
            return copy.deepcopy(p)
    for item in errors:
        if item["id"] == reference:raise ModelError("所选模型服务无效：" + item["message"])
    raise ModelError("所选模型服务不存在；不会自动改选其他服务。")


def public_service(value: dict) -> dict:
    p = validate_service(value)
    revision = _revision(p)
    origin = _ORIGINS.get(revision)
    public = {key: copy.deepcopy(item) for key, item in p.items()
              if key not in {"key_ref", "key_env", "capabilities"}}
    public.update(revision=revision, capabilities=service_capabilities(p),
                  key_set=bool(p.get("key_ref") or p.get("key_env")),
                  credential_present=bool(p.get("key_ref") or p.get("key_env")),
                  credential_source="environment" if p.get("key_env") else "protected" if p.get("key_ref") else "none",
                  paused=bool(p.get("legacy", {}).get("paused")),
                  read_only=bool(p.get("legacy", {}).get("paused")),
                  status_message="旧本地或其他协议配置已暂停，原始配置保留。" if p.get("legacy", {}).get("paused") else "",
                  endpoint_advisory=endpoint_advisory(p),
                  source_path=str(origin[0]) if origin else "",
                  file_revision=origin[1] if origin else "")
    return public


def _credential_target(service):
    address = urlparse(service["base_url"])
    default_port = 443 if address.scheme == "https" else 80
    return service_protocol(service), address.scheme, address.hostname, address.port or default_port


def save_service(value: dict, api_key="", *, clear_key=False, expected_revision=None,
                 _document=None) -> dict:
    if not isinstance(api_key, str) or len(api_key) > 16000 or type(clear_key) is not bool:
        raise ModelError("密钥输入无效。")
    if api_key and clear_key:raise ModelError("不能同时填写新密钥和清除密钥。")
    _migrate_legacy()
    p = validate_service(value)
    with library_lock(services_dir()):
        values, errors = _catalogue()
        old = next((item for item in values if item["id"] == p["id"]), None)
        damaged = {Path(item["source_path"]).resolve() for item in errors if item["id"] == p["id"]}
        if len(damaged) > 1:raise ModelError("模型服务 ID 重复，请先修复重复文件。")
        path = _ORIGINS[old["revision"]][0] if old else next(iter(damaged)) if damaged else _path(p["id"])
        if path.resolve().parent != services_dir().resolve():raise ModelError("服务文件不在管理目录内。")
        if expected_revision is not None and _file_revision(path) != expected_revision:
            raise ModelError("模型服务已在外部修改，请重新载入后保存。")
        if old:
            if old["type"] != p["type"]:raise ModelError("已保存模型的类型不可修改，请新增模型。")
            # A template can change the destination even when both providers
            # use /embeddings. Only an explicit secret, removal or named
            # environment binding can replace a credential on another origin.
            if (not api_key and not clear_key and (old.get("key_ref") or old.get("key_env"))
                    and _credential_target(old) != _credential_target(p)
                    and not (p.get("key_env") and not p.get("key_ref"))):
                raise ModelError("服务协议或地址已更换，请填写新密钥或明确移除原密钥。")
            if old.get("legacy"):p["legacy"] = old["legacy"]
            p["created_at"] = old.get("created_at", _now())
            p["test"] = old.get("test", {})
            if not (p.get("key_ref") or p.get("key_env")):
                for key in ("key_ref", "key_env"):
                    if old.get(key):p[key] = old[key]
        else:
            p["created_at"] = _now()
            p["test"] = {}
        if clear_key:
            p.pop("key_ref", None);p.pop("key_env", None)
        if api_key:
            from ..processing import store_secret
            p["key_ref"] = store_secret(api_key);p.pop("key_env", None)
        p["updated_at"] = _now()
        p = validate_service(p)
        return public_service(_write(path, p, expected_revision=expected_revision, document=_document))


def archive_service(reference: str, *, expected_revision=None) -> dict:
    p = get_service(reference, include_archived=True)
    p.update(enabled=False, archived=True)
    save_service(p, expected_revision=expected_revision)
    return {"id": reference, "archived": True}


def import_service(path: str | Path) -> dict:
    file = Path(path).resolve()
    try:
        if file.stat().st_size > 1024 * 1024:raise ModelError("模型服务 TOML 超过 1 MiB。")
        raw = tomllib.loads(file.read_text("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise ModelError("导入文件不是有效模型服务 TOML。") from None
    if raw.get("schema_version") == 3:
        raw.setdefault("id", file.stem)
        p = validate_service(raw)
        saved = save_service(p, _document=tomlkit.parse(file.read_text("utf-8")))
        return {"services": [saved], "errors": []}
    from .profiles import load_profile
    old = load_profile(file)
    return {"services": [save_service(_legacy_service(old, role))
                         for role in ("vision", "embedding") if role in old], "errors": []}


def record_test_result(reference: str, metadata: dict, *, expected_revision=None, cancelled: bool = False) -> dict:
    if type(cancelled) is not bool:raise ModelError("连接测试取消标记必须是布尔值。")
    with library_lock(services_dir()):
        p = get_service(reference)
        if expected_revision is not None and p["revision"] != expected_revision:
            raise ModelError("模型服务在测试期间已变化，请重新测试。")
        if not isinstance(metadata, dict):raise ModelError("测试结果元数据无效。")
        safe = {"success": metadata.get("success") is True and not cancelled,
                "tested_at": _now(), "tested_revision": _base_revision(p)}
        if cancelled:safe["cancelled"] = True
        if not safe['success'] and metadata.get('inconclusive') is True:safe['inconclusive']=True
        if p['type'] == 'ocr' and not safe['success'] and metadata.get('pending_recovery') is True:safe['pending_recovery']=True
        actual = metadata.get("actual_dim", metadata.get("dim"))
        if p['type'] != 'llm' and type(actual) is int and 1 <= actual <= 8192:safe["actual_dim"] = actual
        latency = metadata.get("latency_ms")
        if type(latency) in (int, float) and 0 <= latency < 86_400_000:safe["latency_ms"] = latency
        # Do not persist raw exception messages, response bodies or credentials.
        if cancelled:
            safe["message"] = "合成连接测试已取消，尚未完成验证。"
        elif safe["success"]:
            safe["message"] = "合成连接测试通过。"
        elif safe.get("pending_recovery"):
            safe["message"] = "合成连接测试尚未完成，可再次测试核对已提交请求。"
        elif safe.get("inconclusive"):
            safe["message"] = "合成连接测试尚未完成，可手动重新测试。重新测试会发送新的请求。"
        else:
            safe["message"] = "合成连接测试失败，请检查服务与凭据。"
        p["test"] = safe
        return public_service(_write(_ORIGINS[p["revision"]][0], p))


def service_presets() -> list[dict]:
    choices = []
    rows = [("paddleocr", "ocr", model, "") for model in
            ("PaddleOCR-VL-1.6", "PP-StructureV3", "PaddleOCR-VL-1.8", "PP-StructureV4")]
    rows += [("mineru", "ocr", model, "") for model in ("vlm", "pipeline")]
    rows += [("qwen-ocr", "ocr", model, region)
             for region, models in _OCR_MODELS.items() for model in models]
    rows += [("qwen", "embedding", model, region) for region in ("cn-beijing", "ap-southeast-1")
             for model in _QWEN if not (region == "ap-southeast-1" and model.endswith("-flash"))]
    for provider, kind, model, region in rows:
        protocol = "dashscope-ocr" if provider == "qwen-ocr" else PROTOCOLS[provider]
        sample = {"provider": provider, "protocol": protocol, "type": kind, "model": model, "region": region,
                  "capabilities": {}}
        choices.append({"id": f"{provider}:{model}:{region}", "name": model,
                        "type": kind, "provider": provider, "protocol": protocol,
                        "model": model, "region": region,
                        "base_url": "https://paddleocr.aistudio-app.com" if provider == "paddleocr" else
                                    "https://mineru.net/api/v4" if provider == "mineru" else "",
                        "capabilities": service_capabilities(sample)})
    for row in connection_templates():
        item = {key: value for key, value in row.items() if key not in {"max_input_tokens", "max_batch"}}
        item.update(id=":".join(str(row[key]) for key in ("type", "protocol", "provider", "model")),
                    name=row["model"], region="")
        item["capabilities"] = service_capabilities(item)
        choices.append(item)
    for kind in ("ocr", "embedding", "llm"):
        choices.append({"id": f"custom:{kind}", "name": "自定义 OpenAI 兼容服务", "type": kind,
                        "provider": "custom", "protocol": "openai-compatible", "model": "",
                        "base_url": "", "capabilities": service_capabilities({"provider": "custom", "type": kind})})
    return choices
