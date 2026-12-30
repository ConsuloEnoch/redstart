"""Offline checks for import, post-import estimates and incremental chunk publication."""
from contextlib import closing
import json
import sys
import threading
import uuid
import zipfile

import numpy as np
import pytest

from gui import business_actions, vector_service
from gui.desktop_service import DesktopService
from gui.reader_service import close_monitor
from gui.tasks import TaskManager
from src import chunk_index, cli, vector_search
from src.db import connect, init_library, LIB_DB_NAME
from src.ingest import ingest
from src.model_access import business, cloud_protocols, services
from src.model_access.contracts import Capabilities, ModelError
from src.ocr.mock import MockEngine
from test_desktop_service import finish


class Encoder:
    def __init__(self):
        self.batches = []
        self.dimension = 3

    def raw(self, texts, query=False):
        assert not query
        self.batches.append(list(texts))
        return [[1, len(text), sum(map(ord, text)) % 99] + [0.] * (self.dimension - 3) for text in texts]

    def close(self):
        pass

    def set_control(self, control):
        self.control = control


def engine(provider, *, size=10, batch=20, concurrency=1, model='offline'):
    service = {'model': model, 'protocol': 'openai-compatible', 'base_url': 'https://synthetic.invalid',
               'capabilities': {'max_input_tokens': 8192, 'max_batch': batch,
                                'runtime_defaults': {'concurrency': concurrency}}}
    config = {'dimension': 3, 'text_chunking': {'mode': 'custom', 'size': size, 'overlap': 0}}
    return chunk_index.ChunkEmbedder(service, config, raw=provider)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    library = tmp_path / 'library'
    init_library(library)[0].close()
    return library


def add(root, body, name='doc'):
    (root / 'consume' / (name + '.txt')).write_text(body, encoding='utf-8')
    return ingest(root, MockEngine())['doc_ids'][0]


@pytest.fixture
def cloud(root, monkeypatch):
    services.save_service(dict(schema_version=3, id='embedding', name='Local test', type='embedding',
        provider='qwen', model='text-embedding-v4', base_url='https://synthetic.invalid/v1'))
    raw = Encoder()
    raw.dimension = 64
    monkeypatch.setattr(cloud_protocols, 'create_raw_embedder', lambda *a, **kw: raw)
    return raw


def options():
    return {'ingestion': {'parser': {'enabled': False}, 'embedding': {
        'enabled': True, 'model_id': 'embedding', 'dimension': 64}}, 'remote_confirmed': True}


def invoke(monkeypatch, capsys, *args, code=0):
    monkeypatch.setattr(sys, 'argv', ['sk', *map(str, args), '--json'])
    if code:
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == code
    else:
        cli.main()
    return json.loads(capsys.readouterr().out)


def test_uncut_replay_and_single_edit_reuse_exact_vectors(root, monkeypatch):
    body = ''.join(f'{i:010}' for i in range(45))
    add(root, body)
    raw = Encoder()
    model = engine(raw)
    first = chunk_index.embed_missing(root, model)
    assert [len(batch) for batch in raw.batches] == [20, 20, 5]
    assert first['embedded'] == first['total_chunks'] == 45
    with monkeypatch.context() as p:
        p.setattr(chunk_index, 'make_chunks', lambda *a, **kw: pytest.fail('unchanged run was cut again'))
        before = chunk_index.embed_missing(root, model)
        assert before['embedded'] == before['requested_batches'] == 0
        assert before['reused_chunks'] == 45
    raw.batches.clear()
    with closing(connect(root / LIB_DB_NAME)) as db:
        with db:
            db.execute("UPDATE pages SET ocr_text=? WHERE page_no=1", ('X' + body[1:],))
        changes = db.total_changes
        preview = chunk_index.preview_embedding(db, model)
        assert db.total_changes == changes
        assert preview['pending_chunks'] == 1 and preview['reused_chunks'] == 44
        assert preview['pending_characters'] == 10 and not raw.batches
    changed = chunk_index.embed_missing(root, model)
    assert changed['embedded'] == 1 and changed['reused_chunks'] == 44
    assert raw.batches == [['X000000000']]
    with closing(connect(root / LIB_DB_NAME)) as db:
        assert db.execute("SELECT count(*) FROM text_chunks WHERE state='active'").fetchone()[0] == 45
        assert chunk_index.coverage(db, model.name)['vectorized_pages'] == 1
        assert db.execute('PRAGMA foreign_key_check').fetchone() is None
    assert chunk_index.embed_missing(root, engine(raw, model='changed'))['embedded'] == 45


@pytest.mark.parametrize('blob', [b'x', b'\0' * 12, np.array([1., np.nan, 1.], dtype='<f4').tobytes()])
def test_corrupt_vector_is_replaced_only_on_explicit_supplement(root, blob):
    add(root, '0123456789abcdefghij')
    raw = Encoder()
    model = engine(raw)
    chunk_index.embed_missing(root, model)
    raw.batches.clear()
    with closing(connect(root / LIB_DB_NAME)) as db:
        with db:
            db.execute('UPDATE chunk_vectors SET vec=? WHERE chunk_id=(SELECT id FROM text_chunks WHERE ordinal=1)', (blob,))
        assert chunk_index.preview_embedding(db, model)['pending_chunks'] == 1
        assert not raw.batches
    result = chunk_index.embed_missing(root, model)
    assert raw.batches == [['abcdefghij']]
    assert result['embedded'] == 1 and result['reused_chunks'] == 1
    assert not chunk_index.embed_missing(root, model)['requested_batches']


def test_parallel_inference_preserves_completed_out_of_order_results(root):
    add(root, 'aabbccddeeffgg')
    raw = Encoder()
    raw.capabilities = Capabilities(thread_safe=True)
    model = engine(raw, size=2, batch=1, concurrency=2)
    started, release = threading.Event(), threading.Event()
    actual = raw.raw
    submissions = []

    def respond(texts, query=False):
        submissions.append(texts[0])
        if texts == ['bb']:
            started.set()
            assert release.wait(5)
        if texts == ['cc']:
            assert started.wait(5)
            release.set()
            raise cloud_protocols.ProtocolHTTPError(429)
        return actual(texts)
    raw.raw = respond
    result = chunk_index.embed_missing(root, model)
    assert result['failed_chunks'] == 1 and result['embedded'] >= 2
    assert len(submissions) <= 4 and 'gg' not in submissions
    raw.raw = actual
    raw.batches.clear()
    resumed = chunk_index.embed_missing(root, model)
    assert resumed['embedded'] + result['embedded'] == 7
    assert ['bb'] not in raw.batches and ['cc'] in raw.batches
    with closing(connect(root / LIB_DB_NAME)) as db:
        for text, blob in db.execute("""SELECT c.text,v.vec FROM text_chunks c
                JOIN chunk_vectors v ON c.id=v.chunk_id WHERE c.state='active'"""):
            value = np.frombuffer(blob, '<f4')
            assert value[2] / value[0] == pytest.approx(sum(map(ord, text)) % 99)


def test_external_edit_between_batches_and_before_publication_is_not_success(root, monkeypatch):
    add(root, '0123456789abcdefghij')
    raw = Encoder()
    model = engine(raw, batch=1)
    actual = raw.raw

    def change(texts, query=False):
        if texts == ['abcdefghij']:
            with closing(connect(root / LIB_DB_NAME)) as db, db:
                db.execute("UPDATE pages SET ocr_text='changed'")
        return actual(texts)
    raw.raw = change
    first = chunk_index.embed_missing(root, model)
    assert first['failed_stages'] == 1 and first['embedded'] == 1
    raw.raw = actual
    publish = chunk_index._publish

    def changed_at_publish(*args, **kwargs):
        with closing(connect(root / LIB_DB_NAME)) as db, db:
            db.execute("UPDATE pages SET ocr_text='changed again'")
        return publish(*args, **kwargs)
    monkeypatch.setattr(chunk_index, '_publish', changed_at_publish)
    second = chunk_index.embed_missing(root, model)
    assert second['unpublished_runs'] == second['failed_stages'] == 1
    with closing(connect(root / LIB_DB_NAME)) as db:
        assert chunk_index.coverage(db, model.name)['vectorized_pages'] == 0


def test_preview_submit_ranges_and_index_defaults_are_independent(root, cloud, monkeypatch, capsys):
    did = add(root, 'PAGE ONE\fDO NOT SEND\fPAGE THREE')
    other = add(root, 'UNRELATED', 'another')
    app = DesktopService(TaskManager())
    app.open(str(root))
    selection = options() | {'embedding_page_range': '1,3'}
    local = {k: v for k, v in selection.items() if k != 'remote_confirmed'}
    report = business_actions.preview_embedding(app, app.generation, [did], local)
    assert report['eligible_pages'] == report['pending_chunks'] == report['estimated_batches'] == 2
    assert not cloud.batches and 'PAGE' not in json.dumps(report)
    with closing(connect(root / LIB_DB_NAME)) as db:
        assert not db.execute('SELECT 1 FROM jobs').fetchone()
        assert not db.execute('SELECT 1 FROM text_chunk_sets').fetchone()
        assert business.load_library_defaults(db)['index_space_id'] is None
    result = business_actions.submit_process(app, app.generation, [did], 'embed', selection, uuid.uuid4().hex)
    assert result['accepted_count'] == 1 and finish(app.tasks).state == 'done'
    assert cloud.batches == [['PAGE ONE'], ['PAGE THREE']]
    with closing(connect(root / LIB_DB_NAME)) as db:
        assert not business.load_library_defaults(db)['config']['embedding']['enabled']
    counts = invoke(monkeypatch, capsys, 'embed', root, '--doc', did, '--pages', '1,3', '--dry-run')
    assert counts['reused_chunks'] == 2 and counts['pending_chunks'] == 0 and counts['dim'] == 64
    repeated = invoke(monkeypatch, capsys, 'embed', root, '--doc', did, '--pages', '1,3',
                      '--embedding-model-id', 'embedding', '--dry-run')
    assert repeated == counts
    assert not invoke(monkeypatch, capsys, 'embed', root, '--doc', did, '--pages', '1,3',
                      '--allow-remote')['requested_batches']
    bad = business_actions.submit_process(app, app.generation, [did, other], 'embed',
                                          selection | {'embedding_page_range': '3'}, uuid.uuid4().hex)
    assert bad['accepted_count'] == bad['rejected_count'] == 1
    assert finish(app.tasks).state == 'done'
    assert len(cloud.batches) == 2
    close_monitor(app)


def test_bulk_zip_embeds_only_new_committed_material_and_resumes(root, tmp_path, cloud, monkeypatch, capsys):
    add(root, 'OLD DATA')
    archive = tmp_path / 'fresh.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('duplicate.txt', 'OLD DATA')
        z.writestr('two.txt', 'FIRST\f \fSECOND')
        z.writestr('another.txt', 'THIRD')
    command = ['import', root, 'bulk', '--source', archive, '--workers', 1,
               '--embed', '--embedding-model-id', 'embedding', '--vector-dimension', 64]
    report = invoke(monkeypatch, capsys, *command, '--dry-run')
    assert report['embedding']['pending_chunks'] == 3 and report['embedding']['skipped_empty'] == 1
    assert not cloud.batches
    with pytest.raises(SystemExit):
        invoke(monkeypatch, capsys, *command)
    capsys.readouterr()
    with closing(connect(root / LIB_DB_NAME)) as db:
        assert db.execute('SELECT count(*) FROM documents').fetchone()[0] == 1
    actual = cloud.raw
    def fail_once(texts, query=False):
        if texts == ['SECOND']:
            raise ModelError('offline test failure')
        return actual(texts)
    cloud.raw = fail_once
    result = invoke(monkeypatch, capsys, *command, '--allow-remote', code=2)
    assert result['docs_inserted'] == 2 and result['embedding']['failed_chunks'] == 1
    assert sorted(cloud.batches) == [['FIRST'], ['THIRD']]
    cloud.raw = actual
    cloud.batches.clear()
    job = result['embedding']['job_id']
    retry = invoke(monkeypatch, capsys, 'embed', root, '--resume-job', job, '--allow-remote')
    assert retry['status'] == 'done' and retry['embedded'] == 1 and cloud.batches == [['SECOND']]
    again = invoke(monkeypatch, capsys, *command, '--allow-remote')
    assert again['docs_inserted'] == 0 and again['embedding']['status'] == 'skipped'
    assert cloud.batches == [['SECOND']]


def test_new_import_estimate_excludes_blank_and_unselected_pages(root, tmp_path, cloud):
    source = tmp_path / 'new.txt'
    source.write_text('FIRST\fNEVER\f   \fLAST', encoding='utf8')
    app = DesktopService(TaskManager())
    app.open(str(root))
    app.plan_start([{'path': str(source), 'kind': 'file'}], app.generation, measure_ocr=True)
    plan = finish(app.tasks).result['plan']
    selected = options()
    selected['ingestion']['parser'].update(enabled=True, page_range='1,3-4')
    rows = [{'id': plan['units'][0]['id'], 'title': 'Demo'}]
    summary = app.import_review(plan['id'], app.generation, rows, 'profile', selected)
    metric = summary['usage']['embedding']
    assert metric['estimated_chunks'] == metric['estimated_batches'] == 2
    assert metric['characters'] == 9 and metric['skipped_empty'] == 1 and not cloud.batches
    app.import_submit(plan['id'], app.generation, summary['revision'], rows, 'profile', selected, uuid.uuid4().hex)
    assert finish(app.tasks).state == 'done'
    assert cloud.batches == [['FIRST'], ['LAST']]


def test_cli_import_skips_duplicate_even_if_its_vectors_are_missing(root, cloud, capsys, monkeypatch):
    add(root, 'OLD')
    (root / 'consume' / 'copy.txt').write_text('OLD', encoding='utf8')
    (root / 'consume' / 'fresh.txt').write_text('NEW', encoding='utf8')
    monkeypatch.setattr(sys, 'argv', ['sk', 'ingest', str(root), '--no-ocr', '--allow-remote',
                                    '--embedding-model-id', 'embedding', '--vector-dimension', '64'])
    cli.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary['skip_dup'] == 1 and summary['embedding']['embedded'] == 1
    assert cloud.batches == [['NEW']]


def test_cli_failure_stops_other_sources_and_resume_does_not_widen_scope(root, cloud, capsys, monkeypatch):
    for i in range(3):
        add(root, f'allowed {i}', f'doc{i}')
    original = cloud.raw
    requests = []
    def unavailable(texts, query=False):
        requests.append(texts)
        raise cloud_protocols.ProtocolHTTPError(503)
    cloud.raw = unavailable
    result = invoke(monkeypatch, capsys, 'embed', root, '--allow-remote',
                    '--embedding-model-id', 'embedding', '--vector-dimension', 64, code=2)
    assert result['deferred_sources'] == 2 and requests == [['allowed 0']]
    cloud.raw = original
    add(root, 'outside scope', 'other')
    report = invoke(monkeypatch, capsys, 'embed', root, '--resume-job', result['job_id'], '--dry-run')
    assert report['pending_vector_bytes'] == 64 * 4 * 3 and cloud.batches == []
    resumed = invoke(monkeypatch, capsys, 'embed', root, '--resume-job', result['job_id'], '--allow-remote')
    assert resumed['status'] == 'done' and cloud.batches == [[f'allowed {i}'] for i in range(3)]


def test_progressive_status_is_complete_epoch_checked_and_matches_unpaged(root, monkeypatch):
    for did in range(6):
        add(root, f'document {did}\f \fmore data', str(did))
    raw = Encoder()
    model = engine(raw)
    chunk_index.embed_missing(root, model, doc_ids=[1, 4])
    with closing(connect(root / LIB_DB_NAME)) as db, db:
        cfg = business.default_ingestion_config()
        cfg['embedding'].update(enabled=True, model_id='absent', dimension=3)
        business.save_library_defaults(db, cfg, index_space_id=model.name)
        db.execute("UPDATE pages SET ocr_status='pending' WHERE document_id=2 AND page_no=3")
    app = DesktopService(TaskManager())
    app.open(str(root))
    monkeypatch.setattr(vector_search, '_STATUS_PAGE_BUDGET', 4)
    monkeypatch.setattr(vector_search, '_STATUS_SECONDS', 0)
    monkeypatch.setattr(vector_search, 'MAX_EMBED_ACTION_IDS', 2)
    part = vector_service.status(app, app.generation, progressive=True)
    assert 'coverage' not in part and part['coverageProgress']['completed'] == 1
    with closing(connect(root / LIB_DB_NAME)) as db, db:
        db.execute("UPDATE pages SET ocr_status='done' WHERE document_id=2 AND page_no=3")
    with pytest.raises(vector_search.VectorSearchError, match='改变'):
        vector_service.status(app, app.generation, progressive=True, cursor=part['cursor'])
    expected = vector_search.inspect_vector_status(root)
    current = None
    for _ in range(6):
        current = vector_service.status(app, app.generation, progressive=True,
                                        cursor=current.get('cursor') if current else None)
    assert current['coverage'] == expected['coverage']
    assert current['coverage']['embedCandidateIds'] == [2, 3]
    assert current['coverage']['embedCandidatesTruncated'] and current['coverage']['partialCoverage']
    assert vector_service.status(app, app.generation, progressive=True)['coverage'] == expected['coverage']
    close_monitor(app)
