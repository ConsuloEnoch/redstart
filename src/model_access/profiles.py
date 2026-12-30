"""Shared user model profiles: editable TOML is the authoritative source.

No model is loaded here. Imports of the processing validator/defaults/credential
store are deliberately lazy so this module can back the compatibility facade.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tomllib
import uuid

import tomlkit

from ..config import _atomic_toml, _clean_toml, _file_revision, _update_toml_document
from ..library_lock import library_lock
from ..runtime_paths import runtime_dir

SCHEMA_VERSION = 2
MAX_PROFILE_BYTES = 1024 * 1024
MAX_PROFILES = 64
_SOURCE_PATHS: dict[str, tuple[Path, str]] = {}
_PATH_FIELDS = {"python", "cache_dir", "model_dir", "det_model_dir", "rec_model_dir",
                "text_detection_model_dir", "text_recognition_model_dir"}
_PUBLIC_FIELDS = {"source_path", "file_revision", "revision", "remote", "role_remote",
                  "key_set", "available", "message", "profile_metadata", "paused", "role_paused",
                  "role_status_message", "status_message"}
_PADDLE_ALIASES = {"text_detection_model_name": "det_model_name",
                   "text_recognition_model_name": "rec_model_name",
                   "text_detection_model_dir": "det_model_dir",
                   "text_recognition_model_dir": "rec_model_dir",
                   "text_det_limit_side_len": "det_limit_side_len"}
_LEGACY_INERT_FIELDS = {
    # The v1 GUI populated one shared form shape for both roles. These fields
    # were accepted by v1 validation but never used by the other role's engine.
    "vision": {"dim", "max_tokens", "batch_size"},
    "embedding": {"lang", "det_model_dir", "rec_model_dir", "det_model_name",
                  "rec_model_name", "cpu_threads", "det_limit_side_len",
                  "chunk_pages", "chunk_mb", "render_dpi"},
}


def _derived_fields(settings: dict) -> set[str]:
    if settings.get("adapter") not in {"paddleocr", "ppocr"}:
        return set()
    derived = set()
    for key, value in (settings.get("options") or {}).items():
        target = _PADDLE_ALIASES.get(key, key)
        if target in settings and settings[target] == value:
            derived.add(target)
    return derived


def _error(message):
    from ..processing import ModelError
    return ModelError(message)


def models_dir() -> Path:
    return runtime_dir() / "models"


def _filename(reference: str) -> str:
    # Old profile IDs remain usable even if they are not safe Windows filenames.
    reserved = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                *(f"lpt{i}" for i in range(1, 10))}
    if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", reference or "")
            and reference.casefold() not in reserved):
        return reference + ".toml"
    return "profile-" + hashlib.sha256(reference.encode("utf-8")).hexdigest() + ".toml"


def profile_path(reference: str) -> Path:
    return models_dir() / _filename(reference)


def _absolute_paths(settings: dict, directory: Path):
    for key in _PATH_FIELDS:
        value = settings.get(key)
        if isinstance(value, str) and value:
            candidate = Path(value).expanduser()
            if not candidate.is_absolute():
                candidate = directory / candidate
            settings[key] = str(candidate.resolve())
    options = settings.get("options")
    if isinstance(options, dict):
        _absolute_paths(options, directory)


def normalize_profile(value: dict, *, config_dir=None) -> dict:
    """Map file [ocr] to internal vision and resolve paths beside the file."""
    from ..processing import validate_profile

    if not isinstance(value, dict):
        raise _error("模型配置必须是对象。")
    p = copy.deepcopy(value)
    for key in _PUBLIC_FIELDS:
        p.pop(key, None)
    version = p.get("schema_version", 1)
    if type(version) is not int or version not in (1, SCHEMA_VERSION):
        raise _error("模型配置 schema_version 不受支持；当前支持 1／2。")
    if "ocr" in p:
        if "vision" in p:
            raise _error("模型配置不能同时声明 ocr 和 vision。")
        p["vision"] = p.pop("ocr")
    if version == 1:
        for role, fields in _LEGACY_INERT_FIELDS.items():
            settings = p.get(role)
            if isinstance(settings, dict):
                for field in fields:
                    settings.pop(field, None)
        if isinstance(p.get("vision"), dict):
            # v1 executed OCR with profile.workers; its role concurrency was a
            # generic form value and was also overridden for file uploads.
            p["vision"]["concurrency"] = p.get("workers", 1)
    p["schema_version"] = SCHEMA_VERSION
    if config_dir is not None:
        directory = Path(config_dir).resolve()
        for section in ("runtime", "vision", "embedding"):
            if isinstance(p.get(section), dict):
                _absolute_paths(p[section], directory)
    return validate_profile(p)


def _storage_value(profile: dict) -> dict:
    """Write the versioned user vocabulary, without derived/public metadata."""
    value = _clean_toml(copy.deepcopy(profile))
    for key in _PUBLIC_FIELDS:
        value.pop(key, None)
    value["schema_version"] = SCHEMA_VERSION
    if "vision" in value:
        value["ocr"] = value.pop("vision")
    runtime = value.get("runtime") or {}
    for role in ("ocr", "embedding"):
        settings = value.get(role)
        if not isinstance(settings, dict):
            continue
        for key, shared in runtime.items():
            if key in settings and settings[key] == shared:
                settings.pop(key)
        for key in _derived_fields(settings):
            settings.pop(key)
    # Scalar metadata before tables keeps new files easy to edit.
    order = ("schema_version", "id", "name", "workers", "local_instances", "vectorize",
             "runtime", "ocr", "embedding")
    return {key: value[key] for key in order if key in value} | {
        key: item for key, item in value.items() if key not in order}


def _remember(profile: dict, path: Path, revision=None):
    # Metadata stays outside the runtime profile to avoid contaminating validation.
    _SOURCE_PATHS[_identity(profile)] = (path.resolve(), revision if revision is not None else _file_revision(path))


def _identity(profile: dict) -> str:
    clean = {key: item for key, item in profile.items() if key not in _PUBLIC_FIELDS}
    return hashlib.sha256(json.dumps(clean, sort_keys=True, ensure_ascii=False,
                                   default=str).encode("utf-8")).hexdigest()


def _read_toml(path: str | Path) -> tuple[dict, bytes]:
    file = Path(path).expanduser().resolve()
    try:
        if file.stat().st_size > MAX_PROFILE_BYTES:
            raise _error("模型配置只接受不超过 1 MiB 的 TOML 文件。")
        with file.open("rb") as stream:
            data = stream.read(MAX_PROFILE_BYTES + 1)
        if len(data) > MAX_PROFILE_BYTES:
            raise _error("模型配置只接受不超过 1 MiB 的 TOML 文件。")
        raw = tomllib.loads(data.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise _error(f"模型配置读不了或 TOML 语法错误：{file}") from exc
    return raw, data


def load_profile(path: str | Path) -> dict:
    file = Path(path).expanduser().resolve()
    raw, data = _read_toml(file)
    raw.setdefault("id", file.stem)
    p = normalize_profile(raw, config_dir=file.parent)
    _remember(p, file, hashlib.sha256(data).hexdigest())
    return p


def _merge_semantic_edits(raw: dict, before: dict, after: dict) -> dict:
    """Keep original literals/default omissions unless their effective value changed."""
    result = copy.deepcopy(raw)
    missing = object()
    for key in before.keys() | after.keys():
        old = before.get(key, missing)
        new = after.get(key, missing)
        if old == new:
            continue
        if new is missing:
            result.pop(key, None)
        elif isinstance(old, dict) and isinstance(new, dict):
            result[key] = _merge_semantic_edits(result.get(key, {}), old, new)
        else:
            result[key] = copy.deepcopy(new)
    return result


def _write_profile(path: Path, p: dict, *, expected_revision=None, source_document=None):
    values = _storage_value(p)
    revision = _file_revision(path)
    if expected_revision is not None and revision != expected_revision:
        raise _error("模型配置文件已被修改，请重新读取后保存。")
    try:
        if source_document is not None:
            document = source_document
            if "vision" in document:
                document["ocr"] = document.pop("vision")
        elif path.exists():
            document = tomlkit.parse(path.read_text("utf-8"))
            try:
                previous = normalize_profile(document.unwrap(), config_dir=path.parent)
            except (ValueError, TypeError):
                previous = None # A validated replacement can repair this registration.
            if previous is not None:
                values = _merge_semantic_edits(document.unwrap(), _storage_value(previous), values)
            for role, internal in (("ocr", "vision"), ("embedding", "embedding")):
                for key in _derived_fields(p.get(internal, {})):
                    values.get(role, {}).pop(key, None)
        else:
            document = tomlkit.parse(
                "# 水渠（Redstart）共用模型配置。CLI 和 GUI 均读取本文件。\n"
                "# 密钥请使用 key_env 或 key_ref；不要写明文 api_key。\n\n")
        _update_toml_document(document, values)
        def check(raw):
            if normalize_profile(raw, config_dir=path.parent) != p:
                raise _error("模型配置保存后的语义发生变化，已放弃保存。")
        _atomic_toml(path, document, values, expected_revision=revision, validator=check)
    except (ValueError, OSError) as exc:
        from ..processing import ModelError
        if isinstance(exc, ModelError):
            raise
        raise _error(f"模型配置保存失败：{exc}") from exc
    _remember(p, path)


def _ensure_migrated():
    """Migrate legacy JSON once, retaining IDs, credentials and the original file."""
    root = models_dir()
    marker = root / ".migration-v1-complete"
    if marker.exists():
        return
    with library_lock(root):
        if marker.exists():
            return
        legacy = runtime_dir() / "processing-profiles.v1.json"
        values = []
        errors = []
        if legacy.is_file():
            backup = legacy.with_name(legacy.name + ".bak")
            if not backup.exists():
                shutil.copy2(legacy, backup)
            try:
                values = json.loads(legacy.read_text("utf-8"))
            except (ValueError, UnicodeError, OSError):
                values = []
                errors.append({"id": "", "source_path": str(legacy),
                               "message": "旧模型配置文件损坏，原文件和备份已保留。"})
            if not isinstance(values, list) or len(values) > MAX_PROFILES:
                values = []
                errors.append({"id": "", "source_path": str(legacy),
                               "message": "旧模型配置列表格式／数量无效，原文件和备份已保留。"})
        prepared = []
        for value in values:
            reference = value.get("id", "") if isinstance(value, dict) else ""
            reference = reference if isinstance(reference, str) else ""
            try:
                prepared.append(normalize_profile(value, config_dir=runtime_dir()))
            except (ValueError, TypeError) as exc:
                errors.append({"id": reference, "source_path": str(legacy), "message": str(exc)})
        ids = [item["id"] for item in prepared]
        for p in prepared:
            if ids.count(p["id"]) > 1:
                errors.append({"id": p["id"], "source_path": str(legacy),
                               "message": "旧模型配置 ID 重复，原文件和备份已保留。"})
                continue
            path = profile_path(p["id"])
            if not path.exists():
                _write_profile(path, p)
        if errors:
            report = root / ".legacy-profile-errors.json"
            partial = report.with_name(report.name + "." + uuid.uuid4().hex + ".partial")
            try:
                partial.write_text(json.dumps(errors, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(partial, report)
            finally:
                partial.unlink(missing_ok=True)
        partial = marker.with_name(marker.name + "." + uuid.uuid4().hex + ".partial")
        try:
            partial.write_text("schema_version=2\n", encoding="utf-8")
            os.replace(partial, marker)
        finally:
            partial.unlink(missing_ok=True)


def _read_catalogue() -> tuple[list[dict], list[dict]]:
    _ensure_migrated()
    files = sorted(models_dir().glob("*.toml"), key=lambda path: path.name.casefold())
    if len(files) > MAX_PROFILES + 1:
        raise _error("最多保存 64 份用户模型配置。")
    result = []
    errors = []
    references = []
    locations = []
    for path in files:
        reference = path.stem
        try:
            raw, data = _read_toml(path)
            raw.setdefault("id", reference)
            if isinstance(raw.get("id"), str):
                reference = raw["id"]
            p = normalize_profile(raw, config_dir=path.resolve().parent)
            _remember(p, path, hashlib.sha256(data).hexdigest())
            result.append(p)
        except (ValueError, TypeError) as exc:
            errors.append({"id": reference, "source_path": str(path.resolve()), "message": str(exc)})
        references.append(reference)
        locations.append((reference, str(path.resolve())))
    duplicates = {reference for reference in references if references.count(reference) > 1}
    if duplicates:
        errors = [item for item in errors if item["id"] not in duplicates]
        for reference, source in locations:
            if reference in duplicates:
                errors.append({"id": reference, "source_path": source,
                               "message": "模型配置 ID 重复，请检查 models 目录。"})
        result = [p for p in result if p["id"] not in duplicates]
    report = models_dir() / ".legacy-profile-errors.json"
    if report.is_file():
        try:
            previous = json.loads(report.read_text("utf-8"))
            if isinstance(previous, list):
                live_ids = {p["id"] for p in result}
                errors.extend(item for item in previous if isinstance(item, dict)
                              and set(item) == {"id", "source_path", "message"}
                              and item["id"] not in live_ids)
        except (ValueError, UnicodeError, OSError):
            errors.append({"id": "", "source_path": str(report),
                           "message": "旧配置迁移诊断文件读不了，原文件已保留。"})
    return sorted(result, key=lambda p: (p["name"], p["id"])), errors


def profiles() -> list[dict]:
    """Valid registrations, including paused local profiles; never invent defaults."""
    return _read_catalogue()[0]


def profile_errors() -> list[dict]:
    """Safe diagnostics for invalid files; no configuration values or secrets."""
    return _read_catalogue()[1]


def resolve_profile(reference: str | None = None, *, library=None, config_file=None) -> dict:
    if config_file:
        return load_profile(config_file)
    if not reference and library:
        from ..config import load_config
        try:
            section = load_config(library).get("processing", {})
        except (SystemExit, OSError, ValueError) as exc:
            raise _error(f"库配置读取失败：{exc}") from None
        if not isinstance(section, dict):
            raise _error("库配置的 [processing] 必须是 TOML 表。")
        reference = section.get("profile")
    if not reference:
        raise _error("未选择云端模型，请先配置并选择需要的 OCR／向量化服务。")
    registered, errors = _read_catalogue()
    for p in registered:
        if p["id"] == reference:
            return p
    for item in errors:
        if item["id"] == reference:
            raise _error(f"所选模型配置不可用：{item['source_path']}；{item['message']}")
    raise _error("模型配置引用不存在；不会静默切换其他提供者。")


def _registered_target(reference: str, registered: list[dict], errors=()) -> Path:
    """Use the actual managed file, never a temporary external profile's origin."""
    root = models_dir().resolve()
    for item in registered:
        if item["id"] != reference:
            continue
        source = public_file_metadata(item)["source_path"]
        path = Path(source).resolve() if source else None
        if path is None or path.parent != root or path.suffix.lower() != ".toml":
            raise _error("已登记模型文件不位于 models 目录内，请检查配置文件来源。")
        return path
    damaged = [Path(item["source_path"]).resolve() for item in errors if item["id"] == reference
               and Path(item["source_path"]).resolve().parent == root
               and Path(item["source_path"]).suffix.lower() == ".toml"]
    if len(set(damaged)) > 1:
        raise _error("模型配置 ID 重复，请先修复重复引用后保存。")
    if damaged:
        return damaged[0]
    return profile_path(reference)


def _credential_actions(keys, clear_keys) -> tuple[dict, set[str]]:
    if keys is not None and not isinstance(keys, dict):
        raise _error("密钥参数必须按角色填写。")
    if clear_keys is not None and not isinstance(clear_keys, (list, tuple, set)):
        raise _error("清除密钥参数必须是角色列表。")
    entered = {}
    cleared = set()
    for role, key in (keys or {}).items():
        internal = "vision" if role == "ocr" else role
        if internal not in {"vision", "embedding"} or not isinstance(key, str) or len(key) > 16000:
            raise _error("密钥角色／参数无效。")
        if internal in entered and entered[internal] != key:
            raise _error("同一角色密钥重复填写。")
        entered[internal] = key
    for role in clear_keys or ():
        internal = "vision" if role == "ocr" else role
        if internal not in {"vision", "embedding"}:
            raise _error("清除密钥的角色无效。")
        cleared.add(internal)
    if any(entered.get(role) for role in cleared):
        raise _error("同一角色不能同时清除密钥和填写新密钥。")
    return entered, cleared


def save_profile(value: dict, keys: dict | None = None, *, expected_revision=None,
                 clear_keys=None) -> dict:
    entered, cleared = _credential_actions(keys, clear_keys)
    _ensure_migrated()
    p = normalize_profile(value, config_dir=models_dir())
    with library_lock(models_dir()):
        registered, errors = _read_catalogue()
        existing = {item["id"] for item in registered}
        if p["id"] not in existing and len(existing - {"builtin-local"}) >= MAX_PROFILES:
            raise _error("最多保存 64 份用户模型配置。")
        path = _registered_target(p["id"], registered, errors)
        if expected_revision is not None and _file_revision(path) != expected_revision:
            raise _error("模型配置文件已被修改，请重新读取后保存。")
        previous = next((item for item in registered if item["id"] == p["id"]), {})
        for role in ("vision", "embedding"):
            if role not in p:
                continue
            if role in cleared:
                p[role].pop("key_ref", None)
                p[role].pop("key_env", None)
            elif not entered.get(role) and not (p[role].get("key_ref") or p[role].get("key_env")):
                for credential in ("key_ref", "key_env"):
                    if previous.get(role, {}).get(credential):
                        p[role][credential] = previous[role][credential]
        for role, key in entered.items():
            if role not in p and not key:
                continue
            if role not in p:
                raise _error("密钥角色无效。")
            if key:
                from ..processing import store_secret
                p[role]["key_ref"] = store_secret(key)
                p[role].pop("key_env", None)
        _write_profile(path, p, expected_revision=expected_revision)
    return p


def import_profile(path: str | Path, *, expected_revision=None) -> dict:
    """Register a TOML file while retaining its comments and supported structure."""
    file = Path(path).expanduser().resolve()
    p = load_profile(file)
    source_revision = public_file_metadata(p)["file_revision"]
    _ensure_migrated()
    with library_lock(models_dir()):
        registered, errors = _read_catalogue()
        existing = {item["id"] for item in registered}
        if p["id"] not in existing and len(existing - {"builtin-local"}) >= MAX_PROFILES:
            raise _error("最多保存 64 份用户模型配置。")
        target = _registered_target(p["id"], registered, errors)
        if target.resolve() == file:
            return p
        document = tomlkit.parse(file.read_text("utf-8"))
        if _file_revision(file) != source_revision:
            raise _error("导入源模型配置已被修改，请重新读取后导入。")
        _write_profile(target, p, expected_revision=expected_revision, source_document=document)
    return p


def public_file_metadata(profile: dict) -> dict:
    origin = _SOURCE_PATHS.get(_identity(profile))
    if origin is None:
        candidate = profile_path(profile.get("id", ""))
        source = candidate if candidate.is_file() else None
        revision = _file_revision(source) if source else ""
    else:
        source, revision = origin
    return {"source_path": str(source) if source else "",
            "file_revision": revision,
            "schema_version": profile.get("schema_version", SCHEMA_VERSION)}


def profile_metadata(reference: str | None = None, *, config_file=None) -> dict:
    return public_file_metadata(resolve_profile(reference, config_file=config_file))


def snapshot_profile(profile: dict) -> dict:
    """Detach a task's normalized configuration from later file edits."""
    return copy.deepcopy(normalize_profile(profile))
