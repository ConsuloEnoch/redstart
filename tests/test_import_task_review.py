"""Import/task control regressions on isolated SQLite libraries and loopback HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import json
import threading
import uuid

import pytest

from gui.catalogue_actions import metadata
from gui.desktop_service import DesktopError
from gui.document_imports import documents, task_control
from gui.electron_sidecar import SidecarProtocol
from gui.file_progress import FileProgress
from gui.task_queue import TaskContext
from gui.tasks import TaskBusyError, TaskManager
from src import repo
from src.db import connect, LIB_DB_NAME
from src.jobs import create_job
from src.library_lock import library_lock
from src.model_access import business, cloud_protocols, concurrency, services
from test_cloud_protocols import pdf, server
from test_cloud_task_scheduling import until
from test_desktop_service import finish, plan
from test_document_imports import setup, submit
from test_electron_sidecar import _request


def test_control_rpc_during_blocked_admission_and_no_full_inspection(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    with closing(connect(app.root / LIB_DB_NAME)) as conn, conn:
        did = repo.create_document(conn, 'Catalogue')
        conn.executemany("INSERT INTO files(document_id,role,file_path,content_hash) VALUES(?,'body',?,?)",
                         [(did, f'storage/{n}.txt', f'{n:064x}') for n in range(1000)])
    def unexpected(*args):
        pytest.fail('A routine RPC ran a full library inspection')
    monkeypatch.setattr('gui.desktop_service.inspect_library', unexpected)
    source = tmp_path / 'new.txt'
    source.write_text('Synthetic new document')
    preview = plan(app, tasks, [source])
    rows = [{'id': preview['units'][0]['id'], 'title': 'New'}]
    revision = app.import_review(preview['id'], app.generation, rows, 'text')['revision']
    entered = threading.Event()
    original = app.import_submit
    def admission(*args):
        entered.set()
        return original(*args)
    monkeypatch.setattr(app, 'import_submit', admission)
    protocol = SidecarProtocol(tasks, stream=io.StringIO())
    protocol.desktop = app
    released = threading.Event()
    job = create_job(app.root, 'ingest', params={'titles':['Control test']})
    task = tasks.start_operation('ingest', lambda *_: released.wait(8) and {}, generation=app.generation,
                                 queue=True, lane='cloud', pausable=True, on_accept=lambda _: {'job_id':job})
    try:
        with library_lock(app.root):
            pending = protocol.submit(_request('import.submit', plan_id=preview['id'], generation=app.generation,
                revision=revision, assignments=rows, engine='text', processing=None, submission_id=uuid.uuid4().hex))
            assert entered.wait(2)
            response=protocol.submit(_request('task.pause', task_id=task.task_id)).result(2)
            assert response['ok'] and response['result']['intent_pending']
            assert protocol.submit(_request('task.snapshot')).result(2)['ok']
            assert protocol.submit(_request('task.documents', generation=app.generation)).result(2)['ok']
            assert not pending.done()
        assert pending.result(3)['ok']
    finally:
        released.set()
        tasks.resume_task(task.task_id)
        finish(tasks)
        protocol.close()
    with pytest.raises(DesktopError, match='改变'):
        app._library('previous-generation')
    (app.root / LIB_DB_NAME).rename(app.root / 'previous.sqlite3')
    (app.root / LIB_DB_NAME).touch()
    with pytest.raises(DesktopError, match='替换'):
        app._library(app.generation)


def test_progress_intent_and_shutdown_share_one_transactional_merge(tmp_path, monkeypatch):
    from gui.document_imports import preserve_shutdown
    app, tasks = setup(tmp_path, monkeypatch)
    job = create_job(app.root, 'ingest', params={'titles': ['Original']})
    gate = threading.Event()
    task = tasks.start_operation('ingest', lambda *_: gate.wait(8) and {}, generation=app.generation,
        lane='cloud', queue=True, pausable=True, on_accept=lambda _: {'job_id': job},
        files=[{'id': 'source', 'state': 'pending', 'completed': 0}])
    context = TaskContext(tasks, task.task_id)
    progress = FileProgress(context, app.root)
    barrier = threading.Barrier(2)
    def save_progress():
        barrier.wait(3)
        for n in range(20):
            context.file_update('source', completed=n)
            progress.persist(force=True)
    def save_intent():
        barrier.wait(3)
        for _ in range(10):
            task_control(app, 'resume', task.task_id)
            task_control(app, 'pause', task.task_id)
        preserve_shutdown(app, [job])
    try:
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(work) for work in (save_progress, save_intent)]
            for result in results: result.result(6)
        with closing(connect(app.root / LIB_DB_NAME)) as conn:
            params = json.loads(conn.execute('SELECT params FROM jobs WHERE id=?', (job,)).fetchone()[0])
        assert params['task_progress'] == {'intent': 'pause', 'interrupted': True}
        assert params['file_progress'][0]['completed'] == 19 and params['titles'] == ['Original']
    finally:
        gate.set()
        tasks.resume_task(task.task_id)
        finish(tasks)


def test_shutdown_waits_for_a_blocked_receipt_without_starting_its_runner(tmp_path, monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch)
    source=tmp_path/'shutdown.txt';source.write_text('Interrupted admission')
    preview=plan(app,tasks,[source]);rows=[{'id':preview['units'][0]['id'],'title':'Shutdown'}]
    revision=app.import_review(preview['id'],app.generation,rows,'text')['revision']
    protocol=SidecarProtocol(tasks,stream=io.StringIO());protocol.desktop=app
    entered=threading.Event()
    original=app.import_submit
    def admission(*args):
        entered.set()
        return original(*args)
    monkeypatch.setattr(app,'import_submit',admission)
    try:
        with library_lock(app.root):
            future=protocol.submit(_request('import.submit',plan_id=preview['id'],generation=app.generation,
                revision=revision,assignments=rows,engine='text',processing=None,submission_id=uuid.uuid4().hex))
            assert entered.wait(2)
            response=protocol.submit(_request('host.shutdown')).result(2)
            assert response['ok'] and not response['result']['stopped']
        assert future.result(3)['result']['accepted_count']==1
        until(lambda: protocol.submit(_request('host.shutdown')).result(2)['result']['stopped'])
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            assert conn.execute("SELECT status FROM jobs WHERE kind='ingest'").fetchone()[0]=='pending'
            assert conn.execute("SELECT count(*) FROM documents").fetchone()[0]==0
    finally:protocol.close()


def test_durable_batch_broadcasts_once_and_hydrates_even_empty_files_only_once():
    tasks = TaskManager(cloud_limit=1)
    gate = threading.Event()
    blocker = tasks.start_operation('write', lambda *_: gate.wait(8) and {}, queue=True)
    until(lambda: tasks.get(blocker.task_id).state == 'running')
    events, loads = [], []
    tasks.subscribe(lambda state: events.append(state.sequence) if state.task_id!=blocker.task_id else None)
    specs = [dict(task_id=str(n), job_id=n+1, title=str(n), generation='test',
                  runner=lambda *_: {}, on_cancel_pending=lambda _: None,
                  describe=lambda n=n: loads.append(n) or []) for n in range(150)]
    try:
        assert len(tasks.start_durable_batch(specs)) == 150
        assert len(events) == 1
        for _ in range(6): tasks.get('149')
        assert loads == [149]
    finally:
        gate.set()
        finish(tasks)
    assert len(tasks._records) <= 128 and not tasks._durable_describers


def test_extended_plan_keeps_unit_and_file_ids_without_reading_source_again(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    old, new = tmp_path / 'old.txt', tmp_path / 'new.txt'
    old.write_text('first'); new.write_text('second')
    preview = plan(app, tasks, [old])
    unit = preview['units'][0]['id']
    member = app.import_files(preview['id'], app.generation, unit)['rows'][0]['id']
    scanned = []
    source_files = app._source_files
    def track(path, root):
        scanned.append(path)
        return source_files(path, root)
    monkeypatch.setattr(app, '_source_files', track)
    app.plan_start([{'path': str(path), 'kind': 'file'} for path in [old, new]], app.generation, preview['id'])
    extended = finish(tasks).result['plan']
    assert scanned == [new] and extended['units'][0]['id'] == unit
    assert app.import_files(extended['id'], app.generation, unit)['rows'][0]['id'] == member
    accepted = submit(app, extended, [{'id': unit, 'title': 'Edited title', 'file_ids': [member]}])
    finish(tasks)
    assert accepted['accepted_count'] == 1
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT title FROM documents').fetchone()[0] == 'Edited title'


def test_later_fragment_commits_before_slow_first_one_and_metadata_is_document_scoped(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    monkeypatch.setenv('NATIVE_TOKEN', 'synthetic-native-token')
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    monkeypatch.setattr(cloud_protocols, 'automatic_concurrency', lambda: 2)
    monkeypatch.setattr(concurrency, 'automatic_concurrency', lambda: 2)
    with closing(connect(app.root / LIB_DB_NAME)) as conn, conn:
        other = repo.create_document(conn, 'Another document')
    source = pdf(tmp_path / 'unordered.pdf', 2)
    preview = plan(app, tasks, [source])
    block = threading.Event()
    original = cloud_protocols.send_request
    with server() as state:
        def hold_first(method, url, **kwargs):
            if method == 'GET' and '/api/v2/ocr/jobs/' in url:
                job = url.rsplit('/', 1)[1]
                if state['jobs'][job]['values'] == ['Physical 1']:
                    assert block.wait(10)
                    state['failed_jobs'] = {job}
            return original(method, url, **kwargs)
        monkeypatch.setattr(cloud_protocols, 'send_request', hold_first)
        model = services.save_service(dict(id='unordered', name='Synthetic', type='ocr', provider='paddleocr',
            protocol='paddleocr-api', model='PP-StructureV3', base_url=state['url'], key_env='NATIVE_TOKEN'))
        config = business.default_ingestion_config()
        config['parser'].update(model_id=model['id'], request_chunking={'mode':'custom','pages_per_chunk':1})
        try:
            receipt = submit(app, preview, [{'id': preview['units'][0]['id'], 'title': 'Two pages'}], 'profile',
                             {'ingestion': config, 'remote_confirmed': True})
            def saved_page_two():
                with closing(connect(app.root / LIB_DB_NAME)) as conn:
                    return conn.execute("SELECT 1 FROM pages WHERE page_no=2 AND ocr_text='Physical 2'").fetchone()
            until(saved_page_two)
            task = receipt['tasks'][0]['task_id']
            assert metadata(app, app.generation, other, {'title': 'Edited during OCR'})['updated']
            with pytest.raises(TaskBusyError):
                metadata(app, app.generation, tasks.get(task).document_id, {'title': 'Conflict'})
            with closing(connect(app.root / LIB_DB_NAME)) as conn:
                assert conn.execute('SELECT ocr_status FROM pages WHERE page_no=1').fetchone()[0] == 'pending'
        finally:
            block.set()
            finish(tasks)
        outcome = tasks.get(task)
        assert (outcome.state, outcome.completed, outcome.total) == ('partial', 1, 2)
        row = documents(app, app.generation)['rows'][0]
        assert row['missing_pages'] == 1 and row['retryable']
