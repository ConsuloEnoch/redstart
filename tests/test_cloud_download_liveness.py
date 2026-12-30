"""Bounded resource downloads using only a synthetic slow local HTTP peer."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import threading
import time

import pytest

from src.model_access import cloud_protocols as protocols
from src.model_access.contracts import ModelError,ProcessingCancelled
from src.model_access.concurrency import CloudSlots
from test_cloud_protocols import business,library,pdf,server,service,zip_result
from src.db import LIB_DB_NAME,connect


@contextmanager
def dripping_resource():
    stop=threading.Event();started=threading.Event();state={'gets':0,'writes':0}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            state['gets']+=1
            self.send_response(200);self.send_header('Content-Type','application/zip');self.end_headers()
            started.set()
            while not stop.wait(.02):
                try:self.wfile.write(b'x');self.wfile.flush();state['writes']+=1
                except (BrokenPipeError,ConnectionResetError):break
    http=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=http.serve_forever);thread.start()
    try:yield f'http://127.0.0.1:{http.server_port}/resource',state,started
    finally:stop.set();http.shutdown();thread.join(3);http.server_close()


def test_dripping_download_reports_and_observes_cancel_before_64k(library,monkeypatch):
    cancelled=threading.Event();events=[];errors=[]
    quota=CloudSlots(maximum=1);monkeypatch.setattr(protocols,'slots',quota)
    responses=[];original=protocols.send_request
    def request(*args,**kwargs):
        response=original(*args,**kwargs);responses.append(response);return response
    monkeypatch.setattr(protocols,'send_request',request)
    with dripping_resource() as (url,state,started):
        client=protocols.CloudHTTP(service({'url':url}),{'timeout':.1,'retries':0})
        def progress(received,total):
            events.append((received,total))
            if received:cancelled.set()
        begin=time.monotonic()
        def run():
            try:client.request('GET',url,auth=False,phase='download',control=lambda:not cancelled.is_set(),download_progress=progress)
            except BaseException as exc:errors.append(exc)
        worker=threading.Thread(target=run);worker.start();assert started.wait(2)
        worker.join(2)
        cancelled.set()
        assert not worker.is_alive()
        assert time.monotonic()-begin<2 and isinstance(errors[0],ProcessingCancelled)
        assert any(received>0 for received,total in events) and state['writes']<65536
        assert quota._active==0 and all(response.raw.closed for response in responses)


def test_continually_nonidle_download_has_transfer_deadline_not_new_gets(library,monkeypatch):
    monkeypatch.setattr(protocols,'RESOURCE_DOWNLOAD_SECONDS',.15)
    quota=CloudSlots(maximum=1);monkeypatch.setattr(protocols,'slots',quota)
    with dripping_resource() as (url,state,started):
        client=protocols.CloudHTTP(service({'url':url}),{'timeout':.1,'retries':2})
        begin=time.monotonic()
        with pytest.raises(ModelError,match='传输安全时限'):
            client.request('GET',url,auth=False,phase='download')
        assert time.monotonic()-begin<2
        assert state['gets']==1 and state['writes']<65536
        assert quota._active==0


def test_mineru_zip_normalization_checks_cancellation_between_pages():
    checks=0
    def active():
        nonlocal checks
        checks+=1
        return checks<7
    with pytest.raises(ProcessingCancelled):
        protocols.mineru_results(zip_result(['first','second']),[1,2],[[200,100],[200,100]],'fixture',control=active)
    assert checks==7


def test_mineru_failed_download_preserves_remote_and_reuses_it(library,tmp_path,monkeypatch):
    source=pdf(tmp_path/'download-recovery.pdf',1);events=[]
    class Progress:
        def parser_event(self,source,phase,message):events.append((phase,message))
    with server() as state:
        model=service(state,'mineru');original=protocols.CloudHTTP.request;failed=False
        def request(self,method,url,**kwargs):
            nonlocal failed
            if '/zip/' in url and not failed:
                failed=True
                raise ModelError('解析结果下载超过单次传输安全时限；远端任务已保留，可重新读取结果。')
            return original(self,method,url,**kwargs)
        monkeypatch.setattr(protocols.CloudHTTP,'request',request)
        parser=protocols.create_parser(model,business(),library,progress=Progress());parser.configure_file(source,[1])
        try:
            with pytest.raises(ModelError,match='传输安全时限'):parser.ocr_file_page(source,1)
        finally:parser.close()
        with connect(library/LIB_DB_NAME) as conn:
            saved=dict(conn.execute('SELECT * FROM parse_requests').fetchone())
            assert saved['state']=='recoverable' and saved['remote_id']
        parser=protocols.create_parser(model,business(),library,progress=Progress());parser.configure_file(source,[1])
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        assert sum(method=='POST' for method,path,auth in state['calls'])==1
        assert sum(method=='PUT' for method,path,auth in state['calls'])==1
        assert any('正在下载 ZIP 结果：' in message and 'B' in message for phase,message in events)
        assert any('核验逐页' in message for phase,message in events)
