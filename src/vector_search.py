"""Document- and passage-ranked vector retrieval for desktop, CLI and MCP.

Keeps existing CLI passage-level contracts in ``chunk_index.search`` and
``vectors.semantic_search`` untouched while providing:
- read-only local status & coverage inspection without loading models
- two-phase search so remote query embedding always happens outside SQLite
  read transactions
- document-level aggregation (max valid passage score per document) with
  deterministic tie-breaking and stale-hash fallback
- global passage ranking and reversible overlap groups
- paginated expansion without further embedding requests
"""
from __future__ import annotations

from _thread import LockType
from collections import OrderedDict, defaultdict
import copy
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import wraps
import hashlib
import heapq
from itertools import groupby
import json
import math
from operator import itemgetter
from pathlib import Path
import re
import sqlite3
from threading import Lock
import time
from typing import Any

from . import chunk_index, edition_scope
from .db import LIB_DB_NAME, connect
from .filters import FIELD_COLUMNS, DocFilter, FieldCond, parse_pub_year, resolve_doc_ids
from .model_access.contracts import ModelError, ProcessingCancelled
from .model_access.embedding_endpoints import embedding_prefixes
from .textnorm import normalize

MAX_SCOPE_IDS = 200_000
MAX_EMBED_ACTION_IDS = 4096
MAX_QUERY_CHARS = 4000
DEFAULT_TOP_DOCS = 20
MAX_CACHED_DOCS = 50
ALLOWED_LIMITS = (10, 20, 50)
SCAN_BATCH_SIZE = 2048
INTERACTIVE_TIMEOUT_SECONDS = 30.0
_COVERAGE_CACHE_LIMIT = 32
_COVERAGE_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_COVERAGE_CACHE_LOCK = Lock()


def clear_coverage_cache() -> None:
    """Clear the epoch-keyed coverage summary cache."""
    with _COVERAGE_CACHE_LOCK:
        _COVERAGE_CACHE.clear()


def _coverage_cache_key(
    library_uuid: str | None,
    db_epoch: str | None,
    index_kind: str,
    space_id: str | None,
    filters: dict[str, Any],
    allowed_doc_ids: list[int] | None,
) -> tuple[Any, ...] | None:
    if not library_uuid or not db_epoch:
        return None
    digest = hashlib.sha256(
        json.dumps({'f': filters, 's': allowed_doc_ids}, sort_keys=True, ensure_ascii=False).encode('utf-8')
    ).hexdigest()
    return (library_uuid, db_epoch, index_kind, space_id or '', digest)


def _cached_coverage(key):
    if key is None:
        return None
    with _COVERAGE_CACHE_LOCK:
        cached = _COVERAGE_CACHE.get(key)
        if cached is not None:
            _COVERAGE_CACHE.move_to_end(key)
            return copy.deepcopy(cached)
    return None


class VectorSearchError(ModelError):
    """Structured vector-search error carrying a stable machine code."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


@dataclass
class PreparedVectorQuery:
    query: str
    filters: dict[str, Any]
    scope: list[int] | None
    allowed_doc_ids: list[int] | None
    status: dict[str, Any]
    index_kind: str
    space_id: str | None
    dimension: int | None
    service_snapshot: dict[str, Any] | None
    embed_config: dict[str, Any] | None
    legacy_profile: dict[str, Any] | None
    library_uuid: str | None
    db_epoch: str | None
    short_circuit_empty: bool = False
    empty_reason: str | None = None


@dataclass
class _DocumentPassages:
    lock: LockType = field(default_factory=Lock, repr=False)
    order: list[tuple[float, int, int, Any]] | None = None
    validated: list[dict[str, Any]] = field(default_factory=list)
    cursor: int = 0


@dataclass
class VectorQuerySession:
    query_id: str
    generation: str
    query: str
    db_epoch: str | None
    library_uuid: str | None
    index_kind: str
    space_id: str
    dimension: int
    filters: dict[str, Any]
    scope: list[int] | None
    allowed_doc_ids: list[int] | None
    service_info: dict[str, Any]
    coverage: dict[str, Any] | None
    query_vector: Any
    ranked_docs: list[dict[str, Any]]
    matched_docs_total: int
    scanned_units: int
    encode_ms: float
    scan_ms: float
    rank_by: str = 'document'
    search_info: dict[str, Any] = field(default_factory=dict)
    lexical_query: str = ''
    passage_groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict, repr=False)
    passages_by_doc: dict[int, _DocumentPassages] = field(init=False, repr=False)

    def __post_init__(self):
        self.passages_by_doc = ({row['docId']: _DocumentPassages() for row in self.ranked_docs}
                                if self.rank_by == 'document' else {})


def validate_rank_by(value: str) -> str:
    if value not in ('document', 'passage'):
        raise VectorSearchError('invalid_filter', '排名单位须为 document 或 passage。')
    return value


def count_result_documents(rows: list[dict[str, Any]]) -> int:
    """Passage counts refer only to distinct documents in the returned prefix."""
    return len({row['docId'] for row in rows})


class _DescKey:
    """Reverse comparison wrapper so min-heap retains smaller tie-break keys."""
    __slots__ = ('value',)

    def __init__(self, value: Any):
        self.value = value

    def __lt__(self, other: '_DescKey') -> bool:
        return self.value > other.value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _DescKey) and self.value == other.value


def _text_hash(text: str) -> str:
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()


def _isbn_key(value: str | None) -> str:
    return ''.join(ch for ch in str(value or '') if not ch.isspace() and ch != '-').upper()


def _snippet(text: str, limit: int = 240) -> str:
    compact = ' '.join((text or '').split())
    if len(compact) <= limit:
        return compact
    return compact[:limit].rstrip() + '…'


def _year_str(value: Any, label: str) -> str:
    if value is None or value == '':
        return ''
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise VectorSearchError('invalid_filter', f'{label}请输入 1–9999 年。')
    value = value.strip()
    if not value:
        return ''
    if not re.fullmatch(r'[0-9]{1,4}', value) or int(value) < 1:
        raise VectorSearchError('invalid_filter', f'{label}请输入 1–9999 年。')
    return value


def validate_filters(filters: dict[str, Any] | None = None, scope: list[int] | None = None) -> tuple[dict[str, Any], list[int] | None]:
    raw = {} if filters is None else filters
    if not isinstance(raw, dict):
        raise VectorSearchError('invalid_filter', '筛选条件格式无效。')
    if scope is not None:
        if (not isinstance(scope, list) or len(scope) > MAX_SCOPE_IDS
                or any(type(item) is not int or item < 1 for item in scope)):
            raise VectorSearchError('invalid_filter', '圈定范围无效。')
        norm_scope: list[int] | None = list(dict.fromkeys(scope))
    else:
        norm_scope = None

    for flag in ('confirmedOnly', 'unknownYearOnly'):
        if flag in raw and type(raw[flag]) is not bool:
            raise VectorSearchError('invalid_filter', '筛选开关必须是布尔值。')

    unknown_year_only = bool(raw.get('unknownYearOnly', False))
    pub_from = '' if unknown_year_only else _year_str(raw.get('pubFrom', ''), '出版年')
    pub_to = '' if unknown_year_only else _year_str(raw.get('pubTo', ''), '出版年')
    if pub_from and pub_to and int(pub_from) > int(pub_to):
        raise VectorSearchError('invalid_filter', '出版年起止年份无效，起始年不能大于结束年。')

    time_from = _year_str(raw.get('timeFrom', ''), '页面年代')
    time_to = _year_str(raw.get('timeTo', ''), '页面年代')
    if time_from and time_to and int(time_from) > int(time_to):
        raise VectorSearchError('invalid_filter', '页面年代起止年份无效，起始年不能大于结束年。')

    item_time_from = str(raw.get('itemTimeFrom') or '').strip()
    item_time_to = str(raw.get('itemTimeTo') or '').strip()
    if item_time_from or item_time_to:
        from . import item_time
        try:
            item_time.parse_item_time_filter(item_time_from, item_time_to)
        except ValueError as exc:
            raise VectorSearchError('invalid_filter', str(exc)) from exc

    isbn = str(raw.get('isbn') or '').strip()
    compact_isbn = isbn.replace('-', '').replace(' ', '')
    if compact_isbn and not re.fullmatch(r'(?:[0-9]{13}|[0-9]{9}[0-9Xx])', compact_isbn):
        raise VectorSearchError('invalid_filter', 'ISBN 格式无效。')

    doc_type = str(raw.get('docType') or '').strip()
    tag = str(raw.get('tag') or '').strip()
    if len(doc_type) > 200 or len(tag) > 200:
        raise VectorSearchError('invalid_filter', '类型或标签筛选过长。')

    metadata = {}
    for key in FIELD_COLUMNS:
        text = raw.get(key, '')
        if not isinstance(text, str) or len(text) > 500:
            raise VectorSearchError('invalid_filter', '向量检索著录条件应为 500 字以内的文本。')
        if text.strip():
            metadata[key] = text.strip()
    custom = raw.get('customConditions', [])
    if (not isinstance(custom, list) or len(custom) > 32 or any(
        not isinstance(rule, dict) or set(rule) - {'fieldId', 'op', 'value', 'min', 'max'}
        or not all(isinstance(value, str) and len(value) <= 4096 for value in rule.values())
        for rule in custom
    )):
        raise VectorSearchError('invalid_filter', '自定义字段筛选条件格式无效。')
    normalized = {
        **metadata,
        **({'customConditions': copy.deepcopy(custom)} if custom else {}),
        'docType': doc_type,
        'tag': tag,
        'isbn': isbn,
        'pubFrom': pub_from,
        'pubTo': pub_to,
        'unknownYearOnly': unknown_year_only,
        'itemTimeFrom': item_time_from,
        'itemTimeTo': item_time_to,
        'timeFrom': time_from,
        'timeTo': time_to,
        'confirmedOnly': bool(raw.get('confirmedOnly', False)),
    }
    return normalized, norm_scope


def resolve_filtered_doc_ids(conn: sqlite3.Connection, filters: dict[str, Any], scope: list[int] | None) -> list[int] | None:
    if scope == []:
        return []
    if filters.get('customConditions'):
        from .catalogue_fields import matching_ids
        try:
            matches = matching_ids(conn, filters['customConditions'])
        except (ValueError, TypeError) as exc:
            raise VectorSearchError('invalid_filter', str(exc)) from exc
        scope = sorted(matches if scope is None else matches.intersection(scope))
        if not scope:
            return []
    fields = [FieldCond(key, filters[key]) for key in FIELD_COLUMNS if filters.get(key)]
    if fields:
        scope = resolve_doc_ids(conn, DocFilter(conds=tuple(fields)), scope)
        if not scope:
            return []
    has_item_time = bool(filters.get('itemTimeFrom') or filters.get('itemTimeTo'))
    has_doc_filter = any((
        filters['docType'],
        filters['tag'],
        filters['isbn'],
        filters['pubFrom'],
        filters['pubTo'],
        filters['unknownYearOnly'],
        has_item_time,
    ))
    if scope is None and not has_doc_filter:
        return None

    item_time_allowed: set[int] | None = None
    if has_item_time:
        from . import item_time
        try:
            item_time_allowed = item_time.matching_doc_ids(
                conn,
                filters.get('itemTimeFrom', ''),
                filters.get('itemTimeTo', ''),
            )
        except ValueError as exc:
            raise VectorSearchError('invalid_filter', str(exc)) from exc
        if not item_time_allowed:
            return []

    where: list[str] = ['1=1']
    params: list[Any] = []
    if scope is not None:
        where.append('d.id IN (SELECT value FROM json_each(?))')
        params.append(json.dumps(scope))
    if item_time_allowed is not None:
        where.append('d.id IN (SELECT value FROM json_each(?))')
        params.append(json.dumps(sorted(item_time_allowed)))
    if filters['docType']:
        where.append('d.doc_type = ?')
        params.append(filters['docType'])
    if filters['tag']:
        where.append('''EXISTS(SELECT 1 FROM document_tags dt JOIN tags t ON t.id = dt.tag_id
            WHERE dt.document_id = d.id AND t.name = ?)''')
        params.append(filters['tag'])

    rows = conn.execute(
        'SELECT d.id, d.pub_year, d.isbn FROM documents d WHERE ' + ' AND '.join(where) + ' ORDER BY d.id',
        params,
    ).fetchall()

    target_isbn = _isbn_key(filters['isbn'])
    pub_from = int(filters['pubFrom']) if filters['pubFrom'] else None
    pub_to = int(filters['pubTo']) if filters['pubTo'] else None
    unknown_only = bool(filters['unknownYearOnly'])

    matched: list[int] = []
    for row in rows:
        if target_isbn and _isbn_key(row['isbn']) != target_isbn:
            continue
        if unknown_only or pub_from is not None or pub_to is not None:
            year = parse_pub_year(row['pub_year'])
            valid_year = year if year is not None and 1 <= year <= 9999 else None
            if unknown_only:
                if valid_year is not None:
                    continue
            else:
                if valid_year is None:
                    continue
                if pub_from is not None and valid_year < pub_from:
                    continue
                if pub_to is not None and valid_year > pub_to:
                    continue
        matched.append(int(row['id']))
    return matched


def _time_clause_for_chunks(filters: dict[str, Any]) -> tuple[str | None, list[Any]]:
    if not (filters['timeFrom'] or filters['timeTo'] or filters['confirmedOnly']):
        return None, []
    lo = int(filters['timeFrom'] or 1)
    hi = int(filters['timeTo'] or 9999)
    confidence = "pt.confidence = 'confirmed'" if filters['confirmedOnly'] else "pt.confidence IN ('pending', 'confirmed')"
    clause = (
        f"EXISTS(SELECT 1 FROM chunk_spans s0 WHERE s0.chunk_id = c.id) "
        f"AND NOT EXISTS(SELECT 1 FROM chunk_spans s JOIN pages p ON p.id = s.page_id "
        f"WHERE s.chunk_id = c.id AND NOT EXISTS("
        f"SELECT 1 FROM page_times pt WHERE pt.document_id = p.document_id "
        f"AND pt.scan_page_no = p.page_no AND pt.year_int <= ? "
        f"AND COALESCE(pt.year_end_int, pt.year_int) >= ? AND {confidence}))"
    )
    return clause, [hi, lo]


def _time_clause_for_pages(filters: dict[str, Any], page_alias: str = 'p') -> tuple[str | None, list[Any]]:
    if not (filters['timeFrom'] or filters['timeTo'] or filters['confirmedOnly']):
        return None, []
    lo = int(filters['timeFrom'] or 1)
    hi = int(filters['timeTo'] or 9999)
    confidence = "pt.confidence = 'confirmed'" if filters['confirmedOnly'] else "pt.confidence IN ('pending', 'confirmed')"
    clause = (
        f"EXISTS(SELECT 1 FROM page_times pt WHERE pt.document_id = {page_alias}.document_id "
        f"AND pt.scan_page_no = {page_alias}.page_no AND pt.year_int <= ? "
        f"AND COALESCE(pt.year_end_int, pt.year_int) >= ? AND {confidence})"
    )
    return clause, [hi, lo]


def _library_uuid(conn: sqlite3.Connection) -> str | None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_identity'").fetchone():
        return None
    row = conn.execute('SELECT library_uuid FROM library_identity WHERE singleton=1').fetchone()
    return str(row[0]) if row and row[0] else None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


@contextmanager
def _adopted_scope(conn: sqlite3.Connection):
    """Use the adopted edition even on a standalone or edition-preview connection."""
    if not edition_scope.available(conn):
        yield
        return
    # Desktop reader connections already have the right views on the fast path.
    installed = conn.execute("SELECT 1 FROM temp.sqlite_master WHERE name='sl_read_versions'").fetchone()
    if installed and not conn.execute('SELECT 1 FROM temp.sl_read_versions LIMIT 1').fetchone():
        yield
        return
    # The caller may next write through this same connection or be previewing a
    # different edition. Restore its temp views and selections without committing.
    conn.execute('SAVEPOINT vector_adopted')
    try:
        edition_scope.read_scope(conn)
        yield
    finally:
        conn.execute('ROLLBACK TO vector_adopted')
        conn.execute('RELEASE vector_adopted')


def _adopted_read(operation):
    @wraps(operation)
    def scoped(conn, *args, **kwargs):
        with _adopted_scope(conn):
            return operation(conn, *args, **kwargs)
    return scoped


def _resolve_index_descriptor(conn: sqlite3.Connection, root: Path) -> dict[str, Any]:
    """Read-only inspection of the library's configured vector space & service."""
    from .model_access.business import embedding_input_budget, load_library_defaults
    from .model_access.services import get_service, service_capabilities, service_protocol

    defaults = load_library_defaults(conn) if _table_exists(conn, 'library_ingestion_defaults') else {}
    space = defaults.get('index_space_id')
    index_config = defaults.get('index_config')

    if isinstance(space, str) and space.startswith('space-v3:') and isinstance(index_config, dict):
        model_id = index_config.get('model_id')
        dimension = index_config.get('dimension')
        service: dict[str, Any] | None = None
        state = 'ready'
        reason = ''
        if not model_id:
            state = 'service_disabled'
            reason = '当前索引缺少关联的向量服务，请在「设置 → 模型服务」核对后重新选择。'
        else:
            try:
                loaded = get_service(model_id)
                loaded['capabilities'] = service_capabilities(loaded)
                service = loaded
            except ModelError as exc:
                state = 'service_disabled'
                reason = str(exc)
        max_input_tokens: int | None = index_config.get('max_input_tokens')
        query_prefix_bytes = 0
        service_info: dict[str, Any] = {
            'serviceId': model_id,
            'serviceName': model_id or '',
            'provider': '',
            'protocol': '',
            'model': model_id or '',
            'dimension': dimension,
            'revision': None,
            'spaceId': space,
            'maxInputTokens': max_input_tokens,
            'queryPrefixBytes': 0,
        }
        if service is not None:
            protocol = service_protocol(service)
            prefixes = embedding_prefixes(service)
            query_prefix = str(prefixes.get('query_prefix', ''))
            query_prefix_bytes = len(query_prefix.encode('utf-8'))
            try:
                max_input_tokens = embedding_input_budget(service, index_config.get('max_input_tokens'))
            except ModelError:
                max_input_tokens = index_config.get('max_input_tokens')
            service_info = {
                'serviceId': service['id'],
                'serviceName': service.get('name') or service['model'],
                'provider': service.get('provider') or '',
                'protocol': protocol,
                'model': service['model'],
                'dimension': dimension,
                'revision': service.get('revision'),
                'spaceId': space,
                'maxInputTokens': max_input_tokens,
                'queryPrefixBytes': query_prefix_bytes,
            }
            if service.get('archived') or not service.get('enabled', True) or (service.get('legacy') or {}).get('paused'):
                state = 'service_disabled'
                reason = '当前索引对应的向量服务已停用或已归档，请先启用服务或补向量化建立新索引。'
            else:
                try:
                    candidate = chunk_index.space_id(
                        service,
                        int(dimension),
                        index_config['text_chunking'],
                        index_config.get('max_input_tokens'),
                    )
                    if candidate != space:
                        state = 'service_mismatch'
                        reason = '向量服务的模型、地址或切块编码策略已变化，不能用新查询向量检索旧索引；请恢复原配置或补向量化建立新索引。'
                except (ModelError, KeyError, TypeError, ValueError) as exc:
                    state = 'service_mismatch'
                    reason = str(exc)

        return {
            'state': state,
            'reason': reason,
            'indexKind': 'chunk',
            'spaceId': space,
            'dimension': dimension,
            'service': service_info,
            '_service_snapshot': service,
            '_embed_config': index_config,
            '_legacy_profile': None,
        }

    # Check legacy page-level vectors / legacy profile
    has_page_vectors_table = _table_exists(conn, 'page_vectors')
    legacy_row = (
        conn.execute('SELECT v.model, v.dim, COUNT(*) AS n FROM page_vectors v JOIN pages p ON p.id=v.page_id '
                     'GROUP BY v.model, v.dim ORDER BY n DESC LIMIT 1').fetchone()
        if has_page_vectors_table else None
    )

    from .config import load_config
    try:
        processing_cfg = load_config(root).get('processing', {})
    except (SystemExit, OSError, ValueError):
        processing_cfg = {}

    if isinstance(processing_cfg, dict) and processing_cfg.get('profile'):
        from .processing import resolve_profile, vector_space
        try:
            profile = resolve_profile(library=root)
            emb = profile.get('embedding')
            if isinstance(emb, dict):
                legacy_space = vector_space(emb)
                is_paused = (
                    emb.get('deployment') == 'local'
                    or emb.get('adapter') in {'fastembed', 'sentence-transformers', 'ollama-embed'}
                    or bool(profile.get('paused'))
                    or bool((profile.get('role_paused') or {}).get('embedding'))
                )
                service_info = {
                    'serviceId': profile.get('id'),
                    'serviceName': profile.get('name') or emb.get('model') or '',
                    'provider': emb.get('provider') or '',
                    'protocol': emb.get('adapter') or '',
                    'model': emb.get('model') or '',
                    'dimension': emb.get('dim'),
                    'revision': profile.get('revision'),
                    'spaceId': legacy_space,
                    'maxInputTokens': emb.get('max_tokens', 512),
                    'queryPrefixBytes': len(str(emb.get('query_prefix', '')).encode('utf-8')),
                }
                if is_paused:
                    return {
                        'state': 'legacy_paused',
                        'reason': '本库现有旧页级索引来自已暂停的本地／Ollama 模型，当前无法编码查询；请在「设置 → 模型服务」配置云端向量模型并补向量化。',
                        'indexKind': 'legacy_paused',
                        'spaceId': legacy_space,
                        'dimension': emb.get('dim'),
                        'service': service_info,
                        '_service_snapshot': None,
                        '_embed_config': None,
                        '_legacy_profile': profile,
                    }
                count = (
                    _library_vector_units(conn, 'legacy_page', legacy_space)
                    if has_page_vectors_table else 0
                )
                if count > 0:
                    return {
                        'state': 'ready',
                        'reason': '',
                        'indexKind': 'legacy_page',
                        'spaceId': legacy_space,
                        'dimension': emb.get('dim') or (legacy_row['dim'] if legacy_row else None),
                        'service': service_info,
                        '_service_snapshot': None,
                        '_embed_config': None,
                        '_legacy_profile': profile,
                    }
        except (ModelError, OSError, ValueError) as exc:
            return {
                'state': 'service_mismatch',
                'reason': str(exc),
                'indexKind': 'legacy_page' if legacy_row else 'none',
                'spaceId': legacy_row['model'] if legacy_row else None,
                'dimension': legacy_row['dim'] if legacy_row else None,
                'service': None,
                '_service_snapshot': None,
                '_embed_config': None,
                '_legacy_profile': None,
            }

    if legacy_row is not None and legacy_row['n'] > 0:
        model_name = str(legacy_row['model'] or '')
        return {
            'state': 'legacy_paused',
            'reason': f'本库仅存有旧页级向量索引（{model_name}），对应旧本地模型已暂停；请在「设置 → 模型服务」配置云端向量模型后补向量化。',
            'indexKind': 'legacy_paused',
            'spaceId': model_name,
            'dimension': int(legacy_row['dim']),
            'service': {
                'serviceId': None,
                'serviceName': model_name,
                'provider': 'legacy-local',
                'protocol': 'legacy-page',
                'model': model_name,
                'dimension': int(legacy_row['dim']),
                'revision': None,
                'spaceId': model_name,
                'maxInputTokens': 512,
                'queryPrefixBytes': 0,
            },
            '_service_snapshot': None,
            '_embed_config': None,
            '_legacy_profile': None,
        }

    return {
        'state': 'no_index',
        'reason': '本库尚未建立向量索引，请先在「设置 → 模型服务」配置向量服务并对文献执行向量化。',
        'indexKind': 'none',
        'spaceId': None,
        'dimension': None,
        'service': None,
        '_service_snapshot': None,
        '_embed_config': None,
        '_legacy_profile': None,
    }


_STATUS_PAGE_BUDGET = 2048
_STATUS_SECONDS = 1.25


def _coverage_parts(conn, allowed_doc_ids):
    scope = '' if allowed_doc_ids is None else 'WHERE d.id IN (SELECT value FROM json_each(?))'
    params = () if allowed_doc_ids is None else (json.dumps(allowed_doc_ids),)
    # The version/page-number key covers the count even for pre-maintenance libraries.
    rows = conn.execute(f"""SELECT d.id, (SELECT count(*) FROM main.pages p WHERE
            p.version_id=(SELECT id FROM main.document_versions v
                          WHERE v.document_id=d.id AND v.is_adopted=1))
        FROM documents d {scope} ORDER BY d.id""", params)
    parts, part, weight = [], [], 0
    for did, pages in rows:
        if part and weight + max(1, pages) > _STATUS_PAGE_BUDGET:
            parts.append(part)
            part, weight = [], 0
        part.append(did)
        weight += max(1, pages)
    if part:
        parts.append(part)
    return parts


def _merge_coverage(summary, part):
    # Documents are indivisible, so all page and document counts are additive.
    for key, value in part.items():
        if type(value) is int and key != 'libraryVectorUnits':
            summary[key] += value
    # A newly invalidated low ID may precede every already cached candidate.
    candidates = summary['embedCandidateIds'] + part['embedCandidateIds']
    summary['embedCandidatesTruncated'] |= part['embedCandidatesTruncated'] or len(candidates) > MAX_EMBED_ACTION_IDS
    summary['embedCandidateIds'] = sorted(candidates)[:MAX_EMBED_ACTION_IDS]
    summary['partialCoverage'] = bool((summary['coveredPages'] or summary['partialPages'])
                                      and summary['uncoveredDocs'])


def _coverage_step(conn, progress, key, index_kind, space_id, filters, allowed_doc_ids,
                   *, cache_root=None, progressive=True):
    """No open statement, SQLite transaction, vectors or OCR text survive a step."""
    from . import vector_coverage_cache
    started = time.monotonic()
    if not progress:
        reuse = None
        if cache_root is not None:
            reuse = vector_coverage_cache.prepare(conn, cache_root, key[0], index_kind, space_id,
                                                  filters, allowed_doc_ids, MAX_EMBED_ACTION_IDS)
        if reuse is not None:
            cache, pending, summary, missing_units = reuse
            if not pending:
                return summary
            parts = _coverage_parts(conn, list(pending))
            progress.update(cache=cache, pending=pending, summary=summary, missing_units=missing_units)
        else:
            if not progressive:
                return None
            parts = _coverage_parts(conn, allowed_doc_ids)
            if len(parts) <= 1:
                return None
            progress['summary'] = None
        progress.update(key=key, parts=parts, at=0, completed=0, total=sum(map(len, parts)))
    if key != progress['key']:
        raise VectorSearchError('session_stale', '核对期间资料库或检索范围已改变，请刷新向量状态。')
    while progress['at'] < len(progress['parts']):
        aggregate = progress['summary']
        batch = progress['parts'][progress['at']]
        per_doc = {} if 'cache' in progress else None
        part = _coverage_summary(conn, index_kind=index_kind, space_id=space_id, filters=filters,
                                 allowed_doc_ids=batch, per_doc=per_doc,
                                 library_units=aggregate['libraryVectorUnits'] if aggregate else None)
        if per_doc is not None:
            # Publish only whole documents. A concurrent edit changes their tokens
            # in the library transaction, so a late cache write cannot bless it.
            aggregate['libraryVectorUnits'] += vector_coverage_cache.update_units(
                conn, progress['cache'], progress['pending'], index_kind, space_id,
                [did for did in batch if did in progress['missing_units']])
            progress['cache'].save_documents(per_doc, progress['pending'])
        if aggregate is None:
            progress['summary'] = part
        else:
            _merge_coverage(aggregate, part)
        progress['at'] += 1
        progress['completed'] += len(batch)
        if progressive and time.monotonic() - started >= _STATUS_SECONDS and progress['at'] < len(progress['parts']):
            return {'coverageProgress': {'completed': progress['completed'], 'total': progress['total']}}
    return progress['summary']


def _coverage_summary(
    conn: sqlite3.Connection,
    *,
    index_kind: str,
    space_id: str | None,
    filters: dict[str, Any],
    allowed_doc_ids: list[int] | None,
    library_uuid: str | None = None,
    db_epoch: str | None = None,
    progress: dict | None = None,
    library_units: int | None = None,
    per_doc: dict[int, dict[str, Any]] | None = None,
    cache_root: Path | None = None,
) -> dict[str, Any]:
    if allowed_doc_ids == []:
        return {
            'totalDocs': 0,
            'eligiblePages': 0,
            'pendingOcrPages': 0,
            'vectorUnits': 0,
            'coveredDocs': 0,
            'coveredPages': 0,
            'partialPages': 0,
            'timeExcludedPages': 0,
            'timeExcludedDocs': 0,
            'uncoveredDocs': 0,
            'editionOnlyDocs': 0,
            'partialCoverage': False,
            'libraryVectorUnits': _library_vector_units(conn, index_kind, space_id),
            'embedCandidateIds': [],
            'embedCandidatesTruncated': False,
        }

    # The aggregate cache has neither the per-document counts nor the full
    # candidate list. A grouped read must inspect this batch even on a hit.
    cache_key = None if per_doc is not None else _coverage_cache_key(
        library_uuid, db_epoch, index_kind, space_id, filters, allowed_doc_ids)
    if cache_key is not None:
        cached = _cached_coverage(cache_key)
        if cached is not None:
            return cached
        if (progress is not None or cache_root is not None) and edition_scope.available(conn):
            # Unindexed large libraries need progressive reads. Keep the existing
            # compact SQL aggregate for large, fully indexed empty spaces.
            indexed_empty = (not space_id and allowed_doc_ids is None
                             and not _time_clause_for_pages(filters, 'p')[0]
                             and conn.execute("SELECT 1 FROM main.sqlite_master WHERE name='idx_pages_eligible'").fetchone())
            if cache_root is not None or not indexed_empty:
                step = _coverage_step(conn, progress if progress is not None else {}, cache_key,
                                      index_kind, space_id, filters, allowed_doc_ids,
                                      cache_root=cache_root, progressive=progress is not None)
                if step is not None:
                    if 'coverageProgress' not in step:
                        with _COVERAGE_CACHE_LOCK:
                            _COVERAGE_CACHE[cache_key] = copy.deepcopy(step)
                            while len(_COVERAGE_CACHE) > _COVERAGE_CACHE_LIMIT:
                                _COVERAGE_CACHE.popitem(last=False)
                    return step

    doc_where = ' WHERE d.id IN (SELECT value FROM json_each(?))' if allowed_doc_ids is not None else ''
    doc_params: tuple[Any, ...] = (json.dumps(allowed_doc_ids),) if allowed_doc_ids is not None else ()
    by_doc: dict[int, dict[str, Any]] = {}
    if per_doc is None:
        total_docs = conn.execute('SELECT COUNT(*) FROM documents d' + doc_where, doc_params).fetchone()[0]
    else:
        # Include documents with no pages or no eligible text. Publish the
        # collected rows only after the whole batch has been checked.
        for (did,) in conn.execute('SELECT d.id FROM documents d' + doc_where + ' ORDER BY d.id', doc_params):
            by_doc[did] = dict(totalDocs=1, eligiblePages=0, pendingOcrPages=0, vectorUnits=0,
                               coveredPages=0, partialPages=0, timeExcludedPages=0)
        total_docs = len(by_doc)

    def count_units(source, params, owner, field):
        if per_doc is None:
            return conn.execute(f'SELECT COUNT(*) {source}', params).fetchone()[0]
        total = 0
        for did, count in conn.execute(f'SELECT {owner}, COUNT(*) {source} GROUP BY {owner}', params):
            by_doc[did][field] = count
            total += count
        return total

    page_where = ['1=1']
    page_params: list[Any] = []
    if allowed_doc_ids is not None:
        page_where.append('p.document_id IN (SELECT value FROM json_each(?))')
        page_params.append(json.dumps(allowed_doc_ids))
    page_time, page_time_params = _time_clause_for_pages(filters, 'p')
    if page_time:
        page_where.append(page_time)
        page_params.extend(page_time_params)
    page_sql_where = ' AND '.join(page_where)
    # The status column follows the large OCR columns in older libraries.
    # Drive the read from the compact version/status key where available.
    indexed_status = not page_time and edition_scope.available(conn) and conn.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='index' AND name='idx_pages_meta'"
    ).fetchone()
    if indexed_status:
        meta_from = ("main.document_versions dv CROSS JOIN main.pages m INDEXED BY idx_pages_meta "
                     "ON m.version_id=dv.id")
        meta_where = "dv.is_adopted=1"
        if allowed_doc_ids is not None:
            meta_where += " AND dv.document_id IN (SELECT value FROM json_each(?))"
        pending_ocr_pages = count_units(
            f"FROM {meta_from} WHERE {meta_where} AND m.ocr_status IS NOT 'done'",
            doc_params, 'dv.document_id', 'pendingOcrPages')
    else:
        pending_ocr_pages = count_units(
            f"FROM pages p WHERE {page_sql_where} AND p.ocr_status IS NOT 'done'",
            page_params, 'p.document_id', 'pendingOcrPages')

    vector_units = 0
    span_rows = ()
    chunk_time: str | None = None
    if space_id and index_kind == 'chunk' and chunk_index.available(conn):
        where = ['v.space_id = ?', 'cs.space_id = v.space_id', "c.state = 'active'", 'length(v.vec)=v.dim*4']
        params: list[Any] = [space_id]
        source = _chunk_source(scoped=allowed_doc_ids is not None)
        if allowed_doc_ids is not None:
            # Start with the changed documents' adopted versions. Otherwise
            # SQLite may scan every set in the space for each small batch.
            if conn.execute("""SELECT 1 FROM main.sqlite_master WHERE type='index'
                               AND tbl_name='text_chunk_sets' AND name='vector_sets_version_space'""").fetchone():
                source = """FROM main.document_versions dv
                    CROSS JOIN main.text_chunk_sets cs INDEXED BY vector_sets_version_space
                      ON cs.version_id=dv.id AND cs.document_id=dv.document_id
                    CROSS JOIN text_chunks c ON c.set_id=cs.id
                    CROSS JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=cs.space_id"""
                where.append('dv.is_adopted=1 AND dv.document_id IN (SELECT value FROM json_each(?))')
            else:
                where.append('cs.document_id IN (SELECT value FROM json_each(?))')
            params.append(json.dumps(allowed_doc_ids))
        chunk_time, chunk_time_params = _time_clause_for_chunks(filters)
        if chunk_time:
            where.append(chunk_time)
            params.extend(chunk_time_params)
        joined = ' AND '.join(where)
        vector_units = count_units(f'{source} WHERE {joined}', params, 'cs.document_id', 'vectorUnits')
        if vector_units > 0:
            span_rows = conn.execute(
                f"""SELECT s.page_id, s.page_start, s.page_end, s.page_text_hash
                    {source}
                    JOIN chunk_spans s ON s.chunk_id = c.id
                    WHERE {joined} ORDER BY s.page_id, s.page_start""",
                params,
            )
    elif space_id and index_kind in {'legacy_page', 'legacy_paused'} and _table_exists(conn, 'page_vectors'):
        where = ['v.model = ?', "p.ocr_status = 'done'"]
        params = [space_id]
        if allowed_doc_ids is not None:
            where.append('p.document_id IN (SELECT value FROM json_each(?))')
            params.append(json.dumps(allowed_doc_ids))
        if page_time:
            where.append(page_time)
            params.extend(page_time_params)
        joined = ' AND '.join(where)
        # For one changed document use the page/model key, not all vectors of this model.
        source = ('FROM pages p CROSS JOIN page_vectors v ON v.page_id=p.id'
                  if allowed_doc_ids is not None else 'FROM page_vectors v JOIN pages p ON p.id=v.page_id')
        source += f' WHERE {joined}'
        vector_units = count_units(source, params, 'p.document_id', 'vectorUnits')
        span_rows = conn.execute(f'SELECT v.page_id {source} ORDER BY v.page_id', params)

    # With no vectors, the partial index stores exactly the nonblank done
    # pages. Group by document so fileless and attachment-only bodies retain
    # the same edition-embed restrictions as the span-validation path below.
    eligible_index = vector_units == 0 and conn.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='index' AND name='idx_pages_eligible'").fetchone()
    if (vector_units == 0 and not chunk_time and not page_time and
            ((per_doc is not None and eligible_index) or
             (per_doc is None and total_docs > MAX_EMBED_ACTION_IDS and (not indexed_status or eligible_index)))):
        from .db import NONBLANK_TEXT
        source = "pages p"
        if per_doc is not None:
            source = ("main.document_versions v CROSS JOIN main.pages p INDEXED BY idx_pages_eligible "
                      "ON p.version_id=v.id AND p.document_id=v.document_id")
            page_sql_where = "v.is_adopted=1 AND v.document_id IN (SELECT value FROM json_each(?))"
        elif eligible_index:
            source = ("main.pages p INDEXED BY idx_pages_eligible "
                      "JOIN main.document_versions v ON v.id=p.version_id AND v.is_adopted=1")
        eligible_pages = uncovered_docs = edition_count = 0
        cand_ids = []
        for did, n, edition_only in conn.execute(
            f"""SELECT p.document_id,COUNT(*),MAX(f.role IS NULL OR f.role='attachment')
                FROM {source}
                LEFT JOIN files f ON f.id=p.source_file_id AND f.document_id=p.document_id
                WHERE {page_sql_where} AND p.ocr_status='done' AND {NONBLANK_TEXT}
                GROUP BY p.document_id ORDER BY p.document_id""", page_params,
        ):
            eligible_pages += n
            uncovered_docs += 1
            if per_doc is not None:
                by_doc[did]['eligiblePages'] = n
                by_doc[did]['editionOnlyDocs'] = int(edition_only)
            if edition_only:
                edition_count += 1
            elif len(cand_ids) < MAX_EMBED_ACTION_IDS:
                cand_ids.append(did)
        if per_doc is not None:
            for did, doc in by_doc.items():
                document_only = doc.setdefault('editionOnlyDocs', 0)
                doc.update(coveredDocs=0, uncoveredDocs=int(doc['eligiblePages'] > 0),
                           timeExcludedDocs=0, partialCoverage=False, libraryVectorUnits=0,
                           embedCandidateIds=[did] if doc['eligiblePages'] and not document_only else [],
                           embedCandidatesTruncated=False)
            per_doc.update(by_doc)
        summary = {
            'totalDocs': total_docs,
            'eligiblePages': eligible_pages,
            'pendingOcrPages': pending_ocr_pages,
            'vectorUnits': 0,
            'coveredDocs': 0,
            'coveredPages': 0,
            'partialPages': 0,
            'timeExcludedPages': 0,
            'timeExcludedDocs': 0,
            'uncoveredDocs': uncovered_docs,
            'editionOnlyDocs': edition_count,
            'partialCoverage': False,
            'libraryVectorUnits': library_units if library_units is not None else _library_vector_units(conn, index_kind, space_id),
            'embedCandidateIds': cand_ids,
            'embedCandidatesTruncated': uncovered_docs - edition_count > MAX_EMBED_ACTION_IDS,
        }
        if cache_key is not None:
            with _COVERAGE_CACHE_LOCK:
                _COVERAGE_CACHE[cache_key] = copy.deepcopy(summary)
                _COVERAGE_CACHE.move_to_end(cache_key)
                while len(_COVERAGE_CACHE) > _COVERAGE_CACHE_LIMIT:
                    _COVERAGE_CACHE.popitem(last=False)
        return summary

    # Merge the two ordered cursors. Keep just the current page's OCR in memory
    # and use the same Unicode whitespace boundaries as chunk creation.
    span_groups = groupby(span_rows, itemgetter('page_id'))
    span_page, spans = next(span_groups, (None, ()))
    docs_with_eligible: set[int] = set()
    incomplete_docs: set[int] = set()
    needs_embed_docs: set[int] = set()
    time_excluded_docs: set[int] = set()
    edition_only_docs: set[int] = set()
    incomplete_pages: list[tuple[int, int, int, int, str]] = []
    eligible_pages = covered_pages = partial_pages = time_excluded_pages = 0
    page_source = (f"{meta_from} CROSS JOIN main.pages p ON p.id=m.id" if indexed_status else 'pages p')
    where_done = f"{meta_where} AND m.ocr_status='done'" if indexed_status else f"{page_sql_where} AND p.ocr_status='done'"
    # Sorting all OCR texts is unnecessary when the ordered span cursor is empty.
    order = 'ORDER BY p.id' if vector_units else ''
    for page in conn.execute(
        f"""SELECT p.id, p.document_id, p.ocr_text, f.role FROM {page_source}
            LEFT JOIN files f ON f.id=p.source_file_id AND f.document_id=p.document_id
            WHERE {where_done} {order}""",
        page_params,
    ):
        raw = page['ocr_text'] or ''
        left, right = len(raw) - len(raw.lstrip()), len(raw.rstrip())
        if right <= left:
            continue
        eligible_pages += 1
        did = int(page['document_id'])
        if per_doc is not None:
            by_doc[did]['eligiblePages'] += 1
        docs_with_eligible.add(did)
        while span_page is not None and span_page < page['id']:
            span_page, spans = next(span_groups, (None, ()))
        covered = 0
        digest = ''
        if span_page == page['id']:
            if index_kind == 'chunk':
                digest, end = _text_hash(raw), left
                for span in spans:
                    if span['page_text_hash'] == digest:
                        stop = min(right, span['page_end'])
                        covered += max(0, stop - max(end, span['page_start']))
                        end = max(end, stop)
            else:
                covered = right - left
        if covered == right - left:
            covered_pages += 1
            if per_doc is not None:
                by_doc[did]['coveredPages'] += 1
        else:
            incomplete_docs.add(did)
            # Batch supplement jobs are bound to original files. Handwritten
            # text and OCR of an attached scan must use edition-embed instead.
            is_edition_only = page['role'] in {None, 'attachment'}
            if is_edition_only:
                edition_only_docs.add(did)
            if covered:
                partial_pages += 1
                if per_doc is not None:
                    by_doc[did]['partialPages'] += 1
            if chunk_time and space_id and index_kind == 'chunk':
                incomplete_pages.append((int(page['id']), did, left, right, digest or _text_hash(raw)))
            else:
                needs_embed_docs.add(did)

    # CORE-VECTOR-014: Separate pages that are validly vectorized in the current space
    # from pages genuinely missing vectors when a cross-page date filter excludes a chunk.
    if incomplete_pages and chunk_time and space_id and index_kind == 'chunk':
        inc_ids = [item[0] for item in incomplete_pages]
        all_spans_by_page: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for srow in conn.execute(
            """SELECT s.page_id, s.page_start, s.page_end, s.page_text_hash
               FROM chunk_vectors v
               JOIN text_chunks c ON c.id = v.chunk_id
               JOIN chunk_spans s ON s.chunk_id = c.id
               WHERE v.space_id = ? AND c.state = 'active'
                 AND s.page_id IN (SELECT value FROM json_each(?))
               ORDER BY s.page_id, s.page_start""",
            (space_id, json.dumps(inc_ids)),
        ):
            all_spans_by_page[int(srow['page_id'])].append(srow)
        for pid, did, left, right, digest in incomplete_pages:
            end, total_cov = left, 0
            for span in all_spans_by_page.get(pid, ()):
                if span['page_text_hash'] == digest:
                    stop = min(right, int(span['page_end']))
                    total_cov += max(0, stop - max(end, int(span['page_start'])))
                    end = max(end, stop)
            if total_cov == right - left:
                time_excluded_pages += 1
                time_excluded_docs.add(did)
                if per_doc is not None:
                    by_doc[did]['timeExcludedPages'] += 1
            else:
                needs_embed_docs.add(did)

    covered_docs = len(docs_with_eligible) - len(incomplete_docs)
    time_excluded_only_docs = time_excluded_docs - needs_embed_docs
    if per_doc is not None:
        for did, doc in by_doc.items():
            doc.update(
                coveredDocs=int(did in docs_with_eligible and did not in incomplete_docs),
                uncoveredDocs=int(did in incomplete_docs),
                editionOnlyDocs=int(did in edition_only_docs),
                timeExcludedDocs=int(did in time_excluded_only_docs),
                partialCoverage=bool(did in incomplete_docs and (doc['coveredPages'] or doc['partialPages'])),
                libraryVectorUnits=0,
                embedCandidateIds=[did] if did in needs_embed_docs and did not in edition_only_docs else [],
                embedCandidatesTruncated=False,
            )
        per_doc.update(by_doc)
    missing_docs = sorted(needs_embed_docs - edition_only_docs)
    embed_candidates_truncated = len(missing_docs) > MAX_EMBED_ACTION_IDS
    embed_candidate_ids = missing_docs[:MAX_EMBED_ACTION_IDS]

    has_any_coverage = (covered_pages + partial_pages) > 0
    partial_coverage = bool(
        has_any_coverage and (
            partial_pages > 0
            or covered_pages < eligible_pages
            or len(incomplete_docs) > 0
        )
    )

    summary = {
        'totalDocs': int(total_docs),
        'eligiblePages': eligible_pages,
        'pendingOcrPages': pending_ocr_pages,
        'vectorUnits': vector_units,
        'coveredDocs': covered_docs,
        'coveredPages': covered_pages,
        'partialPages': partial_pages,
        'timeExcludedPages': time_excluded_pages,
        'timeExcludedDocs': len(time_excluded_only_docs),
        'uncoveredDocs': len(incomplete_docs),
        'editionOnlyDocs': len(edition_only_docs),
        'partialCoverage': partial_coverage,
        'libraryVectorUnits': library_units if library_units is not None else _library_vector_units(conn, index_kind, space_id),
        'embedCandidateIds': embed_candidate_ids,
        'embedCandidatesTruncated': embed_candidates_truncated,
    }
    if cache_key is not None:
        with _COVERAGE_CACHE_LOCK:
            _COVERAGE_CACHE[cache_key] = copy.deepcopy(summary)
            _COVERAGE_CACHE.move_to_end(cache_key)
            while len(_COVERAGE_CACHE) > _COVERAGE_CACHE_LIMIT:
                _COVERAGE_CACHE.popitem(last=False)
    return summary


def _library_vector_units(conn: sqlite3.Connection, index_kind: str, space_id: str | None) -> int:
    if not space_id:
        return 0
    if index_kind == 'chunk' and chunk_index.available(conn):
        from .vector_acceleration import published_unit_count
        count = published_unit_count(conn, space_id)
        if count is not None:
            return count
        return int(conn.execute(
            "SELECT COUNT(*) FROM chunk_vectors v JOIN text_chunks c ON c.id = v.chunk_id "
            "JOIN text_chunk_sets cs ON cs.id = c.set_id "
            "WHERE v.space_id = ? AND c.state = 'active'",
            (space_id,),
        ).fetchone()[0] or 0)
    if index_kind in {'legacy_page', 'legacy_paused'} and _table_exists(conn, 'page_vectors'):
        return int(conn.execute(
            'SELECT COUNT(*) FROM page_vectors v JOIN pages p ON p.id=v.page_id WHERE v.model = ?',
            (space_id,),
        ).fetchone()[0] or 0)
    return 0


def _probe_chunk_scope(conn, descriptor, filters, allowed):
    """Validate a candidate before encoding without walking every uncovered page.

    A cache miss is not permission to send a query to an empty, stale-only or
    time-excluded scope. Validate all source pages of each candidate until
    one matches. Never cache this existence check as a coverage summary.
    """
    space = descriptor['spaceId']
    if not chunk_index.available(conn):
        return 'no_index'
    source = _chunk_source(scoped=allowed is not None)
    where = ["cs.space_id = ?", "c.state = 'active'", "v.dim = ?", "length(v.vec) = 4*v.dim"]
    params = [space, descriptor['dimension']]
    if allowed is not None:
        where.append('cs.document_id IN (SELECT value FROM json_each(?))')
        params.append(json.dumps(allowed))
    time_clause, time_args = _time_clause_for_chunks(filters)
    if time_clause:
        where.append(time_clause)
        params.extend(time_args)
    if allowed != []:
        sql = 'SELECT c.id ' + source + 'WHERE ' + ' AND '.join(where)
        for (cid,) in conn.execute(sql, params):
            pages = {}
            passage = _load_valid_chunk_passage(conn, cid, 0., doc_uuid='', library_uuid=None, page_cache=pages)
            if passage is None:
                continue
            for span in passage['spans']:
                raw = pages[span['pageId']]['text']
                if any(raw[r['start']:r['end']].strip() for r in span['ranges']):
                    return 'ready'
    exists = conn.execute("SELECT 1 " + _chunk_source(scoped=False) +
                          "WHERE cs.space_id=? AND c.state='active' LIMIT 1", (space,)).fetchone()
    return 'no_vectors_in_scope' if exists else 'no_index'


def inspect_vector_status(
    library: str | Path,
    filters: dict[str, Any] | None = None,
    scope: list[int] | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    db_epoch: str | None = None,
    progress: dict | None = None,
    query_preflight: bool = False,
    persist_coverage: bool = False,
) -> dict[str, Any]:
    """Read-only local vector readiness & coverage status; never calls network."""
    norm_filters, norm_scope = validate_filters(filters, scope)
    root = Path(library)
    connection = closing(connect(root / LIB_DB_NAME)) if conn is None else nullcontext(conn)
    with connection as conn, _adopted_scope(conn):
        descriptor = _resolve_index_descriptor(conn, root)
        library_uuid = _library_uuid(conn)
        allowed = resolve_filtered_doc_ids(conn, norm_filters, norm_scope)
        state = descriptor['state']
        reason = descriptor['reason']
        kind, space = descriptor['indexKind'], descriptor['spaceId']
        if query_preflight and kind in {'chunk', 'none'}:
            coverage = _cached_coverage(_coverage_cache_key(library_uuid, db_epoch, kind, space, norm_filters, allowed))
        else:
            coverage = _coverage_summary(
                conn, index_kind=kind, space_id=space, filters=norm_filters, allowed_doc_ids=allowed,
                library_uuid=library_uuid, db_epoch=db_epoch, progress=progress,
                cache_root=root if persist_coverage else None,
            )
            if 'coverageProgress' in coverage:
                # A confirmed query target can be used while the exact census
                # continues. Do not expose any incomplete counts or batch IDs.
                if progress is not None and kind == 'chunk' and state == 'ready':
                    if 'queryable' not in progress:
                        progress['queryable'] = _probe_chunk_scope(conn, descriptor, norm_filters, allowed) == 'ready'
                    if progress['queryable']:
                        coverage['queryBinding'] = {'spaceId': space, 'service': descriptor['service']}
                return coverage
        probe = None
        if state == 'ready' and coverage is None and norm_scope != []:
            probe = _probe_chunk_scope(conn, descriptor, norm_filters, allowed)
        if state == 'ready' and (probe == 'no_index' or (coverage is not None and not coverage['libraryVectorUnits'])):
            state = 'no_index'
            reason = '本库尚未生成该向量空间的有效索引，请先对文献执行向量化。'
        elif state == 'ready' and norm_scope == []:
            state = 'scope_empty'
            reason = '当前圈定范围为空，未向模型发送查询。'
        elif state == 'ready' and (probe == 'no_vectors_in_scope' or (
                coverage is not None and not (coverage['coveredPages'] or coverage['partialPages']))):
            state = 'no_vectors_in_scope'
            if coverage and coverage.get('timeExcludedPages') and not coverage['embedCandidateIds'] and not coverage['embedCandidatesTruncated']:
                reason = '当前页面年代范围内的已向量化正文均落在跨页片段中，且同片其他页不满足年代条件；未纳入本次检索，无需重复补向量化。'
            else:
                reason = '当前筛选范围内没有已向量化的有效片段，请调整范围或先补向量化。'

        return {
            'state': state,
            'reason': reason,
            'indexKind': descriptor['indexKind'],
            'spaceId': descriptor['spaceId'],
            'dimension': descriptor['dimension'],
            'service': descriptor['service'],
            'coverage': coverage,
            'scopeEmpty': norm_scope == [],
            'libraryUuid': library_uuid,
            'dbEpoch': db_epoch,
            '_descriptor': descriptor,
            '_allowed_doc_ids': allowed,
            '_filters': norm_filters,
            '_scope': norm_scope,
        }


def public_status(status: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in status.items() if not key.startswith('_')}


def prepare_vector_query(
    conn: sqlite3.Connection,
    library: str | Path,
    query: str,
    *,
    filters: dict[str, Any] | None = None,
    scope: list[int] | None = None,
    expected_space_id: str | None = None,
    expected_service_id: str | None = None,
    expected_service_revision: str | None = None,
    require_service_binding: bool = False,
    db_epoch: str | None = None,
    query_preflight: bool = False,
) -> PreparedVectorQuery:
    if not isinstance(query, str) or not query.strip():
        raise VectorSearchError('empty_query', '请输入要检索的自然语言问题。')
    cleaned = query.strip()
    if len(cleaned) > MAX_QUERY_CHARS:
        raise VectorSearchError('query_too_long', f'查询内容过长（超过 {MAX_QUERY_CHARS} 字符），请缩短查询；不会截断查询。')

    full = inspect_vector_status(library, filters, scope, conn=conn, db_epoch=db_epoch, query_preflight=query_preflight)
    descriptor = full['_descriptor']
    norm_filters = full['_filters']
    norm_scope = full['_scope']
    allowed = full['_allowed_doc_ids']
    state = full['state']

    if norm_scope == []:
        return PreparedVectorQuery(
            query=cleaned,
            filters=norm_filters,
            scope=norm_scope,
            allowed_doc_ids=[],
            status=public_status(full),
            index_kind=descriptor['indexKind'],
            space_id=descriptor['spaceId'],
            dimension=descriptor['dimension'],
            service_snapshot=descriptor['_service_snapshot'],
            embed_config=descriptor['_embed_config'],
            legacy_profile=descriptor['_legacy_profile'],
            library_uuid=full['libraryUuid'],
            db_epoch=db_epoch,
            short_circuit_empty=True,
            empty_reason='scope_empty',
        )

    service_info = full['service'] or {}
    if require_service_binding and state == 'ready':
        if not expected_space_id:
            raise VectorSearchError('service_mismatch', '请先刷新并确认当前向量服务后再发起检索。')
        if descriptor['indexKind'] == 'chunk' and (not expected_service_id or not expected_service_revision):
            raise VectorSearchError('service_mismatch', '请先确认当前向量服务配置后再发起检索。')
    if expected_space_id is not None and descriptor['spaceId'] != expected_space_id:
        raise VectorSearchError('service_mismatch', '当前资料库的向量索引空间已变化，请刷新向量状态后再检索。')
    if expected_service_id is not None and service_info.get('serviceId') != expected_service_id:
        raise VectorSearchError('service_mismatch', '当前向量服务配置已变化，请刷新向量状态后再检索。')
    if expected_service_revision is not None and service_info.get('revision') != expected_service_revision:
        raise VectorSearchError('service_mismatch', '向量服务连接配置已更新，请刷新向量状态确认后再检索。')

    if state in {'no_index', 'legacy_paused', 'service_disabled', 'service_mismatch'}:
        raise VectorSearchError(state, full['reason'], details={'status': public_status(full)})

    # Enforce query input byte budget locally BEFORE touching the network.
    max_tokens = service_info.get('maxInputTokens')
    prefix_bytes = int(service_info.get('queryPrefixBytes') or 0)
    normalized = normalize(cleaned)
    if max_tokens is not None and len(normalized.encode('utf-8')) + prefix_bytes + 16 > int(max_tokens):
        raise VectorSearchError(
            'query_too_long',
            '查询超出所选向量模型输入预算，请缩短查询；不会截断查询。',
            details={'maxInputTokens': int(max_tokens)},
        )

    if state == 'no_vectors_in_scope' or (full['coverage'] is not None and full['coverage']['vectorUnits'] == 0):
        return PreparedVectorQuery(
            query=cleaned,
            filters=norm_filters,
            scope=norm_scope,
            allowed_doc_ids=allowed,
            status=public_status(full),
            index_kind=descriptor['indexKind'],
            space_id=descriptor['spaceId'],
            dimension=descriptor['dimension'],
            service_snapshot=descriptor['_service_snapshot'],
            embed_config=descriptor['_embed_config'],
            legacy_profile=descriptor['_legacy_profile'],
            library_uuid=full['libraryUuid'],
            db_epoch=db_epoch,
            short_circuit_empty=True,
            empty_reason='no_vectors_in_scope',
        )

    return PreparedVectorQuery(
        query=cleaned,
        filters=norm_filters,
        scope=norm_scope,
        allowed_doc_ids=allowed,
        status=public_status(full),
        index_kind=descriptor['indexKind'],
        space_id=descriptor['spaceId'],
        dimension=descriptor['dimension'],
        service_snapshot=descriptor['_service_snapshot'],
        embed_config=descriptor['_embed_config'],
        legacy_profile=descriptor['_legacy_profile'],
        library_uuid=full['libraryUuid'],
        db_epoch=db_epoch,
    )


def _classify_model_error(exc: Exception) -> VectorSearchError:
    from .model_access.cloud_protocols import NativeAPIError, ProtocolHTTPError

    if isinstance(exc, VectorSearchError):
        return exc
    if isinstance(exc, ProcessingCancelled):
        return VectorSearchError('cancelled', '向量检索已取消。')
    if isinstance(exc, ProtocolHTTPError):
        # service_blocked governs batch submission, not authentication.
        if exc.status in {401, 403}:
            return VectorSearchError('auth_error', str(exc), details={'status': exc.status, 'code': exc.code})
        if exc.status == 404:
            return VectorSearchError('endpoint_error', '未找到向量接口（HTTP 404）。请核对模型服务地址和协议。',
                                     details={'status': exc.status, 'code': exc.code})
        if exc.status == 429:
            return VectorSearchError('rate_limited', str(exc), details={'status': exc.status, 'code': exc.code})
        if exc.network == 'SSLError':
            return VectorSearchError('network_error', str(exc),
                                     details={'network': exc.network, 'tls': exc.tls_failure or 'unknown'})
        return VectorSearchError('network_error', str(exc), details={'status': exc.status, 'network': exc.network})
    if isinstance(exc, NativeAPIError):
        if exc.code in {'401', '403', 'InvalidApiKey', 'AuthenticationError', 'AccessDenied', 'Unauthorized', 'Forbidden', 'invalid_api_key', 'permission_denied'}:
            return VectorSearchError('auth_error', str(exc), details={'code': exc.code})
        if exc.code in {'10007', 'ModelNotFound', 'model_not_found'}:
            return VectorSearchError('model_error', '模型服务未找到所选向量模型，请核对模型名称和服务地域。', details={'code': exc.code})
        if exc.code in {'429', '12001', '12002', 'RateLimitExceeded', 'QuotaExceeded', 'InsufficientQuota', 'TooManyRequests', 'Throttling', 'rate_limit_exceeded'}:
            return VectorSearchError('rate_limited', str(exc), details={'code': exc.code})
        return VectorSearchError('model_error', str(exc), details={'code': exc.code})
    message = str(exc) or '向量编码失败。'
    if '输入预算' in message or '输入上限' in message:
        return VectorSearchError('query_too_long', message)
    if '凭据' in message or '密钥' in message:
        return VectorSearchError('auth_error', message)
    return VectorSearchError('network_error', message)


def _build_interactive_embedder(prepared: PreparedVectorQuery, timeout: float):
    if prepared.index_kind == 'chunk':
        assert prepared.service_snapshot is not None and prepared.embed_config is not None
        embedder = chunk_index.ChunkEmbedder(prepared.service_snapshot, prepared.embed_config)
        http = getattr(getattr(embedder, 'raw_provider', None), 'http', None)
        if http is not None:
            http.retries = 0
            http.timeout = min(float(timeout), float(getattr(http, 'timeout', timeout)))
        return embedder
    if prepared.index_kind == 'legacy_page' and prepared.legacy_profile is not None:
        from .processing import create_embedder
        profile = json.loads(json.dumps(prepared.legacy_profile))
        emb = profile.get('embedding')
        if isinstance(emb, dict):
            emb['retries'] = 0
            emb['timeout'] = min(float(timeout), float(emb.get('timeout', timeout)))
        return create_embedder(profile)
    raise VectorSearchError('no_index', '当前资料库没有可用的向量模型。')


def encode_query_vector(
    prepared: PreparedVectorQuery,
    *,
    embedder: Any = None,
    embedder_factory=None,
    cancel_event=None,
    timeout: float = INTERACTIVE_TIMEOUT_SECONDS,
) -> tuple[Any, float]:
    """Encode the query text outside any SQLite read transaction."""
    import numpy as np
    if cancel_event is not None and cancel_event.is_set():
        raise VectorSearchError('cancelled', '向量检索已取消。')

    owned = False
    if embedder is None:
        if embedder_factory is not None:
            embedder = embedder_factory(prepared)
        else:
            embedder = _build_interactive_embedder(prepared, timeout)
        owned = True

    if cancel_event is not None and hasattr(embedder, 'set_cancel'):
        embedder.set_cancel(cancel_event.is_set)

    started = time.perf_counter()
    try:
        if getattr(embedder, 'is_chunk_embedder', False):
            raw_vec = embedder.embed_query(prepared.query)
        else:
            raw_vec = embedder.embed_query(normalize(prepared.query))
    except Exception as exc:
        if cancel_event is not None and cancel_event.is_set():
            raise VectorSearchError('cancelled', '向量检索已取消。') from None
        raise _classify_model_error(exc) from None
    finally:
        if owned and hasattr(embedder, 'close'):
            try:
                embedder.close()
            except Exception:
                pass

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if cancel_event is not None and cancel_event.is_set():
        raise VectorSearchError('cancelled', '向量检索已取消。')

    vec = np.asarray(raw_vec, dtype=np.float32).reshape(-1)
    if prepared.dimension is not None and vec.shape[0] != int(prepared.dimension):
        raise VectorSearchError(
            'service_mismatch',
            f'模型返回的查询向量维度（{vec.shape[0]}）与索引维度（{prepared.dimension}）不一致。',
        )
    if not np.all(np.isfinite(vec)):
        raise VectorSearchError('model_error', '模型返回了无效的查询向量。')
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm <= 1e-12:
        raise VectorSearchError('model_error', '模型返回了零向量或无效查询向量。')
    if abs(norm - 1.0) > 1e-3:
        vec = (vec / norm).astype(np.float32)
    return vec, elapsed_ms


def _check_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise VectorSearchError('cancelled', '向量检索已取消。')


def _page_info_lookup(conn: sqlite3.Connection, page_ids: list[int], cache: dict[int, dict[str, Any]]) -> None:
    missing = [pid for pid in page_ids if pid not in cache]
    if not missing:
        return
    for row in conn.execute(
        """SELECT p.id, p.uuid, p.document_id, p.page_no, p.source_file_id, p.ocr_status, p.ocr_text,
                  l.book_page_label
           FROM pages p
           LEFT JOIN page_labels l ON l.document_id = p.document_id AND l.scan_page_no = p.page_no
           WHERE p.id IN (SELECT value FROM json_each(?))""",
        (json.dumps(missing),),
    ):
        text = row['ocr_text'] or ''
        cache[int(row['id'])] = {
            'pageId': int(row['id']),
            'pageUuid': row['uuid'] or '',
            'docId': int(row['document_id']),
            'pageNo': int(row['page_no']),
            'sourceFileId': row['source_file_id'],
            'ocrStatus': row['ocr_status'],
            'text': text,
            'textVersion': _text_hash(text),
            'bookPageLabel': row['book_page_label'],
        }


def _load_valid_chunk_passage(
    conn: sqlite3.Connection,
    chunk_id: str,
    score: float,
    *,
    doc_uuid: str,
    library_uuid: str | None,
    page_cache: dict[int, dict[str, Any]],
) -> dict[str, Any] | None:
    chunk_row = conn.execute(
        'SELECT c.id, c.text, cs.document_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id = c.set_id WHERE c.id = ?',
        (chunk_id,),
    ).fetchone()
    if chunk_row is None:
        return None
    span_rows = conn.execute(
        'SELECT page_id, page_start, page_end, chunk_start, chunk_end, page_text_hash, ordinal '
        'FROM chunk_spans WHERE chunk_id = ? ORDER BY ordinal',
        (chunk_id,),
    ).fetchall()
    if not span_rows:
        return None

    text = chunk_row['text'] or ''
    _page_info_lookup(conn, [int(s['page_id']) for s in span_rows], page_cache)
    spans: list[dict[str, Any]] = []
    for span in span_rows:
        pid = int(span['page_id'])
        info = page_cache.get(pid)
        if info is None or info['ocrStatus'] != 'done' or info['textVersion'] != span['page_text_hash']:
            return None
        start, end = int(span['page_start']), int(span['page_end'])
        left, right = int(span['chunk_start']), int(span['chunk_end'])
        # A valid page hash alone does not guarantee the cited offsets still
        # describe this block. Never rank or fold a misaligned source range.
        if (info['docId'] != chunk_row['document_id']
                or not 0 <= start < end <= len(info['text'])
                or not 0 <= left < right <= len(text)
                or info['text'][start:end] != text[left:right]):
            return None
        spans.append({
            'libraryUuid': library_uuid or '',
            'documentUuid': doc_uuid,
            'pageUuid': info['pageUuid'],
            'docId': info['docId'],
            'pageId': pid,
            'pageNo': info['pageNo'],
            'bookPageLabel': info['bookPageLabel'],
            'sourceFileId': info['sourceFileId'],
            'textVersion': info['textVersion'],
            'ranges': [{'start': start, 'end': end}],
        })

    primary = spans[0]
    excerpt = _snippet(text)
    return {
        'chunkId': chunk_id,
        'granularity': 'chunk',
        'score': float(score),
        # CORE-VECTOR-005: Always keep RPC excerpt bounded; full text is loaded via reader.page.
        'text': excerpt,
        'snippet': excerpt,
        'pageNo': primary['pageNo'],
        'bookPageLabel': primary['bookPageLabel'],
        'pageNos': sorted({s['pageNo'] for s in spans}),
        'spans': spans,
        '_sort_key': (primary['pageNo'], primary['ranges'][0]['start'], chunk_id),
    }


def _load_legacy_page_passage(
    conn: sqlite3.Connection,
    page_id: int,
    score: float,
    *,
    doc_uuid: str,
    library_uuid: str | None,
    page_cache: dict[int, dict[str, Any]],
) -> dict[str, Any] | None:
    _page_info_lookup(conn, [page_id], page_cache)
    info = page_cache.get(page_id)
    if info is None or info['ocrStatus'] != 'done' or not info['text'].strip():
        return None
    span = {
        'libraryUuid': library_uuid or '',
        'documentUuid': doc_uuid,
        'pageUuid': info['pageUuid'],
        'docId': info['docId'],
        'pageId': page_id,
        'pageNo': info['pageNo'],
        'bookPageLabel': info['bookPageLabel'],
        'sourceFileId': info['sourceFileId'],
        'textVersion': info['textVersion'],
        'ranges': [],
    }
    excerpt = _snippet(info['text'])
    return {
        'chunkId': None,
        'granularity': 'page',
        'score': float(score),
        # CORE-VECTOR-005: Never return unbounded 80KB+ full pages over sidecar frames.
        'text': excerpt,
        'snippet': excerpt,
        'pageNo': info['pageNo'],
        'bookPageLabel': info['bookPageLabel'],
        'pageNos': [info['pageNo']],
        'spans': [span],
        '_sort_key': (info['pageNo'], 0, str(page_id)),
    }


def _public_passage(passage: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in passage.items() if not key.startswith('_')}


def _doc_metadata_map(conn: sqlite3.Connection, doc_ids: list[int], space_id: str | None,
                      *, prepared: PreparedVectorQuery | None = None) -> dict[int, dict[str, Any]]:
    if not doc_ids:
        return {}
    from .catalogue_service import metadata as catalogue_metadata
    census = prepared.status.get('coverage') if prepared else None
    complete = bool(census and prepared.index_kind == 'chunk' and prepared.db_epoch
                    and prepared.db_epoch == prepared.status.get('dbEpoch')
                    and prepared.space_id == space_id == prepared.status.get('spaceId')
                    and not _time_clause_for_pages(prepared.filters)[0]
                    and census.get('eligiblePages', 0) > 0
                    and census['eligiblePages'] == census.get('coveredPages')
                    and census.get('partialPages') == census.get('uncoveredDocs') == 0)
    return catalogue_metadata(conn, doc_ids=doc_ids, selected_space=space_id, all_eligible_covered=complete)


def _scores(matrix, query):
    from .processing import cosine_scores
    try:
        return cosine_scores(matrix, query)
    except ModelError as exc:
        raise VectorSearchError('model_error', str(exc)) from exc


def _chunk_source(*, scoped: bool) -> str:
    """Use the per-set chunk key before visiting vector blobs for a subset."""
    if scoped:
        return (
            'FROM text_chunk_sets cs '
            'CROSS JOIN text_chunks c ON c.set_id = cs.id '
            'CROSS JOIN chunk_vectors v ON v.chunk_id = c.id AND v.space_id = cs.space_id '
        )
    return (
        'FROM chunk_vectors v '
        'JOIN text_chunks c ON c.id = v.chunk_id '
        'JOIN text_chunk_sets cs ON cs.id = c.set_id AND cs.space_id = v.space_id '
    )


def _chunk_order_source(conn: sqlite3.Connection, *, scoped: bool) -> str:
    """Share the first-span tie breaker between ranking and passage expansion.

    LEFT JOINing the adopted pages view can materialize the entire library.
    The outer adopted scope already constrains cs. Look up just the matching
    page key in that version. Keep orphaned spans for the stale-hit checks.
    """
    source = _chunk_source(scoped=scoped) + (
        'LEFT JOIN chunk_spans s0 ON s0.chunk_id = c.id AND s0.ordinal = 0 '
    )
    if not edition_scope.available(conn):
        return source + 'LEFT JOIN pages p0 ON p0.id = s0.page_id '
    covering = conn.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='index' AND tbl_name='pages' AND name='idx_pages_id_doc'"
    ).fetchone()
    hint = 'INDEXED BY idx_pages_id_doc ' if covering else ''
    return (source + 'LEFT JOIN main.pages p0 ' + hint +
            'ON p0.id = s0.page_id AND p0.version_id = cs.version_id AND p0.document_id = cs.document_id ')


def _score_single_doc_chunks(
    conn: sqlite3.Connection,
    *,
    space_id: str,
    dimension: int,
    filters: dict[str, Any],
    doc_id: int,
    query_vector: Any,
    cancel_event=None,
) -> list[tuple[float, int, int, str]]:
    """Score one document's active chunks without loading chunk text/spans."""
    import numpy as np
    where = ['v.space_id = ?', "c.state = 'active'", 'cs.document_id = ?']
    params: list[Any] = [space_id, doc_id]
    chunk_time, chunk_time_params = _time_clause_for_chunks(filters)
    if chunk_time:
        where.append(chunk_time)
        params.extend(chunk_time_params)

    cursor = conn.execute(
        'SELECT c.id, v.dim, v.vec, '
        'COALESCE(p0.page_no, 2147483647) AS first_page_no, '
        'COALESCE(s0.page_start, 2147483647) AS first_page_start '
        + _chunk_order_source(conn, scoped=True) + 'WHERE ' + ' AND '.join(where),
        params,
    )
    scored: list[tuple[float, int, int, str]] = []
    expected_bytes = dimension * 4
    while True:
        _check_cancel(cancel_event)
        batch = cursor.fetchmany(SCAN_BATCH_SIZE)
        if not batch:
            break
        raw_blobs: list[bytes] = []
        meta: list[tuple[str, int, int]] = []
        for row in batch:
            blob = row['vec']
            if int(row['dim']) != dimension or len(blob) != expected_bytes:
                raise VectorSearchError('service_mismatch', '索引维度或向量存储不一致。')
            raw_blobs.append(blob)
            meta.append((row['id'], int(row['first_page_no']), int(row['first_page_start'])))
        mat = np.frombuffer(b''.join(raw_blobs), dtype='<f4').reshape(len(meta), dimension)
        scores = _scores(mat, query_vector)
        for (cid, pno, pstart), sc in zip(meta, scores.tolist()):
            scored.append((float(sc), pno, pstart, cid))

    scored.sort(key=lambda item: (-item[0], item[1], item[2], item[3]))
    return scored


def _score_single_doc_pages(
    conn: sqlite3.Connection,
    *,
    space_id: str,
    dimension: int,
    filters: dict[str, Any],
    doc_id: int,
    query_vector: Any,
    cancel_event=None,
) -> list[tuple[float, int, int, int]]:
    """Score one document's legacy page vectors without loading OCR text."""
    import numpy as np
    where = ['v.model = ?', "p.ocr_status = 'done'", 'p.document_id = ?']
    params: list[Any] = [space_id, doc_id]
    page_time, page_time_params = _time_clause_for_pages(filters, 'p')
    if page_time:
        where.append(page_time)
        params.extend(page_time_params)

    cursor = conn.execute(
        'SELECT v.page_id, p.page_no, v.dim, v.vec FROM page_vectors v '
        'JOIN pages p ON p.id = v.page_id WHERE ' + ' AND '.join(where),
        params,
    )
    scored: list[tuple[float, int, int, int]] = []
    expected_bytes = dimension * 4
    while True:
        _check_cancel(cancel_event)
        batch = cursor.fetchmany(SCAN_BATCH_SIZE)
        if not batch:
            break
        raw_blobs: list[bytes] = []
        meta: list[tuple[int, int]] = []
        for row in batch:
            blob = row['vec']
            if int(row['dim']) != dimension or len(blob) != expected_bytes:
                raise VectorSearchError('service_mismatch', '旧页级索引维度或向量存储不一致。')
            raw_blobs.append(blob)
            meta.append((int(row['page_id']), int(row['page_no'])))
        mat = np.frombuffer(b''.join(raw_blobs), dtype='<f4').reshape(len(meta), dimension)
        scores = _scores(mat, query_vector)
        for (pid, pno), sc in zip(meta, scores.tolist()):
            scored.append((float(sc), pno, 0, pid))

    scored.sort(key=lambda item: (-item[0], item[1], item[3]))
    return scored


def _scored_vector_units(conn, prepared, query_vector, cancel_event):
    """Stream compact sort keys; never fetch page or chunk text in the vector scan."""
    import numpy as np
    _check_cancel(cancel_event)
    space_id = prepared.space_id
    dimension = int(prepared.dimension or query_vector.shape[0])
    expected_bytes = dimension * 4
    if prepared.index_kind == 'chunk':
        where = ['v.space_id = ?', "c.state = 'active'"]
        params: list[Any] = [space_id]
        if prepared.allowed_doc_ids is not None:
            where.append('cs.document_id IN (SELECT value FROM json_each(?))')
            params.append(json.dumps(prepared.allowed_doc_ids))
        chunk_time, chunk_time_params = _time_clause_for_chunks(prepared.filters)
        if chunk_time:
            where.append(chunk_time)
            params.extend(chunk_time_params)

        # CORE-VECTOR-006: Include first (page_no, page_start) so ranking and expansion share the exact sort key.
        cursor = conn.execute(
            'SELECT c.id AS unit_id, cs.document_id, v.dim, v.vec, '
            'COALESCE(p0.page_no, 2147483647) AS first_page_no, '
            'COALESCE(s0.page_start, 2147483647) AS first_page_start '
            + _chunk_order_source(conn, scoped=prepared.allowed_doc_ids is not None)
            + 'WHERE ' + ' AND '.join(where),
            params,
        )
    else:
        # Legacy page-level index path
        where = ['v.model = ?', "p.ocr_status = 'done'"]
        params = [space_id]
        if prepared.allowed_doc_ids is not None:
            where.append('p.document_id IN (SELECT value FROM json_each(?))')
            params.append(json.dumps(prepared.allowed_doc_ids))
        page_time, page_time_params = _time_clause_for_pages(prepared.filters, 'p')
        if page_time:
            where.append(page_time)
            params.extend(page_time_params)

        cursor = conn.execute(
            'SELECT v.page_id AS unit_id, p.document_id, v.dim, v.vec, '
            'p.page_no AS first_page_no, 0 AS first_page_start '
            'FROM page_vectors v JOIN pages p ON p.id = v.page_id '
            'WHERE ' + ' AND '.join(where),
            params,
        )

    while True:
        _check_cancel(cancel_event)
        batch = cursor.fetchmany(SCAN_BATCH_SIZE)
        if not batch:
            return
        blobs = []
        for row in batch:
            blob = row['vec']
            if int(row['dim']) != dimension or len(blob) != expected_bytes:
                message = ('索引维度或向量存储不一致。' if prepared.index_kind == 'chunk'
                           else '旧页级索引维度或向量存储不一致。')
                raise VectorSearchError('service_mismatch', message)
            blobs.append(blob)
        matrix = np.frombuffer(b''.join(blobs), dtype='<f4').reshape(len(batch), dimension)
        for row, score in zip(batch, _scores(matrix, query_vector).tolist()):
            yield (-score, int(row['document_id']), int(row['first_page_no']),
                   int(row['first_page_start']), row['unit_id'])


def _source_ranges(passage):
    """The chunker contributes at most one ordered interval per source page."""
    return {
        (span['pageId'], span['textVersion']): (interval['start'], interval['end'])
        for span in passage['spans'] for interval in span['ranges']
    }


def _same_evidence(left, right) -> bool:
    # Compare only against the representative, never against folded neighbours.
    # A normal 100-character overlap between two 800-character windows is not a duplicate.
    common = 0
    for key in left.keys() & right.keys():
        start, end = left[key]
        other_start, other_end = right[key]
        common += max(0, min(end, other_end) - max(start, other_start))
    if not common:
        return False
    shorter = min(sum(end - start for start, end in spans.values()) for spans in (left, right))
    return common * 5 >= shorter * 4  # at least 80% of the shorter range


@_adopted_read
def scan_ranked_documents(
    conn: sqlite3.Connection,
    prepared: PreparedVectorQuery,
    query_vector: Any,
    *,
    max_docs: int = MAX_CACHED_DOCS,
    rank_by: str = 'document',
    options=None,
    cancel_event=None,
) -> dict[str, Any]:
    """Rank documents (default), or rank independent pieces of evidence globally."""
    if validate_rank_by(rank_by) == 'passage':
        from .vector_retrieval import SearchOptions, rank_passages
        return rank_passages(conn, prepared, query_vector, max_docs, cancel_event, options or SearchOptions())
    started = time.perf_counter()
    space_id = prepared.space_id
    dimension = int(prepared.dimension or query_vector.shape[0])
    scanned_units = 0
    page_cache: dict[int, dict[str, Any]] = {}
    units = _scored_vector_units(conn, prepared, query_vector, cancel_event)

    if prepared.index_kind == 'chunk':
        # This shortlist is exclusive to the document view.
        per_doc_heaps: dict[int, list[tuple[float, int, int, _DescKey, int, int, str]]] = defaultdict(list)
        doc_chunk_counts: dict[int, int] = defaultdict(int)
        for neg_score, did, pno, pstart, cid in units:
            scanned_units += 1
            doc_chunk_counts[did] += 1
            heap = per_doc_heaps[did]
            item = (-neg_score, -pno, -pstart, _DescKey(cid), pno, pstart, cid)
            if len(heap) < 4:
                heapq.heappush(heap, item)
            elif item[:4] > heap[0][:4]:
                heapq.heapreplace(heap, item)

        candidate_order = sorted(
            ((max(item[0] for item in heap), -did, did) for did, heap in per_doc_heaps.items()),
            reverse=True,
        )
        doc_uuids = {
            int(row['id']): (row['uuid'] or '')
            for row in conn.execute(
                'SELECT id, uuid FROM documents WHERE id IN (SELECT value FROM json_each(?))',
                (json.dumps([did for _, _, did in candidate_order]),),
            )
        } if candidate_order else {}

        validated_docs: list[tuple[float, int, dict[str, Any], int]] = []
        invalidated_docs: set[int] = set()
        for _upper, _neg_id, did in candidate_order:
            _check_cancel(cancel_event)
            if len(validated_docs) >= max_docs:
                cutoff_score, cutoff_did = validated_docs[-1][0], validated_docs[-1][1]
                if _upper < cutoff_score or (_upper == cutoff_score and did > cutoff_did):
                    break
            cands = sorted(per_doc_heaps[did], key=lambda item: (-item[0], item[4], item[5], item[6]))
            best_passage: dict[str, Any] | None = None
            for sc, _np, _ns, _dk, _pno, _pstart, cid in cands:
                passage = _load_valid_chunk_passage(
                    conn, cid, sc,
                    doc_uuid=doc_uuids.get(did, ''),
                    library_uuid=prepared.library_uuid,
                    page_cache=page_cache,
                )
                if passage is not None:
                    best_passage = passage
                    break
            if best_passage is None and doc_chunk_counts[did] > len(cands):
                # All top-4 candidates were stale; lazily scan remaining chunks for this single doc.
                scored_doc = _score_single_doc_chunks(
                    conn,
                    space_id=space_id,
                    dimension=dimension,
                    filters=prepared.filters,
                    doc_id=did,
                    query_vector=query_vector,
                    cancel_event=cancel_event,
                )
                for sc, _pno, _pstart, cid in scored_doc:
                    _check_cancel(cancel_event)
                    passage = _load_valid_chunk_passage(
                        conn, cid, sc,
                        doc_uuid=doc_uuids.get(did, ''),
                        library_uuid=prepared.library_uuid,
                        page_cache=page_cache,
                    )
                    if passage is not None:
                        best_passage = passage
                        break
            if best_passage is not None:
                validated_docs.append((best_passage['score'], did, best_passage, doc_chunk_counts[did]))
                validated_docs.sort(key=lambda item: (-item[0], item[1]))
                if len(validated_docs) > max_docs:
                    validated_docs = validated_docs[:max_docs]
            else:
                invalidated_docs.add(did)

        top_ids = [did for _, did, _, _ in validated_docs]
        meta_map = _doc_metadata_map(conn, top_ids, space_id)
        ranked_docs = []
        for rank, (score, did, best_passage, total_units) in enumerate(validated_docs, 1):
            doc_meta = meta_map.get(did)
            if doc_meta is None:
                continue
            ranked_docs.append({
                'rank': rank,
                'docId': did,
                'score': float(score),
                'granularity': 'chunk',
                'passageCount': total_units,
                'document': doc_meta,
                'bestPassage': _public_passage(best_passage),
            })
        matched_docs_total = max(len(validated_docs), len(per_doc_heaps) - len(invalidated_docs))
    else:
        per_doc_best: dict[int, tuple[float, int, int]] = {}
        doc_page_counts: dict[int, int] = defaultdict(int)
        for neg_score, did, pno, _start, pid in units:
            scanned_units += 1
            doc_page_counts[did] += 1
            prev = per_doc_best.get(did)
            sc = -neg_score
            if prev is None or sc > prev[0] or (sc == prev[0] and (pno, pid) < (prev[1], prev[2])):
                per_doc_best[did] = (sc, pno, pid)

        ordered = sorted(per_doc_best.items(), key=lambda item: (-item[1][0], item[0]))[:max_docs]
        top_ids = [did for did, _ in ordered]
        meta_map = _doc_metadata_map(conn, top_ids, space_id)
        ranked_docs = []
        for rank, (did, (sc, _pno, pid)) in enumerate(ordered, 1):
            doc_meta = meta_map.get(did)
            if doc_meta is None:
                continue
            passage = _load_legacy_page_passage(
                conn, pid, sc,
                doc_uuid=doc_meta.get('uuid', ''),
                library_uuid=prepared.library_uuid,
                page_cache=page_cache,
            )
            if passage is None:
                continue
            ranked_docs.append({
                'rank': rank,
                'docId': did,
                'score': float(sc),
                'granularity': 'page',
                'passageCount': doc_page_counts[did],
                'document': doc_meta,
                'bestPassage': _public_passage(passage),
            })
        matched_docs_total = len(per_doc_best)

    scan_ms = (time.perf_counter() - started) * 1000.0
    return {
        'rankedDocs': ranked_docs,
        'matchedDocsTotal': matched_docs_total,
        'scannedUnits': scanned_units,
        'scanMs': scan_ms,
    }


@_adopted_read
def fetch_group_passages(
    conn: sqlite3.Connection,
    session: VectorQuerySession,
    group_id: str,
    *,
    offset: int = 0,
    limit: int = 5,
    cancel_event=None,
    current_epoch: str | None = None,
) -> dict[str, Any]:
    """Read only folded members, never the representative or the rest of its document."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
        raise VectorSearchError('invalid_filter', '片段分页参数无效。')
    if (session.rank_by != 'passage' or not isinstance(group_id, str)
            or group_id not in session.passage_groups):
        raise VectorSearchError('invalid_filter', '目标片段组不在本次检索结果中。')
    _check_cancel(cancel_event)
    if current_epoch is not None and session.db_epoch is not None and current_epoch != session.db_epoch:
        raise VectorSearchError('session_stale', '资料库已更新，请重新检索后再展开片段。')
    row = next((item for item in session.ranked_docs if item['groupId'] == group_id), None)
    if row is None:
        raise VectorSearchError('invalid_filter', '目标片段组不在本次检索结果中。')
    members = session.passage_groups[group_id]
    sliced = members[offset:offset + limit]
    # Some read-only callers reopen the database between requests. Check the
    # representative and this slice against the current adopted source, too.
    page_cache = {}
    if session.index_kind == 'chunk' or row['bestPassage']['chunkId'] is None:
        for member in (row['bestPassage'], *sliced):
            _check_cancel(cancel_event)
            cid = member['chunkId']
            if cid is None:
                for span in member['spans']:
                    pid = span['pageId']
                    _page_info_lookup(conn, [pid], page_cache)
                    page = page_cache.get(pid)
                    if (not page or page['docId'] != row['docId'] or page['textVersion'] != span['textVersion']
                            or page['pageUuid'] != span['pageUuid'] or page['ocrStatus'] != 'done'):
                        raise VectorSearchError('session_stale', '全文来源已更新，请重新检索。')
                continue
            active = conn.execute(
                """SELECT 1 FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id
                   JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=cs.space_id
                   WHERE c.id=? AND c.state='active' AND cs.space_id=? AND cs.document_id=?""",
                (cid, session.space_id, row['docId']),
            ).fetchone()
            fresh = active and _load_valid_chunk_passage(
                conn, cid, member['score'], doc_uuid=member['spans'][0]['documentUuid'],
                library_uuid=session.library_uuid, page_cache=page_cache,
            )
            # A lexical excerpt may be centred on a later term. Validate the
            # original spans and text, not the display-only excerpt.
            if not fresh or any(member.get(k) != v for k, v in _public_passage(fresh).items() if k != 'snippet'):
                raise VectorSearchError('session_stale', '片段来源已更新，请重新检索。')
    return {
        'queryId': session.query_id, 'groupId': group_id, 'docId': row['docId'],
        'granularity': row['granularity'], 'total': len(members), 'offset': offset,
        'limit': limit, 'hasMore': offset + len(sliced) < len(members),
        'stale': False, 'passages': sliced,
    }


@_adopted_read
def fetch_document_passages(
    conn: sqlite3.Connection,
    session: VectorQuerySession,
    doc_id: int,
    *,
    offset: int = 0,
    limit: int = 5,
    cancel_event=None,
    current_epoch: str | None = None,
) -> dict[str, Any]:
    """Expand passages for one ranked document lazily using session-cached order."""
    if type(doc_id) is not int or doc_id < 1:
        raise VectorSearchError('invalid_filter', '文献 ID 无效。')
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
        raise VectorSearchError('invalid_filter', '片段分页参数无效。')

    # CORE-VECTOR-003: Refuse mixed-snapshot expansion or out-of-result documents.
    cached = session.passages_by_doc.get(doc_id)
    if cached is None:
        raise VectorSearchError('invalid_filter', '目标文献不在本次向量检索结果中。')
    if current_epoch is not None and session.db_epoch is not None and current_epoch != session.db_epoch:
        raise VectorSearchError('session_stale', '资料库正文或元数据已更新，当前结果已过期，请重新检索后再展开更多片段。')

    doc_row = conn.execute('SELECT id, uuid FROM documents WHERE id = ?', (doc_id,)).fetchone()
    if doc_row is None:
        raise VectorSearchError('session_stale', '目标文献已不存在，请重新检索。')
    doc_uuid = doc_row['uuid'] or ''
    page_cache: dict[int, dict[str, Any]] = {}

    score = _score_single_doc_chunks if session.index_kind == 'chunk' else _score_single_doc_pages
    load = _load_valid_chunk_passage if session.index_kind == 'chunk' else _load_legacy_page_passage
    # Independent books can expand concurrently. For one book, a validated
    # entry and its cursor advance are committed together even across cancellation.
    with cached.lock:
        _check_cancel(cancel_event)
        if cached.order is None:
            cached.order = score(
                conn,
                space_id=session.space_id,
                dimension=session.dimension,
                filters=session.filters,
                doc_id=doc_id,
                query_vector=session.query_vector,
                cancel_event=cancel_event,
            )
        while len(cached.validated) < offset + limit + 1 and cached.cursor < len(cached.order):
            _check_cancel(cancel_event)
            sc, _pno, _pstart, ident = cached.order[cached.cursor]
            passage = load(
                conn, ident, sc,
                doc_uuid=doc_uuid,
                library_uuid=session.library_uuid,
                page_cache=page_cache,
            )
            if passage is not None:
                cached.validated.append(_public_passage(passage))
            cached.cursor += 1

        sliced = cached.validated[offset:offset + limit]
        exhausted = cached.cursor == len(cached.order)
        has_more = offset + len(sliced) < len(cached.validated) or not exhausted
        total = len(cached.validated) if exhausted else len(cached.order)
    return {
        'queryId': session.query_id,
        'docId': doc_id,
        'granularity': 'chunk' if session.index_kind == 'chunk' else 'page',
        'total': total,
        'offset': offset,
        'limit': limit,
        'hasMore': has_more,
        'stale': False,
        'passages': sliced,
    }


def refresh_prepared_query(conn, root, prepared):
    """Revalidate filters and service binding in the post-encoding read snapshot."""
    service = prepared.status.get("service") or {}
    current = prepare_vector_query(
        conn, root, prepared.query, filters=prepared.filters, scope=prepared.scope,
        expected_space_id=prepared.space_id, expected_service_id=service.get("serviceId"),
        expected_service_revision=service.get("revision"),
    )
    if current.library_uuid != prepared.library_uuid:
        raise VectorSearchError("session_stale", "资料库已改变，请重新检索。")
    return current


def search_documents(
    library: str | Path,
    query: str,
    *,
    filters: dict[str, Any] | None = None,
    scope: list[int] | None = None,
    limit: int = DEFAULT_TOP_DOCS,
    rank_by: str = 'document',
    embedder: Any = None,
    embedder_factory=None,
    cancel_event=None,
    expected_space_id: str | None = None,
    expected_service_id: str | None = None,
    expected_service_revision: str | None = None,
) -> dict[str, Any]:
    """Convenience end-to-end helper for tests and callers outside the sidecar."""
    from .maintenance_progress import cancellable_sql

    validate_rank_by(rank_by)
    if limit not in ALLOWED_LIMITS:
        raise VectorSearchError('invalid_filter', '返回文献上限仅支持 10、20 或 50。')
    root = Path(library)
    check = (lambda: _check_cancel(cancel_event)) if cancel_event is not None else None
    _check_cancel(cancel_event)
    with closing(connect(root / LIB_DB_NAME)) as conn, cancellable_sql(conn, check):
        conn.execute('BEGIN')
        prepared = prepare_vector_query(
            conn, root, query,
            filters=filters,
            scope=scope,
            expected_space_id=expected_space_id,
            expected_service_id=expected_service_id,
            expected_service_revision=expected_service_revision,
        )
    encode_ms = 0.0
    scanned = {'rankedDocs': [], 'matchedDocsTotal': 0, 'scannedUnits': 0, 'scanMs': 0.0}
    if not prepared.short_circuit_empty:
        q_vec, encode_ms = encode_query_vector(
            prepared, embedder=embedder, embedder_factory=embedder_factory, cancel_event=cancel_event,
        )
        # Standalone callers have no persistent change monitor. Resolve the
        # filters in the same read transaction that produces the ranked rows.
        with closing(connect(root / LIB_DB_NAME)) as conn, cancellable_sql(conn, check):
            conn.execute('BEGIN')
            prepared = refresh_prepared_query(conn, root, prepared)
            if not prepared.short_circuit_empty:
                scanned = scan_ranked_documents(
                    conn, prepared, q_vec, max_docs=limit if rank_by == 'passage' else MAX_CACHED_DOCS,
                    rank_by=rank_by, cancel_event=cancel_event,
                )

    return {
        'query': prepared.query,
        **({'rankBy': rank_by, 'passageGroups': scanned.get('passageGroups', {})} if rank_by == 'passage' else {}),
        'limit': limit,
        'total': min(limit, len(scanned['rankedDocs'])),
        'matchedDocsTotal': scanned['matchedDocsTotal'],
        'scannedUnits': scanned['scannedUnits'],
        'encodeMs': encode_ms,
        'scanMs': scanned['scanMs'],
        'emptyReason': prepared.empty_reason,
        'indexKind': prepared.index_kind,
        'service': prepared.status.get('service'),
        'coverage': prepared.status.get('coverage'),
        'rows': scanned['rankedDocs'][:limit],
    }


def _chunk_matches_time_filter(
    conn: sqlite3.Connection,
    chunk_id: str,
    filters: dict[str, Any],
) -> bool:
    clause, params = _time_clause_for_chunks(filters)
    if not clause:
        return True
    row = conn.execute(
        f'SELECT 1 FROM text_chunks c WHERE c.id = ? AND {clause}',
        [chunk_id, *params],
    ).fetchone()
    return row is not None


def _load_chunk_spans_validated(
    conn: sqlite3.Connection,
    chunk_id: str,
    page_cache: dict[int, dict[str, Any]],
) -> list[dict[str, Any]] | None:
    span_rows = conn.execute(
        'SELECT page_id, page_start, page_end, page_text_hash, ordinal '
        'FROM chunk_spans WHERE chunk_id = ? ORDER BY ordinal',
        (chunk_id,),
    ).fetchall()
    if not span_rows:
        return None
    _page_info_lookup(conn, [int(row['page_id']) for row in span_rows], page_cache)
    out: list[dict[str, Any]] = []
    for row in span_rows:
        pid = int(row['page_id'])
        info = page_cache.get(pid)
        if info is None or info['ocrStatus'] != 'done' or info['textVersion'] != row['page_text_hash']:
            return None
        start, end = int(row['page_start']), int(row['page_end'])
        if end <= start:
            continue
        out.append({
            'pageId': pid,
            'pageNo': info['pageNo'],
            'pageStart': start,
            'pageEnd': end,
            'textVersion': info['textVersion'],
        })
    return out or None


@_adopted_read
def get_chunk_context(
    conn: sqlite3.Connection,
    doc_id: int,
    chunk_id: str,
    *,
    window: int = 2,
    filters: dict[str, Any] | None = None,
    scope: list[int] | None = None,
) -> dict[str, Any]:
    """Expand local context around one active chunk without calling any model.

    Overlapping regions between neighboring chunks are deduplicated using exact
    raw-text Unicode code-point intervals from ``chunk_spans``. Expansion stops
    cleanly at chunk-set, document, stale-text, or active filter boundaries.
    """
    if type(doc_id) is not int or doc_id < 1:
        raise VectorSearchError('invalid_filter', '文献 ID 无效。')
    if not isinstance(chunk_id, str) or not chunk_id.strip():
        raise VectorSearchError('invalid_filter', '片段标识无效。')
    if type(window) is not int or not 0 <= window <= 5:
        raise VectorSearchError('invalid_filter', '上下文窗口须为 0–5 的整数。')

    norm_filters, norm_scope = validate_filters(filters, scope)
    allowed = resolve_filtered_doc_ids(conn, norm_filters, norm_scope)
    if allowed is not None and doc_id not in allowed:
        raise VectorSearchError('invalid_filter', '目标文献不在允许的筛选范围内。')

    anchor_row = conn.execute(
        """SELECT c.id, c.set_id, c.ordinal, c.state, cs.document_id, cs.space_id
           FROM text_chunks c JOIN text_chunk_sets cs ON cs.id = c.set_id
           WHERE c.id = ?""",
        (chunk_id,),
    ).fetchone()
    if anchor_row is None or int(anchor_row['document_id']) != doc_id:
        raise VectorSearchError('session_stale', '目标片段已不存在或不属于该文献，请重新检索。')
    if anchor_row['state'] != 'active':
        raise VectorSearchError('session_stale', '目标片段正文已更新或切换版本，请重新检索。')

    page_cache: dict[int, dict[str, Any]] = {}
    anchor_spans = _load_chunk_spans_validated(conn, chunk_id, page_cache)
    if anchor_spans is None:
        raise VectorSearchError('session_stale', '目标片段来源页已更新，请重新检索。')
    if not _chunk_matches_time_filter(conn, chunk_id, norm_filters):
        raise VectorSearchError('invalid_filter', '目标片段不满足当前页面年代筛选条件。')

    set_id = anchor_row['set_id']
    anchor_ord = int(anchor_row['ordinal'])
    rows = conn.execute(
        """SELECT id, ordinal, state FROM text_chunks
           WHERE set_id = ? AND ordinal BETWEEN ? AND ?
           ORDER BY ordinal""",
        (set_id, anchor_ord - window, anchor_ord + window),
    ).fetchall()
    by_ord = {int(row['ordinal']): row for row in rows}

    included_spans: list[tuple[bool, list[dict[str, Any]]]] = [(True, anchor_spans)]
    included_chunk_ids: list[str] = [chunk_id]
    stopped_before: str | None = None
    stopped_after: str | None = None

    for step in range(1, window + 1):
        ord_idx = anchor_ord - step
        row = by_ord.get(ord_idx)
        if row is None:
            stopped_before = 'boundary'
            break
        if row['state'] != 'active':
            stopped_before = 'stale'
            break
        if not _chunk_matches_time_filter(conn, row['id'], norm_filters):
            stopped_before = 'filtered'
            break
        spans = _load_chunk_spans_validated(conn, row['id'], page_cache)
        if spans is None:
            stopped_before = 'stale'
            break
        included_spans.insert(0, (False, spans))
        included_chunk_ids.insert(0, row['id'])

    for step in range(1, window + 1):
        ord_idx = anchor_ord + step
        row = by_ord.get(ord_idx)
        if row is None:
            stopped_after = 'boundary'
            break
        if row['state'] != 'active':
            stopped_after = 'stale'
            break
        if not _chunk_matches_time_filter(conn, row['id'], norm_filters):
            stopped_after = 'filtered'
            break
        spans = _load_chunk_spans_validated(conn, row['id'], page_cache)
        if spans is None:
            stopped_after = 'stale'
            break
        included_spans.append((False, spans))
        included_chunk_ids.append(row['id'])

    # Deduplicate overlapping character intervals per page while keeping anchor boundaries explicit.
    page_intervals: dict[int, list[tuple[int, int, bool]]] = defaultdict(list)
    page_order: list[int] = []
    for is_anchor, spans in included_spans:
        for sp in spans:
            pid = sp['pageId']
            if pid not in page_intervals:
                page_order.append(pid)
            page_intervals[pid].append((sp['pageStart'], sp['pageEnd'], is_anchor))

    doc_row = conn.execute('SELECT uuid FROM documents WHERE id = ?', (doc_id,)).fetchone()
    doc_uuid = (doc_row['uuid'] or '') if doc_row else ''
    lib_uuid = _library_uuid(conn) or ''

    segments: list[dict[str, Any]] = []
    for pid in sorted(page_order, key=lambda item: page_cache[item]['pageNo']):
        info = page_cache[pid]
        raw_text = info['text']
        bounds = sorted({pt for s, e, _ in page_intervals[pid] for pt in (s, e)})
        pieces: list[tuple[int, int, bool]] = []
        for a, b in zip(bounds, bounds[1:]):
            if b <= a:
                continue
            covered_any = False
            covered_anchor = False
            for s, e, is_anchor in page_intervals[pid]:
                if s <= a and e >= b:
                    covered_any = True
                    if is_anchor:
                        covered_anchor = True
            if not covered_any:
                continue
            if pieces and pieces[-1][1] == a and pieces[-1][2] == covered_anchor:
                pieces[-1] = (pieces[-1][0], b, covered_anchor)
            else:
                pieces.append((a, b, covered_anchor))
        for start, end, is_anchor in pieces:
            segments.append({
                'libraryUuid': lib_uuid,
                'documentUuid': doc_uuid,
                'pageUuid': info['pageUuid'],
                'docId': doc_id,
                'pageId': pid,
                'pageNo': info['pageNo'],
                'bookPageLabel': info['bookPageLabel'],
                'sourceFileId': info['sourceFileId'],
                'textVersion': info['textVersion'],
                'range': {'start': start, 'end': end},
                'text': raw_text[start:end],
                'isAnchor': is_anchor,
            })

    return {
        'docId': doc_id,
        'anchorChunkId': chunk_id,
        'window': window,
        'chunkIds': included_chunk_ids,
        'stoppedBefore': stopped_before,
        'stoppedAfter': stopped_after,
        'segments': segments,
    }
