"""Adaptive cloud slots and resumable tests use synthetic local services only."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

import pytest

from src import service_test
from src.db import LIB_DB_NAME,connect
from src.model_access import cloud_protocols as protocols,concurrency,services
from src.model_access.contracts import ModelError
from test_cloud_protocols import library,pdf,server,service,business
from test_cloud_error_diagnostics import Response


@pytest.mark.parametrize('cpu,gb,expected',[(1,16,1),(8,1,1),(4,4,3),(8,8,4),(3,3,2),(16,None,1)])
def test_resource_policy_is_bounded_and_conservative(monkeypatch,cpu,gb,expected):
    monkeypatch.setattr(concurrency.os,'cpu_count',lambda:cpu)
    monkeypatch.setattr(concurrency,'available_memory',lambda:None if gb is None else gb*1024**3)
    assert concurrency.automatic_concurrency()==expected
    assert concurrency.runtime_defaults()['concurrency']==expected


@pytest.fixture
def quota(monkeypatch):
    monkeypatch.setattr(concurrency,'automatic_concurrency',lambda:3)
    monkeypatch.setattr(protocols,'automatic_concurrency',lambda:3)
    governor=concurrency.CloudSlots(maximum=3)
    monkeypatch.setattr(protocols,'slots',governor)
    return governor


def until(predicate,timeout=4):
    deadline=time.monotonic()+timeout
    while not predicate() and time.monotonic()<deadline:time.sleep(.01)
    assert predicate()


def test_identity_shares_actual_credentials_and_global_fifo_without_disclosing_keys(library,monkeypatch):
    monkeypatch.setenv('SAME_KEY','synthetic-native-token');monkeypatch.setenv('DIFFERENT_KEY','second-synthetic-token')
    model=service({'url':'http://127.0.0.1:9999'})
    governor=concurrency.CloudSlots(maximum=1)
    assert governor.identity(model)==governor.identity(model|{'id':'another-model','model':'different-name','key_env':'SAME_KEY'})
    assert governor.identity(model)!=governor.identity(model|{'key_env':'DIFFERENT_KEY'})
    entered=[];released=[threading.Event() for _ in range(4)];guard=threading.Lock();peak=0;active=0
    def run(index):
        nonlocal peak,active
        with governor.lease(model,limit=3):
            with guard:active+=1;peak=max(peak,active);entered.append(index)
            released[index].wait(3)
            with guard:active-=1
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[]
        for index in range(4):
            futures.append(pool.submit(run,index))
            until(lambda:len(entered)+len(governor._waiting)>=index+1)
        for index in range(4):
            until(lambda:index in entered);released[index].set()
        for future in futures:future.result(3)
    assert entered==[0,1,2,3] and peak==1 and not governor._waiting


def test_feedback_reduces_then_recovers_shared_limit_in_small_steps(library,monkeypatch):
    monkeypatch.setattr(concurrency,'automatic_concurrency',lambda:4)
    now=[100.];governor=concurrency.CloudSlots(maximum=4,clock=lambda:now[0]);model=service({'url':'http://127.0.0.1:9999'})
    key=governor.identity(model)
    governor.feedback(model,congested=True);governor.feedback(model,congested=True)
    assert governor._states[key]['limit']==2 and governor._states[key]['until']==101
    for _ in range(8):governor.feedback(model,success=True)
    assert governor._states[key]['limit']==2
    now[0]=102
    for _ in range(8):governor.feedback(model,success=True)
    assert governor._states[key]['limit']==3
    for _ in range(8):governor.feedback(model,success=True)
    assert governor._states[key]['limit']==4


@pytest.mark.parametrize('code,expected',[('12002',2),('RateLimitExceeded',2),('ServiceUnavailable',2),('10007',3),('FutureLimitCode',3)])
def test_native_throttling_inside_http_200_feedback_is_explicit_without_retry(library,quota,code,expected):
    model=service({'url':'http://127.0.0.1:9999'});key=quota.identity(model)
    quota.feedback(model,success=True)
    with pytest.raises(protocols.NativeAPIError):protocols._api_data({'code':code,'data':{}},model)
    assert quota._states[key]['limit']==expected and quota._states[key]['active']==0


def test_parallel_fragments_are_globally_bounded_and_return_original_page_order(library,tmp_path,monkeypatch,quota):
    source=pdf(tmp_path/'parallel.pdf',6)
    with server() as state:
        original=protocols.send_request;active=0;peak=0;guard=threading.Lock();posts=0
        first_wave=threading.Barrier(3)
        def request(method,url,**kwargs):
            nonlocal active,peak,posts
            if method=='POST':
                with guard:
                    active+=1;peak=max(peak,active);posts+=1;ordinal=posts
                try:
                    if ordinal<=3:first_wave.wait(8)
                    return original(method,url,**kwargs)
                finally:
                    with guard:active-=1
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        settings=business(1);settings['parser']['runtime']['concurrency']=3
        parser=protocols.create_parser(service(state),settings,library);parser.configure_file(source,range(1,7))
        try:
            assert parser.parallelism==3
            values=[parser.ocr_file_page(source,page).text for page in range(1,7)]
        finally:parser.close()
        assert values==[f'Physical {page}' for page in range(1,7)] and peak==3
        assert len(state['jobs'])==6 and all(len(job['values'])==1 for job in state['jobs'].values())


def test_two_parser_pools_share_one_global_inference_ceiling(library,tmp_path,monkeypatch,quota):
    sources=[pdf(tmp_path/f'task-{index}.pdf',6) for index in range(2)]
    # Different physical content prevents request-cache deduplication between
    # these tasks while their endpoint and actual credentials remain identical.
    import pymupdf
    with pymupdf.open(sources[1]) as doc:
        doc[0].insert_text((10,70),'other task');doc.saveIncr()
    with server() as state:
        original=protocols.send_request;active=0;peak=0;guard=threading.Lock();posts=0
        first_wave=threading.Barrier(3)
        def request(method,url,**kwargs):
            nonlocal active,peak,posts
            if method=='POST':
                with guard:
                    active+=1;peak=max(peak,active);posts+=1;ordinal=posts
                try:
                    # A timed sleep can miss overlap when unrelated short SQLite
                    # locks yield worker threads. Require three submissions to
                    # be inside transport together. A library lock held across
                    # network IO would break this barrier and fail the test.
                    if ordinal<=3:first_wave.wait(8)
                    return original(method,url,**kwargs)
                finally:
                    with guard:active-=1
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        settings=business(1);settings['parser']['runtime']['concurrency']=3
        parsers=[protocols.create_parser(service(state),settings,library) for _ in sources]
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                def parse_all(parser,source):return [parser.ocr_file_page(source,page).text for page in range(1,7)]
                futures=[pool.submit(parse_all,parser,source) for parser,source in zip(parsers,sources)]
                for future in futures:assert future.result(15)[0].startswith('Physical 1')
        finally:
            for parser in parsers:parser.close()
        assert peak==3 and len(state['jobs'])==12


def test_pending_fragments_bound_multiple_parsers_without_occupying_transports(library,tmp_path,quota):
    sources=[pdf(tmp_path/f'job-{n}.pdf',n) for n in (3,4)]
    settings=business(1)
    settings['parser']['runtime']['concurrency']=3
    with server() as state:
        state['pending']=True
        parsers=[protocols.create_parser(service(state),settings,library) for _ in sources]
        try:
            for source,parser in zip(sources,parsers):
                parser.configure_file(source,[1,2,3])
                parser._prepare(source)
            until(lambda:len(state['jobs'])>=3 and len(quota._waiting)>=3)
            assert len(state['jobs'])==quota._fragments==3
            with quota.lease(service(state,'qwen')):
                assert quota._active<=3
            state['pending']=False
            for source,parser in zip(sources,parsers):
                assert [parser.ocr_file_page(source,n).text for n in (1,2,3)]==['Physical 1','Physical 2','Physical 3']
            assert len(state['jobs'])==6
        finally:
            state['pending']=False
            for parser in parsers:parser.close()
        assert not quota._waiting and quota._fragments==quota._active==0


def test_pause_allows_issued_jobs_to_cache_but_does_not_create_more_fragments(library,tmp_path,quota):
    source=pdf(tmp_path/'pause.pdf',6);paused=threading.Event();cancel=threading.Event()
    def control(_source):
        while paused.is_set() and not cancel.is_set():time.sleep(.01)
        return not cancel.is_set()
    control.cancel_only=lambda _source:not cancel.is_set()
    with server() as state:
        state['pending']=True
        settings=business(1);settings['parser']['runtime']['concurrency']=2
        parser=protocols.create_parser(service(state),settings,library,control=control)
        pool=ThreadPoolExecutor(max_workers=1)
        try:
            future=pool.submit(parser.ocr_file_page,source,1)
            until(lambda:len(state['jobs'])==2)
            paused.set();state['pending']=False
            def completed():
                with connect(library/LIB_DB_NAME) as conn:return conn.execute("SELECT COUNT(*) FROM parse_requests WHERE state='done'").fetchone()[0]
            until(lambda:completed()==2)
            assert len(state['jobs'])==2 and future.result(2).text=='Physical 1'
            paused.clear()
            assert [parser.ocr_file_page(source,page).text for page in range(1,7)]==[f'Physical {page}' for page in range(1,7)]
        finally:
            paused.clear();cancel.set();pool.shutdown(wait=True);parser.close()


def test_http_poll_timeout_is_not_an_uncertain_creation(library,monkeypatch,quota):
    def request(*a,**k):raise protocols.requests.ReadTimeout('private signed source url')
    monkeypatch.setattr(protocols,'send_request',request)
    with pytest.raises(protocols.ProtocolHTTPError) as caught:
        protocols.CloudHTTP(service({'url':'http://127.0.0.1:9999'}),{'retries':0}).json('GET','http://127.0.0.1:9999/status',phase='poll')
    assert caught.value.phase=='poll' and caught.value.uncertain is False
    assert '查询解析状态' in str(caught.value) and '提交状态不确定' not in str(caught.value)


def test_paddle_test_poll_timeout_recovers_same_generated_job_on_next_test(library,tmp_path,monkeypatch,quota):
    recorded=[]
    def record(reference,result,**kwargs):
        recorded.append(dict(result));return {'id':reference,'revision':'synthetic-revision','test':dict(result)}
    monkeypatch.setattr(services,'record_test_result',record)
    monkeypatch.setattr(protocols,'_wait',lambda *args:None)
    with server() as state:
        model=service(state)|{'revision':'synthetic-revision'}
        original=protocols.send_request;failing=True
        def request(method,url,**kwargs):
            if failing and method=='GET' and '/ocr/jobs/job-' in url:raise protocols.requests.ReadTimeout('synthetic poll timeout')
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        with pytest.raises(protocols.ProtocolHTTPError) as caught:service_test.test_service(model)
        assert caught.value.phase=='poll' and caught.value.public_result['inconclusive'] and caught.value.public_result['pending_recovery']
        folders=list((protocols.temp_dir()/'service-tests').iterdir())
        assert len(folders)==1 and len(state['jobs'])==1
        assert all(b'synthetic-native-token' not in file.read_bytes() for file in folders[0].rglob('*') if file.is_file())
        failing=False
        result=service_test.test_service(model)
        assert result['success'] and len(state['jobs'])==1 and not folders[0].exists()
        assert recorded[0]['inconclusive'] and 'inconclusive' not in recorded[-1]


def test_inconclusive_test_metadata_is_validated_persisted_and_cleared(library):
    model=services.save_service({'name':'合成测试','type':'ocr','provider':'paddleocr','protocol':'paddleocr-api','model':'PP-StructureV3','base_url':'http://127.0.0.1:9999','key_env':'NATIVE_TOKEN'})
    incomplete=services.record_test_result(model['id'],{'success':False,'inconclusive':True,'pending_recovery':True},expected_revision=model['revision'])
    assert incomplete['test']['inconclusive'] and incomplete['test']['pending_recovery']
    assert 'inconclusive' in services.get_service(model['id'])['test']
    ready=services.record_test_result(model['id'],{'success':True},expected_revision=model['revision'])
    assert ready['test']['success'] and 'inconclusive' not in ready['test'] and 'pending_recovery' not in ready['test']


def test_paddle_test_lost_creation_response_queries_batch_once_then_recovers_next_test(library,monkeypatch,quota):
    monkeypatch.setattr(services,'record_test_result',lambda reference,result,**kwargs:{'id':reference,'test':dict(result)})
    with server() as state:
        model=service(state)|{'revision':'synthetic-revision'}
        original=protocols.send_request;lost=True;batch_calls=[]
        def request(method,url,**kwargs):
            nonlocal lost
            if method=='POST' and lost:
                response=original(method,url,**kwargs);response.close();lost=False
                raise protocols.requests.ReadTimeout('synthetic lost creation response')
            if method=='GET' and '/ocr/jobs/batch/' in url:
                batch_calls.append(url)
                if len(batch_calls)==1:return Response({'code':0,'data':{'extractResult':[]}})
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        with pytest.raises(protocols.ProtocolHTTPError) as caught:service_test.test_service(model)
        assert caught.value.phase=='submit' and caught.value.public_result['pending_recovery']
        assert caught.value.public_result['inconclusive'] and len(batch_calls)==1 and len(state['jobs'])==1
        assert service_test.test_service(model)['success']
        assert len(batch_calls)==2 and len(state['jobs'])==1


def test_mineru_test_with_known_batch_resumes_without_second_creation_or_upload(library,monkeypatch,quota):
    monkeypatch.setattr(services,'record_test_result',lambda reference,result,**kwargs:{'id':reference,'test':dict(result)})
    monkeypatch.setattr(protocols,'_wait',lambda *args:None)
    with server() as state:
        model=service(state,'mineru')|{'revision':'synthetic-revision'}
        original=protocols.send_request;failing=True
        def request(method,url,**kwargs):
            if failing and method=='GET' and '/extract-results/batch/' in url:raise protocols.requests.ReadTimeout('synthetic mineru polling timeout')
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        with pytest.raises(protocols.ProtocolHTTPError) as caught:service_test.test_service(model)
        assert caught.value.public_result['inconclusive'] and caught.value.public_result['pending_recovery']
        folders=list((protocols.temp_dir()/'service-tests').iterdir())
        assert len(folders)==1 and len(state['batches'])==1
        failing=False
        assert service_test.test_service(model)['success']
        assert len([call for call in state['calls'] if call[0]=='POST'])==1
        assert len([call for call in state['calls'] if call[0]=='PUT'])==1
        assert not folders[0].exists()


@pytest.mark.parametrize('provider',['mineru','custom'])
def test_ocr_test_without_queryable_remote_id_keeps_unknown_and_never_blindly_reposts(library,monkeypatch,quota,provider):
    monkeypatch.setattr(services,'record_test_result',lambda reference,result,**kwargs:{'id':reference,'test':dict(result)})
    model=service({'url':'http://127.0.0.1:9999'},provider)|{'revision':'synthetic-revision'}
    calls=[]
    def request(method,url,**kwargs):
        calls.append(method);raise protocols.requests.ReadTimeout('synthetic unknown submission')
    monkeypatch.setattr(protocols,'send_request',request)
    for _ in range(2):
        with pytest.raises(ModelError) as caught:service_test.test_service(model)
        assert caught.value.public_result['inconclusive'] and caught.value.public_result['pending_recovery']
    assert calls==['POST']
    folders=list((protocols.temp_dir()/'service-tests').iterdir())
    assert len(folders)==1
    with connect(folders[0]/'library'/LIB_DB_NAME) as conn:
        row=conn.execute('SELECT state,remote_id FROM parse_requests').fetchone()
        assert row['state']=='unknown' and row['remote_id'] is None


@pytest.mark.parametrize('missing',['database','requests'])
def test_pending_test_with_missing_recovery_record_fails_closed_without_http(library,monkeypatch,missing):
    from src.db import init_library
    monkeypatch.setattr(services,'record_test_result',lambda reference,result,**kwargs:{'id':reference,'test':dict(result)})
    model=service({'url':'http://127.0.0.1:9999'})|{'revision':'synthetic-revision','test':{'pending_recovery':True,'tested_revision':'synthetic-revision'}}
    if missing=='requests':
        import hashlib
        identity=hashlib.sha256((model['id']+'\0'+model['revision']).encode()).hexdigest()
        root=protocols.temp_dir()/'service-tests'/identity/'library'
        conn,_=init_library(root);conn.close()
    calls=[]
    monkeypatch.setattr(protocols,'send_request',lambda *a,**k:calls.append(a) or pytest.fail('Missing recovery must not send HTTP'))
    with pytest.raises(ModelError,match='恢复记录缺失') as caught:service_test.test_service(model)
    assert caught.value.public_result['inconclusive'] and caught.value.public_result['pending_recovery']
    assert not calls
