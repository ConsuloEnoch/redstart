"""Concurrent imports use isolated source scopes and short guarded page writes."""
from contextlib import closing
import json
import threading
import time

import pymupdf

from gui.desktop_service import DesktopService,StoreOnlyEngine
from gui.tasks import TaskManager
from src import repo
from src.db import connect,LIB_DB_NAME,init_library
from src.ingest import ingest,_process_pending
from src.model_access import cloud_protocols,concurrency,business,services
from src.model_access.contracts import ParseResult
from src.textnorm import prepare_for_index
from test_desktop_service import plan


def until(predicate):
    end=time.monotonic()+8
    while not predicate() and time.monotonic()<end:time.sleep(.005)
    assert predicate()


def synthetic_pdf(path,label):
    with pymupdf.open() as document:
        for number in range(2):document.new_page().insert_text((20,30),f'{label} page {number+1}')
        document.save(path)
    return path


def test_two_imports_overlap_network_with_isolated_pages_and_pending_cancel(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setattr(concurrency,'automatic_concurrency',lambda:2)
    monkeypatch.setattr(cloud_protocols,'automatic_concurrency',lambda:2)
    monkeypatch.setattr(cloud_protocols,'slots',concurrency.CloudSlots(maximum=2))
    tasks=TaskManager(cloud_limit=2);desktop=DesktopService(tasks);desktop.create(str(tmp_path),'library')
    model=services.save_service({'id':'parallel-model','name':'synthetic parser','type':'ocr',
        'provider':'paddleocr','protocol':'paddleocr-api','model':'PP-StructureV3','base_url':'http://127.0.0.1:9'})
    recipe=business.default_ingestion_config();recipe['parser']['model_id']=model['id']
    options={'ingestion':recipe,'remote_confirmed':True,'service_revisions':{model['id']:model['revision']}}
    inputs=[synthetic_pdf(tmp_path/f'{name}.pdf',name) for name in ['alpha','beta','cancelled']]
    previews=[plan(desktop,tasks,[source]) for source in inputs]
    gate=threading.Event();entered=[];mutex=threading.Lock()
    def parse(self,source,part,row):
        with mutex:entered.append(source)
        assert gate.wait(5)
        with pymupdf.open(source) as document:
            return {str(number):ParseResult(document[number-1].get_text().strip(),source={'page_no':number}).to_dict()
                    for number in part['source_pages']}
    monkeypatch.setattr(cloud_protocols.CloudParser,'_paddle',parse)
    started=[]
    try:
        for index,preview in enumerate(previews):
            started.append(desktop.import_start(preview['id'],desktop.generation,
                [{'id':preview['units'][0]['id'],'title':inputs[index].stem}],'profile',options))
        until(lambda:len(entered)==2)
        assert tasks.list()['running_count']==2
        assert tasks.get(started[2]['task_id']).state=='pending'
        tasks.cancel(started[2]['task_id'])
        gate.set();until(lambda:not tasks.active)
        assert len(entered)==2
        assert [tasks.get(row['task_id']).state for row in started]==['done','done','cancelled']
        with closing(connect(desktop.root/LIB_DB_NAME)) as conn:
            docs=conn.execute('SELECT title,id FROM documents ORDER BY title').fetchall()
            assert [doc['title'] for doc in docs]==['alpha','beta']
            for doc in docs:
                assert [row[0] for row in conn.execute('SELECT ocr_text FROM pages WHERE document_id=? ORDER BY page_no',(doc['id'],))]==[f"{doc['title']} page 1",f"{doc['title']} page 2"]
            assert conn.execute('SELECT COUNT(*) FROM pages').fetchone()[0]==4
            assert [row[0] for row in conn.execute('SELECT status FROM jobs ORDER BY id')]==['done','done','cancelled']
            params=[json.loads(row[0]) for row in conn.execute('SELECT params FROM jobs ORDER BY id')]
            assert len({p['source_hashes'][0] for p in params})==3
        for row in started[:2]:
            state=tasks.get(row['task_id']);assert len(state.files)==1
            assert state.files[0]['title'] in {'alpha','beta'} and state.files[0]['completed']==2
    finally:gate.set();tasks.cancel_and_wait(5)


def test_cooperative_page_commit_never_overwrites_newer_body(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    root=tmp_path/'library';conn,_=init_library(root);conn.close()
    synthetic_pdf(root/'consume'/'source.pdf','source')
    ingest(root,StoreOnlyEngine(),register_only=True)
    class Engine:
        name='stale-result'
        def ocr_image(self,path):
            with closing(connect(root/LIB_DB_NAME)) as other,other:
                page=other.execute("SELECT id FROM pages WHERE ocr_status!='done' ORDER BY page_no").fetchone()
                norm,seg=prepare_for_index('newer body')
                repo.fill_page(other,page['id'],text='newer body',norm=norm,seg=seg,engine='other-task',conf=None)
            return ParseResult('stale body')
    with closing(connect(root/LIB_DB_NAME)) as conn:
        result=_process_pending(conn,root,1,Engine(),cooperative_writes=True)
        assert result.failed_pages==2 and result.done_pages==0
        assert [tuple(row) for row in conn.execute('SELECT ocr_text,ocr_status FROM pages ORDER BY page_no')]==[('newer body','done')]*2


def test_paused_embedding_source_owner_resumes_and_waiters_reuse_success(tmp_path,monkeypatch):
    from gui.file_progress import FileProgress
    from src import chunk_index
    from src.ocr.mock import MockEngine
    from src.model_access.contracts import ProcessingCancelled
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    root=tmp_path/'library';conn,_=init_library(root);conn.close()
    (root/'consume'/'body.txt').write_text('synthetic historical body',encoding='utf-8');ingest(root,MockEngine())
    with closing(connect(root/LIB_DB_NAME)) as conn:fid=conn.execute('SELECT id FROM files').fetchone()[0]
    manager=TaskManager(cloud_limit=2);entered=threading.Event();finish=threading.Event();calls=[];spaces=[]
    class Raw:
        def set_control(self,control):self.control=control
        def raw(self,texts,query=False):
            calls.append(list(texts));entered.set()
            while not finish.is_set():
                if not self.control():raise ProcessingCancelled('synthetic cancelled')
                time.sleep(.005)
            return [[1.,2.,3.] for _ in texts]
        def close(self):pass
    def run(context,cancel):
        model={'id':'synthetic','name':'synthetic','provider':'custom','protocol':'openai-compatible',
            'model':'synthetic','base_url':'http://127.0.0.1:9','capabilities':{'max_input_tokens':512,'max_batch_size':1}}
        engine=chunk_index.ChunkEmbedder(model,{'dimension':3,'text_chunking':{'mode':'custom','size':100,'overlap':0}},raw=Raw())
        spaces.append(engine.name)
        return chunk_index.embed_missing(root,engine,file_ids=[fid],progress=FileProgress(context,root),should_cancel=cancel.cancelled.is_set)
    def start():return manager.start_operation('embed',run,lane='cloud',queue=True,pausable=True,
        files=[{'id':'file','file_id':fid,'state':'pending','total':0,'completed':0,'failed':0}])
    first=start();assert entered.wait(2)
    second=start();third=start()
    try:
        until(lambda:manager.get(second.task_id).phase==manager.get(third.task_id).phase=='resource_wait')
        manager.pause(first.task_id);until(lambda:manager.get(first.task_id).state=='paused')
        manager.resume_task(first.task_id);finish.set();until(lambda:not manager.active)
        assert all(manager.get(task.task_id).state=='done' for task in [first,second,third])
        assert len(calls)==1
        with closing(connect(root/LIB_DB_NAME)) as conn:
            assert chunk_index.coverage(conn,spaces[0])['vectorized_pages']==1
            assert conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]==1
    finally:finish.set();manager.cancel_and_wait(5)
