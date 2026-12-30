"""Cloud cancellation and pause boundaries with synthetic requests and real jobs."""
import base64
import threading
import time
from pathlib import Path

import pymupdf
import pytest

from gui.catalogue_actions import process
from src import processing
from src.db import LIB_DB_NAME, connect
from test_desktop_service import service, plan, finish
from test_processing import Response


@pytest.fixture(autouse=True)
def runtime(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))


def wait_for(predicate,timeout=5):
    deadline=time.monotonic()+timeout
    while not predicate() and time.monotonic()<deadline:time.sleep(.01)
    assert predicate()


def make_pdf(path,width,pages=2):
    with pymupdf.open() as document:
        for _ in range(pages):document.new_page(width=width,height=100)
        document.save(path)
    return path


def stored(tmp_path,files):
    desktop,tasks=service(tmp_path)
    preview=plan(desktop,tasks,files)
    desktop.import_start(preview['id'],desktop.generation,[{'id':unit['id'],'title':unit['title']} for unit in preview['units']],'store')
    assert finish(tasks).state=='done'
    with connect(desktop.root/LIB_DB_NAME) as conn:
        ids=[row[0] for row in conn.execute('SELECT id FROM documents ORDER BY id')]
    return desktop,tasks,ids


def cloud(kind='vision',concurrency=1):
    settings={'provider':'synthetic','model':'synthetic','base_url':'https://synthetic.invalid/v1','concurrency':concurrency,'retries':0,'timeout':5}
    if kind=='vision':settings['render_dpi']=72
    else:settings.update(dim=3,max_tokens=64,batch_size=1)
    return processing.validate_profile({'id':'cancellation-test','name':'合成取消验证',kind:settings})


def request_width(kwargs):
    data=kwargs['json']['messages'][0]['content'][1]['image_url']['url'].split(',',1)[1]
    return pymupdf.Pixmap(base64.b64decode(data)).width


def statuses(desktop):
    with connect(desktop.root/LIB_DB_NAME) as conn:
        return [(row['source_file_id'],row['ocr_status']) for row in conn.execute('SELECT source_file_id,ocr_status FROM pages ORDER BY source_file_id,page_no')]


@pytest.mark.parametrize('concurrency',[1,2])
def test_cancel_one_ocr_file_during_request_timeout_keeps_other_files_running(tmp_path,monkeypatch,concurrency):
    desktop,tasks,ids=stored(tmp_path,[make_pdf(tmp_path/'first.pdf',100),make_pdf(tmp_path/'second.pdf',200)])
    profile=processing.save_profile(cloud(concurrency=concurrency))
    entered=threading.Event();release=threading.Event();calls=[]
    def request(*args,**kwargs):
        width=request_width(kwargs);calls.append(width)
        if width==100:
            entered.set();assert release.wait(5)
            raise processing.requests.ReadTimeout('synthetic timeout after file cancellation')
        return Response({'choices':[{'message':{'content':'complete'}}]})
    monkeypatch.setattr(processing.requests,'post',request)
    task=process(desktop,desktop.generation,ids,'ocr',{'profile_id':profile['id'],'remote_confirmed':True})
    try:
        assert entered.wait(5)
        first=tasks.get(task['task_id']).files[0]
        tasks.cancel(task['task_id'],first['id']);release.set()
        wait_for(lambda:not tasks.active)
        outcome=tasks.get(task['task_id'])
        assert outcome.state=='done' and outcome.result['failed_pages']==0 and not outcome.result['cancelled']
        assert outcome.files[0]['state']=='cancelled' and outcome.files[1]['state']=='done'
        values=statuses(desktop)
        assert all(state=='pending' for fid,state in values if fid==first['file_id'])
        assert all(state=='done' for fid,state in values if fid!=first['file_id'])
        assert calls.count(200)==2 and calls.count(100)<=concurrency
    finally:release.set();tasks.cancel_and_wait()


def test_global_cancel_during_final_timeout_leaves_pages_pending_without_failure(tmp_path,monkeypatch):
    desktop,tasks,ids=stored(tmp_path,[make_pdf(tmp_path/'cancel.pdf',100)])
    profile=processing.save_profile(cloud())
    entered=threading.Event();release=threading.Event();calls=[]
    def request(*args,**kwargs):
        calls.append(True);entered.set();assert release.wait(5)
        raise processing.requests.ReadTimeout('synthetic final timeout')
    monkeypatch.setattr(processing.requests,'post',request)
    task=process(desktop,desktop.generation,ids,'ocr',{'profile_id':profile['id'],'remote_confirmed':True})
    try:
        assert entered.wait(5)
        tasks.cancel(task['task_id']);release.set()
        wait_for(lambda:not tasks.active)
        outcome=tasks.get(task['task_id'])
        assert outcome.state=='cancelled' and outcome.result['failed_pages']==0
        assert [state for _,state in statuses(desktop)]==['pending','pending'] and len(calls)==1
    finally:release.set();tasks.cancel_and_wait()


def test_pause_allows_current_ocr_response_and_commit_before_next_request(tmp_path,monkeypatch):
    desktop,tasks,ids=stored(tmp_path,[make_pdf(tmp_path/'pause.pdf',100)])
    profile=processing.save_profile(cloud())
    entered=threading.Event();release=threading.Event();calls=[]
    def request(*args,**kwargs):
        calls.append(True)
        if len(calls)==1:entered.set();assert release.wait(5)
        return Response({'choices':[{'message':{'content':'complete'}}]})
    monkeypatch.setattr(processing.requests,'post',request)
    task=process(desktop,desktop.generation,ids,'ocr',{'profile_id':profile['id'],'remote_confirmed':True})
    try:
        assert entered.wait(5)
        row=tasks.get(task['task_id']).files[0]
        tasks.pause(task['task_id'],row['id']);release.set()
        wait_for(lambda:[state for _,state in statuses(desktop)]==['done','pending'])
        wait_for(lambda:tasks.get(task['task_id']).state=='paused')
        assert len(calls)==1
        tasks.resume_task(task['task_id'],row['id'])
        wait_for(lambda:not tasks.active)
        assert tasks.get(task['task_id']).state=='done' and len(calls)==2
        assert [state for _,state in statuses(desktop)]==['done','done']
    finally:release.set();tasks.cancel_and_wait()


def test_cancel_one_embedding_file_preserves_completed_vectors_and_processes_next_file(tmp_path,monkeypatch):
    files=[]
    for name,text in [('00-complete.txt','complete'),('01-cancel.txt','A'*200),('02-other.txt','other')]:
        path=tmp_path/name;path.write_text(text,'utf-8');files.append(path)
    desktop,tasks,ids=stored(tmp_path,files)
    profile=processing.save_profile(cloud('embedding',concurrency=2))
    entered=threading.Event();release=threading.Event()
    def request(*args,**kwargs):
        parts=kwargs['json']['input']
        if parts[0].startswith('A'):
            entered.set();assert release.wait(5)
            raise processing.requests.ReadTimeout('synthetic cancelled embedding timeout')
        return Response({'data':[{'index':index,'embedding':[1,0,0]} for index in range(len(parts))]})
    monkeypatch.setattr(processing.requests,'post',request)
    task=process(desktop,desktop.generation,ids,'embed',{'profile_id':profile['id'],'remote_confirmed':True})
    try:
        assert entered.wait(5)
        rows=tasks.get(task['task_id']).files;first=rows[0];cancelled=rows[1];last=rows[2]
        with connect(desktop.root/LIB_DB_NAME) as conn:assert conn.execute('SELECT COUNT(*) FROM page_vectors').fetchone()[0]==1
        tasks.cancel(task['task_id'],cancelled['id']);release.set()
        wait_for(lambda:not tasks.active)
        outcome=tasks.get(task['task_id'])
        assert outcome.state=='done' and outcome.result['failed_pages']==0
        assert [row['state'] for row in outcome.files]==['done','cancelled','done']
        with connect(desktop.root/LIB_DB_NAME) as conn:
            vectors=conn.execute('SELECT p.source_file_id FROM page_vectors v JOIN pages p ON p.id=v.page_id ORDER BY p.source_file_id').fetchall()
            assert [row[0] for row in vectors]==[first['file_id'],last['file_id']]
    finally:release.set();tasks.cancel_and_wait()
