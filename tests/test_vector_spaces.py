"""Isolated schema upgrade, switchable indexes, and source-aligned segmentation."""
from contextlib import closing
import json
import shutil
import socket
import uuid

import pytest

from gui import business_actions
from gui.desktop_service import DesktopService
from gui.reader_service import close_monitor
from gui.tasks import TaskManager
from src import business_pipeline, chunk_index, vector_ai, vector_search, vector_spaces
from src.db import LIB_DB_NAME, MIGRATIONS_DIR, connect, run_migrations
from src.model_access import business, services
from src.model_access.contracts import ModelError, ProcessingCancelled
from test_desktop_service import finish
from test_vector_ingestion import add, cloud, invoke, options, root
from test_vector_search import _add_doc, _bind, DeterministicRaw, env


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, 'connect', lambda *args: pytest.fail('offline only'))


def _llm():
    return services.save_service(dict(id='segment', name='合成分段', type='llm', provider='custom',
                                     protocol='openai-compatible', model='test-llm',
                                     base_url='https://synthetic.invalid/v1'))


def _embedding(root, doc_id):
    return ['embed', root, '--doc', doc_id, '--embedding-model-id', 'embedding', '--vector-dimension', 64]


@pytest.mark.parametrize('schema', [17, 18])
def test_upgrade_catalogues_original_space_without_reencoding(tmp_path, env, schema):
    _, service, recipe = env
    old = tmp_path / f'schema{schema}'
    old.mkdir()
    library = tmp_path / 'existing'
    library.mkdir()
    for file in MIGRATIONS_DIR.glob('*.sql'):
        if int(file.name[:3]) <= schema:
            shutil.copy2(file, old / file.name)
    with closing(connect(library / LIB_DB_NAME)) as conn:
        run_migrations(conn, old)
    doc = _add_doc(library, '合成日报', ['车船通告'])
    _bind(library, service, recipe)
    model = chunk_index.ChunkEmbedder(service, recipe, raw=DeterministicRaw())
    chunk_index.embed_missing(library, model)
    with closing(connect(library / LIB_DB_NAME)) as conn:
        before = tuple(conn.execute('SELECT chunk_id,space_id,vec FROM chunk_vectors').fetchone())
        if schema == 17:
            with pytest.raises(ModelError, match='升级'):
                vector_spaces.list_spaces(conn)
        else:
            assert vector_spaces.list_spaces(conn)['currentSpaceId'] == model.name
        assert run_migrations(conn) == ([18, 19] if schema == 17 else [19])
        lookup = 'SELECT token FROM vector_coverage_revision WHERE document_id=?'
        token = conn.execute(lookup, (doc,)).fetchone()[0]
        assert isinstance(token, bytes) and len(token) == 16
        assert run_migrations(conn) == []
        assert conn.execute(lookup, (doc,)).fetchone()[0] == token
        assert tuple(conn.execute('SELECT chunk_id,space_id,vec FROM chunk_vectors').fetchone()) == before
        found = vector_spaces.list_spaces(conn)
        entry, = found['spaces']
        assert found['currentSpaceId'] == entry['spaceId'] == model.name
        assert entry['selected'] and entry['available'] and entry['activeChunks'] == 1
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_structured_preview_publish_switch_and_invalidation(root, cloud, monkeypatch, capsys):
    doc = add(root, '  航运短讯。\n\n铁路新价。\n车站改点。  ')
    command = _embedding(root, doc)
    original = invoke(monkeypatch, capsys, *command, '--allow-remote')
    assert original['total_chunks'] == 1
    cloud.batches.clear()
    preview = invoke(monkeypatch, capsys, *command, '--structured', '--dry-run')
    assert preview['pending_chunks'] == 3 and not cloud.batches
    with closing(connect(root / LIB_DB_NAME)) as conn:
        before = business.load_library_defaults(conn)
        assert len(vector_spaces.list_spaces(conn)['spaces']) == 1
    built = invoke(monkeypatch, capsys, *command, '--structured', '--allow-remote')
    assert built['model'] == preview['model'] != original['model']
    assert [s.strip() for batch in cloud.batches for s in batch] == ['航运短讯。', '铁路新价。', '车站改点。']
    assert invoke(monkeypatch, capsys, 'vector', root, 'spaces')['currentSpaceId'] == original['model']
    rejected = invoke(monkeypatch, capsys, 'vector', root, 'select', '--space-id', built['model'], code=2)
    assert rejected['error']['code'] == 'invalid_input'
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        assert business.load_library_defaults(conn)['index_space_id'] == original['model']
        assert len(vector_spaces.list_spaces(conn)['spaces']) == 2
    selected = invoke(monkeypatch, capsys, 'vector', root, 'select', '--space-id', built['model'], '--confirm')
    assert selected['currentSpaceId'] == built['model']
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        assert business.load_library_defaults(conn)['config'] == before['config']
        assert vector_search.inspect_vector_status(root, conn=conn)['coverage']['coveredPages'] == 1
        with pytest.raises(ModelError, match='不属于'):
            vector_spaces.select_space(conn, 'unknown')
    monkeypatch.setattr(cloud, 'raw', DeterministicRaw(64).raw)
    engine = business_pipeline.current_embedder(root)
    try:
        assert engine.name == built['model']
        result = vector_search.search_documents(root, '铁路', embedder=engine, rank_by='passage')
        assert len(result['rows']) == 3 and {r['docId'] for r in result['rows']} == {doc}
    finally:
        engine.close()
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        vector_spaces.select_space(conn, original['model'])
        assert business.load_library_defaults(conn)['index_space_id'] == original['model']
        conn.execute("UPDATE pages SET ocr_text='已修订'")
        assert all(not space['available'] for space in vector_spaces.list_spaces(conn)['spaces'])
        with pytest.raises(ModelError, match='已发布'):
            vector_spaces.select_space(conn, built['model'])


def test_layout_short_windows_and_integrity(env):
    lib, svc, cfg = env
    text = '交通一则甲乙丙丁铁路二则📰'
    doc = _add_doc(lib, '新闻', [text, '甲乙丙丁戊己庚辛壬癸甲乙丙丁'])
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        pid = conn.execute('SELECT id FROM pages WHERE page_no=1').fetchone()[0]
        payload = {'blocks': [{'text': '交通一则甲乙丙丁', 'type': 'title'},
                              {'text': '铁路二则📰', 'type': 'text', 'coordinate_system': 'normalized',
                               'bbox': [0.55, 0.1, 0.98, 0.8]}]}
        conn.execute('UPDATE page_parse_results SET result_json=? WHERE page_id=?', (json.dumps(payload), pid))
    cfg['text_chunking'] = {'mode': 'structured', 'size': 10, 'overlap': 2}
    raw = DeterministicRaw()
    engine = chunk_index.ChunkEmbedder(svc, cfg, raw=raw)
    result = chunk_index.embed_missing(lib, engine, doc_ids=[doc])
    assert result['embedded'] == 4
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        rows = conn.execute("""SELECT c.text,s.page_start,s.page_end,p.ocr_text FROM text_chunks c
                JOIN chunk_spans s ON s.chunk_id=c.id JOIN pages p ON p.id=s.page_id ORDER BY c.ordinal""").fetchall()
        assert [(r[1], r[2]) for r in rows] == [(0, 8), (8, 13), (0, 10), (8, 14)]
        assert all(t == source[start:end] for t, start, end, source in rows)
    cfg['text_chunking']['mode'] = 'custom'
    regular = chunk_index.ChunkEmbedder(svc, cfg, raw=raw)
    chunk_index.embed_missing(lib, regular, doc_ids=[doc])
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE page_parse_results SET result_json='{}' WHERE page_id=?", (pid,))
        counts = dict(conn.execute("""SELECT cs.space_id,count(*) FROM text_chunk_sets cs
            JOIN text_chunks c ON c.set_id=cs.id JOIN chunk_spans s ON s.chunk_id=c.id
            WHERE c.state='stale' AND s.page_id=? GROUP BY cs.space_id""", (pid,)))
        assert counts == {engine.name: 2}
    # The layout changed even though the text did not. Re-cut the first
    # window; the new overlapping tail at offset 8 is still an exact match.
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        preview = chunk_index.preview_embedding(conn, engine)
        assert preview['pending_chunks'] == 1 and preview['reused_chunks'] == 3


def test_failed_structured_build_and_resume_keep_old_selection(root, cloud, monkeypatch, capsys):
    doc = add(root, '第一段\n\n第二段')
    command = _embedding(root, doc)
    old = invoke(monkeypatch, capsys, *command, '--allow-remote')['model']
    with monkeypatch.context() as scoped:
        def fail(*args, **kwargs):
            raise ModelError('合成故障')
        scoped.setattr(cloud, 'raw', fail)
        failed = invoke(scoped, capsys, *command, '--structured', '--allow-remote', code=2)
    with closing(connect(root / LIB_DB_NAME)) as conn:
        status = vector_spaces.list_spaces(conn)
        assert status['currentSpaceId'] == old
        assert not next(row for row in status['spaces'] if row['mode'] == 'structured')['available']
    recovered = invoke(monkeypatch, capsys, 'embed', root, '--resume-job', failed['job_id'], '--allow-remote')
    assert recovered['model'] == failed['model'] and recovered['embedded'] == 2
    with closing(connect(root / LIB_DB_NAME)) as conn:
        assert vector_spaces.list_spaces(conn)['currentSpaceId'] == old


def test_assisted_cli_is_scoped_opt_in_and_reuses_frozen_cuts(root, cloud, monkeypatch, capsys):
    _llm()
    doc = add(root, '铁路信号船舶消息\f未授权文字')
    cmd = _embedding(root, doc) + ['--pages', '1', '--segment-model-id', 'segment']
    calls = []

    def suggest(service, text, *, control):
        assert service['id'] == 'segment' and control()
        calls.append(text)
        return [4]

    monkeypatch.setattr(vector_ai, 'suggest_boundaries', suggest)
    preview = invoke(monkeypatch, capsys, *cmd, '--dry-run')
    assert preview['segmentation_pages'] == 1 and preview['segmentation_characters'] == 8
    for extra in (['--allow-remote'], ['--allow-segmentation']):
        with pytest.raises(SystemExit):
            invoke(monkeypatch, capsys, *cmd, *extra)
        capsys.readouterr()
    assert not calls and not cloud.batches
    result = invoke(monkeypatch, capsys, *cmd, '--allow-remote', '--allow-segmentation')
    assert result['model'] == preview['model'] and result['segmentation_fallbacks'] == 0
    assert cloud.batches == [['铁路信号', '船舶消息']]
    replay = invoke(monkeypatch, capsys, *cmd, '--allow-remote', '--allow-segmentation')
    assert replay['reused_chunks'] == 2 and calls == ['铁路信号船舶消息']
    with closing(connect(root / LIB_DB_NAME)) as conn:
        info = vector_spaces.list_spaces(conn)
        assert info['spaces'][0]['assisted'] and 'synthetic.invalid' not in json.dumps(info)
        vector_spaces.select_space(conn, result['model'])
        conn.commit()
    # Selecting a previously assisted space never implicitly authorizes its LLM.
    local = invoke(monkeypatch, capsys, *(_embedding(root, doc)), '--pages', '1', '--allow-remote')
    assert local['model'] != result['model'] and len(calls) == 1


def test_desktop_structured_trial_ai_fallback_and_scope(root, cloud, monkeypatch):
    segment = _llm()
    doc = add(root, '交通\n\n消息\f不在范围')
    app = DesktopService(TaskManager())
    app.open(str(root))
    called = []

    def unavailable(service, text, **kwargs):
        called.append(text)
        raise ModelError('合成分段服务失败')

    monkeypatch.setattr(vector_ai, 'suggest_boundaries', unavailable)
    selection = options() | {'embedding_page_range': '1', 'segment_model_id': 'segment',
                             'service_revisions': {'segment': segment['revision']}}
    selection['ingestion']['embedding']['text_chunking'] = {'mode': 'structured', 'size': 240, 'overlap': 30}
    try:
        local = {k: v for k, v in selection.items() if k != 'remote_confirmed'}
        trial = business_actions.preview_embedding(app, app.generation, [doc], local)
        assert trial['requires_selection'] and not trial['switches_index'] and not called
        with pytest.raises(ModelError, match='单独授权'):
            business_actions.submit_process(app, app.generation, [doc], 'embed', selection, uuid.uuid4().hex)
        result = business_actions.submit_process(app, app.generation, [doc], 'embed',
                                                 selection | {'allow_segmentation': True}, uuid.uuid4().hex)
        assert result['accepted_count'] == 1 and finish(app.tasks).state == 'done'
        assert [t.strip() for batch in cloud.batches for t in batch] == ['交通', '消息']
        assert called == ['交通\n\n消息']
    finally:
        close_monitor(app)


def test_generation_tokens_follow_changes_and_rollback(env):
    lib, service, config = env
    _add_doc(lib, '合成报刊', ['铁路车站'])
    engine = chunk_index.ChunkEmbedder(service, config, raw=DeterministicRaw())
    chunk_index.embed_missing(lib, engine)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        with conn:
            conn.executemany("INSERT INTO vector_index_generation(space_id,token) VALUES(?,'original')",
                             [(engine.name,), ('unrelated',)])
        for statement in ("UPDATE chunk_vectors SET vec=vec", "UPDATE text_chunks SET state='stale'",
                          "DELETE FROM text_chunk_sets", "DELETE FROM chunk_spans",
                          "UPDATE pages SET page_no=page_no+1", "UPDATE document_versions SET is_adopted=0"):
            conn.execute(statement)
            tokens = dict(conn.execute('SELECT space_id,token FROM vector_index_generation'))
            assert tokens[engine.name] != 'original' and tokens['unrelated'] == 'original'
            conn.rollback()
            assert all(token == 'original' for token, in conn.execute('SELECT token FROM vector_index_generation'))


def test_structured_windows_keep_sentence_ends_and_light_overlap():
    text = '甲' * 15 + '。' + '乙' * 20
    page = [{'id': 33, 'ocr_text': text}]
    windows = chunk_index.make_chunks(page, size=20, overlap=3, max_tokens=128, structured=True)
    assert windows[0]['text'] == '甲' * 15 + '。'
    assert windows[1]['spans'][0]['page_start'] == 14
    assert windows[-1]['spans'][0]['page_end'] == len(text)
    assert len(chunk_index.make_chunks(page, size=20, overlap=3, max_tokens=128)[0]['text']) == 20


@pytest.mark.parametrize('text,budget,expected', [
    ('甲' * 8016, 50000, [8000, 16]),
    ('合成文本' * 3, 399, [5, 5, 2]),
], ids=['char-limit', 'byte-budget'])
def test_ai_request_limits_preserve_original_offsets(env, monkeypatch, text, budget, expected):
    from src.structured_chunks import _suggest_cuts
    _, svc, cfg = env
    engine = chunk_index.ChunkEmbedder(svc, cfg, raw=DeterministicRaw())
    engine.segment_service = {'capabilities': {'max_input_tokens': budget}}
    parts = []

    def suggest(service, part, *, control):
        assert control() and len(part.encode()) + 384 <= budget and len(part) <= 8000
        parts.append(part)
        return [1]

    monkeypatch.setattr(vector_ai, 'suggest_boundaries', suggest)
    cuts = _suggest_cuts(text, engine, None)
    assert list(map(len, parts)) == expected and ''.join(parts) == text
    assert cuts == [sum(expected[:i]) + 1 for i in range(len(parts))]


@pytest.mark.parametrize('invalid', ['bad-json', '{"boundaries":[0],"text":"替换原文"}'])
def test_ai_failure_uses_only_local_source_and_records_fallback(root, cloud, monkeypatch, capsys, invalid):
    _llm()
    doc = add(root, '甲通告\n\n乙通告')
    monkeypatch.setattr(vector_ai.CloudHTTP, 'json',
                        lambda *a, **kw: {'choices': [{'message': {'content': invalid}}]})
    result = invoke(monkeypatch, capsys, *_embedding(root, doc), '--segment-model-id', 'segment',
                    '--allow-remote', '--allow-segmentation')
    assert result['segmentation_fallbacks'] == result['segmentation_pages'] == 1
    assert result['status'] == 'done' and [text.strip() for text in cloud.batches[0]] == ['甲通告', '乙通告']
    assert '替换原文' not in json.dumps(result, ensure_ascii=False)


def test_ai_cancellation_and_resume_recheck_consent(root, cloud, monkeypatch, capsys):
    _llm()
    doc = add(root, '正文甲正文乙')
    command = _embedding(root, doc) + ['--segment-model-id', 'segment', '--allow-segmentation', '--allow-remote']
    with monkeypatch.context() as scope:
        def stop(*args, **kwargs):
            raise ProcessingCancelled('用户停止')
        scope.setattr(vector_ai, 'suggest_boundaries', stop)
        stopped = invoke(scope, capsys, *command, code=130)
    assert stopped['cancelled'] and stopped['segmentation_fallbacks'] == 0 and not cloud.batches
    resume = ['embed', root, '--resume-job', stopped['job_id'], '--allow-remote']
    with pytest.raises(SystemExit):
        invoke(monkeypatch, capsys, *resume)
    capsys.readouterr()
    assert not cloud.batches
    monkeypatch.setattr(vector_ai, 'suggest_boundaries', lambda *a, **kw: [3])
    result = invoke(monkeypatch, capsys, *resume, '--allow-segmentation')
    assert result['embedded'] == 2 and cloud.batches == [['正文甲', '正文乙']]


def test_switch_reports_coverage_of_selected_recipe_only(root, cloud, monkeypatch, capsys):
    first = add(root, '铁路' * 460 + '\f第二页')
    command = _embedding(root, first)
    old = invoke(monkeypatch, capsys, *command, '--allow-remote')['model']
    new = invoke(monkeypatch, capsys, *command, '--structured', '--pages', '1', '--allow-remote')['model']

    def coverage(space):
        state = invoke(monkeypatch, capsys, 'vector', root, 'select', '--space-id', space, '--confirm')
        assert state['currentSpaceId'] == space
        result = invoke(monkeypatch, capsys, 'vector', root, 'status')
        assert result['spaceId'] == space
        summary = result['coverage']
        return summary['coveredPages'], summary['partialPages'], summary['eligiblePages']

    assert coverage(new) == (1, 0, 2)
    assert coverage(old) == (2, 0, 2)
    # The old recipe has a cross-page chunk. Editing page 2 also removes the
    # tail of page 1 from that space only, leaving a still-searchable prefix.
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_text='校对' WHERE page_no=2")
    assert coverage(new) == (1, 0, 2)
    assert coverage(old) == (0, 1, 2)


def test_desktop_resume_does_not_inherit_llm_permission(root, cloud, monkeypatch):
    _llm()
    doc = add(root, '甲则\n\n乙则\f未选页')
    app = DesktopService(TaskManager())
    app.open(str(root))
    selection = options() | {'embedding_page_range': '1', 'segment_model_id': 'segment',
                             'allow_segmentation': True}
    selection['ingestion']['embedding']['text_chunking'] = {'mode': 'structured', 'size': 240, 'overlap': 30}
    def refused(*args, **kwargs):
        raise ModelError('向量服务初始化失败')

    monkeypatch.setattr(vector_ai, 'suggest_boundaries', lambda *a, **k: pytest.fail('no renewed AI consent'))
    try:
        # Fail before any segmentation request. A cancelled job is terminal
        # in desktop history; a failed job can be retried using its snapshot.
        with monkeypatch.context() as scope:
            scope.setattr(business_pipeline, 'make_embedder', refused)
            result = business_actions.submit_process(app, app.generation, [doc], 'embed', selection, uuid.uuid4().hex)
            assert result['accepted_count'] == 1 and finish(app.tasks).state == 'failed'
        job = result['tasks'][0]['job_id']
        assert not cloud.batches
        retried = app.retry_import(app.generation, job, {'mode': 'snapshot', 'remote_confirmed': True})
        finish(app.tasks)
        task = app.tasks.get(retried['task_id'])
        assert task.state == 'done', task.error
        assert [t.strip() for batch in cloud.batches for t in batch] == ['甲则', '乙则']
        assert task.result['embedding']['segmentation_fallbacks'] == 1
    finally:
        close_monitor(app)


def test_delta_exact_changed_ids_and_bounded_overflow(env):
    lib, service, config = env
    _add_doc(lib, '合成报', ['首版正文' * 12])
    model = chunk_index.ChunkEmbedder(service, config, raw=DeterministicRaw())
    chunk_index.embed_missing(lib, model)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        with conn:
            conn.execute("INSERT INTO vector_index_generation VALUES(?,'start','{}')", (model.name,))
        def keys():
            return {r[0] for r in conn.execute('SELECT chunk_id FROM vector_index_delta')}

        expected = {r[0] for r in conn.execute('SELECT id FROM text_chunks')}
        for change in ("UPDATE pages SET ocr_text='新正文'", "DELETE FROM text_chunk_sets",
                       "UPDATE chunk_vectors SET vec=vec", "UPDATE chunk_spans SET page_start=page_start"):
            conn.execute(change)
            assert keys() == expected
            conn.rollback()
            assert not keys()
        conn.execute("UPDATE document_versions SET is_adopted=0")
        assert keys() == {''}
        conn.rollback()
        conn.executemany('INSERT INTO vector_index_changes VALUES(?,?)', ((model.name, str(i)) for i in range(1024)))
        assert len(keys()) == 1024
        conn.execute("INSERT INTO vector_index_changes VALUES(?,'3')", (model.name,))
        assert len(keys()) == 1024
        conn.execute("INSERT INTO vector_index_changes VALUES(?,'overflow')", (model.name,))
        conn.execute("INSERT INTO vector_index_changes VALUES(?,'ignored')", (model.name,))
        assert keys() == {''}
        conn.execute('DELETE FROM vector_index_delta')
        conn.execute("INSERT INTO vector_index_changes VALUES(?,'new')", (model.name,))
        assert keys() == {'new'}
        conn.execute('DELETE FROM vector_index_generation')
        assert not keys()
