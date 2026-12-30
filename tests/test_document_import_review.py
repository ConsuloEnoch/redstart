"""Independent regression cases for document admission and cold controls."""
from contextlib import closing
import threading
import uuid
import pytest

from gui.document_imports import task_control
from gui.tasks import TaskManager
from src.db import LIB_DB_NAME,connect
from src.model_access import services,business
from test_cloud_protocols import pdf,server
from test_desktop_service import finish,plan
from test_document_imports import setup,submit


def test_ocr_body_source_keeps_text_attachment_without_suppressing_visual_pages(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);folder=tmp_path/'mixed';folder.mkdir()
    pdf(folder/'scans.pdf',2);(folder/'reference.txt').write_text('Attachment text should not become body',encoding='utf-8')
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token')
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    with server() as state:
        model=services.save_service({'id':'review-parser','name':'Synthetic parser','type':'ocr','provider':'paddleocr',
            'protocol':'paddleocr-api','model':'PP-StructureV3','base_url':state['url'],'key_env':'NATIVE_TOKEN'})
        config=business.default_ingestion_config();config['parser']['model_id']=model['id']
        preview=plan(app,tasks,[folder]);unit=preview['units'][0]
        receipt=submit(app,preview,[{'id':unit['id'],'title':'Mixed OCR','body_source':'ocr'}],'profile',
                       {'ingestion':config,'remote_confirmed':True})
        finish(tasks)
        assert receipt['accepted_count']==1
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            pages=conn.execute('SELECT f.file_ext,p.ocr_text,p.ocr_status FROM pages p JOIN files f ON f.id=p.source_file_id ORDER BY p.page_no').fetchall()
            assert len(pages)==2
            assert [(row['file_ext'],row['ocr_text'],row['ocr_status']) for row in pages]==[
                ('.pdf','Physical 1','done'),('.pdf','Physical 2','done')]
            assert conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]==2
        assert len(state['jobs'])==1


def test_unstarted_document_pause_is_immediately_confirmed_at_existing_safe_boundary(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);tasks.set_concurrency({'mode':'manual','limit':1})
    sources=[]
    for number in range(2):
        source=tmp_path/f'source-{number}.txt';source.write_text(f'unique {number}');sources.append(source)
    preview=plan(app,tasks,sources);entered=threading.Event();release=threading.Event()
    def held_import(root,units,engine,context,cancel,profile,accepted_job_id=None):
        entered.set()
        while not release.wait(.01):
            if not context.checkpoint():return {'cancelled':True}
        from src.jobs import finish_job
        finish_job(root,accepted_job_id,'done');return {'job_id':accepted_job_id}
    monkeypatch.setattr(app,'_import',held_import)
    try:
        receipt=submit(app,preview,[{'id':unit['id'],'title':unit['title']} for unit in preview['units']])
        assert entered.wait(2)
        queued=next(row for row in receipt['tasks'] if tasks.get(row['task_id']).state=='pending')
        paused=task_control(app,'pause',queued['task_id'])
        assert paused['state']=='paused'
        assert tasks.get(queued['task_id']).state=='paused'
    finally:release.set();tasks.cancel_and_wait(5)


def test_existing_files_from_different_documents_do_not_fake_a_complete_duplicate_document(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);sources=[]
    for number in range(2):
        source=tmp_path/f'doc-{number}.txt';source.write_text(f'document {number}');sources.append(source)
    preview=plan(app,tasks,sources)
    submit(app,preview,[{'id':unit['id'],'title':f'Doc {index}'} for index,unit in enumerate(preview['units'])]);finish(tasks)
    combined=plan(app,tasks,sources)
    assignments=[{'id':unit['id'],'title':'Combined new document','group_id':'joined'} for unit in combined['units']]
    report=app.import_review(combined['id'],app.generation,assignments,'text')
    assert all(unit['status']=='blocked' for unit in report['units'])
    assert all('document_id' not in unit for unit in report['units'])


def test_pending_content_collision_never_sends_another_documents_body_to_new_task(tmp_path,monkeypatch):
    from src import business_pipeline
    app,tasks=setup(tmp_path,monkeypatch);tasks.set_concurrency({'mode':'manual','limit':1})
    shared=tmp_path/'shared.txt';shared.write_text('shared pending content')
    unique=tmp_path/'unique.txt';unique.write_text('second document only')
    first=plan(app,tasks,[shared]);second=plan(app,tasks,[shared,unique])
    release=threading.Event();entered=threading.Event();calls={};real_import=app._import
    real_process=business_pipeline.process_registered_files
    def held_import(*args,**kwargs):
        entered.set();assert release.wait(5)
        return real_import(*args,**kwargs)
    def inspected_process(root,engine,*,file_ids,progress=None,should_cancel=None,job_id=None):
        with closing(connect(root/LIB_DB_NAME)) as conn:
            owners={conn.execute('SELECT document_id FROM files WHERE id=?',(id,)).fetchone()[0] for id in file_ids}
        calls[job_id]=owners
        return real_process(root,engine,file_ids=file_ids,progress=progress,should_cancel=should_cancel,job_id=job_id)
    monkeypatch.setattr(app,'_import',held_import)
    monkeypatch.setattr(business_pipeline,'process_registered_files',inspected_process)
    try:
        submit(app,first,[{'id':first['units'][0]['id'],'title':'First owner'}]);assert entered.wait(2)
        receipt=submit(app,second,[{'id':unit['id'],'title':'Second owner','group_id':'joined'} for unit in second['units']])
        release.set();finish(tasks)
        if receipt['accepted_count']:
            assert len(calls[receipt['tasks'][0]['job_id']])<=1
    finally:release.set();tasks.cancel_and_wait(5)


def test_retry_after_pending_collision_never_embeds_first_documents_body(tmp_path,monkeypatch):
    from src.model_access.cloud_protocols import CloudEmbedding,ProtocolHTTPError
    app,tasks=setup(tmp_path,monkeypatch);tasks.set_concurrency({'mode':'manual','limit':1})
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token');monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    shared=tmp_path/'shared-retry.txt';shared.write_text('Shared first document body')
    unique=tmp_path/'unique-retry.txt';unique.write_text('Unique second document body')
    first=plan(app,tasks,[shared]);second=plan(app,tasks,[shared,unique])
    release=threading.Event();entered=threading.Event();real_import=app._import;fail=True;sent=[]
    raw=CloudEmbedding.raw
    def controlled_raw(self,texts,query=False):
        nonlocal fail
        if fail:raise ProtocolHTTPError(network='ConnectionError',phase='embedding')
        sent.extend(texts)
        return raw(self,texts,query=query)
    def held_import(*args,**kwargs):
        entered.set();assert release.wait(5)
        return real_import(*args,**kwargs)
    monkeypatch.setattr(app,'_import',held_import);monkeypatch.setattr(CloudEmbedding,'raw',controlled_raw)
    try:
        with server() as state:
            model=services.save_service({'id':'review-embedding','name':'Synthetic embedding','type':'embedding',
                'provider':'custom','protocol':'openai-compatible','model':'fixture','base_url':state['url']+'/v1',
                'key_env':'NATIVE_TOKEN','capabilities':{'dimensions':[3]}})
            config=business.default_ingestion_config();config['parser']['enabled']=False
            config['embedding'].update(enabled=True,model_id=model['id'],dimension=3)
            submit(app,first,[{'id':first['units'][0]['id'],'title':'First owner'}]);assert entered.wait(2)
            receipt=submit(app,second,[{'id':unit['id'],'title':'Second owner','group_id':'joined'} for unit in second['units']],
                'profile',{'ingestion':config,'remote_confirmed':True})
            release.set();finish(tasks)
            if not receipt['accepted_count']:return
            task=tasks.get(receipt['tasks'][0]['task_id'])
            if task.state=='failed':return  # Explicitly refusing the collision is safe.
            assert task.state=='partial'
            fail=False
            app.retry_import(app.generation,task.job_id,{'mode':'snapshot','remote_confirmed':True});finish(tasks)
            assert not any('Shared first document body' in text for text in sent)
    finally:release.set();tasks.cancel_and_wait(5)


def test_attachment_role_update_cannot_modify_other_document_after_cli_content_race(tmp_path,monkeypatch):
    from src.ingest import Unit,ingest
    from gui.desktop_service import StoreOnlyEngine
    app,tasks=setup(tmp_path,monkeypatch);folder=tmp_path/'incoming';folder.mkdir()
    visual=pdf(folder/'scans.pdf',2);(folder/'body.txt').write_text('Chosen text body')
    preview=plan(app,tasks,[folder]);release=threading.Event();entered=threading.Event();real_import=app._import
    def held_import(*args,**kwargs):
        entered.set();assert release.wait(5)
        return real_import(*args,**kwargs)
    monkeypatch.setattr(app,'_import',held_import)
    try:
        submit(app,preview,[{'id':preview['units'][0]['id'],'title':'Incoming text document','body_source':'text'}])
        assert entered.wait(2)
        cli_source=app.root/'consume'/'cli.pdf';cli_source.write_bytes(visual.read_bytes())
        ingest(app.root,StoreOnlyEngine(),units=[Unit('CLI original owner',[cli_source],new_document=True)],
               register_only=True,resume_doc_ids=[])
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            original=conn.execute("SELECT f.id,f.role FROM files f JOIN documents d ON d.id=f.document_id WHERE d.title='CLI original owner'").fetchone()
            before=original['role'];id=original['id']
        release.set();finish(tasks)
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            assert conn.execute('SELECT role FROM files WHERE id=?',(id,)).fetchone()[0]==before
    finally:release.set();tasks.cancel_and_wait(5)


def test_paused_cold_task_resumes_only_once_when_dispatch_window_refills():
    tasks=TaskManager(cloud_limit=2);release=threading.Event();victim_release=threading.Event()
    first_victim=threading.Event();duplicate=threading.Event();guard=threading.Lock();calls=[]
    ids=[uuid.uuid4().hex for _ in range(72)];victim=ids[-1]
    def run(context,cancel):
        if context.id==victim:
            with guard:
                calls.append(context.id)
                if len(calls)>1:duplicate.set()
            first_victim.set()
            while not victim_release.wait(.005):
                if not context.checkpoint():return {'cancelled':True}
        else:
            while not release.wait(.005):
                if not context.checkpoint():return {'cancelled':True}
        return {}
    specs=[{'task_id':id,'job_id':number+1,'generation':'synthetic-generation','title':f'Doc {number}',
            'runner':run,'describe':lambda:[],'on_cancel_pending':lambda id:None}
           for number,id in enumerate(ids)]
    try:
        tasks.start_durable_batch(specs)
        assert any(id==victim for id,_ in tasks._durable_waiting)
        tasks.pause(victim);tasks.resume_task(victim)
        release.set();assert first_victim.wait(5)
        assert not duplicate.wait(.5)
        assert len(calls)==1
    finally:release.set();victim_release.set();tasks.cancel_and_wait(5)


def test_readonly_preflight_remains_available_with_more_than_64_durable_jobs():
    tasks=TaskManager(cloud_limit=1);release=threading.Event();checked=threading.Event()
    def held(context,cancel):
        while not release.wait(.005):
            if not context.checkpoint():return {'cancelled':True}
        return {}
    specs=[{'task_id':uuid.uuid4().hex,'job_id':number+1,'generation':'synthetic','title':f'Doc {number}',
            'runner':held,'describe':lambda:[],'on_cancel_pending':lambda id:None} for number in range(65)]
    try:
        tasks.start_durable_batch(specs)
        state=tasks.start_operation('preflight',lambda context,cancel:checked.set() or {},lane='read',queue=True)
        assert checked.wait(2)
        assert state.task_id is not None
    finally:release.set();tasks.cancel_and_wait(5)


def test_supplement_ocr_range_does_not_validate_unrelated_text_attachment_pages(tmp_path,monkeypatch):
    from gui.business_actions import submit_process
    app,tasks=setup(tmp_path,monkeypatch);folder=tmp_path/'supplement-mixed';folder.mkdir()
    pdf(folder/'body.pdf',2);(folder/'attachment.txt').write_text('One attachment page')
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token');monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    with server() as state:
        model=services.save_service({'id':'review-supplement-parser','name':'Synthetic parser','type':'ocr','provider':'paddleocr',
            'protocol':'paddleocr-api','model':'PP-StructureV3','base_url':state['url'],'key_env':'NATIVE_TOKEN'})
        config=business.default_ingestion_config();config['parser']['model_id']=model['id']
        config['parser']['page_range']='1'  # Leave page two eligible for supplement.
        preview=plan(app,tasks,[folder]);unit=preview['units'][0]
        submit(app,preview,[{'id':unit['id'],'title':'Supplement with attachment','body_source':'ocr'}],'profile',
            {'ingestion':config,'remote_confirmed':True});finish(tasks)
        with closing(connect(app.root/LIB_DB_NAME)) as conn:did=conn.execute('SELECT id FROM documents').fetchone()[0]
        config['parser']['page_range']='2'
        receipt=submit_process(app,app.generation,[did],'ocr',{'ingestion':config,'remote_confirmed':True},uuid.uuid4().hex)
        finish(tasks)
        assert receipt['accepted_count']==1,receipt['rejected']


@pytest.mark.parametrize('kind',['ocr','embed'])
def test_supplement_retry_keeps_action_scope_when_import_defaults_enable_both_models(tmp_path,monkeypatch,kind):
    from gui import business_actions
    from src import business_pipeline
    app,tasks=setup(tmp_path,monkeypatch);source=tmp_path/'supplement-retry.txt';source.write_text('Body for scoped supplement retry')
    if kind=='ocr':
        source=pdf(tmp_path/'supplement-retry.pdf',1)
    preview=plan(app,tasks,[source]);submit(app,preview,[{'id':preview['units'][0]['id'],'title':'Scoped supplement'}],
        'store' if kind=='ocr' else 'text');finish(tasks)
    parser=services.save_service({'id':'scoped-parser','name':'Synthetic parser','type':'ocr','provider':'paddleocr',
        'protocol':'paddleocr-api','model':'PP-StructureV3','base_url':'http://127.0.0.1:9999'})
    embedding=services.save_service({'id':'scoped-embedding','name':'Synthetic embedding','type':'embedding','provider':'qwen',
        'protocol':'dashscope','model':'text-embedding-v4','base_url':'http://127.0.0.1:9999/api/v1','region':'cn-beijing'})
    config=business.default_ingestion_config();config['parser']['model_id']=parser['id']
    config['embedding'].update(enabled=True,model_id=embedding['id'],dimension=1024)
    calls={'ocr':0,'embed':0}
    def ocr(*args,**kwargs):
        calls['ocr']+=1
        return {'processed':0,'failed_pages':int(kind=='ocr' and calls['ocr']==1),'cancelled':False}
    def embed(*args,**kwargs):
        calls['embed']+=1
        return {'embedded':0,'failed_stages':int(kind=='embed' and calls['embed']==1),'cancelled':False}
    monkeypatch.setattr(business_actions,'process_registered_files',ocr)
    monkeypatch.setattr(business_actions,'embed_business',embed)
    monkeypatch.setattr(business_pipeline,'process_registered_files',ocr)
    monkeypatch.setattr(business_pipeline,'embed_business',embed)
    with closing(connect(app.root/LIB_DB_NAME)) as conn:did=conn.execute('SELECT id FROM documents').fetchone()[0]
    receipt=business_actions.submit_process(app,app.generation,[did],kind,{'ingestion':config,'remote_confirmed':True},uuid.uuid4().hex)
    finish(tasks);task=tasks.get(receipt['tasks'][0]['task_id'])
    assert task.state=='partial'
    retried=app.retry_import(app.generation,task.job_id,{'mode':'snapshot','remote_confirmed':True});finish(tasks)
    assert tasks.get(retried['task_id']).state=='done'
    assert calls==({'ocr':2,'embed':0} if kind=='ocr' else {'ocr':0,'embed':2})
