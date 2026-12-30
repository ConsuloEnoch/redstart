"""Compare archive catalogues by durable evidence and apply only unambiguous gaps."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import uuid

from . import catalogue_fields as fields, item_time, repo
from .catalogue_tables import LABELS, map_record, read_table
from .db import LIB_DB_NAME, connect
from .library_inspection import latest_schema, readonly_database, validate_schema
from .library_lock import library_lock
from .maintenance_gate import access, is_reparse


def _check_schema(conn):
    if validate_schema(conn) != latest_schema():
        raise ValueError("请先备份并升级资料库。")


def _signature(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf8")).hexdigest()


def _table(source, cancel):
    path = Path(source)
    if not path.is_file() or is_reparse(path):
        raise ValueError("请选择普通目录表文件。")
    before = path.stat()
    records, columns = read_table(path, cancel)
    after = path.stat()
    if (before.st_ino, before.st_mtime_ns, before.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size):
        raise ValueError("目录表在读取期间有改动，请重新选择。")
    return records, columns, _signature(records)


def describe(root, paths, cancel=None):
    if not 1 <= len(paths) <= 2:
        raise ValueError("一次选择一份或两份目录表。")
    if len({Path(p).resolve() for p in paths}) != len(paths):
        raise ValueError("请勿重复选择同一份目录表。")
    files = []
    for path in paths:
        records, columns, digest = _table(path, cancel)
        files.append({"name": Path(path).name, "columns": columns, "rows": len(records), "digest": digest})
    with readonly_database(Path(root)) as conn:
        _check_schema(conn)
        extra = {"custom:" + f["name"]: f["name"] for f in fields.definitions(conn) if f["active"]}
    return {"files": files, "labels": LABELS | extra}


def _target(record, by_id, by_uuid, by_digest, by_identifier):
    targets = []
    for key, index in (("doc_id", by_id), ("uuid", by_uuid), ("sha256", by_digest)):
        if key not in record:
            continue
        raw = record[key]
        if key == "doc_id":
            if not raw.isdecimal():
                raise ValueError("文献 ID 无效。")
            raw = int(raw)
        if key == "sha256":
            raw = raw.lower()
            if not re.fullmatch("[0-9a-f]{64}", raw):
                raise ValueError("原件摘要须为完整的 SHA-256。")
        if raw not in index:
            raise ValueError(LABELS[key] + "未匹配，未按题名或文件名回退。")
        targets.append(index[raw]["id"] if key == "doc_id" else index[raw])
    if len(set(targets)) > 1:
        raise ValueError("文献身份或原件摘要指向不同条目。")
    identifier = record.get("identifier")
    if targets:
        return "match", targets[0]
    if not identifier:
        raise ValueError("缺少文献 ID、UUID、原件摘要或档号。")
    hits = by_identifier.get(identifier, [])
    if hits and record.get("source_collection"):
        hits = [did for did in hits if not by_id[did].get("source_collection")
                or by_id[did]["source_collection"] == record["source_collection"]]
    if len(hits) > 1:
        raise ValueError("档号对应多件资料，请同时给出全宗、UUID 或原件摘要。")
    if hits:
        return "match", hits[0]
    return "new", (record.get("source_collection", ""), identifier)


def _existing(conn, targets):
    defs = {field["name"]: field for field in fields.definitions(conn)}
    ids = [key for kind, key in targets if kind == "match"]
    if not ids:
        return defs, {}, {}, {}
    custom = fields.document_values(conn, ids)
    times = item_time.get_item_times(conn, ids)
    tags = defaultdict(set)
    for did, name in conn.execute("""SELECT dt.document_id,t.name FROM document_tags dt
            JOIN tags t ON t.id=dt.tag_id WHERE dt.document_id IN (SELECT value FROM json_each(?))""",
                                  (json.dumps(ids),)):
        tags[did].add(name)
    return defs, custom, times, tags


def _field_value(field, value):
    if field["kind"] == "choice":
        options = [item for item in field["options"] if item["active"] and value in (item["id"], item["name"])]
        if len(options) != 1:
            raise ValueError("单选字段缺少可用的匹配项。")
        value = options[0]["id"]
    fields.prepare_values({field["id"]: value}, {field["id"]: field})
    return value


def _differences(record, original, custom, times, tags, defs):
    did = original.get("id")
    patch, conflicts = {}, []
    for key, value in record.items():
        if key in ("doc_id", "uuid", "sha256"):
            continue
        if key == "tags":
            added = sorted(set(value) - tags.get(did, set()))
            if added:
                patch[key] = added
            continue
        if key == "item_time":
            item_time.parse_item_time(value)
            old = times.get(did, {}).get("rawText", "")
        elif key.startswith("custom:"):
            field = defs.get(key[7:])
            if field is None and key not in LABELS:
                raise ValueError("自定义字段不存在，请先在著录字段中创建。")
            if field and not field["active"]:
                raise ValueError("字段已停用，请核对映射。")
            if field:
                _field_value(field, value)
            old = custom.get(did, {}).get(field["id"], {}).get("display", "") if field else ""
        else:
            if key not in fields.META_LABELS or len(value) > (500 if key == "title" else 2000):
                raise ValueError("题名或标准著录字段值无效。")
            old = original.get(key)
        if old and str(old).strip() != value:
            conflicts.append(f"{LABELS.get(key, key[7:])}：库内「{str(old)[:100]}」，表中「{value[:100]}」")
        elif not old:
            patch[key] = value
    if not did and not record.get("title"):
        raise ValueError("新建题录需填写题名和档号。")
    return patch, conflicts


def compare(conn, paths, mappings, *, expected_files=None, cancel=None):
    _check_schema(conn)
    if not 1 <= len(paths) <= 2 or len(mappings) != len(paths) or not all(isinstance(m, dict) for m in mappings):
        raise ValueError("目录表与字段映射数量不一致。")
    db_id = conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()[0]
    by_id, by_uuid, by_identifier = {}, {}, defaultdict(list)
    for row in conn.execute("SELECT id,uuid," + ",".join(fields.META_LABELS) + " FROM documents"):
        did = row["id"]
        by_id[did] = dict(row)
        by_uuid[row["uuid"]] = did
        if row["identifier"]:
            by_identifier[row["identifier"]].append(did)
    by_digest = dict(conn.execute("SELECT content_hash,document_id FROM files"))
    grouped, rows, digests = defaultdict(list), [], []
    for file_no, (path, mapping) in enumerate(zip(paths, mappings)):
        records, columns, digest = _table(path, cancel)
        if expected_files is not None and digest != expected_files[file_no]["digest"]:
            raise ValueError("目录表已变化，请重新选择。")
        if set(mapping) - columns.keys() or any(not isinstance(value, str) for value in mapping.values()):
            raise ValueError("字段映射与当前表头不一致。")
        digests.append(digest)
        for sheet, line, raw in records:
            ref = f"{file_no + 1} · {sheet} · {line}"
            try:
                record = map_record(raw, mapping)
                key = _target(record, by_id, by_uuid, by_digest, by_identifier)
                grouped[key].append((file_no, ref, record))
            except ValueError as exc:
                rows.append(dict(ref=ref, state="unmatched", reason=str(exc)))
    defs, custom, times, tags = _existing(conn, grouped)
    for (kind, target), matched in grouped.items():
        if cancel:
            cancel()
        record, conflicts = {}, []
        for _, _, data in matched:
            for key, value in data.items():
                if key in record and record[key] != value:
                    conflicts.append(f"{LABELS.get(key, key)}：两表为「{str(record[key])[:100]}」和「{str(value)[:100]}」")
                record[key] = value
        original = by_id[target] if kind == "match" else {}
        row = dict(ref=" / ".join(ref for _, ref, _ in matched[:2]), id=original.get("id"), uuid=original.get("uuid"),
                   title=record.get("title") or original.get("title", ""), identifier=record.get("identifier", ""))
        if len({file_no for file_no, _, _ in matched}) < len(matched):
            row.update(state="conflict", reason="同一表内重复指向此条目，未合并。")
        elif len(matched) != len(paths):
            row.update(state="unmatched", reason="另一份目录表没有相同身份的条目。")
        elif conflicts:
            row.update(state="conflict", reason="；".join(conflicts))
        else:
            try:
                patch, problems = _differences(record, original, custom, times, tags, defs)
                if problems:
                    row.update(state="conflict", reason="；".join(problems))
                elif not patch:
                    row.update(state="same", reason="无须修改")
                else:
                    state = "add" if not original else "fill"
                    row.update(state=state, patch=patch, reason="、".join(LABELS.get(k, k[7:]) for k in patch))
            except ValueError as exc:
                row.update(state="conflict", reason=str(exc))
        rows.append(row)
    return {"rows": rows, "counts": dict(Counter(row["state"] for row in rows)),
            "signature": _signature([db_id, digests, mappings, rows, defs])}


def apply(root, paths, mappings, signature, *, cancel=None, committing=None):
    root = Path(root)
    with access(root, exclusive=True, control=cancel), library_lock(root):
        with readonly_database(root) as source:
            _check_schema(source)
        with closing(connect(root / LIB_DB_NAME)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            plan = compare(conn, paths, mappings, cancel=cancel)
            if plan["signature"] != signature:
                raise ValueError("来源、字段或目标条目已变化，请重新预检。")
            defs = {field["name"]: field for field in fields.definitions(conn)}
            written = 0
            for row in plan["rows"]:
                if row["state"] not in ("add", "fill"):
                    continue
                if cancel:
                    cancel()
                patch = row["patch"]
                meta = {key: value for key, value in patch.items() if key in fields.META_LABELS}
                values = {}
                for key, value in patch.items():
                    if key.startswith("custom:"):
                        name = key[7:]
                        if name not in defs:
                            fields.save_definition(conn, {"name": name, "kind": "text"})
                            defs = {field["name"]: field for field in fields.definitions(conn)}
                        field = defs[name]
                        values[field["id"]] = _field_value(field, value)
                if row["state"] == "add":
                    did = fields.create_entry(conn, uuid.uuid4().hex, meta, values)["id"]
                else:
                    did = row["id"]
                    if meta:
                        repo.apply_meta(conn, did, meta, "catalogue", commit=False)
                    fields.set_values(conn, did, values, fields={field["id"]: field for field in defs.values()})
                if "item_time" in patch:
                    item_time.set_item_time(conn, did, patch["item_time"])
                for tag in patch.get("tags", []):
                    repo.add_tag(conn, did, tag)
                written += 1
            if cancel:
                cancel()
            if committing:
                committing()
    return {"written": written, "counts": plan["counts"]}
