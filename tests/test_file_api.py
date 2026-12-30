import email
import json
import os
import subprocess
from pathlib import Path
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import pymupdf
import pytest
from src import processing as models
from test_desktop_service import service,plan,finish
from gui.catalogue_actions import process

def test_archived_file_protocol_is_retained_but_rejected_by_cloud_workflows(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'));monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    active=0;peak=0;calls=[];lock=threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            nonlocal active,peak
            raw=self.rfile.read(int(self.headers['Content-Length']))
            message=email.message_from_bytes(('Content-Type: '+self.headers['Content-Type']+'\r\n\r\n').encode()+raw)
            content=next(part.get_payload(decode=True) for part in message.walk() if part.get_param('name',header='Content-Disposition')=='file')
            with pymupdf.open(stream=content,filetype='pdf') as doc:pages=[{'page_no':n+1,'text':doc[n].get_text()} for n in range(doc.page_count)]
            with lock:active+=1;peak=max(peak,active);calls.append(len(pages))
            time.sleep(.08)
            result=json.dumps({'pages':pages}).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(result)));self.end_headers();self.wfile.write(result)
            with lock:active-=1
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever);thread.start()
    try:
        p=models.default_profile();p.update(id='file-protocol',workers=2);p['vision']={'adapter':'cloud-file-vision','model':'synthetic','base_url':f'http://127.0.0.1:{server.server_port}/ocr','timeout':5,'chunk_pages':2,'chunk_mb':1}
        p=models.validate_profile(p)
        with pytest.raises(models.ModelError,match='OpenAI 兼容'):models.create_vision(p)
        with pytest.raises(models.ModelError,match='授权'):models.create_raw_vision(p)
        assert not calls
        desktop,tasks=service(tmp_path);saved=desktop.save_model(p);source=tmp_path/'仅合成五页.pdf'
        with pymupdf.open() as doc:
            for n in range(5):doc.new_page().insert_text((30,40),f'Synthetic {n+1}')
            doc.save(source)
        original=source.read_bytes();preview=plan(desktop,tasks,[source]);desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'合成文件协议'}],'store');assert finish(tasks).state=='done'
        with pytest.raises(ValueError,match='确认|授权'):process(desktop,desktop.generation,[1],'ocr',{'profile_id':p['id']})
        assert not calls
        with pytest.raises(ValueError,match='OpenAI 兼容'):
            process(desktop,desktop.generation,[1],'ocr',{'profile_id':p['id'],'profile_revision':saved['revision'],'remote_confirmed':True})
        assert not calls
        assert source.read_bytes()==original and desktop.snapshot()['counts']['pending_ocr_pages']==5
        # The same preserved configuration is rejected by CLI before inference.
        from src.db import init_library
        cli_root=tmp_path/'CLI合成库';conn,_=init_library(cli_root);conn.close();(cli_root/'consume'/'CLI合成.pdf').write_bytes(original)
        cli=subprocess.run([os.sys.executable,'-X','utf8','-m','src.cli','ingest',str(cli_root),'--processing-profile',p['id'],'--allow-remote'],cwd=Path(__file__).resolve().parents[1],env=dict(os.environ),capture_output=True,text=True,encoding='utf-8',timeout=40)
        assert cli.returncode!=0 and 'OpenAI 兼容' in cli.stderr
        import sqlite3
        with sqlite3.connect(cli_root/'library.sqlite3') as conn:assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]==0
        assert not calls
        # The archived adapter itself remains covered without reopening UI paths.
        from concurrent.futures import ThreadPoolExecutor
        engine=models.create_raw_vision(p,allow_upload=True)
        try:
            engine.configure_file(source,[1,2,3,4,5])
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(lambda page:engine.ocr_file_page(source,page),range(1,6)))
            assert len(results)==5 and all('Synthetic' in result.text for result in results)
            assert sorted(calls)==[1,2,2] and peak==2
        finally:engine.close()
    finally:server.shutdown();thread.join(3);server.server_close()
