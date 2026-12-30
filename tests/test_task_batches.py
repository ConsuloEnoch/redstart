"""Submission-wide controls must not depend on the visible page or session."""
from contextlib import closing
import io
import json
import threading
import uuid

import pytest

from gui.desktop_service import DesktopService
from gui.document_imports import documents, task_control
from gui.electron_sidecar import SidecarProtocol
from gui.task_batches import batches, operate
from gui.tasks import TaskManager
from src.db import connect, LIB_DB_NAME
from src.jobs import finish_job
from test_cloud_protocols import pdf, server
from test_desktop_service import finish, plan
from test_document_imports import setup, submit
from test_recoverable_tasks import until


def inputs(app, tasks, folder, count):
    folder.mkdir()
    paths = [folder / f'{i}.txt' for i in range(count)]
    for path in paths:
        path.write_text(f'{folder.name} {path.name}')
    preview = plan(app, tasks, paths)
    units = app.plan_page(preview['id'], app.generation, 0, 100)['units']
    return preview, [{'id': row['id'], 'title': row['title']} for row in units]


def action(app, batch, name):
    return operate(app, app.generation, batch['submission_id'], name, batch['targets'][name], True)


def test_two_batches_cross_pages_and_dispatch_window(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    first = inputs(app, tasks, tmp_path/'first', 70)
    second = inputs(app, tasks, tmp_path/'second', 52)
    entered = set()

    def held(root, units, engine, context, cancel, profile, accepted_job_id):
        entered.add(accepted_job_id)
        while context.checkpoint():
            cancel.cancelled.wait(.01)
        finish_job(root, accepted_job_id, 'cancelled')
        return {'cancelled': True}

    monkeypatch.setattr(app, '_import', held)
    try:
        one = submit(app, *first)
        two = submit(app, *second)
        until(lambda: len(entered) == 2)
        b, a = batches(app, app.generation)['rows']
        assert a['submission_id'] == one['submission_id'] and b['submission_id'] == two['submission_id']
        assert a['pending'] == 68 and b['pending'] == 52
        assert action(app, a, 'pause')['applied'] == 70
        until(lambda: documents(app, app.generation)['counts']['paused'] == 70 and len(entered) == 4)
        b, a = batches(app, app.generation)['rows']
        assert b['running'] == 2 and len(a['targets']['resume']) == 70
        assert action(app, a, 'resume')['applied'] == 70
        assert action(app, a, 'cancel')['applied'] == 70
        until(lambda: len(batches(app, app.generation)['rows']) == 1)
        assert len(entered) == 4
        assert documents(app, app.generation)['total'] == 52
        assert action(app, b, 'cancel')['applied'] == 52
        finish(tasks)
        assert not batches(app, app.generation)['rows']
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            assert conn.execute("SELECT count(*) FROM jobs WHERE status='cancelled'").fetchone()[0] == 122
    finally:
        tasks.cancel_and_wait(5)


def test_restart_explicit_recovery_and_only_failed_ignore_stale_or_other_jobs(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    first = inputs(app, tasks, tmp_path/'first', 72)
    second = inputs(app, tasks, tmp_path/'second', 2)
    with monkeypatch.context() as patch:
        patch.setattr(tasks, 'start_durable_batch', lambda _: [])
        receipt = submit(app, *first)
        submit(app, *second)
    ids = [row['job_id'] for row in receipt['tasks']]
    for job, state in zip(ids, ['done', 'cancelled', 'partial', 'failed', 'running']):
        finish_job(app.root, job, state)
    task_control(app, 'pause', receipt['tasks'][5]['task_id'])
    restored = DesktopService(TaskManager())
    restored.open(str(app.root))
    service = SidecarProtocol(restored.tasks, stream=io.StringIO())
    service.desktop = restored
    generation = restored.generation
    def send(method, **kwargs):
        return service.handle({'v': 1, 'id': uuid.uuid4().hex, 'method': method,
                               'params': {'generation': generation, **kwargs}})
    b, a = send('task.batches')['result']['rows']
    assert not restored.tasks.active
    assert a['done'] == a['cancelled'] == 1 and a['interrupted'] == 68
    assert a['targets']['retry_failed'] == ids[2:4]
    assert not send('task.batch', submission_id=a['submission_id'], action='recover', job_ids=ids)['ok']
    with pytest.raises(ValueError, match='资料库'):
        operate(restored, app.generation, a['submission_id'], 'cancel', ids, True)
    response = send('task.batch', submission_id=a['submission_id'], action='retry_failed',
                    job_ids=ids + b['targets']['recover'], confirmed=True)
    assert response['result']['applied'] == 2
    finish(restored.tasks)
    assert action(restored, a, 'retry_failed')['applied'] == 0
    assert restored.snapshot()['counts']['documents'] == 2
    gate = threading.Event()
    restored.tasks.start_operation('probe', lambda c, e: (gate.wait(20), {})[-1], queue=True)
    try:
        result = action(restored, a, 'recover')
        assert result['applied'] == 68 and result['skipped'] == 2
        a, b = batches(restored, generation)['rows']
        assert a['total'] == 72 and a['pending'] == 68 and a['done'] == 3
        assert b['interrupted'] == 2 and not b['pending']
        assert len(restored.tasks._durable_waiting) == 4
        assert action(restored, b, 'cancel')['applied'] == 2
        assert action(restored, a, 'cancel')['applied'] == 68
    finally:
        gate.set()
        restored.tasks.cancel_and_wait(5)
        service.close()
    assert not batches(restored, generation)['rows']


def test_batch_retry_only_missing_physical_pages_and_no_unknown_upload(tmp_path, monkeypatch):
    from src.model_access import services, business
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    monkeypatch.setattr('src.model_access.concurrency.automatic_concurrency',lambda:1)
    monkeypatch.setattr('src.model_access.cloud_protocols.automatic_concurrency',lambda:1)
    app, tasks = setup(tmp_path, monkeypatch)
    source = pdf(tmp_path/'source.pdf', 4)
    with server() as state:
        model = services.save_service({'id':'batch-parser','name':'parser','type':'ocr',
            'provider':'paddleocr','model':'PP-StructureV3','base_url':state['url']})
        config = business.default_ingestion_config()
        config['parser'].update(model_id=model['id'], page_range='2-4',
                                request_chunking={'mode':'custom','pages_per_chunk':2})
        state['failed_jobs'] = {'job-2'}
        preview = plan(app, tasks, [source])
        receipt = submit(app, preview, [{'id':preview['units'][0]['id'],'title':'precise source'}],
                         'profile', {'ingestion':config,'service_revisions':{model['id']:model['revision']},
                                     'remote_confirmed':True})
        finish(tasks)
        batch, = batches(app, app.generation)['rows']
        assert batch['targets']['retry_failed'] == [receipt['tasks'][0]['job_id']]
        with closing(connect(app.root/LIB_DB_NAME)) as conn, conn:
            conn.execute("UPDATE parse_requests SET state='unknown',remote_id=NULL WHERE remote_id='job-2'")
        assert action(app, batch, 'retry_failed')['uncertain'] == 1
        assert action(app, batch, 'recover')['uncertain'] == 1
        assert not tasks.active and len(state['jobs']) == 2
        with closing(connect(app.root/LIB_DB_NAME)) as conn, conn:
            conn.execute("UPDATE parse_requests SET state='recoverable',remote_id='job-2' WHERE state='unknown'")
        assert action(app, batch, 'retry_failed')['uncertain'] == 1
        with closing(connect(app.root/LIB_DB_NAME)) as conn, conn:
            conn.execute("UPDATE parse_requests SET state='remote_failed' WHERE remote_id='job-2'")
        assert action(app, batch, 'retry_failed')['applied'] == 1
        finish(tasks)
        assert len(state['jobs']) == 3 and state['jobs']['job-3']['values'] == ['Physical 4']
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            assert [r[0] for r in conn.execute('SELECT ocr_status FROM pages ORDER BY page_no')] == ['pending','done','done','done']
            child = json.loads(conn.execute("SELECT params FROM jobs WHERE kind='ingest' ORDER BY id DESC").fetchone()[0])
            assert child['model_business']['source_page_range'] == '2-4'
            assert not child['model_business']['recovery_policy']['resubmit_unknown']
        assert not batches(app, app.generation)['rows']


def test_maximum_backlog_keeps_lazy_records_and_coalesces_control_events(tmp_path, monkeypatch):
    from gui.document_imports import _schedule
    app, tasks = setup(tmp_path, monkeypatch)
    sid = uuid.uuid4().hex
    gate = threading.Event()
    tasks.start_operation('probe', lambda c, e: (gate.wait(60), {})[-1], queue=True)
    try:
        with closing(connect(app.root/LIB_DB_NAME)) as conn, conn:
            jobs = []
            for i in range(4096):
                params = {'task_id': uuid.uuid4().hex, 'titles': [f'Item {i}'], 'submission_id': sid,
                          'task_progress': {'intent': 'run'}, 'file_progress': []}
                job = conn.execute("INSERT INTO jobs(kind,status,params) VALUES('ingest','pending',?)",
                                   (json.dumps(params),)).lastrowid
                jobs.append((job, params))
        _schedule(app, app.root, app.generation, jobs)
        events = []
        tasks.subscribe(lambda snapshot: events.append(snapshot.sequence))
        for name in ('pause', 'resume', 'cancel'):
            batch, = batches(app, app.generation)['rows']
            assert batch['total'] == len(jobs)
            assert len(tasks._durable_describers) == 4096
            assert len(tasks._cloud_ready) <= 64
            assert action(app, batch, name)['applied'] == len(jobs)
        assert len(events) == 3
        assert not batches(app, app.generation)['rows']
        assert not tasks._cloud_ready and not tasks._durable_waiting
    finally:
        gate.set()
        tasks.cancel_and_wait(5)


def test_retry_of_registered_attempt_keeps_its_submission_and_local_text(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    receipt = submit(app, *inputs(app, tasks, tmp_path/'registered', 1))
    finish(tasks)
    first = receipt['tasks'][0]['job_id']
    finish_job(app.root, first, 'partial')
    retry = app.retry_import(app.generation, first, {'mode':'snapshot'})
    finish(tasks)
    finish_job(app.root, retry['job_id'], 'failed')
    batch, = batches(app, app.generation)['rows']
    assert batch['total'] == 1 and batch['targets']['retry_failed'] == [retry['job_id']]
    assert action(app, batch, 'retry_failed')['applied'] == 1
    finish(tasks)
    assert not batches(app, app.generation)['rows']
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT count(*) FROM job_history WHERE submission_id=?", (receipt['submission_id'],)).fetchone()[0] == 3
        assert conn.execute("SELECT ocr_text FROM pages").fetchone()[0] == 'registered 0.txt'
