import copy
import json
import os
from pathlib import Path
import sqlite3
import numpy as np
import pytest
from src import processing as m
from test_desktop_service import service,plan,finish

@pytest.fixture(autouse=True)
def runtime(tmp_path,monkeypatch):monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))

def profile(kind='cloud'):
    p=m.default_profile();p['id']='test';p['name']='合成协议验收'
    p['vision']={'adapter':kind+'-vision','model':'synthetic-vision','base_url':'http://127.0.0.1:9999/v1','timeout':5}
    p['embedding']={'adapter':kind+'-embed','model':'synthetic-embed','base_url':'http://127.0.0.1:9999/v1','timeout':5,'dim':3,'max_tokens':64}
    return m.validate_profile(p)

class Response:
    def __init__(self,payload,status=200,headers=None):self.payload=payload;self.status_code=status;self.headers=headers or {}
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,_):yield json.dumps(self.payload).encode()

def test_http_vision_cloud_and_ollama_protocol_and_unknown_confidence(tmp_path,monkeypatch):
    image=tmp_path/'synthetic.png';image.write_bytes(b'synthetic image')
    calls=[]
    def post(url,**kwargs):
        calls.append((url,kwargs))
        if url.endswith('/api/show'):return Response({'capabilities':['vision','embedding']})
        return Response({'choices':[{'message':{'content':'完整合成转录'}}],'message':{'content':'完整合成转录'}})
    monkeypatch.setattr(m.requests,'post',post)
    for kind in ('cloud','ollama'):
        engine=m.create_vision(profile(kind)) if kind=='cloud' else m.create_raw_vision(profile(kind))
        result=engine.ocr_image(image)
        assert result.text=='完整合成转录' and result.conf is None
    assert calls[0][1]['json']['messages'][0]['content'][1]['image_url']['url'].startswith('data:image/png;base64,')
    assert calls[-1][1]['json']['stream'] is False and calls[-1][1]['json']['messages'][0]['images']
    assert calls[-1][1]['allow_redirects'] is False

def test_http_embedding_protocol_order_dimension_and_secret_errors(monkeypatch):
    p=profile();monkeypatch.setattr(m.requests,'post',lambda *a,**k:Response({'data':[{'index':1,'embedding':[0,1,0]},{'index':0,'embedding':[1,0,0]}]}))
    values=m.HTTPEmbedding(p['embedding']).raw(['甲','乙']);assert np.array_equal(values,[[1,0,0],[0,1,0]])
    monkeypatch.setattr(m.requests,'post',lambda *a,**k:Response({'data':[{'index':0,'embedding':[1,2]}]}))
    with pytest.raises(m.ModelError,match='维度'):m.HTTPEmbedding(p['embedding']).raw(['甲'])
    monkeypatch.setattr(m.requests,'post',lambda *a,**k:Response({'error':'SECRET-DO-NOT-LOG'},401))
    with pytest.raises(m.ModelError,match='认证失败') as caught:m.post(p['embedding'],'/embeddings',{})
    assert 'SECRET-DO-NOT-LOG' not in str(caught.value)
    for bad in ([[float('nan'),1,2]],[[0,0,0]],[[1,2]],[[1,2,3],[1,2,3]]):
        with pytest.raises(m.ModelError):m.validate_vectors(bad,1,3)

def test_ollama_capabilities_and_no_silent_truncation(tmp_path,monkeypatch):
    calls=[]
    def post(url,**k):
        calls.append((url,k['json']))
        return Response({'capabilities':['embedding']} if url.endswith('show') else {'embeddings':[[1,0,0]]})
    monkeypatch.setattr(m.requests,'post',post);p=profile('ollama')
    m.HTTPEmbedding(p['embedding']).raw(['合成文本']);assert calls[-1][1]['truncate'] is False
    image=tmp_path/'synthetic.png';image.write_bytes(b'synthetic')
    with pytest.raises(m.ModelError,match='视觉能力'):m.HTTPVision(p['vision']).ocr_image(image)

def test_full_chunk_tail_space_and_normalization():
    p=profile();seen=[]
    class Raw:
        def raw(self,texts,query=False):
            seen.extend(texts);return [[1,1 if '末尾' in text else 0,0] for text in texts]
        def close(self):pass
    engine=m.PageEmbedder(p['embedding'],Raw());text='前半部分'*900+'末尾重要信息'
    vector=engine.embed_passages([text])[0]
    assert ''.join(seen)==text and any('末尾' in chunk for chunk in seen)
    assert all(len(chunk.encode())<=48 for chunk in seen)
    assert np.linalg.norm(vector)==pytest.approx(1,abs=1e-6) and vector[1]>0
    changed=copy.deepcopy(p['embedding']);changed['dim']=4
    assert engine.name!=m.vector_space(changed) and engine.name.startswith('space-v2:')

def test_profile_config_registry_and_immutable_snapshots(tmp_path):
    p=profile();saved=m.save_profile(p);assert m.resolve_profile(saved['id'])==saved
    bad=copy.deepcopy(p);bad['vision']['api_key']='SENSITIVE'
    with pytest.raises(m.ModelError,match='明文密钥'):m.save_profile(bad)
    bad=copy.deepcopy(p);bad['vision']['adapter']='cloud-embed'
    with pytest.raises(m.ModelError,match='能力'):m.validate_profile(bad)
    assert m.requires_consent(p)
    changed=copy.deepcopy(p);changed['name']='后来修改';m.save_profile(changed)
    assert saved['name']=='合成协议验收'

@pytest.mark.skipif(os.name!='nt',reason='Windows DPAPI')
def test_credentials_protected_and_not_in_profiles(tmp_path):
    p=m.save_profile(profile(),{'vision':'synthetic-SECRET'});assert m.secret(p['vision'])=='synthetic-SECRET'
    raw=''.join(file.read_text('utf-8') for file in (tmp_path/'runtime').rglob('*') if file.is_file() and file.suffix in {'.json','.toml'})
    assert 'synthetic-SECRET' not in raw and 'api_key' not in json.dumps(m.public_profile(p))
    p2=m.save_profile(p,{'vision':'replacement-SECRET'});assert p2['vision']['key_ref']!=p['vision']['key_ref']
    assert m.secret(p['vision'])=='synthetic-SECRET'

def test_gui_remote_consent_embedding_failure_preserves_text(tmp_path,monkeypatch):
    desktop,tasks=service(tmp_path);source=tmp_path/'合成正文.txt';source.write_text('完整正文'*300,encoding='utf-8')
    preview=plan(desktop,tasks,[source]);p=profile();p['vectorize']=True;m.save_profile(p)
    assignment=[{'id':preview['units'][0]['id'],'title':'合成文献'}]
    with pytest.raises(ValueError,match='确认'):desktop.import_start(preview['id'],desktop.generation,assignment,'profile',{'profile_id':'test'})
    monkeypatch.setattr(m,'create_embedder',lambda p:(_ for _ in ()).throw(m.ModelError('合成向量错误')))
    desktop.import_start(preview['id'],desktop.generation,assignment,'profile',{'profile_id':'test','remote_confirmed':True})
    result=finish(tasks);assert result.state=='partial' and result.result['failed']==0
    assert result.result['failed_stages']==1 and source.is_file()
    with sqlite3.connect(desktop.root/'library.sqlite3') as conn:
        assert conn.execute('SELECT ocr_status,ocr_text FROM pages').fetchone()==('done','完整正文'*300)
        assert conn.execute('SELECT COUNT(*) FROM page_vectors').fetchone()[0]==0
        params=conn.execute('SELECT params FROM jobs ORDER BY id DESC').fetchone()[0]
        assert 'api_key' not in params and 'synthetic-SECRET' not in params

def test_complete_vectors_do_not_replace_legacy_space(tmp_path):
    desktop,tasks=service(tmp_path);source=tmp_path/'长文.txt';source.write_text('合成正文'*200+'尾部',encoding='utf-8');preview=plan(desktop,tasks,[source]);desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'长文'}],'text');finish(tasks)
    from src.db import connect
    from src.vectors import embed_missing
    from src import repo
    p=profile();seen=[]
    class Raw:
        def raw(self,texts,query=False):seen.extend(texts);return [[1,0,0] for _ in texts]
        def close(self):pass
    engine=m.PageEmbedder(p['embedding'],Raw());conn=connect(desktop.root/'library.sqlite3');page=conn.execute('SELECT id FROM pages').fetchone()[0]
    with conn:repo.set_page_vector(conn,page,'legacy',3,np.asarray([1,0,0],dtype=np.float32).tobytes(),400)
    conn.close();result=embed_missing(desktop.root,engine)
    assert result['truncated']==0 and ''.join(seen).endswith('尾部')
    with sqlite3.connect(desktop.root/'library.sqlite3') as conn:
        assert conn.execute('SELECT COUNT(*) FROM page_vectors').fetchone()[0]==2
        assert conn.execute('SELECT text_len FROM page_vectors WHERE model=?',(engine.name,)).fetchone()[0]>400

def test_cli_profile_import_uses_same_factory_and_partial_job(tmp_path,monkeypatch,capsys):
    from src import cli
    from argparse import Namespace
    desktop,tasks=service(tmp_path);root=desktop.root
    (root/'consume'/'合成.txt').write_text('正文保留',encoding='utf-8');p=profile();p['vectorize']=True;m.save_profile(p)
    class Vision:
        name='synthetic-vision'
        def ocr_image(self,path):raise AssertionError('TXT 不需要 OCR')
        def close(self):pass
    monkeypatch.setattr(m,'create_vision',lambda p:Vision())
    monkeypatch.setattr(m,'create_embedder',lambda p:(_ for _ in ()).throw(m.ModelError('合成模型加载失败')))
    args=Namespace(library=str(root),processing_profile='test',processing_config=None,allow_remote=True,dry_run=False,engine='ppocr',device='auto',workers=1,embed=False,time_scan=False)
    with pytest.raises(SystemExit) as exc:cli.cmd_ingest(args)
    assert exc.value.code==2
    with sqlite3.connect(root/'library.sqlite3') as conn:
        assert conn.execute('SELECT status FROM jobs ORDER BY id DESC').fetchone()[0]=='partial'
        assert conn.execute('SELECT ocr_text FROM pages').fetchone()[0]=='正文保留'

def test_new_settings_can_be_saved_without_changing_live_library(tmp_path):
    desktop,tasks=service(tmp_path);tasks.start_probe()
    from gui.tasks import TaskBusyError
    assert desktop.save_model(profile())['id']=='test'
    with pytest.raises(TaskBusyError):desktop.open(str(tmp_path/'other'))
    tasks.cancel_and_wait()


def test_cloud_pool_uses_role_concurrency_and_closes_exactly_once(monkeypatch):
    p=profile();p['workers']=9;p['vision']['concurrency']=3;created=[]
    class Engine:
        closed=0
        def close(self):self.closed+=1
    def factory(_):engine=Engine();created.append(engine);return engine
    monkeypatch.setattr(m,'create_vision',factory)
    pool=m.create_vision_pool(p)
    assert len(pool)==3 and len({id(e) for e in pool})==3
    m.close_vision_pool(pool+pool);assert all(e.closed==1 for e in created)
    with pytest.raises(m.ModelError,match='本地模型已暂停'):m.create_vision_pool(m.default_profile())


def test_embedding_concurrency_batch_validation_order_and_cancellation():
    import threading,time
    p=profile()['embedding'];p.update(batch_size=1,concurrency=3)
    text='甲'*200+'末尾';seen=[];lock=threading.Lock();running=0;peak=0
    class Raw:
        def raw(self,parts,query=False):
            nonlocal running,peak
            with lock:running+=1;peak=max(peak,running);seen.extend(parts)
            time.sleep(.01)
            with lock:running-=1
            return [[1,1 if '末尾' in part else 0,0] for part in parts]
    engine=m.PageEmbedder(p,Raw());vector=engine.embed_passages([text])[0]
    assert peak==3 and len(seen)==len(m.chunks(text,64)) and vector[1]>0
    engine.set_cancel(lambda:True)
    with pytest.raises(m.ProcessingCancelled):engine.embed_passages([text])


def test_explicit_embedding_gpu_never_silently_falls_back(monkeypatch):
    import onnxruntime
    monkeypatch.setattr(onnxruntime,'get_available_providers',lambda:['CPUExecutionProvider'])
    p=m.default_profile()['embedding'];p['device']='gpu'
    with pytest.raises(m.ModelError,match='CUDAExecutionProvider'):m.LocalEmbedding(p)


@pytest.mark.parametrize('retries',[0,1,3])
def test_cloud_http_request_budget_is_one_plus_retries(monkeypatch,retries):
    calls=[];delays=[];settings=profile()['embedding']|{'retries':retries}
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or Response({},503)))
    monkeypatch.setattr(m,'_wait_http_retry',lambda delay,control:delays.append(delay))
    with pytest.raises(m.ModelError,match='503'):m.HTTPEmbedding(settings).raw(['fixture'])
    assert len(calls)==retries+1 and delays==[2**attempt for attempt in range(retries)]


@pytest.mark.parametrize('status',[429,500,502,503,504])
def test_cloud_http_recoverable_status_honors_retry_after(monkeypatch,status):
    calls=[];delays=[];settings=profile()['embedding']|{'retries':1}
    def request(*a,**kw):
        calls.append(kw)
        return Response({},status,{'Retry-After':'2'}) if len(calls)==1 else Response({'data':[{'index':0,'embedding':[1,0,0]}]})
    monkeypatch.setattr(m.requests,'post',request)
    monkeypatch.setattr(m,'_wait_http_retry',lambda delay,control:delays.append(delay))
    assert np.array_equal(m.HTTPEmbedding(settings).raw(['fixture']),[[1,0,0]])
    assert len(calls)==2 and delays==[2]


@pytest.mark.parametrize('exception',[m.requests.ConnectTimeout,m.requests.ReadTimeout,m.requests.ConnectionError])
def test_cloud_transmission_failures_use_configured_retry_budget(monkeypatch,exception):
    calls=[];settings=profile()['embedding']|{'retries':1}
    def request(*a,**kw):
        calls.append(kw)
        if len(calls)==1:raise exception('PRIVATE TRANSPORT MESSAGE')
        return Response({'data':[{'index':0,'embedding':[1,0,0]}]})
    monkeypatch.setattr(m.requests,'post',request)
    monkeypatch.setattr(m,'_wait_http_retry',lambda *a:None)
    assert m.HTTPEmbedding(settings).raw(['fixture']).shape==(1,3) and len(calls)==2


@pytest.mark.parametrize('status',[400,401,403,404,413,422])
def test_cloud_permanent_http_errors_are_not_retried(monkeypatch,status):
    calls=[];settings=profile()['embedding']|{'retries':3}
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or Response({'error':'PRIVATE BODY'},status)))
    with pytest.raises(m.ModelError) as caught:m.HTTPEmbedding(settings).raw(['fixture'])
    assert len(calls)==1 and 'PRIVATE BODY' not in str(caught.value)


def test_cloud_format_truncation_and_dimension_errors_are_not_retried(tmp_path,monkeypatch):
    calls=[];p=profile();p['vision']['retries']=3;p['embedding']['retries']=3
    class Invalid(Response):
        def iter_content(self,_):yield b'PRIVATE NOT JSON'
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or Invalid({})))
    with pytest.raises(m.ModelError,match='JSON'):m.HTTPEmbedding(p['embedding']).raw(['fixture'])
    assert len(calls)==1
    calls.clear();image=tmp_path/'fixture.png';image.write_bytes(b'synthetic')
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or Response({'choices':[{'finish_reason':'length','message':{'content':'partial'}}]})))
    with pytest.raises(m.ModelError,match='截断'):m.HTTPVision(p['vision']).ocr_image(image)
    assert len(calls)==1
    calls.clear()
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or Response({'data':[{'index':0,'embedding':[1,0]}]})))
    with pytest.raises(m.ModelError,match='配置 dim=3，实际 dim=2'):m.HTTPEmbedding(p['embedding']).raw(['fixture'])
    assert len(calls)==1


def test_cloud_retry_wait_is_cancellable_without_a_new_request(monkeypatch):
    import threading
    entered=threading.Event();cancel=threading.Event();calls=[];errors=[]
    original=m._wait_http_retry
    def wait(delay,control):entered.set();return original(delay,control)
    monkeypatch.setattr(m,'_wait_http_retry',wait)
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or Response({},429,{'Retry-After':'30'})))
    raw=m.HTTPEmbedding(profile()['embedding']|{'retries':3});raw.set_control(lambda:not cancel.is_set())
    def run():
        try:raw.raw(['fixture'])
        except BaseException as exc:errors.append(exc)
    thread=threading.Thread(target=run);thread.start()
    try:
        assert entered.wait(2)
        cancel.set();thread.join(2)
        assert not thread.is_alive() and len(calls)==1 and isinstance(errors[0],m.ProcessingCancelled)
    finally:cancel.set();thread.join(2)


def test_cloud_cancel_during_response_read_is_not_retried(monkeypatch):
    cancel=False;calls=[]
    class CancelResponse(Response):
        def iter_content(self,_):
            nonlocal cancel
            yield b'{"data":'
            cancel=True
            yield b'[]}'
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or CancelResponse({})))
    raw=m.HTTPEmbedding(profile()['embedding']|{'retries':3});raw.set_control(lambda:not cancel)
    with pytest.raises(m.ProcessingCancelled):raw.raw(['fixture'])
    assert len(calls)==1


def test_cloud_core_defaults_and_legacy_workers_normalization():
    p=m.validate_profile({'workers':3,'ocr':{'name':'我的 OCR','provider':'custom-vendor','base_url':'https://example.invalid/v1','model':'vision'},'embedding':{'provider':'custom-vendor','base_url':'https://example.invalid/v1','model':'embed','dim':1024}})
    assert p['vision']['adapter']=='openai-vision' and p['vision']['provider']=='custom-vendor'
    assert p['vision']['concurrency']==p['workers']==3 and p['embedding']['concurrency']==1
    assert p['vision']['timeout']==p['embedding']['timeout']==120
    assert p['vision']['retries']==p['embedding']['retries']==0
    changed=copy.deepcopy(p);changed['vision']['concurrency']=2
    assert m.validate_profile(changed)['workers']==2
    changed=copy.deepcopy(p);changed['vision']['retries']=True
    with pytest.raises(m.ModelError,match='retries'):m.validate_profile(changed)
    with pytest.raises(m.ModelError,match='dim'):m.validate_profile({'embedding':{'provider':'custom','base_url':'https://example.invalid/v1','model':'embed'}})


def test_local_generic_entrypoints_pause_without_loading_but_mixed_cloud_role_can_run(monkeypatch):
    local=m.default_profile()
    monkeypatch.setattr(m,'create_raw_vision',lambda *a,**kw:pytest.fail('paused local role must not load'))
    for factory in (m.create_vision,m.create_vision_pool,m.create_embedder):
        with pytest.raises(m.ModelError,match='本地模型已暂停'):factory(local)
    assert not m.profile_available(local)[0]
    mixed=copy.deepcopy(local);mixed['embedding']=profile()['embedding']
    public=m.public_profile(mixed)
    assert not public['paused'] and public['role_paused']=={'vision':True,'embedding':False}
    assert m.profile_available(mixed,['embedding'])[0] and not m.profile_available(mixed,['vision'])[0]
    assert isinstance(m.create_embedder(mixed).raw_provider,m.HTTPEmbedding)


def test_model_connection_probe_uses_configured_roles_actual_dimension_and_cancellation(monkeypatch):
    p=profile();p.pop('vision');calls=[]
    monkeypatch.setattr(m.requests,'post',lambda *a,**kw:(calls.append(kw) or Response({'data':[{'index':0,'embedding':[1,0,0]}]})))
    result=m.test_profile(p)
    assert result['embedding']['dim']==3 and 'vision' not in result and len(calls)==1
    import threading
    cancel=threading.Event();cancel.set();calls.clear()
    assert m.test_profile(p,cancel=cancel)['cancelled'] is True and not calls
