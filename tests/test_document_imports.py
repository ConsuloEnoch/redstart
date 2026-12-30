"""GUI admission creates independent, durable document jobs using synthetic files."""
from contextlib import closing
import json
import threading
import time
import uuid

import pytest

from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from gui.document_imports import documents,task_control
from src.db import connect,LIB_DB_NAME
from test_desktop_service import plan,finish


def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    tasks=TaskManager(cloud_limit=2);app=DesktopService(tasks);app.create(str(tmp_path),'library')
    return app,tasks


def submit(app,preview,assignments,engine='text',processing=None,token=None):
    report=app.import_review(preview['id'],app.generation,assignments,engine,processing)
    return app.import_submit(preview['id'],app.generation,report['revision'],assignments,engine,processing,token or uuid.uuid4().hex)


def test_same_titles_are_independent_documents_and_receipt_is_durable(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch)
    inputs=[]
    for index in range(3):
        file=tmp_path/f'input-{index}.txt';file.write_text(f'Unique body {index}',encoding='utf-8');inputs.append(file)
    preview=plan(app,tasks,inputs);assignments=[{'id':row['id'],'title':'Same title'} for row in preview['units']]
    receipt=submit(app,preview,assignments);finish(tasks)
    assert receipt['accepted_count']==3 and len({row['task_id'] for row in receipt['tasks']})==3
    assert all(row['files']==[] for row in receipt['tasks'])
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM documents').fetchone()[0]==3
        jobs=conn.execute("SELECT params FROM jobs WHERE kind='ingest'").fetchall()
        assert len(jobs)==3 and all(len(json.loads(row[0])['source_hashes'])==1 for row in jobs)
    restarted=DesktopService(TaskManager());restarted.open(str(app.root))
    assert restarted.import_submission(restarted.generation,receipt['submission_id'])==receipt
    report=app.import_review(preview['id'],app.generation,assignments,'text')
    assert app.import_submit(preview['id'],app.generation,report['revision'],assignments,'text',None,receipt['submission_id'])==receipt
    with pytest.raises(ValueError,match='不同'):app.import_submit(preview['id'],app.generation,'stale',[],None,None,receipt['submission_id'])
    assert app.history(app.generation)['total']==3
    from src.jobs import list_jobs
    assert len(list_jobs(app.root))==3
    assert documents(app,app.generation)['total']==0


def test_ready_only_retains_changed_source_and_split_directory_order(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);folder=tmp_path/'bundle';folder.mkdir()
    for index in range(3):(folder/f'{index}.txt').write_text(f'Body {index}',encoding='utf-8')
    preview=plan(app,tasks,[folder]);unit=preview['units'][0]
    members=app.import_files(preview['id'],app.generation,unit['id'])['rows']
    assignments=[{'id':uuid.uuid4().hex,'source_id':unit['id'],'file_ids':[member['id']],'title':f'Doc {index}'} for index,member in enumerate(members)]
    (folder/'1.txt').write_text('changed source body',encoding='utf-8')
    receipt=submit(app,preview,assignments);finish(tasks)
    assert receipt['accepted_count']==2 and len(receipt['rejected'])==1
    assert receipt['rejected'][0]['id']==assignments[1]['id']
    assert app.snapshot()['counts']['documents']==2
    assert (folder/'1.txt').read_text()=='changed source body'


def test_explicit_group_only_merges_selected_units(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);sources=[]
    for index in range(2):
        path=tmp_path/f'part-{index}.txt';path.write_text(f'Part {index}',encoding='utf-8');sources.append(path)
    preview=plan(app,tasks,sources)
    receipt=submit(app,preview,[{'id':unit['id'],'title':'Joined','group_id':'explicit'} for unit in preview['units']]);finish(tasks)
    assert receipt['accepted_count']==1 and len(receipt['accepted_ids'])==2
    assert app.snapshot()['counts']['documents']==1 and app.snapshot()['counts']['files']==2


def test_more_than_64_jobs_are_durable_and_individually_cancelable(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);sources=[]
    for index in range(72):
        source=tmp_path/f'doc-{index}.txt';source.write_text(f'Body {index}',encoding='utf-8');sources.append(source)
    preview=plan(app,tasks,sources);all_units=app.plan_page(preview['id'],app.generation,0,100)['units']
    entered=threading.Event();release=threading.Event();calls=[]
    def fake_import(root,units,engine,context,cancel,profile,accepted_job_id=None):
        calls.append(accepted_job_id);entered.set()
        while not release.wait(.005):
            if not context.checkpoint():return {'cancelled':True}
        from src.jobs import finish_job
        finish_job(root,accepted_job_id,'done');return {'job_id':accepted_job_id}
    monkeypatch.setattr(app,'_import',fake_import)
    try:
        receipt=submit(app,preview,[{'id':unit['id'],'title':unit['title']} for unit in all_units]);assert entered.wait(2)
        assert receipt['accepted_count']==72 and len(receipt['tasks'])==50
        assert len(tasks._cloud_ready)<=64 and len(tasks._durable_waiting)>0
        page=documents(app,app.generation,offset=50)
        assert page['total']==72 and len(page['rows'])==22
        victim=next(row for row in page['rows'] if row['state']=='pending')
        task_control(app,'cancel',victim['task_id'])
        assert tasks.get(victim['task_id']).state=='cancelled'
        restarted=DesktopService(TaskManager());restarted.open(str(app.root))
        cold=documents(restarted,restarted.generation)
        assert cold['total']==71 and all(row['state']=='interrupted' for row in cold['rows'])
        assert not restarted.tasks.active
    finally:
        release.set();tasks.cancel_and_wait(5)


def test_invalid_manifest_ownership_and_stale_revision_are_rejected(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);source=tmp_path/'file.txt';source.write_text('body')
    preview=plan(app,tasks,[source]);id=preview['units'][0]['id'];assignments=[{'id':id,'title':'Doc'}]
    report=app.import_review(preview['id'],app.generation,assignments,'text')
    with pytest.raises(ValueError,match='改变'):app.import_submit(preview['id'],app.generation,report['revision'],[{'id':id,'title':'Different'}],'text',None,uuid.uuid4().hex)
    with pytest.raises(ValueError,match='归属'):app.import_review(preview['id'],app.generation,[{'id':id,'title':'A'},{'id':'split','source_id':id,'title':'B'}],'text')
    assert app.history(app.generation)['total']==0


def test_shutdown_preserves_unstarted_jobs_and_explicit_resume_loads_manifest(tmp_path,monkeypatch):
    from gui.electron_sidecar import SidecarProtocol
    app,tasks=setup(tmp_path,monkeypatch);sources=[]
    for index in range(3):
        source=tmp_path/f'pending-{index}.txt';source.write_text(f'Pending body {index}',encoding='utf-8');sources.append(source)
    preview=plan(app,tasks,sources)
    gate=threading.Event()
    real_import=app._import
    def wait_import(root,units,engine,context,cancel,profile,accepted_job_id=None):
        while not gate.wait(.005):
            if not context.checkpoint():
                from src.jobs import finish_job
                finish_job(root,accepted_job_id,'cancelled');return {'cancelled':True}
        return real_import(root,units,engine,context,cancel,profile,accepted_job_id)
    monkeypatch.setattr(app,'_import',wait_import)
    receipt=submit(app,preview,[{'id':row['id'],'title':row['title']} for row in preview['units']])
    protocol=SidecarProtocol(tasks);protocol.desktop=app
    result=protocol.handle({'v':1,'id':uuid.uuid4().hex,'method':'host.shutdown','params':{}})
    assert result['ok'] and result['result']['stopped']
    restarted=DesktopService(TaskManager());restarted.open(str(app.root))
    assert documents(restarted,restarted.generation)['total']==3 and not restarted.tasks.active
    cold=documents(restarted,restarted.generation)['rows'][0]
    pending=restarted.pending_imports(restarted.generation)
    assert pending['total']==3 and all(row['retryable'] for row in pending['rows'])
    resumed=task_control(restarted,'resume',cold['task_id']);finish(restarted.tasks)
    assert restarted.tasks.get(resumed['task_id']).state=='done'
    assert restarted.snapshot()['counts']['documents']==1
    assert documents(restarted,restarted.generation)['total']==2


def test_catalogue_batch_supplement_is_independent_and_keeps_import_defaults(tmp_path,monkeypatch):
    from gui.business_actions import submit_process
    from src.model_access import services,business
    from test_cloud_protocols import server
    app,tasks=setup(tmp_path,monkeypatch);sources=[]
    for index in range(2):
        source=tmp_path/f'supplement-{index}.txt';source.write_text(f'正文 {index}',encoding='utf-8');sources.append(source)
    preview=plan(app,tasks,sources);submit(app,preview,[{'id':row['id'],'title':row['title']} for row in preview['units']]);finish(tasks)
    with server() as state:
        model=services.save_service({'id':'supplement-embedding','name':'model','type':'embedding','provider':'openai-compatible',
            'model':'embedding','base_url':state['url'],'capabilities':{'dimensions':[3]}})
        services.record_test_result(model['id'],{'success':True,'actual_dim':3})
        config=business.default_ingestion_config();config['parser']['enabled']=False
        config['embedding'].update(enabled=True,model_id=model['id'],dimension=3)
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            ids=[row[0] for row in conn.execute('SELECT id FROM documents')];before=business.load_library_defaults(conn)['config']
        receipt=submit_process(app,app.generation,ids,'embed',{'ingestion':config,'remote_confirmed':True},uuid.uuid4().hex)
        finish(tasks)
        assert receipt['accepted_count']==2 and len({row['task_id'] for row in receipt['tasks']})==2
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            jobs=conn.execute("SELECT params FROM jobs WHERE kind='embed'").fetchall()
            assert len(jobs)==2 and all(len(json.loads(row[0])['doc_ids'])==1 for row in jobs)
            assert business.load_library_defaults(conn)['config']==before


def _vector_options(base_url):
    from src.model_access import business,services
    service=services.save_service({'id':'history-vector','name':'model','type':'embedding',
        'provider':'openai-compatible','model':'embedding','base_url':base_url,'capabilities':{'dimensions':[3]}})
    services.record_test_result(service['id'],{'success':True,'actual_dim':3})
    config=business.default_ingestion_config()
    config['parser']['enabled']=False
    config['embedding'].update(enabled=True,model_id=service['id'],dimension=3)
    return {'ingestion':config,'service_revisions':{service['id']:services.get_service(service['id'])['revision']},
            'remote_confirmed':True}


def test_vector_notes_on_import_and_retry_preserve_each_attempt(tmp_path,monkeypatch):
    from test_cloud_protocols import server
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    app,tasks=setup(tmp_path,monkeypatch)
    text=tmp_path/'source.txt'
    text.write_text('synthetic text',encoding='utf-8')
    preview=plan(app,tasks,[text])
    with server() as state:
        bad=_vector_options(state['url']+'/bad')
        receipt=submit(app,preview,[{'id':preview['units'][0]['id'],'title':'Example'}],'profile',bad)
        first=receipt['tasks'][0]['job_id']
        finish(tasks)
        row=documents(app,app.generation)['rows'][0]
        assert row['state']=='partial' and '向量化失败 1 块' in row['error'] and 'HTTP 404' in row['error']
        assert 'HTTP 404' in app.pending_imports(app.generation)['rows'][0]['last_error']
        current=_vector_options(state['url']+'/v1')
        retry=app.retry_import(app.generation,first,{'mode':'snapshot','remote_confirmed':True})
        finish(tasks)
        repaired=app.retry_import(app.generation,retry['job_id'],dict(current,mode='current'))
        finish(tasks)
        assert [path for _,path,_ in state['calls']]==['/bad/embeddings','/bad/embeddings','/v1/embeddings']
    restarted=DesktopService(TaskManager())
    restarted.open(str(app.root))
    notes={job['id']:job['note'] for job in restarted.history(restarted.generation)['rows']}
    for job in (first,retry['job_id']):
        detail=restarted.detail(restarted.generation,job)['job']
        assert detail['status']=='partial' and detail['note']==notes[job]
        assert '向量化失败 1 块' in notes[job] and 'HTTP 404' in notes[job]
        assert '新增向量 0 块' in notes[job] and '向量失败 无' not in notes[job]
    assert '新增向量 1 块' in notes[repaired['job_id']] and '404' not in notes[repaired['job_id']]
    assert not documents(restarted,restarted.generation)['rows']


@pytest.mark.parametrize('legacy',['文件失败 0；页面失败 0；向量失败 无',None])
def test_old_vector_failure_uses_its_own_file_progress_without_rewriting_history(tmp_path,monkeypatch,legacy):
    from test_cloud_protocols import server
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    app,tasks=setup(tmp_path,monkeypatch)
    source=tmp_path/'source.txt'
    source.write_text('legacy vector failure',encoding='utf-8')
    preview=plan(app,tasks,[source])
    with server() as state:
        receipt=submit(app,preview,[{'id':preview['units'][0]['id'],'title':'Legacy'}],
                       'profile',_vector_options(state['url']+'/bad'))
        finish(tasks)
    job=receipt['tasks'][0]['job_id']
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        conn.execute('UPDATE jobs SET note=? WHERE id=?',(legacy,job))
    restored=DesktopService(TaskManager())
    restored.open(str(app.root))
    assert '向量失败 无' not in (restored.history(restored.generation)['rows'][0]['note'] or '')
    assert 'HTTP 404' in restored.detail(restored.generation,job)['job']['note']
    assert 'HTTP 404' in documents(restored,restored.generation)['rows'][0]['error']
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT note FROM jobs WHERE id=?',(job,)).fetchone()[0]==legacy


def test_supplement_vector_notes_count_only_new_and_failed_chunks(tmp_path,monkeypatch):
    from gui.business_actions import submit_process
    from src.model_access.cloud_protocols import CloudEmbedding,ProtocolHTTPError
    app,tasks=setup(tmp_path,monkeypatch)
    paths=[tmp_path/'ok.txt',tmp_path/'broken.txt']
    for path in paths:path.write_text(path.stem,encoding='utf-8')
    preview=plan(app,tasks,paths)
    receipt=submit(app,preview,[{'id':unit['id'],'title':'Parts','group_id':'both'} for unit in preview['units']])
    finish(tasks)
    assert '未执行向量化' in app.detail(app.generation,receipt['tasks'][0]['job_id'])['job']['note']
    calls=[]
    def raw(self,texts,query=False):
        calls.extend(texts)
        if texts==['broken'] and calls.count('broken')==1:
            raise ProtocolHTTPError(404,phase='embedding')
        return [[1.,0.,0.] for _ in texts]
    monkeypatch.setattr(CloudEmbedding,'raw',raw)
    options=_vector_options('https://synthetic.invalid/v1')
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        document=conn.execute('SELECT id FROM documents').fetchone()[0]
    def supplement():
        result=submit_process(app,app.generation,[document],'embed',options,uuid.uuid4().hex)
        finish(tasks)
        return app.detail(app.generation,result['tasks'][0]['job_id'])['job']
    partial=supplement()
    assert partial['status']=='partial' and '新增向量 1 块' in partial['note']
    assert '向量化失败 1 块' in partial['note'] and 'HTTP 404' in partial['note']
    assert 'HTTP 404' in documents(app,app.generation)['rows'][0]['error']
    retry=app.retry_import(app.generation,partial['id'],{'mode':'snapshot','remote_confirmed':True})
    finish(tasks)
    repaired=app.detail(app.generation,retry['job_id'])['job']
    assert repaired['status']=='done' and '新增向量 1 块' in repaired['note'] and '404' not in repaired['note']
    assert '未请求向量服务' in supplement()['note']
    assert calls.count('ok')==1 and calls.count('broken')==2


def test_unready_ocr_pages_do_not_report_failed_vector_requests(tmp_path,monkeypatch):
    from test_cloud_protocols import pdf,server
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    app,tasks=setup(tmp_path,monkeypatch)
    preview=plan(app,tasks,[pdf(tmp_path/'pending.pdf',2)])
    with server() as state:
        receipt=submit(app,preview,[{'id':preview['units'][0]['id'],'title':'Pending'}],
                       'profile',_vector_options(state['url']+'/v1'))
        finish(tasks)
        assert not state['calls']
    job=app.detail(app.generation,receipt['tasks'][0]['job_id'])['job']
    assert job['status']=='partial'
    assert '2 页正文未就绪' in job['note'] and '未请求向量服务' in job['note']
    assert '向量化失败' not in job['note']


def test_vector_note_redacts_credentials_and_private_paths():
    from gui.recoverable_tasks import embedding_note
    reason='HTTP 403 Bearer synthetic-secret token=another-secret https://private.invalid/signed C:/personal/file'
    note=embedding_note({'embedded_chunks':0,'failed_chunks':2,'embedding_errors':[{'message':reason,'chunks':2}],
                         'unavailable_pages':1,'skipped_empty':1})
    assert 'HTTP 403' in note and '向量化失败 2 块' in note and '1 页正文未就绪' in note
    assert 'secret' not in note and 'private' not in note and 'personal' not in note


def test_old_batch_explicit_retry_splits_sibling_lineages(tmp_path,monkeypatch):
    from src.business_pipeline import accept_job
    from src.model_access.business import default_ingestion_config
    app,tasks=setup(tmp_path,monkeypatch);inputs=[]
    for index in range(2):
        source=tmp_path/f'old-{index}.txt';source.write_text(f'Legacy body {index}',encoding='utf-8');inputs.append(source)
    preview=plan(app,tasks,inputs);submit(app,preview,[{'id':unit['id'],'title':unit['title']} for unit in preview['units']]);finish(tasks)
    config=default_ingestion_config();config['parser']['enabled']=False
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        hashes=[row[0] for row in conn.execute('SELECT content_hash FROM files')]
        parent=accept_job(conn,'ingest',{'config':config,'services':{},'effective':{}},params={'source_hashes':hashes,'titles':['legacy A','legacy B']})
    release=threading.Event();original=app._import
    def held(root,units,engine,context,cancel,profile,accepted_job_id=None):
        while not release.wait(.005):
            if not context.checkpoint():
                from src.jobs import finish_job
                finish_job(root,accepted_job_id,'cancelled');return {'cancelled':True}
        return original(root,units,engine,context,cancel,profile,accepted_job_id)
    monkeypatch.setattr(app,'_import',held)
    try:
        retried=app.retry_import(app.generation,parent,{'mode':'snapshot','remote_confirmed':True})
        assert retried['split_task_count']==2
        children=retried['spawned_tasks'];assert len({row['task_id'] for row in children})==2
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            snapshots=[json.loads(conn.execute('SELECT params FROM jobs WHERE id=?',(row['job_id'],)).fetchone()[0]) for row in children]
            assert {value['task_progress']['lineage_id'] for value in snapshots}=={row['job_id'] for row in children}
            assert all(value['resume_of']==parent and len(value['source_hashes'])==1 for value in snapshots)
        tasks.cancel(children[0]['task_id'])
        assert tasks.get(children[1]['task_id']).state=='running'
        assert app.pending_imports(app.generation)['total']==0
    finally:
        release.set();finish(tasks)
    assert tasks.get(children[1]['task_id']).state=='done'
    assert app.snapshot()['counts']['documents']==2


def test_admission_failure_rolls_back_all_jobs_and_defaults(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);paths=[]
    for index in range(3):
        source=tmp_path/f'atomic-{index}.txt';source.write_text(f'Atomic {index}');paths.append(source)
    preview=plan(app,tasks,paths);assignments=[{'id':row['id'],'title':row['title']} for row in preview['units']]
    def fail(*args,**kwargs):raise OSError('synthetic database failure')
    monkeypatch.setattr('src.model_access.business.save_library_defaults',fail)
    token=uuid.uuid4().hex
    with pytest.raises(OSError,match='synthetic'):submit(app,preview,assignments,token=token)
    assert app.import_submission(app.generation,token) is None
    assert not tasks.active
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM library_ingestion_defaults').fetchone()[0]==0


def test_progressive_preflight_allows_completed_document_before_later_scan(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);first=tmp_path/'first.txt';second=tmp_path/'second.txt'
    first.write_text('First ready body');second.write_text('Later scanned body')
    waiting=threading.Event();release=threading.Event();original=app._source_files
    def delayed(path,root):
        if path==second:
            waiting.set();assert release.wait(5)
        return original(path,root)
    monkeypatch.setattr(app,'_source_files',delayed)
    snapshots=[];tasks.subscribe(lambda snapshot:snapshots.append(snapshot))
    try:
        app.plan_start([{'path':str(path),'kind':'file'} for path in [first,second]],app.generation)
        assert waiting.wait(3)
        partial=next(row.result['plan'] for row in snapshots if row.result and row.result.get('plan'))
        assert partial['checking'] and partial['total_units']==1
        receipt=submit(app,partial,[{'id':partial['units'][0]['id'],'title':'First ready'}])
        deadline=time.monotonic()+3
        while app.snapshot()['counts']['documents']<1 and time.monotonic()<deadline:time.sleep(.01)
        assert app.snapshot()['counts']['documents']==1 and receipt['accepted_count']==1
    finally:release.set();finish(tasks)
    completed=app.plan_page(partial['id'],app.generation)
    assert completed['total_units']==2 and not completed['checking']


def test_registered_scope_retry_preserves_document_title_and_logical_identity(tmp_path,monkeypatch):
    from test_cloud_protocols import pdf
    from src.model_access import business,services
    app,tasks=setup(tmp_path,monkeypatch);source=pdf(tmp_path/'scope-title.pdf',1)
    model=services.save_service({'id':'title-parser','name':'parser','type':'ocr','provider':'paddleocr',
        'model':'PP-StructureV3','base_url':'https://synthetic.invalid'})
    config=business.default_ingestion_config();config['parser']['model_id']=model['id']
    def partial(*args,**kwargs):return {'processed':0,'failed_pages':1,'cancelled':False}
    monkeypatch.setattr('src.business_pipeline.process_registered_files',partial)
    preview=plan(app,tasks,[source])
    receipt=submit(app,preview,[{'id':preview['units'][0]['id'],'title':'SourceD'}],engine='profile',
        processing={'ingestion':config,'remote_confirmed':True})
    finish(tasks);first=tasks.get(receipt['tasks'][0]['task_id'])
    assert first.state=='partial'
    retry=app.retry_import(app.generation,first.job_id,{'mode':'snapshot','remote_confirmed':True})
    finish(tasks);retried=tasks.get(retry['task_id'])
    assert retried.state=='partial' and retried.title=='SourceD'
    assert retried.logical_task_id==first.logical_task_id==first.task_id
    row=documents(app,app.generation)['rows'][0]
    assert row['job_id']==retried.job_id and row['title']=='SourceD' and row['logical_task_id']==first.logical_task_id
    # Persisted document identity wins over transient worker/status labels.
    tasks._set_for(retried.task_id,title='临时通用恢复标题')
    assert documents(app,app.generation,query='SourceD')['rows'][0]['title']=='SourceD'
    restarted=DesktopService(TaskManager());restarted.open(str(app.root))
    assert documents(restarted,restarted.generation)['rows'][0]['title']=='SourceD'
