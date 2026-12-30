"""Synthetic HTTP fixtures for native protocols; no remote model calls."""
import copy
import email
from contextlib import closing,contextmanager
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import threading
import zipfile

import numpy as np
import pymupdf
import pytest

from src.db import LIB_DB_NAME,connect,init_library
from src.model_access import cloud_protocols as protocols
from src.model_access.contracts import ModelError,ProcessingCancelled
from src.model_access.parser_jobs import source_pages,split_selected


@pytest.fixture
def library(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token')
    monkeypatch.setenv('NO_PROXY','localhost,127.0.0.1')
    root=tmp_path/'library';conn,_=init_library(root);conn.close()
    return root


def pdf(path,count):
    with pymupdf.open() as document:
        for page in range(count):document.new_page(width=200,height=100).insert_text((10,30),f'Physical {page+1}')
        document.save(path)
    return path


def texts(data):
    with pymupdf.open(stream=data,filetype='pdf') as document:return [page.get_text().strip() for page in document]


def zip_result(values,new=False):
    pages=[{'page_idx':index,'page_size':[200,100],'para_blocks':[{'type':'text','bbox':[0,0,200,100],'lines':[{'spans':[{'content':text}]}]}]} for index,text in enumerate(values)]
    if new:
        pages=[{'page_idx':page['page_idx'],'page_info':{'width':200,'height':100},'blocks':page['para_blocks']} for page in pages]
        value={'schema':'docvortex.middle','schema_version':'2.0','metadata':{'file_suffix':'pdf'},'pages':pages}
    else:value={'pdf_info':pages}
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as archive:
        archive.writestr('../ignored-path.txt','not extracted')
        archive.writestr('result/document_middle.json',json.dumps(value))
    return stream.getvalue()


@contextmanager
def server(new_mineru=False):
    state={'calls':[],'jobs':{},'batches':{},'counter':0,'unknown_create':False}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def send(self,value,kind='application/json'):
            data=value if isinstance(value,bytes) else json.dumps(value).encode()
            self.send_response(200);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(data)));self.end_headers()
            try:self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):pass
        def body(self):return self.rfile.read(int(self.headers.get('Content-Length',0)))
        def do_POST(self):
            data=self.body();state['calls'].append(('POST',self.path,self.headers.get('Authorization')))
            if self.path=='/api/v2/ocr/jobs':
                message=email.message_from_bytes(('Content-Type: '+self.headers['Content-Type']+'\r\n\r\n').encode()+data)
                parts={part.get_param('name',header='Content-Disposition'):part.get_payload(decode=True) for part in message.walk() if part.get_param('name',header='Content-Disposition')}
                state['counter']+=1;id=f'job-{state["counter"]}'
                state['jobs'][id]={'values':texts(parts['file']),'batch':parts['batchId'].decode(),'options':json.loads(parts['optionalPayload'])}
                self.send({'code':0,'data':{'jobId':id}})
            elif self.path=='/api/v4/file-urls/batch':
                payload=json.loads(data);state['counter']+=1;id=f'batch-{state["counter"]}'
                state['batches'][id]={'payload':payload,'uploaded':False,'values':[]}
                self.send({'code':0,'data':{'batch_id':id,'file_urls':[state['url']+'/signed/'+id]}})
            elif self.path.endswith('/text-embedding/text-embedding'):
                payload=json.loads(data);state['embedding']=payload;dim=payload['parameters']['dimension']
                self.send({'output':{'embeddings':[{'text_index':index,'embedding':[0.0]*index+[2.0]+[0.0]*(dim-index-1)} for index in reversed(range(len(payload['input']['texts'])))]}})
            elif self.path=='/v1/embeddings':
                payload=json.loads(data);state['embedding']=payload
                self.send({'data':[{'index':index,'embedding':[2.,0.,0.]} for index in reversed(range(len(payload['input'])))]})
            elif self.path=='/v1/chat/completions':
                if state.get('vision_statuses'):
                    self.send_response(state['vision_statuses'].pop(0))
                    self.send_header('Retry-After',str(state.get('retry_after',0)))
                    self.end_headers()
                    return
                state['vision']=json.loads(data);self.send({'choices':[{'message':{'content':'synthetic vision'}}]})
            else:self.send_error(404)
        def do_PUT(self):
            data=self.body();state['calls'].append(('PUT',self.path,self.headers.get('Authorization')))
            id=self.path.rsplit('/',1)[-1];state['batches'][id].update(values=texts(data),uploaded=True)
            self.send(b'')
        def do_GET(self):
            state['calls'].append(('GET',self.path,self.headers.get('Authorization')))
            if '/ocr/jobs/batch/' in self.path:
                batch=self.path.rsplit('/',1)[-1]
                self.send({'code':0,'data':{'extractResult':[{'jobId':id,'state':'done'} for id,job in state['jobs'].items() if job['batch']==batch]}})
            elif '/ocr/jobs/' in self.path:
                id=self.path.rsplit('/',1)[-1];self.send({'code':0,'data':{'state':'failed' if id in state.get('failed_jobs',set()) else 'pending' if state.get('pending') else 'done','resultUrl':{'jsonUrl':state['url']+'/paddle-result/'+id}}})
            elif self.path.startswith('/paddle-result/'):
                values=state['jobs'][self.path.rsplit('/',1)[-1]]['values']
                data={'result':{'layoutParsingResults':[{'markdown':{'text':text},'prunedResult':{'page_size':[200,100],'parsing_res_list':[{'block_label':'text','block_content':text,'block_bbox':[0,0,200,100]}]}} for text in values]}}
                self.send((json.dumps(data)+'\n').encode(),'application/x-ndjson')
            elif '/extract-results/batch/' in self.path:
                id=self.path.rsplit('/',1)[-1];batch=state['batches'][id];file=batch['payload']['files'][0]
                item={'data_id':file['data_id'],'state':'done' if batch['uploaded'] else 'waiting-file','full_zip_url':state['url']+'/zip/'+id}
                if batch['uploaded'] and state.get('pending'):item['state']='running'
                self.send({'code':0,'data':{'extract_result':[item]}})
            elif self.path.startswith('/zip/'):
                self.send(zip_result(state['batches'][self.path.rsplit('/',1)[-1]]['values'],new_mineru),'application/zip')
            else:self.send_error(404)
    http=ThreadingHTTPServer(('127.0.0.1',0),Handler);state['url']=f'http://127.0.0.1:{http.server_port}'
    thread=threading.Thread(target=http.serve_forever);thread.start()
    try:yield state
    finally:http.shutdown();thread.join(3);http.server_close()


def service(state,provider='paddleocr'):
    return {'id':provider,'name':'Synthetic','type':'embedding' if provider=='qwen' else 'ocr','provider':provider,
            'protocol':{'paddleocr':'paddleocr-api','mineru':'mineru-api','qwen':'dashscope','custom':'openai-compatible'}[provider],
            'model':{'paddleocr':'PP-StructureV3','mineru':'pipeline','qwen':'text-embedding-v4','custom':'test'}[provider],
            'base_url':state['url']+('/api/v4' if provider=='mineru' else '/api/v1' if provider=='qwen' else '/v1' if provider=='custom' else ''),'key_env':'NATIVE_TOKEN','region':'beijing'}


def business(pages=2):return {'parser':{'ocr_mode':'auto','language':'ch','enable_table':True,'enable_formula':False,'request_chunking':{'mode':'custom','pages_per_chunk':pages},'runtime':{'poll_interval':.001,'retries':0,'concurrency':1}}}


@pytest.mark.parametrize('provider',['paddleocr','mineru'])
def test_poll_budget_releases_slot_and_resumes_known_job(library,tmp_path,monkeypatch,provider):
    from src.model_access.concurrency import CloudSlots
    governor=CloudSlots(maximum=1)
    monkeypatch.setattr(protocols,'slots',governor)
    with server() as state:
        state['pending']=True
        settings=business(1);settings['parser']['runtime'].update(poll_timeout=.45,poll_interval=.1)
        model=service(state,provider);source=pdf(tmp_path/'poll-budget.pdf',1)
        waits=[];original_wait=protocols._wait
        def wait_for_poll(seconds,control,path):
            assert governor._active==0
            if not waits:
                with closing(protocols.CloudEmbedding(service(state,'qwen'),1024)) as embedder:
                    assert embedder.raw(['synthetic query'],query=True).shape==(1,1024)
            waits.append(seconds)
            original_wait(seconds,control,path)
        monkeypatch.setattr(protocols,'_wait',wait_for_poll)
        parser=protocols.create_parser(model,settings,library)
        try:
            with pytest.raises(ModelError,match='轮询已超时'):parser.ocr_file_page(source,1)
        finally:parser.close()
        with connect(library/LIB_DB_NAME) as conn:
            row=conn.execute('SELECT state,remote_id FROM parse_requests').fetchone()
            assert row['state']=='recoverable' and row['remote_id']
        assert waits
        before=sum(method=='POST' for method,_,_ in state['calls'])
        state['pending']=False
        resumed=protocols.create_parser(model,business(1),library)
        try:assert resumed.ocr_file_page(source,1).text=='Physical 1'
        finally:resumed.close()
        assert sum(method=='POST' for method,_,_ in state['calls'])==before


@pytest.mark.parametrize('statuses,retry_after,expected', [([429,503],0,'done'),([503,503,503],0,'failed'),([429],60,'failed')])
def test_business_vision_bounded_retries(library,tmp_path,statuses,retry_after,expected):
    with server() as state:
        state.update(vision_statuses=statuses.copy(),retry_after=retry_after)
        source=pdf(tmp_path/'vision-retry.pdf',1)
        settings=business();settings['parser']['runtime']['retries']=3
        parser=protocols.create_parser(service(state,'custom'),settings,library)
        try:
            if expected=='done':assert parser.ocr_file_page(source,1).text=='synthetic vision'
            else:
                with pytest.raises(protocols.ProtocolHTTPError):parser.ocr_file_page(source,1)
        finally:parser.close()
        assert len(state['calls'])==(len(statuses)+(expected=='done'))
        with connect(library/LIB_DB_NAME) as conn:
            assert conn.execute('SELECT state FROM parse_requests').fetchone()[0]==expected


def test_vision_cancel_during_rate_backoff_never_sends_the_next_post(library,tmp_path):
    from types import SimpleNamespace
    with server() as state:
        state.update(vision_statuses=[429],retry_after=1)
        source=pdf(tmp_path/'cancel-vision.pdf',1)
        settings=business();settings['parser']['runtime']['retries']=2
        cancel=threading.Event()
        def progress(original,phase,message):
            if phase=='rate_wait':cancel.set()
        parser=protocols.create_parser(service(state,'custom'),settings,library,
            control=lambda _:not cancel.is_set(),progress=SimpleNamespace(parser_event=progress))
        try:
            with pytest.raises(ProcessingCancelled):parser.ocr_file_page(source,1)
        finally:parser.close()
        assert len(state['calls'])==1
        with connect(library/LIB_DB_NAME) as conn:
            assert conn.execute('SELECT state FROM parse_requests').fetchone()[0]=='failed'


def test_selected_runs_split_actual_payload_and_paddle_success_cache_survives_new_scope(library,tmp_path):
    source=pdf(tmp_path/'source.pdf',5)
    with server() as state:
        model=service(state);parser=protocols.create_parser(model,business(),library)
        parser.configure_file(source,[1,3,4])
        try:
            assert parser.ocr_file_page(source,1).text=='Physical 1'
            parsed=parser.ocr_file_page(source,4)
            assert parsed.text=='Physical 4' and parsed.source['page_no']==4 and parsed.blocks[0]['bbox']==[0,0,1,1]
        finally:parser.close()
        assert sorted(job['values'] for job in state['jobs'].values())==[['Physical 1'],['Physical 3','Physical 4']]
        assert all(job['options']=={'useTableRecognition':True,'useFormulaRecognition':False} for job in state['jobs'].values())
        before=len([call for call in state['calls'] if call[0]=='POST'])
        parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[3])
        try:assert parser.ocr_file_page(source,3).text=='Physical 3'
        finally:parser.close()
        assert len([call for call in state['calls'] if call[0]=='POST'])==before
        assert all(auth is None for method,path,auth in state['calls'] if path.startswith('/paddle-result/'))
    with connect(library/LIB_DB_NAME) as conn:
        assert conn.execute("SELECT COUNT(*) FROM parse_requests WHERE state='done'").fetchone()[0]==2
        raw=''.join(row[0] or '' for row in conn.execute('SELECT remote_json FROM parse_requests'))
        assert 'synthetic-native-token' not in raw


@pytest.mark.parametrize('new_schema',[False,True])
def test_mineru_signed_upload_and_legacy_new_zip_schemas(library,tmp_path,new_schema):
    source=pdf(tmp_path/'mineru.pdf',3)
    with server(new_schema) as state:
        parser=protocols.create_parser(service(state,'mineru'),business(),library);parser.configure_file(source,[2,3])
        try:
            assert parser.ocr_file_page(source,2).text=='Physical 2'
            assert parser.ocr_file_page(source,3).blocks[0]['bbox']==[0,0,1,1]
        finally:parser.close()
        assert len([call for call in state['calls'] if call[0]=='POST'])==1
        assert all(auth is None for method,path,auth in state['calls'] if method=='PUT' or path.startswith('/zip/'))
        assert next(iter(state['batches'].values()))['values']==['Physical 2','Physical 3']


def test_qwen_native_request_and_query_document_types_and_custom_probe(library):
    with server() as state:
        raw=protocols.create_raw_embedder(service(state,'qwen'),64)
        values=raw.raw(['first','second'])
        assert values.shape==(2,64) and values[0,0]==1 and values[1,1]==1
        assert state['embedding']['parameters']=={'text_type':'document','dimension':64,'output_type':'dense'}
        raw.raw(['query'],query=True);assert state['embedding']['parameters']['text_type']=='query'
        model=service(state,'custom')|{'type':'embedding','legacy':{'parameters':{'query_prefix':'Q: ','document_prefix':'D: '}}}
        raw=protocols.create_raw_embedder(model,None)
        assert raw.raw(['text'],query=True).shape==(1,3) and raw.actual_dimension==3
        assert state['embedding']['input']==['Q: text'] and 'dimensions' not in state['embedding']


def test_paddle_unknown_creation_recovers_by_documented_batch_query_without_second_post(library,tmp_path,monkeypatch):
    source=pdf(tmp_path/'unknown.pdf',1)
    with server() as state:
        original=protocols.send_request;lost=True
        def request(method,url,**kwargs):
            nonlocal lost
            response=original(method,url,**kwargs)
            if method=='POST' and lost:
                lost=False;response.close();raise protocols.requests.ReadTimeout('synthetic lost creation response')
            return response
        monkeypatch.setattr(protocols,'send_request',request)
        model=service(state);parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[1])
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        with connect(library/LIB_DB_NAME) as conn:assert conn.execute('SELECT state FROM parse_requests').fetchone()[0]=='done'
        parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[1])
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        assert len([call for call in state['calls'] if call[0]=='POST'])==1
        assert any('/ocr/jobs/batch/' in path for method,path,auth in state['calls'])


def test_mineru_unknown_creation_is_never_reposted(library,tmp_path,monkeypatch):
    source=pdf(tmp_path/'unknown-mineru.pdf',1)
    calls=[]
    def request(*args,**kwargs):calls.append(args);raise protocols.requests.ReadTimeout('unknown')
    monkeypatch.setattr(protocols,'send_request',request)
    model=service({'url':'http://127.0.0.1:9999'},'mineru')
    for _ in range(3):
        parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[1])
        try:
            with pytest.raises(ModelError):parser.ocr_file_page(source,1)
        finally:parser.close()
    assert len(calls)==1


def test_splitter_preserves_selected_physical_pages_and_bytes(library,tmp_path):
    source=pdf(tmp_path/'split.pdf',7)
    assert source_pages(7,'2-3,6',requested=[1,2,3,4,5,6])==[2,3,6]
    parts=split_selected(source,tmp_path/'fragments',[2,3,6],max_pages=20,max_bytes=50_000_000)
    assert [part['source_pages'] for part in parts]==[[2,3],[6]]
    assert [texts(Path(part['path']).read_bytes()) for part in parts]==[['Physical 2','Physical 3'],['Physical 6']]
    with pytest.raises(ModelError,match='单页'):split_selected(source,tmp_path/'too-small',[1],max_bytes=1)


def test_mineru_archive_never_extracts_member_paths(library):
    body=zip_result(['safe'])
    result=protocols.mineru_results(body,[7],[[200,100]],'fixture')
    assert result['7']['text']=='safe' and not (library.parent/'ignored-path.txt').exists()


def test_cancelled_paddle_poll_resumes_known_remote_id_without_upload(library,tmp_path):
    import time
    source=pdf(tmp_path/'cancel-poll.pdf',1);cancel=threading.Event();errors=[]
    with server() as state:
        state['pending']=True;model=service(state)
        parser=protocols.create_parser(model,business(),library,control=lambda path:not cancel.is_set())
        parser.configure_file(source,[1])
        def run():
            try:parser.ocr_file_page(source,1)
            except BaseException as exc:errors.append(exc)
        thread=threading.Thread(target=run);thread.start()
        deadline=time.monotonic()+3
        while not any(method=='GET' and '/ocr/jobs/job-' in path for method,path,auth in state['calls']) and time.monotonic()<deadline:time.sleep(.01)
        cancel.set();thread.join(3);parser.close()
        assert not thread.is_alive() and isinstance(errors[0],ProcessingCancelled)
        with connect(library/LIB_DB_NAME) as conn:assert conn.execute('SELECT remote_id FROM parse_requests').fetchone()[0]
        state['pending']=False;parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[1])
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        assert len([call for call in state['calls'] if call[0]=='POST'])==1


@pytest.mark.parametrize('after_upload',[False,True])
def test_mineru_unknown_upload_recovers_same_batch_without_duplicate_creation(library,tmp_path,monkeypatch,after_upload):
    source=pdf(tmp_path/'upload-recovery.pdf',1)
    with server() as state:
        original=protocols.send_request;lost=True
        def request(method,url,**kwargs):
            nonlocal lost
            if method=='PUT' and lost:
                lost=False
                if after_upload:original(method,url,**kwargs).close()
                raise protocols.requests.ReadTimeout('synthetic uncertain signed PUT')
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        model=service(state,'mineru');parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[1])
        try:
            with pytest.raises(ModelError):parser.ocr_file_page(source,1)
        finally:parser.close()
        parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[1])
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        assert len([call for call in state['calls'] if call[0]=='POST'])==1
        assert len([call for call in state['calls'] if call[0]=='PUT'])==1


@pytest.mark.parametrize("model,prompt", [
    ("PaddlePaddle/PaddleOCR-VL-1.5", "OCR:"),
    ("paddlepaddle/paddleocr-vl", "OCR:"),
    ("deepseek-ai/DeepSeek-OCR", "Free OCR."),
])
def test_hosted_ocr_preset_single_image_prompt(library,tmp_path,model,prompt):
    source=pdf(tmp_path/'hosted.pdf',1)
    with server() as state:
        target=service(state,'custom') | {'model':model}
        parser=protocols.create_parser(target,business(),library)
        try:
            parser.configure_file(source,[1])
            assert parser.ocr_file_page(source,1).text=='synthetic vision'
        finally:parser.close()
        image, text = state['vision']['messages'][0]['content']
        assert image['image_url']['url'].startswith('data:image/png;base64,')
        assert text == {'type':'text', 'text':prompt}


def test_custom_vision_legacy_options_and_persistent_page_cache(library,tmp_path):
    source=pdf(tmp_path/'custom.pdf',1)
    with server() as state:
        model=service(state,'custom')|{'legacy':{'parameters':{'options':{'temperature':0.2,'max_tokens':1000}}}}
        for _ in range(2):
            parser=protocols.create_parser(model,business(),library);parser.configure_file(source,[1])
            try:assert parser.ocr_file_page(source,1).text=='synthetic vision'
            finally:parser.close()
        assert state['vision']['temperature']==.2 and state['vision']['max_tokens']==1000
        assert len([call for call in state['calls'] if call[0]=='POST'])==1


def test_mineru_content_list_coordinate_scale_and_invalid_coverage(library):
    def archive(value):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as file:file.writestr('doc_content_list.json',json.dumps(value))
        return stream.getvalue()
    values=[{'page_idx':0,'type':'text','text':'first','bbox':[100,200,900,800]}]
    result=protocols.mineru_results(archive(values),[8],[[200,100]],'fixture')
    assert result['8']['blocks'][0]['bbox']==[.1,.2,.9,.8]
    with pytest.raises(ModelError,match='全部页面'):protocols.mineru_results(archive(values),[8,9],[[200,100],[200,100]],'fixture')


def test_confirmed_failed_third_fragment_retries_only_that_fragment_in_new_run(library,tmp_path):
    source=pdf(tmp_path/'hundred.pdf',100)
    with server() as state:
        state['failed_jobs']={'job-3'};model=service(state);settings=business(pages=20)
        parser=protocols.create_parser(model,settings,library);parser.configure_file(source,range(1,101))
        try:
            for page in (1,21,61,81):assert parser.ocr_file_page(source,page).text==f'Physical {page}'
            with pytest.raises(protocols.RemoteTaskFailed):parser.ocr_file_page(source,41)
            with pytest.raises(protocols.RemoteTaskFailed):parser.ocr_file_page(source,42)
        finally:parser.close()
        assert len(state['jobs'])==5
        with connect(library/LIB_DB_NAME) as conn:
            assert conn.execute("SELECT COUNT(*) FROM parse_requests WHERE state='done'").fetchone()[0]==4
            failed=dict(conn.execute("SELECT * FROM parse_requests WHERE state='remote_failed'").fetchone())
        parser=protocols.create_parser(model,settings,library);parser.configure_file(source,range(1,101))
        try:assert parser.ocr_file_page(source,41).text=='Physical 41'
        finally:parser.close()
        assert len(state['jobs'])==6 and state['jobs']['job-6']['values']==[f'Physical {page}' for page in range(41,61)]
        with connect(library/LIB_DB_NAME) as conn:
            row=conn.execute('SELECT state,remote_id,remote_json FROM parse_requests WHERE id=?',(failed['id'],)).fetchone()
            assert row['state']=='done' and row['remote_id']=='job-6'
            assert json.loads(row['remote_json'])['previous_attempts'][0]['remote_id']=='job-3'


def test_parser_frozen_capabilities_survive_changed_table_and_resume(library,tmp_path,monkeypatch):
    from src.model_access import services
    source=pdf(tmp_path/'snapshot.pdf',3)
    with server() as state:
        model=service(state);frozen=services.service_capabilities(model)
        frozen['max_pages_per_request']=frozen['per_file_pages']=2
        frozen['recommended_pages_per_request']=2
        parser=protocols.create_parser(model,business(),library,frozen_capabilities=frozen)
        parser.configure_file(source,[1,2,3])
        try:
            for page in (1,2,3):assert parser.ocr_file_page(source,page).text==f'Physical {page}'
        finally:parser.close()
        def changed_table(value):
            return frozen|{'max_pages_per_request':1,'per_file_pages':1,'max_bytes':1}
        monkeypatch.setattr(services,'service_capabilities',changed_table)
        # A current connection test still reads today's table, even if a native
        # service dictionary happens to contain the previously resolved caps.
        current=protocols.create_parser(model|{'capabilities':frozen},business(),library)
        try:assert current.max_pages==1 and current.max_bytes==1
        finally:current.close()
        before=len(state['jobs'])
        resumed=protocols.create_parser(model,business(),library,frozen_capabilities=frozen)
        frozen['max_bytes']=1
        resumed.configure_file(source,[1,2,3])
        try:
            assert resumed.max_pages==2 and resumed.max_bytes==50_000_000
            for page in (1,2,3):assert resumed.ocr_file_page(source,page).text==f'Physical {page}'
        finally:resumed.close()
        assert len(state['jobs'])==before


def test_embedding_frozen_capabilities_keep_dimension_input_batch_and_runtime(library,monkeypatch):
    from src.model_access import services
    with server() as state:
        model=service(state,'qwen');frozen=services.service_capabilities(model)
        frozen['runtime_defaults']['timeout']=17
        frozen['runtime_defaults']['retries']=0
        changed=copy.deepcopy(frozen)
        changed.update(supported_dimensions=[128],default_dimension=128,max_input_tokens=32,max_batch=1)
        monkeypatch.setattr(services,'service_capabilities',lambda service:changed)
        with pytest.raises(ModelError,match='维度'):
            protocols.create_raw_embedder(model|{'capabilities':frozen},64)
        raw=protocols.create_raw_embedder(model,64,frozen_capabilities=frozen)
        frozen['supported_dimensions'].clear();frozen['max_input_tokens']=32
        assert raw.http.timeout==17 and raw.http.retries==0
        assert raw.max_input_tokens==8192 and raw.max_batch==10
        assert raw.raw(['first text longer than the changed input limit','second']).shape==(2,64)
        raw.close()


@pytest.mark.parametrize('caps',[
    {'max_pages_per_request':1001},
    {'max_pages_per_request':2,'per_file_pages':3},
    {'max_bytes':200_000_001},
    {'max_input_tokens':float('nan')},
    {'supported_dimensions':[True]},
    {'supported_dimensions':[64],'default_dimension':128},
    {'supported_languages':'ch'},
    {'supports_table':'true'},
    {'runtime_defaults':{'concurrency':1.5}},
    {'runtime_defaults':{'retries':4}},
])
def test_frozen_capabilities_reject_malformed_or_out_of_hard_range(library,caps):
    model=service({'url':'http://127.0.0.1:9999'},'qwen')
    with pytest.raises(ModelError,match='冻结能力'):
        protocols.create_raw_embedder(model,64,frozen_capabilities=caps)
