"""Allowlisted engine/protocol descriptions shared by host and model worker."""
from __future__ import annotations

import copy
from .contracts import Capabilities, ModelError

COMMON_FIELDS = {'adapter', 'deployment', 'transport', 'provider', 'retries', 'model', 'model_dir',
                 'model_revision', 'python', 'cache_dir', 'device', 'offline',
                 'timeout', 'base_url', 'key_ref', 'key_env', 'options'}
OCR_FIELDS = {'lang', 'det_model_dir', 'rec_model_dir', 'det_model_name',
              'rec_model_name', 'cpu_threads', 'det_limit_side_len', 'chunk_pages',
              'chunk_mb', 'render_dpi', 'concurrency'}
EMBEDDING_FIELDS = {'dim', 'max_tokens', 'batch_size', 'concurrency',
                    'query_prefix', 'document_prefix'}
PADDLE_OPTIONS = {'det_model_dir', 'rec_model_dir', 'det_model_name', 'rec_model_name',
                  'text_detection_model_name', 'text_recognition_model_name',
                  'text_detection_model_dir', 'text_recognition_model_dir',
                  'use_doc_orientation_classify', 'use_doc_unwarping',
                  'use_textline_orientation', 'enable_mkldnn', 'ocr_version',
                  'cpu_threads', 'det_limit_side_len', 'text_det_limit_side_len',
                  'text_recognition_batch_size', 'text_rec_score_thresh'}
ST_OPTIONS = {'query_prompt_name', 'document_prompt_name', 'query_prompt',
              'document_prompt', 'truncate_dim'}
HTTP_OPTIONS = {'temperature', 'max_tokens', 'num_ctx'}


def _description(role, execution, capabilities, options=(), default_deployment='local'):
    return {'kind': default_deployment, 'role': role,
            'roles': ['ocr' if role == 'vision' else 'embedding'],
            'execution': execution, 'transport': execution,
            'fields': sorted(COMMON_FIELDS | (OCR_FIELDS if role == 'vision' else EMBEDDING_FIELDS)),
            'options': sorted(options), 'capabilities': capabilities.to_dict()}


IMAGE = Capabilities(parse_image=True, blocks=True, thread_safe=True)
HTTP_IMAGE = Capabilities(parse_image=True, thread_safe=True, cancellation=True, retry_safe=False)
FILE_IMAGE = Capabilities(parse_image=True, file_pages=True, blocks=True,
                          thread_safe=True, cancellation=True, retry_safe=False)
EMBED = Capabilities(embed_documents=True, embed_query=True, thread_safe=True)
HTTP_EMBED = Capabilities(embed_documents=True, embed_query=True, thread_safe=True,
                          cancellation=True, retry_safe=False)
PROVIDERS = {
    'ppocr': _description('vision', 'python', IMAGE, PADDLE_OPTIONS),
    'fastembed': _description('embedding', 'python', EMBED, {'threads'}),
    'sentence-transformers': _description('embedding', 'python', EMBED, ST_OPTIONS),
    'openai-vision': _description('vision', 'http', HTTP_IMAGE, HTTP_OPTIONS, 'cloud'),
    'openai-embed': _description('embedding', 'http', HTTP_EMBED, (), 'cloud'),
    'ollama-vision': _description('vision', 'http', HTTP_IMAGE, HTTP_OPTIONS),
    'ollama-embed': _description('embedding', 'http', HTTP_EMBED),
    'file-vision': _description('vision', 'http', FILE_IMAGE, (), 'cloud'),
}
ALIASES = {'paddleocr': 'ppocr', 'cloud-vision': 'openai-vision',
           'cloud-embed': 'openai-embed', 'cloud-file-vision': 'file-vision',
           'sentence_transformers': 'sentence-transformers'}
for _alias, _canonical in ALIASES.items():
    PROVIDERS[_alias] = copy.deepcopy(PROVIDERS[_canonical]) | {'canonical': _canonical}
CUSTOM_FACTORIES = {}


def canonical_adapter(name: str, role: str | None = None) -> str:
    if name in {'openai-compatible', 'openai'}:
        name = 'openai-vision' if role in {'vision', 'ocr'} else 'openai-embed'
    elif name == 'ollama':
        name = 'ollama-vision' if role in {'vision', 'ocr'} else 'ollama-embed'
    return ALIASES.get(name, name)


def descriptor(name: str, role: str | None = None) -> dict:
    name = canonical_adapter(name, role)
    if name not in PROVIDERS:
        raise ModelError(f'未知模型适配器：{name}。请选择已注册引擎／协议。')
    return PROVIDERS[name]


def public_descriptors() -> dict:
    return copy.deepcopy({name: item for name, item in PROVIDERS.items() if name not in ALIASES})


def capabilities_for(name: str, role: str | None = None) -> Capabilities:
    return Capabilities.from_dict(descriptor(name, role)['capabilities'])


def is_file_parser(engine) -> bool:
    capabilities = getattr(engine, 'capabilities', None)
    if isinstance(capabilities, dict):
        return capabilities.get('file_pages') is True
    return isinstance(capabilities, Capabilities) and capabilities.file_pages


def register(name: str, *, role: str, execution: str, factory,
             capabilities: Capabilities, options=(), deployment='local') -> None:
    if name in PROVIDERS or role not in {'vision', 'embedding'} or execution not in {'python', 'http'} or deployment not in {'local', 'cloud'} or not callable(factory):
        raise ModelError('提供者注册无效或重复。')
    PROVIDERS[name] = _description(role, execution, capabilities, options, deployment)
    CUSTOM_FACTORIES[name] = factory
