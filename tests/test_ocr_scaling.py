"""Selected-page fault isolation, bounded work and service feedback on localhost."""
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import time
import uuid

import numpy as np
import pymupdf
import pytest

from gui import task_batches
from gui.business_actions import submit_process
from src import ingest, repo
from src.db import LIB_DB_NAME, connect
from src.model_access import business, cloud_protocols as cloud, services
from src.model_access import fragment_window
from test_cloud_protocols import server, service
from test_desktop_service import plan, finish
from test_document_imports import setup, submit
from test_pdf_text_import import make_pdf, options, import_pdf


@pytest.fixture
def desktop(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch)
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    monkeypatch.setenv('NATIVE_TOKEN','synthetic')
    with server() as remote:
        try:
            yield app,tasks,remote
        finally:
            if tasks.active:tasks.cancel_and_wait(10)


def read(app,sql):
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        return [tuple(row) for row in conn.execute(sql)]


def inspect_parser(monkeypatch, *, limit=None, concurrency=2):
    stats = []
    before,after = cloud.CloudParser.__init__, cloud.CloudParser.release_source
    def init(self,*a,**kw):
        before(self,*a,**kw)
        if limit is not None:self.max_bytes=limit
        self.parallelism=min(concurrency,self.parallelism)
    def release(self,file):
        state=self._files.get(str(Path(file).resolve()))
        if state:
            stats.append(dict(peak=state.peak_files,bytes=state.peak_bytes,
                              logs=len(state.records),responses=len(state.buffer),
                              files=len(list(Path(self._temp.name).rglob('*.pdf')))))
        after(self,file)
    monkeypatch.setattr(cloud.CloudParser,'__init__',init)
    monkeypatch.setattr(cloud.CloudParser,'release_source',release)
    return stats


def test_oversize_leaf_only_fails_itself_and_is_only_page_retried(desktop,tmp_path,monkeypatch):
    app,tasks,remote=desktop
    source=tmp_path/'oversize.pdf'
    with pymupdf.open() as doc:
        for n in range(6):
            page=doc.new_page(width=200,height=100)
            page.insert_text((10,30),f'Leaf {n+1}')
            if n==4:
                data=np.random.default_rng(12).integers(0,256,12000,dtype=np.uint8).tobytes()
                page.insert_image(page.rect,pixmap=pymupdf.Pixmap(pymupdf.csGRAY,120,100,data,False))
        doc.save(source)
    opts=options(remote)
    with monkeypatch.context() as small:
        stats=inspect_parser(small,limit=4096)
        result=import_pdf(app,tasks,source,opts)
        assert result.state=='partial' and result.failed_pages==1
        assert read(app,"SELECT page_no FROM pages WHERE ocr_status!='done'")==[(5,)]
        assert sorted(v for job in remote['jobs'].values() for v in job['values'])==[
            'Leaf 1','Leaf 2','Leaf 3','Leaf 4','Leaf 6']
        assert len(stats)==1 and stats[0]['files']==0 and stats[0]['logs']==5
    before=len(remote['jobs'])
    app.retry_import(app.generation,result.job_id,{'mode':'snapshot','remote_confirmed':True})
    assert finish(tasks).state=='done'
    assert list(remote['jobs'].values())[before:][0]['values']==['Leaf 5']
    assert len(remote['jobs'])==before+1


def test_bounded_window_yields_before_full_split_and_cleans_early(desktop,tmp_path,monkeypatch):
    app,tasks,remote=desktop
    stats=inspect_parser(monkeypatch)
    first=[]
    run=cloud.CloudParser._execute
    def execute(self,*args):
        if not first:
            first.append(len(list(Path(self._temp.name).rglob('*.pdf'))))
        return run(self,*args)
    monkeypatch.setattr(cloud.CloudParser,'_execute',execute)
    opts=options(remote)
    opts['ingestion']['parser']['request_chunking']={'mode':'custom','pages_per_chunk':1}
    source=make_pdf(tmp_path/'long.pdf',[f'Leaf {i}' for i in range(24)])
    assert import_pdf(app,tasks,source,opts).state=='done'
    assert len(remote['jobs'])==24 and 1<=first[0]<=2
    assert stats[0]['peak']<=2 and stats[0]['responses']<=2 and stats[0]['files']==0
    assert stats[0]['bytes']<=fragment_window.UPLOAD_WINDOW_BYTES
    assert read(app,'SELECT ocr_text FROM pages ORDER BY page_no')==[(f'Leaf {i}',) for i in range(24)]


def test_full_temp_volume_preserves_pending_pages_without_inference(desktop,tmp_path,monkeypatch):
    app,tasks,remote=desktop
    original=fragment_window.shutil.disk_usage
    def space(folder):
        return SimpleNamespace(free=1) if 'parse-cloud-' in str(folder) else original(folder)
    monkeypatch.setattr(fragment_window.shutil,'disk_usage',space)
    source=make_pdf(tmp_path/'space.pdf',['Leaf 1','Leaf 2'])
    result=import_pdf(app,tasks,source,options(remote))
    assert result.state=='partial' and '临时目录' in result.result['ocr_deferred']
    assert not remote['calls']
    assert read(app,'SELECT ocr_status FROM pages')==[('pending',),('pending',)]


def test_sibling_volumes_use_one_plan_per_source_and_one_document_refresh(desktop,tmp_path,monkeypatch):
    app,tasks,remote=desktop
    folder=tmp_path/'volumes'
    folder.mkdir()
    for i in range(24):
        make_pdf(folder/f'{i:03d}.pdf',[f'Leaf {i}'])
    preview=plan(app,tasks,[folder])
    submit(app,preview,[dict(id=preview['units'][0]['id'],title='Volumes')],'store')
    finish(tasks)
    counts={'pages':0,'status':0}
    def count(func,key):
        def wrapper(*args,**kwargs):
            counts[key]+=1
            return func(*args,**kwargs)
        return wrapper
    monkeypatch.setattr(ingest,'pdf_page_count',count(ingest.pdf_page_count,'pages'))
    monkeypatch.setattr(repo,'update_document_status',count(repo.update_document_status,'status'))
    monkeypatch.setattr(ingest,'_files_of_document',lambda *a,**k:pytest.fail('unrelated sibling scan'))
    submit_process(app,app.generation,[1],'ocr',options(remote),uuid.uuid4().hex)
    assert finish(tasks).state=='done'
    assert counts=={'pages':24,'status':1}
    assert read(app,'SELECT ocr_text FROM pages ORDER BY page_no')==[(f'Leaf {i}',) for i in range(24)]
    details=read(app,"""EXPLAIN QUERY PLAN SELECT * FROM parse_requests
            WHERE source_sha256='h' AND service_id='x' AND service_revision='y' ORDER BY updated_at,id""")
    assert any('idx_parse_source_history' in row[3] for row in details)
    assert not any('TEMP B-TREE' in row[3] or 'SCAN parse_requests' in row[3] for row in details)


@pytest.mark.parametrize('status',[401,429])
def test_service_wide_rejection_stops_new_submissions_and_pauses_siblings(desktop,tmp_path,monkeypatch,status):
    app,tasks,remote=desktop
    tasks.set_concurrency({'mode':'manual','limit':1})
    monkeypatch.setattr(cloud,'automatic_concurrency',lambda:1)
    paths=[make_pdf(tmp_path/f'scan{i}.pdf',[f'Q{i}{n}' for n in range(10)]) for i in range(3)]
    remote['vision_statuses']=[status]*30
    remote['retry_after']=120
    model=services.save_service(service(remote,'custom'))
    cfg=business.default_ingestion_config()
    cfg['parser'].update(enabled=True,model_id=model['id'])
    opts={'ingestion':cfg,'remote_confirmed':True}
    preview=plan(app,tasks,paths)
    rows=[dict(id=r['id'],title=r['title']) for r in preview['units']]
    receipt=submit(app,preview,rows,'profile',opts)
    first=receipt['tasks'][0]
    end=time.monotonic()+12
    while tasks.get(first['task_id']).state not in tasks.TERMINAL and time.monotonic()<end:
        time.sleep(.01)
    state=tasks.get(first['task_id'])
    assert state.state=='partial' and state.failed_pages==1, state.error
    assert len(remote['calls'])==1
    assert read(app,"SELECT count(*) FROM pages WHERE ocr_status='pending'")==[(9,)]
    group,=task_batches.batches(app,app.generation)['rows']
    assert len(group['targets']['resume'])==2
    assert all(tasks.get(row['task_id']).phase=='service_paused' for row in receipt['tasks'][1:])
    remote['vision_statuses']=[]
    # Other services in different submissions remain usable.
    source=make_pdf(tmp_path/'other.pdf',['Leaf 1'])
    preview=plan_without_waiting_for_suspended(app,tasks,source)
    other=submit(app,preview,[dict(id=preview['units'][0]['id'],title='Other')],'profile',options(remote))
    deadline=time.monotonic()+10
    while tasks.get(other['tasks'][0]['task_id']).state!='done' and time.monotonic()<deadline:
        time.sleep(.01)
    assert len(remote['jobs'])==1
    task_batches.operate(app,app.generation,group['submission_id'],'resume',group['targets']['resume'])
    finish(tasks)
    app.retry_import(app.generation,first['job_id'],{'mode':'snapshot','remote_confirmed':True})
    assert finish(tasks).state=='done'
    assert read(app,"SELECT count(*) FROM pages WHERE ocr_status='done'")==[(31,)]


def plan_without_waiting_for_suspended(app,tasks,path):
    job=app.plan_start([dict(path=str(path),kind='file')],app.generation)
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        task=tasks.get(job['task_id'])
        if task.state=='done':
            return task.result['plan']
        time.sleep(.01)
    pytest.fail('independent preflight blocked')


def test_transport_outage_across_short_documents_stops_remaining_queue(desktop,tmp_path,monkeypatch):
    app,tasks,remote=desktop
    tasks.set_concurrency({'mode':'manual','limit':1})
    sources=[make_pdf(tmp_path/f'item-{n}.pdf',[f'Leaf {n}']) for n in range(5)]
    calls=[]
    def outage(self,source,part,row):
        calls.append(row['id'])
        raise cloud.ProtocolHTTPError(503,phase='submit')
    monkeypatch.setattr(cloud.CloudParser,'_paddle',outage)
    preview=plan(app,tasks,sources)
    rows=[dict(id=u['id'],title=u['title']) for u in preview['units']]
    receipt=submit(app,preview,rows,'profile',options(remote))
    second=receipt['tasks'][1]['task_id']
    end=time.monotonic()+10
    while tasks.get(second).state not in tasks.TERMINAL and time.monotonic()<end:
        time.sleep(.01)
    assert len(calls)==2
    batch,=task_batches.batches(app,app.generation)['rows']
    assert len(batch['targets']['resume'])==3
    task_batches.operate(app,app.generation,batch['submission_id'],'cancel',batch['targets']['cancel'],confirmed=True)
    assert not tasks.active


def test_late_source_change_stops_rolling_upload(desktop,tmp_path,monkeypatch):
    app,tasks,remote=desktop
    monkeypatch.setattr(cloud,'automatic_concurrency',lambda:1)
    source=make_pdf(tmp_path/'change.pdf',['Leaf 1','Leaf 2','Leaf 3'])
    opts=options(remote)
    opts['ingestion']['parser']['request_chunking']={'mode':'custom','pages_per_chunk':1}
    signature=cloud.CloudParser._signature
    def changed(path):
        value=signature(path)
        return (*value,1) if remote['jobs'] else value
    monkeypatch.setattr(cloud.CloudParser,'_signature',staticmethod(changed))
    result=import_pdf(app,tasks,source,opts)
    assert result.state=='partial' and len(remote['jobs'])==1
    assert read(app,'SELECT ocr_status FROM pages ORDER BY page_no')==[('done',),('pending',),('pending',)]
