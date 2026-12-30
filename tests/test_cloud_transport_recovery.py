"""Connection ownership and recoverable network waits use synthetic peers only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import io
import json
import threading
import time

import pytest
import requests

from src.db import LIB_DB_NAME,connect
from src.model_access import cloud_protocols as protocols
from src.model_access.cloud_transport import CloudTransport
from src.model_access.contracts import ProcessingCancelled
from test_cloud_protocols import business,library,pdf,server,service


@contextmanager
def keepalive_peer():
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*args):pass
        def do_GET(self):
            seen.append({'path':self.path,'port':self.client_address[1],
                         'auth':self.headers.get('Authorization'),'cookie':self.headers.get('Cookie')})
            body=b'{"ok":true}'
            self.send_response(200);self.send_header('Content-Length',str(len(body)))
            self.send_header('Set-Cookie','private_session=synthetic; Path=/');self.end_headers()
            self.wfile.write(body);self.wfile.flush()
    http=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=http.serve_forever);thread.start()
    try:yield f'http://127.0.0.1:{http.server_port}',seen
    finally:http.shutdown();thread.join(3);http.server_close()


def test_keepalive_reuses_connection_but_signed_resource_never_gets_api_or_ambient_auth(library,monkeypatch):
    ambient=[]
    monkeypatch.setattr(requests.sessions,'get_netrc_auth',lambda *a:ambient.append(a) or ('private-user','private-password'))
    with keepalive_peer() as (url,seen):
        client=protocols.CloudHTTP(service({'url':url}),{'retries':0})
        try:
            assert client.json('GET',url+'/poll')['ok']
            assert client.json('GET',url+'/poll')['ok']
            assert client.json('GET',url+'/result?signature=synthetic',auth=False,
                               headers={'AUTHORIZATION':'Bearer accidental','Cookie':'private=accidental'})['ok']
            assert seen[0]['port']==seen[1]['port']
            assert seen[2]['port']!=seen[1]['port']
            assert [item['auth'] for item in seen]==['Bearer synthetic-native-token']*2+[None]
            assert all(item['cookie'] is None for item in seen) and ambient==[]
        finally:client.close()
        assert client.transport._sessions=={}


def test_sessions_are_thread_confined_and_frozen_client_lifetimes_do_not_share(library):
    with keepalive_peer() as (url,seen):
        first=protocols.CloudHTTP(service({'url':url}));second=protocols.CloudHTTP(service({'url':url})|{'revision':'new'})
        barrier=threading.Barrier(2)
        def run(index):
            barrier.wait(3)
            first.json('GET',url+f'/worker-{index}');first.json('GET',url+f'/worker-{index}')
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(run,range(2)))
            second.json('GET',url+'/new-revision')
            groups=[[item['port'] for item in seen if item['path']==f'/worker-{index}'] for index in range(2)]
            assert all(len(set(group))==1 for group in groups)
            assert groups[0][0]!=groups[1][0]
            assert seen[-1]['port'] not in {group[0] for group in groups}
        finally:first.close();second.close()


def test_proxy_or_ca_environment_change_replaces_only_the_affected_session(library,monkeypatch):
    with keepalive_peer() as (url,seen):
        client=protocols.CloudHTTP(service({'url':url}))
        try:
            client.json('GET',url+'/first')
            monkeypatch.setenv('REQUESTS_CA_BUNDLE','synthetic-ca-value')
            client.json('GET',url+'/second')
            assert seen[0]['port']!=seen[1]['port']
        finally:client.close()


def test_many_signed_object_origins_keep_only_bounded_idle_sessions(monkeypatch):
    closed=[]
    class Session:
        cookies=type('Cookies',(),{'clear':lambda self:None})()
        def mount(self,*args):pass
        def request(self,*args,**kwargs):return object()
        def close(self):closed.append(self)
    monkeypatch.setattr(requests,'Session',Session)
    transport=CloudTransport()
    try:
        for index in range(20):transport.request('GET',f'https://object-{index}.invalid/result',authenticated=False)
        assert len(transport._sessions)==4 and len(closed)==16
    finally:transport.close()
    assert len(closed)==20


def test_network_failure_discards_connection_waits_visibly_and_recovers_within_budget(library,monkeypatch):
    events=[];calls=[];original=protocols.send_request
    with keepalive_peer() as (url,seen):
        client=protocols.CloudHTTP(service({'url':url}),{'retries':2})
        client.on_retry=lambda *event:events.append(event)
        def send(method,url,**kwargs):
            calls.append(1)
            if len(calls)==1:
                # Open and consume a first response, then emulate a dropped
                # connection while the next state response is being read.
                original(method,url,**kwargs).close()
                raise requests.ConnectionError('PRIVATE_URL synthetic secret')
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',send)
        monkeypatch.setattr(protocols,'_wait',lambda *args:None)
        try:
            assert client.json('GET',url+'/poll',source='synthetic-source')['ok']
            assert len(calls)==2 and seen[0]['port']!=seen[1]['port']
            assert events[0][1]=='network_wait' and '1 秒后' in events[0][2] and '1/2' in events[0][2]
            assert events[-1][1]=='parser_poll' and all('PRIVATE_URL' not in str(event) for event in events)
        finally:client.close()


def test_safe_retry_observes_user_pause_before_sending_again(library,monkeypatch):
    waiting=threading.Event();resume=threading.Event();calls=[];errors=[]
    def active():
        assert resume.wait(3)
        return True
    def continuing():return True
    continuing.retry_control=active
    def send(*args,**kwargs):
        calls.append(1)
        if len(calls)==1:raise requests.ConnectionError('synthetic disconnect')
        from test_cloud_error_diagnostics import Response
        return Response({'ok':True})
    monkeypatch.setattr(protocols,'send_request',send)
    monkeypatch.setattr(protocols,'_wait',lambda *args:waiting.set())
    client=protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'}),{'retries':2})
    def run():
        try:client.json('GET','http://127.0.0.1:9999/poll',control=continuing)
        except BaseException as exc:errors.append(exc)
    worker=threading.Thread(target=run);worker.start()
    try:
        assert waiting.wait(2);time.sleep(.05)
        assert calls==[1] and worker.is_alive()
        resume.set();worker.join(3)
        assert not errors and calls==[1,1] and not worker.is_alive()
    finally:resume.set();worker.join(3);client.close()


def test_cancel_during_network_backoff_sends_no_second_request(library,monkeypatch):
    cancel=threading.Event();waiting=threading.Event();calls=[];errors=[]
    def send(*args,**kwargs):calls.append(1);raise requests.ConnectionError('synthetic disconnect')
    monkeypatch.setattr(protocols,'send_request',send)
    client=protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'}),{'retries':2})
    client.on_retry=lambda *args:waiting.set()
    def run():
        try:client.json('GET','http://127.0.0.1:9999/poll',control=lambda:not cancel.is_set())
        except BaseException as exc:errors.append(exc)
    worker=threading.Thread(target=run);worker.start()
    try:
        assert waiting.wait(2);cancel.set();worker.join(2)
        assert not worker.is_alive() and len(calls)==1 and isinstance(errors[0],ProcessingCancelled)
    finally:cancel.set();worker.join(2);client.close()


def test_idempotent_upload_rewinds_same_resource_and_never_resubmits_creation(library,monkeypatch):
    bodies=[];waits=[]
    from test_cloud_error_diagnostics import Response
    def send(method,url,**kwargs):
        assert method=='PUT' and kwargs['authenticated'] is False
        bodies.append(kwargs['data'].read())
        if len(bodies)==1:raise requests.ConnectionError('synthetic upload disconnect')
        return Response(body=b'')
    monkeypatch.setattr(protocols,'send_request',send)
    monkeypatch.setattr(protocols,'_wait',lambda *args:waits.append(args))
    client=protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'}),{'retries':2})
    try:
        assert client.request('PUT','http://127.0.0.1:9999/signed/same-object',auth=False,
                              data=io.BytesIO(b'synthetic-pdf'),replayable=True,phase='upload')==b''
        assert bodies==[b'synthetic-pdf',b'synthetic-pdf'] and len(waits)==1
    finally:client.close()


def test_known_mineru_batch_recovers_poll_without_recreating_or_reuploading(library,tmp_path,monkeypatch):
    source=pdf(tmp_path/'network-recovery.pdf',2);events=[]
    class Progress:
        def parser_event(self,*event):events.append(event)
    original=protocols.send_request;failed=False
    def send(method,url,**kwargs):
        nonlocal failed
        if '/extract-results/batch/' in url and not failed:
            failed=True;raise requests.ConnectionError('synthetic network changed')
        return original(method,url,**kwargs)
    monkeypatch.setattr(protocols,'send_request',send)
    monkeypatch.setattr(protocols,'_wait',lambda *args:None)
    with server() as state:
        settings=business();settings['parser']['runtime']['retries']=2
        parser=protocols.create_parser(service(state,'mineru'),settings,library,progress=Progress())
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        assert len(state['batches'])==1
        assert sum(method=='PUT' for method,_,_ in state['calls'])==1
        assert any(event[1]=='network_wait' for event in events)
        with connect(library/LIB_DB_NAME) as conn:
            row=conn.execute('SELECT state,remote_id FROM parse_requests').fetchone()
            assert row['state']=='done' and row['remote_id']=='batch-1'


@pytest.mark.parametrize('accepted',[False,True])
def test_mineru_lost_upload_response_queries_same_batch_before_any_repeat(library,tmp_path,monkeypatch,accepted):
    source=pdf(tmp_path/'upload-network-recovery.pdf',1);attempts=[]
    original=protocols.send_request;lost=True
    def send(method,url,**kwargs):
        nonlocal lost
        attempts.append((method,url))
        if method=='PUT' and lost:
            lost=False
            if accepted:original(method,url,**kwargs).close()
            raise requests.ConnectionError('synthetic lost upload response')
        return original(method,url,**kwargs)
    monkeypatch.setattr(protocols,'send_request',send)
    monkeypatch.setattr(protocols,'_wait',lambda *args:None)
    with server() as state:
        settings=business();settings['parser']['runtime']['retries']=2
        parser=protocols.create_parser(service(state,'mineru'),settings,library)
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        methods=[method for method,_ in attempts]
        assert methods.count('POST')==1 and len(state['batches'])==1
        assert methods.count('PUT')==(1 if accepted else 2)
        first=methods.index('PUT')
        assert methods[first+1]=='GET' and '/extract-results/batch/batch-1' in attempts[first+1][1]
        if not accepted:assert methods[first+2]=='PUT'
        assert sum(method=='PUT' for method,_,_ in state['calls'])==1
