"""Navigate archive levels and explicit source links without duplicating document rows."""
from __future__ import annotations

import hashlib
import json

from . import catalogue_fields, reader, repo
from .library_inspection import library_file


LEVELS = ("全宗", "目录", "案卷")
BASIS = ("原抄", "摘录", "补录")
PAGE = 30


def _offset(args):
    offset = args.get("offset", 0)
    if type(offset) is not int or not 0 <= offset <= 2**53 - 1:
        raise ValueError("档案分页无效。")
    return offset


def _levels(conn):
    definitions = {f["name"]: f for f in catalogue_fields.definitions(conn)}
    return {key: definitions[key] for key in LEVELS[1:] if key in definitions}


def _select(levels):
    ids = [levels.get(key, {}).get("id", "") for key in LEVELS[1:]]
    return """SELECT d.id,d.uuid,d.title,coalesce(d.identifier,'') identifier,
            coalesce(d.source_collection,'') fonds,coalesce(c.value,'') series,coalesce(v.value,'') volume
            FROM documents d
            LEFT JOIN catalogue_values c ON c.document_id=d.id AND c.field_id=?
            LEFT JOIN catalogue_values v ON v.document_id=d.id AND v.field_id=?""", ids


def browse(conn, args):
    trail, keyword = args.get("trail", []), args.get("keyword", "")
    offset = _offset(args)
    if (not isinstance(trail, list) or len(trail) > 3 or not isinstance(keyword, str)
            or len(keyword) > 500 or any(not isinstance(x, str) or len(x) > 8192 for x in trail)):
        raise ValueError("档案层级或检索词无效。")
    keys = ("fonds", "series", "volume")
    select, params = _select(_levels(conn))
    where = ["1=1"] if keyword.strip() and not trail else ["(fonds<>'' OR series<>'' OR volume<>'' OR identifier<>'')"]
    for key, term in zip(keys, trail):
        where.append(f"{key}=?")
        params.append(term)
    if keyword.strip():
        where.append("(instr(identifier,?)>0 OR instr(title,?)>0)")
        params.extend([keyword.strip()] * 2)
    source = " FROM (" + select + ") a WHERE " + " AND ".join(where)
    level = len(trail) if not keyword.strip() else 3
    if level == 3:
        sql = "SELECT a.*, (SELECT count(*) FROM files f WHERE f.document_id=a.id) originals" + source + " ORDER BY identifier,id"
    else:
        key = keys[level]
        sql = f"SELECT {key} label,count(*) AS count" + source + f" GROUP BY {key} ORDER BY {key}"
    rows = [dict(r) for r in conn.execute(sql + " LIMIT ? OFFSET ?", (*params, PAGE + 1, offset))]
    return {"level": level, "offset": offset, "rows": rows[:PAGE], "more": len(rows) > PAGE}


def _item(conn, args):
    select, params = _select(_levels(conn))
    row = conn.execute(select + " WHERE d.id=? AND d.uuid=?", (*params, args.get("id"), args.get("uuid"))).fetchone()
    if row is None:
        raise ValueError("文献已变化，请重新选择。")
    value = dict(row)
    adopted = conn.execute("SELECT version_uuid FROM document_versions WHERE document_id=? AND is_adopted=1",
                           (value["id"],)).fetchone()
    value["adopted"] = adopted[0] if adopted else None
    value["signature"] = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    return value


def detail(conn, root, args):
    item = _item(conn, args)
    offset = _offset(args)
    records = conn.execute("""
        SELECT f.id,f.file_path,f.content_hash,f.role AS file_role, p.uuid AS page_uuid,
               p.page_no,l.source_page_no,l.role,l.basis,v.name AS version
        FROM files f LEFT JOIN page_source_links l ON l.file_id=f.id AND l.source_hash=f.content_hash
        LEFT JOIN main.pages p ON p.id=l.page_id AND p.document_id=f.document_id
        LEFT JOIN document_versions v ON v.id=p.version_id
        WHERE f.document_id=? ORDER BY f.id, p.version_id, p.page_no, l.source_page_no
        LIMIT ? OFFSET ?""", (item["id"], PAGE + 1, offset)).fetchall()
    rows = []
    for row in records[:PAGE]:
        path = library_file(root, row["file_path"])
        rows.append({"fileId": row["id"], "hash": row["content_hash"], "name": path.name,
                     "missing": not path.is_file(), "role": row["role"] or row["file_role"],
                     "basis": row["basis"] or "", "page": row["page_no"], "version": row["version"],
                     "pageUuid": row["page_uuid"], "physical": row["source_page_no"]})
    return {"item": item, "offset": offset, "sources": rows, "more": len(records) > PAGE}


def update_levels(conn, args):
    item = _item(conn, args)
    if args.get("signature") != item["signature"]:
        raise ValueError("著录层级已变化，请重新核对。")
    values = args.get("levels")
    if (not isinstance(values, list) or len(values) != 4 or
            any(not isinstance(v, str) or len(v) > 500 or "\0" in v for v in values)):
        raise ValueError("请核对全宗、目录、案卷和档号。")
    fonds, series, volume, identifier = (v.strip() for v in values)
    definitions = _levels(conn)
    custom = {}
    for key, value in zip(LEVELS[1:], (series, volume)):
        if not value and key not in definitions:
            continue
        if key not in definitions:
            catalogue_fields.save_definition(conn, {"name": key, "kind": "text"})
            definitions = _levels(conn)
        field = definitions[key]
        if not field["active"] or field["kind"] != "text":
            raise ValueError(f"本库的「{key}」不是已启用的文本字段，请在著录字段中核对。")
        custom[field["id"]] = value
    catalogue_fields.set_values(conn, item["id"], custom)
    repo.apply_meta(conn, item["id"], {"source_collection": fonds, "identifier": identifier}, "manual", commit=False)
    return _item(conn, args)


def set_link(conn, root, args):
    from .business_pipeline import physical_page_count
    item = _item(conn, args)
    if args.get("signature") != item["signature"] or args.get("basis") not in BASIS:
        raise ValueError("请核对条目和来源类型。")
    page_no, physical = args.get("page"), args.get("physical")
    if any(type(n) is not int or n < 1 or n > 2**31 - 1 for n in (physical, page_no)):
        raise ValueError("请输入有效的正文页和原件页。")
    source = conn.execute("SELECT * FROM files WHERE document_id=? AND id=? AND content_hash=?",
                          (item["id"], args.get("fileId"), args.get("hash"))).fetchone()
    page = conn.execute("SELECT id,uuid FROM adopted_pages WHERE document_id=? AND page_no=?",
                        (item["id"], page_no)).fetchone()
    if not source or not page:
        raise ValueError("原件不属于此文献或采用版没有该页。")
    path = library_file(root, source["file_path"])
    if not path.is_file() or physical > physical_page_count(path):
        raise ValueError("原件缺失或页码超出实际范围。")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != source["content_hash"]:
            raise ValueError("原件内容已变化，请先核对备份，未建立来源对应。")
    reader.link_source(conn, page["id"], source["id"], physical,
                       role="comparison", basis="archive:" + args["basis"])
    return {"pageUuid": page["uuid"], "fileId": source["id"], "physical": physical}


def export_links(conn, ids):
    output = {}
    for row in conn.execute("""SELECT f.document_id,f.content_hash,p.uuid,p.page_no,
            l.source_page_no,l.role,l.basis,v.name FROM page_source_links l
            JOIN files f ON f.id=l.file_id AND f.content_hash=l.source_hash
            JOIN main.pages p ON p.id=l.page_id AND p.document_id=f.document_id
            JOIN document_versions v ON v.id=p.version_id
            WHERE f.document_id IN (SELECT value FROM json_each(?))
            ORDER BY f.document_id,v.id,p.page_no,l.file_id,l.source_page_no""", (json.dumps(ids),)):
        output.setdefault(row[0], []).append(dict(sha256=row[1], page_uuid=row[2], page=row[3],
            source_page=row[4], role=row[5], basis=row[6], version=row[7]))
    return {did: json.dumps(links, ensure_ascii=False) for did, links in output.items()}
