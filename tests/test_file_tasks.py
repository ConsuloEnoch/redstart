import json
import os
from pathlib import Path
import subprocess
import threading
import time
import pytest
import pymupdf
from gui.tasks import TaskManager
from gui.catalogue_actions import process,metadata,sources
from src import processing as models
from src.ocr.base import PageResult
from test_desktop_service import service,plan,finish

def wait_for(predicate):
    limit=time.monotonic()+10
    while not predicate() and time.monotonic()<limit:time.sleep(.01)
    assert predicate()

def test_pause_continue_cancel_and_file_snapshot_pagination():
    manager=TaskManager();progress=[];gate=threading.Event()
    def run(ctx,cancel):
        for n in range(20):
            if not ctx.checkpoint('file'):return {'cancelled':True}
            progress.append(n);gate.set();time.sleep(.03)
        return {}
    task=manager.start_operation('ingest',run,queue=True,pausable=True,files=[{'id':'file','state':'pending'}])
    gate.wait(2);manager.pause(task.task_id,'file');wait_for(lambda:manager.get(task.task_id).state=='paused');count=len(progress);time.sleep(.08);assert len(progress)==count
    manager.resume_task(task.task_id,'file');wait_for(lambda:len(progress)>count);manager.cancel(task.task_id);wait_for(lambda:not manager.active)
    assert manager.get(task.task_id).state=='cancelled'
    files=[{'id':str(n),'state':'pending'} for n in range(150)]
    task=manager.start_operation('ingest',lambda c,e:{},files=files);wait_for(lambda:not manager.active)
    assert manager.get(task.task_id).json(100)['files'][0]['id']=='100'
    assert manager.list()['rows'][-1]['file_count']==150

def test_store_every_format_without_ocr_and_postprocess_metadata(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    desktop,tasks=service(tmp_path);pdf=tmp_path/'合成.pdf';unknown=tmp_path/'附件.bin'
    with pymupdf.open() as doc:
        for n in range(3):doc.new_page().insert_text((20,30),f'Synthetic {n}')
        doc.save(pdf)
    unknown.write_bytes(b'synthetic binary');preview=plan(desktop,tasks,[pdf,unknown])
    original=pdf.read_bytes()
    desktop.import_start(preview['id'],desktop.generation,[{'id':u['id'],'title':u['title']} for u in preview['units']],'store')
    state=finish(tasks);assert state.state=='done',state.error
    assert len(state.files)==2 and all(r['state']=='done' for r in state.files)
    assert desktop.snapshot()['counts']['pending_ocr_pages']==3 and pdf.read_bytes()==original
    p={'id':'synthetic','name':'合成云端配置','vision':{'adapter':'openai-compatible','deployment':'cloud','model':'synthetic','base_url':'https://synthetic.invalid/v1'},'embedding':{'adapter':'openai-compatible','deployment':'cloud','model':'synthetic','base_url':'https://synthetic.invalid/v1','dim':512,'max_tokens':512}}
    models.save_profile(p)
    class Engine:
        name='synthetic';device='cpu'
        def ocr_image(self,path):return PageResult(text='完整合成正文',conf=None)
        def close(self):pass
    monkeypatch.setattr(models,'create_vision_pool',lambda *a,**k:[Engine()])
    process(desktop,desktop.generation,[1],'ocr',{'profile_id':'synthetic','remote_confirmed':True})
    state=finish(tasks);assert state.state=='done',state.error
    assert state.files[0]['completed']==3 and desktop.snapshot()['counts']['pending_ocr_pages']==0
    class Raw:
        def raw(self,texts,query=False):return [[1.0]+[0.0]*511 for _ in texts]
        def close(self):pass
    monkeypatch.setattr(models,'create_embedder',lambda value:models.PageEmbedder(value['embedding'],Raw()))
    process(desktop,desktop.generation,[1],'embed',{'profile_id':'synthetic','remote_confirmed':True})
    state=finish(tasks);assert state.state=='done',state.error
    with __import__('sqlite3').connect(desktop.root/'library.sqlite3') as conn:assert conn.execute('SELECT COUNT(*) FROM page_vectors').fetchone()[0]==3
    metadata(desktop,desktop.generation,1,{'title':'新题名','author':'合成责任者'})
    assert metadata(desktop,desktop.generation,1)['title']=='新题名'
    data=sources(desktop,desktop.generation,[1,2]);assert {r['name'] for r in data['rows']}=={'合成.pdf','附件.bin'}
    assert all(Path(r['path']).is_relative_to(desktop.root) for r in data['rows'])

def test_gui_saved_profile_is_read_by_real_cli_process(tmp_path,monkeypatch):
    root=tmp_path/'runtime';monkeypatch.setenv('SK_RUNTIME_DIR',str(root))
    desktop,_=service(tmp_path);p=models.default_profile();p['id']='gui-shared';p['name']='GUI 配置由 CLI 读取';desktop.save_model(p)
    report=subprocess.run([os.sys.executable,'-X','utf8','-m','src.cli','models','profiles','--json'],capture_output=True,text=True,encoding='utf-8',env=dict(os.environ),cwd=Path(__file__).resolve().parents[1],timeout=20)
    assert report.returncode==0,report.stderr
    assert 'gui-shared' in report.stdout and 'GUI 配置由 CLI 读取' in report.stdout
    assert desktop.models()['configuration_file']==str(root/'models')


def test_delete_requires_unchanged_preview_explicit_confirmation_and_keeps_sources(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    from gui.delete_preview import preview,confirm
    desktop,tasks=service(tmp_path);source=tmp_path/'仅删除测试.txt';source.write_text('合成恢复快照',encoding='utf-8')
    p=plan(desktop,tasks,[source]);desktop.import_start(p['id'],desktop.generation,[{'id':p['units'][0]['id'],'title':'合成删除目标'}],'store');finish(tasks)
    file=Path(sources(desktop,desktop.generation,[1])['rows'][0]['path']);original=file.read_bytes()
    proposal=preview(desktop,desktop.generation,[1])
    with pytest.raises(ValueError,match='确认'):confirm(desktop,desktop.generation,proposal['token'])
    metadata(desktop,desktop.generation,1,{'title':'预览后变化'})
    with pytest.raises(ValueError,match='修改'):confirm(desktop,desktop.generation,proposal['token'],True)
    proposal=preview(desktop,desktop.generation,[1]);result=confirm(desktop,desktop.generation,proposal['token'],True)
    assert result['deleted']==1 and file.read_bytes()==original and source.read_text('utf-8')=='合成恢复快照'
    import sqlite3
    with sqlite3.connect(result['recovery_database']) as conn:assert conn.execute('SELECT title FROM documents').fetchone()[0]=='预览后变化'
    with pytest.raises(ValueError,match='失效'):confirm(desktop,desktop.generation,proposal['token'],True)
