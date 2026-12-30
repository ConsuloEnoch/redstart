"""Saved service -> accepted job -> native cloud protocols -> chunk index."""
import copy
import json
import time
import threading

import pytest

from src.db import LIB_DB_NAME,connect
from src.model_access import services,business
from src.chunk_index import coverage
from gui.desktop_service import DesktopError
from gui.tasks import TaskBusyError
from test_desktop_service import service as desktop_service,plan,finish
from test_cloud_protocols import server as native_server,pdf


@pytest.fixture
def environment(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token')
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost,::1')
    return tmp_path


def saved_models(state):
    parser=services.save_service({'id':'saved-parser','name':'独立解析服务','type':'ocr','provider':'paddleocr',
        'model':'PP-StructureV3','base_url':state['url'],'key_env':'NATIVE_TOKEN'})
    embedding=services.save_service({'id':'saved-embedding','name':'独立向量服务','type':'embedding','provider':'qwen',
        'model':'qwen3.7-text-embedding','base_url':state['url']+'/api/v1','key_env':'NATIVE_TOKEN'})
    config=business.default_ingestion_config()
    config['parser']['model_id']=parser['id']
    config['embedding'].update(enabled=True,model_id=embedding['id'])
    return parser,embedding,config


def options(config,*models,consent=True):
    return {'ingestion':copy.deepcopy(config),'service_revisions':{model['id']:model['revision'] for model in models},'remote_confirmed':consent}


def test_native_full_pipeline_100_pages_and_independent_models(environment):
    desktop,tasks=desktop_service(environment)
    source=pdf(environment/'100-pages.pdf',100)
    with native_server() as state:
        parser,embedding,config=saved_models(state)
        before=source.read_bytes();preview=plan(desktop,tasks,[source])
        descriptor=[{'id':preview['units'][0]['id'],'title':'原生协议完整流程'}]
        with pytest.raises(DesktopError,match='授权'):
            desktop.import_start(preview['id'],desktop.generation,descriptor,'profile',options(config,parser,embedding,consent=False))
        with connect(desktop.root/LIB_DB_NAME) as conn:
            assert conn.execute('SELECT COUNT(*) FROM library_ingestion_defaults').fetchone()[0]==0
        desktop.import_start(preview['id'],desktop.generation,descriptor,'profile',options(config,parser,embedding))
        result=finish(tasks)
        assert result.state=='done',result.error
        assert len(state['jobs'])==5
        assert [len(job['values']) for job in state['jobs'].values()]==[20]*5
        assert state['embedding']['parameters']=={'text_type':'document','dimension':1024,'output_type':'dense'}
        with connect(desktop.root/LIB_DB_NAME) as conn:
            defaults=business.load_library_defaults(conn)
            assert defaults['config']['parser']['model_id']==parser['id']
            assert defaults['config']['embedding']['model_id']==embedding['id']
            assert conn.execute("SELECT COUNT(*) FROM pages WHERE ocr_status='done'").fetchone()[0]==100
            assert conn.execute("SELECT COUNT(*) FROM parse_requests WHERE state='done'").fetchone()[0]==5
            assert coverage(conn,defaults['index_space_id'])['vectorized_pages']==100
            assert conn.execute('SELECT MAX(n) FROM (SELECT COUNT(*) n FROM chunk_spans GROUP BY chunk_id)').fetchone()[0]>20
            assert conn.execute('SELECT COUNT(*) FROM page_vectors').fetchone()[0]==0
        assert source.read_bytes()==before
        visible=desktop.history(desktop.generation)
        assert visible['rows'][0]['params'] is None
        assert 'key_ref' not in json.dumps(visible) and 'synthetic-native-token' not in json.dumps(visible)


def test_selected_pages_bound_native_uploads_and_embedding(environment):
    desktop,tasks=desktop_service(environment)
    source=pdf(environment/'selected.pdf',5)
    with native_server() as state:
        parser,embedding,config=saved_models(state)
        config['parser']['page_range']='2,4-5'
        preview=plan(desktop,tasks,[source])
        desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'只处理指定页'}],
            'profile',options(config,parser,embedding))
        result=finish(tasks);assert result.state=='done',result.error
        assert sorted(job['values'] for job in state['jobs'].values())==[['Physical 2'],['Physical 4','Physical 5']]
        with connect(desktop.root/LIB_DB_NAME) as conn:
            assert [tuple(row) for row in conn.execute('SELECT page_no,ocr_status FROM pages ORDER BY page_no')]==[(1,'pending'),(2,'done'),(3,'pending'),(4,'done'),(5,'done')]
            chunks=[row[0] for row in conn.execute('SELECT text FROM text_chunks')]
            assert all('Physical 1' not in text and 'Physical 3' not in text for text in chunks)
            assert any('Physical 4' in text and 'Physical 5' in text for text in chunks)


def test_bad_range_and_rejected_acceptance_do_not_change_defaults(environment):
    desktop,tasks=desktop_service(environment)
    source=pdf(environment/'bounds.pdf',2)
    with native_server() as state:
        parser,embedding,config=saved_models(state)
        preview=plan(desktop,tasks,[source]);config['parser']['page_range']='999'
        with pytest.raises(ValueError,match='页'):
            desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'无效范围'}],
                'profile',options(config,parser,embedding))
        config['parser']['page_range']=None
        # The model resolution fails before any queue admission callback.
        config['embedding']['dimension']=999
        with pytest.raises(ValueError,match='维度'):
            desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'无效维度'}],
                'profile',options(config,parser,embedding))
        config['embedding']['dimension']=1024
        gate=threading.Event()
        try:
            for _ in range(64):tasks.start_operation('probe',lambda context,cancel:gate.wait(5) and {},queue=True)
            with pytest.raises(TaskBusyError,match='排队'):
                desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'队列已满'}],
                    'profile',options(config,parser,embedding))
        finally:gate.set();tasks.cancel_and_wait()
        with connect(desktop.root/LIB_DB_NAME) as conn:
            assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]==0
            assert conn.execute('SELECT COUNT(*) FROM library_ingestion_defaults').fetchone()[0]==0
        assert not state['calls']


def test_resume_uses_frozen_service_and_does_not_reselect_defaults(environment):
    desktop,tasks=desktop_service(environment)
    source=pdf(environment/'resume.pdf',2)
    with native_server() as state:
        parser,embedding,config=saved_models(state)
        config['embedding']['enabled']=False
        preview=plan(desktop,tasks,[source]);state['pending']=True
        started=desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'原快照续传'}],
            'profile',options(config,parser))
        deadline=time.monotonic()+10
        while not any(method=='GET' and '/ocr/jobs/' in path for method,path,_ in state['calls']) and time.monotonic()<deadline:time.sleep(.01)
        tasks.cancel(started['task_id']);first=finish(tasks)
        assert first.state=='cancelled',first.error
        job_id=first.job_id
        with connect(desktop.root/LIB_DB_NAME) as conn:before=business.load_library_defaults(conn)
        private=services.get_service(parser['id']);private['base_url']='https://changed.invalid'
        services.save_service(private,expected_revision=services.public_service(services.get_service(parser['id']))['file_revision'])
        state['pending']=False
        assert desktop.history(desktop.generation)['rows'][0]['resumable']
        desktop.resume(desktop.generation,'profile',{'resume_job_id':job_id,'remote_confirmed':True})
        resumed=finish(tasks);assert resumed.state=='done',resumed.error
        assert len(state['jobs'])==1
        with connect(desktop.root/LIB_DB_NAME) as conn:
            after=business.load_library_defaults(conn)
            assert before['accepted_job_id']==after['accepted_job_id']
            assert conn.execute("SELECT COUNT(*) FROM pages WHERE ocr_status='done'").fetchone()[0]==2


def test_two_disabled_roles_allow_text_with_null_dimension(environment):
    desktop,tasks=desktop_service(environment)
    source=environment/'text.txt';source.write_text('不需要模型的正文',encoding='utf-8')
    config=business.default_ingestion_config();config['parser']['enabled']=False
    config['embedding']['dimension']=None
    preview=plan(desktop,tasks,[source])
    desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'直接入库'}],
        'store',options(config))
    result=finish(tasks);assert result.state=='done',result.error
    with connect(desktop.root/LIB_DB_NAME) as conn:
        assert conn.execute('SELECT ocr_text FROM pages').fetchone()[0]=='不需要模型的正文'
        assert business.load_library_defaults(conn)['config']['embedding']['dimension'] is None


def test_cancelled_queued_import_and_resume_finish_history_without_changing_last_choice(environment):
    import shutil
    from gui.desktop_service import DesktopService
    from gui.tasks import TaskManager
    desktop,tasks=desktop_service(environment)
    source=pdf(environment/'queued.pdf',2);original=source.read_bytes()
    with native_server() as state:
        parser,embedding,config=saved_models(state);config['embedding']['enabled']=False
        preview=plan(desktop,tasks,[source]);unit=preview['units'][0]
        gate=threading.Event();entered=threading.Event()
        tasks.start_operation('probe',lambda c,e:(entered.set(),gate.wait(10),{})[-1],queue=True)
        assert entered.wait(2)
        try:
            config['parser']['page_range']='1'
            first=desktop.import_start(preview['id'],desktop.generation,[{'id':unit['id'],'title':'较早受理'}],'profile',options(config,parser))
            config['parser']['page_range']='2'
            latest=desktop.import_start(preview['id'],desktop.generation,[{'id':unit['id'],'title':'最后受理'}],'profile',options(config,parser))
            assert first['state']==latest['state']=='pending'
            tasks.cancel(first['task_id'])
            tasks.cancel(latest['task_id'],latest['files'][0]['id'])
            with connect(desktop.root/LIB_DB_NAME) as conn:
                rows=conn.execute('SELECT id,status,params,finished_at FROM jobs ORDER BY id').fetchall()
                assert [row['status'] for row in rows]==['cancelled','cancelled']
                assert all(row['finished_at'] for row in rows)
                assert json.loads(rows[1]['params'])['model_business']['config']['parser']['page_range']=='2'
                defaults=business.load_library_defaults(conn)
                assert defaults['accepted_job_id']==latest['job_id']
                assert defaults['config']['parser']['page_range']=='2'
                assert conn.execute('SELECT COUNT(*) FROM documents').fetchone()[0]==0
                assert conn.execute('SELECT COUNT(*) FROM parse_requests').fetchone()[0]==0
            assert not state['calls']
        finally:gate.set();finish(tasks)
        # A fresh desktop session sees terminal history and the durable snapshot.
        restarted=DesktopService(TaskManager());restarted.open(str(desktop.root));tasks=restarted.tasks
        history=restarted.history(restarted.generation)['rows']
        assert all(row['status']=='cancelled' and row['resumable'] and not row['interrupted'] for row in history)
        # Queued imports have not copied external files. Explicitly restage the
        # synthetic original before requesting its frozen-snapshot continuation.
        shutil.copyfile(source,restarted.root/'consume'/'queued.pdf')
        gate=threading.Event();entered=threading.Event()
        tasks.start_operation('probe',lambda c,e:(entered.set(),gate.wait(10),{})[-1],queue=True)
        assert entered.wait(2)
        try:
            resumed=restarted.resume(restarted.generation,'profile',{'resume_job_id':latest['job_id'],'remote_confirmed':True})
            assert resumed['state']=='pending'
            tasks.cancel(resumed['task_id'])
            with connect(restarted.root/LIB_DB_NAME) as conn:
                row=conn.execute('SELECT status,params FROM jobs WHERE id=?',(resumed['job_id'],)).fetchone()
                assert row['status']=='cancelled' and json.loads(row['params'])['resume_of']==latest['job_id']
                assert business.load_library_defaults(conn)==defaults
            assert not state['calls']
        finally:gate.set();finish(tasks)
        restarted.resume(restarted.generation,'profile',{'resume_job_id':latest['job_id'],'remote_confirmed':True})
        result=finish(tasks);assert result.state=='done',result.error
        with connect(restarted.root/LIB_DB_NAME) as conn:
            assert [tuple(row) for row in conn.execute('SELECT page_no,ocr_status FROM pages ORDER BY page_no')]==[(1,'pending'),(2,'done')]
            assert business.load_library_defaults(conn)==defaults
        assert len(state['jobs'])==1 and source.read_bytes()==original


@pytest.mark.parametrize('kind',['ocr','embed'])
def test_cancelled_queued_existing_document_action_finishes_accepted_job(environment,kind):
    from gui.business_actions import process
    desktop,tasks=desktop_service(environment);source=pdf(environment/'existing.pdf',1)
    preview=plan(desktop,tasks,[source])
    desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'现有文献'}],'store')
    assert finish(tasks).state=='done'
    with native_server() as state:
        parser,embedding,config=saved_models(state)
        gate=threading.Event();entered=threading.Event()
        tasks.start_operation('probe',lambda c,e:(entered.set(),gate.wait(10),{})[-1],queue=True)
        assert entered.wait(2)
        try:
            queued=process(desktop,desktop.generation,[1],kind,options(config,parser,embedding))
            assert queued['state']=='pending'
            with connect(desktop.root/LIB_DB_NAME) as conn:defaults=business.load_library_defaults(conn)
            tasks.cancel(queued['task_id'])
            with connect(desktop.root/LIB_DB_NAME) as conn:
                row=conn.execute('SELECT status,params FROM jobs WHERE id=?',(queued['job_id'],)).fetchone()
                assert row['status']=='cancelled' and json.loads(row['params'])['model_business']
                assert business.load_library_defaults(conn)==defaults
                assert conn.execute('SELECT COUNT(*) FROM parse_requests').fetchone()[0]==0
            assert not state['calls']
        finally:gate.set();finish(tasks)
