"""Public diagnostics and submission safety use fake responses/local fixtures."""
import json

import pytest
import requests

from src.db import LIB_DB_NAME,connect
from src.model_access import cloud_protocols as protocols
from src.model_access.contracts import ModelError,ProcessingCancelled
from test_cloud_protocols import library,pdf,server,service,business


class Response:
    def __init__(self,payload=None,status=200,*,body=None,stream_error=None):
        self.status_code=status;self.headers={};self.stream_error=stream_error
        self.body=body if body is not None else json.dumps(payload).encode()
        self.read=0
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def iter_content(self,size):
        if self.stream_error:raise self.stream_error
        for offset in range(0,len(self.body),size):
            self.read+=len(self.body[offset:offset+size])
            yield self.body[offset:offset+size]


@pytest.mark.parametrize('native_code',[0,11003])
def test_paddle_terminal_failure_diagnostic_retries_only_failed_fragment(library,tmp_path,monkeypatch,native_code):
    source=pdf(tmp_path/'hundred-diagnostics.pdf',100)
    with server() as state:
        original=protocols.send_request;failing=True
        def request(method,url,**kwargs):
            if method=='GET' and url.endswith('/job-3') and failing:
                return Response({'code':native_code,'traceId':'synthetic-trace-3','data':{'state':'failed','errorMsg':'文件内容无法解析'}})
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        model=service(state);settings=business(20)
        parser=protocols.create_parser(model,settings,library);parser.configure_file(source,range(1,101))
        try:
            for page in (1,21,61,81):assert parser.ocr_file_page(source,page).text==f'Physical {page}'
            with pytest.raises(protocols.RemoteTaskFailed) as caught:parser.ocr_file_page(source,41)
            assert '文件内容无法解析' in str(caught.value) and 'synthetic-trace-3' in str(caught.value)
            assert caught.value.code==str(native_code)
        finally:parser.close()
        with connect(library/LIB_DB_NAME) as conn:
            records=[dict(row) for row in conn.execute('SELECT * FROM parse_requests')]
        failed=next(row for row in records if row['state']=='remote_failed')
        successes={row['id']:row['result_json'] for row in records if row['state']=='done'}
        assert len(successes)==4 and failed['remote_id']=='job-3' and len(state['jobs'])==5
        failing=False
        parser=protocols.create_parser(model,settings,library);parser.configure_file(source,range(1,101))
        try:assert parser.ocr_file_page(source,41).text=='Physical 41'
        finally:parser.close()
        assert len(state['jobs'])==6 and state['jobs']['job-6']['values']==[f'Physical {page}' for page in range(41,61)]
        with connect(library/LIB_DB_NAME) as conn:
            current={row['id']:dict(row) for row in conn.execute('SELECT * FROM parse_requests')}
        assert all(current[id]['result_json']==value for id,value in successes.items())
        attempts=json.loads(current[failed['id']]['remote_json'])['previous_attempts']
        assert attempts[0]['remote_id']=='job-3' and current[failed['id']]['remote_id']=='job-6'


@pytest.mark.parametrize('code,state',[(10007,'failed'),(10008,'failed'),(12001,'failed'),(500,'unknown'),('FutureInternalCode','unknown'),({'unexpected':True},'unknown')])
def test_native_creation_rejection_is_typed_but_unknown_errors_never_justify_resubmission(library,tmp_path,monkeypatch,code,state):
    source=pdf(tmp_path/'rejection.pdf',1);calls=[]
    def request(method,url,**kwargs):
        calls.append(method)
        return Response({'code':code,'msg':'模型参数错误','traceId':'synthetic-rejection-trace','data':{}})
    monkeypatch.setattr(protocols,'send_request',request)
    parser=protocols.create_parser(service({'url':'http://127.0.0.1:9999'}),business(),library)
    parser.configure_file(source,[1])
    try:
        with pytest.raises(ModelError) as caught:parser.ocr_file_page(source,1)
        if not isinstance(code,dict):assert isinstance(caught.value,protocols.NativeAPIError)
        with pytest.raises(ModelError):parser.ocr_file_page(source,1)
    finally:parser.close()
    with connect(library/LIB_DB_NAME) as conn:assert conn.execute('SELECT state FROM parse_requests').fetchone()[0]==state
    assert calls==['POST']


@pytest.mark.parametrize('payload',[
    {'code':0},
    {'code':0,'data':{}},
    {'code':0,'data':{'jobId':None}},
])
def test_success_envelope_without_valid_job_id_remains_unknown(library,tmp_path,monkeypatch,payload):
    source=pdf(tmp_path/'missing-id.pdf',1)
    monkeypatch.setattr(protocols,'send_request',lambda *a,**k:Response(payload))
    parser=protocols.create_parser(service({'url':'http://127.0.0.1:9999'}),business(),library)
    try:
        with pytest.raises(ModelError):parser.ocr_file_page(source,1)
    finally:parser.close()
    with connect(library/LIB_DB_NAME) as conn:assert conn.execute('SELECT state FROM parse_requests').fetchone()[0]=='unknown'


@pytest.mark.parametrize('kind',['ConnectTimeout','ReadTimeout','ProxyError','SSLError','ConnectionError','ChunkedEncodingError','Timeout'])
@pytest.mark.parametrize('stream',[False,True])
def test_network_category_is_safe_and_creation_is_never_automatically_retried(library,monkeypatch,kind,stream):
    calls=[];secret='synthetic-native-token'
    error=getattr(requests.exceptions,kind)(f'https://private.invalid/upload?signature=SIGNED {secret} PRIVATE_TEXT')
    def request(*args,**kwargs):
        calls.append(1)
        if stream:return Response({'code':0,'data':{'jobId':'accepted'}},stream_error=error)
        raise error
    monkeypatch.setattr(protocols,'send_request',request)
    with pytest.raises(protocols.ProtocolHTTPError) as caught:
        protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'}),{'retries':2}).json('POST','http://127.0.0.1:9999/api',creation=True)
    assert caught.value.network==kind and caught.value.uncertain is True
    assert kind in str(caught.value) and len(calls)==1
    assert all(value not in str(caught.value) for value in (secret,'PRIVATE_TEXT','SIGNED','private.invalid'))


def test_non_success_json_uses_only_safe_fields_and_fixed_paddle_semantics(library,monkeypatch):
    payload={'code':10007,'traceId':'synthetic-model-trace','msg':'模型不存在，请检查模型名',
             'body':'PRIVATE_BODY','result':{'text':'PRIVATE_TEXT'},'data':{'input':'PRIVATE_INPUT'}}
    monkeypatch.setattr(protocols,'send_request',lambda *a,**k:Response(payload,400))
    with pytest.raises(protocols.ProtocolHTTPError) as caught:
        protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'})).json('POST','http://127.0.0.1:9999/api',creation=True)
    error=caught.value
    assert error.status==400 and error.uncertain is False and error.code=='10007'
    assert error.trace_id=='synthetic-model-trace' and '模型参数错误' in str(error) and '请检查模型名' in str(error)
    assert all(value not in str(error) for value in ('PRIVATE_BODY','PRIVATE_TEXT','PRIVATE_INPUT'))


def test_nested_error_keeps_safe_identity_but_hides_key_signed_url_paths_and_free_text(library,monkeypatch):
    payload={'error':{'code':'InvalidApiKey','traceId':'synthetic-key-trace',
                      'message':'invalid API key: synthetic-native-token https://objects.invalid/result?signature=SIGNED C:/Private/file.txt PRIVATE_TEXT'},
             'data':{'body':'PRIVATE_BODY'}}
    monkeypatch.setattr(protocols,'send_request',lambda *a,**k:Response(payload,401))
    with pytest.raises(protocols.ProtocolHTTPError) as caught:
        protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'})).json('GET','http://127.0.0.1:9999/api')
    error=caught.value
    assert error.code=='InvalidApiKey' and error.trace_id=='synthetic-key-trace'
    assert all(value not in str(error) for value in ('synthetic-native-token','objects.invalid','SIGNED','C:/Private','PRIVATE_TEXT','PRIVATE_BODY'))
    assert '已隐藏' in str(error)


@pytest.mark.parametrize('message',['12345678901234567890','机密正文不要公开', '"the private source text"', 'x'*2000,'<html>PRIVATE_BODY</html>'])
def test_arbitrary_error_message_is_not_a_document_output_channel(message):
    details=protocols._diagnostics({'code':10008,'data':{'errorMsg':message}})
    assert message not in details.get('message','')
    assert '已隐藏' in details['message']


def test_oversized_error_body_is_bounded_and_not_logged(library,monkeypatch):
    response=Response(body=json.dumps({'code':10008,'message':'PRIVATE_TEXT'*5000}).encode(),status=400)
    monkeypatch.setattr(protocols,'send_request',lambda *a,**k:response)
    with pytest.raises(protocols.ProtocolHTTPError) as caught:
        protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'})).json('GET','http://127.0.0.1:9999/api')
    assert caught.value.status==400 and caught.value.diagnostic=={}
    assert response.read<=20480 and 'PRIVATE_TEXT' not in str(caught.value)


@pytest.mark.parametrize('method,replayable,expected',[('GET',False,3),('POST',True,3),('POST',False,1)])
def test_http_status_details_do_not_expand_the_request_budget(library,monkeypatch,method,replayable,expected):
    calls=[];waits=[]
    def request(*args,**kwargs):calls.append(1);return Response({'code':12002,'msg':'请求频率过高','traceId':'synthetic-rate-trace'},429)
    monkeypatch.setattr(protocols,'send_request',request)
    monkeypatch.setattr(protocols,'_wait',lambda delay,*a:waits.append(delay))
    with pytest.raises(protocols.ProtocolHTTPError) as caught:
        protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'}),{'retries':2}).json(method,'http://127.0.0.1:9999/api',replayable=replayable)
    assert len(calls)==expected and len(waits)==expected-1 and caught.value.code=='12002'


def test_error_backoff_still_cancels_before_another_http_attempt(library,monkeypatch):
    calls=[]
    def request(*args,**kwargs):calls.append(1);return Response({'code':12002},429)
    def wait(*args):raise ProcessingCancelled('synthetic cancel')
    monkeypatch.setattr(protocols,'send_request',request);monkeypatch.setattr(protocols,'_wait',wait)
    with pytest.raises(ProcessingCancelled):
        protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'}),{'retries':2}).json('GET','http://127.0.0.1:9999/api')
    assert len(calls)==1
