"""Sidecar service adapter for desktop vector search and in-memory session cache."""
from __future__ import annotations

from contextlib import contextmanager
import logging
from pathlib import Path
import threading
import time
import uuid
from typing import Any

from src.vector_retrieval import SearchOptions, finish_rerank, public_ranking
from src.vector_search import (
    ALLOWED_LIMITS,
    DEFAULT_TOP_DOCS,
    INTERACTIVE_TIMEOUT_SECONDS,
    MAX_CACHED_DOCS,
    VectorQuerySession,
    VectorSearchError,
    count_result_documents,
    encode_query_vector,
    fetch_document_passages,
    fetch_group_passages,
    inspect_vector_status,
    prepare_vector_query,
    public_status,
    scan_ranked_documents,
    validate_rank_by,
)

from .catalogue_service import bounded
from .desktop_service import ReaderCancelled


@contextmanager
def _timed_stage(stage: str):
    """Record timings even for cancellations, without sending query or library data to the log."""
    started = time.perf_counter()
    ok = False
    try:
        yield
        ok = True
    finally:
        logging.getLogger('sidecar.vector').info(
            'vector.search stage=%s ms=%.1f ok=%s', stage, 1000 * (time.perf_counter() - started), ok)


def _session_lock(desktop) -> threading.RLock:
    lock = getattr(desktop, '_vector_session_lock', None)
    if lock is None:
        lock = threading.RLock()
        desktop._vector_session_lock = lock
    return lock


def clear_session(desktop) -> None:
    with _session_lock(desktop):
        desktop._vector_session = None
        desktop._coverage_steps = {}


def maintenance(desktop, generation, params, *, cancel=None):
    from src.vector_maintenance import run
    action = params.get('action')
    with desktop._guard:
        root = desktop._library(generation)
        if action in ('select', 'remove', 'build'):
            desktop._idle()
    try:
        result = run(root, action, space_id=params.get('space_id'), cancel_event=cancel)
    except VectorSearchError:
        raise
    except (ValueError, OSError) as exc:
        reason = '无法访问快速索引文件，请检查磁盘和目录权限。' if isinstance(exc, OSError) else str(exc)
        raise VectorSearchError('index_error', reason) from None
    with desktop._guard:
        desktop._library(generation)
        if action in ('select', 'remove', 'build'):
            clear_session(desktop)
    return bounded(result | {'generation': generation})


def _current_epoch(desktop, root: Path) -> str:
    from .reader_service import _changes
    return _changes(desktop, root)['token']


@contextmanager
def _read_snapshot(desktop, generation, cancel=None):
    # data_version belongs to the monitor connection. Bracket the first read
    # on our connection so an intervening commit cannot label an old snapshot as new.
    for _ in range(3):
        with desktop.reader_connection(generation, cancel=cancel) as conn:
            root = Path(desktop.root)
            before = _current_epoch(desktop, root)
            conn.execute('SELECT 1 FROM documents LIMIT 1').fetchone()
            if before == _current_epoch(desktop, root):
                yield conn, root, before
                return
    raise VectorSearchError('session_stale', '资料库正在更新，请稍后重新检索。')


def status(desktop, generation: str, *, filters: dict[str, Any] | None = None, scope: list[int] | None = None,
           progressive=False, cursor=None, cancel=None) -> dict[str, Any]:
    """Read-only local vector readiness and scope coverage; never calls network."""
    progress = {} if progressive else None
    if cursor is not None:
        if not progressive or not isinstance(cursor, str) or len(cursor) != 32:
            raise VectorSearchError('invalid_filter', '向量核对进度无效。')
        with _session_lock(desktop):
            progress = getattr(desktop, '_coverage_steps', {}).pop(cursor, None)
        if not progress:
            raise VectorSearchError('session_stale', '向量核对进度已失效，请刷新状态。')
    with _read_snapshot(desktop, generation, cancel) as (conn, root, epoch):
        full = inspect_vector_status(root, filters=filters, scope=scope, conn=conn, db_epoch=epoch,
                                     progress=progress, persist_coverage=True)
        if progressive and _current_epoch(desktop, root) != epoch:
            raise VectorSearchError('session_stale', '资料库正在更新，请在任务结束后刷新向量状态。')
        if 'coverageProgress' in full:
            key = uuid.uuid4().hex
            with _session_lock(desktop):
                steps = desktop.__dict__.setdefault('_coverage_steps', {})
                while len(steps) >= 2:
                    steps.pop(next(iter(steps)))
                steps[key] = progress
            return {'generation': generation, 'cursor': key, **full}
        return bounded(public_status(full) | {'generation': generation})


def _result_prefix(session: VectorQuerySession, limit: int) -> dict[str, Any]:
    rows = session.ranked_docs[:limit]
    return {
        **session.search_info,
        'rankBy': session.rank_by,
        'total': len(rows),
        'cachedTotal': len(session.ranked_docs),
        'matchedDocsTotal': (count_result_documents(rows) if session.rank_by == 'passage'
                             else session.matched_docs_total),
        'rows': rows,
    }


def _reuse_cached_session(desktop, generation: str, reuse_query_id: str, limit: int,
                          rank_by: str | None = None) -> dict[str, Any]:
    with _session_lock(desktop):
        session: VectorQuerySession | None = getattr(desktop, '_vector_session', None)
        if (session is None or session.generation != generation or session.query_id != reuse_query_id
                or rank_by is not None and rank_by != session.rank_by):
            raise VectorSearchError('session_expired', '本次向量检索缓存已失效，请重新检索。')
    if desktop.root is None or desktop.generation != generation:
        raise ReaderCancelled('资料库已改变，向量检索已取消。')
    current_epoch = _current_epoch(desktop, Path(desktop.root))
    stale = bool(session.db_epoch is not None and current_epoch != session.db_epoch)
    return bounded({
        'generation': generation,
        'queryId': session.query_id,
        'query': session.query,
        'limit': limit,
        **_result_prefix(session, limit),
        'scannedUnits': session.scanned_units,
        'encodeMs': 0.0,
        'scanMs': 0.0,
        'reusedCache': True,
        'stale': stale,
        'emptyReason': None,
        'indexKind': session.index_kind,
        'spaceId': session.space_id,
        'dbEpoch': current_epoch,
        'service': session.service_info,
        'coverage': session.coverage,
    })


def _empty_result(desktop, generation, prepared, rank_by, limit, epoch, encode_ms, cancel):
    # A successful empty query supersedes the previous result, just like a
    # nonempty one. A failed or cancelled search must leave it intact.
    with _session_lock(desktop):
        if desktop.generation != generation or (cancel is not None and cancel.is_set()):
            raise VectorSearchError('cancelled', '向量检索已取消。')
        desktop._vector_session = None
    return bounded({
        'generation': generation, 'queryId': uuid.uuid4().hex, 'query': prepared.query,
        'rankBy': rank_by, 'limit': limit, 'total': 0, 'cachedTotal': 0,
        'matchedDocsTotal': 0, 'scannedUnits': 0, 'encodeMs': round(encode_ms, 2),
        'scanMs': 0.0, 'reusedCache': False, 'stale': False, 'emptyReason': prepared.empty_reason,
        'indexKind': prepared.index_kind, 'spaceId': prepared.space_id, 'dbEpoch': epoch,
        'service': prepared.status.get('service'), 'coverage': prepared.status.get('coverage'),
        'rows': [],
    })


def search(desktop, generation: str, params: dict[str, Any], *, cancel: threading.Event | None = None) -> dict[str, Any]:
    """Two-phase vector search: local pre-check -> unlocked remote encode -> atomic local scan."""
    limit = int(params.get('limit', DEFAULT_TOP_DOCS))
    rank_by = validate_rank_by(params.get('rank_by', 'document'))
    if limit not in ALLOWED_LIMITS:
        raise VectorSearchError('invalid_filter', '返回结果上限仅支持 10、20 或 50。')

    # CORE-VECTOR-001: A reuse request must NEVER fall through to remote encoding.
    if 'reuse_query_id' in params:
        if 'rescan_query_id' in params:
            raise VectorSearchError('invalid_filter', '不能同时读取缓存和重新排名。')
        reuse_query_id = params.get('reuse_query_id')
        if not isinstance(reuse_query_id, str) or not reuse_query_id.strip() or len(reuse_query_id) > 128:
            raise VectorSearchError('session_expired', '向量检索会话标识无效，请重新检索。')
        return _reuse_cached_session(desktop, generation, reuse_query_id, limit, params.get('rank_by'))

    if cancel is not None and cancel.is_set():
        raise VectorSearchError('cancelled', '向量检索已取消。')

    query = params.get('query', '')
    filters = params.get('filters')
    scope = params.get('scope')
    expected_space = params.get('expected_space_id')
    expected_service = params.get('expected_service_id')
    expected_revision = params.get('expected_service_revision')
    source = None
    if 'rescan_query_id' in params:
        # Reuse only the previously submitted request. Never use filter drafts
        # or authorize a second model invocation from a local rescan.
        with _session_lock(desktop):
            source = getattr(desktop, '_vector_session', None)
            if (source is None or source.generation != generation or source.rank_by != 'passage'
                    or source.query_id != params['rescan_query_id'] or source.query_vector is None):
                raise VectorSearchError('session_expired', '无法复用本次查询向量，请重新检索。')
        rank_by = 'passage'
        query, filters, scope = source.query, source.filters, source.scope
        expected_space = source.space_id
        expected_service = source.service_info.get('serviceId')
        expected_revision = source.service_info.get('revision')
        options = SearchOptions.parse({
            'search_mode': params.get('search_mode'), 'retrieval': source.search_info['retrieval'],
            'lexical_query': source.lexical_query,
        }, rank_by)
    else:
        options = SearchOptions.parse(params, rank_by, require_revision=True)

    # Phase A: Short read-only transaction to verify library, space, service and vectors in scope.
    with _timed_stage('prepare'), _read_snapshot(desktop, generation, cancel) as (conn, root, epoch_before):
        if source is not None and source.db_epoch != epoch_before:
            raise VectorSearchError('session_stale', '原查询范围已更新，无法在旧结果上重新排名。')
        prepared = prepare_vector_query(
            conn,
            root,
            query,
            filters=filters,
            scope=scope,
            expected_space_id=expected_space,
            expected_service_id=expected_service,
            expected_service_revision=expected_revision,
            require_service_binding=True,
            db_epoch=epoch_before,
            query_preflight=True,
        )

    if prepared.short_circuit_empty and not options.fulltext_only(prepared):
        return _empty_result(desktop, generation, prepared, rank_by, limit, epoch_before, 0.0, cancel)

    # Phase B: Remote query embedding strictly outside any SQLite connection/transaction.
    if cancel is not None and cancel.is_set():
        raise VectorSearchError('cancelled', '向量检索已取消。')
    if desktop.generation != generation:
        raise VectorSearchError('cancelled', '资料库已改变，向量检索已取消。')

    if source is not None:
        q_vec, encode_ms = source.query_vector, 0.0
    elif options.fulltext_only(prepared):
        q_vec, encode_ms = None, 0.0
    else:
        with _timed_stage('encode'):
            q_vec, encode_ms = encode_query_vector(
                prepared,
                embedder_factory=getattr(desktop, '_vector_embedder_factory', None),
                cancel_event=cancel,
                timeout=float(getattr(desktop, '_vector_timeout_seconds', INTERACTIVE_TIMEOUT_SECONDS)),
            )

    if cancel is not None and cancel.is_set():
        raise VectorSearchError('cancelled', '向量检索已取消。')
    if desktop.generation != generation:
        raise VectorSearchError('cancelled', '资料库已改变，向量检索已取消。')

    # Phase C: One atomic read-only snapshot for re-filtering (if DB changed), ranking, and hydration.
    with _timed_stage('rank'), _read_snapshot(desktop, generation, cancel) as (conn, root, epoch_snapshot):
        if epoch_snapshot != epoch_before:
            if source is not None or q_vec is None:
                raise VectorSearchError('session_stale', '本地重算期间资料库已变化，请重新检索。')
            # CORE-VECTOR-002: Re-evaluate space, service, and structured filters in this exact snapshot.
            prepared = prepare_vector_query(
                conn,
                root,
                query,
                filters=filters,
                scope=scope,
                expected_space_id=prepared.space_id,
                expected_service_id=(prepared.status.get('service') or {}).get('serviceId'),
                expected_service_revision=(prepared.status.get('service') or {}).get('revision'),
                require_service_binding=False,
                db_epoch=epoch_snapshot,
                query_preflight=True,
            )
            if prepared.short_circuit_empty and not options.fulltext_only(prepared):
                return _empty_result(desktop, generation, prepared, rank_by, limit, epoch_snapshot, encode_ms, cancel)
            if options.fulltext_only(prepared):
                q_vec = None
        scanned = scan_ranked_documents(
            conn,
            prepared,
            q_vec,
            max_docs=MAX_CACHED_DOCS,
            rank_by=rank_by,
            options=options,
            cancel_event=cancel,
        )
        epoch_end = _current_epoch(desktop, root)

    if cancel is not None and cancel.is_set():
        raise VectorSearchError('cancelled', '向量检索已取消。')
    if desktop.generation != generation:
        raise VectorSearchError('cancelled', '资料库已改变，向量检索已取消。')

    if '_rerank' in scanned:
        if epoch_end != epoch_snapshot:
            raise VectorSearchError('session_stale', '候选来源已变化，请重新检索。')
        finish_rerank(scanned, prepared.query, options, cancel)
        if desktop.generation != generation or _current_epoch(desktop, root) != epoch_snapshot:
            raise VectorSearchError('session_stale', '重排期间资料库已变化，请重新检索。')
    query_id = uuid.uuid4().hex
    session = VectorQuerySession(
        query_id=query_id,
        generation=generation,
        query=prepared.query,
        db_epoch=epoch_snapshot,
        library_uuid=prepared.library_uuid,
        index_kind=prepared.index_kind,
        space_id=prepared.space_id or '',
        dimension=int(prepared.dimension or (q_vec.shape[0] if q_vec is not None else 0)),
        filters=prepared.filters,
        scope=prepared.scope,
        allowed_doc_ids=prepared.allowed_doc_ids,
        service_info=prepared.status.get('service') or {},
        coverage=prepared.status.get('coverage'),
        query_vector=q_vec,
        rank_by=rank_by,
        search_info=public_ranking(scanned),
        lexical_query=options.lexical_query,
        passage_groups=scanned.get('passageGroups', {}),
        ranked_docs=scanned['rankedDocs'],
        matched_docs_total=scanned['matchedDocsTotal'],
        scanned_units=scanned['scannedUnits'],
        encode_ms=encode_ms,
        scan_ms=scanned['scanMs'],
    )
    response = bounded({
        'generation': generation,
        'queryId': query_id,
        'query': session.query,
        'limit': limit,
        **_result_prefix(session, limit),
        'scannedUnits': session.scanned_units,
        'encodeMs': round(session.encode_ms, 2),
        'scanMs': round(session.scan_ms, 2),
        'reusedCache': False,
        'reusedQueryVector': source is not None,
        'stale': epoch_end != epoch_snapshot,
        'emptyReason': None,
        'indexKind': session.index_kind,
        'spaceId': session.space_id,
        'dbEpoch': epoch_snapshot,
        'service': session.service_info,
        'coverage': session.coverage,
    })
    with _session_lock(desktop):
        if desktop.generation != generation or (cancel is not None and cancel.is_set()):
            raise VectorSearchError('cancelled', '向量检索已取消。')
        if source is not None and getattr(desktop, '_vector_session', None) is not source:
            raise VectorSearchError('session_expired', '原查询已替换。')
        desktop._vector_session = session
    return response


def passages(desktop, generation: str, params: dict[str, Any], *, cancel: threading.Event | None = None) -> dict[str, Any]:
    """Expand a document or an overlap group within its query session."""
    query_id = params.get('query_id')
    doc_id = params.get('doc_id')
    group_id = params.get('group_id')
    if (doc_id is None) == (group_id is None):
        raise VectorSearchError('invalid_filter', '请指定文献或片段组，两者只能选一。')
    offset = int(params.get('offset', 0))
    limit = int(params.get('limit', 5))

    if not isinstance(query_id, str) or not query_id:
        raise VectorSearchError('session_expired', '缺少向量检索会话标识，请重新检索。')
    with _session_lock(desktop):
        session: VectorQuerySession | None = getattr(desktop, '_vector_session', None)
        if session is None or session.generation != generation or session.query_id != query_id:
            raise VectorSearchError('session_expired', '本次向量检索缓存已失效，请重新检索。')

    with _read_snapshot(desktop, generation, cancel) as (conn, root, current_epoch):
        fetch = fetch_group_passages if group_id is not None else fetch_document_passages
        result = fetch(
            conn,
            session,
            group_id if group_id is not None else doc_id,
            offset=offset,
            limit=limit,
            cancel_event=cancel,
            current_epoch=current_epoch,
        )
        if current_epoch != _current_epoch(desktop, root):
            raise VectorSearchError('session_stale', '读取片段期间资料库已更新，请重新检索。')
        return bounded(result | {'generation': generation})
