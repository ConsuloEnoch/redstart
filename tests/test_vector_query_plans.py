"""CORE-VECTOR-018: page-number lookups must scale with the scored chunks."""
from contextlib import closing

import pytest

from gui import reader_service, vector_service
from gui.desktop_service import DesktopService, readonly
from gui.tasks import TaskManager
from src import chunk_index, db, editions, repo, vector_search
from test_vector_search import DeterministicRaw, _add_doc, _bind, env


def _measure(conn, operation, *args):
    """Count SQLite VM instructions in hundreds, independent of disk speed."""
    ticks = 0

    def tick():
        nonlocal ticks
        ticks += 1
        return 0

    conn.set_progress_handler(tick, 100)
    try:
        result = operation(conn, *args)
    finally:
        conn.set_progress_handler(None, 0)
    return result, ticks


def _rank_and_expand(lib, embedder, did, scope, expected):
    with readonly(lib) as conn:
        # Exclude coverage inspection: these checks target the two score queries.
        prepared = vector_search.prepare_vector_query(conn, lib, '同分', scope=scope)
        query = embedder.embed_query(prepared.query)
        ranked, rank_cost = _measure(conn, vector_search.scan_ranked_documents, prepared, query)
        rows = ranked['rankedDocs']
        assert [row['docId'] for row in rows] == expected
        assert ranked['scannedUnits'] == (8 if scope is None else 7)
        session = vector_search.VectorQuerySession(
            query_id='test', generation='test', query=prepared.query, db_epoch=None,
            library_uuid=prepared.library_uuid, index_kind=prepared.index_kind,
            space_id=prepared.space_id, dimension=prepared.dimension, filters=prepared.filters,
            scope=scope, allowed_doc_ids=prepared.allowed_doc_ids, service_info=prepared.status['service'],
            coverage=prepared.status['coverage'], query_vector=query, ranked_docs=rows,
            matched_docs_total=ranked['matchedDocsTotal'], scanned_units=ranked['scannedUnits'],
            encode_ms=0, scan_ms=ranked['scanMs'],
        )
        expanded, expand_cost = _measure(conn, vector_search.fetch_document_passages, session, did)
        passages = expanded['passages']
        assert [p['pageNo'] for p in passages] == [5, 6, 7]
        assert rows[0]['bestPassage'] == passages[0]
        assert passages[0]['bookPageLabel'] == '新稿 5'
        return rank_cost, expand_cost


@pytest.mark.parametrize('indexes', ['all', 'partial', 'none'])
def test_unrelated_pages_do_not_inflate_vector_ranking_or_expansion(env, indexes):
    lib, service, recipe = env
    recipe['text_chunking'].update(size=40, overlap=0)
    _bind(lib, service, recipe)
    raw = DeterministicRaw(mapping={'同分': [1.] + [0.] * 15})
    embedder = chunk_index.ChunkEmbedder(service, recipe, raw=raw)
    did = _add_doc(lib, '甲', ['同分旧版'], page_labels={1: '旧稿'})
    other = _add_doc(lib, '乙', ['同分乙'])
    chunk_index.embed_missing(lib, embedder)
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        old = conn.execute('SELECT version_uuid FROM document_versions WHERE document_id=?', (did,)).fetchone()
        # 38 characters plus the two page separators give one tied chunk per page.
        vid = editions.new_manual(conn, did, '新稿', [
            {'text': f'同分{i}'.ljust(38, '甲'), 'label': f'新稿 {i}'} for i in range(1, 8)
        ])
        current = conn.execute('SELECT * FROM document_versions WHERE id=?', (vid,)).fetchone()
        editions.adopt(conn, did, current, old[0])
    chunk_index.embed_missing(lib, embedder, doc_ids=[did], version_uuid=current['version_uuid'])
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        # Stale top four require a per-document fallback. A leftover active
        # flag on the other edition must not promote its first page.
        conn.execute("UPDATE text_chunks SET state='active'")
        conn.execute("UPDATE text_chunk_sets SET state='active'")
        conn.execute("""UPDATE chunk_spans SET page_text_hash='stale' WHERE page_id IN
            (SELECT id FROM pages WHERE version_id=? AND page_no<=4)""", (vid,))
        background = repo.create_document(conn, '无向量的其他文献')
        for name in db.PERFORMANCE_INDEXES:
            if indexes == 'none' or (indexes == 'partial' and name not in {'idx_pages_meta', 'idx_pages_id_doc'}):
                conn.execute(f'DROP INDEX {name}')

    def costs():
        return (_rank_and_expand(lib, embedder, did, None, [did, other]),
                _rank_and_expand(lib, embedder, did, [did], [did]))

    before = costs()
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        conn.executemany("""INSERT INTO pages(document_id,page_no,ocr_status,ocr_text)
            VALUES(?,?,'done','无关正文')""", ((background, i) for i in range(1, 2049)))
    after = costs()
    for (rank, expand), (new_rank, new_expand) in zip(before, after, strict=True):
        # Allow small planner variation, but even one instruction per extra
        # page exceeds this margin. No elapsed-time thresholds or SQL aliases.
        assert new_rank <= rank + 10
        assert new_expand <= expand + 10


def test_desktop_cold_filter_and_epoch_change_do_not_recount_coverage(env, monkeypatch):
    lib, service, recipe = env
    _bind(lib, service, recipe)
    first = _add_doc(lib, '甲', ['甲正文'], pub_year='1930')
    second = _add_doc(lib, '乙', ['乙正文'], pub_year='1930')
    raw = DeterministicRaw()
    model = chunk_index.ChunkEmbedder(service, recipe, raw=raw)
    chunk_index.embed_missing(lib, model)
    app = DesktopService(TaskManager())
    generation = app.open(str(lib))['generation']
    request = {'query': '测试', 'expected_space_id': model.name, 'expected_service_id': service['id'],
               'expected_service_revision': service['revision']}
    app._vector_embedder_factory = lambda _: model
    try:
        status = vector_service.status(app, generation)
        assert status['coverage']['coveredDocs'] == 2
        with monkeypatch.context() as m:
            m.setattr(vector_search, '_coverage_summary', lambda *a, **kw: pytest.fail('unexpected page census'))
            warmed = vector_service.search(app, generation, request)
            assert warmed['coverage'] == status['coverage']
            original = model.embed_query

            def change_scope(text):
                with closing(db.connect(lib / db.LIB_DB_NAME)) as writer, writer:
                    writer.execute("UPDATE documents SET pub_year='1940' WHERE id=?", (first,))
                return original(text)

            m.setattr(model, 'embed_query', change_scope)
            narrowed = vector_service.search(app, generation, request | {
                'filters': {'pubFrom': '1930', 'pubTo': '1930'}})
            assert [r['docId'] for r in narrowed['rows']] == [second]
            assert narrowed['coverage'] is None
            more = vector_service.search(app, generation, {'limit': 50, 'reuse_query_id': narrowed['queryId']})
            assert more['rows'] == narrowed['rows'] and more['coverage'] is None
            assert len(raw.query_calls) == 2
        # A fast probe must not masquerade as an exact cached status.
        fresh = vector_service.status(app, generation, filters={'pubFrom': '1930', 'pubTo': '1930'})
        assert fresh['coverage']['coveredDocs'] == fresh['coverage']['totalDocs'] == 1
    finally:
        reader_service.close_monitor(app)


def test_desktop_uncached_preflight_refuses_stale_and_time_excluded_spans(env, monkeypatch):
    lib, service, recipe = env
    _bind(lib, service, recipe)
    first = _add_doc(lib, '甲', ['甲页', '乙页'], page_times={1: (1930, None, 'confirmed')})
    other = _add_doc(lib, '乙', ['无向量'])
    raw = DeterministicRaw()
    model = chunk_index.ChunkEmbedder(service, recipe, raw=raw)
    chunk_index.embed_missing(lib, model, doc_ids=[first])
    app = DesktopService(TaskManager())
    generation = app.open(str(lib))['generation']
    request = {'query': '测试', 'expected_space_id': model.name, 'expected_service_id': service['id'],
               'expected_service_revision': service['revision']}
    app._vector_embedder_factory = lambda _: model
    monkeypatch.setattr(vector_search, '_coverage_summary', lambda *a, **kw: pytest.fail('unexpected page census'))
    try:
        for selection in [{'scope': []}, {'scope': [other]}, {'filters': {'confirmedOnly': True}},
                          {'filters': {'timeFrom': '1930', 'timeTo': '1930'}}]:
            result = vector_service.search(app, generation, request | selection)
            assert not result['rows'] and result['scannedUnits'] == 0
        with closing(db.connect(lib / db.LIB_DB_NAME)) as writer, writer:
            writer.execute("UPDATE chunk_spans SET page_text_hash='bad' WHERE ordinal=1")
        assert not vector_service.search(app, generation, request)['rows']
        assert not raw.query_calls
    finally:
        reader_service.close_monitor(app)


def test_progressive_query_checks_all_documents_not_just_counted_prefix(env, monkeypatch):
    lib, service, recipe = env
    _bind(lib, service, recipe)
    _add_doc(lib, '尚无向量', ['第一篇'])
    did = _add_doc(lib, '已完成', ['第二篇'])
    raw = DeterministicRaw()
    model = chunk_index.ChunkEmbedder(service, recipe, raw=raw)
    chunk_index.embed_missing(lib, model, doc_ids=[did])
    app = DesktopService(TaskManager())
    generation = app.open(str(lib))['generation']
    app._vector_embedder_factory = lambda _: model
    monkeypatch.setattr(vector_search, '_STATUS_PAGE_BUDGET', 1)
    monkeypatch.setattr(vector_search, '_STATUS_SECONDS', 0)
    try:
        part = vector_service.status(app, generation, progressive=True)
        assert part['coverageProgress'] == {'completed': 1, 'total': 2}
        assert 'coverage' not in part and not raw.query_calls
        target = part['queryBinding']
        assert 'key_ref' not in target['service'] and 'key_env' not in target['service']
        request = {'query': '第二篇', 'expected_space_id': target['spaceId'],
                   'expected_service_id': target['service']['serviceId'],
                   'expected_service_revision': target['service']['revision']}
        with pytest.raises(vector_search.VectorSearchError, match='配置已更新'):
            vector_service.search(app, generation, request | {'expected_service_revision': 'outdated'})
        assert not raw.query_calls
        found = vector_service.search(app, generation, request)
        assert [row['docId'] for row in found['rows']] == [did]
        assert found['coverage'] is None and len(raw.query_calls) == 1
        done = vector_service.status(app, generation, progressive=True, cursor=part['cursor'])
        assert done['coverage']['coveredDocs'] == 1 and done['coverage']['eligiblePages'] == 2
        assert len(raw.query_calls) == 1
    finally:
        reader_service.close_monitor(app)
