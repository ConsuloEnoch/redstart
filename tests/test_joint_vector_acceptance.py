"""End-to-end local evidence checks across search, corrections and snapshot restore."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gc
import shutil
import socket

import pytest

from src import backup, chunk_index, db, location_uri, reader, repo, vector_acceleration
from src import vector_maintenance, vector_search
from src.business_pipeline import bind_index
from src.mcp_server import ShiliaoMcpServer
from src.service_errors import ServiceError
from test_vector_ingestion import add
from test_vector_search import DeterministicRaw, env


QUESTION = '沪宁铁路怎样调整客货运输？'
OLD = '沪宁铁路货车改在东站装卸'
NEW = '沪宁铁路货车改在西站装卸'
OTHER = '沪宁铁路晚班旅客列车增开一班'
TAIL = '本报接车务处来函称' + '运价及班次另候公布' * 3
ORIGINAL = f'𠮷字第一号，{OLD}。\n\n客运再讯，{OTHER}。\n' + TAIL.ljust(36, '续') + '铁路续讯。'
CORRECTED = ORIGINAL.replace(OLD, NEW)


@pytest.fixture
def papers(env, monkeypatch):
    """Use real text ingestion and file provenance, with only the model replaced."""
    root, service, recipe = env
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **kw: pytest.fail('offline synthetic test'))
    doc = add(root, ORIGINAL + '\f沪宁铁路售票处迁往新址。', '合成商报第十期')
    excluded = add(root, '沪宁铁路货车改在南站装卸。', '合成商报第十一期')
    raw = DeterministicRaw(16, mapping={'铁路': [1.] + [0.] * 15})
    recipe['text_chunking'].update(mode='structured', size=40, overlap=5)
    engine = chunk_index.ChunkEmbedder(service, recipe, raw=raw)
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        for did, year in [(doc, '1934'), (excluded, '1935')]:
            repo.apply_meta(conn, did, {'doc_type': '报纸', 'pub_year': year}, 'manual', commit=False)
        conn.execute("""INSERT INTO page_labels(document_id,scan_page_no,book_page_label)
                        VALUES(?,1,'第三版')""", (doc,))
        bind_index(conn, {'config': {'parser': {'enabled': False},
                   'embedding': {'enabled': True, 'model_id': service['id'], **recipe}},
                   'services': {'embedding': service}})
    assert not chunk_index.embed_missing(root, engine)['failed_stages']
    vector_maintenance.run(root, 'select', space_id=engine.name)
    assert vector_maintenance.run(root, 'build')['verified']
    monkeypatch.setattr(vector_search, '_build_interactive_embedder', lambda *_: engine)
    return root, doc, engine, ShiliaoMcpServer({'papers': root}, allow_remote=True)


def _query(server, **changes):
    return server.call_tool('vector_search', dict(
        library_id='papers', query=QUESTION, rank_by='passage', search_mode='fast',
        retrieval='hybrid', lexical_query='沪宁铁路', pubFrom='1934', pubTo='1934',
    ) | changes)


def _review(server, result):
    return server.call_tool('vector_search', dict(
        library_id='papers', rescan_query_id=result['queryId'], search_mode='exact'))


def _group(result):
    row, = [r for r in result['rows'] if r['passageCount'] > 1]
    return dict(library_id='papers', query_id=result['queryId'], group_id=row['groupId'])


def _read_and_verify(server, doc, result, expected):
    assert result['matchedDocsTotal'] == 1 and {r['docId'] for r in result['rows']} == {doc}
    assert len(result['rows']) == len({r['hitId'] for r in result['rows']}) == 4
    identified = []
    for quote in (OLD if expected == ORIGINAL else NEW, OTHER):
        hit, = [row for row in result['rows'] if quote in row['bestPassage']['text']]
        identified.append(hit['hitId'])
        span, = hit['bestPassage']['spans']
        target = dict(library_id='papers', doc_id=doc, page_no=span['pageNo'],
                      expected_text_version=span['textVersion'])
        page = server.call_tool('read_page', target)
        assert page['text'] == expected and page['bookPageLabel'] == '第三版'
        assert any(ref['fileId'] == span['sourceFileId'] and ref['sourcePageNo'] == 1
                   for ref in page['sourceRefs'])
        link = location_uri.parse_location_uri(span['locationUri'])
        assert all(link[k] == page['location'][k] for k in
                   ('libraryUuid', 'documentUuid', 'pageUuid', 'textVersion', 'bookPageLabel'))
        interval, = link['ranges']
        assert quote in expected[interval['start']:interval['end']]
        cited = server.call_tool('cite_source', target | {'quote': quote})
        loc = location_uri.parse_location_uri(cited['locationUri'])
        assert '[N]' in cited['citation'] and cited['quoteCheck']['status'] == 'resolved'
        assert loc['pageUuid'] == link['pageUuid'] and loc['textVersion'] == page['textVersion']
        assert loc['ranges'] == [{'start': expected.index(quote), 'end': expected.index(quote) + len(quote)}]
    assert identified[0] != identified[1]
    # The shared phrase is ambiguous. Never publish a fabricated exact offset.
    ambiguous = server.call_tool('cite_source', target | {'quote': '沪宁铁路'})
    assert ambiguous['quoteCheck']['status'] == 'needs_review'
    assert 'ranges' not in location_uri.parse_location_uri(ambiguous['locationUri'])
    return target


def _correct(root, doc):
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        page = repo.get_page(conn, doc, 1)
        changed = reader.save_text(conn, page, CORRECTED, expected_version=reader.text_hash(ORIGINAL),
                                   commit_id='synthetic-station-correction')
        assert changed['saved']


def _stale(server, result, target):
    for tool, params, code in (
        ('read_page', target, 'text_version_stale'),
        ('cite_source', target | {'quote': OLD}, 'text_version_stale'),
        ('vector_passages', _group(result), 'session_stale'),
        ('vector_search', dict(library_id='papers', rescan_query_id=result['queryId'],
                               search_mode='exact'), 'session_stale'),
    ):
        with pytest.raises(ServiceError) as error:
            server.call_tool(tool, params)
        assert error.value.code == code


def test_same_question_from_fast_evidence_to_correction_reembedding_and_restore(papers, tmp_path):
    root, doc, engine, server = papers
    quick = _query(server)
    assert quick['searchMode'] == 'fast' and quick['indexBackend'] == 'numpy_mmap'
    exact = _review(server, quick)
    assert exact['searchMode'] == 'exact' and exact['reusedQueryVector'] and not exact['egress']['sent']
    assert exact['rows'] == quick['rows'] and exact['queryId'] != quick['queryId']
    hidden = server.call_tool('vector_passages', _group(exact))
    assert hidden['total'] == 1 and hidden['docId'] == doc
    member, = hidden['passages']
    loc = location_uri.parse_location_uri(member['spans'][0]['locationUri'])
    position, = loc['ranges']
    assert ORIGINAL[position['start']:position['end']] == member['text']
    target = _read_and_verify(server, doc, exact, ORIGINAL)
    assert engine.raw_provider.query_calls == [QUESTION]
    gc.collect()
    snapshot = backup.backup(root, out_dir=tmp_path / 'snapshots')['snapshot']

    _correct(root, doc)
    _stale(server, quick, target)
    _stale(server, exact, target)
    assert engine.raw_provider.query_calls == [QUESTION]
    # Text search can already see the correction, before vectors are restored.
    current = _query(server)
    assert current['deltaUnits'] > 0 and current['indexBackend'] == 'numpy_mmap'
    page_one = [row['bestPassage'] for row in current['rows'] if row['bestPassage']['pageNo'] == 1]
    assert any(NEW in p['text'] for p in page_one) and all(OLD not in p['text'] for p in page_one)
    assert all(p['retrieval'] == 'fulltext' and p['chunkId'] is None for p in page_one)
    refreshed = chunk_index.embed_missing(root, engine, doc_ids=[doc], page_selection='1')
    assert refreshed['embedded'] == 1 and refreshed['reused_chunks'] == 3
    updated = _query(server)
    assert updated['deltaUnits'] > 0 and updated['indexBackend'] == 'numpy_mmap'
    assert _review(server, updated)['rows'] == updated['rows']
    revised_target = _read_and_verify(server, doc, updated, CORRECTED)
    old_quote = server.call_tool('cite_source', revised_target | {'quote': OLD})
    assert old_quote['quoteCheck']['status'] == 'orphaned'
    assert revised_target['expected_text_version'] != target['expected_text_version']

    # Same directory and library UUID. The restored DB must still reject the
    # newer query, fall back safely, and reproduce the original citations.
    gc.collect()
    backup.restore(root, snapshot, pre_backup=False)
    _stale(server, updated, revised_target)
    restored = _query(server)
    assert restored['indexBackend'] == 'sqlite' and restored['fallbackReason']
    assert _read_and_verify(server, doc, restored, ORIGINAL) == target
    assert vector_maintenance.run(root, 'build')['verified']
    rebuilt = _query(server)
    assert rebuilt['indexBackend'] == 'numpy_mmap' and rebuilt['deltaUnits'] == 0
    assert rebuilt['rows'] == restored['rows'] == quick['rows']
    assert engine.raw_provider.query_calls == [QUESTION] * 5


def test_writer_commits_during_matrix_scan_without_mixing_source_versions(papers, monkeypatch):
    root, doc, engine, server = papers
    original_score = vector_acceleration._score_file
    with ThreadPoolExecutor(1) as writer, monkeypatch.context() as hooks:
        def concurrently(*args, **kwargs):
            # The ranking transaction has acquired its read snapshot. Force a
            # real second connection to commit before any evidence is hydrated.
            writer.submit(_correct, root, doc).result(timeout=10)
            return original_score(*args, **kwargs)
        hooks.setattr(vector_acceleration, '_score_file', concurrently)
        prior = _query(server)
    assert prior['indexBackend'] == 'numpy_mmap' and prior['deltaUnits'] == 0
    page = [r['bestPassage'] for r in prior['rows'] if r['bestPassage']['pageNo'] == 1]
    assert any(OLD in p['text'] for p in page) and all(NEW not in p['text'] for p in page)
    assert {p['spans'][0]['textVersion'] for p in page} == {reader.text_hash(ORIGINAL)}
    _stale(server, prior, dict(library_id='papers', doc_id=doc, page_no=1,
                               expected_text_version=reader.text_hash(ORIGINAL)))
    fresh = _query(server)
    assert fresh['deltaUnits'] > 0 and fresh['egress']['sent']
    assert any(NEW in r['bestPassage']['text'] for r in fresh['rows'])
    assert all(OLD not in r['bestPassage']['text'] for r in fresh['rows'])
    assert engine.raw_provider.query_calls == [QUESTION, QUESTION]


def test_filter_change_during_encoding_and_wrong_library_do_not_reuse_evidence(papers, tmp_path, monkeypatch):
    root, doc, engine, _ = papers
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    for path in db.MIGRATIONS_DIR.glob('*.sql'):
        if int(path.name[:3]) <= 17:
            shutil.copy2(path, scripts / path.name)
    with closing(db.connect(legacy / db.LIB_DB_NAME)) as conn:
        assert db.run_migrations(conn, scripts)[-1] == 17
    server = ShiliaoMcpServer({'papers': root, 'legacy': legacy}, allow_remote=True)
    with pytest.raises(ServiceError) as old:
        _query(server, library_id='legacy')
    assert old.value.code == 'schema_upgrade_required'
    with closing(db.connect(legacy / db.LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT max(version) FROM schema_migrations').fetchone()[0] == 17
    with pytest.raises(vector_search.VectorSearchError) as reverse:
        _query(server, pubFrom='1936', pubTo='1934')
    assert reverse.value.code == 'invalid_filter'
    assert not engine.raw_provider.query_calls
    baseline = _query(server)
    with pytest.raises(ServiceError) as wrong_alias:
        server.call_tool('vector_passages', _group(baseline) | {'library_id': 'legacy'})
    assert wrong_alias.value.code == 'session_stale'
    with pytest.raises(ServiceError) as changed_scope:
        server.call_tool('vector_search', dict(library_id='papers', rescan_query_id=baseline['queryId'],
                                               search_mode='exact', pubTo='1935'))
    assert changed_scope.value.code == 'invalid_input'

    def change_year():
        with closing(db.connect(root / db.LIB_DB_NAME)) as conn:
            repo.apply_meta(conn, doc, {'pub_year': '1933'}, 'manual')

    initial = engine.embed_query
    with ThreadPoolExecutor(1) as writer, monkeypatch.context() as hooks:
        def encode(query):
            vec = initial(query)
            writer.submit(change_year).result(timeout=10)
            return vec
        hooks.setattr(engine, 'embed_query', encode)
        with pytest.raises(ServiceError) as changed:
            _query(server)
    assert changed.value.code == 'session_stale'
    with pytest.raises(ServiceError) as expired:
        _review(server, baseline)
    assert expired.value.code == 'session_stale'
    empty = _query(server)
    assert not empty['rows'] and not empty['egress']['sent']
    assert engine.raw_provider.query_calls == [QUESTION, QUESTION]
