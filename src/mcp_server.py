"""Zero-dependency stdlib stdio MCP server for Redstart (水渠), read-only v1.

Design invariants:
- Pure line-delimited JSON-RPC 2.0 over stdio; raw stdout fd is duplicated for
  protocol frames and fd 1 is redirected to stderr so jieba/opencc/C libraries
  never corrupt protocol output.
- Configured strictly via ``--library alias=path`` whitelists. Tool arguments
  only accept ``library_id`` (never arbitrary disk paths), and responses never
  expose host filesystem paths or credentials.
- 100% read-only and offline by default. ``vector_search`` requires explicit
  ``--allow-remote`` at server startup and short-circuits empty scopes or
  missing indices with zero outbound network calls.
- Never holds ``maintenance_gate.access(root)`` or SQLite connections between
  tool calls. Each call takes a short shared-read ticket, opens ``?mode=ro``
  with ``PRAGMA query_only=ON``, runs cooperative cancellation via SQLite
  progress handler, and closes immediately before returning.
- Never creates or upgrades libraries (returns ``schema_upgrade_required``).
"""
from __future__ import annotations

import argparse
import hashlib
from collections import OrderedDict
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
from queue import Full, Queue
import sqlite3
import sys
import threading
import time
from typing import Any, TextIO
import uuid

from . import catalogue_fields, cite, edition_scope, item_time, location_uri, reader, repo, vector_search
from .db import LIB_DB_NAME
from .library_inspection import checked_database_files, latest_schema, validate_schema
from .maintenance_gate import access, is_reparse
from .mcp_catalogue import execute_catalogue
from .mcp_search import (DEFAULT_TIMEOUT_MS, MAX_RESULTS, MAX_TIMEOUT_MS, SEARCH_TOOLS,
                         isolated_searches, run_search)
from .publication_dates import publication_values
from .service_errors import ServiceError, map_exception
from .version import __version__

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "shiliao-kb-mcp", "version": __version__}
MAX_FRAME_BYTES = 4 * 1024 * 1024
MAX_QUEUED_CALLS = 16
MAX_CACHED_SESSIONS = 16
SESSION_TTL_SECONDS = 900


def _parse_library_spec(spec: str) -> tuple[str, Path]:
    if "=" not in spec:
        raise ValueError(f"--library 须使用 alias=path 格式：{spec}")
    alias, raw_path = spec.split("=", 1)
    alias = alias.strip()
    path = Path(raw_path.strip()).resolve()
    if not alias or len(alias) > 64 or "/" in alias or "\\" in alias:
        raise ValueError(f"资料库别名无效：{alias!r}")
    if not path.is_dir() or not (path / LIB_DB_NAME).is_file():
        raise ValueError(f"资料库目录无效或缺少 {LIB_DB_NAME}：{alias}")
    return alias, path


@contextmanager
def _open_readonly(root: Path, cancel_event: threading.Event, *, expected_uuid=None):
    """Short-lived shared-read ticket + ?mode=ro connection; never creates or upgrades."""
    def check():
        _check_cancelled(cancel_event)

    check()
    with access(root, exclusive=False, control=check):
        check()
        if expected_uuid is not None and (root.resolve() != root or not root.is_dir() or is_reparse(root)):
            raise ServiceError("configuration_changed", "资料库目录失效，请重新配置。")
        try:
            db, _, _ = checked_database_files(root)
        except ValueError as exc:
            raise ServiceError("not_found", str(exc)) from exc
        uri = db.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            conn.set_progress_handler(lambda: 1 if cancel_event.is_set() else 0, 5000)
            try:
                schema = validate_schema(conn, allow_pending=False)
            except ValueError as exc:
                raise ServiceError("schema_upgrade_required", str(exc)) from exc
            target = latest_schema()
            if schema < target:
                raise ServiceError(
                    "schema_upgrade_required",
                    f"资料库结构版本为 {schema}，当前 MCP 需要结构 {target}；请先在桌面端或运行 sk library upgrade --confirm 备份升级。",
                )
            if expected_uuid is not None and reader.library_uuid(conn) != expected_uuid:
                raise ServiceError("configuration_changed", "资料库身份已改变，请重新配置。")
            edition_scope.read_scope(conn)
            yield conn
            check()


def _vector_epoch(conn, rows, space_id, index_kind):
    """Fingerprint ranked documents in this snapshot, not a fresh connection's data_version."""
    ids = json.dumps(sorted({row["docId"] for row in rows}))
    digest = hashlib.sha256()
    digest.update((reader.library_uuid(conn) or "").encode())

    def include(sql, params):
        for row in conn.execute(sql, params):
            digest.update(json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":")).encode())

    include("SELECT * FROM documents WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id", (ids,))
    include("SELECT document_id,tag_id FROM document_tags WHERE document_id IN "
            "(SELECT value FROM json_each(?)) ORDER BY document_id,tag_id", (ids,))
    include("SELECT * FROM page_times WHERE document_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY document_id,scan_page_no,id", (ids,))
    include("SELECT index_space_id FROM library_ingestion_defaults WHERE singleton=1", ())
    if vector_search._table_exists(conn, "vector_index_generation"):
        include("SELECT token FROM vector_index_generation WHERE space_id=?", (space_id,))
    if index_kind == "chunk":
        include("""SELECT c.id,v.rowid FROM text_chunk_sets cs
                   JOIN text_chunks c ON c.set_id=cs.id JOIN chunk_vectors v ON v.chunk_id=c.id
                   WHERE cs.document_id IN (SELECT value FROM json_each(?))
                     AND c.state='active' AND v.space_id=? ORDER BY c.id""", (ids, space_id))
    else:
        include("""SELECT v.page_id,v.rowid FROM pages p JOIN page_vectors v ON v.page_id=p.id
                   WHERE p.document_id IN (SELECT value FROM json_each(?))
                     AND v.model=? ORDER BY v.page_id""", (ids, space_id))
    return digest.hexdigest()


def _format_citation_ro(conn: sqlite3.Connection, root: Path, doc_id: int, page_no: int | None, style: str) -> str:
    row = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    if row is None:
        raise ServiceError("not_found", f"文献 #{doc_id} 不存在。")
    d = dict(row)
    label = None
    if page_no is not None:
        lr = conn.execute(
            "SELECT book_page_label FROM page_labels WHERE document_id=? AND scan_page_no=?",
            (doc_id, page_no),
        ).fetchone()
        label = lr[0] if lr else None
    from .config import load_config
    cite_cfg = load_config(root).get("cite") or {}
    tmpl = cite_cfg.get(f"style_{style}")
    page_label = label or (f"p.{page_no}" if page_no is not None else "")
    fields = {
        "title": d.get("title") or "",
        "author": d.get("author") or "",
        "author_fallback": d.get("author") or "佚名",
        "doc_type": d.get("doc_type") or "",
        "source_archive": d.get("source_archive") or "",
        "source_collection": d.get("source_collection") or "",
        "identifier": d.get("identifier") or "",
        "date_display": d.get("date_display") or "",
        "publisher": d.get("publisher") or "",
        "pub_place": d.get("pub_place") or "",
        "pub_year": d.get("pub_year") or "",
        "isbn": d.get("isbn") or "",
        "page": str(page_no) if page_no is not None else "",
        "page_label": page_label,
    }
    if tmpl:
        return cite.render_custom(tmpl, fields)
    author = fields["author_fallback"]
    title = fields["title"]
    pub_place = fields["pub_place"]
    publisher = fields["publisher"]
    pub_year = fields["pub_year"]
    if style == "chicago":
        pub = ", ".join(x for x in [pub_place, publisher, pub_year] if x)
        pg = f", {page_label}" if page_label else ""
        return f"{author}, {title}" + (f" ({pub})" if pub else "") + pg + "."
    if style == "apa":
        yr = f" ({pub_year})" if pub_year else " (n.d.)"
        pg = f", {page_label}" if page_label else ""
        return f"{author}{yr}. {title}." + (f" {publisher}." if publisher else "") + (f" {pg.lstrip(', ')}." if pg else "")
    if style == "mla":
        pg = f", {page_label}" if page_label else ""
        return f"{author}. {title}." + (f" {publisher}, {pub_year}" if (publisher or pub_year) else "") + pg + "."
    if style == "lsyj":
        pg = f"，{cite._format_page_label_cn(label)}" if label else (f"，第{page_no}页*" if page_no is not None else "")
        pub = "：".join(x for x in [pub_place, publisher] if x)
        yr = f"，{pub_year}年" if pub_year else ""
        return f"{author}：《{title}》" + (f"，{pub}" if pub else "") + yr + pg + "。"
    # Default GB/T 7714 (aligned with src/cite.py type marks & archive/identifier tail)
    code = cite._GB_TYPE_CODES.get((d.get("doc_type") or "").strip(), "Z")
    parts = [f"{author}. {title}[{code}]"]
    seg_pub = [x for x in (pub_place, publisher) if x]
    if seg_pub:
        parts.append("：" + "：".join(seg_pub))
    year = pub_year or fields["date_display"]
    if year:
        parts.append(f"，{year}")
    head = "".join(parts) + "."
    tail_parts = []
    if fields["source_archive"]:
        tail_parts.append(f"藏{fields['source_archive']}")
    if fields["identifier"]:
        tail_parts.append(f"档号 {fields['identifier']}")
    if page_no is not None:
        tail_parts.append(cite._format_page_label_cn(label) if label else f"第 {page_no} 页（扫描页序，未标注原书页码）")
    return head + ("（" + "，".join(tail_parts) + "）" if tail_parts else "")


def _tool_definitions() -> list[dict[str, Any]]:
    lib_prop = {"type": "string", "description": "Configured library alias from --library."}
    compact = {
        "type": "boolean", "default": False,
        "description": "Return only this page's rows, ids, identifiers and brief hits. Follow next_offset while more is true.",
    }
    publication = {
        "pubDateFrom": {"type": "string", "description": "Inclusive Gregorian publication date YYYY-MM-DD. Excludes undated documents."},
        "pubDateTo": {"type": "string", "description": "Inclusive Gregorian publication date YYYY-MM-DD."},
    }
    text_options = {
        "matchUnit": {"type": "string", "enum": ["page", "paragraph"], "default": "page",
                      "description": "Prefer page. Paragraph analysis is expensive. Narrow the scope first."},
        "scriptVariants": {"type": "boolean", "default": False,
                           "description": "Expand Simplified/Traditional Chinese alternatives locally. Results retain the original text."},
        "timeout_ms": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT_MS, "default": DEFAULT_TIMEOUT_MS,
                       "description": "Execution deadline in milliseconds. On search_timeout narrow the query."},
    }
    filter_props = {
        "docType": {"type": "string"},
        "tag": {"type": "string"},
        "isbn": {"type": "string"},
        "pubFrom": {"type": "string"},
        "pubTo": {"type": "string"},
        "unknownYearOnly": {"type": "boolean"},
        "itemTimeFrom": {"type": "string", "description": "Item historical time start (year, YYYY-MM, YYYY-MM-DD, or BCE)."},
        "itemTimeTo": {"type": "string", "description": "Item historical time end."},
        "timeFrom": {"type": "string", "description": "Page-level recorded year start."},
        "timeTo": {"type": "string", "description": "Page-level recorded year end."},
        "confirmedOnly": {"type": "boolean"},
        "scope": {"type": "array", "items": {"type": "integer", "minimum": 1}},
    }
    vector_props = {
        **filter_props,
        **{name: {"type": "string", "maxLength": 500}
           for name in ("title", "author", "archive", "identifier", "publisher", "pub_place")},
        "customConditions": {"type": "array", "items": {"type": "object"}, "maxItems": 32},
    }
    return [
        {
            "name": "library_inspect",
            "description": "Inspect library health, schema version, counts, types, tags, custom fields, citation styles, vector readiness, and remoteEnabled.",
            "inputSchema": {"type": "object", "required": ["library_id"], "properties": {"library_id": lib_prop}},
        },
        {
            "name": "list_documents",
            "description": "List/filter adopted documents. For newspapers, restrict to one run and sort by issue_no or pub_date. Use around_doc_id to see adjacent known issues, never assume consecutive IDs.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id"],
                "properties": {
                    "library_id": lib_prop,
                    **filter_props,
                    **publication,
                    "around_doc_id": {"type": "integer", "minimum": 1,
                                      "description": "Show this issue and at most one neighbor each way within the filters, ascending by issue_no (default) or pub_date."},
                    "compact": compact,
                    "identifier": {"type": "string", "minLength": 1, "maxLength": 2000,
                                   "description": "Exact archive identifier, including case and leading zeros. Intersects other filters and scope."},
                    "customConditions": {"type": "array", "items": {"type": "object"}},
                    "sort": {"type": "string", "default": "id", "description": "Includes issue_no (year then numeric issue) and pub_date. Unknowns last."},
                    "descending": {"type": "boolean", "default": False},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {"type": "integer", "enum": [20, 50, 100], "default": 20},
                },
            },
        },
        {
            "name": "get_document",
            "description": "Return full bibliographic metadata, itemTime, custom fields, editions, safe source file list (no host paths), and page count for one document.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id", "doc_id"],
                "properties": {"library_id": lib_prop, "doc_id": {"type": "integer", "minimum": 1}},
            },
        },
        {
            "name": "fulltext_search",
            "description": "Local fulltext over adopted editions. Use page (default) and quoted phrases on large libraries. Avoid common single characters, wide OR and paragraph scans. Supports AND/OR/NEAR/1-100, filters and scriptVariants. Large results auto-page. Follow next_offset.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id", "query"],
                "properties": {
                    "library_id": lib_prop,
                    "compact": compact,
                    **publication,
                    **text_options,
                    "query": {"type": "string"},
                    "keywordField": {"type": "string", "default": "fulltext"},
                    "keywordOp": {"type": "string", "default": "contains"},
                    "conditions": {"type": "array", "items": {"type": "object"}},
                    "customConditions": {"type": "array", "items": {"type": "object"}},
                    **filter_props,
                    "sort": {"type": "string", "default": "relevance", "description": "Includes issue_no or pub_date for chronological order."},
                    "descending": {"type": "boolean", "default": False},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {"type": "integer", "enum": [20, 50, 100], "default": 20},
                },
            },
        },
        {
            "name": "get_document_hits",
            "description": "Return section/paragraph hits and exact Unicode offsets for a fulltext query inside one document.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id", "doc_id", "query"],
                "properties": {
                    "library_id": lib_prop,
                    "doc_id": {"type": "integer", "minimum": 1},
                    "query": {"type": "string"},
                    **text_options,
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                },
            },
        },
        {
            "name": "vector_search",
            "description": "Search adopted editions. New queries require --allow-remote. Use rescan_query_id with search_mode to recompute the original passage query locally without reranking.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id"],
                "oneOf": [{"required": ["query"]}, {"required": ["rescan_query_id", "search_mode"]}],
                "properties": {
                    "library_id": lib_prop,
                    "query": {"type": "string"},
                    "rescan_query_id": {"type": "string", "minLength": 1},
                    **vector_props,
                    "rank_by": {
                        "type": "string", "enum": ["document", "passage"], "default": "document",
                        "description": "Rank one result per document or allow several distinct passages from the same document.",
                    },
                    "search_mode": {"type": "string", "enum": ["fast", "exact"], "default": "exact"},
                    "retrieval": {"type": "string", "enum": ["vector", "hybrid"], "default": "vector"},
                    "lexical_query": {"type": "string", "maxLength": 4000},
                    "rerank_service_id": {"type": "string", "minLength": 1},
                    "allow_rerank": {"type": "boolean", "default": False,
                                     "description": "Send candidate excerpts and query to the selected reranker."},
                    "rerank_limit": {"type": "integer", "enum": [20, 50], "default": 20},
                    "top_k": {"type": "integer", "enum": [10, 20, 50], "default": 20},
                },
            },
        },
        {
            "name": "vector_passages",
            "description": "Read cached results without egress. Use doc_id for document ranking or group_id for folded passages excluding the representative.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id", "query_id"],
                "oneOf": [{"required": ["doc_id"]}, {"required": ["group_id"]}],
                "properties": {
                    "library_id": lib_prop,
                    "query_id": {"type": "string", "minLength": 1},
                    "doc_id": {"type": "integer", "minimum": 1},
                    "group_id": {"type": "string", "minLength": 1, "description": "groupId from a returned passage row."},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
                },
            },
        },
        {
            "name": "get_chunk_context",
            "description": "Zero-egress local expansion around one chunk with exact overlap deduplication.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id", "doc_id", "chunk_id"],
                "properties": {
                    "library_id": lib_prop,
                    "doc_id": {"type": "integer", "minimum": 1},
                    "chunk_id": {"type": "string"},
                    "window": {"type": "integer", "minimum": 0, "maximum": 5, "default": 2},
                    **vector_props,
                },
            },
        },
        {
            "name": "read_page",
            "description": "Read raw text window (up to 60,000 chars) of one scan page with textVersion verification, bookPageLabel, ocrConf, location, and shiliao:loc URI.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id", "doc_id", "page_no"],
                "properties": {
                    "library_id": lib_prop,
                    "doc_id": {"type": "integer", "minimum": 1},
                    "page_no": {"type": "integer", "minimum": 1},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 60000, "default": 20000},
                    "expected_text_version": {"type": "string"},
                },
            },
        },
        {
            "name": "cite_source",
            "description": "Generate a formatted citation, optionally verify quote text against stored page text via resolve_selector, and return a pasteable shiliao:loc URI.",
            "inputSchema": {
                "type": "object",
                "required": ["library_id", "doc_id"],
                "properties": {
                    "library_id": lib_prop,
                    "doc_id": {"type": "integer", "minimum": 1},
                    "page_no": {"type": "integer", "minimum": 1},
                    "style": {"type": "string", "default": "gb"},
                    "quote": {"type": "string"},
                    "expected_text_version": {"type": "string"},
                },
            },
        },
    ]


def _compact_requested(args):
    compact = args.get("compact", False)
    if type(compact) is not bool:
        raise ServiceError("invalid_input", "compact 须为布尔值。")
    return compact


def _catalogue_response(alias, result, compact, offset, limit):
    if not compact:
        return {"libraryId": alias, **result}
    # Catalogue ids and facets describe the entire match set. Send a projection
    # of hydrated rows instead. Per-document page lists can also be very large.
    fields = ("id", "uuid", "title", "identifier", "archive", "type", "author",
              "year", "itemTime", "pages", "ocrDone", "vectorComplete", "textPages", "emptyTextPages",
              "pub_date", "pub_date_source", "issue_no", "issue_source")
    rows = [{key: row[key] for key in fields if key in row} for row in result["rows"]]
    ids = [row["id"] for row in rows]
    hits = {}
    for doc_id in ids:
        hit = result["hits"].get(str(doc_id))
        if hit:
            hits[str(doc_id)] = {k: hit[k] for k in ("count", "bestPage", "snippet")}
    end = offset + len(rows)
    more = end < result["total"]
    return {"libraryId": alias, "rows": rows, "total": result["total"], "ids": ids,
            "identifiers": [row["identifier"] for row in rows],
            "offset": offset, "limit": limit, "more": more, "next_offset": end if more else None,
            "totalHits": result["totalHits"], "hits": hits}


class ShiliaoMcpServer:
    """In-process & stdio JSON-RPC 2.0 MCP server exposing the 10 read-only tools."""

    def __init__(self, libraries: dict[str, Path], *, allow_remote: bool = False, allow_rerank: bool = False,
                 expected_uuid: str | None = None) -> None:
        self.expected_uuid = expected_uuid
        self.libraries = {alias: Path(path) if expected_uuid is not None else Path(path).resolve()
                          for alias, path in libraries.items()}
        self.allow_remote = bool(allow_remote)
        self.allow_rerank = bool(allow_rerank and allow_remote)
        self._sessions: OrderedDict[str, tuple[str, float, str, vector_search.VectorQuerySession]] = OrderedDict()
        self._lock = threading.Lock()
        self._inflight: dict[Any, threading.Event] = {}

    def tool_definitions(self) -> list[dict[str, Any]]:
        """Return a new list so extensions can add their own tools per server."""
        return _tool_definitions()

    def _lib_root(self, library_id: Any) -> tuple[str, Path]:
        if not isinstance(library_id, str) or library_id not in self.libraries:
            raise ServiceError("not_found", f"未知资料库标识：{library_id!r}。请先核对启动参数 --library。")
        return library_id, self.libraries[library_id]

    def _prune_sessions(self) -> None:
        now = time.monotonic()
        stale = [k for k, (_, exp, _, _) in self._sessions.items() if exp < now]
        for k in stale:
            self._sessions.pop(k, None)
        while len(self._sessions) > MAX_CACHED_SESSIONS:
            self._sessions.popitem(last=False)

    def _filter_dict(self, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "docType": str(args.get("docType") or ""),
            "tag": str(args.get("tag") or ""),
            "isbn": str(args.get("isbn") or ""),
            "pubFrom": str(args.get("pubFrom") or ""),
            "pubTo": str(args.get("pubTo") or ""),
            "unknownYearOnly": bool(args.get("unknownYearOnly", False)),
            "itemTimeFrom": str(args.get("itemTimeFrom") or ""),
            "itemTimeTo": str(args.get("itemTimeTo") or ""),
            "timeFrom": str(args.get("timeFrom") or ""),
            "timeTo": str(args.get("timeTo") or ""),
            "confirmedOnly": bool(args.get("confirmedOnly", False)),
        }

    def call_tool(self, name: str, args: dict[str, Any] | None, *, cancel_event: threading.Event | None = None) -> dict[str, Any]:
        params = {} if args is None else args
        if not isinstance(params, dict):
            raise ServiceError("invalid_input", "工具参数必须是 JSON 对象。")
        cancel = cancel_event or threading.Event()
        alias, root = self._lib_root(params.get("library_id"))

        if name == "library_inspect":
            return self._library_inspect(alias, root, cancel)
        if name == "list_documents":
            return self._list_documents(alias, root, params, cancel)
        if name == "get_document":
            return self._get_document(alias, root, params, cancel)
        if name in SEARCH_TOOLS:
            return run_search(self, name, alias, root, params, cancel)
        if name == "vector_search":
            return self._vector_search(alias, root, params, cancel)
        if name == "vector_passages":
            return self._vector_passages(alias, root, params, cancel)
        if name == "get_chunk_context":
            return self._get_chunk_context(alias, root, params, cancel)
        if name == "read_page":
            return self._read_page(alias, root, params, cancel)
        if name == "cite_source":
            return self._cite_source(alias, root, params, cancel)
        raise ServiceError("not_found", f"未知 MCP 工具：{name}")

    def _library_inspect(self, alias: str, root: Path, cancel: threading.Event) -> dict[str, Any]:
        with _open_readonly(root, cancel) as conn:
            stats = repo.stats(conn)
            schema = validate_schema(conn)
            lib_uuid = reader.library_uuid(conn)
            types = [r[0] for r in conn.execute("SELECT DISTINCT doc_type FROM documents WHERE COALESCE(doc_type,'')<>'' ORDER BY doc_type")]
            tags = [r[0] for r in conn.execute("SELECT name FROM tags ORDER BY name")]
            fields = catalogue_fields.definitions(conn) if conn.execute("SELECT 1 FROM sqlite_master WHERE name='catalogue_fields'").fetchone() else []
            vstatus = vector_search.public_status(
                vector_search.inspect_vector_status(root, conn=conn)
            )
            styles = cite.available_styles(root)
        return {
            "libraryId": alias,
            "libraryUuid": lib_uuid,
            "schemaVersion": schema,
            "remoteEnabled": self.allow_remote,
            "rerankEnabled": self.allow_rerank,
            "counts": {
                "documents": stats["documents"],
                "pages": stats["pages"],
                "pagesByStatus": stats["pages_by_status"],
                "lowConfPages": stats["low_conf_pages"],
            },
            "yearRange": stats["year_range"],
            "types": types,
            "tags": tags,
            "customFields": fields,
            "citationStyles": styles,
            "vectorStatus": {
                "state": vstatus["state"],
                "reason": vstatus["reason"],
                "indexKind": vstatus["indexKind"],
                "spaceId": vstatus["spaceId"],
                "dimension": vstatus["dimension"],
                "coverage": vstatus["coverage"],
            },
        }

    def _list_documents(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        compact = _compact_requested(args)
        identifier = args.get("identifier")
        if "identifier" in args and (not isinstance(identifier, str) or not identifier.strip()
                                     or len(identifier) > 2000 or "\0" in identifier):
            raise ServiceError("invalid_input", "identifier 须为非空完整档号，最多 2000 个字符。")
        query = self._filter_dict(args)
        if args.get("customConditions"):
            query["customConditions"] = args["customConditions"]
        with _open_readonly(root, cancel) as conn:
            res = execute_catalogue(conn, args, query, lambda: _check_cancelled(cancel))
        return _catalogue_response(alias, res, compact, args.get("offset", 0), args.get("limit", 20))

    def _get_document(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        doc_id = args.get("doc_id")
        if type(doc_id) is not int or doc_id < 1:
            raise ServiceError("invalid_input", "doc_id 须为正整数。")
        with _open_readonly(root, cancel) as conn:
            doc = repo.get_document(conn, doc_id)
            if doc is None:
                raise ServiceError("not_found", f"文献 #{doc_id} 不存在。")
            doc_d = dict(doc)
            tags = [r[0] for r in conn.execute("SELECT t.name FROM document_tags dt JOIN tags t ON t.id=dt.tag_id WHERE dt.document_id=? ORDER BY t.name", (doc_id,))]
            custom = catalogue_fields.document_values(conn, [doc_id]).get(doc_id, {}) if conn.execute("SELECT 1 FROM sqlite_master WHERE name='catalogue_values'").fetchone() else {}
            doc_time = item_time.get_item_time(conn, doc_id)
            files = [
                {"fileId": int(r["id"]), "name": Path(r["file_path"]).name, "role": r["role"], "ext": r["file_ext"]}
                for r in conn.execute("SELECT id, file_path, role, file_ext FROM files WHERE document_id=? ORDER BY id", (doc_id,))
            ]
            versions = []
            if edition_scope.available(conn):
                versions = [
                    {
                        "versionUuid": r["version_uuid"],
                        "kind": r["kind"],
                        "name": r["name"],
                        "adopted": bool(r["is_adopted"]),
                        "pages": int(r["pages"]),
                    }
                    for r in conn.execute(
                        "SELECT v.version_uuid, v.kind, v.name, v.is_adopted, "
                        "(SELECT COUNT(*) FROM main.pages p WHERE p.version_id=v.id) AS pages "
                        "FROM document_versions v WHERE v.document_id=? ORDER BY v.id",
                        (doc_id,),
                    )
                ]
            from .catalogue_status import PageStatus
            counts, eligible = PageStatus(conn).visible_counts([doc_id])
            pages, done = counts.get(doc_id, (0, 0))
            publication = publication_values(conn, [doc_id]).get(doc_id, {})
        return {
            "libraryId": alias,
            "id": doc_d["id"],
            "uuid": doc_d.get("uuid"),
            "title": doc_d["title"],
            "author": doc_d.get("author") or "",
            "docType": doc_d.get("doc_type") or "",
            "publisher": doc_d.get("publisher") or "",
            "pubPlace": doc_d.get("pub_place") or "",
            "pubYear": doc_d.get("pub_year") or "",
            "isbn": doc_d.get("isbn") or "",
            "sourceArchive": doc_d.get("source_archive") or "",
            "identifier": doc_d.get("identifier") or "",
            "dateDisplay": doc_d.get("date_display") or "",
            "pub_date": None, "issue_no": None, **publication,
            "itemTime": doc_time,
            "tags": tags,
            "customFields": custom,
            "pages": pages,
            "ocrDone": done,
            "textPages": eligible.get(doc_id, 0),
            "emptyTextPages": done - eligible.get(doc_id, 0),
            "files": files,
            "editions": versions,
        }

    def _fulltext_search(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        from gui.search_analysis import SynchronousAnalysis
        compact = _compact_requested(args)
        query_text = str(args.get("query") or "")
        if not query_text.strip() and not args.get("conditions"):
            raise ServiceError("invalid_input", "请提供 query 或 conditions。")
        query = {
            **self._filter_dict(args),
            "keyword": query_text,
            "keywordField": str(args.get("keywordField") or "fulltext"),
            "keywordOp": str(args.get("keywordOp") or "contains"),
            "matchUnit": str(args.get("matchUnit") or "page"),
            "scriptVariants": args.get("scriptVariants", False),
            "conditions": args.get("conditions") or [],
        }
        if args.get("customConditions"):
            query["customConditions"] = args["customConditions"]
        check = lambda: _check_cancelled(cancel)
        with _open_readonly(root, cancel, expected_uuid=self.expected_uuid) as conn:
            res = execute_catalogue(conn, args, query, check, analysis=SynchronousAnalysis(conn, query, check))
        large = res["total"] > MAX_RESULTS or sum(h["count"] for h in res["hits"].values()) > MAX_RESULTS
        response = _catalogue_response(alias, res, compact or large, args.get("offset", 0), args.get("limit", 20))
        if large and not compact:
            response["autoCompact"] = True
        return response

    def _get_document_hits(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        from gui.search_analysis import analyze_document
        doc_id = args.get("doc_id")
        query_text = str(args.get("query") or "")
        if type(doc_id) is not int or doc_id < 1 or not query_text.strip():
            raise ServiceError("invalid_input", "doc_id 须为正整数且 query 不能为空。")
        query = {
            "keyword": query_text,
            "keywordField": "fulltext",
            "keywordOp": "contains",
            "matchUnit": str(args.get("matchUnit") or "page"),
            "scriptVariants": args.get("scriptVariants", False),
            "conditions": [],
        }
        offset = int(args.get("offset", 0))
        limit = int(args.get("limit", 20))
        check = lambda: _check_cancelled(cancel)
        with _open_readonly(root, cancel, expected_uuid=self.expected_uuid) as conn:
            summary, units = analyze_document(conn, query, doc_id, check=check, unit_window=(offset, offset + limit))
        public = {k: v for k, v in summary.items() if k != "firstLocations"}
        if len(public["pages"]) > MAX_RESULTS:
            public.update(totalPages=len(public["pages"]), pagesTruncated=True,
                          pages=public["pages"][:MAX_RESULTS])
        return {
            "libraryId": alias,
            "docId": doc_id,
            "summary": public,
            "totalUnits": summary["paragraphs"],
            "units": units,
        }

    def _vector_filters(self, args):
        keys = ("title", "author", "archive", "identifier", "publisher", "pub_place", "customConditions")
        return self._filter_dict(args) | {key: args[key] for key in keys if key in args}

    def _vector_search(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        query_text = str(args.get("query") or "")
        filters = self._vector_filters(args)
        scope = args.get("scope")
        rank_by = vector_search.validate_rank_by(args.get("rank_by", "document"))
        top_k = int(args.get("top_k", 20))
        if top_k not in (10, 20, 50):
            raise ServiceError("invalid_input", "top_k 须为 10、20 或 50。")

        source = None
        if "rescan_query_id" in args:
            previous = args["rescan_query_id"]
            if (not isinstance(previous, str) or not previous or "search_mode" not in args
                    or set(args) - {"library_id", "rescan_query_id", "search_mode", "top_k"}):
                raise ServiceError("invalid_input", "本地复查仅接受原查询标识、检索方式和返回数量。")
            with self._lock:
                self._prune_sessions()
                item = self._sessions.get(previous)
            if not item or item[0] != alias or item[3].rank_by != "passage" or item[3].query_vector is None:
                raise ServiceError("session_stale", "原片段查询已失效或没有可复用的查询向量。")
            source = item[3]
            query_text, filters, scope, rank_by = source.query, source.filters, source.scope, "passage"
            args = dict(search_mode=args['search_mode'], retrieval=source.search_info['retrieval'],
                        lexical_query=source.lexical_query)

        if scope == []:
            return {
                "libraryId": alias,
                "queryId": None,
                "rankBy": rank_by,
                "rows": [],
                "matchedDocsTotal": 0,
                "status": None,
                "egress": {"sent": False, "reason": "scope_empty", "queryChars": 0},
            }
        if not self.allow_remote:
            raise ServiceError(
                "remote_disabled",
                "MCP 服务器当前处于默认离线模式，未启用 --allow-remote；无法向向量模型发送查询文本。请改用 fulltext_search 或以 --allow-remote 重启。",
                retryable=False,
            )

        from .vector_retrieval import SearchOptions, public_ranking, finish_rerank
        if (args.get("allow_rerank") or args.get("rerank_service_id")) and not self.allow_rerank:
            raise ServiceError("remote_disabled", "发送候选正文须在服务器和本次请求中分别允许重排。")
        options = SearchOptions.parse(args, rank_by)
        with _open_readonly(root, cancel) as conn:
            prepared = vector_search.prepare_vector_query(conn, root, query_text, filters=filters, scope=scope)
            if source is not None and prepared.short_circuit_empty:
                raise ServiceError("session_stale", "原查询范围已无有效向量，请重新检索。")
            if prepared.short_circuit_empty and not options.fulltext_only(prepared):
                return dict(libraryId=alias, queryId=None, rankBy=rank_by, rows=[], matchedDocsTotal=0,
                            status=prepared.status, egress=dict(sent=False, reason=prepared.empty_reason, queryChars=0))

        if source is not None:
            query_vec, encode_ms = source.query_vector, 0.0
        elif options.fulltext_only(prepared):
            query_vec, encode_ms = None, 0.0
        else:
            query_vec, encode_ms = vector_search.encode_query_vector(prepared, cancel_event=cancel)
        encoded = query_vec is not None and source is None
        with _open_readonly(root, cancel) as conn:
            current = vector_search.refresh_prepared_query(conn, root, prepared)
            if source is not None and (
                    current.short_circuit_empty or current.space_id != source.space_id
                    or current.library_uuid != source.library_uuid
                    or current.allowed_doc_ids != source.allowed_doc_ids
                    or (current.status.get('service') or {}).get('revision') != source.service_info.get('revision')
                    or _vector_epoch(conn, source.ranked_docs, source.space_id, source.index_kind) != source.db_epoch):
                raise ServiceError("session_stale", "原查询快照或向量配置已变化，请重新检索。")
            if (current.allowed_doc_ids != prepared.allowed_doc_ids
                    or current.short_circuit_empty != prepared.short_circuit_empty):
                raise ServiceError("session_stale", "编码期间检索范围已更新，请重新检索。", retryable=True)
            prepared = current
            ranked = vector_search.scan_ranked_documents(
                conn, prepared, query_vec, max_docs=top_k, rank_by=rank_by, options=options, cancel_event=cancel,
            )
            check_rows = ranked["rankedDocs"]
            if "_rerank" in ranked:
                check_rows = [{"docId": did} for did in ranked["_rerank"][1]]
            now_epoch = _vector_epoch(conn, check_rows, prepared.space_id, prepared.index_kind)

        if "_rerank" in ranked:
            _check_cancelled(cancel)
            finish_rerank(ranked, prepared.query, options, cancel)
            with _open_readonly(root, cancel) as conn:
                if _vector_epoch(conn, check_rows, prepared.space_id, prepared.index_kind) != now_epoch:
                    raise ServiceError("session_stale", "重排期间候选来源已改变，请重新检索。", retryable=True)
                now_epoch = _vector_epoch(conn, ranked["rankedDocs"], prepared.space_id, prepared.index_kind)
        query_id = uuid.uuid4().hex
        session = vector_search.VectorQuerySession(
            query_id=query_id, generation=alias, library_uuid=prepared.library_uuid,
            db_epoch=now_epoch, space_id=prepared.space_id, index_kind=prepared.index_kind,
            query=prepared.query, dimension=int(prepared.dimension or (query_vec.shape[0] if query_vec is not None else 0)),
            filters=prepared.filters, scope=prepared.scope, allowed_doc_ids=prepared.allowed_doc_ids,
            service_info=prepared.status.get("service") or {}, coverage=prepared.status["coverage"],
            query_vector=query_vec, ranked_docs=ranked["rankedDocs"],
            matched_docs_total=ranked["matchedDocsTotal"], scanned_units=ranked["scannedUnits"],
            encode_ms=encode_ms, scan_ms=ranked["scanMs"], rank_by=rank_by,
            passage_groups=ranked.get("passageGroups", {}), search_info=public_ranking(ranked),
            lexical_query=options.lexical_query,
        )
        rows = [{**row, "bestPassage": location_uri.with_passage_locations(row["bestPassage"])}
                for row in session.ranked_docs]
        with self._lock:
            _check_cancelled(cancel)
            self._sessions[query_id] = (alias, time.monotonic() + SESSION_TTL_SECONDS, now_epoch, session)
            self._prune_sessions()
        return {
            "libraryId": alias, "queryId": query_id, "rankBy": rank_by, "rows": rows,
            "reusedQueryVector": source is not None,
            **session.search_info,
            "matchedDocsTotal": ranked["matchedDocsTotal"], "scannedUnits": ranked["scannedUnits"],
            "status": prepared.status,
            "egress": {
                "sent": encoded, "model": (prepared.status.get("service") or {}).get("model"),
                "queryChars": len(prepared.query) if encoded else 0,
                "rerankCandidates": ranked.get("rerankCandidates", 0),
                "rerankChars": ranked.get("rerankChars", 0),
            },
        }

    def _vector_passages(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        query_id = args.get("query_id")
        doc_id = args.get("doc_id")
        group_id = args.get("group_id")
        offset = args.get("offset", 0)
        limit = args.get("limit", 10)
        if not isinstance(query_id, str) or not query_id.strip():
            raise ServiceError("invalid_input", "需要提供 query_id。")
        if ("doc_id" in args) == ("group_id" in args):
            raise ServiceError("invalid_input", "请提供 doc_id 或 group_id，两者只能指定一个。")
        if "group_id" in args:
            if not isinstance(group_id, str) or not group_id.strip():
                raise ServiceError("invalid_input", "group_id 须为非空字符串。")
        elif type(doc_id) is not int or doc_id < 1:
            raise ServiceError("invalid_input", "doc_id 须为正整数。")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 20:
            raise ServiceError("invalid_input", "offset 须为非负整数，limit 须为 1 至 20 的整数。")
        with self._lock:
            self._prune_sessions()
            item = self._sessions.get(query_id)
        if item is None or item[0] != alias:
            raise ServiceError("session_stale", "向量检索会话已过期或不存在，请重新调用 vector_search。")
        _, _, cached_epoch, session = item
        if (session.rank_by == "passage") != (group_id is not None):
            raise ServiceError("invalid_input", "片段排名请用 group_id，文献排名请用 doc_id。")
        with _open_readonly(root, cancel) as conn:
            epoch = _vector_epoch(conn, session.ranked_docs, session.space_id, session.index_kind)
            if epoch != cached_epoch:
                raise ServiceError("session_stale", "资料库内容已变化，请重新调用 vector_search。")
            if group_id is not None:
                if group_id not in session.passage_groups:
                    raise ServiceError("not_found", "该会话中未包含目标片段组。")
                result = vector_search.fetch_group_passages(
                    conn, session, group_id, offset=offset, limit=limit, cancel_event=cancel, current_epoch=epoch,
                )
            else:
                if doc_id not in session.passages_by_doc:
                    raise ServiceError("not_found", "该会话中未包含目标文献。")
                result = vector_search.fetch_document_passages(
                    conn, session, doc_id, offset=offset, limit=limit, cancel_event=cancel, current_epoch=epoch,
                )
            return {
                "libraryId": alias, **result,
                "passages": [location_uri.with_passage_locations(passage) for passage in result["passages"]],
            }

    def _get_chunk_context(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        doc_id = args.get("doc_id")
        chunk_id = args.get("chunk_id")
        window = int(args.get("window", 2))
        filters = self._vector_filters(args)
        scope = args.get("scope")
        with _open_readonly(root, cancel) as conn:
            res = vector_search.get_chunk_context(conn, doc_id, chunk_id, window=window, filters=filters, scope=scope)
        return {"libraryId": alias, **res}

    def _read_page(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        doc_id = args.get("doc_id")
        page_no = args.get("page_no")
        offset = int(args.get("offset", 0))
        limit = min(60_000, max(1, int(args.get("limit", 20_000))))
        expected = args.get("expected_text_version")
        if type(doc_id) is not int or doc_id < 1 or type(page_no) is not int or page_no < 1:
            raise ServiceError("invalid_input", "doc_id 与 page_no 须为正整数。")
        with _open_readonly(root, cancel) as conn:
            doc = repo.get_document(conn, doc_id)
            if doc is None:
                raise ServiceError("not_found", f"文献 #{doc_id} 不存在。")
            page = repo.get_page(conn, doc_id, page_no)
            if page is None:
                raise ServiceError("not_found", f"文献 #{doc_id} 不存在扫描第 {page_no} 页。")
            text = page["ocr_text"] or ""
            version = reader.text_hash(text)
            if expected and expected != version:
                raise ServiceError("text_version_stale", "页面正文已更新，请重新读取最新 textVersion。")
            label_row = conn.execute(
                "SELECT book_page_label FROM page_labels WHERE document_id=? AND scan_page_no=?",
                (doc_id, page_no),
            ).fetchone()
            label = label_row[0] if label_row else None
            ident = reader.page_identity(conn, doc_id, page_no)
            loc = {
                "libraryUuid": ident["libraryUuid"],
                "documentUuid": ident["documentUuid"],
                "pageUuid": ident["pageUuid"],
                "docId": doc_id,
                "pageNo": page_no,
                "textVersion": version,
                "bookPageLabel": label,
            }
            end = min(len(text), offset + limit)
            conf = page["ocr_conf"]
            return {
                "libraryId": alias,
                "docId": doc_id,
                "title": doc["title"],
                "pageNo": page_no,
                "bookPageLabel": label,
                "status": page["ocr_status"],
                "ocrConf": conf,
                "lowConfidence": conf is not None and float(conf) < 0.85,
                "text": text[offset:end],
                "emptyText": not text.strip() if page["ocr_status"] == "done" else None,
                "offset": offset,
                "nextOffset": end,
                "totalChars": len(text),
                "textVersion": version,
                "sourceRefs": ident["sourceRefs"],
                "location": loc,
                "locationUri": location_uri.build_location_uri(loc),
            }

    def _cite_source(self, alias: str, root: Path, args: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        doc_id = args.get("doc_id")
        page_no = args.get("page_no")
        style = str(args.get("style") or "gb")
        quote = args.get("quote")
        expected = args.get("expected_text_version")
        if type(doc_id) is not int or doc_id < 1:
            raise ServiceError("invalid_input", "doc_id 须为正整数。")
        if page_no is not None and (type(page_no) is not int or page_no < 1):
            raise ServiceError("invalid_input", "page_no 须为正整数。")
        with _open_readonly(root, cancel) as conn:
            citation_text = _format_citation_ro(conn, root, doc_id, page_no, style)
            loc = None
            loc_uri = None
            quote_check = None
            if page_no is not None:
                page = repo.get_page(conn, doc_id, page_no)
                if page is None:
                    raise ServiceError("not_found", f"文献 #{doc_id} 不存在扫描第 {page_no} 页。")
                text = page["ocr_text"] or ""
                version = reader.text_hash(text)
                if expected and expected != version:
                    raise ServiceError("text_version_stale", "页面正文已更新，请重新读取后核验引用。")
                ident = reader.page_identity(conn, doc_id, page_no)
                lr = conn.execute(
                    "SELECT book_page_label FROM page_labels WHERE document_id=? AND scan_page_no=?",
                    (doc_id, page_no),
                ).fetchone()
                label = lr[0] if lr else None
                ranges = None
                if isinstance(quote, str) and quote:
                    quote_check = reader.resolve_selector(text, {"exact": quote, "textVersion": version})
                    if quote_check["status"] == "resolved":
                        ranges = quote_check["ranges"]
                loc = {
                    "libraryUuid": ident["libraryUuid"],
                    "documentUuid": ident["documentUuid"],
                    "pageUuid": ident["pageUuid"],
                    "docId": doc_id,
                    "pageNo": page_no,
                    "textVersion": version,
                    "bookPageLabel": label,
                    **({"ranges": ranges} if ranges else {}),
                }
                loc_uri = location_uri.build_location_uri(loc)
        return {
            "libraryId": alias,
            "docId": doc_id,
            "pageNo": page_no,
            "style": style,
            "citation": citation_text,
            "quoteCheck": quote_check,
            "location": loc,
            "locationUri": loc_uri,
        }

    def handle_message(self, message: dict[str, Any], *, pending: Queue | None = None) -> dict[str, Any] | None:
        """Dispatch synchronously unless the stdio reader supplies its tool queue."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params")
        if params is None:
            params = {}
        if req_id is not None and type(req_id) not in (str, int):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request ID"}}
        if not isinstance(params, dict):
            if req_id is None:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}

        if method == "notifications/cancelled":
            target = params.get("requestId")
            if type(target) not in (str, int):
                return None
            with self._lock:
                ev = self._inflight.get(target)
                if ev is not None:
                    ev.set()
            return None
        if method in ("notifications/initialized",) or req_id is None:
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.tool_definitions()}}
        if method == "tools/call":
            cancel = threading.Event()
            # Register before reading another frame, including before the worker
            # starts. A notification may already be waiting in the same pipe.
            with self._lock:
                if req_id in self._inflight:
                    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Duplicate request ID"}}
                self._inflight[req_id] = cancel
                if pending is not None:
                    try:
                        pending.put_nowait((req_id, params, cancel))
                    except Full:
                        del self._inflight[req_id]
                        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "Tool queue full"}}
                    return None
            return self._call_response(req_id, params, cancel)
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    def _call_response(self, req_id: str | int, params: dict, cancel: threading.Event) -> dict:
        try:
            _check_cancelled(cancel)
            # The tool owns cancellation after it starts. In particular a late
            # notification must not conceal a completed write by an extension.
            result = self.call_tool(params.get("name"), params.get("arguments", {}), cancel_event=cancel)
            text = json.dumps(result, ensure_ascii=False)
            is_error = False
        except BaseException as exc:
            result = {"error": map_exception(exc).to_dict()}
            text = json.dumps(result, ensure_ascii=False)
            is_error = True
        finally:
            with self._lock:
                self._inflight.pop(req_id, None)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "structuredContent": result,
                "isError": is_error,
            },
        }

    def _cancel_all(self) -> None:
        with self._lock:
            for event in self._inflight.values():
                event.set()


def _check_cancelled(event: threading.Event) -> None:
    if event.is_set():
        raise ServiceError("cancelled", "请求已取消。", retryable=True)


def serve_stdio(server: ShiliaoMcpServer, stdin_bytes, wire: TextIO) -> int:
    """Read control frames promptly while a single worker executes tools in order."""
    pending = Queue(maxsize=MAX_QUEUED_CALLS)
    disconnected = threading.Event()
    write_lock = threading.Lock()

    def send(obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with write_lock:
            if disconnected.is_set():
                return
            try:
                wire.write(line)
                wire.flush()
            except (OSError, ValueError):
                disconnected.set()
                server._cancel_all()

    @isolated_searches()
    def run_tools() -> None:
        while (job := pending.get()) is not None:
            req_id, params, cancel = job
            if disconnected.is_set():
                cancel.set()
            try:
                send(server._call_response(req_id, params, cancel))
            except (TypeError, ValueError, RecursionError):
                # An extension can accidentally return non-JSON error details.
                # Keep draining the queue, including the shutdown sentinel.
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": "Invalid tool response"}})

    worker = threading.Thread(target=run_tools, name="mcp-tools")
    worker.start()
    try:
        for raw in stdin_bytes:
            if disconnected.is_set():
                break
            if not raw.strip():
                continue
            if len(raw) > MAX_FRAME_BYTES:
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Frame exceeds 4 MiB"}})
                continue
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            resp = server.handle_message(msg, pending=pending)
            if resp is not None:
                send(resp)
    except BaseException:
        disconnected.set()
        server._cancel_all()
        raise
    finally:
        # Normal EOF is also used by one-shot clients. Finish their accepted
        # requests and stop the writer before the caller closes the wire.
        pending.put(None)
        worker.join()
    return 1 if disconnected.is_set() else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Redstart (水渠) read-only stdio MCP server")
    ap.add_argument("--library", action="append", required=True, metavar="ALIAS=PATH",
                    help="Allowed library whitelist (repeatable).")
    ap.add_argument("--allow-remote", action="store_true",
                    help="Allow vector_search to send query text to the configured embedding model.")
    ap.add_argument("--allow-rerank", action="store_true",
                    help="Additionally allow explicitly requested reranking of candidate excerpts.")
    args = ap.parse_args(argv)
    libraries: dict[str, Path] = {}
    for spec in args.library:
        alias, path = _parse_library_spec(spec)
        if alias in libraries:
            raise SystemExit(f"重复的资料库别名：{alias}")
        libraries[alias] = path

    server = ShiliaoMcpServer(libraries, allow_remote=args.allow_remote, allow_rerank=args.allow_rerank)
    return run_stdio(server)


def run_stdio(server: ShiliaoMcpServer) -> int:
    """Reserve private descriptors for protocol I/O before starting workers."""
    with (os.fdopen(os.dup(sys.stdin.fileno()), "rb") as incoming,
          os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", newline="\n", buffering=1) as wire):
        # On Windows a spawned Python can block during startup probing the
        # same pipe as the parent's pending read. Never give children MCP stdin.
        with open(os.devnull, "rb") as empty:
            os.dup2(empty.fileno(), sys.stdin.fileno())
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        sys.stdout = sys.stderr
        return serve_stdio(server, incoming, wire)


if __name__ == "__main__":
    raise SystemExit(main())
