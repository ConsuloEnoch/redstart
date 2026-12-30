"""Read-only archive coverage for agents, with a stable document-ID cursor."""
from __future__ import annotations

import json
from pathlib import Path

from .library_inspection import latest_schema, readonly_database, validate_schema
from .maintenance_progress import cancellable_sql
from .reader import _string


_STATES = ("all", "missing", "text", "candidate", "review")
_MAX_ID = 2**63 - 1
_MAX_VERSIONS = 5
SCHEMA = {
    "description": (
        "按完整档号批查或分页列出档案。missing/text 按采用版有无页面区分，"
        "candidate 有未采用稿，review 有入库复核提示或采用版待核页码。"
        "按 next_after 继续，not_found 和 ambiguous 按指定馆藏及档号统计。"
    ),
    "properties": {
        "state": {"type": "string", "enum": list(_STATES)},
        "after": {"type": "integer", "minimum": 0, "maximum": _MAX_ID},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "identifiers": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 2000},
                        "minItems": 1, "maxItems": 100, "uniqueItems": True},
        "archive": {"type": "string", "maxLength": 2000, "description": "精确档案馆名称，留空不限。"},
    },
    "required": [],
}


def _filters(archive, identifiers):
    where = ["d.doc_type='档案'"]
    args = {}
    if _string(archive, "档案馆", 2000):
        if not archive.strip():
            raise ValueError("档案馆不能仅含空白。")
        where.append("d.source_archive=:archive")
        args["archive"] = archive
    if identifiers is not None:
        if not isinstance(identifiers, list) or not 1 <= len(identifiers) <= 100:
            raise ValueError("请指定 1–100 个完整档号。")
        for code in identifiers:
            _string(code, "档号", 2000, empty=False)
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("档号重复。")
        where.append("d.identifier IN (SELECT value FROM json_each(:codes))")
        args["codes"] = json.dumps(identifiers, ensure_ascii=False)
    return " AND ".join(where), args


def _summary(conn, where, args, state, after, limit):
    # Materialize only IDs and booleans. The candidate subquery is uncorrelated:
    # a non-adopted edition has no general-purpose document_id index in schema 19.
    stats = conn.execute(f"""
        WITH coverage AS MATERIALIZED (
            SELECT d.id,
                   EXISTS(SELECT 1 FROM pages WHERE version_id=v.id) AS has_pages,
                   d.id IN (SELECT u.document_id FROM document_versions u
                            WHERE u.is_adopted=0 AND EXISTS(
                                SELECT 1 FROM pages WHERE version_id=u.id)) AS candidate,
                   (coalesce(trim(c.value),'')<>'' OR EXISTS(
                        SELECT 1 FROM adopted_page_labels l
                        WHERE l.document_id=d.id AND l.confidence='pending')) AS review
            FROM documents d
            LEFT JOIN document_versions v ON v.document_id=d.id AND v.is_adopted=1
            LEFT JOIN catalogue_values c ON c.document_id=d.id AND c.field_id=(
                SELECT id FROM catalogue_fields WHERE name='入库复核')
            WHERE {where}
        )
        SELECT count(*) AS total, count(*) FILTER(WHERE NOT has_pages) AS missing,
               count(*) FILTER(WHERE has_pages) AS text, count(*) FILTER(WHERE candidate) AS candidate,
               count(*) FILTER(WHERE review) AS review,
               (SELECT json_group_array(id) FROM (
                    SELECT id FROM coverage WHERE id>:after AND CASE :state
                    WHEN 'all' THEN 1 WHEN 'text' THEN has_pages WHEN 'missing' THEN NOT has_pages
                    WHEN 'candidate' THEN candidate WHEN 'review' THEN review END
                    ORDER BY id LIMIT :n)) AS ids
        FROM coverage
    """, dict(args, state=state, after=after, n=limit + 1)).fetchone()
    return {"all": stats["total"], **{key: stats[key] for key in _STATES[1:]}}, json.loads(stats["ids"])


def _rows(conn, ids):
    if not ids:
        return []
    params = (json.dumps(ids),)
    records = {}
    for row in conn.execute("""
        SELECT d.id AS doc_id, d.uuid, d.identifier, substr(d.title,1,500) AS title,
               substr(coalesce(d.source_archive,''),1,256) AS archive,
               substr(coalesce(d.source_collection,''),1,256) AS fonds,
               v.version_uuid AS adopted_version_uuid,
               (SELECT count(*) FROM pages WHERE version_id=v.id) AS pages,
               substr(trim(coalesce(c.value,'')),1,256) AS review,
               (SELECT count(*) FROM adopted_page_labels
                WHERE document_id=d.id AND confidence='pending') AS pending_labels
        FROM documents d
        LEFT JOIN document_versions v ON v.document_id=d.id AND v.is_adopted=1
        LEFT JOIN catalogue_values c ON c.document_id=d.id AND c.field_id=(
            SELECT id FROM catalogue_fields WHERE name='入库复核')
        WHERE d.id IN (SELECT value FROM json_each(?)) ORDER BY d.id
    """, params):
        records[row["doc_id"]] = dict(row, candidate_count=0, candidate_version_uuids=[])
    for doc_id, version_uuid in conn.execute("""
        SELECT document_id, version_uuid FROM document_versions u
        WHERE is_adopted=0 AND document_id IN (SELECT value FROM json_each(?))
          AND EXISTS(SELECT 1 FROM pages WHERE version_id=u.id)
        ORDER BY id DESC
    """, params):
        record = records[doc_id]
        record["candidate_count"] += 1
        if record["candidate_count"] <= _MAX_VERSIONS:
            record["candidate_version_uuids"].append(version_uuid)
    return list(records.values())


def archive_status(root, *, state="all", after=0, limit=50, identifiers=None, archive="", cancel=None):
    """Count the full scope and return one page from the same read transaction."""
    if state not in _STATES or type(after) is not int or not 0 <= after <= _MAX_ID:
        raise ValueError("档案状态或游标无效。")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("每次查询 1–100 件。")
    where, args = _filters(archive, identifiers)
    if cancel:
        cancel()
    with readonly_database(Path(root)) as conn, cancellable_sql(conn, cancel):
        if validate_schema(conn) != latest_schema():
            raise ValueError("请先备份并升级资料库。")
        counts, ids = _summary(conn, where, args, state, after, limit)
        rows = _rows(conn, ids[:limit])
        matches = {}
        if identifiers:
            matches = dict(conn.execute(f"""
                SELECT d.identifier,count(*) FROM documents d WHERE {where} GROUP BY d.identifier
            """, args))
        if cancel:
            cancel()
    more = len(ids) > limit
    return {
        "state": state, "counts": counts, "total": counts[state], "rows": rows,
        "more": more, "next_after": rows[-1]["doc_id"] if more else None,
        "not_found": [k for k in identifiers or [] if k not in matches],
        "ambiguous": [k for k in identifiers or [] if matches.get(k, 0) > 1],
    }
