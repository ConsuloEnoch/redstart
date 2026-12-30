"""Small fault-injected queue tests. Full scale lives in the opt-in stress runner."""
from contextlib import closing
import json
import time
import uuid

import pytest

from gui import admission, document_imports, task_batches
from gui.business_actions import submit_process
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src.db import LIB_DB_NAME, connect
from src.jobs import finish_job
from src.ocredit import edit_page_with_text
from test_cloud_protocols import server
from test_desktop_service import finish
from test_document_imports import setup
from test_pdf_text_import import import_pdf, make_pdf, options


def request(app, **params):
    task = admission.start(app, {'generation':app.generation,**params})
    limit = time.monotonic() + 30
    while time.monotonic() < limit:
        current = app.tasks.get(task['task_id'])
        if current.state in app.tasks.TERMINAL:
            assert current.state == 'done', current.error
            return current.result
        time.sleep(.01)
    raise AssertionError('admission did not finish')


def test_manifest_dispatch_interrupted_after_first_window_is_recoverable(tmp_path,monkeypatch):
    app,tasks = setup(tmp_path,monkeypatch)
    folder = tmp_path / 'many'
    folder.mkdir()
    count = admission.WINDOW * 2 + 1
    for i in range(count):
        (folder / f'item-{i}.txt').write_text(f'Synthetic body {i}',encoding='utf-8')
    app.plan_start([dict(path=str(folder),kind='directory',grant_id=uuid.uuid4().hex)],
                   app.generation,folder_mode='by_file')
    preview = finish(tasks).result['plan']
    units = app._plans[preview['id']]['units']
    sid, ids = uuid.uuid4().hex, [u['id'] for u in units]
    params = dict(plan_id=preview['id'],ids=ids,engine='text')
    revision = request(app,action='review',**params)['review_revision']
    page = admission.review_page(app,app.generation,preview['id'],revision,250)
    assert [row['id'] for row in page['units']] == ids[250:]
    with pytest.raises(ValueError,match='改变'):
        admission.review_page(app,app.generation,preview['id'],'stale',100)
    original = document_imports._schedule
    dispatched = []
    def lose_process(service,root,generation,entries):
        if dispatched:
            raise RuntimeError('synthetic loss of dispatch')
        dispatched.extend(job for job,_ in entries)
        for job in dispatched:
            finish_job(root,job,'done')
    monkeypatch.setattr(document_imports,'_schedule',lose_process)
    submit = dict(action='submit',submission_id=sid,revision=revision,**params)
    assert request(app,**submit) == {'receipt_id':sid}
    assert len(dispatched) == admission.WINDOW
    assert request(app,**submit) == {'receipt_id':sid}
    restored = DesktopService(TaskManager(cloud_limit=2))
    restored.open(str(app.root))
    receipt = restored.import_submission(restored.generation,sid)
    assert receipt['accepted_count'] == count and receipt['window_count'] == 3
    assert sum((admission.receipt_page(receipt,n)['accepted_ids']
                for n in range(0,count,admission.WINDOW)),[]) == ids
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        rows = conn.execute("SELECT params FROM jobs WHERE kind='ingest' ORDER BY id").fetchall()
        assert [json.loads(r[0])['submission_position'] for r in rows] == list(range(count))
    batch, = task_batches.batches(restored,restored.generation)['rows']
    assert batch['total']==count and batch['done']==admission.WINDOW
    assert batch['interrupted']==count-admission.WINDOW and not restored.tasks.active
    seen=[]
    def check_manifest(root,units,engine,context,cancel,profile,accepted_job_id=None):
        seen.append(units[0]['title'])
        finish_job(root,accepted_job_id,'done')
        return {'job_id':accepted_job_id}
    monkeypatch.setattr(document_imports,'_schedule',original)
    monkeypatch.setattr(restored,'_import',check_manifest)
    result = request(restored,action='recover',ids=batch['targets']['recover'],submission_id=sid,confirmed=True)
    assert result['batch']['applied']==count-admission.WINDOW
    finish(restored.tasks)
    assert sorted(seen)==sorted(row['title'] for row in units[admission.WINDOW:])
    assert not task_batches.batches(restored,restored.generation)['rows']


def test_completed_scope_is_skipped_and_pending_targets_never_expand(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch)
    monkeypatch.setenv('NATIVE_TOKEN','synthetic')
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    source=make_pdf(tmp_path/'many.pdf',['Leaf 1','Leaf 2','Leaf 3'])
    import_pdf(app,tasks,source,None,'store')
    edit_page_with_text(app.root,1,1,'手工校对')
    with server() as remote:
        opts=options(remote,page_range='1')
        sid=uuid.uuid4().hex
        assert request(app,action='ocr',ids=[1],processing=opts,submission_id=sid)['receipt_id']==sid
        receipt=app.import_submission(app.generation,sid)
        assert receipt['accepted_count']==receipt['rejected_count']==0
        assert receipt['skipped_ids']==['1'] and not remote['calls']
        opts['ingestion']['parser']['page_range']=None
        with monkeypatch.context() as hold:
            hold.setattr(tasks,'start_durable_batch',lambda _:[])
            first=submit_process(app,app.generation,[1],'ocr',opts,uuid.uuid4().hex)
        job=first['tasks'][0]['job_id']
        edit_page_with_text(app.root,1,2,'排队时校对')
        with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
            # Simulate a different operation reopening a page outside this request.
            conn.execute("UPDATE pages SET ocr_status='pending',review_status='pending' WHERE page_no=1")
        app.retry_import(app.generation,job,{'mode':'snapshot','remote_confirmed':True})
        assert finish(tasks).state=='done'
        assert [r['values'] for r in remote['jobs'].values()]==[['Leaf 3']]
        opts['ingestion']['parser']['page_range']='2-3'
        repeat=submit_process(app,app.generation,[1],'ocr',opts,uuid.uuid4().hex)
        assert repeat['skipped_count']==1 and not repeat['tasks']
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            assert conn.execute("SELECT count(*) FROM jobs WHERE kind='reocr'").fetchone()[0]==2
            assert conn.execute("SELECT ocr_text FROM pages WHERE page_no=2").fetchone()[0]=='排队时校对'


def test_cross_window_pause_resume_cancel_uses_fixed_parent(tmp_path,monkeypatch):
    from threading import Event
    app,tasks=setup(tmp_path,monkeypatch)
    gate=Event()
    tasks.start_operation('probe',lambda *_:(gate.wait(30),{})[-1],queue=True)
    try:
        sid=uuid.uuid4().hex
        entries=[]
        for i in range(4097):
            key=uuid.uuid4().hex
            entries.append(dict(task_id=key,logical_task_id=key,titles=[f'Item {i}'],
                                file_progress=[],submission_id=sid,task_progress={'intent':'run'},
                                model_business={'config':{'embedding':{'enabled':False}}}))
        receipt=admission.persist(app,app.generation,'ingest',sid,'synthetic',entries,
                                 [str(i) for i in range(len(entries))],[])
        assert receipt['window_count']==33
        for action in ['pause','resume','cancel']:
            batch,=task_batches.batches(app,app.generation)['rows']
            ids=batch['targets'][action]
            assert len(ids)==4097
            result=task_batches.operate(app,app.generation,sid,action,ids,confirmed=True)
            assert result['applied']==4097 and not result['skipped']
        assert not task_batches.batches(app,app.generation)['rows']
    finally:
        gate.set()
        finish(tasks)
