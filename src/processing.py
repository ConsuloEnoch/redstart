"""CLI / Electron 共用的模型配置、注册表、HTTP 适配及完整页向量。

配置仅选择注册适配器。密钥不进入 profile、worker 命令行、任务或库配置。
"""
from __future__ import annotations
import base64
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
import uuid
import importlib.metadata
from functools import lru_cache

import requests
from .runtime_paths import runtime_dir, cache_dir
from .library_lock import library_lock
from .ocr.base import PageResult
from .model_access.contracts import Capabilities, ModelError, ProcessingCancelled
from .model_access.registry import (PROVIDERS, CUSTOM_FACTORIES, canonical_adapter,
                                    descriptor, capabilities_for, register)
from .model_access.managers import ParserManager, EmbeddingManager, chunks

STRATEGY='utf8-token-upper-bound-v1+mean-l2-v1'
_CUSTOM_FACTORIES=CUSTOM_FACTORIES
def packaged():return bool(getattr(sys,'frozen',False) or '__compiled__' in globals())

def register_provider(name:str,*,kind:str,role:str,factory,execution=None,capabilities=None,options=()):
    """供受信任 Python 集成注册；配置文件不能指定 import 路径或脚本。"""
    if kind=='ollama':kind='local';execution=execution or 'http'
    register(name,role=role,execution=execution or ('python' if kind=='local' else 'http'),
             factory=factory,capabilities=capabilities or Capabilities(parse_image=role=='vision',embed_documents=role=='embedding',embed_query=role=='embedding'),options=options,deployment=kind)

def _atomic(path:Path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    partial=path.with_name(path.name+'.'+uuid.uuid4().hex+'.partial')
    partial.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    os.replace(partial,path)

def _protect(data:bytes,decode=False)->bytes:
    if os.name!='nt':raise ModelError('非 Windows 请使用环境变量密钥；不持久化明文密钥。')
    import ctypes
    from ctypes import wintypes
    class Blob(ctypes.Structure):_fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]
    buf=(ctypes.c_ubyte*len(data)).from_buffer_copy(data);source=Blob(len(data),buf);target=Blob()
    fn=ctypes.windll.crypt32.CryptUnprotectData if decode else ctypes.windll.crypt32.CryptProtectData
    if not fn(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target)):raise ModelError('当前用户凭据保护失败。')
    try:return ctypes.string_at(target.data,target.size)
    finally:ctypes.windll.kernel32.LocalFree(target.data)

def store_secret(value:str,ref:str|None=None)->str:
    if not isinstance(value,str) or len(value)>16000:raise ModelError('密钥无效。')
    key=ref or uuid.uuid4().hex;root=runtime_dir()/'credentials'
    with library_lock(root):
        file=root/'protected.v1.json';values=json.loads(file.read_text('utf-8')) if file.exists() else {}
        values[key]=base64.b64encode(_protect(value.encode())).decode();_atomic(file,values)
    return key

def secret(settings:dict)->str:
    if settings.get('key_env'):
        return os.environ.get(settings['key_env'],'')
    ref=settings.get('key_ref')
    if not ref:return ''
    try:
        values=json.loads((runtime_dir()/'credentials'/'protected.v1.json').read_text('utf-8'))
        return _protect(base64.b64decode(values[ref]),True).decode()
    except Exception:raise ModelError('模型凭据不可读取，请重新设置密钥。') from None

def default_profile()->dict:
    python=os.environ.get('SK_MODEL_PYTHON') or (sys.executable if not packaged() else '')
    embed_cache=cache_dir('fastembed')
    repository=Path(os.environ.get('SK_REPOSITORY_ROOT') or Path(__file__).resolve().parents[1])
    historical=repository/'.embed-cache'
    if not any(embed_cache.rglob('*.onnx')) and (historical/'fast-bge-small-zh-v1.5'/'model_optimized.onnx').is_file():embed_cache=historical
    paddle_cache=cache_dir('paddlex');historical_paddle=repository/'.paddlex-cache'
    if not any((paddle_cache/'official_models').glob('*/inference.*')) and any((historical_paddle/'official_models').glob('*/inference.*')):paddle_cache=historical_paddle
    return {'schema_version':2,'runtime':{'python':python},'id':'builtin-local','name':'现有本地模型','workers':1,'local_instances':1,'vectorize':False,
            'vision':{'adapter':'ppocr','model':'ppocr','device':'auto','python':python,'cache_dir':os.environ.get('PADDLE_PDX_CACHE_HOME') or str(paddle_cache),'lang':'chinese_cht','timeout':120,'offline':True},
            'embedding':{'adapter':'fastembed','model':'BAAI/bge-small-zh-v1.5','dim':512,'max_tokens':512,'python':python,'cache_dir':os.environ.get('FASTEMBED_CACHE_PATH') or str(embed_cache),'timeout':120}}

def validate_profile(value:dict)->dict:
    if not isinstance(value,dict):raise ModelError('模型配置必须是对象。')
    if len(json.dumps(value,ensure_ascii=False).encode('utf-8'))>20000:raise ModelError('单个模型配置超过 20 KiB。')
    p=copy.deepcopy(value)
    if set(p)-{'schema_version','runtime','id','name','workers','local_instances','vectorize','vision','ocr','embedding'}:raise ModelError('模型配置含未知顶层字段。')
    if 'ocr' in p:
        if 'vision' in p and p['vision']!=p['ocr']:raise ModelError('ocr 与旧 vision 配置冲突。')
        p['vision']=p.pop('ocr')
    p.setdefault('schema_version',2)
    if type(p['schema_version']) is not int or p['schema_version'] not in {1,2}:raise ModelError('不支持的模型配置 schema_version。')
    shared=p.setdefault('runtime',{})
    if not isinstance(shared,dict) or set(shared)-{'python','cache_dir','device','offline'}:raise ModelError('runtime 含未知字段。')
    for key in ('python','cache_dir'):
        if key in shared and (not isinstance(shared[key],str) or '\0' in shared[key] or len(shared[key])>32768 or shared[key] and not Path(shared[key]).is_absolute()):raise ModelError('runtime 环境／缓存路径必须是绝对路径。')
    if 'device' in shared and shared['device'] not in {'auto','cpu','gpu'}:raise ModelError('设备仅支持 auto／cpu／gpu。')
    if 'offline' in shared and type(shared['offline']) is not bool:raise ModelError('offline 必须是布尔值。')
    p.setdefault('id',uuid.uuid4().hex);p.setdefault('name','模型配置');p.setdefault('workers',1);p.setdefault('vectorize',False)
    if not isinstance(p['id'],str) or not p['id'] or len(p['id'])>100 or not isinstance(p['name'],str) or len(p['name'])>100:raise ModelError('模型名称／引用无效。')
    p.setdefault('local_instances',1)
    if type(p['workers']) is not int or not 1<=p['workers']<=32 or type(p['local_instances']) is not int or not 1<=p['local_instances']<=4 or type(p['vectorize']) is not bool:raise ModelError('请求并发支持 1–32，本地独立实例 1–4，向量化开关必须是布尔值。')
    if not any(role in p for role in ('vision','embedding')):raise ModelError('至少配置 OCR 或 embedding 角色。')
    if p['vectorize'] and 'embedding' not in p:raise ModelError('开启向量化必须配置 embedding。')
    for role in ('vision','embedding'):
        if role not in p:continue
        s=p.get(role)
        if not isinstance(s,dict):raise ModelError(f'{role} 适配器能力不匹配。')
        new_cloud='adapter' not in s
        if new_cloud:s['adapter']='openai-vision' if role=='vision' else 'openai-embed'
        if not isinstance(s.get('adapter'),str):raise ModelError(f'{role} 适配器能力不匹配。')
        s['adapter']=canonical_adapter(s['adapter'],role)
        info=descriptor(s['adapter'],role)
        if info['role']!=role:raise ModelError(f'{role} 适配器能力不匹配。')
        allowed=set(info['fields'])|{'name','provider','retries'}
        unknown=set(s)-allowed
        if unknown:
            label='ocr' if role=='vision' else role
            names=', '.join(f'{label}.{key}' for key in sorted(unknown))
            if unknown & {'api_key','apikey','key','token','password','secret','authorization'}:
                raise ModelError(f'模型配置含明文密钥字段：{names}；请使用凭据引用／环境变量。')
            raise ModelError(f'模型配置含不支持的字段：{names}；请按配置规范检查字段所属角色。')
        s.setdefault('deployment',info['kind']);s.setdefault('transport',info['transport']);s.setdefault('options',{})
        s.setdefault('provider','openai-compatible' if s['adapter'] in {'openai-vision','openai-embed'} else s['adapter'])
        if not isinstance(s['provider'],str) or not s['provider'].strip() or len(s['provider'])>100 or '\0' in s['provider']:raise ModelError('provider 必须是非空服务名称（最长 100 字符）。')
        if 'name' in s and (not isinstance(s['name'],str) or not s['name'].strip() or len(s['name'])>100 or '\0' in s['name']):raise ModelError('模型显示名称无效。')
        if s['deployment'] not in {'local','cloud'}:raise ModelError('部署仅支持 local／cloud，Ollama 是服务协议。')
        if s['transport'] in {'sdk','worker'}:s['transport']='python'
        if s['transport']!=info['transport']:raise ModelError('transport 与适配器的执行方式不匹配。')
        if not isinstance(s['options'],dict) or set(s['options'])-set(info['options']):raise ModelError('适配器 options 含未知字段。')
        if s['adapter']=='sentence-transformers':
            for mode in ('query','document'):
                if mode+'_prompt' in s['options'] and mode+'_prompt_name' in s['options']:
                    raise ModelError(f'{mode}_prompt 与 {mode}_prompt_name 只能填写一个。')
        if info['execution']=='python':
            if s['deployment']!='local':raise ModelError('Python 推理引擎必须配置为本地部署。')
            for key,val in shared.items():s.setdefault(key,val)
        if not isinstance(s.get('model'),str) or not s['model'].strip() or len(s['model'])>200:raise ModelError('必须指定模型。')
        if s['adapter']=='fastembed' and s['model']=='bge-small-zh-v1.5':s['model']='BAAI/bge-small-zh-v1.5'
        for key in ('python','cache_dir','lang','key_ref','key_env','det_model_dir','rec_model_dir','det_model_name','rec_model_name','model_dir','model_revision','query_prefix','document_prefix'):
            if key in s and (not isinstance(s[key],str) or len(s[key])>32768 or '\0' in s[key]):raise ModelError('模型参数无效。')
        if 'offline' in s and type(s['offline']) is not bool:raise ModelError('offline 必须是布尔值。')
        s.setdefault('timeout',120)
        s.setdefault('retries',0)
        if type(s['retries']) is not int or not 0<=s['retries']<=3:raise ModelError('retries 必须是 0–3 次附加尝试。')
        s.setdefault('concurrency',p['workers'] if role=='vision' else 1)
        for key,low,high in [('chunk_pages',1,200),('chunk_mb',1,200),('batch_size',1,64),('concurrency',1,32),('render_dpi',72,400)]:
            if key in s and (type(s[key]) is not int or not low<=s[key]<=high):raise ModelError(f'{key} 必须在 {low}–{high} 之间。')
        timeout_max=120 if info['execution']=='python' else 600
        if type(s['timeout']) not in (float,int) or not math.isfinite(s['timeout']) or not 1<=s['timeout']<=timeout_max:raise ModelError(f'超时必须为 1–{timeout_max} 秒。')
        if info['execution']=='python':
            s.pop('base_url',None)
            defaults=default_profile()[role]
            if 'cache_dir' not in s:s['cache_dir']=defaults['cache_dir']
            if 'python' not in s:s['python']=defaults['python']
            s.setdefault('device','auto')
            if s['device'] not in {'auto','cpu','gpu'}:raise ModelError('设备仅支持 auto／cpu／gpu。')
            for key in ('python','cache_dir','model_dir','det_model_dir','rec_model_dir'):
                if s.get(key) and not Path(s[key]).is_absolute():raise ModelError('本地环境和模型路径必须是绝对路径。')
            s.setdefault('offline',True)
            if s['adapter']=='sentence-transformers' and not s.get('model_dir'):raise ModelError('Sentence Transformers 必须指定完整本地 model_dir。')
            if s['adapter']=='fastembed' and s.get('model_dir'):raise ModelError('FastEmbed 使用其支持列表及 cache_dir；任意权重目录请使用 Sentence Transformers。')
            if s['adapter']=='ppocr':
                aliases={'text_detection_model_name':'det_model_name','text_recognition_model_name':'rec_model_name','text_detection_model_dir':'det_model_dir','text_recognition_model_dir':'rec_model_dir','text_det_limit_side_len':'det_limit_side_len'}
                for key,val in s['options'].items():
                    target=aliases.get(key,key)
                    if target in {'det_model_name','rec_model_name','det_model_dir','rec_model_dir','cpu_threads','det_limit_side_len'}:
                        if target in s and s[target]!=val:raise ModelError(f'{target} 与 options 配置冲突。')
                        s[target]=val
                for key in ('det_model_dir','rec_model_dir'):
                    if s.get(key) and (not isinstance(s[key],str) or not Path(s[key]).is_absolute()):raise ModelError('OCR 权重目录必须是绝对路径。')
            for key,low,high in [('cpu_threads',1,32),('render_dpi',72,400),('det_limit_side_len',64,4096),('batch_size',1,64),('concurrency',1,32)]:
                if key in s and (type(s[key]) is not int or not low<=s[key]<=high):raise ModelError(f'{key} 必须在 {low}–{high} 之间。')
        else:
            u=urlparse(str(s.get('base_url','')))
            if u.scheme not in {'http','https'} or not u.hostname or u.username or u.password or u.query or u.fragment:raise ModelError('服务地址无效，不得在 URL 中携带凭据。')
            if u.scheme=='http' and u.hostname not in {'localhost','127.0.0.1','::1'}:raise ModelError('非本机服务必须使用 HTTPS。')
            s['base_url']=s['base_url'].rstrip('/')
        if role=='embedding':
            if new_cloud and 'dim' not in s:raise ModelError('云端向量化须填写 dim；不会猜测模型输出维度。')
            s.setdefault('dim',512);s.setdefault('max_tokens',512)
            s.setdefault('batch_size',16)
            if type(s['dim']) is not int or not 1<=s['dim']<=8192 or type(s['max_tokens']) is not int or not 32<=s['max_tokens']<=32768:raise ModelError('向量维度或输入上限无效。')
            for key in ('query_prompt','document_prompt','query_prompt_name','document_prompt_name'):
                if key in s['options'] and (not isinstance(s['options'][key],str) or len(s['options'][key])>4096 or '\0' in s['options'][key]):raise ModelError('模型提示词参数无效。')
            for mode in ('query','document'):
                if mode+'_prompt_name' in s['options'] and mode+'_prompt' in s['options']:raise ModelError('prompt_name 与 prompt 不得同时填写。')
            if 'truncate_dim' in s['options'] and (type(s['options']['truncate_dim']) is not int or s['options']['truncate_dim']!=s['dim']):raise ModelError('truncate_dim 必须与 dim 一致。')
        for key in ('use_doc_orientation_classify','use_doc_unwarping','use_textline_orientation','enable_mkldnn'):
            if key in s['options'] and type(s['options'][key]) is not bool:raise ModelError(f'{key} 必须是布尔值。')
        for key in ('threads','text_recognition_batch_size','max_tokens','num_ctx'):
            if key in s['options'] and (type(s['options'][key]) is not int or not 1<=s['options'][key]<=32768):raise ModelError(f'{key} 必须是正整数。')
        for key,high in (('temperature',2),('text_rec_score_thresh',1)):
            if key in s['options'] and (type(s['options'][key]) not in (int,float) or not math.isfinite(s['options'][key]) or not 0<=s['options'][key]<=high):raise ModelError(f'{key} 数值无效。')
        for key in ('det_model_name','rec_model_name','text_detection_model_name','text_recognition_model_name','ocr_version'):
            if key in s['options'] and (not isinstance(s['options'][key],str) or not s['options'][key] or len(s['options'][key])>200 or '\0' in s['options'][key]):raise ModelError(f'{key} 模型名称无效。')
    if 'vision' in p:p['workers']=p['vision']['concurrency']
    return p

def profiles()->list[dict]:
    from .model_access.profiles import profiles as read_profiles
    return read_profiles()

def resolve_profile(reference:str|None=None,*,library=None,config_file=None)->dict:
    from .model_access.profiles import resolve_profile as read_profile
    return read_profile(reference,library=library,config_file=config_file)

def save_profile(value:dict,keys:dict|None=None,*,expected_revision=None,clear_keys=None)->dict:
    from .model_access.profiles import save_profile as write_profile
    return write_profile(value,keys,expected_revision=expected_revision,clear_keys=clear_keys)


LOCAL_PAUSED_MESSAGE='本地模型已暂停；配置和已有缓存保留，请为当前任务选择云端模型。'


def require_cloud_role(profile:dict,role:str)->dict:
    role='vision' if role=='ocr' else role
    if role not in {'vision','embedding'} or role not in profile:raise ModelError('云端 OCR 未配置。' if role=='vision' else '云端向量化未配置。')
    settings=profile[role];info=descriptor(settings['adapter'],role)
    if info['execution']=='python' or settings.get('deployment',info['kind'])!='cloud':raise ModelError(LOCAL_PAUSED_MESSAGE)
    expected='openai-vision' if role=='vision' else 'openai-embed'
    if canonical_adapter(settings['adapter'],role)!=expected:
        raise ModelError('当前云端入口仅支持 OpenAI 兼容协议；专有文件／异步服务需实现对应协议后使用。')
    return settings

def requires_consent(profile:dict,roles=None)->bool:
    for role in ('vision','embedding') if roles is None else roles:
        if ('vision' if role=='ocr' else role) not in profile:continue
        if roles is None and role=='embedding' and 'vision' in profile and not profile['vectorize']:continue
        s=profile['vision' if role=='ocr' else role];info=descriptor(s['adapter'],role)
        if s.get('deployment',info['kind'])=='cloud':return True
        if info['execution']=='http' and (urlparse(s['base_url']).hostname not in {'127.0.0.1','localhost','::1'} or s['model'].endswith(':cloud')):return True
    return False

def public_profile(p:dict)->dict:
    p=validate_profile(p) # 指纹必须与执行时的标准化默认值相同
    revision=hashlib.sha256(json.dumps(p,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    from .model_access.profiles import public_file_metadata
    role_paused={role:descriptor(p[role]['adapter'],role)['execution']=='python' or p[role]['deployment']=='local' for role in ('vision','embedding') if role in p}
    role_messages={}
    for role in role_paused:
        try:require_cloud_role(p,role);role_messages[role]=''
        except ModelError as exc:role_messages[role]=str(exc)
    return copy.deepcopy(p)|{'revision':revision,'remote':requires_consent(p),'role_remote':{role:requires_consent(p,[role]) for role in ('vision','embedding') if role in p},'key_set':{role:bool(p[role].get('key_ref') or p[role].get('key_env')) for role in ('vision','embedding') if role in p},'paused':all(role_paused.values()),'role_paused':role_paused,'role_status_message':role_messages,'status_message':next((message for message in role_messages.values() if message),'')}|public_file_metadata(p)

def profile_available(p:dict,roles=None)->tuple[bool,str]:
    for role in ('vision','embedding') if roles is None else roles:
        if ('vision' if role=='ocr' else role) not in p:
            if roles is not None:return False,f'当前配置没有 {role} 角色。'
            continue
        if roles is None and role=='embedding' and 'vision' in p and not p['vectorize']:continue
        try:require_cloud_role(p,role)
        except ModelError as exc:return False,str(exc)
    return True,'配置可用；连接／模型能力请用合成样本测试。'

def embedding_model_directory(settings:dict):
    if settings.get('model_dir'):return Path(settings['model_dir'])
    if canonical_adapter(settings['adapter'],'embedding')!='fastembed':return None
    root=Path(settings.get('cache_dir') or cache_dir('fastembed'));suffix=settings['model'].split('/')[-1]
    traditional=root/('fast-'+suffix)
    if traditional.is_dir():return traditional
    # FastEmbed also uses Hugging Face snapshot caches. Resolve only this model,
    # so downloading an unrelated model cannot invalidate an existing space.
    for candidate in sorted(root.glob('models--*')):
        if suffix.lower() not in candidate.name.lower():continue
        refs=candidate/'refs'/'main'
        if refs.is_file():
            selected=candidate/'snapshots'/refs.read_text('utf-8').strip()
            if selected.is_dir():return selected
        snapshots=sorted((candidate/'snapshots').glob('*'),key=lambda path:path.stat().st_mtime,reverse=True)
        if snapshots:return snapshots[0]
    return None


@lru_cache(maxsize=4096)
def _file_digest(path,size,mtime,ctime):
    digest=hashlib.sha256()
    with Path(path).open('rb') as file:
        for block in iter(lambda:file.read(1024*1024),b''):digest.update(block)
    return digest.hexdigest()


def model_file_hashes(directory)->dict:
    if not directory or not Path(directory).is_dir():return {}
    root=Path(directory);hashes={}
    for file in sorted(root.rglob('*')):
        if not file.is_file() or file.suffix.lower() not in {'.onnx','.onnx_data','.data','.model','.bin','.safetensors','.json','.txt','.yaml','.yml','.pdmodel','.pdiparams'}:continue
        stat=file.stat();hashes[file.relative_to(root).as_posix()]=_file_digest(str(file.resolve()),stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
    return hashes


def model_fingerprint(directory)->str|None:
    hashes=model_file_hashes(directory)
    return hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest() if hashes else None


# This exact existing BGE export is the only local space with confirmed legacy
# semantics. Never preserve space-v1 merely because a model has the same name.
_LEGACY_BGE_HASHES={
    'config.json':'9088751d39abbf86ec3d19ffca92ad62ad19075f7e59712e6c71217fa125d1d3',
    'model_optimized.onnx':'1294ea4b6331115a353d81f96b85e8c8d7fdcc284453d5b2fab5b016230aad38',
    'ort_config.json':'97e78d1d21c2eb719e865b018f17915df6a12ed987446eb7f3f3a783a5afb1e1',
    'special_tokens_map.json':'b6d346be366a7d1d48332dbc9fdf3bf8960b5d879522b7799ddba59e76237ee3',
    'tokenizer.json':'48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26',
    'tokenizer_config.json':'e6f3b96db926a37d4039995fbf5ad17de158dfb8f6343d607e4dbaad18d75f5a',
    'vocab.txt':'45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c',
}


def vector_space(s:dict)->str:
    adapter=canonical_adapter(s['adapter'],'embedding');model='BAAI/bge-small-zh-v1.5' if s['model']=='bge-small-zh-v1.5' else s['model']
    identity={'adapter':adapter,'model':model,'dim':s['dim'],'max_tokens':s['max_tokens'],'strategy':STRATEGY,'endpoint':s.get('base_url','local')}
    directory=embedding_model_directory(s);hashes=model_file_hashes(directory)
    parameters={'query_prefix':s.get('query_prefix',''),'document_prefix':s.get('document_prefix',''),
                'options':{key:val for key,val in s.get('options',{}).items() if key in {'query_prompt','document_prompt','query_prompt_name','document_prompt_name','truncate_dim'}},
                'model_revision':s.get('model_revision','')}
    legacy=(adapter=='fastembed' and model=='BAAI/bge-small-zh-v1.5' and s['dim']==512 and s['max_tokens']==512 and hashes==_LEGACY_BGE_HASHES and not any(parameters.values()))
    version='v1' if legacy else 'v2'
    if not legacy:identity.update(parameters,weights=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest() if hashes else None,adapter_semantics='engine-protocol-v2')
    digest=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:20]
    return f"space-{version}:{adapter}:{model}:{s['dim']}:{digest}"

def test_profile(p:dict,cancel=None,role='both')->dict:
    """仅生成和发送合成样本；不打开任何资料库／个人文件。"""
    from .runtime_paths import temp_dir
    import tempfile
    import pymupdf
    if role not in {'vision','embedding','both'}:raise ModelError('测试角色无效。')
    selected_roles=[selected for selected in ('vision','embedding') if selected in p] if role=='both' else [role]
    if not selected_roles:raise ModelError('云端模型未配置。')
    for selected in selected_roles:require_cloud_role(p,selected)
    result={};vision=None;embedding=None
    try:
        with tempfile.TemporaryDirectory(dir=temp_dir(),prefix='model-test-') as folder:
            file=Path(folder)/'synthetic.png';doc=pymupdf.open();page=doc.new_page(width=500,height=160);page.insert_text((25,80),'水渠模型接口合成验收',fontname='china-s',fontsize=28);page.get_pixmap(dpi=160).save(file);doc.close()
            if cancel and cancel.is_set():return {'cancelled':True}
            if 'vision' in selected_roles:
                if 'vision' not in p:raise ModelError('当前配置没有 OCR 角色。')
                vision=create_vision(p,allow_upload=True) if descriptor(p['vision']['adapter'],'vision')['capabilities']['file_pages'] else create_vision(p)
                if cancel is not None:
                    vision.set_control(lambda *args:not cancel.is_set())
                parsed=vision.ocr_image(file)
                result['vision']={'engine':vision.name,'device':vision.device,'chars':len(parsed.text),'confidence':'unknown' if parsed.conf is None else parsed.conf,'blocks':len(parsed.blocks),'capabilities':vision.capabilities.to_dict(),'diagnostics':vision.diagnostics}
            if cancel and cancel.is_set():return result|{'cancelled':True}
            if 'embedding' in selected_roles:
                embedding=create_embedder(p)
                if cancel is not None:embedding.set_cancel(cancel.is_set)
                values=embedding.embed_passages(['完全合成接口测试，不含个人史料。'])
                validate_vectors(values,1,embedding.dim);result['embedding']={'model':embedding.name,'dim':len(values[0]),'device':embedding.device,'capabilities':embedding.capabilities.to_dict(),'diagnostics':embedding.diagnostics}
        return result|{'profile_id':p['id'],'synthetic_only':True}
    except ProcessingCancelled:
        return result|{'profile_id':p['id'],'synthetic_only':True,'cancelled':True}
    finally:
        if vision:vision.close()
        if embedding:embedding.close()

class HTTPModelError(ModelError):
    """Safe transport error with retry policy, without response bodies/secrets."""
    def __init__(self,message,*,retryable=False,status=None,retry_after=None):
        super().__init__(message);self.retryable=retryable;self.status=status;self.retry_after=retry_after


def _check_http_control(control):
    if control is not None and not control():raise ProcessingCancelled('云端模型调用已取消，未发送后续请求。')


def _retry_after(headers):
    value=(headers or {}).get('Retry-After')
    if value is None:return None
    try:
        seconds=float(value)
        if not math.isfinite(seconds):return None
        return max(0.0,seconds)
    except (ValueError,TypeError):
        try:
            date=parsedate_to_datetime(str(value))
            if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
            return max(0.0,(date-datetime.now(timezone.utc)).total_seconds())
        except (ValueError,TypeError,OverflowError):return None


def _wait_http_retry(seconds,control):
    deadline=time.monotonic()+seconds
    wake=threading.Event()
    while True:
        _check_http_control(control)
        remaining=deadline-time.monotonic()
        if remaining<=0:return
        wake.wait(min(remaining,.1))


def _post_once(settings,path,payload,control):
    headers={};key=secret(settings)
    if key:headers['Authorization']='Bearer '+key
    try:
        response=requests.post(settings['base_url']+path,json=payload,headers=headers,timeout=(min(10,settings['timeout']),settings['timeout']),allow_redirects=False,stream=True)
        with response:
            _check_http_control(control)
            if response.status_code!=200:
                labels={401:'认证失败',403:'无调用权限',429:'请求限流',404:'模型／接口不存在'}
                raise HTTPModelError(f"模型服务{labels.get(response.status_code,'请求失败')}（HTTP {response.status_code}）",retryable=response.status_code in {429,500,502,503,504},status=response.status_code,retry_after=_retry_after(getattr(response,'headers',{})))
            body=bytearray()
            for chunk in response.iter_content(65536):
                _check_http_control(control)
                body.extend(chunk)
                if len(body)>4*1024**2:raise ModelError('模型响应超过 4 MiB。')
            result=json.loads(body)
            if not isinstance(result,dict):raise ModelError('模型响应格式错误。')
            return result
    except ModelError:raise
    except requests.exceptions.SSLError:raise HTTPModelError('模型服务 TLS 证书验证失败，请检查服务地址和证书。') from None
    except (requests.ConnectionError,requests.Timeout,requests.exceptions.ChunkedEncodingError):raise HTTPModelError('模型服务连接失败或超时，请检查网络和服务状态。',retryable=True) from None
    except requests.RequestException:raise HTTPModelError('模型服务请求无效，请检查地址、网络与协议设置。') from None
    except (ValueError,KeyError,TypeError):raise ModelError('模型响应不是有效 JSON。') from None


def post(settings:dict,path:str,payload:dict,*,control=None)->dict:
    # A single owner enforces the full request budget. The ingest layer must
    # never retry this operation again after the budget is exhausted.
    retries=settings.get('retries',0)
    if type(retries) is not int or not 0<=retries<=3:raise ModelError('retries 必须是 0–3 次附加尝试。')
    cancel_only=getattr(control,'cancel_only',control)
    for attempt in range(retries+1):
        _check_http_control(cancel_only)
        _check_http_control(control)
        try:return _post_once(settings,path,payload,cancel_only)
        except HTTPModelError as exc:
            _check_http_control(cancel_only)
            if not exc.retryable or attempt==retries:raise
            delay=exc.retry_after if exc.retry_after is not None else 2**attempt
            # Do not retry earlier than the provider permits or block a job for
            # an unbounded Retry-After. The user can resume after a long limit.
            if delay>30:raise
            _wait_http_retry(delay,cancel_only)

class HTTPVision:
    retry_safe=False
    def __init__(self,s):
        self.s=s;self.name=f"{s['adapter']}:{s['model']}";self.verified=False;self.render_dpi=s.get('render_dpi',300);self.device='remote'
        self._control=None
        self.capabilities=capabilities_for(s['adapter'],'vision');self.diagnostics={'protocol':canonical_adapter(s['adapter'],'vision'),'sdk':_sdk_versions('requests'),'deployment':s.get('deployment','cloud')}
    def set_control(self,callback):self._control=callback
    def ocr_image(self,image_path):
        image=Path(image_path)
        control=(lambda:bool(self._control(str(image)))) if self._control is not None else None
        if control is not None:
            cancel_only=getattr(self._control,'cancel_only',self._control)
            control.cancel_only=lambda:bool(cancel_only(str(image)))
        _check_http_control(control)
        if image.stat().st_size>32*1024**2:raise ModelError('单页图片超过 32 MiB。')
        data=image.read_bytes();mime='image/png' if image.suffix.lower()=='.png' else 'image/jpeg'
        if image.suffix.lower() not in {'.png','.jpg','.jpeg'}:
            import pymupdf
            try:pix=pymupdf.Pixmap(str(image));data=pix.tobytes('png');mime='image/png'
            except Exception:raise ModelError('图片无法转换为服务支持的 PNG，请检查原件格式。') from None
        if len(data)>32*1024**2:raise ModelError('转换后的图片超过 32 MiB。')
        encoded=base64.b64encode(data).decode();prompt='逐字转录图片中的全部正文，保留原语言、段落和标点。只返回转录文本，不作总结、不编造缺字。'
        if self.s['adapter']=='ollama-vision':
            if not self.verified:
                info=post(self.s,'/api/show',{'model':self.s['model']},control=control)
                if 'vision' not in info.get('capabilities',[]):raise ModelError('Ollama 模型未声明视觉能力。')
                self.verified=True
            options=dict(self.s.get('options',{}))
            if 'max_tokens' in options:options['num_predict']=options.pop('max_tokens')
            result=post(self.s,'/api/chat',{'model':self.s['model'],'messages':[{'role':'user','content':prompt,'images':[encoded]}],'stream':False,**({'options':options} if options else {})},control=control)
            if result.get('done') is False or result.get('done_reason')=='length':raise ModelError('视觉模型输出未完整结束，未将截断页标为完成。')
            text=result.get('message',{}).get('content')
        else:
            options={key:value for key,value in self.s.get('options',{}).items() if key in {'temperature','max_tokens'}}
            result=post(self.s,'/chat/completions',{'model':self.s['model'],'messages':[{'role':'user','content':[{'type':'text','text':prompt},{'type':'image_url','image_url':{'url':f'data:{mime};base64,{encoded}'}}]}],'stream':False,**options},control=control)
            try:
                choice=result['choices'][0]
                if choice.get('finish_reason') in {'length','content_filter'}:raise ModelError('视觉输出被截断或拒绝，未将该页标为完成。')
                text=choice['message']['content']
            except (KeyError,IndexError,TypeError):raise ModelError('视觉响应缺少转录内容。') from None
        if not isinstance(text,str) or not text.strip():raise ModelError('视觉模型未返回有效正文。')
        return PageResult(text=text,conf=None)
    def close(self):pass

def cosine_scores(matrix, query):
    """Check stored norms, including corruption that would yield a finite dot product."""
    import numpy as np
    lengths = np.einsum('ij,ij->i', matrix, matrix, dtype=np.float64)
    if not np.isfinite(lengths).all() or (lengths <= 1e-24).any():
        raise ModelError("索引含无效向量（零向量或非有限值），请重新向量化受影响的文献。")
    scores = matrix @ query
    if not np.all(np.isfinite(scores)):
        raise ModelError("索引包含无效向量。")
    # Legacy page adapters may have stored non-unit vectors. Normalize just
    # those scores instead of copying a whole batch of high-dimensional rows.
    if (np.abs(lengths - 1) > 1e-5).any():
        scores = scores / np.sqrt(lengths)
    return scores


def validate_vectors(values,count:int,dim:int):
    import numpy as np
    try:array=np.asarray(values,dtype=np.float32)
    except (ValueError,TypeError):raise ModelError('向量响应必须是数值数组。') from None
    if array.ndim==2 and array.shape[1]!=dim:raise ModelError(f'向量维度不一致：配置 dim={dim}，实际 dim={array.shape[1]}；不会截取或压缩返回向量。')
    if array.shape!=(count,dim):raise ModelError(f'向量数量／维度校验失败：期望 {(count,dim)}，实际 {array.shape}。')
    if not np.isfinite(array).all():raise ModelError('向量有限数值校验失败。')
    lengths=np.linalg.norm(array.astype(np.float64),axis=1)
    if not np.isfinite(lengths).all() or (lengths<=1e-12).any():raise ModelError('向量无法归一化（零向量或溢出）。')
    return (array/lengths[:,None]).astype(np.float32)

class HTTPEmbedding:
    retry_safe=False
    def __init__(self,s):
        self.s=s;self.verified=False;self.device='remote';self.max_tokens=s['max_tokens'];self.prompt_bytes={};self._control=None
        self.capabilities=capabilities_for(s['adapter'],'embedding');self.diagnostics={'protocol':canonical_adapter(s['adapter'],'embedding'),'sdk':_sdk_versions('requests'),'deployment':s.get('deployment','cloud')}
    def set_control(self,callback):self._control=callback
    def raw(self,texts,query=False):
        if self.s['adapter']=='ollama-embed':
            if not self.verified:
                info=post(self.s,'/api/show',{'model':self.s['model']},control=self._control)
                if 'embedding' not in info.get('capabilities',[]):raise ModelError('Ollama 模型未声明嵌入能力。')
                self.verified=True
            result=post(self.s,'/api/embed',{'model':self.s['model'],'input':texts,'truncate':False},control=self._control);values=result.get('embeddings')
        else:
            result=post(self.s,'/embeddings',{'model':self.s['model'],'input':texts},control=self._control)
            try:
                rows=result['data']
                if sorted(row['index'] for row in rows)!=list(range(len(texts))):raise ModelError('嵌入响应索引／数量错误。')
                values=[row['embedding'] for row in sorted(rows,key=lambda row:row['index'])]
            except (KeyError,TypeError):raise ModelError('嵌入响应格式错误。') from None
        return validate_vectors(values,len(texts),self.s['dim'])
    def close(self):pass

class LocalEmbedding:
    def __init__(self,s):
        try:
            from fastembed import TextEmbedding
            import onnxruntime
        except ImportError:raise ModelError('该 Python 环境缺少 fastembed／onnxruntime，请安装相应运行依赖。') from None
        versions=_sdk_versions('fastembed','fastembed-gpu')
        installed=[value for value in versions.values() if value!='unknown']
        if not installed or any(value!='0.4.2' for value in installed):
            raise ModelError('当前 FastEmbed 适配器要求 fastembed／fastembed-gpu 0.4.2；其他 SDK 版本的嵌入语义尚未验证，不复用旧向量空间。')
        supported={item['model'].lower():item for item in TextEmbedding.list_supported_models()}
        name='BAAI/bge-small-zh-v1.5' if s['model']=='bge-small-zh-v1.5' else s['model']
        if name.lower() not in supported:raise ModelError('该 FastEmbed 版本不支持所填模型；请查询支持列表或使用 Sentence Transformers 完整目录。')
        description=supported[name.lower()]
        if description['dim']!=s['dim']:raise ModelError(f"FastEmbed 模型实际维度 {description['dim']} 与配置 dim 不一致。")
        gpu='CUDAExecutionProvider' in onnxruntime.get_available_providers()
        device=s.get('device','auto');self.device='gpu' if device=='gpu' or device=='auto' and gpu else 'cpu'
        if device=='gpu' and not gpu:raise ModelError('该 Python 环境的 ONNX Runtime 没有 CUDAExecutionProvider；GPU 向量化不可用，不会自动装另一套依赖或回退 CPU。')
        self.s=s;self._lock=threading.Lock();root=Path(s.get('cache_dir') or cache_dir('fastembed'))
        try:
            with library_lock(root,timeout=300):self.model=TextEmbedding(model_name=description['model'],cache_dir=str(root),cuda=self.device=='gpu',local_files_only=s.get('offline',True),**s.get('options',{}))
        except Exception as exc:raise ModelError(f'FastEmbed 权重加载失败（{type(exc).__name__}）；离线模式要求完整已有缓存，在线下载须明确设置 offline=false。') from None
        actual=getattr(getattr(self.model,'model',None),'_model_dir',None)
        self.model_dir=Path(actual) if actual else embedding_model_directory(s)
        self.max_tokens=_token_limit(self.model_dir,s['max_tokens'])
        self.prompt_bytes={}
        self.diagnostics={'sdk':versions|_sdk_versions('onnxruntime','onnxruntime-gpu'),'device':self.device,'model':description['model'],'supported_models':[item['model'] for item in supported.values()],'model_dir':str(self.model_dir) if self.model_dir else None,'offline':s.get('offline',True),'adapter_semantics':'fastembed-0.4.2'}
        self.capabilities=capabilities_for('fastembed')
    def raw(self,texts,query=False):
        with self._lock:values=list(self.model.query_embed(texts) if query else self.model.passage_embed(texts))
        return validate_vectors(values,len(texts),self.s['dim'])
    def close(self):
        with self._lock:self.model=None


def _sdk_versions(*names):
    result={}
    for name in names:
        try:result[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:result[name]='unknown'
    return result


def _token_limit(directory,configured):
    if directory:
        try:
            config=json.loads((Path(directory)/'tokenizer_config.json').read_text('utf-8'))
            values=[v for v in (config.get('model_max_length'),config.get('max_length')) if type(v) is int and 4<=v<1000000]
            if values:return min(configured,*values)
        except (OSError,ValueError):pass
    return configured


class SentenceTransformersEmbedding:
    """Full local Sentence Transformers directory, standard Torch backend only."""
    def __init__(self,s):
        root=Path(s.get('model_dir') or '__missing__')
        if not root.is_dir() or not (root/'modules.json').is_file():
            raise ModelError('Sentence Transformers model_dir 必须是含 modules/config/tokenizer 与 Torch 权重的完整本地目录。')
        try:modules=json.loads((root/'modules.json').read_text('utf-8'))
        except (OSError,ValueError):raise ModelError('Sentence Transformers modules.json 不是有效模块清单。') from None
        if not isinstance(modules,list) or not modules:raise ModelError('Sentence Transformers modules.json 必须包含标准模块清单。')
        transformer_dirs=[]
        for module in modules:
            if not isinstance(module,dict) or not isinstance(module.get('type'),str) or not module['type'].startswith('sentence_transformers.models.') or not isinstance(module.get('path',''),str):
                raise ModelError('Sentence Transformers 只允许标准 sentence_transformers.models.* 模块；不执行自定义模型代码。')
            candidate=(root/module.get('path','')).resolve()
            if not candidate.is_relative_to(root.resolve()) or not candidate.is_dir():raise ModelError('Sentence Transformers 模块目录必须位于 model_dir 内。')
            if module['type'].rsplit('.',1)[-1]=='Transformer':transformer_dirs.append(candidate)
        if not transformer_dirs or any(not (folder/'config.json').is_file() or not (folder/'tokenizer_config.json').is_file() or not any(folder.glob('*.safetensors')) and not any(folder.glob('pytorch_model*.bin')) for folder in transformer_dirs):
            raise ModelError('Sentence Transformers Transformer 模块缺少 config/tokenizer 与完整 Torch 权重。')
        try:
            import torch
            from sentence_transformers import SentenceTransformer
        except ImportError:raise ModelError('该 Python 环境缺少 sentence-transformers／torch，请安装兼容运行依赖。') from None
        device=s.get('device','auto');gpu=torch.cuda.is_available()
        if device=='gpu' and not gpu:raise ModelError('该 Torch 环境 CUDA 不可用，显式 GPU 不会回退 CPU。')
        self.device='gpu' if device=='gpu' or device=='auto' and gpu else 'cpu'
        self.s=s;self._lock=threading.Lock();self.model_dir=root
        try:self.model=SentenceTransformer(str(root),device='cuda' if self.device=='gpu' else 'cpu',backend='torch',trust_remote_code=False,local_files_only=s.get('offline',True),cache_folder=s.get('cache_dir'),truncate_dim=s.get('options',{}).get('truncate_dim'))
        except Exception as exc:raise ModelError(f'Sentence Transformers 本地加载失败（{type(exc).__name__}）；不执行模型目录中的自定义代码。') from None
        if self.model.get_sentence_embedding_dimension()!=s['dim']:raise ModelError('Sentence Transformers 实际维度与 dim 不一致。')
        if not callable(getattr(self.model,'encode_query',None)) or not callable(getattr(self.model,'encode_document',None)):
            raise ModelError('该 Sentence Transformers 环境缺少 query/document 编码接口，请安装 5.x 兼容版本。')
        self.max_tokens=min(s['max_tokens'],int(self.model.max_seq_length))
        self.prompt_bytes={}
        for mode in ('query','document'):
            options=s.get('options',{});name=options.get(mode+'_prompt_name')
            if mode+'_prompt' in options:prompt=options[mode+'_prompt']
            elif name:
                if name not in self.model.prompts:raise ModelError(f'Sentence Transformers 未提供配置的 {mode}_prompt_name。')
                prompt=self.model.prompts[name]
            else:
                names=('query',) if mode=='query' else ('document','passage','corpus')
                name=next((name for name in names if name in self.model.prompts),getattr(self.model,'default_prompt_name',None))
                prompt=self.model.prompts.get(name,'')
            self.prompt_bytes[mode]=len(prompt.encode('utf-8'))
        self.capabilities=capabilities_for('sentence-transformers')
        self.diagnostics={'sdk':_sdk_versions('sentence-transformers','torch'),'device':self.device,'model_dir':str(root),'offline':s.get('offline',True),'max_tokens':self.max_tokens}
    def raw(self,texts,query=False):
        options=self.s.get('options',{});mode='query' if query else 'document'
        params={'batch_size':self.s.get('batch_size',16),'convert_to_numpy':True,'normalize_embeddings':False,'show_progress_bar':False}
        if mode+'_prompt_name' in options:params['prompt_name']=options[mode+'_prompt_name']
        elif mode+'_prompt' in options:params['prompt']=options[mode+'_prompt']
        # Keep standard model prompts and task routing unless explicitly overridden.
        method=self.model.encode_query if query else self.model.encode_document
        with self._lock:values=method(texts,**params)
        return validate_vectors(values,len(texts),self.s['dim'])
    def close(self):
        with self._lock:self.model=None


PageEmbedder=EmbeddingManager


def create_raw_embedder(settings:dict,*,worker=True):
    """Return chunk-level vectors; only EmbeddingManager aggregates page vectors."""
    settings=copy.deepcopy(settings)
    info=descriptor(settings['adapter'],'embedding');name=canonical_adapter(settings['adapter'],'embedding')
    if info['role']!='embedding':raise ModelError('适配器不支持向量化。')
    if info['execution']=='python' and worker and settings.get('python'):
        from .model_runtime import ModelWorker
        return ModelWorker('embedding',settings)
    if info['execution']=='python' and worker and packaged():raise ModelError('本地嵌入需要登记 Python 环境。')
    if name in _CUSTOM_FACTORIES:return _CUSTOM_FACTORIES[name](settings)
    if name=='fastembed':return LocalEmbedding(settings)
    if name=='sentence-transformers':return SentenceTransformersEmbedding(settings)
    return HTTPEmbedding(settings)

def create_raw_vision(profile:dict,*,worker=True,allow_upload=False):
    """Legacy/internal adapter access; generic application calls use create_vision."""
    if 'vision' not in profile:raise ModelError('当前配置没有 OCR 角色。')
    s=copy.deepcopy(profile['vision']);info=descriptor(s['adapter'],'vision');name=canonical_adapter(s['adapter'],'vision')
    if info['role']!='vision':raise ModelError('适配器不支持 OCR。')
    if name=='file-vision':
        from .ocr.file_api import FileAPIVision
        return FileAPIVision(s,authorized=allow_upload or not requires_consent(profile,['vision']))
    if info['execution']=='python' and worker and s.get('python'):
        from .model_runtime import ModelWorker
        return ModelWorker('vision',s)
    if info['execution']=='python' and worker and packaged():raise ModelError('打包 GUI 需要登记已有本地 Python 环境，或配置本地／云端 HTTP 服务。')
    if name in _CUSTOM_FACTORIES:return _CUSTOM_FACTORIES[name](s)
    if info['execution']=='http':return HTTPVision(s)
    from .ocr.ppocr import PPOcrEngine
    root=Path(s.get('cache_dir') or cache_dir('paddlex'));os.environ['PADDLE_PDX_CACHE_HOME']=str(root)
    os.environ.setdefault('FLAGS_allocator_strategy','auto_growth')
    with library_lock(root,timeout=300):raw=PPOcrEngine(device=s.get('device','auto'),lang=s.get('lang','chinese_cht'),model_dirs={key:s[key] for key in ('det_model_dir','rec_model_dir') if s.get(key)},model_names={key:s[key] for key in ('det_model_name','rec_model_name') if s.get(key)},model=s['model'],options=s.get('options',{}),offline=s.get('offline',True),cpu_threads=s.get('cpu_threads',2),det_limit_side_len=s.get('det_limit_side_len'))
    return raw


def create_vision(profile:dict,*,worker=True,allow_upload=False):
    s=require_cloud_role(profile,'vision')
    return ParserManager(s,create_raw_vision(profile,worker=worker,allow_upload=allow_upload))

def create_vision_pool(profile:dict,*,allow_upload=False):
    settings=require_cloud_role(profile,'vision')
    count=settings.get('concurrency',profile.get('workers',1))
    if type(count) is not int or not 1<=count<=32:raise ModelError('OCR concurrency 必须为 1–32。')
    owned=[]
    try:
        for _ in range(count):owned.append(create_vision(profile))
        return owned
    except BaseException:
        close_vision_pool(owned);raise

def close_vision_pool(engines):
    seen=set()
    for engine in engines:
        if engine is None or id(engine) in seen:continue
        seen.add(id(engine))
        if hasattr(engine,'close'):engine.close()

def create_embedder(profile:dict,*,worker=True):
    s=copy.deepcopy(require_cloud_role(profile,'embedding'))
    return EmbeddingManager(s,create_raw_embedder(s,worker=worker))
