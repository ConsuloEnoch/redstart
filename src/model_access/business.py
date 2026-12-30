"""Library business recipes and immutable service resolution; no HTTP calls."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import sqlite3

from .contracts import ModelError
from .embedding_endpoints import embedding_prefixes
from .services import get_service, legacy_service_id, service_capabilities


def default_ingestion_config() -> dict:
    return {"parser": {"enabled": True, "model_id": None, "ocr_mode": "auto",
                       "language": "ch", "enable_table": True, "enable_formula": True,
                       "page_range": None,
                       "request_chunking": {"mode": "auto", "pages_per_chunk": None}},
            "embedding": {"enabled": False, "model_id": None, "dimension": 1024,
                          "max_input_tokens": None,
                          "text_chunking": {"mode": "auto", "size": 124, "overlap": 15}}}


def embedding_input_budget(service: dict, requested=None) -> int:
    """The role budget may narrow, but never enlarge, the service's safe limit."""
    maximum = (service.get("capabilities") or {}).get("max_input_tokens")
    if maximum is None:maximum = 512
    if type(maximum) is not int or not 32 <= maximum <= 128000:
        raise ModelError("向量模型的输入能力声明无效。")
    if requested is None:return maximum
    if type(requested) is not int or not 32 <= requested <= 128000:
        raise ModelError("向量输入预算必须是 32–128000 的整数，或留空沿用模型能力。")
    if requested > maximum:raise ModelError(f"向量输入预算不能超过模型声明的 {maximum} 上限。")
    return requested


def embedding_text_chunking(chunking: dict, budget: int, document_prefix="") -> dict:
    """Freeze an automatic character recipe; actual UTF-8 checks still apply."""
    available = budget - len(document_prefix.encode("utf-8")) - 16
    if available < 4:raise ModelError("向量输入预算不足以容纳前缀、安全余量与至少一个字符。")
    result = copy.deepcopy(chunking)
    if result.get("mode") == "auto":
        size = min(800, max(1, available // 4))
        result.update(size=size, overlap=min(100, size // 8))
    return result


def _merge_defaults(default: dict, value: dict, path="") -> dict:
    if not isinstance(value, dict):raise ModelError(f"{path or '业务配置'} 必须是对象。")
    unknown = set(value) - set(default)
    if unknown:raise ModelError("业务配置含不支持字段：" + ", ".join(path + key for key in sorted(unknown)))
    result = copy.deepcopy(default)
    for key, item in value.items():
        result[key] = _merge_defaults(default[key], item, path + key + ".") if isinstance(default[key], dict) else item
    return result


def validate_ingestion_config(value: dict | None) -> dict:
    p = _merge_defaults(default_ingestion_config(), {} if value is None else value)
    for role in ("parser", "embedding"):
        setting = p[role]
        if type(setting["enabled"]) is not bool:raise ModelError(f"{role}.enabled 必须是布尔值。")
        reference = setting["model_id"]
        if reference is not None and (not isinstance(reference, str) or not reference or len(reference) > 100):
            raise ModelError(f"{role}.model_id 无效。")
    parser = p["parser"]
    if parser["ocr_mode"] not in {"auto", "force", "off"}:raise ModelError("OCR 模式必须是 auto／force／off。")
    if not isinstance(parser["language"], str) or not parser["language"] or len(parser["language"]) > 100:
        raise ModelError("文档语言无效。")
    for key in ("enable_table", "enable_formula"):
        if type(parser[key]) is not bool:raise ModelError(f"{key} 必须是布尔值。")
    page_range = parser["page_range"]
    if page_range is not None:
        if not isinstance(page_range, str) or len(page_range) > 10000 or not page_range.strip():
            raise ModelError("处理页码范围无效。")
        parts = []
        for token in page_range.split(","):
            found = re.fullmatch(r"\s*([1-9]\d*)(?:\s*-\s*([1-9]\d*))?\s*", token)
            if not found or int(found[2] or found[1]) < int(found[1]):raise ModelError("页码范围应为 2,4-6，不能倒序或包含第 0 页。")
            parts.append(found[1] + ("-" + found[2] if found[2] else ""))
        parser["page_range"] = ",".join(parts)
    request = parser["request_chunking"]
    if request["mode"] not in {"auto", "custom"}:raise ModelError("调用分片模式必须是 auto／custom。")
    if request["mode"] == "custom":
        count = request["pages_per_chunk"]
        if type(count) is not int or not 1 <= count <= 1000:raise ModelError("每片页数必须为 1–1000。")
    else:request["pages_per_chunk"] = None
    embedding = p["embedding"]
    if embedding["dimension"] is not None and (type(embedding["dimension"]) is not int or not 1 <= embedding["dimension"] <= 8192):
        raise ModelError("向量维度必须为 1–8192。")
    budget = embedding["max_input_tokens"]
    if budget is not None and (type(budget) is not int or not 32 <= budget <= 128000):
        raise ModelError("向量输入预算必须是 32–128000 的整数，或留空沿用模型能力。")
    chunking = embedding["text_chunking"]
    if chunking["mode"] not in {"auto", "balanced", "custom", "structured"}:
        raise ModelError("文本切块模式必须是 auto／balanced／custom／structured。")
    if chunking["mode"] == "balanced":chunking.update(size=800, overlap=100)
    if (type(chunking["size"]) is not int or not 1 <= chunking["size"] <= 100000
            or type(chunking["overlap"]) is not int or not 0 <= chunking["overlap"] < chunking["size"]):
        raise ModelError("文本切块大小须大于 0，重叠须非负且小于切块大小。")
    return p


def resolve_ingestion_config(value: dict | None, *, needs_parser=True, needs_embedding=None,
                             expected_revisions=None) -> dict:
    explicit_dimension = isinstance(value, dict) and isinstance(value.get("embedding"), dict) and value["embedding"].get("dimension") is not None
    config = validate_ingestion_config(value)
    snapshots, revisions, effective = {}, {}, {}
    expected = expected_revisions or {}
    if not isinstance(expected, dict):raise ModelError("模型修订引用必须是对象。")
    wanted = {"parser": bool(needs_parser) and config["parser"]["enabled"],
              "embedding": config["embedding"]["enabled"] if needs_embedding is None else bool(needs_embedding)}
    for role, required in wanted.items():
        if not required:continue
        settings = config[role]
        if not settings["model_id"]:raise ModelError("请先选择解析模型。" if role == "parser" else "请先选择向量模型。")
        service = get_service(settings["model_id"])
        if service["type"] != ("ocr" if role == "parser" else "embedding"):
            raise ModelError("所选模型类型与业务角色不匹配。")
        if not service["enabled"] or service.get("legacy", {}).get("paused"):
            raise ModelError("所选模型已停用或暂停，请选择可用云端服务。")
        previous = expected.get(service["id"], expected.get(role))
        if previous is not None and previous != service["revision"]:
            raise ModelError("模型服务在确认前已变化，请重新检查本次发送目的地。")
        cap = service_capabilities(service)
        snapshot = copy.deepcopy(service)
        snapshot["capabilities"] = cap
        snapshots[role] = snapshot
        revisions[service["id"]] = service["revision"]
        resolved = {"model_id": service["id"], "runtime": copy.deepcopy(cap["runtime_defaults"])}
        legacy = service.get("legacy", {}).get("parameters", {})
        if role == "parser":
            mode = settings["ocr_mode"]
            if mode not in cap["supported_ocr_modes"]:raise ModelError("所选模型不支持当前 OCR 模式。")
            if cap["supports_ocr_mode"]:resolved["ocr_mode"] = mode
            if cap["supports_language"]:
                if settings["language"] not in cap["languages"]:raise ModelError("所选模型不支持当前文档语言。")
                resolved["language"] = settings["language"]
            elif settings["language"] != "ch":raise ModelError("所选模型不支持指定文档语言。")
            for key, capability in (("enable_table", "supports_table"), ("enable_formula", "supports_formula")):
                if cap[capability]:resolved[key] = settings[key]
                elif settings[key] is not True:raise ModelError("所选模型不支持修改表格／公式识别设置。")
            resolved["page_range"] = settings["page_range"]
            request = settings["request_chunking"]
            pages = request["pages_per_chunk"] if request["mode"] == "custom" else cap["recommended_pages_per_request"]
            if pages > cap["max_pages_per_request"]:raise ModelError("自定义分片超过所选服务的每片页数限制。")
            resolved["request_chunking"] = {"mode": request["mode"], "pages_per_chunk": pages,
                                             "max_bytes": cap["max_bytes"], "overlap_pages": 0}
            # These values remain a read-only migration bridge, never an editable
            # arbitrary API-options object in the new business recipe.
            if legacy.get("options"):resolved["legacy_options"] = copy.deepcopy(legacy["options"])
            if "render_dpi" in legacy:resolved["render_dpi"] = legacy["render_dpi"]
        else:
            dimensions = cap["supported_dimensions"]
            if not dimensions:raise ModelError("自定义向量模型尚未测得实际维度，请先测试连接。")
            if not explicit_dimension and settings["dimension"] not in dimensions:
                settings["dimension"] = cap["default_dimension"]
            if settings["dimension"] not in dimensions:raise ModelError("所选模型不支持当前向量维度。")
            budget = embedding_input_budget(snapshot, settings["max_input_tokens"])
            prefixes = embedding_prefixes(snapshot)
            settings["text_chunking"] = embedding_text_chunking(settings["text_chunking"], budget, prefixes["document_prefix"])
            resolved.update(dimension=settings["dimension"], text_chunking=copy.deepcopy(settings["text_chunking"]),
                            max_input_tokens=budget, max_batch=cap["max_batch"],
                            text_type="document", encoding_format="float", output_type="dense")
            for key, prefix in prefixes.items():
                if key in snapshot or key in legacy:
                    resolved[key] = prefix
        effective[role] = resolved
    return {"config": config, "services": snapshots, "service_revisions": revisions, "effective": effective}


def _legacy_defaults(conn):
    p = default_ingestion_config()
    row = conn.execute("PRAGMA database_list").fetchone()
    if not row or not row[2]:return p
    from ..config import load_config
    try:
        raw = load_config(Path(row[2]).parent)
        if isinstance(raw.get("ingestion"), dict):return validate_ingestion_config(raw["ingestion"])
        reference = raw.get("processing", {}).get("profile")
        if not reference:return p
        from .profiles import resolve_profile
        old = resolve_profile(reference)
    except (ModelError, OSError, ValueError, SystemExit, AttributeError):return p
    if old.get("vision"):
        p["parser"]["model_id"] = legacy_service_id(old["id"], "vision")
        source = old["vision"]
        if source.get("lang"):p["parser"]["language"] = source["lang"]
        for key in ("ocr_mode", "page_range", "enable_table", "enable_formula"):
            if key in source:p["parser"][key] = source[key]
            elif key in source.get("options", {}):p["parser"][key] = source["options"][key]
        if source.get("adapter") in {"file-vision", "cloud-file-vision"} and source.get("chunk_pages"):
            p["parser"]["request_chunking"] = {"mode": "custom", "pages_per_chunk": source["chunk_pages"]}
    if old.get("embedding"):
        p["embedding"].update(model_id=legacy_service_id(old["id"], "embedding"),
                              enabled=bool(old.get("vectorize")), dimension=old["embedding"].get("dim", 1024))
    return p


def load_library_defaults(conn: sqlite3.Connection) -> dict:
    try:
        row = conn.execute("SELECT config_json,index_space_id,index_config_json,accepted_job_id,updated_at FROM library_ingestion_defaults WHERE singleton=1").fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table: library_ingestion_defaults" not in str(exc):
            raise ModelError("读取本库业务配置失败，请检查资料库状态或升级版本。") from exc
        row = None
    if row is None:
        return {"config": _legacy_defaults(conn), "index_space_id": None,
                "index_config": None, "accepted_job_id": None, "updated_at": None}
    try:
        config = validate_ingestion_config(json.loads(row[0]))
        index_config = json.loads(row[2]) if row[2] else None
    except (ValueError, TypeError):raise ModelError("本库上次业务配置损坏，原记录保留。") from None
    return {"config": config, "index_space_id": row[1], "index_config": index_config,
            "accepted_job_id": row[3], "updated_at": row[4]}


def save_library_defaults(conn: sqlite3.Connection, config: dict, *, accepted_job_id=None,
                          index_space_id=None, index_config=None) -> dict:
    """No commit: caller publishes the accepted job and recipe in one transaction."""
    from .services import _now
    config = validate_ingestion_config(config)
    old = load_library_defaults(conn)
    if not config["embedding"]["enabled"] or index_space_id is None:
        index_space_id, index_config = old["index_space_id"], old["index_config"]
    elif index_config is None:
        index_config = {key: copy.deepcopy(config["embedding"][key])
                        for key in ("model_id", "dimension", "text_chunking", "max_input_tokens")}
    if (config["embedding"]["enabled"] and index_config and
            index_config.get("text_chunking", {}).get("mode") == "structured"):
        from ..vector_spaces import register_candidate
        register_candidate(conn, index_space_id, index_config)
        index_space_id, index_config = old["index_space_id"], old["index_config"]
    encoded_index = json.dumps(index_config, ensure_ascii=False, sort_keys=True) if index_config is not None else None
    conn.execute("""INSERT INTO library_ingestion_defaults
        (singleton,config_json,index_space_id,index_config_json,accepted_job_id,updated_at)
        VALUES(1,?,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET config_json=excluded.config_json,
        index_space_id=excluded.index_space_id,index_config_json=excluded.index_config_json,
        accepted_job_id=excluded.accepted_job_id,updated_at=excluded.updated_at""",
        (json.dumps(config, ensure_ascii=False, sort_keys=True), index_space_id, encoded_index, accepted_job_id, _now()))
    return load_library_defaults(conn)
