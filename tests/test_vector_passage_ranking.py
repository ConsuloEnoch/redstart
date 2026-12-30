"""Passage ranking contracts on isolated libraries with synthetic, local vectors."""
from contextlib import closing
import threading

import numpy as np
import pytest

from gui.desktop_service import readonly
from gui.electron_sidecar import PROTOCOL_VERSION, SidecarProtocol
from src import chunk_index, config, db, editions, processing, reader, repo, vector_search
from test_vector_search import DeterministicRaw, _add_doc, _bind, env
from test_vector_sidecar import SinkStream


def _index(env, *, overlap=0):
    lib, svc, recipe = env
    recipe['text_chunking'].update(size=40, overlap=overlap)
    _bind(lib, svc, recipe)
    raw = DeterministicRaw(mapping={
        '铁路': [1., 0.] + [0.] * 14,
        '车站': [0.8, 0.6] + [0.] * 14,
        '通告': [0., 1.] + [0.] * 14,
    })
    model = chunk_index.ChunkEmbedder(svc, recipe, raw=raw)
    chunk_index.embed_missing(lib, model)
    return model


def _rank(lib, model, k=20, *, scope=None, filters=None):
    with readonly(lib) as conn:
        prepared = vector_search.prepare_vector_query(conn, lib, '铁路', filters=filters, scope=scope)
        return vector_search.scan_ranked_documents(
            conn, prepared, model.embed_query('铁路'), rank_by='passage', max_docs=k)


def _start(passage):
    return passage['spans'][0]['ranges'][0]['start']


@pytest.fixture
def scored_batches(monkeypatch):
    """Count actual scores rather than trusting a response's scannedUnits."""
    sizes = []
    original = vector_search._scores

    def record(matrix, query):
        sizes.append(len(matrix))
        return original(matrix, query)

    monkeypatch.setattr(vector_search, '_scores', record)
    return sizes


def test_global_top_k_matches_exhaustive_cosines_after_stale_hits(env, monkeypatch, scored_batches):
    lib, _, _ = env
    # The stale prefix is longer than the initial 100-candidate window. Every
    # genuine news item has its own 40-codepoint range on the same newspaper page.
    stale = 105
    stories = [f'铁路消息第{i}则'.ljust(40, '甲') for i in range(stale + 7)]
    stories.extend(['通告'.ljust(40, '乙'), '车站售票'.ljust(40, '丙')])
    issue = _add_doc(lib, '甲报第一期', [''.join(stories)], page_labels={1: '第八版'})
    other = _add_doc(lib, '乙报第一期', ['铁路沿线运价'])
    _add_doc(lib, '丙报第一期', ['通告'])
    model = _index(env)
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("""UPDATE chunk_spans SET page_text_hash='stale' WHERE page_start < ?
                        AND page_id IN (SELECT id FROM pages WHERE document_id=?)""", (stale * 40, issue))
        # Independent reference for this single-page, disjoint, unfiltered corpus.
        # The query is the first basis vector, so cosine is x[0] / norm(x).
        expected = []
        for row in conn.execute("""
                SELECT v.vec, p.document_id, p.page_no, p.ocr_text, s.page_start, s.chunk_id, s.page_text_hash
                FROM chunk_vectors v JOIN chunk_spans s ON s.chunk_id=v.chunk_id
                JOIN pages p ON p.id=s.page_id"""):
            if row['page_text_hash'] != reader.text_hash(row['ocr_text']):
                continue
            vec = np.frombuffer(row['vec'], dtype='<f4').astype(np.float64)
            expected.append((-vec[0] / np.linalg.norm(vec), row['document_id'],
                             row['page_no'], row['page_start'], row['chunk_id']))
    expected.sort()
    monkeypatch.setattr(vector_search, 'SCAN_BATCH_SIZE', 3)
    result = _rank(lib, model, k=9)
    rows = result['rankedDocs']
    assert result['rankBy'] == 'passage' and result['matchedDocsTotal'] == 2
    assert result['scannedUnits'] == len(expected) + stale
    assert [row['rank'] for row in rows] == list(range(1, 10))
    assert [row['docId'] for row in rows] == [issue] * 7 + [other, issue]
    assert [row['bestPassage']['chunkId'] for row in rows] == [entry[-1] for entry in expected[:9]]
    assert [row['score'] for row in rows] == pytest.approx([-entry[0] for entry in expected[:9]])
    assert [_start(row['bestPassage']) for row in rows[:7]] == [40 * i for i in range(stale, stale + 7)]
    assert all(row['bestPassage']['bookPageLabel'] == '第八版' for row in rows[:7])
    assert len({r['hitId'] for r in rows}) == len({r['groupId'] for r in rows}) == 9
    # The same ties must break identically even at a different batch boundary.
    monkeypatch.setattr(vector_search, 'SCAN_BATCH_SIZE', 19)
    assert _rank(lib, model, k=7)['rankedDocs'] == rows[:7]
    assert sum(scored_batches) == 2 * (len(expected) + stale)


@pytest.mark.parametrize('overlap,length,groups', [
    (5, 110, {0: [], 35: [], 70: []}),  # ordinary overlap, not duplicates
    (31, 58, {0: [], 9: [], 18: []}),
    (32, 56, {0: [8], 16: []}),  # 80% boundary, no transitive merge
    (36, 56, {0: [4, 8], 12: [16]}),
    (5, 41, {0: [35]}),  # 5 of the final 6 characters overlap
])
def test_fold_only_direct_overlap_with_representative_in_same_source(env, overlap, length, groups):
    lib, _, _ = env
    body = ('铁路' * length)[:length]
    _add_doc(lib, '同一期两份原件', [body, body], separate_files=True)
    result = _rank(lib, _index(env, overlap=overlap))
    rows = result['rankedDocs']
    assert len(rows) == 2 * len(groups)
    assert len({r['bestPassage']['spans'][0]['sourceFileId'] for r in rows}) == 2
    for page in (1, 2):
        page_rows = [r for r in rows if r['bestPassage']['pageNo'] == page]
        assert [_start(r['bestPassage']) for r in page_rows] == list(groups)
        for row in page_rows:
            best = row['bestPassage']
            members = result['passageGroups'].get(row['groupId'], [])
            assert row['passageCount'] == 1 + len(members)
            assert [_start(p) for p in members] == groups[_start(best)]
            assert all(p['pageNo'] == page and p['chunkId'] != best['chunkId'] for p in members)


@pytest.mark.parametrize('damage', [
    'page_start=page_start+1, page_end=page_end+1',
    'page_end=1000',
    'chunk_end=chunk_end+1',
])
def test_incorrect_positions_are_not_ranked_even_when_the_page_hash_matches(env, damage):
    lib, _, _ = env
    _add_doc(lib, '同版两则', ['铁路'.ljust(40, '甲') + '车站'.ljust(40, '乙')])
    model = _index(env)
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        conn.execute(f'UPDATE chunk_spans SET {damage} WHERE page_start=0')
    row, = _rank(lib, model)['rankedDocs']
    assert _start(row['bestPassage']) == 40
    assert row['passageCount'] == 1


def test_highest_scoring_window_represents_group_even_when_not_first_in_text(env):
    lib, _, _ = env
    # Three windows at 0/8/16. Only 8 and 16 contain the query. The low-scoring
    # window at 0 belongs to 8, even though a second document outranks it.
    doc = _add_doc(lib, '合成公报', ['通告'.ljust(40, '甲') + '铁路'.ljust(16, '乙')])
    _add_doc(lib, '其他报刊', ['车站'])
    result = _rank(lib, _index(env, overlap=32), k=1)
    row, = result['rankedDocs']
    assert row['docId'] == doc and _start(row['bestPassage']) == 8
    assert row['passageCount'] == 3
    assert [_start(p) for p in result['passageGroups'][row['groupId']]] == [16, 0]


@pytest.mark.parametrize('step,expected_counts', [(7, [2]), (8, [1, 1])])
def test_overlap_counts_source_characters_on_both_pages_not_join_separators(env, step, expected_counts):
    lib, _, _ = env
    # Two 40-character windows each cover 38 original characters plus two
    # synthetic newlines. They share 31/38 (fold) or 30/38 (keep separate).
    _add_doc(lib, '续版', ['铁路' * 10, '铁路' * 9 + '甲' * step])
    result = _rank(lib, _index(env, overlap=40 - step))
    assert [row['passageCount'] for row in result['rankedDocs']] == expected_counts
    assert all(row['bestPassage']['pageNos'] == [1, 2] for row in result['rankedDocs'])


def test_non_adopted_edition_cannot_supply_better_scoring_hits(env):
    lib, _, _ = env
    doc = _add_doc(lib, '同一报刊的版本', ['铁路旧稿'], page_labels={1: '旧版'})
    model = _index(env)
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        prior = conn.execute('SELECT version_uuid FROM document_versions WHERE document_id=?', (doc,)).fetchone()
        vid = editions.new_manual(conn, doc, '校订本', [{'text': '车站新稿', 'label': '新版'}])
        current = conn.execute('SELECT * FROM document_versions WHERE id=?', (vid,)).fetchone()
        editions.adopt(conn, doc, current, prior[0])
    chunk_index.embed_missing(lib, model, doc_ids=[doc], version_uuid=current['version_uuid'])
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        # Even stale activity flags cannot override the adopted edition.
        conn.execute("UPDATE text_chunks SET state='active'")
        conn.execute("UPDATE text_chunk_sets SET state='active'")
    result = _rank(lib, model, scope=[doc])
    row, = result['rankedDocs']
    assert row['bestPassage']['bookPageLabel'] == '新版'
    assert row['bestPassage']['text'] == '车站新稿'
    assert result['scannedUnits'] == 1


def test_combined_filters_apply_to_all_cross_page_spans_before_top_k(env):
    lib, _, _ = env
    confirmed = (1932, None, 'confirmed')

    def issue(title, *, tag='交通', year='1935', end=confirmed, text='铁路'):
        return _add_doc(lib, title, [text + '消息上半', '下半续完'], tag=tag, pub_year=year,
                        page_times={1: confirmed, 2: end}, page_labels={1: '第七版', 2: '第八版'})

    scope = [issue('仅首版在范围', end=(1940, None, 'confirmed')),
             issue('续版待定', end=(1932, None, 'pending')),
             issue('出版年排除', year='1936'), issue('标签排除', tag='教育')]
    issue('圈定以外')
    target = issue('目标期', text='车站')
    model = _index(env)
    filters = dict(tag='交通', pubFrom='1935', pubTo='1935', timeFrom='1932', timeTo='1932',
                   confirmedOnly=True)
    result = _rank(lib, model, k=1, scope=scope + [target], filters=filters)
    assert result['scannedUnits'] == 1
    row, = result['rankedDocs']
    assert row['docId'] == target
    spans = row['bestPassage']['spans']
    assert [span['bookPageLabel'] for span in spans] == ['第七版', '第八版']
    assert all(span['ranges'] and span['textVersion'] and span['pageUuid'] for span in spans)
    assert len({span['sourceFileId'] for span in spans}) == 1


def test_legacy_ranking_keeps_each_page_without_inventing_ranges(env, monkeypatch):
    lib, _, _ = env
    profile = dict(deployment='cloud', adapter='openai-compatible', provider='custom',
                   model='legacy-v1', dim=8, max_tokens=512)
    monkeypatch.setattr(config, 'load_config', lambda *_: {'processing': {'profile': 'legacy'}})
    monkeypatch.setattr(processing, 'resolve_profile', lambda library=None: {
        'id': 'legacy', 'name': '旧页索引', 'embedding': profile})
    doc = _add_doc(lib, '旧报', ['铁路始发', '铁路抵达'])
    vec = np.eye(1, 8, dtype='<f4')[0]
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        for page in conn.execute('SELECT id FROM pages WHERE document_id=?', (doc,)):
            repo.set_page_vector(conn, page['id'], processing.vector_space(profile), 8, vec.tobytes(), 4)
    with readonly(lib) as conn:
        prepared = vector_search.prepare_vector_query(conn, lib, '铁路')
        result = vector_search.scan_ranked_documents(conn, prepared, vec, rank_by='passage')
    rows = result['rankedDocs']
    assert [r['bestPassage']['pageNo'] for r in rows] == [1, 2]
    assert len({r['hitId'] for r in rows}) == 2
    for row in rows:
        best = row['bestPassage']
        assert row['granularity'] == best['granularity'] == 'page'
        assert best['chunkId'] is None and best['spans'][0]['ranges'] == []


def test_passage_scan_observes_cancellation_between_batches(env, monkeypatch):
    lib, _, _ = env
    _add_doc(lib, '中断查询', ['铁路' * 160])
    model = _index(env)
    cancel = threading.Event()
    original = vector_search._scores

    def cancel_after_score(matrix, query):
        scores = original(matrix, query)
        cancel.set()
        return scores

    monkeypatch.setattr(vector_search, 'SCAN_BATCH_SIZE', 2)
    monkeypatch.setattr(vector_search, '_scores', cancel_after_score)
    with readonly(lib) as conn:
        prepared = vector_search.prepare_vector_query(conn, lib, '铁路')
        with pytest.raises(vector_search.VectorSearchError) as error:
            vector_search.scan_ranked_documents(conn, prepared, model.embed_query('铁路'),
                                                rank_by='passage', cancel_event=cancel)
    assert error.value.code == 'cancelled'


def test_sidecar_caches_top_50_groups_and_rejects_old_group_after_edit(env, scored_batches):
    lib, svc, _ = env
    # The first issue fills 22 groups, so the 10/20 prefix contains just
    # that issue, whereas the 50 prefix includes both. Each full group has
    # 8 neighbours that overlap the representative directly.
    doc = _add_doc(lib, '合成晚报', ['铁路' * 117])
    _add_doc(lib, '合成晨报', ['铁路' * 250])
    model = _index(env, overlap=39)
    sink = SinkStream()
    sidecar = SidecarProtocol(demo=False, stream=sink)
    sidecar.desktop._vector_embedder_factory = lambda _: model

    def call(key, method, params, *, error=None):
        sidecar.submit(dict(v=PROTOCOL_VERSION, id=key, method=method, params=params))
        frame = sink.wait_for(key)
        if error:
            assert not frame['ok'] and frame['error']['code'] == error, frame
            return
        assert frame['ok'], frame
        return frame['result']

    try:
        gen = call('open', 'library.open', {'path': str(lib)})['generation']
        request = dict(generation=gen, query='铁路', rank_by='passage', expected_space_id=model.name,
                       expected_service_id=svc['id'], expected_service_revision=svc['revision'])
        empty = call('empty', 'vector.search', request | {'scope': []})
        assert empty['rankBy'] == 'passage' and empty['rows'] == []
        call('invalid', 'vector.search', request | {'rank_by': 'unknown'}, error='invalid_filter')
        call('null-cache', 'vector.search', request | {'reuse_query_id': None}, error='session_expired')
        assert model.raw_provider.query_calls == []
        first = call('query', 'vector.search', request)
        assert first['rankBy'] == 'passage' and first['total'] == len(first['rows']) == 20
        assert first['cachedTotal'] == 50 and first['matchedDocsTotal'] == 1
        assert 'passageGroups' not in first
        cached = dict(generation=gen, reuse_query_id=first['queryId'], rank_by='passage')
        call('wrong-mode', 'vector.search', cached | {'rank_by': 'document'}, error='session_expired')
        for limit in (10, 50, 20):
            more = call(f'limit-{limit}', 'vector.search', cached | {'limit': limit})
            assert more['reusedCache'] and more['rankBy'] == 'passage'
            assert len(more['rows']) == more['total'] == limit
            assert more['matchedDocsTotal'] == (2 if limit == 50 else 1)
            assert more['rows'][:20] == first['rows'][:limit]
            assert len({r['hitId'] for r in more['rows']}) == limit

        row = first['rows'][0]
        assert row['passageCount'] == 9 and _start(row['bestPassage']) == 0
        group = dict(generation=gen, query_id=first['queryId'], group_id=row['groupId'])
        first_page = call('members', 'vector.passages', group)
        next_page = call('next', 'vector.passages', group | {'offset': 5})
        assert first_page['groupId'] == row['groupId'] and first_page['docId'] == doc
        assert first_page['total'] == next_page['total'] == 8
        assert first_page['hasMore'] and not next_page['hasMore']
        assert [_start(p) for p in first_page['passages']] == [1, 2, 3, 4, 5]
        assert [_start(p) for p in next_page['passages']] == [6, 7, 8]
        other = call('other', 'vector.passages', group | {'group_id': first['rows'][1]['groupId']})
        assert [_start(p) for p in other['passages']] == [10, 11, 12, 13, 14]
        call('forged', 'vector.passages', group | {'group_id': 'absent'}, error='invalid_filter')
        call('old-style', 'vector.passages', dict(generation=gen, query_id=first['queryId'], doc_id=doc),
             error='invalid_filter')

        with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
            page = conn.execute('SELECT * FROM pages WHERE document_id=?', (doc,)).fetchone()
            edited = reader.save_text(conn, page, '校订正文', commit_id='edit-news',
                                      expected_version=row['bestPassage']['spans'][0]['textVersion'])
            assert edited['saved']
        call('stale', 'vector.passages', group, error='session_stale')
        call('empty-again', 'vector.search', request | {'scope': []})
        call('superseded-group', 'vector.passages', group, error='session_expired')
        call('superseded-cache', 'vector.search', cached, error='session_expired')
        assert model.raw_provider.query_calls == ['铁路']
        assert sum(scored_batches) == first['scannedUnits'] == 195 + 461
    finally:
        sidecar.close()
