"""Problem tasks survive restart, keep exact scopes and never replay by listing."""
from contextlib import closing
import copy
import json
import threading
import time

import pytest

from gui.desktop_service import DesktopService,StoreOnlyEngine
from gui.tasks import TaskManager
from src.db import connect,LIB_DB_NAME
from src.ingest import ingest,sha256_of
from src.model_access import services,business
from src.business_pipeline import accept_job
from src.model_access.parser_jobs import ParseRequestStore,service_semantics,digest_json
from test_cloud_protocols import pdf,server
from test_desktop_service import plan


def until(predicate):
    end=time.monotonic()+8
    while not predicate() and time.monotonic()<end:time.sleep(.005)
    assert predicate()


def desktop(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    tasks=TaskManager(cloud_limit=1);app=DesktopService(tasks);app.create(str(tmp_path),'library')
    return app,tasks


def test_problem_card_restores_and_retry_keeps_source_page_scope_and_lineage(tmp_path,monkeypatch):
    monkeypatch.setattr('src.model_access.concurrency.automatic_concurrency',lambda:1)
    monkeypatch.setattr('src.model_access.cloud_protocols.automatic_concurrency',lambda:1)
    app,tasks=desktop(tmp_path,monkeypatch)
    source=pdf(tmp_path/'source.pdf',4)
    with server() as state:
        model=services.save_service({'id':'saved-parser','name':'parser','type':'ocr','provider':'paddleocr',
            'model':'PP-StructureV3','base_url':state['url']})
        config=business.default_ingestion_config();config['parser'].update(model_id=model['id'],page_range='2-4',request_chunking={'mode':'custom','pages_per_chunk':2})
        state['failed_jobs']={'job-2'}
        preview=plan(app,tasks,[source]);started=app.import_start(preview['id'],app.generation,
            [{'id':preview['units'][0]['id'],'title':'precise source'}],'profile',
            {'ingestion':config,'service_revisions':{model['id']:model['revision']},'remote_confirmed':True})
        until(lambda:not tasks.active)
        first=tasks.get(started['task_id']);assert first.state=='partial',first.error
        assert first.result['failed_pages']==1
        restored=DesktopService(TaskManager(cloud_limit=1));restored.open(str(app.root))
        pending=restored.pending_imports(restored.generation)
        assert pending['total']==1
        row=pending['rows'][0]
        assert row['job_id']==first.job_id and row['missing_pages']==row['transport_error_pages']==1
        assert row['retryable'] and row['service_summary']==['解析：PP-StructureV3']
        rendered=json.dumps(pending)
        assert 'model_business' not in rendered and 'key_ref' not in rendered and state['url'] not in rendered
        gate=threading.Event()
        restored.tasks.start_operation('probe',lambda c,e:(gate.wait(4),{})[-1],queue=True)
        try:
            retry=restored.retry_import(restored.generation,first.job_id,{'mode':'snapshot','remote_confirmed':True})
            duplicate=restored.retry_import(restored.generation,first.job_id,{'mode':'snapshot','remote_confirmed':True})
            assert retry['task_id']==duplicate['task_id']
            assert restored.pending_imports(restored.generation)['total']==0
            with pytest.raises(ValueError,match='运行'):restored.dismiss_import(restored.generation,first.job_id)
            gate.set();until(lambda:not restored.tasks.active)
        finally:gate.set();restored.tasks.cancel_and_wait(5)
        assert restored.tasks.get(retry['task_id']).state=='done'
        assert len(state['jobs'])==3 and state['jobs']['job-3']['values']==['Physical 4']
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            assert [tuple(value) for value in conn.execute('SELECT page_no,ocr_status FROM pages ORDER BY page_no')]==[(1,'pending'),(2,'done'),(3,'done'),(4,'done')]
            child=json.loads(conn.execute('SELECT params FROM jobs WHERE id=?',(retry['job_id'],)).fetchone()[0])
            assert child['resume_of']==first.job_id and child['task_progress']['lineage_id']==first.job_id
            assert child['model_business']['source_page_range']=='2-4'
        assert restored.pending_imports(restored.generation)['total']==0


def test_unknown_request_is_visible_without_inference_and_dismiss_is_persistent(tmp_path,monkeypatch):
    app,tasks=desktop(tmp_path,monkeypatch)
    source=pdf(app.root/'consume'/'unknown.pdf',3);digest=sha256_of(source)
    ingest(app.root,StoreOnlyEngine(),register_only=True)
    model=services.save_service({'id':'unknown-parser','name':'parser','type':'ocr','provider':'mineru',
        'model':'vlm','base_url':'https://synthetic.invalid/api/v4'})
    recipe=business.default_ingestion_config();recipe['parser'].update(model_id=model['id'],page_range='2')
    snapshot=business.resolve_ingestion_config(recipe)
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        job=accept_job(conn,'ingest',snapshot,params={'source_hashes':[digest],'titles':['unknown source']})
        file=app.root/conn.execute('SELECT file_path FROM files').fetchone()[0]
    store=ParseRequestStore(app.root)
    recipe=digest_json({key:snapshot['effective']['parser'].get(key) for key in ('ocr_mode','language','enable_table','enable_formula')})
    row=store.ensure(source=file,source_hash=digest,service=snapshot['services']['parser'],revision=service_semantics(snapshot['services']['parser']),pages=[1,2,3],recipe=recipe,job_id=job)
    store.update(row['id'],state='unknown',error='网络连接失败；token=synthetic-token https://private.invalid/signed?secret=x')
    def forbidden(*args,**kwargs):raise AssertionError('listing must not call a vendor')
    monkeypatch.setattr('src.model_access.cloud_protocols.send_request',forbidden)
    pending=app.pending_imports(app.generation);item=pending['rows'][0]
    assert item['unknown_pages']==item['unknown_requests']==item['missing_pages']==1
    assert item['interrupted'] and item['retryable']
    assert 'synthetic-token' not in json.dumps(item) and 'private.invalid' not in json.dumps(item)
    assert app.dismiss_import(app.generation,job)=={'dismissed':True,'job_id':job}
    restarted=DesktopService(TaskManager());restarted.open(str(app.root))
    assert restarted.pending_imports(restarted.generation)['total']==0
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]==1
        assert conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]==1
        assert conn.execute('SELECT state FROM parse_requests').fetchone()[0]=='unknown'


def test_missing_scope_is_blocked_instead_of_resuming_entire_library(tmp_path,monkeypatch):
    app,tasks=desktop(tmp_path,monkeypatch)
    snapshot={'config':business.default_ingestion_config(),'services':{},'effective':{}}
    snapshot['config']['parser']['enabled']=False
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        job=accept_job(conn,'ingest',snapshot,params={})
    item=app.pending_imports(app.generation)['rows'][0]
    assert not item['retryable'] and item['file_count']==0
    with pytest.raises(ValueError,match='全库'):app.retry_import(app.generation,job,{'mode':'snapshot','remote_confirmed':True})
    with closing(connect(app.root/LIB_DB_NAME)) as conn:assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]==1


def test_concurrency_lowering_drains_running_work_and_increasing_starts_queue():
    tasks=TaskManager(cloud_limit=2);gates=[threading.Event() for _ in range(4)];entered=[]
    def run(index):
        def execute(context,cancel):entered.append(index);gates[index].wait(5);return {}
        return execute
    jobs=[tasks.start_operation('ingest',run(index),lane='cloud',queue=True) for index in range(4)]
    try:
        until(lambda:len(entered)==2)
        lowered=tasks.set_concurrency({'mode':'manual','limit':1})
        assert lowered['limit']==1 and lowered['running_count']==2
        gates[0].set();until(lambda:tasks.get(jobs[0].task_id).state=='done')
        assert len(entered)==2
        raised=tasks.set_concurrency({'mode':'manual','limit':3})
        until(lambda:len(entered)==4)
        assert raised['configured_limit']==3
        automatic=tasks.set_concurrency({'mode':'auto'})
        assert automatic['mode']=='auto' and automatic['configured_limit'] is None
        assert 1<=automatic['limit']<=4
    finally:
        for gate in gates:gate.set()
        tasks.cancel_and_wait(5)


def test_current_retry_vector_range_stays_frozen_after_disabling_ocr(tmp_path,monkeypatch):
    from src import repo
    from src.textnorm import prepare_for_index
    app,tasks=desktop(tmp_path,monkeypatch)
    source=pdf(app.root/'consume'/'scoped.pdf',3);digest=sha256_of(source)
    ingest(app.root,StoreOnlyEngine(),register_only=True)
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        for page in conn.execute('SELECT id,page_no FROM pages ORDER BY page_no').fetchall():
            text=f'isolated source page {page["page_no"]}';norm,seg=prepare_for_index(text)
            repo.fill_page(conn,page['id'],text=text,norm=norm,seg=seg,engine='synthetic',conf=None)
    parser=services.save_service({'id':'scope-parser','name':'parser','type':'ocr','provider':'paddleocr','model':'PP-StructureV3','base_url':'https://synthetic.invalid'})
    original=business.default_ingestion_config();original['parser'].update(model_id=parser['id'],page_range='2')
    frozen=business.resolve_ingestion_config(original)
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        job=accept_job(conn,'ingest',frozen,params={'source_hashes':[digest]})
        conn.execute("UPDATE jobs SET status='partial' WHERE id=?",(job,))
    with server() as state:
        vector=services.save_service({'id':'scope-vector','name':'vector','type':'embedding','provider':'qwen','model':'text-embedding-v4','base_url':state['url']+'/api/v1'})
        current=business.default_ingestion_config();current['parser']['enabled']=False
        current['embedding'].update(enabled=True,model_id=vector['id'])
        retry=app.retry_import(app.generation,job,{'mode':'current','ingestion':current,
            'service_revisions':{vector['id']:vector['revision']},'remote_confirmed':True})
        until(lambda:not tasks.active)
        assert tasks.get(retry['task_id']).state=='done',tasks.get(retry['task_id']).error
        assert state['embedding']['input']['texts']==['isolated source page 2']
        assert all('ocr/jobs' not in path for method,path,_ in state['calls'])
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        assert [row[0] for row in conn.execute('SELECT DISTINCT p.page_no FROM chunk_spans s JOIN pages p ON p.id=s.page_id')]==[2]


def test_registered_original_without_pages_is_blocked_not_zero_page_success(tmp_path,monkeypatch):
    app,tasks=desktop(tmp_path,monkeypatch)
    source=pdf(app.root/'consume'/'interrupted.pdf',2);digest=sha256_of(source)
    ingest(app.root,StoreOnlyEngine(),register_only=True)
    config=business.default_ingestion_config();config['parser']['enabled']=False
    snapshot={'config':config,'services':{},'effective':{}}
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        job=accept_job(conn,'ingest',snapshot,params={'source_hashes':[digest]})
        conn.execute('DELETE FROM pages')
    row=app.pending_imports(app.generation)['rows'][0]
    assert not row['retryable'] and row['missing_pages']==0
    with pytest.raises(ValueError,match='页面范围'):app.retry_import(app.generation,job,{'remote_confirmed':True})
    with closing(connect(app.root/LIB_DB_NAME)) as conn:assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]==1
