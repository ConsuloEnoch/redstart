"""Runtime contracts with synthetic SDKs and isolated model/cache directories."""
import copy
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from src import processing as m
from src.model_access.contracts import Capabilities, ParseResult
from src.model_access.normalizers import normalize_result
from src.model_access.registry import is_file_parser, public_descriptors


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))


def test_runtime_inheritance_and_deployment_is_independent_of_http_protocol(tmp_path):
    p=m.validate_profile({'schema_version':2,'runtime':{'python':str(Path(sys.executable)),'device':'cpu'},
        'ocr':{'adapter':'openai-compatible','deployment':'local','transport':'http','model':'local-vlm','base_url':'http://127.0.0.1:1234/v1'}})
    assert p['vision']['adapter']=='openai-vision' and p['vision']['deployment']=='local'
    assert not m.requires_consent(p) and m.profile_available(p,[])[0]
    assert not m.profile_available(p,['embedding'])[0]
    remote=copy.deepcopy(p);remote['vision']['deployment']='cloud'
    assert m.requires_consent(remote) and not m.requires_consent(remote,[])
    with pytest.raises(m.ModelError,match='本地'):
        m.validate_profile({'ocr':{'adapter':'paddleocr','deployment':'cloud','model':'ppocr'}})
    with pytest.raises(m.ModelError,match='options'):
        m.validate_profile({'embedding':{'adapter':'fastembed','model':'bad','options':{'import':'arbitrary.py'}}})


def test_capability_descriptors_drive_factory_and_file_routing(monkeypatch):
    p=m.validate_profile({'ocr':{'adapter':'ollama','deployment':'local','model':'vision','base_url':'http://localhost:11434'}})
    monkeypatch.setattr('src.model_runtime.ModelWorker',lambda *a:pytest.fail('HTTP must not start Python worker'))
    engine=m.create_raw_vision(p)
    assert engine.capabilities.parse_image and not is_file_parser(engine)
    with pytest.raises(m.ModelError,match='本地模型已暂停'):m.create_vision(p)
    info=public_descriptors()
    assert info['file-vision']['capabilities']['file_pages'] and info['sentence-transformers']['execution']=='python'
    assert not any(item['kind']=='ollama' for item in info.values())
    assert 'cloud-embed' not in info


def test_fastembed_honors_model_dimension_and_offline(tmp_path,monkeypatch):
    calls=[]
    class TextEmbedding:
        @classmethod
        def list_supported_models(cls):return [{'model':'fixture/second','dim':3}]
        def __init__(self,**kwargs):
            calls.append(kwargs);self.model=SimpleNamespace(_model_dir=tmp_path/'weights')
        def passage_embed(self,texts):return [[1,0,0] for _ in texts]
        def query_embed(self,texts):return [[0,1,0] for _ in texts]
    monkeypatch.setitem(sys.modules,'fastembed',SimpleNamespace(TextEmbedding=TextEmbedding))
    monkeypatch.setitem(sys.modules,'onnxruntime',SimpleNamespace(get_available_providers=lambda:['CPUExecutionProvider']))
    p=m.validate_profile({'embedding':{'adapter':'fastembed','model':'fixture/second','dim':3,'max_tokens':64,'cache_dir':str(tmp_path/'cache'),'device':'cpu'}})
    raw=m.create_raw_embedder(p['embedding'],worker=False)
    assert calls[0]['model_name']=='fixture/second' and calls[0]['local_files_only'] is True
    assert np.array_equal(raw.raw(['text'],query=True),[[0,1,0]])
    changed=copy.deepcopy(p['embedding']);changed['dim']=4
    with pytest.raises(m.ModelError,match='实际维度'):m.LocalEmbedding(changed)
    changed['model']='unknown'
    with pytest.raises(m.ModelError,match='不支持'):m.LocalEmbedding(changed)
    original=importlib.metadata.version
    monkeypatch.setattr(importlib.metadata,'version',lambda name:'0.7.0' if name=='fastembed' else original(name))
    with pytest.raises(m.ModelError,match='0.4.2'):m.LocalEmbedding(p['embedding'])


def st_directory(root):
    root.mkdir()
    (root/'modules.json').write_text(json.dumps([{'idx':0,'name':'0','path':'','type':'sentence_transformers.models.Transformer'}]),'utf-8')
    for name in ('config.json','tokenizer_config.json'):(root/name).write_text('{}','utf-8')
    (root/'model.safetensors').write_bytes(b'synthetic torch weights')
    return root


def test_sentencepiece_and_external_weight_files_change_space(tmp_path):
    directory=st_directory(tmp_path/'st-fingerprint')
    settings={'adapter':'sentence-transformers','model':'fixture/st','model_dir':str(directory),'dim':3,'max_tokens':64}
    before=m.vector_space(settings)
    (directory/'tokenizer.model').write_bytes(b'tokenizer-version-one')
    tokenizer_space=m.vector_space(settings)
    assert tokenizer_space!=before
    stat=(directory/'tokenizer.model').stat()
    (directory/'tokenizer.model').write_bytes(b'tokenizer-version-two')
    # NTFS may give adjacent equal-length writes the same update timestamp.
    # Advance the metadata signal used by the file digest cache deterministically.
    os.utime(directory/'tokenizer.model',ns=(stat.st_atime_ns,stat.st_mtime_ns+1_000_000_000))
    assert m.vector_space(settings)!=tokenizer_space
    before_data=m.vector_space(settings)
    (directory/'model.onnx.data').write_bytes(b'external-onnx-weights')
    assert m.vector_space(settings)!=before_data


def test_prompt_name_and_explicit_prompt_are_mutually_exclusive(tmp_path):
    directory=st_directory(tmp_path/'st-prompt')
    with pytest.raises(m.ModelError,match='只能填写一个'):
        m.validate_profile({'embedding':{'adapter':'sentence-transformers','model':'fixture/st','model_dir':str(directory),'dim':3,'max_tokens':64,'options':{'query_prompt':'short','query_prompt_name':'long'}}})


def test_sentence_transformers_full_directory_torch_and_query_document_routes(tmp_path,monkeypatch):
    calls=[]
    class Model:
        max_seq_length=64
        prompts={'q':'question: ','d':'document: '}
        def __init__(self,path,**kwargs):calls.append(('init',path,kwargs))
        def get_sentence_embedding_dimension(self):return 3
        def encode(self,*args,**kwargs):pytest.fail('new SDK should use explicit task encoders')
        def encode_query(self,texts,**kwargs):calls.append(('query',list(texts),kwargs));return [[0,1,0] for _ in texts]
        def encode_document(self,texts,**kwargs):calls.append(('document',list(texts),kwargs));return [[1,0,0] for _ in texts]
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:False)))
    monkeypatch.setitem(sys.modules,'sentence_transformers',SimpleNamespace(SentenceTransformer=Model))
    directory=st_directory(tmp_path/'st')
    p=m.validate_profile({'embedding':{'adapter':'sentence-transformers','model':'fixture/st','model_dir':str(directory),'dim':3,'max_tokens':64,'query_prefix':'query: ','document_prefix':'passage: ','options':{'query_prompt_name':'q','document_prompt_name':'d'},'cache_dir':str(tmp_path/'cache')}})
    engine=m.PageEmbedder(p['embedding'],m.create_raw_embedder(p['embedding'],worker=False))
    assert engine.embed_query('question')[1]==1 and engine.embed_documents(['long document'*30])[0][0]==1
    init=calls[0][2]
    assert init['backend']=='torch' and init['trust_remote_code'] is False and init['local_files_only'] is True
    assert calls[1][1]==['query: question'] and calls[1][2]['prompt_name']=='q'
    assert all(text.startswith('passage: ') for item in calls[2:] for text in item[1])
    assert all(len(text.encode())+len('document: '.encode())+16<=64 for item in calls[2:] for text in item[1])
    gpu=copy.deepcopy(p['embedding']);gpu['device']='gpu'
    with pytest.raises(m.ModelError,match='CUDA'):m.SentenceTransformersEmbedding(gpu)
    (directory/'modules.json').unlink()
    with pytest.raises(m.ModelError,match='完整'):m.SentenceTransformersEmbedding(p['embedding'])


@pytest.mark.parametrize('options,query_bytes,document_bytes',[
    ({},len('query model prompt: '.encode()),len('passage model prompt: '.encode())),
    ({'query_prompt':'','document_prompt':''},0,0),
])
def test_sentence_transformers_preserves_default_prompts_and_explicit_empty_override(tmp_path,monkeypatch,options,query_bytes,document_bytes):
    seen=[]
    class Model:
        max_seq_length=64
        prompts={'query':'query model prompt: ','passage':'passage model prompt: '}
        default_prompt_name=None
        def __init__(self,*args,**kwargs):pass
        def get_sentence_embedding_dimension(self):return 3
        def encode_query(self,texts,**kwargs):seen.append(('query',texts,kwargs));return [[1,0,0] for _ in texts]
        def encode_document(self,texts,**kwargs):seen.append(('document',texts,kwargs));return [[1,0,0] for _ in texts]
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:False)))
    monkeypatch.setitem(sys.modules,'sentence_transformers',SimpleNamespace(SentenceTransformer=Model))
    directory=st_directory(tmp_path/'st')
    settings={'adapter':'sentence-transformers','model':'fixture','model_dir':str(directory),'dim':3,'max_tokens':64,'options':options}
    raw=m.SentenceTransformersEmbedding(settings);engine=m.PageEmbedder(settings,raw)
    assert raw.prompt_bytes=={'query':query_bytes,'document':document_bytes}
    engine.embed_query('x'*100);engine.embed_documents(['y'*100])
    for mode,texts,params in seen:
        budget=query_bytes if mode=='query' else document_bytes
        assert all(len(text.encode())+budget+16<=64 for text in texts)
        if options:assert params['prompt']==''
        else:assert 'prompt' not in params and 'prompt_name' not in params


def test_sentence_transformers_supports_standard_nested_transformer_and_rejects_custom_modules(tmp_path,monkeypatch):
    class Model:
        max_seq_length=64
        prompts={}
        def __init__(self,*args,**kwargs):pass
        def get_sentence_embedding_dimension(self):return 3
        def encode_query(self,texts,**kwargs):return [[1,0,0] for _ in texts]
        def encode_document(self,texts,**kwargs):return [[1,0,0] for _ in texts]
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:False)))
    monkeypatch.setitem(sys.modules,'sentence_transformers',SimpleNamespace(SentenceTransformer=Model))
    directory=tmp_path/'st';directory.mkdir();st_directory(directory/'0_Transformer')
    modules=[{'idx':0,'name':'0','path':'0_Transformer','type':'sentence_transformers.models.Transformer'}]
    (directory/'modules.json').write_text(json.dumps(modules),'utf-8')
    settings={'adapter':'sentence-transformers','model':'fixture','model_dir':str(directory),'dim':3,'max_tokens':64}
    raw=m.SentenceTransformersEmbedding(settings)
    assert raw.raw(['query'],True).shape==(1,3)
    modules[0]['type']='local_custom_module.ArbitraryPython'
    (directory/'modules.json').write_text(json.dumps(modules),'utf-8')
    with pytest.raises(m.ModelError,match='自定义'):m.SentenceTransformersEmbedding(settings)
    modules[0]['type']='sentence_transformers.models.Transformer';modules[0]['path']='../outside'
    (directory/'modules.json').write_text(json.dumps(modules),'utf-8')
    with pytest.raises(m.ModelError,match='model_dir 内'):m.SentenceTransformersEmbedding(settings)


def test_paddle_model_names_directories_and_geometry_are_preserved(tmp_path,monkeypatch):
    calls=[]
    class PaddleOCR:
        def __init__(self,**kwargs):calls.append(kwargs)
        def predict(self,path):return [{'res':{'rec_texts':['first','second'],'rec_scores':[.9,.8],'rec_polys':[[[20,10],[80,10],[80,30],[20,30]],[[0,50],[200,50],[200,90],[0,90]]]}}]
    monkeypatch.setitem(sys.modules,'paddleocr',SimpleNamespace(PaddleOCR=PaddleOCR))
    original=importlib.metadata.version
    monkeypatch.setattr(importlib.metadata,'version',lambda name:'3.7.0' if name=='paddleocr' else original(name))
    det=tmp_path/'det';rec=tmp_path/'rec';det.mkdir();rec.mkdir()
    p=m.validate_profile({'ocr':{'adapter':'paddleocr','model':'fixture-ocr','device':'cpu','cache_dir':str(tmp_path/'cache'),'options':{'text_detection_model_name':'second-det','text_recognition_model_name':'second-rec','text_detection_model_dir':str(det),'text_recognition_model_dir':str(rec)}}})
    import pymupdf
    doc=pymupdf.open();page=doc.new_page(width=200,height=100);image=tmp_path/'page.png';page.get_pixmap(dpi=72).save(image);doc.close()
    engine=m.create_raw_vision(p,worker=False);result=engine.ocr_image(image)
    assert calls[0]['text_detection_model_name']=='second-det' and calls[0]['text_recognition_model_name']=='second-rec'
    assert calls[0]['text_detection_model_dir']==str(det) and calls[0]['text_recognition_model_dir']==str(rec)
    assert result.text=='first\nsecond' and result.conf==.85
    assert result.page_size==[200.,100.] and result.blocks[0]['bbox']==[.1,.1,.4,.3]
    assert result.blocks[0]['coordinate_system']=='normalized' and result.blocks[0]['source']['engine']==engine.name
    assert result.metadata['api']=='v3'


def test_parse_result_is_legacy_compatible_and_requires_known_geometry():
    from src.ocr.base import PageResult
    result=PageResult('legacy',None,[])
    assert isinstance(result,ParseResult) and normalize_result(result).conf is None
    with pytest.raises(m.ModelError,match='页面尺寸'):
        normalize_result({'text':'x','blocks':[{'bbox':[10,20,30,40],'coordinate_system':'pixels'}]})
    with pytest.raises(m.ModelError,match='边界'):
        normalize_result({'text':'x','blocks':[{'bbox':[0,0,3,4]}]})


def test_weights_and_prompts_change_space_but_runtime_and_location_do_not(tmp_path):
    root=st_directory(tmp_path/'first')
    settings={'adapter':'sentence-transformers','model':'fixture/st','model_dir':str(root),'dim':3,'max_tokens':64}
    original=m.vector_space(settings)
    relocated=tmp_path/'second';shutil.copytree(root,relocated)
    other=settings|{'model_dir':str(relocated),'device':'gpu','python':'D:/other/python.exe','cache_dir':'D:/other/cache','offline':False,'concurrency':4}
    assert original==m.vector_space(other) and original.startswith('space-v2:')
    assert original!=m.vector_space(settings|{'query_prefix':'query: '})
    assert original!=m.vector_space(settings|{'model_revision':'changed'})
    (root/'model.safetensors').write_bytes(b'changed synthetic torch weights')
    assert original!=m.vector_space(settings)


def test_confirmed_legacy_bge_space_keeps_exact_identity(monkeypatch):
    settings={'adapter':'fastembed','model':'BAAI/bge-small-zh-v1.5','dim':512,'max_tokens':512,'cache_dir':'D:/synthetic-cache'}
    monkeypatch.setattr(m,'model_file_hashes',lambda directory:dict(m._LEGACY_BGE_HASHES))
    identity={'adapter':'fastembed','model':settings['model'],'dim':512,'max_tokens':512,'strategy':m.STRATEGY,'endpoint':'local'}
    digest=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:20]
    assert m.vector_space(settings)==f'space-v1:fastembed:{settings["model"]}:512:{digest}'
    assert m.vector_space(settings|{'document_prefix':'passage: '}).startswith('space-v2:')


def test_legacy_external_worker_roundtrips_optional_full_structure(tmp_path):
    from src.ocr.external import ExternalOCREngine
    script=tmp_path/'worker.py'
    result={'text':'synthetic','conf':None,'blocks':[{'text':'synthetic','bbox':[.1,.2,.8,.9]}],'page_size':[200,100],'metadata':{'fixture':True},'source':{'fixture':'page'}}
    script.write_text('import json,sys\nfor line in sys.stdin:\n r=json.loads(line); out={"id":r["id"],"ok":True}\n if r["op"]=="ping":out.update(protocol=1,engine="fixture")\n elif r["op"]=="ocr":out.update('+repr(result)+')\n print(json.dumps(out),flush=True)\n if r["op"]=="shutdown":break\n','utf-8')
    engine=ExternalOCREngine(command=[sys.executable,'-X','utf8',str(script)])
    try:
        parsed=engine.ocr_image(tmp_path/'page.png')
        assert parsed.conf is None and parsed.blocks[0]['bbox']==result['blocks'][0]['bbox']
        assert parsed.metadata==result['metadata'] and parsed.source==result['source'] and parsed.page_size==[200,100]
    finally:engine.close()


def test_model_worker_roundtrip_uses_installed_worker_package_without_checkout(tmp_path,monkeypatch):
    from src.model_runtime import ModelWorker,worker_repository
    installed=tmp_path/'resources'/'model-worker';source=Path(__file__).resolve().parents[1]/'src'
    shutil.copytree(source,installed/'src',ignore=shutil.ignore_patterns('__pycache__'))
    # Synthetic SDKs live only beside the fixed application worker source.
    (installed/'fastembed.py').write_text('import numpy as np\nclass TextEmbedding:\n @classmethod\n def list_supported_models(cls):return [{"model":"fixture/second","dim":3}]\n def __init__(self,**kwargs):pass\n def passage_embed(self,texts):return np.asarray([[1,0,0] for _ in texts])\n def query_embed(self,texts):return np.asarray([[0,1,0] for _ in texts])\n','utf-8')
    (installed/'onnxruntime.py').write_text('def get_available_providers():return ["CPUExecutionProvider"]\n','utf-8')
    monkeypatch.setenv('SK_REPOSITORY_ROOT',str(tmp_path/'resources'))
    monkeypatch.delenv('SK_MODEL_WORKER_ROOT',raising=False)
    assert worker_repository()==installed
    settings={'adapter':'fastembed','model':'fixture/second','dim':3,'max_tokens':64,'python':sys.executable,'device':'cpu','cache_dir':str(tmp_path/'cache')}
    worker=ModelWorker('embedding',settings)
    try:
        assert worker.raw(['a','b'])==[[1,0,0],[1,0,0]]
        assert worker.raw(['q'],query=True)==[[0,1,0]]
        assert worker.capabilities.embed_query and worker.diagnostics['model']=='fixture/second'
    finally:worker.close()


def test_model_worker_and_ocr_pack_preserve_real_parser_blocks(tmp_path,monkeypatch):
    from src.model_runtime import ModelWorker
    from src.ocr.external import ExternalOCREngine
    installed=tmp_path/'resources'/'model-worker'
    shutil.copytree(Path(__file__).resolve().parents[1]/'src',installed/'src',ignore=shutil.ignore_patterns('__pycache__'))
    (installed/'paddleocr.py').write_text('class PaddleOCR:\n def __init__(self,**kwargs):pass\n def predict(self,path):return [{"res":{"rec_texts":["fixture"],"rec_scores":[0.9],"rec_polys":[[[10,10],[80,10],[80,40],[10,40]]]}}]\n','utf-8')
    import pymupdf
    doc=pymupdf.open();page=doc.new_page(width=100,height=50);image=tmp_path/'page.png';page.get_pixmap(dpi=72).save(image);doc.close()
    monkeypatch.setenv('SK_REPOSITORY_ROOT',str(tmp_path/'resources'))
    settings={'adapter':'ppocr','model':'ppocr','python':sys.executable,'device':'cpu','cache_dir':str(tmp_path/'cache'),'offline':False}
    worker=ModelWorker('vision',settings)
    try:
        result=worker.ocr_image(image)
        assert result.blocks[0]['bbox']==[.1,.2,.8,.8] and result.page_size==[100,50]
        assert result.metadata['api']=='v3' and result.status=='done'
    finally:worker.close()
    wrapper=tmp_path/'ocr_pack.py'
    wrapper.write_text('import sys\nsys.path.insert(0,'+repr(str(installed))+')\nfrom src.ocr.worker import main,PPOcrEngine\nimport src.ocr.worker as worker\nworker.PPOcrEngine=lambda **kw:PPOcrEngine(**(kw|{"offline":False}))\nmain()\n','utf-8')
    # Legacy OCR packs receive their cache environment through the launcher.
    monkeypatch.setenv('PADDLE_PDX_CACHE_HOME',str(tmp_path/'cache'))
    pack=ExternalOCREngine(device='cpu',command=[sys.executable,'-X','utf8',str(wrapper),'--device','cpu'])
    try:
        parsed=pack.ocr_image(image)
        assert parsed.to_dict()==result.to_dict()
        assert pack.capabilities.blocks and pack.diagnostics['sdk']['paddleocr']
    finally:pack.close()


def test_structured_manager_interfaces_preserve_array_compatibility():
    from src.model_access.contracts import EmbeddingResult,ParseRequest
    from src.model_access.managers import ParserManager
    class Parser:
        name='fixture'
        def ocr_image(self,path):return ParseResult('fixture',.9)
        def close(self):pass
    manager=ParserManager({'adapter':'ppocr'},Parser())
    results=list(manager.parse(ParseRequest('synthetic.png',pages=[7],source={'id':3}),snapshot={'id':'test'}))
    assert results[0].source=={'id':3,'page_no':7} and results[0].metadata['profile_snapshot']=='test'
    cancelled=list(manager.parse(ParseRequest('synthetic.png'),control=lambda:False))
    assert cancelled[0].status=='cancelled'
    class Raw:
        def raw(self,texts,query=False):return [[1,0,0] for _ in texts]
        def close(self):pass
    settings={'adapter':'openai-embed','model':'fixture','dim':3,'max_tokens':64}
    embedding=m.PageEmbedder(settings,Raw())
    structured=embedding.encode_documents(['fixture'])
    assert isinstance(structured,EmbeddingResult) and structured.space_id==embedding.name and structured.vectors==[[1,0,0]]
    assert np.array_equal(embedding.embed_query('fixture'),embedding.encode_query('fixture').vectors[0])


def multi_page_pdf(path):
    import pymupdf
    doc=pymupdf.open()
    for width in (100,200,300):doc.new_page(width=width,height=100)
    doc.save(path);doc.close()
    return path


def test_parser_manager_renders_selected_pdf_pages_at_requested_dpi(tmp_path):
    from src.model_access.contracts import ParseRequest
    from src.model_access.managers import ParserManager
    import pymupdf
    calls=[]
    class Parser:
        name='image-fixture'
        def ocr_image(self,path):
            assert Path(path).suffix=='.png'
            image=pymupdf.Pixmap(str(path));calls.append(Path(path))
            return ParseResult(str(image.width),blocks=[{'bbox':[0,0,image.width,image.height],'coordinate_system':'pixels'}],page_size=[image.width,image.height])
        def close(self):pass
    manager=ParserManager({'adapter':'ppocr','render_dpi':144},Parser())
    pdf=multi_page_pdf(tmp_path/'selected.pdf')
    results=list(manager.parse(ParseRequest(str(pdf),[3,1],source={'id':9})))
    assert [result.source for result in results]==[{'id':9,'page_no':1},{'id':9,'page_no':3}]
    assert [result.text for result in results]==['200','600']
    assert all(result.blocks[0]['bbox']==[0,0,1,1] for result in results)
    assert len(calls)==2 and all(not image.exists() for image in calls)
    with pytest.raises(m.ModelError,match='重复'):list(manager.parse(ParseRequest(str(pdf),[1,1])))


def test_parser_manager_pdf_page_bounds_and_runtime_errors_are_per_page(tmp_path):
    from src.model_access.contracts import ParseRequest
    from src.model_access.managers import ParserManager
    import pymupdf
    calls=[]
    class Parser:
        name='image-fixture'
        def ocr_image(self,path):
            width=pymupdf.Pixmap(str(path)).width;calls.append(width)
            if width==200:raise RuntimeError('private model output MUST NOT be exposed')
            return ParseResult(str(width))
        def close(self):pass
    manager=ParserManager({'adapter':'ppocr','render_dpi':72},Parser())
    pdf=multi_page_pdf(tmp_path/'bounds.pdf')
    results=list(manager.parse(ParseRequest(str(pdf),[1,2,3,4])))
    assert [result.status for result in results]==['done','error','done','error']
    assert [result.source['page_no'] for result in results]==[1,2,3,4]
    assert 'RuntimeError' in results[1].error and 'MUST NOT' not in results[1].error
    assert '页面范围' in results[3].error and calls==[100,200,300]


def test_parser_manager_external_render_is_not_rendered_again(tmp_path,monkeypatch):
    from src.model_access.contracts import ParseRequest
    from src.model_access.managers import ParserManager
    import pymupdf
    pdf=multi_page_pdf(tmp_path/'external.pdf');image=tmp_path/'provided.png'
    doc=pymupdf.open(pdf);doc[2].get_pixmap(dpi=72).save(image);doc.close()
    monkeypatch.setattr('src.ocr.pdf.render_pages',lambda *a,**kw:pytest.fail('already rendered image must not render PDF again'))
    calls=[]
    class Parser:
        name='image-fixture'
        def ocr_image(self,path):calls.append(str(path));return ParseResult('external')
        def close(self):pass
    manager=ParserManager({'adapter':'ppocr'},Parser())
    results=list(manager.parse(ParseRequest(str(pdf),[3],image_path=str(image))))
    assert calls==[str(image)] and results[0].source['page_no']==3
    assert list(manager.parse(ParseRequest(str(pdf),[4],image_path=str(image))))[0].status=='error'
    assert calls==[str(image)]


def test_parser_manager_pdf_cancellation_cleanup_and_keyboard_interrupt(tmp_path):
    from src.model_access.contracts import ParseRequest
    from src.model_access.managers import ParserManager
    calls=[];active=True
    class Parser:
        name='image-fixture'
        def ocr_image(self,path):
            nonlocal active
            calls.append(Path(path));active=False
            return ParseResult('first')
        def close(self):pass
    manager=ParserManager({'adapter':'ppocr','render_dpi':72},Parser())
    pdf=multi_page_pdf(tmp_path/'cancel.pdf')
    results=list(manager.parse(ParseRequest(str(pdf),[1,2,3]),control=lambda:active))
    assert [result.status for result in results]==['done','cancelled']
    assert results[1].source['page_no']==2 and len(calls)==1 and not calls[0].exists()
    assert list(manager.parse(ParseRequest(str(tmp_path/'missing.pdf')),control=lambda:False))[0].status=='cancelled'
    def interrupt(path):raise KeyboardInterrupt()
    manager.adapter.ocr_image=interrupt
    with pytest.raises(KeyboardInterrupt):list(manager.parse(ParseRequest(str(pdf),[1])))


def test_parser_manager_keeps_file_adapter_pdf_route(tmp_path,monkeypatch):
    from src.model_access.contracts import ParseRequest
    from src.model_access.managers import ParserManager
    calls=[]
    class FileParser:
        name='file-fixture'
        def configure_file(self,path,pages):calls.append(('prepare',list(pages)))
        def ocr_file_page(self,path,page):calls.append(('parse',page));return ParseResult(str(page))
        def close(self):pass
    monkeypatch.setattr('src.ocr.pdf.render_pages',lambda *a,**kw:pytest.fail('file parser must receive original PDF'))
    manager=ParserManager({'adapter':'file-vision'},FileParser())
    pdf=multi_page_pdf(tmp_path/'direct.pdf')
    results=list(manager.parse(ParseRequest(str(pdf),[3,1,4])))
    assert calls==[('prepare',[3,1]),('parse',3),('parse',1)]
    assert [result.source['page_no'] for result in results]==[3,1,4]
    assert [result.status for result in results]==['done','done','error']
