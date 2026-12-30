"""Exact publication dates and numeric issue numbers in typed catalogue fields."""
from __future__ import annotations

import csv
import hashlib
import json
import re
from contextlib import closing
from datetime import date
from pathlib import Path

from . import catalogue_fields, reader
from .db import LIB_DB_NAME, connect
from .library_inspection import latest_schema, readonly_database, validate_schema
from .library_lock import library_lock
from .maintenance_gate import access
from .service_errors import ServiceError


_KINDS = {"pub_date": "date", "issue_no": "number"}
_SERIALS = ("原编总号", "原編總號")
# Catalogue date keys count Gregorian days across both eras. Python ordinals
# use the same calendar but begin with 0001-01-01 as day 1.
_DAY_OFFSET = catalogue_fields.date_value("0001-01-01")[1] - date.min.toordinal()
_ORIGINAL = re.compile(r"原[编編][总總][号號]\s*[:：]?\s*(?:第\s*)?"
                       r"(\d{1,15})(?!\d)(?!\s*[-–—~至、/]\s*\d)")
_TOTAL = re.compile(r"[总總]\s*第\s*(\d{1,15})\s*[号號期]")
_ISSUE = re.compile(r"第\s*(\d{1,15})\s*期")


def parse_pub_date(value: str) -> str:
    """Accept only full Gregorian YYYY-MM-DD, including a real month and day."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise ValueError("出版日期须为有效公历日期 YYYY-MM-DD。")


def _number(value):
    if value and re.fullmatch(r"\d{1,15}", value):
        return int(value) or None
    return None


def _title_issue(title):
    for patterns in ((_ORIGINAL, _TOTAL), (_ISSUE,)):
        matches = {_number(match) for pattern in patterns for match in pattern.findall(title)}
        if matches:
            return matches.pop() if len(matches) == 1 else None
    return None


def _fields(conn):
    return {r["name"].lower(): dict(r) for r in conn.execute(
        "SELECT id,name,kind,active,revision FROM catalogue_fields ORDER BY id")}


def _rows(conn, fields, ids):
    # Select only the four relevant values. No page bodies or unrelated custom
    # values are needed, even when ordering an entire catalogue.
    cols = ["d.id", "d.uuid", "d.title", "d.doc_type", "d.pub_year", "d.date_display"]
    joins, params = [], []
    for i, name in enumerate((*_KINDS, *_SERIALS)):
        field = fields.get(name)
        kinds = {_KINDS[name]} if name in _KINDS else {"number", "text"}
        if field and field["active"] and field["kind"] in kinds:
            joins.append(f"LEFT JOIN catalogue_values v{i} ON v{i}.document_id=d.id AND v{i}.field_id=?")
            params.append(field["id"])
            cols.append(f'v{i}.value AS "{name}"')
            if name == "pub_date":
                cols.extend([f"v{i}.date_start", f"v{i}.date_end"])
        else:
            cols.append(f'NULL AS "{name}"')
    where = ""
    if ids is not None:
        where = "WHERE d.id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(list(ids)))
    return conn.execute(f"SELECT {','.join(cols)} FROM documents d {' '.join(joins)} {where}", params)


def _values(row):
    result = {}
    if row["pub_date"] is not None:
        start = row["date_start"]
        if start is not None and start == row["date_end"] and 1 <= start - _DAY_OFFSET <= date.max.toordinal():
            result.update(pub_date=date.fromordinal(start - _DAY_OFFSET).isoformat(), pub_date_source="pub_date")
    elif row["doc_type"] not in ("档案", "檔案") and len(row["date_display"] or "") == 10:
        try:
            result.update(pub_date=parse_pub_date(row["date_display"]), pub_date_source="date_display")
        except ValueError:
            pass
    source = "issue_no"
    number = _number(row[source])
    if row[source] is None:
        sources = [s for s in _SERIALS if row[s] is not None]
        if sources:
            source = sources[0]
            candidates = {_number(row[s].strip()) for s in sources}
            number = candidates.pop() if len(candidates) == 1 else None
        else:
            source = "title"
            number = _title_issue(row["title"])
    if number:
        result.update(issue_no=number, issue_source=source)
    return result


def publication_values(conn, ids=None, *, check_cancel=lambda: None):
    """Return only known values and their sources. Never extrapolate dates."""
    result = {}
    for i, row in enumerate(_rows(conn, _fields(conn), ids)):
        if i % 128 == 0:
            check_cancel()
        values = _values(row)
        if values:
            result[row["id"]] = values
    return result


def _manifest(path):
    records = {}
    allowed = {"doc_id", "uuid", *_KINDS, "expected_pub_date", "expected_issue_no"}
    with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        header = rows.fieldnames or []
        if (len(set(header)) != len(header) or set(header) - allowed or
                "doc_id" not in header or not set(header).intersection(_KINDS)):
            raise ValueError("清单须有 doc_id 和 pub_date 或 issue_no，不能有未知或重复的列。")
        for row in rows:
            if None in row or None in row.values():
                raise ValueError(f"第 {rows.line_num} 行列数不符。")
            values = {k: v.strip() for k, v in row.items() if v.strip()}
            raw_id = values.pop("doc_id", "")
            if not re.fullmatch(r"[0-9]{1,19}", raw_id) or not 1 <= int(raw_id) < 2**63:
                raise ValueError(f"第 {rows.line_num} 行须指定有效 doc_id。")
            did = int(raw_id)
            if did in records:
                raise ValueError(f"清单重复指定文献 #{did}。")
            if not set(values).intersection(_KINDS):
                raise ValueError(f"文献 #{did} 缺少出版日期和期号。")
            for name in _KINDS:
                if f"expected_{name}" in values and name not in values:
                    raise ValueError(f"文献 #{did} 缺少待校订的 {name}。")
            if "pub_date" in values:
                try:
                    parse_pub_date(values["pub_date"])
                except ValueError as exc:
                    raise ValueError(f"文献 #{did} 的{exc}") from exc
            if "issue_no" in values:
                number = _number(values["issue_no"])
                if not number:
                    raise ValueError(f"文献 #{did} 的期号须为 1–15 位正整数。")
                values["issue_no"] = str(number)
            records[did] = values
    if not records:
        raise ValueError("清单没有数据行。")
    return records


def _plan(conn, records, expect_plan):
    fields = _fields(conn)
    needed = [key for key in _KINDS if any(key in rec for rec in records.values())]
    new = [name for name in needed if name not in fields]
    if len(fields) + len(new) > 64:
        raise ValueError("自定义字段将超过每库 64 个的上限。")
    for name in needed:
        if name in fields and (not fields[name]["active"] or fields[name]["kind"] != _KINDS[name]):
            raise ValueError(f"{name} 已停用或类型不是 {_KINDS[name]}，请先核对自定义字段。")
    docs = {row["id"]: row for row in _rows(conn, fields, records)}
    signature = hashlib.sha256()
    signature.update(json.dumps(["publication-dates-v1", reader.library_uuid(conn), fields],
                                sort_keys=True).encode())
    changes, sample = {}, []
    for did, rec in records.items():
        row = docs.get(did)
        if row is None or ("uuid" in rec and rec["uuid"] != row["uuid"]):
            raise ValueError(f"文献 #{did} 不存在或 UUID 不符。")
        signature.update(json.dumps([tuple(row), rec], sort_keys=True).encode())
        patch = {}
        for name in needed:
            if name not in rec:
                continue
            previous, expected = row[name], rec.get(f"expected_{name}")
            if expected is not None and expected != previous:
                raise ValueError(f"文献 #{did} 的 {name} 与指定的原值不符。")
            if previous == rec[name]:
                continue
            if previous is not None and expected is None:
                raise ValueError(f"文献 #{did} 已有 {name}，请核对并在 expected_{name} 列填写原值。")
            patch[name] = rec[name]
        if patch:
            changes[did] = patch
            if len(sample) < 20:
                sample.append({"doc_id": did, "uuid": row["uuid"], "title": row["title"], "pub_year": row["pub_year"],
                               "before": {k: row[k] for k in patch}, "after": patch})
    digest = signature.hexdigest()
    if expect_plan is not None:
        if digest != expect_plan:
            raise ServiceError("preview_stale", "报刊清单或目标已变化，请重新预检。", exit_code=2)
        for name in new:
            catalogue_fields.save_definition(conn, {"name": name, "kind": _KINDS[name]})
        fields = _fields(conn)
        by_id = {field["id"]: field for field in fields.values()}
        for did, patch in changes.items():
            values = {fields[name]["id"]: value for name, value in patch.items()}
            catalogue_fields.set_values(conn, did, values, fields=by_id)
    return {"dry_run": expect_plan is None, "plan_hash": digest, "total_records": len(records),
            "new_fields": new, "changes": len(changes), "changed_sample": sample,
            "committed": len(changes) if expect_plan is not None else 0}


def import_publication_dates(library, manifest, *, expect_plan=None):
    """Preview a CSV by default. Revalidate the full mapping before one atomic commit."""
    root = Path(library).resolve()
    try:
        records = _manifest(manifest)
    except (csv.Error, UnicodeError) as exc:
        raise ValueError("请提供有效的 UTF-8 CSV 报刊清单。") from exc
    with access(root, exclusive=expect_plan is not None):
        with readonly_database(root) as source:
            if validate_schema(source) != latest_schema():
                raise ValueError("请先备份并升级资料库。")
            if expect_plan is None:
                return _plan(source, records, None)
        with library_lock(root), closing(connect(root / LIB_DB_NAME)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            return _plan(conn, records, expect_plan)
