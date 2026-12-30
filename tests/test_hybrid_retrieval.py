"""Second-stage, offline end-to-end retrieval contracts."""
from contextlib import closing
import json
import socket
import sys

import pytest

from gui.electron_sidecar import PROTOCOL_VERSION, SidecarProtocol
from src import chunk_index, cli, vector_ai, vector_search
from src.mcp_server import ShiliaoMcpServer
from src.model_access.contracts import ModelError
from src.model_access.services import save_service
from src.service_errors import ServiceError
from test_vector_search import DeterministicRaw, _add_doc, _bind, env
from test_vector_sidecar import SinkStream


@pytest.fixture
def papers(env, monkeypatch):
    lib, service, business = env
    monkeypatch.setattr(socket.socket, 'connect', lambda *args: pytest.fail('no external requests'))
    business['text_chunking'].update(size=40, overlap=0)
    raw = DeterministicRaw(16, mapping={
        '铁路': [1., 0.] + [0.] * 14,
        '义赈会': [0.8, 0.6] + [0.] * 14,
        '通告': [0., 1.] + [0.] * 14,
    })
    model = chunk_index.ChunkEmbedder(service, business, raw=raw)
    _bind(lib, service, business)
    issue = _add_doc(lib, '甲报', ['铁路局调价。'.ljust(40, '甲') + '义赈会今日开仓放粮。'.ljust(40, '乙')
                                   + '通告'.ljust(40, '丙')], tag='本埠', pub_year='1930',
                     page_times={1: (1928, None, 'confirmed')}, page_labels={1: '第二版'})
    _add_doc(lib, '乙报', ['义赈会外地消息。'], pub_year='1931', page_times={1: (1931, None, 'confirmed')})
    chunk_index.embed_missing(lib, model)
    other = _add_doc(lib, '丙报', ['城东车马。义赈会又募棉衣。'], pub_year='1930', tag='本埠')
    monkeypatch.setattr(vector_search, '_build_interactive_embedder', lambda *_: model)
    return lib, service, model, issue, other


def _search(server, **overrides):
    args = dict(library_id='test', query='铁路', rank_by='passage', retrieval='hybrid',
                lexical_query='义赈会')
    return server.call_tool('vector_search', args | overrides)


def _run(monkeypatch, capsys, root, action, *options):
    monkeypatch.setattr(sys, 'argv', ['sk', 'vector', str(root), action, '--json', *options])
    cli.main()
    return json.loads(capsys.readouterr().out)


def test_independent_lexical_votes_and_nonvector_evidence(papers, monkeypatch, capsys):
    lib, service, model, issue, other = papers
    server = ShiliaoMcpServer({'test': lib}, allow_remote=True)
    result = _search(server, scope=[issue, other])
    assert result['retrieval'] == 'hybrid' and result['scoreKind'] == 'rrf'
    rows = result['rows']
    assert rows[0]['retrieval'] == 'hybrid'
    assert rows[0]['bestPassage']['spans'][0]['ranges'] == [{'start': 40, 'end': 80}]
    assert rows[0]['bestPassage']['vectorRank'] == 2
    assert rows[0]['score'] == pytest.approx(1 / 62 + 1 / (60 + rows[0]['bestPassage']['lexicalRank']))
    literal, = (r for r in rows if r['docId'] == other)
    assert literal['retrieval'] == 'fulltext' and literal['bestPassage']['chunkId'] is None
    assert '义赈会' in literal['bestPassage']['snippet']
    assert literal['bestPassage']['spans'][0]['locationUri']
    first = next(r for r in rows if r['bestPassage']['text'].startswith('铁路'))
    assert first['retrieval'] == 'vector' and first['bestPassage']['lexicalRank'] is None
    cli_result = _run(monkeypatch, capsys, lib, 'search', '--docs', f'{issue},{other}',
                      '--query', '铁路', '--rank-by', 'passage', '--retrieval', 'hybrid',
                      '--lexical-query', '义赈会', '--allow-remote')
    assert cli_result['rows'] == rows
    empty = _search(server, scope=[])
    assert not empty['egress']['sent'] and not empty['rows']
    local = _search(server, scope=[other])
    assert local['retrieval'] == 'fulltext' and not local['egress']['sent']
    assert [row['docId'] for row in local['rows']] == [other]
    assert model.raw_provider.query_calls == ['铁路', '铁路']


def test_fast_parity_filters_and_no_index_fallback(papers, monkeypatch, capsys):
    lib, _, model, issue, other = papers
    server = ShiliaoMcpServer({'test': lib}, allow_remote=True)
    index = _run(monkeypatch, capsys, lib, 'spaces')
    assert index['currentSpaceId'] == model.name
    assert _run(monkeypatch, capsys, lib, 'estimate')['requiredBytes'] > 0
    unavailable = _search(server, search_mode='fast')
    assert unavailable['searchMode'] == 'exact' and unavailable['fallbackReason']
    assert _run(monkeypatch, capsys, lib, 'build')['ready']
    assert _run(monkeypatch, capsys, lib, 'verify')['verified']
    exact = _search(server)
    fast = _search(server, search_mode='fast')
    assert fast['requestedMode'] == fast['searchMode'] == 'fast'
    assert fast['rows'] == exact['rows']
    reuse = {'library_id':'test', 'rescan_query_id': fast['queryId'], 'search_mode':'exact'}
    before = len(model.raw_provider.query_calls)
    reviewed = server.call_tool('vector_search', reuse)
    assert reviewed['rows'] == exact['rows'] and reviewed['reusedQueryVector']
    assert not reviewed['egress']['sent'] and reviewed['egress']['queryChars'] == 0
    with pytest.raises(ServiceError, match='复查'):
        server.call_tool('vector_search', reuse | {'query': '不得替换'})
    assert len(model.raw_provider.query_calls) == before
    assert not _search(server, search_mode='fast', scope=[issue], timeFrom='1931')['rows']
    assert _run(monkeypatch, capsys, lib, 'remove', '--space-id', model.name, '--confirm')['state'] == 'missing'


def _reranker():
    return save_service({'id': 'mock-rerank', 'type': 'rerank', 'name': '模拟重排', 'enabled': True,
                         'protocol': 'cohere-rerank', 'provider': 'Cohere', 'model': 'rerank-v4.0-fast',
                         'base_url': 'http://127.0.0.1:9876/v2'})


def test_rerank_consent_check_rejection_and_fallback(papers, monkeypatch):
    lib, _, model, issue, other = papers
    rr = _reranker()
    params = dict(rerank_service_id=rr['id'], allow_rerank=True)
    offline = ShiliaoMcpServer({'test': lib}, allow_remote=True)
    with pytest.raises(ServiceError, match='重排'):
        _search(offline, **params)
    server = ShiliaoMcpServer({'test': lib}, allow_remote=True, allow_rerank=True)
    with pytest.raises(vector_search.VectorSearchError):
        _search(server, rerank_service_id=rr['id'])
    assert not model.raw_provider.query_calls
    baseline = _search(server)
    outbound = []

    def simulate(self, method, url, **kwargs):
        assert kwargs['replayable'] is False
        sent = kwargs['json']
        outbound.append(sent)
        assert set(sent) == {'model', 'query', 'documents', 'top_n'}
        assert all(len(text) <= 240 for text in sent['documents'])
        return {'results': [{'index': i, 'relevance_score': i + .1}
                            for i in range(len(sent['documents']))]}

    monkeypatch.setattr(vector_ai.CloudHTTP, 'json', simulate)
    ranked = _search(server, **params)
    assert ranked['rerankStatus'] == 'applied'
    assert [x['hitId'] for x in ranked['rows']] == [x['hitId'] for x in reversed(baseline['rows'])]
    assert ranked['egress']['rerankCandidates'] == len(outbound[0]['documents'])
    assert len(outbound) == 1
    monkeypatch.setattr(vector_ai.CloudHTTP, 'json', lambda *a, **k: {'results': []})
    failed = _search(server, **params)
    assert failed['rerankStatus'] == 'fallback' and failed['rows'] == baseline['rows']
    assert not _search(server, scope=[other], **params)['egress']['sent']


@pytest.mark.parametrize('bad', [float('inf'), True, 'bad', None])
def test_rerank_rejects_partial_invalid_and_duplicate_responses(monkeypatch, bad):
    service = dict(protocol='cohere-rerank', type='rerank', model='synthetic', base_url='http://localhost')
    for row in ({'index': 1, 'relevance_score': bad}, {'index': 0, 'relevance_score': .25},
                {'index': 2, 'relevance_score': .25}):
        monkeypatch.setattr(vector_ai.CloudHTTP, 'json', lambda *a, **k: {
            'results': [{'index': 0, 'relevance_score': .3}, row]})
        with pytest.raises(ModelError):
            vector_ai.score_passages(service, '问题', ['甲', '乙'])


def test_llm_suggestions_have_only_valid_boundaries(monkeypatch):
    service = dict(protocol='openai-compatible', type='llm', model='synthetic', base_url='http://localhost')
    for obj in ({'boundaries': [0]}, {'boundaries': [1, 1]}, {'boundaries': [3, 2]},
                {'boundaries': [5]}, {'boundaries': [True]}, {'boundaries': [1], 'text': '重写'},
                {'boundaries': [1, 2]}):
        monkeypatch.setattr(vector_ai.CloudHTTP, 'json', lambda *a, **k: {
            'choices': [{'message': {'content': json.dumps(obj)}}]})
        if obj == {'boundaries': [1, 2]} and len(obj['boundaries']) == 2:
            assert vector_ai.suggest_boundaries(service, '甲𠮷乙丙') == [1, 2]
        else:
            with pytest.raises(ModelError):
                vector_ai.suggest_boundaries(service, '甲𠮷乙丙')


def test_desktop_rescan_reuses_only_original_query(papers, monkeypatch):
    lib, svc, model, issue, other = papers
    sink = SinkStream()
    sidecar = SidecarProtocol(demo=False, stream=sink)
    sidecar.desktop._vector_embedder_factory = lambda _: model
    def call(key, method, params, expected=True):
        sidecar.submit(dict(v=PROTOCOL_VERSION, id=key, method=method, params=params))
        frame = sink.wait_for(key)
        assert frame['ok'] == expected, frame
        return frame.get('result', frame.get('error'))
    try:
        gen = call('open', 'library.open', {'path':str(lib)})['generation']
        op = dict(generation=gen, action='spaces')
        assert call('spaces', 'vector.maintenance', op)['currentSpaceId'] == model.name
        assert call('build', 'vector.maintenance', op | {'action':'build'})['ready']
        request = dict(generation=gen, query='铁路', rank_by='passage', search_mode='fast',
                       retrieval='hybrid', lexical_query='义赈会', expected_space_id=model.name,
                       expected_service_id=svc['id'], expected_service_revision=svc['revision'])
        fast = call('fast', 'vector.search', request)
        assert fast['searchMode'] == 'fast'
        exact = call('exact', 'vector.search', dict(generation=gen, rescan_query_id=fast['queryId'],
                                                    search_mode='exact', query='不应外发'))
        assert exact['rows'] == fast['rows'] and exact['queryId'] != fast['queryId']
        assert exact['reusedQueryVector'] and exact['encodeMs'] == 0
        assert exact['retrieval'] == 'hybrid' and exact['query'] == '铁路'
        st = call('expired', 'vector.search', dict(generation=gen, rescan_query_id=fast['queryId'],
                                                    search_mode='fast'), False)
        assert st['code'] == 'session_expired'
        assert model.raw_provider.query_calls == ['铁路']
    finally:
        sidecar.close()


def test_completed_vector_prefix_skips_unrelated_page_hydration(env, monkeypatch):
    lib, svc, recipe = env
    _bind(lib, svc, recipe)
    model = chunk_index.ChunkEmbedder(svc, recipe, raw=DeterministicRaw())
    for i in range(62):
        _add_doc(lib, f'合成日报第{i}期', ['铁路'])
    chunk_index.embed_missing(lib, model)
    loaded = []
    original = vector_search._load_valid_chunk_passage

    def tracked(conn, chunk_id, *args, **kwargs):
        loaded.append(chunk_id)
        return original(conn, chunk_id, *args, **kwargs)

    monkeypatch.setattr(vector_search, '_load_valid_chunk_passage', tracked)
    result = vector_search.search_documents(lib, '铁路', embedder=model, rank_by='passage', limit=50)
    assert len(loaded) == 50 and result['scannedUnits'] == 62
    assert [row['docId'] for row in result['rows']] == list(range(1, 51))


def test_lexical_limit_checked_before_embedding(papers):
    lib, _, model, _, _ = papers
    server = ShiliaoMcpServer({'test':lib}, allow_remote=True)
    with pytest.raises(vector_search.VectorSearchError, match='32'):
        _search(server, lexical_query='', query=' '.join(f'word{i}' for i in range(33)))
    with pytest.raises(vector_search.VectorSearchError, match='128'):
        _search(server, lexical_query='词' * 129)
    assert not model.raw_provider.query_calls


def test_long_excerpt_includes_the_lexical_hit_and_stays_in_budget(env, monkeypatch):
    lib, service, recipe = env
    service = save_service(dict(id='long-test', name='大输入测试', type='embedding', provider='custom',
                                protocol='openai-compatible', model='test-emb-v1',
                                base_url='http://127.0.0.1:9999/v1', enabled=True,
                                capabilities={'max_input_tokens':4096}))
    recipe.update(max_input_tokens=4096, text_chunking={'mode':'custom', 'size':800, 'overlap':0})
    _bind(lib, service, recipe)
    model = chunk_index.ChunkEmbedder(service, recipe, raw=DeterministicRaw())
    content = '甲' * 600 + '义赈会开仓' + '乙' * 175
    _add_doc(lib, '长版', [content])
    chunk_index.embed_missing(lib, model)
    rr = _reranker()
    monkeypatch.setattr(vector_search, '_build_interactive_embedder', lambda *_: model)
    calls = []

    def respond(self, method, url, **kwargs):
        calls.append(kwargs['json']['documents'])
        return {'results': [{'index': i, 'relevance_score': 1.0} for i in range(len(calls[-1]))]}

    monkeypatch.setattr(vector_ai.CloudHTTP, 'json', respond)
    server = ShiliaoMcpServer({'test':lib}, allow_remote=True, allow_rerank=True)
    result = _search(server, rerank_service_id=rr['id'], allow_rerank=True)
    assert result['rerankStatus'] == 'applied'
    hit, = result['rows']
    evidence = hit['bestPassage']
    assert '义赈会' in evidence['snippet'] and evidence['lexicalMatch']['start'] == 600
    assert '义赈会' in calls[0][0] and len(calls[0][0]) <= 240
    assert evidence['spans'][0]['ranges'] == [{'start': 0, 'end': len(content)}]
    pure = server.call_tool('vector_search', dict(library_id='test', query='铁路', rank_by='passage',
                                                   rerank_service_id=rr['id'], allow_rerank=True))
    assert pure['rerankStatus'] == 'applied' and len(calls[1][0]) == 240


def test_reject_stale_reranker_and_change_during_rerank(papers, monkeypatch, capsys):
    from src.db import connect, LIB_DB_NAME
    lib, _, model, issue, _ = papers
    service = _reranker()
    server = ShiliaoMcpServer({'test':lib}, allow_remote=True, allow_rerank=True)
    opts = dict(allow_rerank=True, rerank_service_id=service['id'])
    with pytest.raises(vector_search.VectorSearchError):
        _search(server, **opts, rerank_revision='unconfirmed')
    assert model.raw_provider.query_calls == []

    def mutate(self, method, url, **kwargs):
        with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
            conn.execute("UPDATE pages SET ocr_text='修订' WHERE document_id=?", (issue,))
        return {'results': [{'index':i, 'relevance_score':.9}
                            for i in range(len(kwargs['json']['documents']))]}

    monkeypatch.setattr(vector_ai.CloudHTTP, 'json', mutate)
    with pytest.raises(ServiceError) as error:
        _search(server, **opts)
    assert error.value.code == 'session_stale'


@pytest.mark.parametrize('protocol', ['dashscope-rerank', 'cohere-rerank', 'voyage-rerank', 'siliconflow-rerank'])
def test_reranker_protocols_match_response_by_index(monkeypatch, protocol):
    service = dict(protocol=protocol, type='rerank', model='synthetic', base_url='http://localhost')

    def respond(self, method, url, **kwargs):
        rows = [{'index': 1, 'relevance_score': .99}, {'index': 0, 'relevance_score': .18}]
        data = kwargs['json']
        if protocol == 'dashscope-rerank':
            assert data['parameters']['top_n'] == 2 and data['input']['query'] == '问题'
            return {'output': {'results': rows}}
        if protocol == 'voyage-rerank':
            assert data['top_k'] == 2
            return {'data': rows}
        assert data['top_n'] == 2
        return {'results': rows}

    monkeypatch.setattr(vector_ai.CloudHTTP, 'json', respond)
    assert vector_ai.score_passages(service, '问题', ['甲', '乙']) == [.18, .99]
