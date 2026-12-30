"""High-throughput bulk text corpus ingestion, preflight, and batch metadata.

Designed for large digitized historical corpora (thousands to tens of thousands
of text/Markdown/DOCX items inside a directory or ZIP archive) while upholding
every Schema-17 invariant:
- Content-addressed raw originals stored unmodified in ``storage/derived/``
- Adopted ``document_versions``, immutable UUIDs, ``page_source_links``,
  ``page_labels``, ``page_parse_results``, ``edition_revisions`` / ``edition_chunks``
- Normalized & segmented FTS5 indexing via ``textnorm.prepare_for_index``
- Validated ``document_times`` (``item_time``), typed ``catalogue_values``, and tags
- Idempotent SHA-256 deduplication and resumable batched transactions
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
import contextlib
import csv
from fnmatch import fnmatch
import hashlib
import io
from itertools import islice
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import time
import tomllib
from typing import Any, Callable
import uuid
import zipfile
import zlib

from . import catalogue_fields, edition_history, item_time, repo
from .db import LIB_DB_NAME, connect, ensure_performance_indexes, run_migrations
from .ingest import DOCX_EXTS, SUPPORTED, TEXT_EXTS, decode_text, read_docx_text, split_text_pages_with_markers
from .library_inspection import latest_schema, library_file, readonly_database, validate_schema
from .library_lock import library_lock
from .maintenance_gate import access, is_reparse

BULK_TEXT_EXTS = TEXT_EXTS | DOCX_EXTS
_META_ALLOWED = set(repo.META_FIELDS_ALL)


def _is_temp_or_lock(name: str) -> bool:
    return name.startswith(("~$", "._")) or name.lower().endswith(".lock")


def _matches_globs(rel_posix: str, include_glob: str | None, exclude_glob: str | None) -> bool:
    basename = PurePosixPath(rel_posix).name
    if include_glob:
        pats = [p.strip() for p in include_glob.split(",") if p.strip()]
        if pats and not any(fnmatch(rel_posix, p) or fnmatch(basename, p) for p in pats):
            return False
    if exclude_glob:
        pats = [p.strip() for p in exclude_glob.split(",") if p.strip()]
        if any(fnmatch(rel_posix, p) or fnmatch(basename, p) for p in pats):
            return False
    return True


def _safe_zip_rel(raw_name: str) -> str | None:
    norm = raw_name.replace("\\", "/")
    if norm.startswith("/") or norm.endswith("/"):
        return None
    parts = PurePosixPath(norm).parts
    if not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
        return None
    return "/".join(parts)


def preflight_source(
    source: str | Path,
    *,
    split_mode: str = "by_file",
    include_glob: str | None = None,
    exclude_glob: str | None = None,
    supported_exts: set[str] | None = None,
    sample_limit: int = 20,
) -> dict[str, Any]:
    """Scan a file, directory, or ZIP archive without mutating any library."""
    if split_mode not in {"by_file", "by_subfolder", "single_doc"}:
        raise ValueError("split_mode 必须为 by_file、by_subfolder 或 single_doc。")
    target = Path(source).resolve()
    allowed = supported_exts if supported_exts is not None else SUPPORTED
    files: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    invalid_text = 0

    def add_file(rel, ext, size, load):
        nonlocal invalid_text
        if ext in TEXT_EXTS:
            try:
                _text_bytes(load(), ext)
            except (ValueError, OSError) as exc:
                invalid_text += 1
                excluded.append({"path": rel, "reason": str(exc)})
                return
        files.append({"path": rel, "name": PurePosixPath(rel).name, "ext": ext, "bytes": size})

    if target.is_file() and target.suffix.lower() == ".zip":
        kind = "zip"
        with zipfile.ZipFile(target) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = _safe_zip_rel(info.filename)
                if rel is None:
                    excluded.append({"path": info.filename, "reason": "不安全的归档路径"})
                    continue
                name = PurePosixPath(rel).name
                ext = PurePosixPath(rel).suffix.lower()
                if _is_temp_or_lock(name):
                    excluded.append({"path": rel, "reason": "临时文件或锁文件"})
                elif not _matches_globs(rel, include_glob, exclude_glob):
                    excluded.append({"path": rel, "reason": "未匹配文件过滤规则"})
                elif ext not in allowed:
                    excluded.append({"path": rel, "reason": f"不支持的格式 ({ext or '无扩展名'})"})
                else:
                    add_file(rel, ext, info.file_size, lambda: zf.read(info))
        files.sort(key=lambda item: item["path"])
    elif target.is_dir():
        kind = "directory"
        for base, dirs, names in os.walk(target, followlinks=False):
            parent = Path(base)
            kept_dirs = []
            for d in sorted(dirs):
                dp = parent / d
                if dp.is_symlink() or is_reparse(dp):
                    excluded.append({"path": dp.relative_to(target).as_posix(), "reason": "不跟随链接或重解析点"})
                else:
                    kept_dirs.append(d)
            dirs[:] = kept_dirs
            for name in sorted(names):
                fp = parent / name
                rel = fp.relative_to(target).as_posix()
                if fp.is_symlink() or is_reparse(fp):
                    excluded.append({"path": rel, "reason": "不跟随链接或重解析点"})
                    continue
                ext = fp.suffix.lower()
                if _is_temp_or_lock(name):
                    excluded.append({"path": rel, "reason": "临时文件或锁文件"})
                elif not _matches_globs(rel, include_glob, exclude_glob):
                    excluded.append({"path": rel, "reason": "未匹配文件过滤规则"})
                elif ext not in allowed:
                    excluded.append({"path": rel, "reason": f"不支持的格式 ({ext or '无扩展名'})"})
                else:
                    try:
                        size = fp.stat().st_size
                    except OSError as exc:
                        excluded.append({"path": rel, "reason": f"无法读取：{exc}"})
                        continue
                    add_file(rel, ext, size, fp.read_bytes)
    elif target.is_file():
        kind = "file"
        ext = target.suffix.lower()
        if ext not in allowed:
            excluded.append({"path": target.name, "reason": f"不支持的格式 ({ext or '无扩展名'})"})
        else:
            add_file(target.name, ext, target.stat().st_size, target.read_bytes)
    else:
        raise FileNotFoundError(f"来源路径不存在：{target}")

    # Group into logical units per split_mode
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in files:
        parts = PurePosixPath(item["path"]).parts
        if split_mode == "single_doc":
            key = target.stem if kind == "zip" else target.name
        elif split_mode == "by_subfolder" and len(parts) > 1:
            key = parts[0]
        else:
            key = item["path"]
        groups.setdefault(key, []).append(item)

    units_sample = [
        {
            "key": k,
            "title": PurePosixPath(k).stem if split_mode == "by_file" else k,
            "files": len(v),
            "bytes": sum(f["bytes"] for f in v),
        }
        for k, v in list(groups.items())[:sample_limit]
    ]
    return {
        "source": str(target),
        "sourceKind": kind,
        "splitMode": split_mode,
        "totalFiles": len(files),
        "totalBytes": sum(f["bytes"] for f in files),
        "unitsCount": len(groups),
        "excludedCount": len(excluded),
        "invalidTextCount": invalid_text,
        "extensions": dict(Counter(f["ext"] for f in files)),
        "unitsSample": units_sample,
        "excludedSample": excluded[:sample_limit],
    }


def load_recipe(path: str | Path) -> dict[str, Any]:
    """Load a declarative TOML or JSON bulk ingestion recipe."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"导入配方文件不存在：{p}")
    raw = p.read_text(encoding="utf-8-sig")
    if p.suffix.lower() == ".toml":
        data = tomllib.loads(raw)
    else:
        data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("导入配方顶层必须为对象/TOML 表。")
    # Validate regexes eagerly
    if data.get("page_marker_regex"):
        re.compile(data["page_marker_regex"], re.MULTILINE)
    for idx, rule in enumerate(data.get("rules") or []):
        if not isinstance(rule, dict) or not rule.get("regex"):
            raise ValueError(f"配方规则 #{idx + 1} 缺少 regex。")
        re.compile(rule["regex"])
    for idx, rule in enumerate(data.get("enrich") or []):
        if not isinstance(rule, dict):
            raise ValueError(f"配方补充规则 #{idx + 1} 必须为对象。")
        if rule.get("regex"):
            re.compile(rule["regex"])
    return data


def load_manifest(path: str | Path) -> dict[str, dict[str, Any]]:
    """Load a JSONL or CSV metadata manifest keyed by relative path / filename."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"元数据清单文件不存在：{p}")
    entries: dict[str, dict[str, Any]] = {}
    if p.suffix.lower() == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            for lineno, row in enumerate(csv.DictReader(fh), 2):
                key = (row.get("path") or row.get("filename") or "").strip().replace("\\", "/")
                if not key:
                    raise ValueError(f"清单第 {lineno} 行缺少 path 或 filename。")
                if key in entries:
                    raise ValueError(f"清单第 {lineno} 行重复指定来源：{key}")
                rec: dict[str, Any] = {}
                custom: dict[str, str] = {}
                for k, v in row.items():
                    if k is None or v is None:
                        continue
                    v = v.strip()
                    if not v:
                        continue
                    if k in ("path", "filename"):
                        continue
                    if k == "tags":
                        rec["tags"] = [t.strip() for t in re.split(r"[,;，；]", v) if t.strip()]
                    elif k == "item_time":
                        rec["item_time"] = v
                    elif k.startswith("custom:"):
                        custom[k[7:].strip()] = v
                    elif k in _META_ALLOWED:
                        rec[k] = v
                if custom:
                    rec["custom_fields"] = custom
                entries[key] = rec
    else:
        with p.open("r", encoding="utf-8-sig") as fh:
            for lineno, line in enumerate(fh, 1):
                s = line.strip()
                if not s:
                    continue
                obj = json.loads(s)
                if not isinstance(obj, dict):
                    raise ValueError(f"清单第 {lineno} 行必须为 JSON 对象。")
                key = str(obj.get("path") or obj.get("filename") or "").strip().replace("\\", "/")
                if not key:
                    raise ValueError(f"清单第 {lineno} 行缺少 path 或 filename。")
                if key in entries:
                    raise ValueError(f"清单第 {lineno} 行重复指定来源：{key}")
                entries[key] = obj
    return entries


def _safe_format(template: str, ctx: dict[str, Any]) -> str:
    try:
        return template.format_map(ctx).strip()
    except (KeyError, ValueError, IndexError) as exc:
        raise ValueError(f"元数据模板渲染失败 {template!r}: {exc}") from exc


def _resolve_metadata(
    rel_posix: str,
    preamble: str,
    recipe: dict[str, Any] | None,
    manifest_override: dict[str, Any] | None,
) -> tuple[dict[str, Any], str | None]:
    """Evaluate defaults + regex rules + enrich rules + manifest override.

    Returns ``(resolved_record, matched_rule_name)``.
    """
    pp = PurePosixPath(rel_posix)
    filename = pp.name
    stem = pp.stem
    parent = pp.parent.as_posix() if str(pp.parent) != "." else ""

    meta: dict[str, str] = {}
    tags: list[str] = []
    custom: dict[str, str] = {}
    item_time_raw: str | None = None
    matched_rule: str | None = None

    if recipe:
        defaults = recipe.get("defaults") or {}
        for k, v in defaults.items():
            if k == "tags" and isinstance(v, list):
                tags.extend(str(t).strip() for t in v if str(t).strip())
            elif k == "item_time" and v:
                item_time_raw = str(v).strip()
            elif k == "custom_fields" and isinstance(v, dict):
                for ck, cv in v.items():
                    if cv is not None and str(cv).strip():
                        custom[str(ck)] = str(cv).strip()
            elif k in _META_ALLOWED and v is not None and str(v).strip():
                meta[k] = str(v).strip()

        base_ctx: dict[str, Any] = {
            "filename": filename,
            "stem": stem,
            "path": rel_posix,
            "parent": parent,
        }
        extracted_vars: dict[str, Any] = dict(base_ctx)

        for rule in recipe.get("rules") or []:
            target_kind = rule.get("target", "filename")
            hay = filename if target_kind == "filename" else (preamble if target_kind == "preamble" else rel_posix)
            m = re.search(rule["regex"], hay)
            if not m:
                continue
            matched_rule = str(rule.get("name") or rule["regex"])
            ctx = dict(base_ctx)
            for gk, gv in m.groupdict().items():
                if gv is not None:
                    ctx[gk] = gv
                    if gv.isdigit():
                        ctx[f"{gk}_int"] = int(gv)
            extracted_vars.update(ctx)
            for k in _META_ALLOWED:
                if k in rule and rule[k] is not None:
                    val = _safe_format(str(rule[k]), ctx)
                    if val:
                        meta[k] = val
            if "item_time" in rule and rule["item_time"] is not None:
                val = _safe_format(str(rule["item_time"]), ctx)
                if val:
                    item_time_raw = val
            if isinstance(rule.get("tags"), list):
                for t in rule["tags"]:
                    rendered = _safe_format(str(t), ctx)
                    if rendered:
                        tags.append(rendered)
            if isinstance(rule.get("custom_fields"), dict):
                for ck, cv in rule["custom_fields"].items():
                    if cv is not None:
                        rendered = _safe_format(str(cv), ctx)
                        if rendered:
                            custom[str(ck)] = rendered
            if not rule.get("continue", False):
                break

        # Enrich rules operate on resolved meta/vars (e.g. era tags by pub_year range)
        for erule in recipe.get("enrich") or []:
            field_name = erule.get("field", "pub_year")
            raw_val = meta.get(field_name) or extracted_vars.get(field_name)
            if raw_val is None or str(raw_val).strip() == "":
                continue
            ok = True
            if "min" in erule or "max" in erule:
                m_num = re.search(r"-?\d+", str(raw_val))
                if not m_num:
                    ok = False
                else:
                    num = int(m_num.group(0))
                    if "min" in erule and num < int(erule["min"]):
                        ok = False
                    if "max" in erule and num > int(erule["max"]):
                        ok = False
            if ok and erule.get("regex"):
                if not re.search(erule["regex"], str(raw_val)):
                    ok = False
            if ok and "equals" in erule:
                if str(raw_val).strip() != str(erule["equals"]).strip():
                    ok = False
            if not ok:
                continue
            for t in erule.get("add_tags") or []:
                rendered = _safe_format(str(t), extracted_vars)
                if rendered:
                    tags.append(rendered)
            for k in _META_ALLOWED:
                if k in erule and erule[k] is not None:
                    val = _safe_format(str(erule[k]), extracted_vars)
                    if val:
                        meta[k] = val
            if isinstance(erule.get("custom_fields"), dict):
                for ck, cv in erule["custom_fields"].items():
                    if cv is not None:
                        rendered = _safe_format(str(cv), extracted_vars)
                        if rendered:
                            custom[str(ck)] = rendered

    if manifest_override:
        for k in _META_ALLOWED:
            if k in manifest_override and manifest_override[k] is not None:
                val = str(manifest_override[k]).strip()
                if val:
                    meta[k] = val
        if manifest_override.get("item_time"):
            item_time_raw = str(manifest_override["item_time"]).strip()
        if isinstance(manifest_override.get("tags"), list):
            tags.extend(str(t).strip() for t in manifest_override["tags"] if str(t).strip())
        if isinstance(manifest_override.get("custom_fields"), dict):
            for ck, cv in manifest_override["custom_fields"].items():
                if cv is not None and str(cv).strip():
                    custom[str(ck)] = str(cv).strip()

    if not meta.get("title"):
        meta["title"] = stem

    return {
        "meta": meta,
        "item_time": item_time_raw,
        "tags": list(dict.fromkeys(tags)),
        "custom_fields": custom,
    }, matched_rule


def _check_schema(conn):
    schema = validate_schema(conn, allow_pending=False)
    if schema != latest_schema():
        raise ValueError(f"资料库结构版本为 {schema}，请先备份并升级到结构 {latest_schema()}。")


def _text_bytes(raw, ext):
    if ext in DOCX_EXTS:
        return read_docx_text(io.BytesIO(raw))
    return decode_text(raw)


def _parse_source(rel, ext, raw, recipe, override, marker, label, drop):
    text = _text_bytes(raw, ext)
    if ext.lower() in (".md", ".markdown"):
        from .catalogue_tables import markdown_metadata
        header, text = markdown_metadata(text)
        if header:
            override = header | (override or {})
    if marker:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    match = re.search(marker, text, re.MULTILINE) if marker else None
    preamble = text[:match.start()].strip() if match else ""
    resolved, rule = _resolve_metadata(rel, preamble, recipe, override)
    if resolved["item_time"]:
        item_time.parse_item_time(resolved["item_time"])
    pages = split_text_pages_with_markers(
        text, page_marker_regex=marker, page_label_template=label, drop_preamble=drop
    )
    return resolved, rule, pages


_WORKER_PREWARMED = False


def _worker_prepare_item(task: tuple) -> dict[str, Any]:
    """Worker entrypoint (top-level picklable): split, normalize, segment, compress."""
    global _WORKER_PREWARMED
    if not _WORKER_PREWARMED:
        _WORKER_PREWARMED = True
        import logging
        import jieba
        jieba.setLogLevel(logging.WARNING)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            from .textnorm import prepare_for_index
            prepare_for_index("prewarm")
    from .textnorm import prepare_for_index

    (
        rel_posix,
        digest,
        ext,
        raw_bytes,
        recipe,
        manifest_override,
        page_marker_regex,
        page_label_template,
        drop_preamble,
    ) = task

    try:
        resolved, matched_rule, split_pages = _parse_source(
            rel_posix, ext, raw_bytes, recipe, manifest_override, page_marker_regex,
            page_label_template, drop_preamble,
        )

        prepared_pages = []
        for page_no, (page_text, page_label) in enumerate(split_pages, 1):
            norm, seg = prepare_for_index(page_text)
            text_sha256 = hashlib.sha256(page_text.encode("utf-8")).hexdigest()
            chunks = []
            start_char = 0
            total_hash = hashlib.sha256()
            for ordinal, data in enumerate(edition_history.content_chunks(page_text)):
                total_hash.update(data)
                key = hashlib.sha256(data).hexdigest()
                chars = len(data.decode("utf-8"))
                comp = zlib.compress(data, 6)
                use_comp = len(comp) < len(data)
                chunks.append((ordinal, key, comp if use_comp else data, len(data), chars, int(use_comp), start_char))
                start_char += chars
            prepared_pages.append(
                (
                    page_no,
                    page_label,
                    page_text,
                    norm,
                    seg,
                    text_sha256,
                    total_hash.hexdigest(),
                    chunks,
                )
            )
        return {
            "ok": True,
            "rel_path": rel_posix,
            "digest": digest,
            "ext": ext,
            "resolved": resolved,
            "matched_rule": matched_rule,
            "pages": prepared_pages,
        }
    except Exception as exc:
        return {
            "ok": False,
            "rel_path": rel_posix,
            "digest": digest,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _ensure_custom_fields(conn: sqlite3.Connection, specs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Ensure declared custom fields exist (idempotent by name); return lookup by name and id."""
    existing_by_name = {f["name"]: f for f in catalogue_fields.definitions(conn)}
    for spec in specs:
        name = str(spec["name"]).strip()
        kind = str(spec["kind"]).strip()
        options_spec = spec.get("options") or []
        if name in existing_by_name:
            field = existing_by_name[name]
            if field["kind"] != kind:
                raise ValueError(f"已有自定义字段「{name}」类型为 {field['kind']}，与配方要求的 {kind} 冲突。")
            if kind == "choice" and options_spec:
                existing_opt_names = {o["name"].casefold() for o in field["options"]}
                new_opts = [
                    {"id": o["id"], "name": o["name"], "active": o["active"]}
                    for o in field["options"]
                ]
                added = False
                for opt in options_spec:
                    opt_name = opt["name"] if isinstance(opt, dict) else str(opt)
                    if opt_name.strip().casefold() not in existing_opt_names:
                        new_opts.append({"name": opt_name.strip(), "active": True})
                        existing_opt_names.add(opt_name.strip().casefold())
                        added = True
                if added:
                    catalogue_fields.save_definition(
                        conn,
                        {
                            "id": field["id"],
                            "revision": field["revision"],
                            "name": field["name"],
                            "kind": field["kind"],
                            "active": field["active"],
                            "options": new_opts,
                        },
                    )
        else:
            payload: dict[str, Any] = {"name": name, "kind": kind, "active": True}
            if kind == "choice":
                payload["options"] = [
                    {"name": (o["name"] if isinstance(o, dict) else str(o)).strip(), "active": True}
                    for o in options_spec
                ]
            catalogue_fields.save_definition(conn, payload)
    all_defs = catalogue_fields.definitions(conn)
    lookup: dict[str, dict[str, Any]] = {}
    for f in all_defs:
        lookup[f["id"]] = f
        lookup[f["name"]] = f
    return lookup


def _preview_fields(conn, specs):
    """Run the real field-definition rules on an isolated copy of only two small tables."""
    with contextlib.closing(sqlite3.connect(":memory:")) as preview:
        preview.row_factory = sqlite3.Row
        run_migrations(preview)
        for table in ("catalogue_fields", "catalogue_options"):
            names = [r[1] for r in preview.execute(f"PRAGMA table_info({table})")]
            cols = ",".join(names)
            preview.executemany(
                f"INSERT INTO {table}({cols}) VALUES({','.join('?' for _ in names)})",
                conn.execute(f"SELECT {cols} FROM {table} ORDER BY rowid"),
            )
        return _ensure_custom_fields(preview, specs)


def _resolve_custom_values(
    raw_custom: dict[str, str],
    field_lookup: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """Translate field names and choice option labels into canonical field_id -> value/option_id."""
    resolved: dict[str, str] = {}
    for key, val in raw_custom.items():
        if val is None or not str(val).strip():
            continue
        field = field_lookup.get(key)
        if field is None:
            raise ValueError(f"自定义字段未定义：{key}")
        sval = str(val).strip()
        if field["kind"] == "choice":
            opt = next(
                (o for o in field["options"] if o["active"] and (o["id"] == sval or o["name"] == sval)),
                None,
            )
            if opt is None:
                raise ValueError(f"自定义字段「{field['name']}」缺少选项：{sval}")
            resolved[field["id"]] = opt["id"]
        else:
            resolved[field["id"]] = sval
    return resolved


class _SourceDigests:
    """Do not treat a missing or altered stored original as a successful resume."""

    def __init__(self, conn, root):
        self.root = root
        self.stored = dict(conn.execute("SELECT content_hash,file_path FROM files"))
        self.seen = set()
        self.dirs = set()

    def duplicate(self, digest):
        if digest in self.seen:
            return True
        path = self.stored.get(digest)
        if path is not None:
            from .originals import verify_file
            verify_file(library_file(self.root, path, verified_dirs=self.dirs), digest)
        self.seen.add(digest)
        return path is not None


def _stage_bytes(root: Path, digest: str, ext: str, raw_bytes: bytes) -> tuple[str, bool]:
    # Persist exactly the snapshot the worker parsed, even if the input changed.
    from .originals import store_copy

    rel = f"storage/derived/{digest[:2]}/{digest}{ext}"
    return rel, store_copy(root, rel, digest, raw_bytes)


def _write_prepared_doc(
    conn: sqlite3.Connection,
    root: Path,
    item: dict[str, Any],
    raw_bytes: bytes,
    field_lookup: dict[str, dict[str, Any]],
    created_files: list[Path],
) -> tuple[int, int]:
    """Insert one fully-prepared text document into Schema-17 tables inside caller's transaction."""
    digest = item["digest"]
    ext = item["ext"]
    resolved = item["resolved"]
    meta = resolved["meta"]
    pages = item["pages"]

    rel_path, is_new = _stage_bytes(root, digest, ext, raw_bytes)
    if is_new:
        created_files.append(root / rel_path)

    doc_uuid = uuid.uuid4().hex
    cols = [
        "title", "doc_type", "author", "publisher", "pub_place", "pub_year", "isbn",
        "source_archive", "source_collection", "identifier", "date_display",
        "page_count", "ocr_status", "meta_source", "entry_origin", "uuid",
    ]
    vals = [
        meta["title"],
        meta.get("doc_type"),
        meta.get("author"),
        meta.get("publisher"),
        meta.get("pub_place"),
        meta.get("pub_year"),
        meta.get("isbn"),
        meta.get("source_archive"),
        meta.get("source_collection"),
        meta.get("identifier"),
        meta.get("date_display"),
        len(pages),
        "done",
        "bulk-import",
        "import",
        doc_uuid,
    ]
    doc_id = int(
        conn.execute(
            f"INSERT INTO documents({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
            vals,
        ).lastrowid
    )
    fid = int(
        conn.execute(
            "INSERT INTO files(document_id, role, file_path, file_ext, content_hash) VALUES(?, 'ocr_md', ?, ?, ?)",
            (doc_id, rel_path, ext, digest),
        ).lastrowid
    )
    version_id = int(
        conn.execute(
            """INSERT INTO document_versions(document_id, version_uuid, kind, name, source_file_id, engine, is_adopted)
               VALUES(?, ?, 'imported_text', '导入正文', ?, 'text-import', 1)""",
            (doc_id, uuid.uuid4().hex, fid),
        ).lastrowid
    )

    for (
        page_no,
        page_label,
        page_text,
        norm,
        seg,
        text_sha256,
        content_hash,
        chunks,
    ) in pages:
        page_uuid = uuid.uuid4().hex
        rev_id = uuid.uuid4().hex
        page_id = int(
            conn.execute(
                """INSERT INTO pages(
                       document_id, source_file_id, page_no, ocr_text, ocr_text_norm,
                       ocr_text_seg, ocr_engine, ocr_conf, ocr_status, review_status,
                       uuid, version_id, head_revision_id
                   ) VALUES(?, ?, ?, ?, ?, ?, 'text-import', 1.0, 'done', 'pending', ?, ?, ?)""",
                (doc_id, fid, page_no, page_text, norm, seg, page_uuid, version_id, rev_id),
            ).lastrowid
        )
        conn.execute(
            """INSERT INTO page_source_links(page_id, file_id, source_page_no, role, basis, confirmed, source_hash)
               VALUES(?, ?, ?, 'body', 'page-plan', 1, ?)""",
            (page_id, fid, page_no, digest),
        )
        if page_label:
            conn.execute(
                """INSERT INTO page_labels(
                       document_id, scan_page_no, book_page_label, source, confidence,
                       version_id, page_id, scope_key
                   ) VALUES(?, ?, ?, 'textmarker', 'confirmed', ?, ?, 0)""",
                (doc_id, page_no, page_label, version_id, page_id),
            )
        conn.execute(
            """INSERT INTO edition_revisions(id, version_id, page_uuid, parent_id, content_hash, char_count)
               VALUES(?, ?, ?, NULL, ?, ?)""",
            (rev_id, version_id, page_uuid, content_hash, len(page_text)),
        )
        for ordinal, c_hash, c_data, byte_count, char_count, compressed, start_char in chunks:
            conn.execute(
                "INSERT OR IGNORE INTO edition_chunks(hash, data, byte_count, char_count, compressed) VALUES(?,?,?,?,?)",
                (c_hash, c_data, byte_count, char_count, compressed),
            )
            conn.execute(
                "INSERT INTO edition_parts(revision_id, ordinal, hash, start_char) VALUES(?,?,?,?)",
                (rev_id, ordinal, c_hash, start_char),
            )
        parse_payload = json.dumps(
            {
                "text": page_text,
                "conf": 1.0,
                "blocks": [],
                "engine": "text-import",
                "metadata": {},
                "page_size": None,
                "source": {"file_id": fid, "page_no": page_no, "document_page_no": page_no},
            },
            ensure_ascii=False,
            allow_nan=False,
        )
        conn.execute(
            """INSERT INTO page_parse_results(page_id, schema_version, result_json, source_text_sha256, stale)
               VALUES(?, 1, ?, ?, 0)""",
            (page_id, parse_payload, text_sha256),
        )

    if resolved["item_time"]:
        item_time.set_item_time(conn, doc_id, resolved["item_time"])
    if resolved["custom_fields"]:
        mapped = _resolve_custom_values(resolved["custom_fields"], field_lookup)
        if mapped:
            catalogue_fields.set_values(conn, doc_id, mapped, fields=field_lookup)
    for tag in resolved["tags"]:
        repo.add_tag(conn, doc_id, tag)

    return doc_id, len(pages)


def _iter_source_entries(
    source: Path,
    include_glob: str | None,
    exclude_glob: str | None,
):
    """Yield ``(rel_posix, ext, raw_bytes)`` for all matching text files."""
    if source.is_file() and source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as zf:
            infos = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = _safe_zip_rel(info.filename)
                if rel is None:
                    continue
                name = PurePosixPath(rel).name
                ext = PurePosixPath(rel).suffix.lower()
                if _is_temp_or_lock(name) or ext not in BULK_TEXT_EXTS:
                    continue
                if not _matches_globs(rel, include_glob, exclude_glob):
                    continue
                infos.append((rel, ext, info))
            infos.sort(key=lambda x: x[0])
            for rel, ext, info in infos:
                yield rel, ext, zf.read(info)
    elif source.is_dir():
        paths: list[tuple[str, str, Path]] = []
        for base, dirs, names in os.walk(source, followlinks=False):
            parent = Path(base)
            dirs[:] = [d for d in sorted(dirs) if not (parent / d).is_symlink() and not is_reparse(parent / d)]
            for name in sorted(names):
                fp = parent / name
                if fp.is_symlink() or is_reparse(fp) or _is_temp_or_lock(name):
                    continue
                ext = fp.suffix.lower()
                if ext not in BULK_TEXT_EXTS:
                    continue
                rel = fp.relative_to(source).as_posix()
                if not _matches_globs(rel, include_glob, exclude_glob):
                    continue
                paths.append((rel, ext, fp))
        paths.sort(key=lambda x: x[0])
        for rel, ext, fp in paths:
            yield rel, ext, fp.read_bytes()
    elif source.is_file():
        ext = source.suffix.lower()
        if ext not in BULK_TEXT_EXTS:
            raise ValueError(f"批量文本导入仅支持 .txt/.md/.docx，收到：{ext}")
        yield source.name, ext, source.read_bytes()
    else:
        raise FileNotFoundError(f"来源路径不存在：{source}")


def bulk_ingest(
    library: str | Path,
    source: str | Path,
    *,
    recipe_path: str | Path | None = None,
    recipe_dict: dict[str, Any] | None = None,
    manifest_path: str | Path | None = None,
    include_glob: str | None = None,
    exclude_glob: str | None = None,
    page_marker_regex: str | None = None,
    page_label_template: str | None = None,
    drop_preamble: bool | None = None,
    workers: int | None = None,
    batch_docs: int = 50,
    limit: int | None = None,
    dry_run: bool = False,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    preview_text: Callable[[list[str]], None] | None = None,
    committed_sources: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Ingest a large text corpus (ZIP or directory) into a Schema-17 library."""
    root = Path(library).resolve()
    src = Path(source).resolve()
    if not (root / LIB_DB_NAME).is_file():
        raise FileNotFoundError(f"未找到资料库，请先运行 sk init \"{root}\"。")
    if batch_docs < 1:
        raise ValueError("batch_docs 须为正整数。")
    if limit is not None and limit < 1:
        raise ValueError("limit 须为正整数。")

    recipe = dict(recipe_dict) if recipe_dict is not None else (load_recipe(recipe_path) if recipe_path else {})
    manifest = load_manifest(manifest_path) if manifest_path else {}

    eff_include = include_glob if include_glob is not None else recipe.get("include_glob")
    eff_exclude = exclude_glob if exclude_glob is not None else recipe.get("exclude_glob")
    eff_marker = page_marker_regex if page_marker_regex is not None else recipe.get("page_marker_regex")
    eff_label_tmpl = page_label_template if page_label_template is not None else recipe.get("page_label_template")
    eff_drop_pre = drop_preamble if drop_preamble is not None else bool(recipe.get("drop_preamble", False))
    if eff_marker:
        re.compile(eff_marker, re.MULTILINE)

    t0 = time.monotonic()

    from .capacity import import_plan, pending_imports, require_space
    if dry_run:
        with readonly_database(root) as conn:
            _check_schema(conn)
            digests = _SourceDigests(conn, root)
            queued_bytes = pending_imports(conn)
            virtual_fields = _preview_fields(conn, recipe.get("custom_fields") or [])

        unmatched_count = error_count = 0
        rule_counts: Counter[str] = Counter()
        unmatched: list[str] = []
        errors: list[dict[str, str]] = []
        samples: list[dict[str, Any]] = []
        total_scanned = 0
        new_files = 0
        dup_files = 0
        est_pages = 0
        total_bytes = 0
        new_bytes = 0

        for rel, ext, raw_bytes in islice(_iter_source_entries(src, eff_include, eff_exclude), limit):
            total_scanned += 1
            total_bytes += len(raw_bytes)
            digest = hashlib.sha256(raw_bytes).hexdigest()
            override = manifest.get(rel) or manifest.get(PurePosixPath(rel).name)
            try:
                duplicate = digests.duplicate(digest)
                if duplicate:
                    dup_files += 1
                else:
                    new_files += 1
                    new_bytes += len(raw_bytes)
                resolved, matched_rule, pages = _parse_source(
                    rel, ext, raw_bytes, recipe, override, eff_marker, eff_label_tmpl, eff_drop_pre
                )
                if recipe.get("rules"):
                    if matched_rule:
                        rule_counts[matched_rule] += 1
                    else:
                        unmatched_count += 1
                        if len(unmatched) < 20:
                            unmatched.append(rel)
                if duplicate:
                    continue
                mapped = _resolve_custom_values(resolved["custom_fields"], virtual_fields)
                catalogue_fields.prepare_values(mapped, virtual_fields)
                n_pages = len(pages)
                if preview_text is not None:
                    preview_text([text for text, _ in pages])
                est_pages += n_pages
                if len(samples) < 10:
                    samples.append({
                        "path": rel,
                        "pages": n_pages,
                        "rule": matched_rule,
                        **resolved,
                    })
            except Exception as exc:
                error_count += 1
                if len(errors) < 50:
                    errors.append({"path": rel, "error": str(exc)})

        return {
            "dry_run": True,
            "source": str(src),
            "library": str(root),
            "total_scanned": total_scanned,
            "new_files": new_files,
            "duplicate_files": dup_files,
            "estimated_pages": est_pages,
            "space": import_plan(root, originals=new_bytes, text_bytes=new_bytes,
                                 pages=est_pages, reserved=queued_bytes),
            "queued_original_bytes": queued_bytes,
            "total_bytes": total_bytes,
            "rule_counts": dict(rule_counts),
            "unmatched_count": unmatched_count,
            "validation_error_count": error_count,
            "unmatched_sample": unmatched[:20],
            "validation_errors": errors,
            "samples": samples,
            "elapsed_seconds": round(time.monotonic() - t0, 2),
        }

    cpu_count = os.cpu_count() or 1
    eff_workers = workers if workers is not None else min(max(1, cpu_count), 10)
    if eff_workers < 1:
        raise ValueError("workers 须为正整数。")

    docs_inserted = 0
    pages_inserted = 0
    skipped_dup = 0
    failed_items: list[dict[str, str]] = []
    rule_counts = Counter()

    with access(root, exclusive=True), library_lock(root, timeout=60):
        with readonly_database(root) as source_db:
            _check_schema(source_db)
        conn = connect(root / LIB_DB_NAME)
        try:
            _check_schema(conn)

            # Tune SQLite for safe high-throughput WAL bulk load
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA cache_size = -131072")
            conn.execute("PRAGMA temp_store = MEMORY")
            queued_bytes = pending_imports(conn)
            ensure_performance_indexes(conn)

            with conn:
                field_lookup = _ensure_custom_fields(conn, recipe.get("custom_fields") or [])
                job_params = {
                    "source": "bulk-cli",
                    "source_path_name": src.name,
                    "workers": eff_workers,
                    "batch_docs": batch_docs,
                    "has_recipe": bool(recipe),
                    "has_manifest": bool(manifest),
                    "page_marker_regex": eff_marker,
                }
                job_id = int(
                    conn.execute(
                        "INSERT INTO jobs(kind, status, engine, params, started_at) VALUES('ingest', 'running', 'bulk-text-import', ?, datetime('now','localtime'))",
                        (json.dumps(job_params, ensure_ascii=False),),
                    ).lastrowid
                )

            digests = _SourceDigests(conn, root)

            pending_batch: list[tuple[dict[str, Any], bytes]] = []

            def flush_batch() -> None:
                nonlocal docs_inserted, pages_inserted
                if not pending_batch:
                    return
                created_files: list[Path] = []
                batch_pages = 0
                batch_rules = Counter()
                source_batch = {}
                try:
                    incoming = sum(len(raw) for _, raw in pending_batch)
                    require_space(import_plan(root, originals=incoming, text_bytes=incoming,
                                              pages=sum(len(res["pages"]) for res, _ in pending_batch),
                                              reserved=queued_bytes))
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        for res, rbytes in pending_batch:
                            document_id, n_pages = _write_prepared_doc(
                                conn, root, res, rbytes, field_lookup, created_files
                            )
                            if committed_sources is not None:
                                source_batch[document_id] = res["digest"]
                            batch_pages += n_pages
                            if res.get("matched_rule"):
                                batch_rules[res["matched_rule"]] += 1
                        conn.execute("UPDATE jobs SET done_items=?,skipped_items=?,failed_items=? WHERE id=?",
                                     (docs_inserted + len(pending_batch), skipped_dup, len(failed_items), job_id))
                except BaseException as exc:
                    for failed, *_ in pending_batch:
                        failed_items.append({"path": failed["rel_path"], "error": f"整批回滚：{exc}"})
                    for fp in created_files:
                        try:
                            fp.unlink(missing_ok=True)
                        except OSError:
                            pass
                    raise
                else:
                    if committed_sources is not None:
                        committed_sources.update(source_batch)
                    docs_inserted += len(pending_batch)
                    pages_inserted += batch_pages
                    rule_counts.update(batch_rules)
                finally:
                    pending_batch.clear()

                if progress_cb:
                    progress_cb({
                        "docs_inserted": docs_inserted,
                        "pages_inserted": pages_inserted,
                        "skipped_dup": skipped_dup,
                        "failed": len(failed_items),
                        "elapsed_seconds": round(time.monotonic() - t0, 1),
                    })

            def handle_result(res: dict[str, Any], rbytes: bytes) -> None:
                if not res.get("ok"):
                    failed_items.append({"path": res["rel_path"], "error": res.get("error", "未知错误")})
                    return
                pending_batch.append((res, rbytes))
                if len(pending_batch) >= batch_docs:
                    flush_batch()

            total_seen = 0

            def tasks():
                nonlocal total_seen, skipped_dup
                entries = _iter_source_entries(src, eff_include, eff_exclude)
                for rel, ext, raw in islice(entries, limit):
                    total_seen += 1
                    digest = hashlib.sha256(raw).hexdigest()
                    try:
                        duplicate = digests.duplicate(digest)
                    except (ValueError, OSError) as exc:
                        failed_items.append({"path": rel, "error": str(exc)})
                        continue
                    if duplicate:
                        skipped_dup += 1
                        continue
                    override = manifest.get(rel) or manifest.get(PurePosixPath(rel).name)
                    yield (rel, digest, ext, raw, recipe, override, eff_marker, eff_label_tmpl, eff_drop_pre)

            try:
                if eff_workers == 1:
                    for task in tasks():
                        handle_result(_worker_prepare_item(task), task[3])
                else:
                    in_flight = {}

                    def drain_ready():
                        done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                        for future in done:
                            handle_result(future.result(), in_flight.pop(future))

                    with ProcessPoolExecutor(max_workers=eff_workers) as pool:
                        for task in tasks():
                            in_flight[pool.submit(_worker_prepare_item, task)] = task[3]
                            if len(in_flight) >= eff_workers * 6:
                                drain_ready()
                        while in_flight:
                            drain_ready()
                flush_batch()

                final_status = ("partial" if docs_inserted or skipped_dup else "failed") if failed_items else "done"
                note = f"批量入库 {docs_inserted} 篇 / {pages_inserted} 页，跳过重复 {skipped_dup}，失败 {len(failed_items)}"
                with conn:
                    conn.execute(
                        """UPDATE jobs SET status=?, total_items=?, done_items=?, skipped_items=?, failed_items=?,
                           finished_at=datetime('now','localtime'), note=? WHERE id=?""",
                        (final_status, total_seen, docs_inserted, skipped_dup, len(failed_items), note, job_id),
                    )
                    repo.log(conn, "ingest", job_id=job_id, engine="bulk-text-import", detail=note)
                conn.execute("PRAGMA optimize")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except BaseException as exc:
                # Never commit pending writes on cancellation or during exception unwinding.
                status = "cancelled" if isinstance(exc, KeyboardInterrupt) else "partial" if docs_inserted else "failed"
                outstanding = max(0, total_seen - docs_inserted - skipped_dup - len(failed_items))
                note = (f"中断/异常 ({type(exc).__name__})：已提交 {docs_inserted} 篇 / {pages_inserted} 页，"
                        f"失败或回滚 {len(failed_items)}，未完成 {outstanding}，重跑自动续传")
                if failed_items:
                    note += "。示例：" + "、".join(item["path"] for item in failed_items[-3:])[:400]
                try:
                    with conn:
                        conn.execute(
                            """UPDATE jobs SET status=?, total_items=?, done_items=?, skipped_items=?, failed_items=?,
                               finished_at=datetime('now','localtime'), note=? WHERE id=?""",
                            (status, total_seen, docs_inserted, skipped_dup, len(failed_items), note, job_id),
                        )
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    elapsed = round(time.monotonic() - t0, 2)
    return {
        "job_id": job_id,
        "status": final_status,
        "source": str(src),
        "library": str(root),
        "total_seen": total_seen,
        "docs_inserted": docs_inserted,
        "pages_inserted": pages_inserted,
        "skipped_dup": skipped_dup,
        "failed_count": len(failed_items),
        "failed_sample": failed_items[:50],
        "rule_counts": dict(rule_counts),
        "elapsed_seconds": elapsed,
    }


def bulk_update_metadata(
    library: str | Path,
    manifest_path: str | Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Batch-update metadata, item_time, custom fields, and tags from a JSONL or CSV manifest.

    Each record matches a document by ``doc_id`` (int), ``uuid``, ``identifier``, or exact ``title``.
    """
    root = Path(library).resolve()
    p = Path(manifest_path).resolve()
    if not (root / LIB_DB_NAME).is_file():
        raise FileNotFoundError(f"未找到资料库：{root}")
    if not p.is_file():
        raise FileNotFoundError(f"元数据清单文件不存在：{p}")

    records: list[dict[str, Any]] = []
    if p.suffix.lower() == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                rec: dict[str, Any] = {}
                custom: dict[str, str] = {}
                for k, v in row.items():
                    if k is None or v is None:
                        continue
                    v = v.strip()
                    if not v:
                        continue
                    if k == "doc_id":
                        rec["doc_id"] = v
                    elif k in {"uuid", "match_identifier", "match_title"}:
                        rec[k] = v
                    elif k == "tags":
                        rec["tags"] = [t.strip() for t in re.split(r"[,;，；]", v) if t.strip()]
                    elif k == "item_time":
                        rec["item_time"] = v
                    elif k.startswith("custom:"):
                        custom[k[7:].strip()] = v
                    elif k in _META_ALLOWED:
                        rec[k] = v
                if custom:
                    rec["custom_fields"] = custom
                if rec:
                    records.append(rec)
    else:
        with p.open("r", encoding="utf-8-sig") as fh:
            for line in fh:
                s = line.strip()
                if s:
                    records.append(json.loads(s))

    updated = 0
    not_found: list[str] = []
    errors: list[dict[str, str]] = []

    with contextlib.ExitStack() as stack:
        if dry_run:
            conn = stack.enter_context(readonly_database(root))
        else:
            stack.enter_context(access(root, exclusive=True))
            stack.enter_context(library_lock(root, timeout=60))
            # Reject incompatible schemas before changing a database's journal mode.
            with readonly_database(root) as source:
                _check_schema(source)
            conn = stack.enter_context(contextlib.closing(connect(root / LIB_DB_NAME)))
            stack.enter_context(conn)
            conn.execute("BEGIN IMMEDIATE")
        _check_schema(conn)

        fields = {key: f for f in catalogue_fields.definitions(conn) for key in (f["id"], f["name"])}
        by_uuid, by_ident, by_title, valid = {}, {}, {}, set()
        for did, uid, ident, title in conn.execute("SELECT id,uuid,identifier,title FROM documents"):
            valid.add(did)
            if uid:
                by_uuid[uid] = did
            if ident:
                by_ident.setdefault(ident, []).append(did)
            by_title.setdefault(title, []).append(did)

        def unique(index, key, label):
            hits = index.get(str(key).strip(), [])
            if len(hits) > 1:
                raise ValueError(f"{label}匹配多篇文献，请用 doc_id 或 uuid 指定。")
            return hits[0] if hits else None

        def resolve(rec):
            if not isinstance(rec, dict):
                raise ValueError("每行须为对象。")
            targets = []
            if "doc_id" in rec:
                if type(rec["doc_id"]) not in (int, str) or not str(rec["doc_id"]).isdigit():
                    raise ValueError("doc_id 无效。")
                did = int(rec["doc_id"])
                targets.append(did if did in valid else None)
            if "uuid" in rec:
                targets.append(by_uuid.get(str(rec["uuid"]).strip()))
            if "match_identifier" in rec:
                targets.append(unique(by_ident, rec["match_identifier"], "档号"))
            if "match_title" in rec:
                targets.append(unique(by_title, rec["match_title"], "题名"))
            if targets:
                if len(set(targets)) > 1:
                    raise ValueError("匹配身份冲突，未更新文献。")
                return targets[0]
            if rec.get("identifier"):
                return unique(by_ident, rec["identifier"], "档号")
            if rec.get("title"):
                return unique(by_title, rec["title"], "题名")
            raise ValueError("缺少文献匹配身份。")

        # Resolve the complete manifest against the same pre-update snapshot.
        rows = []
        for idx, rec in enumerate(records, 1):
            try:
                did = resolve(rec)
            except (TypeError, ValueError) as exc:
                errors.append({"row": str(idx), "error": str(exc)})
                continue
            if did is None:
                not_found.append(str(next((rec[k] for k in ("doc_id", "uuid", "match_identifier",
                    "match_title", "identifier", "title") if k in rec), f"row#{idx}")))
            else:
                rows.append((idx, did, rec))
        occurrences = Counter(did for _, did, _ in rows)

        for idx, did, rec in rows:
            try:
                if occurrences[did] != 1:
                    raise ValueError("清单重复指定同一文献，请合并后再提交。")
                patch = {k: rec[k] for k in _META_ALLOWED if k in rec and rec[k] is not None}
                if any(type(v) not in (int, float, str) or "\0" in str(v) or len(str(v)) > 2000
                       for v in patch.values()):
                    raise ValueError("著录字段格式无效。")
                if "title" in patch and not 1 <= len(str(patch["title"]).strip()) <= 500:
                    raise ValueError("题名应为 1–500 字符。")
                raw_time = rec.get("item_time")
                if raw_time is not None:
                    raw_time = str(raw_time).strip()
                    if raw_time:
                        item_time.parse_item_time(raw_time)
                custom = rec.get("custom_fields", {})
                tags = rec.get("tags", [])
                if not isinstance(custom, dict) or not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
                    raise ValueError("自定义字段应为对象，标签应为文字列表。")
                mapped = _resolve_custom_values(custom, fields)
                catalogue_fields.prepare_values(mapped, fields)
                if not dry_run:
                    conn.execute("SAVEPOINT bulk_row")
                    try:
                        if patch:
                            repo.apply_meta(conn, did, patch, "bulk-meta", commit=False)
                        if "item_time" in rec:
                            item_time.set_item_time(conn, did, raw_time)
                        if mapped:
                            catalogue_fields.set_values(conn, did, mapped, fields=fields)
                        for tag in tags:
                            if tag.strip():
                                repo.add_tag(conn, did, tag.strip())
                    except BaseException:
                        conn.execute("ROLLBACK TO bulk_row")
                        raise
                    finally:
                        conn.execute("RELEASE bulk_row")
                updated += 1
            except (ValueError, TypeError, sqlite3.IntegrityError, OverflowError) as exc:
                errors.append({"row": str(idx), "doc_id": str(did), "error": str(exc)})

    return {
        "dry_run": dry_run,
        "total_records": len(records),
        "updated": updated,
        "not_found_count": len(not_found),
        "not_found_sample": not_found[:20],
        "error_count": len(errors),
        "errors": errors[:50],
    }
