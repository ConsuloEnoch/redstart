"""Business input budgets freeze both chunk recipes and HTTP safety limits."""
import copy
import json

import pytest

from src import business_pipeline as pipeline, chunk_index
from src.db import LIB_DB_NAME, connect, init_library
from src.model_access import business, services
from src.model_access.contracts import ModelError
from src.model_access import cloud_protocols
from src.textnorm import normalize
from test_chunk_index import Raw, add_text
from test_cloud_protocols import server as synthetic_server


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    root=tmp_path/'library';conn,_=init_library(root);conn.close()
    return root


def saved_model(maximum=512,prefix='',base='https://synthetic.invalid/v1'):
    value={'id':'budget-model','name':'Synthetic budget model','type':'embedding',
           'provider':'custom','protocol':'openai-compatible','model':'synthetic',
           'base_url':base,'capabilities':{'max_input_tokens':maximum}}
    if prefix:value['legacy']={'parameters':{'document_prefix':prefix,'query_prefix':'Q: '}}
    model=services.save_service(value)
    return services.record_test_result(model['id'],{'success':True,'actual_dim':3})


def config(model,budget=None,mode='auto',size=800,overlap=100):
    return {'parser':{'enabled':False},'embedding':{'enabled':True,'model_id':model['id'],
        'dimension':3,'max_input_tokens':budget,'text_chunking':{'mode':mode,'size':size,'overlap':overlap}}}


def resolve(model,**kwargs):
    return business.resolve_ingestion_config(config(model,**kwargs),needs_parser=False)


def test_new_default_and_validator_preserve_auto_until_model_resolution(library):
    default=business.default_ingestion_config()['embedding']
    assert default['max_input_tokens'] is None
    assert default['text_chunking']=={'mode':'auto','size':124,'overlap':15}
    manual={'embedding':{'text_chunking':{'mode':'auto','size':37,'overlap':4}}}
    assert business.validate_ingestion_config(manual)['embedding']['text_chunking']==manual['embedding']['text_chunking']
    balanced=business.validate_ingestion_config({'embedding':{'text_chunking':{'mode':'balanced','size':37,'overlap':4}}})
    assert balanced['embedding']['text_chunking']=={'mode':'balanced','size':800,'overlap':100}


@pytest.mark.parametrize('budget',[True,False,0,31,128001,64.0,'64'])
def test_business_budget_requires_bounded_integer_or_null(library,budget):
    with pytest.raises(ModelError,match='输入预算'):
        business.validate_ingestion_config({'embedding':{'max_input_tokens':budget}})


@pytest.mark.parametrize('budget,prefix,expected',[
    (None,'',{'mode':'auto','size':124,'overlap':15}),
    (32,'',{'mode':'auto','size':4,'overlap':0}),
    (64,'',{'mode':'auto','size':12,'overlap':1}),
    (128,'文档：',{'mode':'auto','size':25,'overlap':3}),
])
def test_resolve_freezes_effective_budget_prefix_and_auto_recipe(library,budget,prefix,expected):
    model=saved_model(prefix=prefix)
    original=config(model,budget=budget)
    snapshot=business.resolve_ingestion_config(original,needs_parser=False)
    settings=snapshot['config']['embedding'];effective=snapshot['effective']['embedding']
    assert original['embedding']['text_chunking']=={'mode':'auto','size':800,'overlap':100}
    assert settings['max_input_tokens']==budget and settings['text_chunking']==expected
    assert effective['max_input_tokens']==(budget or 512) and effective['text_chunking']==expected
    assert business.validate_ingestion_config(snapshot['config'])==snapshot['config']


def test_native_large_budget_caps_auto_at_balanced_size(library):
    model=services.save_service({'id':'native','name':'Native','type':'embedding','provider':'Any brand',
        'protocol':'dashscope','model':'text-embedding-v4','base_url':'https://synthetic.invalid/api/v1'})
    snapshot=business.resolve_ingestion_config({'parser':{'enabled':False},'embedding':{'enabled':True,'model_id':model['id']}},needs_parser=False)
    assert snapshot['config']['embedding']['text_chunking']=={'mode':'auto','size':800,'overlap':100}
    assert snapshot['effective']['embedding']['max_input_tokens']==8192


def test_budget_and_prefix_errors_precede_acceptance(library):
    model=saved_model(maximum=64,prefix='P'*45)
    with pytest.raises(ModelError,match='上限'):resolve(model,budget=65)
    with pytest.raises(ModelError,match='前缀'):resolve(model,budget=64)
    with connect(library/LIB_DB_NAME) as conn:
        assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM library_ingestion_defaults').fetchone()[0]==0


@pytest.mark.parametrize('mode',['balanced','custom'])
def test_legacy_modes_keep_character_recipe_with_smaller_input_budget(library,mode):
    model=saved_model()
    snapshot=resolve(model,budget=64,mode=mode,size=50,overlap=7)
    recipe=snapshot['config']['embedding']['text_chunking']
    assert recipe==({'mode':'balanced','size':800,'overlap':100} if mode=='balanced' else {'mode':'custom','size':50,'overlap':7})
    embedder=chunk_index.ChunkEmbedder(snapshot['services']['embedding'],snapshot['config']['embedding'],raw=Raw())
    assert embedder.max_tokens==64
    chunks=chunk_index.make_chunks([{'id':1,'ocr_text':'繁體正文'*40}],size=recipe['size'],overlap=recipe['overlap'],max_tokens=embedder.document_budget)
    assert len(chunks)>1
    assert all(len(normalize(row['text']).encode())+16<=64 for row in chunks)


def test_new_query_instructions_and_custom_budget_apply_to_the_selected_role(library):
    with synthetic_server() as state:
        base = state["url"] + "/v1"
        model = saved_model(maximum=8192, base=base)
        original = pipeline.make_embedder(resolve(model))
        old_space = original.name
        original.close()
        model = services.save_service(dict(model, query_prefix="问题：\n", document_prefix="证据： "))
        model = services.record_test_result(model["id"], {"success": True, "actual_dim": 3})
        snapshot = resolve(model)
        assert snapshot["effective"]["embedding"]["text_chunking"]["size"] == 800
        embedder = pipeline.make_embedder(snapshot)
        try:
            assert old_space != embedder.name
            embedder.embed_query("合成查询")
            assert state["embedding"]["input"] == ["问题：\n合成查询"]
            embedder.embed_passages(["文献"])
            assert state["embedding"]["input"] == ["证据： 文献"]
        finally:
            embedder.close()
        with pytest.raises(ModelError, match="前缀"):
            services.validate_service(dict(model, query_prefix="超" * 4097))


def test_narrowed_budget_reaches_real_http_driver_and_rejects_before_request(library):
    with synthetic_server() as state:
        model=saved_model(maximum=512,prefix='D: ',base=state['url']+'/v1')
        snapshot=resolve(model,budget=64)
        embedder=pipeline.make_embedder(snapshot)
        try:
            assert embedder.raw_provider.max_input_tokens==64 and embedder.document_budget==61
            assert embedder.embed_passages(['合成正文']).shape==(1,3)
            before=len(state['calls'])
            with pytest.raises(ModelError,match='输入预算'):embedder.embed_passages(['x'*46])
            with pytest.raises(ModelError,match='查询超出'):embedder.embed_query('x'*46)
            with pytest.raises(ModelError,match='输入上限'):embedder.raw_provider.raw(['x'*46])
            assert len(state['calls'])==before
            assert state['embedding']['input']==['D: 合成正文']
        finally:embedder.close()
        assert snapshot['services']['embedding']['capabilities']['max_input_tokens']==512


def test_auto_budget_keeps_exact_cross_page_spans_and_selected_scope(library):
    fid=add_text(library,'甲'*20+'\f'+'乙'*20+'\f禁止发送的页\f'+'丙'*20)
    model=saved_model();snapshot=resolve(model,budget=128)
    raw=Raw();embedder=chunk_index.ChunkEmbedder(snapshot['services']['embedding'],snapshot['config']['embedding'],raw=raw)
    result=chunk_index.embed_missing(library,embedder,page_selection={fid:[1,2,4]})
    assert result['embedded']>=3 and not result['failed_chunks']
    assert all('禁止' not in value and len(value.encode())+16<=128 for value in raw.calls)
    with connect(library/LIB_DB_NAME) as conn:
        spans=conn.execute('''SELECT s.*,p.page_no,p.ocr_text,c.text FROM chunk_spans s
            JOIN pages p ON p.id=s.page_id JOIN text_chunks c ON c.id=s.chunk_id''').fetchall()
        assert {row['page_no'] for row in spans}=={1,2,4}
        assert conn.execute('SELECT MAX(n) FROM (SELECT COUNT(*) n FROM chunk_spans GROUP BY chunk_id)').fetchone()[0]==2
        for row in spans:assert row['text'][row['chunk_start']:row['chunk_end']]==row['ocr_text'][row['page_start']:row['page_end']]
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==3


def test_old_spaces_remain_identical_while_budget_and_auto_strategy_are_semantic():
    service={'provider':'custom','protocol':'openai-compatible','model':'synthetic',
             'base_url':'https://synthetic.invalid/v1','capabilities':{'max_input_tokens':8192}}
    custom={'mode':'custom','size':20,'overlap':5};balanced={'mode':'balanced','size':800,'overlap':100}
    # Captured before adding role budgets and automatic text chunking.
    assert chunk_index.space_id(service,3,custom)=='space-v3:openai-compatible:synthetic:3:7a4c1c4acedd3ead818b0293'
    assert chunk_index.space_id(service,3,balanced)=='space-v3:openai-compatible:synthetic:3:b8dafbbbc95b4e968b0f9df6'
    assert chunk_index.space_id(service,3,custom,None)==chunk_index.space_id(service,3,custom,8192)
    assert chunk_index.space_id(service,3,custom,64)!=chunk_index.space_id(service,3,custom)
    assert chunk_index.space_id(service,3,balanced|{'mode':'auto'})!=chunk_index.space_id(service,3,balanced)


@pytest.mark.parametrize('provider,protocol',[
    ('custom','openai-compatible'),('qwen','dashscope'),('paddleocr','paddleocr-api'),('mineru','mineru-api'),
])
def test_provider_brand_does_not_change_space(provider,protocol):
    service={'provider':provider,'protocol':protocol,'model':'synthetic','base_url':'https://synthetic.invalid',
             'capabilities':{'max_input_tokens':512}}
    recipe={'mode':'custom','size':20,'overlap':2}
    expected=chunk_index.space_id(service,3,recipe)
    assert chunk_index.space_id(service|{'provider':'任意品牌'},3,recipe)==expected
    legacy=copy.deepcopy(service);legacy.pop('protocol')
    assert chunk_index.space_id(legacy,3,recipe)==expected


def test_accepted_budget_is_frozen_remembered_and_kept_when_embedding_is_off(library,monkeypatch):
    model=saved_model();snapshot=resolve(model,budget=64)
    with connect(library/LIB_DB_NAME) as conn:job=pipeline.accept_job(conn,'embed',snapshot)
    with connect(library/LIB_DB_NAME) as conn:before=business.load_library_defaults(conn)
    assert before['index_config']['max_input_tokens']==64
    assert before['config']['embedding']['text_chunking']=={'mode':'auto','size':12,'overlap':1}
    cap=copy.deepcopy(snapshot['services']['embedding']['capabilities']);cap['max_input_tokens']=1024
    monkeypatch.setattr(services,'service_capabilities',lambda value:copy.deepcopy(cap))
    frozen,params=pipeline.load_job_snapshot(library,job)
    engine=pipeline.make_embedder(frozen)
    try:
        assert engine.max_tokens==64 and engine.raw_provider.max_input_tokens==64
        assert engine.business['text_chunking']=={'mode':'auto','size':12,'overlap':1}
        assert engine.name==before['index_space_id']
    finally:engine.close()
    current=pipeline.current_embedder(library)
    try:assert current.max_tokens==64 and current.name==before['index_space_id']
    finally:current.close()
    with connect(library/LIB_DB_NAME) as conn:
        with conn:business.save_library_defaults(conn,{'embedding':{'enabled':False}})
        after=business.load_library_defaults(conn)
    assert after['index_config']==before['index_config'] and after['index_space_id']==before['index_space_id']


def test_old_snapshot_and_index_without_role_budget_still_open(library,monkeypatch):
    add_text(library,'已有的第一页正文\f已有的第二页正文')
    model=saved_model();snapshot=resolve(model,mode='balanced')
    snapshot['config']['embedding'].pop('max_input_tokens')
    expected=chunk_index.space_id(snapshot['services']['embedding'],3,snapshot['config']['embedding']['text_chunking'])
    original=chunk_index.ChunkEmbedder(snapshot['services']['embedding'],snapshot['config']['embedding'],raw=Raw())
    assert chunk_index.embed_missing(library,original)['embedded']==1
    with connect(library/LIB_DB_NAME) as conn:
        job=pipeline.accept_job(conn,'embed',snapshot)
        index={key:snapshot['config']['embedding'][key] for key in ('model_id','dimension','text_chunking')}
        conn.execute('UPDATE library_ingestion_defaults SET index_config_json=?',(json.dumps(index),))
    frozen,_=pipeline.load_job_snapshot(library,job)
    assert 'max_input_tokens' not in frozen['config']['embedding']
    raw=Raw()
    monkeypatch.setattr(cloud_protocols,'create_raw_embedder',lambda *args,**kwargs:raw)
    engine=pipeline.make_embedder(frozen)
    try:
        assert engine.name==expected and engine.max_tokens==512
        assert chunk_index.embed_missing(library,engine)['embedded']==0 and not raw.calls
    finally:engine.close()
    current=pipeline.current_embedder(library)
    try:assert current.name==expected and current.max_tokens==512
    finally:current.close()
    with connect(library/LIB_DB_NAME) as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]==1
        assert chunk_index.coverage(conn,expected)['vectorized_pages']==2
