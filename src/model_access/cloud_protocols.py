"""Native cloud protocols and durable, selected-page parser requests.

No inference SDK is imported. Signed object URLs are private transport data;
service API credentials are never forwarded to uploads or result downloads.
"""
from __future__ import annotations

import base64
import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import io
import json
from pathlib import Path
import re
import random
import ssl
import tempfile
import threading
import time
import unicodedata
import uuid
from urllib.parse import quote, urlparse
import zipfile

import numpy as np
import pymupdf
import requests
from urllib3.exceptions import HTTPError as UrllibHTTPError, ReadTimeoutError as UrllibReadTimeout, SSLError as UrllibSSLError

from ..runtime_paths import temp_dir
from ..ocr.pdf import PDF_IO_LOCK
from ..ocr.quality import enrich_paddle
from .contracts import Capabilities, ModelError, ParseResult, ProcessingCancelled, ParserDeferred
from .normalizers import normalize_result
from .blank_pages import resolve_blank_echo
from .bailian_direct import DirectRouteError
from .concurrency import automatic_concurrency,slots
from .cloud_transport import CloudTransport
from .embedding_endpoints import SPECIAL_EMBEDDING_PROTOCOLS, embed_texts, embedding_prefixes
from .ocr_endpoints import OCR_ENDPOINTS, recognize_page
from .fragment_window import FragmentWindow, remove_fragment, reserve_temp
from .parser_jobs import (ParseRequestStore, file_digest, parser_recipe, iter_selected, page_groups, pdf_upload_plan,
                          service_semantics, source_pages, split_selected)

PROTOCOLS={'paddle-jobs':'paddleocr-api','mineru-batch':'mineru-api','openai':'openai-compatible'}
PARSER_CAPS=Capabilities(parse_image=True,file_pages=True,blocks=True,thread_safe=True,cancellation=True,retry_safe=False)
EMBED_CAPS=Capabilities(embed_documents=True,embed_query=True,thread_safe=True,cancellation=True,retry_safe=False)

# This bounds one resource transfer, not the remote asynchronous parsing job.
# A peer which keeps dripping bytes must not hold a parser worker indefinitely.
RESOURCE_DOWNLOAD_SECONDS=600


def _protocol(service):
    from .services import service_protocol
    explicit=service.get('protocol')
    return service_protocol(service|{'protocol':PROTOCOLS.get(explicit,explicit)}) if isinstance(explicit,str) else service_protocol(service)


def _service_caps(service,frozen=None):
    # frozen is supplied only by resolved server-side job snapshots, never from
    # an arbitrary renderer argument. Do not consult today's presets on resume.
    if frozen is None:
        from .services import service_capabilities
        return service_capabilities(service|{'protocol':_protocol(service)})
    if not isinstance(frozen,dict):raise ModelError('冻结能力声明必须是对象。')
    try:
        if len(json.dumps(frozen,allow_nan=False).encode())>65536:raise ValueError()
    except (ValueError,TypeError):raise ModelError('冻结能力声明格式无效。') from None
    caps=copy.deepcopy(frozen)
    ranges={'max_pages_per_request':(1,1000),'per_file_pages':(1,1000),'recommended_pages_per_request':(1,1000),
            'max_bytes':(1,200_000_000),'max_input_tokens':(32,128000),'max_batch':(1,64),'batch_size':(1,64)}
    for field,(low,high) in ranges.items():
        if field in caps and (type(caps[field]) is not int or not low<=caps[field]<=high):raise ModelError(f'冻结能力 {field} 超出硬范围。')
    if 'max_pages_per_request' in caps and 'per_file_pages' in caps and caps['max_pages_per_request']!=caps['per_file_pages']:raise ModelError('冻结能力页数声明不一致。')
    dimensions=caps.get('supported_dimensions',[])
    if not isinstance(dimensions,list) or len(dimensions)>64 or any(type(value) is not int or not 1<=value<=8192 for value in dimensions):raise ModelError('冻结能力向量维度列表无效。')
    default_dimension=caps.get('default_dimension')
    if default_dimension is not None and (type(default_dimension) is not int or not 1<=default_dimension<=8192 or dimensions and default_dimension not in dimensions):raise ModelError('冻结能力默认向量维度无效。')
    for field in ('supported_ocr_modes','languages','supported_languages'):
        values=caps.get(field,[])
        if not isinstance(values,list) or len(values)>128 or any(not isinstance(value,str) or not value or len(value)>100 for value in values):raise ModelError('冻结能力选项列表无效。')
    for field in ('supports_ocr_mode','supports_language','supports_table','supports_formula','supports_page_range'):
        if field in caps and type(caps[field]) is not bool:raise ModelError('冻结能力开关必须是布尔值。')
    runtime=caps.get('runtime_defaults',{})
    if not isinstance(runtime,dict):raise ModelError('冻结能力运行参数必须是对象。')
    for field,low,high in (('timeout',1,600),('retries',0,3),('concurrency',1,32),('poll_interval',.001,60),('poll_timeout',.001,86400)):
        if field in runtime and (type(runtime[field]) not in (int,float) or not low<=runtime[field]<=high):raise ModelError('冻结能力运行参数超出硬范围。')
        if field in {'retries','concurrency'} and field in runtime and type(runtime[field]) is not int:raise ModelError('冻结能力重试和并发参数必须是整数。')
    return caps


def _url(base,path,prefix=''):
    base=base.rstrip('/')
    if prefix and base.endswith(prefix):return base+path
    if prefix and not urlparse(base).path.rstrip('/'):return base+prefix+path
    return base+path


def _check(control,source=None,*,cancel_only=False):
    callback=getattr(control,'cancel_only',control) if cancel_only else control
    if callback is None:return
    allowed=callback(source) if source is not None else callback()
    if not allowed:raise ProcessingCancelled('云端任务已取消；已有远端任务与成功结果保留供续传。')


def _wait(seconds,control,source=None):
    end=time.monotonic()+seconds;wake=threading.Event()
    while True:
        _check(control,source,cancel_only=True)
        remaining=end-time.monotonic()
        if remaining<=0:return
        wake.wait(min(.1,remaining))


_ERROR_WORDS=set('a an the is are was were be been being to of for from in on at by with and or not no please try again later request response server service internal system temporary temporarily unavailable busy queue full exceeded exceed exceeds maximum minimum limit limits quota daily rate too many requests invalid incorrect expired missing required unsupported support supported file files document documents pdf image images format type size pages page count parsing parse parsed processing process extraction extract failed failure error corrupt corrupted empty model models parameter parameters input output token key api access authentication authorization permission denied timeout timed out connection network upload uploaded download content cannot unable could can do does match found exist exists notfound invalidapikey accessdenied badrequest quotaexceeded ratelimitexceeded'.split())
_ERROR_ZH=re.compile('|'.join(re.escape(value) for value in sorted([
    '任务正在排队','并发数超限','服务繁忙','任务排队超时','请求体过大','不支持的模型','资源不存在',
    '文件格式不支持','请上传符合要求的文件类型','文件内容无法解析','文件大小超出限制','文件页数超过限制',
    '文件URL无法识别','文件无法访问','文件损坏','文件为空','空文件','模型参数错误','模型不存在','请检查模型名',
    '请求参数错误','参数无效','参数错误','请根据提示修正','任务提交队列已满','任务不存在','任务已过期',
    '解析失败','识别失败','处理失败','处理超时','系统错误','内部错误','服务不可用','请求频率过高',
    '已达每日页数上限','超过每日限额','配额不足','权限不足','认证失败','无效','过期','缺失',
    '请稍后重试','请检查文件','请检查模型','请检查参数','请检查凭据','内容已隐藏','地址已隐藏','凭据已隐藏',
],key=len,reverse=True)))
_ERROR_WORDS.update('capacity concurrency overloaded throttled throttling upstream gateway backend deadline exhausted exceeded payload large malformed credentials forbidden unauthorized validation deployment warming queued pending retry after'.split())


def _safe_reason(value,secrets=()):
    """Only short diagnostic vocabulary is public, never arbitrary model output.

    Even a provider's message/errorMsg can echo input documents, credentials or
    signed URLs. Unknown prose is deliberately omitted instead of logged whole.
    """
    if not isinstance(value,str) or not value.strip():return None
    if len(value)>1024:return '详细原因已隐藏（超出诊断长度限制）。'
    value=' '.join(''.join(char for char in value if unicodedata.category(char) not in {'Cc','Cf'}).split())
    for secret in secrets:
        if secret:value=value.replace(secret,'[凭据已隐藏]')
    value=re.sub(r'https?://\S+|\b[A-Za-z]:[\\/]\S+|(?:^|\s)/(?:[^\s/]+/)+\S*','[地址已隐藏]',value,flags=re.I)
    value=re.sub(r'(?i)\b(?:bearer|token|api[_ -]?key|authorization)\s*[:=]?\s+[A-Za-z0-9._~+/-]{4,}','[凭据已隐藏]',value)
    value=re.sub(r'[\"\']([^\"\']{1,500})[\"\']','[内容已隐藏]',value)
    value=re.sub(r'\d{7,}','[内容已隐藏]',value)
    residue=_ERROR_ZH.sub('',value)
    words=re.findall(r'[A-Za-z][A-Za-z0-9_-]*',residue)
    if not words and not _ERROR_ZH.search(value):return '详细原因含非诊断内容，已隐藏。'
    if any(word.lower() not in _ERROR_WORDS for word in words):return '详细原因含非诊断内容，已隐藏。'
    residue=re.sub(r'[A-Za-z][A-Za-z0-9_-]*','',residue)
    if re.sub(r'[\d\s\W_]','',residue,flags=re.UNICODE):return '详细原因含非诊断内容，已隐藏。'
    return value[:240]


def _safe_identifier(value,secrets=()):
    if type(value) is int:return str(value) if abs(value)<10**12 else None
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}',value):return None
    if any(secret and secret in value for secret in secrets) or re.match(r'(?i)(?:sk-|bearer|token[=:])',value):return None
    return value


def _diagnostics(value,service=None,*,secrets=()):
    if not isinstance(value,dict):return {}
    if service:
        from ..processing import secret
        try:secrets=(*secrets,secret(service))
        except ModelError:pass
    sources=[value]
    for key in ('error','data'):
        if isinstance(value.get(key),dict):sources.append(value[key])
    if isinstance(value.get('data'),dict) and isinstance(value['data'].get('error'),dict):sources.append(value['data']['error'])
    result={}
    for field in ('code','traceId'):
        for source in sources:
            safe=_safe_identifier(source.get(field),secrets)
            if safe is not None:result[field]=safe;break
    for field in ('errorMsg','message','msg'):
        for source in reversed(sources):
            safe=_safe_reason(source.get(field),secrets)
            if safe:result['message']=safe;break
        if 'message' in result:break
    return result


def _diagnostic_suffix(details):
    parts=[]
    if details.get('code'):parts.append('供应商代码 '+details['code'])
    if details.get('message'):parts.append('原因：'+details['message'])
    if details.get('traceId'):parts.append('traceId '+details['traceId'])
    return (' '+ '；'.join(parts)) if parts else ''


def _rejection_summary(service,code):
    protocol=_protocol(service) if service else ''
    label={'paddleocr-api':'Paddle','mineru-api':'MinerU','dashscope':'Qwen','dashscope-ocr':'百炼 OCR'}.get(protocol,'云端')
    meanings={'401':'认证凭据无效','403':'认证或访问权限受限','10001':'上传文件为空','10002':'文件地址无法识别',
              '10003':'文件大小超限','10004':'文件格式不支持','10005':'文件内容无法解析','10006':'文件页数超限',
              '10007':'模型参数错误','10008':'请求参数错误','10009':'批次任务数量超限','10010':'任务提交队列已满',
              '11001':'远端任务不存在','11002':'远端任务已过期','11003':'远端解析失败','12001':'已达每日页数上限',
              '12002':'请求频率过高'} if protocol=='paddleocr-api' else {}
    return label+' 服务拒绝请求'+('：'+meanings[code] if code in meanings else '，请检查凭据、模型、参数及配额')+'。'


class NativeAPIError(ModelError):
    def __init__(self,value,service=None,*,summary=None):
        self.diagnostic=_diagnostics(value,service)
        self.code=self.diagnostic.get('code');self.trace_id=self.diagnostic.get('traceId')
        # Only documented/recognizable rejections prove that creation was not
        # accepted. An unknown/native internal code cannot justify a second POST.
        definite={'401','403','400','422','429','10001','10002','10003','10004','10005','10006','10007','10008','10009','10010','11001','11002','12001','12002',
                  'InvalidApiKey','InvalidParameter','InvalidParameterValue','InvalidRequest','InvalidRequestError','AuthenticationError','AccessDenied','Unauthorized','Forbidden','ModelNotFound','RateLimitExceeded','QuotaExceeded','InsufficientQuota',
                  'invalid_api_key','invalid_request_error','invalid_parameter','model_not_found','permission_denied'}
        self.definite=self.code in definite
        self.service_blocked=self.code in {'401','403','10007','InvalidApiKey','AuthenticationError','AccessDenied','Unauthorized','Forbidden','ModelNotFound','invalid_api_key','model_not_found','permission_denied'}
        if service and service.get('type') == 'embedding':
            self.temporarily_unavailable = self.code in {
                '429', '503', 'RateLimitExceeded', 'TooManyRequests', 'Throttling',
                'ServiceUnavailable', 'rate_limit_exceeded', 'QuotaExceeded', 'InsufficientQuota',
            }
        if service and self.code in {'12002','10010','503','RateLimitExceeded','TooManyRequests','Throttling','ServiceUnavailable','rate_limit_exceeded'}:
            # Some native APIs report throttling inside HTTP 200. It shares the
            # same adaptive allowance without adding a request/retry attempt.
            slots.feedback(service,congested=True)
        super().__init__((summary or _rejection_summary(service,self.code))+_diagnostic_suffix(self.diagnostic))


def _tls_failure(error):
    """Unwrap requests/urllib3 exceptions without publishing any exception text."""
    pending = [error]
    seen = set()
    interrupted = False
    while pending and len(seen) < 24:
        exc = pending.pop()
        if id(exc) in seen:
            continue
        seen.add(id(exc))
        reason = getattr(exc, 'reason', None)
        if isinstance(exc, ssl.SSLCertVerificationError) or reason == 'CERTIFICATE_VERIFY_FAILED':
            return 'certificate'
        if isinstance(exc, (ssl.SSLEOFError, ConnectionResetError)) or reason == 'UNEXPECTED_EOF_WHILE_READING':
            interrupted = True
        links = (reason, exc.__cause__, exc.__context__, getattr(exc, 'original_error', None), *exc.args)
        pending.extend(link for link in links if isinstance(link, BaseException))
    return 'interrupted' if interrupted else 'unknown'


class ProtocolHTTPError(ModelError):
    def __init__(self,status=None,*,uncertain=False,retry_after=None,network=None,diagnostic=None,semantic=None,phase=None,tls_failure=None):
        self.status=status;self.uncertain=uncertain;self.retry_after=retry_after;self.network=network
        self.tls_failure=tls_failure
        self.phase=phase
        self.temporarily_unavailable=bool(network and network!='SSLError' or status in {429,500,502,503,504})
        self.service_blocked=network=='SSLError' or status in {401,403,404}
        self.diagnostic=diagnostic or {};self.code=self.diagnostic.get('code');self.trace_id=self.diagnostic.get('traceId')
        categories={'ConnectTimeout':'建立连接超时','ReadTimeout':'等待响应超时','ProxyError':'代理连接失败',
                    'SSLError':'TLS 证书或握手失败','ConnectionError':'网络连接失败','ChunkedEncodingError':'响应传输中断','Timeout':'请求超时'}
        message=f'云端协议请求失败（HTTP {status}）。' if status else f'云端{categories.get(network,"连接失败或超时")}（{network or "NetworkError"}）。'
        if network == 'SSLError':
            message = {
                'certificate': 'TLS 证书验证失败（SSLError）。请核对服务地址、系统时间和证书信任设置。',
                'interrupted': 'TLS 连接意外中断（SSLError）。请检查网络及代理到模型服务的连接，恢复后重试。',
            }.get(tls_failure, 'TLS 安全连接失败（SSLError）。请检查网络、代理及服务证书后重试。')
        elif network == 'ProxyError':
            message += '请检查系统代理是否可用，以及代理能否连接模型服务。'
        label={'submit':'提交解析任务','poll':'查询解析状态','download':'下载解析结果','upload':'上传原件分片','embedding':'请求向量化','llm':'请求文本对话','request':'接口请求'}.get(phase)
        if label:message='阶段：'+label+'。'+message
        if semantic:message+=semantic
        if uncertain:message+='提交状态不确定，需按已有请求记录查询；不会自动重复提交。'
        super().__init__(message+_diagnostic_suffix(self.diagnostic))


class RequestInProgress(ModelError):
    pass


class ResourceDownloadTimeout(ModelError):
    inconclusive=True
    pending_recovery=True
    def __init__(self):
        super().__init__('解析结果下载超过单次传输安全时限；远端任务已保留，可重新读取结果。')


class RemotePollTimeout(ModelError):
    inconclusive=True
    pending_recovery=True

    def __init__(self):
        super().__init__('云端解析轮询已超时，远端任务 ID 已保留，可继续查询。')


class RemoteTaskFailed(NativeAPIError):
    def __init__(self,value,service):
        label={'paddleocr-api':'Paddle', 'mineru-api':'MinerU', 'llamaparse':'LlamaParse',
               'baidu-cloud-ocr':'百度智能云'}.get(_protocol(service), 'OCR')
        super().__init__(value,service,summary=label+' 远端解析失败，任务 ID 已保留；下次明确续传只重试失败分片。')


def send_request(method,url,*,transport,authenticated=True,**kwargs):
    """Single transport boundary for deterministic fault-injection tests."""
    return transport.request(method,url,authenticated=authenticated,**kwargs)


class CloudHTTP:
    def __init__(self,service,runtime=None):
        self.service=copy.deepcopy(service);runtime=runtime or {}
        self.timeout=runtime.get('timeout',120);self.retries=runtime.get('retries',2)
        self.transport=CloudTransport(service);self.on_retry=None

    def _send(self,method,url,*,auth=True,**kwargs):
        return send_request(method,url,transport=self.transport,authenticated=auth,**kwargs)

    def close(self):self.transport.close()

    def _retry_event(self,source,phase,error,attempt,attempts,delay):
        if not self.on_retry:return
        category='服务限流' if error.status==429 else '服务暂不可用' if error.status else '等待网络恢复'
        label={'poll':'查询解析状态','download':'下载解析结果','upload':'上传原件分片','embedding':'请求向量化'}.get(phase,'接口请求')
        self.on_retry(source,'rate_wait' if error.status==429 else 'network_wait',
            f'{label}：{category}；{delay:g} 秒后进行第 {attempt+1}/{attempts-1} 次重试。已完成成果保留。')

    def request(self,method,url,*,auth=True,control=None,source=None,creation=False,replayable=False,max_bytes=64*1024*1024,phase=None,retry_limit=None,download_progress=None,before_send=None,poll_deadline=None,download_file=None,**kwargs):
        phase=phase or ('submit' if creation else 'download' if not auth else 'poll' if method=='GET' else 'embedding' if self.service.get('type')=='embedding' else 'request')
        if download_file is not None and (method!='GET' or phase!='download' or auth):
            raise ValueError('文件输出仅用于无凭据的结果下载。')
        parsed=urlparse(url)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password:raise ModelError('云端协议返回了无效的资源地址。')
        if parsed.scheme=='http' and parsed.hostname not in {'localhost','127.0.0.1','::1'}:raise ModelError('非本机资源必须使用 HTTPS。')
        headers=dict(kwargs.pop('headers',{}));key=''
        if auth:
            from ..processing import secret
            key=secret(self.service)
            if self.service.get('protocol') == 'textin-ocr':
                if not key or not self.service.get('workspace_id'):
                    raise ModelError('请填写 TextIn App ID 和 Secret Code。')
                headers['x-ti-app-id'] = self.service['workspace_id']
                headers['x-ti-secret-code'] = key
            elif key and self.service.get('protocol') == 'gemini-multimodal':
                headers['x-goog-api-key'] = key
            elif key:headers['Authorization']='Bearer '+key
        retries=self.retries if retry_limit is None else max(0,min(self.retries,retry_limit))
        attempts=1 if creation or method!='GET' and not replayable else 1+retries
        stream=kwargs.get('data');stream_position=None
        if attempts>1 and hasattr(stream,'read'):
            try:stream_position=stream.tell();stream.seek(stream_position)
            except (OSError,ValueError,AttributeError):attempts=1
        download_deadline=time.monotonic()+RESOURCE_DOWNLOAD_SECONDS if phase=='download' else None
        deadline=poll_deadline if poll_deadline is not None else download_deadline
        def remaining():
            if deadline is None:return self.timeout
            left=deadline-time.monotonic()
            if left<=0:
                if poll_deadline is not None:raise RemotePollTimeout()
                raise ResourceDownloadTimeout()
            return min(self.timeout,left)
        def may_send(*args):
            remaining()
            return control is None or control(*args)
        @contextmanager
        def exchange(attempt):
            with slots.lease(self.service,control=may_send,source=source):
                timeout=remaining()
                if not attempt and before_send:before_send()
                with self._send(method,url,auth=auth,headers=headers,timeout=(min(10,timeout),timeout),allow_redirects=False,stream=True,**kwargs) as response:
                    yield response
        for attempt in range(attempts):
            _check(control,source)
            try:
                if attempt and stream_position is not None:stream.seek(stream_position)
                with exchange(attempt) as response:
                    remaining()
                    if not 200<=response.status_code<300:
                        from ..processing import _retry_after
                        details={};error_body=bytearray()
                        try:
                            chunks=self._response_chunks(response,incremental=True) if deadline is not None else response.iter_content(4096)
                            for chunk in chunks:
                                if not creation:_check(control,source,cancel_only=True)
                                remaining()
                                error_body.extend(chunk)
                                if len(error_body)>16384:break
                            if len(error_body)<=16384:details=_diagnostics(json.loads(error_body),secrets=(key,))
                        except ModelError:raise
                        except (ValueError,UnicodeError,requests.RequestException):pass
                        semantic=_rejection_summary(self.service,details.get('code')) if details.get('code') else None
                        raise ProtocolHTTPError(response.status_code,uncertain=creation and response.status_code>=500,retry_after=_retry_after(getattr(response,'headers',{})),diagnostic=details,semantic=semantic,phase=phase)
                    body=bytearray();last_report=0.;received=0
                    if download_file is not None:
                        # A retry starts a fresh transfer, even if the first
                        # connection failed after delivering most of a ZIP.
                        download_file.seek(0)
                        download_file.truncate()
                    total=None
                    if phase=='download':
                        try:total=int(response.headers.get('Content-Length',''))
                        except (ValueError,TypeError):pass
                        if total is not None and total>max_bytes:raise ModelError('云端结果超过安全大小上限，请减小解析分片。')
                        if response.headers.get('Content-Encoding','identity').lower()!='identity':total=None
                        if download_progress:download_progress(0,total)
                    for chunk in self._response_chunks(response,incremental=deadline is not None):
                        # Finish reading a successful creation response so that
                        # its remote ID can be saved even if cancellation arrives.
                        if not creation:_check(control,source,cancel_only=True)
                        remaining()
                        received+=len(chunk)
                        if received>max_bytes:raise ModelError('云端结果超过安全大小上限，请减小解析分片。')
                        if download_file is None:
                            body.extend(chunk)
                        elif download_file.write(chunk)!=len(chunk):
                            raise ModelError('结果临时文件写入不完整，请检查可用空间。')
                        now=time.monotonic()
                        if download_progress and now-last_report>=1:
                            download_progress(received,total);last_report=now
                    if download_file is not None:
                        download_file.seek(0)
                    if download_progress:download_progress(received,total)
                    slots.feedback(self.service,success=True)
                    if attempt and self.on_retry:
                        self.on_retry(source,'embed' if phase=='embedding' else 'parser_download' if phase=='download' else 'parser_poll' if phase=='poll' else 'parser_submit','网络请求已恢复，正在保存已取得的结果。')
                    return bytes(body) if download_file is None else received
            except DirectRouteError as exc:
                # Route discovery runs before a provider socket is opened.
                # Stop subsequent batches and let an explicit retry re-resolve.
                self.transport.invalidate(url,auth)
                _check(control,source,cancel_only=True)
                raise ProtocolHTTPError(network="DirectRouteError", phase=phase, semantic=str(exc)) from None
            except requests.exceptions.SSLError as exc:
                # TLS failures can also occur while reading a creation response,
                # after the server has accepted the job. Do not infer no submit.
                self.transport.invalidate(url,auth)
                raise ProtocolHTTPError(uncertain=creation,network='SSLError',phase=phase,tls_failure=_tls_failure(exc)) from None
            except (requests.ConnectionError,requests.Timeout,requests.exceptions.ChunkedEncodingError) as exc:
                self.transport.invalidate(url,auth)
                _check(control,source,cancel_only=True)
                network=next((name for name in ('ConnectTimeout','ReadTimeout','ProxyError','ChunkedEncodingError','ConnectionError','Timeout') if isinstance(exc,getattr(requests.exceptions,name))), 'ConnectionError')
                error=ProtocolHTTPError(uncertain=creation,network=network,phase=phase)
                if network in {'ConnectTimeout','ReadTimeout','Timeout'}:slots.feedback(self.service,congested=True)
            except ProtocolHTTPError as exc:
                _check(control,source,cancel_only=True)
                error=exc
                if exc.status in {429,503}:slots.feedback(self.service,congested=True)
                if exc.status not in {429,500,502,503,504}:raise
            if attempt+1>=attempts:raise error
            delay=error.retry_after if error.retry_after is not None else min(2**attempt,10)
            if delay>30:raise error
            if phase=='vision' and error.retry_after is None:delay+=random.uniform(0,delay/4)
            if deadline is not None:delay=min(delay,max(0,deadline-time.monotonic()))
            self._retry_event(source,phase,error,attempt,attempts,delay)
            # A cancelled operation never waits for connectivity. An explicit
            # pause blocks a new retry even when a previously issued parse is
            # allowed to finish caching its current successful response.
            _wait(delay,control,source)
            _check(getattr(control,'retry_control',control),source)

    @staticmethod
    def _response_chunks(response,*,incremental=False):
        # iter_content(65536) waits for a full buffer. A slow but non-idle peer
        # can prevent both cancellation checks and any visible progress forever.
        # urllib3 read1 returns the available bytes after one underlying read.
        read=getattr(getattr(response,'raw',None),'read1',None) if incremental else None
        if not callable(read):
            yield from response.iter_content(65536)
            return
        try:
            while True:
                chunk=read(65536,decode_content=True)
                if not chunk:return
                yield chunk
        except UrllibHTTPError as exc:
            if isinstance(exc,UrllibReadTimeout):raise requests.ReadTimeout() from None
            if isinstance(exc,UrllibSSLError):raise requests.exceptions.SSLError() from None
            raise requests.ConnectionError(str(exc)) from None

    def json(self,method,url,**kwargs):
        body=self.request(method,url,**kwargs)
        try:value=json.loads(body)
        except (ValueError,UnicodeError):raise ModelError('云端返回的 JSON 格式无效。') from None
        if not isinstance(value,dict):raise ModelError('云端返回的 JSON 必须是对象。')
        return value


def _api_data(value,service=None):
    if value.get('code') is not None and type(value['code']) not in (int,str):raise ModelError('云端响应的状态码格式无效。')
    if value.get('code') not in (None,0,'0',''):raise NativeAPIError(value,service)
    data=value.get('data')
    if not isinstance(data,dict):raise ModelError('云端结果缺少 data 对象。')
    return data


class CloudLLM:
    """Minimal text completion client; generation POSTs are never replayed."""

    def __init__(self, service, control=None):
        from .services import service_capabilities, require_endpoint_compatibility
        if service.get('type') != 'llm' or _protocol(service) != 'openai-compatible':
            raise ModelError('文本对话须使用 OpenAI 兼容 LLM 服务。')
        require_endpoint_compatibility(service)
        self.service=copy.deepcopy(service);self.control=control
        self.http=CloudHTTP(service,service.get('runtime',service_capabilities(service)['runtime_defaults']))

    def chat(self, messages):
        if (not isinstance(messages,list) or not messages or any(
                not isinstance(item,dict) or item.get('role') not in {'user','system','assistant'}
                or not isinstance(item.get('content'),str) or not item['content'].strip() for item in messages)):
            raise ModelError('文本对话输入必须是非空消息。')
        result=self.http.json('POST',_url(self.service['base_url'],'/chat/completions'),
            json={'model':self.service['model'],'messages':messages,'stream':False},
            control=self.control,phase='llm',replayable=False)
        _check(self.control)
        choices=result.get('choices')
        if not isinstance(choices,list) or not choices or not isinstance(choices[0],dict):
            raise ModelError('LLM 响应缺少有效的文本结果。')
        choice=choices[0]
        if choice.get('finish_reason') == 'length':raise ModelError('LLM 测试输出被截断，尚未完成文本验证。')
        if choice.get('finish_reason') != 'stop':raise ModelError('LLM 测试未正常结束或未返回普通文本。')
        message=choice.get('message')
        text=message.get('content') if isinstance(message,dict) else None
        if not isinstance(text,str) or not text.strip():raise ModelError('LLM 测试未返回非空文本。')
        return text

    def close(self):self.http.close()


class CloudEmbedding:
    capabilities=EMBED_CAPS
    device='remote'
    retry_safe=False
    def __init__(self,service,dimension,control=None,*,frozen_capabilities=None):
        if service.get('type')!='embedding':raise ModelError('所选服务不是向量化模型。')
        self.service=copy.deepcopy(service);self.dim=dimension;self.control=control
        self.name=f"{service['provider']}:{service['model']}";self.protocol=_protocol(service)
        from .services import require_endpoint_compatibility
        require_endpoint_compatibility(service|{'protocol':self.protocol})
        self.caps=_service_caps(service,frozen_capabilities)
        self.max_input_tokens=self.caps.get('max_input_tokens',512)
        self.max_batch=self.caps.get('max_batch',self.caps.get('batch_size',10))
        self.http=CloudHTTP(service,service.get('runtime',self.caps.get('runtime_defaults')))
        supported=self.caps.get('supported_dimensions',[])
        if dimension is not None and (type(dimension) is not int or dimension<1 or supported and dimension not in supported):raise ModelError('业务向量维度不受该服务支持。')
        if dimension is None and self.protocol=='dashscope':raise ModelError('原生向量协议须指定业务维度。')
        self.actual_dimension=None
        if self.protocol not in {'dashscope','openai-compatible',*SPECIAL_EMBEDDING_PROTOCOLS}:raise ModelError('所选服务不支持云端向量协议。')

    def set_control(self,callback):self.control=callback

    def raw(self,texts,query=False):
        if not isinstance(texts,(list,tuple)) or not texts or any(not isinstance(text,str) or not text for text in texts):raise ModelError('向量输入须是非空文本数组。')
        if len(texts)>self.max_batch:raise ModelError('单次向量请求超过服务批量上限。')
        prefix = (embedding_prefixes(self.service)['query_prefix' if query else 'document_prefix']
                  if self.protocol == 'openai-compatible' else '')
        texts=[prefix+text for text in texts]
        if any(len(text.encode('utf-8'))+16>self.max_input_tokens for text in texts):raise ModelError('向量输入超过服务已声明输入上限，请缩小文本分块。')
        if self.protocol in SPECIAL_EMBEDDING_PROTOCOLS:
            values=embed_texts(self.service,self.http,texts,query=query,control=self.control)
            return self._validated(values,len(texts))
        if self.protocol=='dashscope':
            route='/services/embeddings/text-embedding/text-embedding'
            base=self.service['base_url'].rstrip('/')
            url=base if base.endswith(route) else _url(base,route,'/api/v1')
            payload={'model':self.service['model'],'input':{'texts':list(texts)},'parameters':{'text_type':'query' if query else 'document','dimension':self.dim,'output_type':'dense'}}
            result=self.http.json('POST',url,json=payload,control=self.control,replayable=True)
            if result.get('code') not in (None,'',0,'0') or result.get('status_code',200) not in (200,'200'):raise NativeAPIError(result,self.service)
            output=result.get('output')
            rows=output.get('embeddings') if isinstance(output,dict) else None
            index='text_index'
        else:
            result=self.http.json('POST',_url(self.service['base_url'],'/embeddings'),json={'model':self.service['model'],'input':list(texts)},control=self.control,replayable=True)
            rows=result.get('data');index='index'
        if not isinstance(rows,list) or any(not isinstance(row,dict) or type(row.get(index)) is not int for row in rows) or sorted(row[index] for row in rows)!=list(range(len(texts))):raise ModelError('向量响应数量或索引无效。')
        values=[row.get('embedding') for row in sorted(rows,key=lambda row:row[index])]
        return self._validated(values,len(texts))

    def _validated(self,values,count):
        from ..processing import validate_vectors
        dimension=self.dim or self.actual_dimension
        if dimension is None:
            if not values or not isinstance(values[0],list) or not values[0]:raise ModelError('向量响应维度无效。')
            dimension=len(values[0])
        result=validate_vectors(values,count,dimension)
        self.actual_dimension=result.shape[1]
        return result

    def close(self):self.http.close()


def create_raw_embedder(service,dimension=None,control=None,*,frozen_capabilities=None):
    return CloudEmbedding(service,dimension,control,frozen_capabilities=frozen_capabilities)


def _text(value):
    if isinstance(value,str):return value
    if isinstance(value,list):return '\n'.join(filter(None,(_text(item) for item in value)))
    if not isinstance(value,dict):return ''
    if isinstance(value.get('spans'),list):return ''.join(_text(span) for span in value['spans'])
    inline=value.get('content')
    if isinstance(inline,list) and all(isinstance(span,dict) and span.get('type') in {'text','equation_inline','code_inline','hyperlink'} for span in inline):return ''.join(_text(span) for span in inline)
    for key in ('text','block_content','table_body','html','latex','code_body','content','paragraph_content','title_content','list_items','table_content','equation_content','code_content','body','rows','cells','lines','spans','blocks','children'):
        if key in value:
            result=_text(value[key])
            if result:return result
    return ''


def _block(value,size=None,*,normalized_1000=False):
    block={'type':value.get('type',value.get('block_label','text')),'text':_text(value)}
    bbox=value.get('bbox',value.get('block_bbox'))
    if bbox is not None:
        if normalized_1000:block.update(bbox=[float(coordinate)/1000 for coordinate in bbox],coordinate_system='normalized')
        else:block.update(bbox=bbox,coordinate_system='pixels' if size and any(float(c)>1 for c in bbox) else 'normalized')
    if value.get('confidence') is not None:block['conf']=value['confidence']
    return block


def _page_size(value,fallback=None):
    for key in ('page_size','image_size','input_size'):
        size=value.get(key)
        if isinstance(size,(list,tuple)) and len(size)==2:return size
    for width,height in (('width','height'),('width_pt','height_pt'),('width_px','height_px'),('pageWidth','pageHeight')):
        if type(value.get(width)) in (int,float) and type(value.get(height)) in (int,float):return [value[width],value[height]]
    info=value.get('page_info')
    return _page_size(info,fallback) if isinstance(info,dict) else fallback


def _paddle_batch_job(data, row):
    """An invalid or ambiguous answer is never evidence of an empty batch."""
    if not isinstance(data,dict) or data.get('batchId',row['id']) != row['id']:
        raise ModelError('Paddle 批次号不一致，未重新上传。')
    results=data.get('extractResult')
    if not isinstance(results,list):
        raise ModelError('Paddle 批次查询缺少任务列表，未重新上传。')
    prior={entry['remote_id'] for entry in json.loads(row['remote_json'] or '{}').get('previous_attempts',[])}
    jobs=[]
    for item in results:
        job=item.get('jobId') if isinstance(item,dict) else None
        if not isinstance(job,str) or not job.strip() or job!=job.strip():
            raise ModelError('Paddle 批次查询的任务号无效，未重新上传。')
        if job not in prior:
            jobs.append(job)
    if len(jobs)>1:
        raise ModelError('Paddle 批次存在多个可能的任务，请核对记录，未重新上传。')
    return jobs[0] if jobs else None


def _paddle_lines(body):
    # JSON strings may contain Unicode line separators. Only the actual
    # JSONL delimiter terminates a record. Drop each raw record after use.
    for raw in io.BytesIO(body):
        if not raw.strip():
            continue
        try:
            line=json.loads(raw.decode('utf-8-sig'))
        except (ValueError,UnicodeError,RecursionError):
            raise ModelError('Paddle JSONL 结果无效。') from None
        if not isinstance(line,dict):
            raise ModelError('Paddle JSONL 结果无效。')
        yield line


def paddle_results(body,source_map,sizes,engine):
    pages=[]
    for line in _paddle_lines(body):
        result=line.get('result',line.get('data',line))
        if not isinstance(result,dict):raise ModelError('Paddle 结果缺少逐页解析数组。')
        entries=result.get('layoutParsingResults',result.get('ocrResults'))
        if not isinstance(entries,list):raise ModelError('Paddle 结果缺少逐页解析数组。')
        for index,item in enumerate(entries):
            if not isinstance(item,dict):raise ModelError('Paddle 逐页解析结果无效。')
            position=len(pages)
            if position>=len(source_map):raise ModelError('Paddle 结果页数超过上传分片。')
            pruned=item.get('prunedResult') or {};pruned=pruned.get('res',pruned)
            info=result.get('dataInfo') or {};info_pages=info.get('pages',[]) if isinstance(info,dict) else []
            info_index = index if len(info_pages)==len(entries) else position
            explicit_size=_page_size(pruned,_page_size(info_pages[info_index]) if info_index<len(info_pages) else None)
            size=explicit_size or sizes[position]
            blocks=[]
            if isinstance(pruned.get('parsing_res_list'),list):blocks=[_block(block,size) for block in pruned['parsing_res_list']]
            elif 'rec_texts' in pruned:
                scores=pruned.get('rec_scores',[]);polygons=pruned.get('rec_polys',[])
                for index,text in enumerate(pruned['rec_texts']):
                    block={'type':'text','text':text,'conf':scores[index] if index<len(scores) else None}
                    if index<len(polygons):block.update(polygon=polygons[index],coordinate_system='pixels')
                    blocks.append(block)
            markdown=item.get('markdown',{})
            text=markdown.get('text') if isinstance(markdown,dict) else markdown if isinstance(markdown,str) else None
            if text is None:text='\n'.join(block.get('text','') for block in blocks)
            if explicit_size is None:
                # PDF point sizes do not establish the provider's rendered pixel
                # coordinates. Preserve raw geometry without inventing a scale.
                for block in blocks:
                    for geometry in ('bbox','polygon'):
                        if geometry in block:block.setdefault('provider_geometry',{})[geometry]=block.pop(geometry)
                    block.pop('coordinate_system',None)
            page=normalize_result(ParseResult(text,blocks=blocks,page_size=size,engine=engine,
                source={'page_no':source_map[position]},metadata={'provider':'paddleocr','geometry_known':explicit_size is not None}))
            pages.append(enrich_paddle(page).to_dict())
    if len(pages)!=len(source_map):raise ModelError('Paddle 结果页数与上传分片不一致。')
    return {str(page):result for page,result in zip(source_map,pages)}


def mineru_results(body,source_map,sizes,engine,*,control=None):
    try:
        _check(control)
        source=io.BytesIO(body) if isinstance(body,(bytes,bytearray,memoryview)) else body
        with zipfile.ZipFile(source) as archive:
            members=archive.infolist()
            if len(members)>10000 or sum(info.file_size for info in members)>512*1024*1024:raise ModelError('MinerU ZIP 解压后大小超限。')
            candidates=[info for info in members if info.filename.lower().endswith('.json') and any(token in info.filename.lower() for token in ('middle','layout','content_list'))]
            candidates.sort(key=lambda info:('content_list' in info.filename.lower(),info.filename))
            payload=None
            for info in candidates:
                _check(control)
                if info.file_size>64*1024*1024:continue
                content=bytearray()
                with archive.open(info) as member:
                    while True:
                        _check(control)
                        chunk=member.read(65536)
                        if not chunk:break
                        content.extend(chunk)
                        if len(content)>64*1024*1024:raise ModelError('MinerU ZIP 结构化结果大小超限。')
                candidate=json.loads(content)
                del content
                _check(control)
                if isinstance(candidate,dict) and ('pdf_info' in candidate or candidate.get('schema')=='docvortex.middle' or 'pages' in candidate):payload=candidate;break
                if payload is None and isinstance(candidate,list):payload=candidate
    except ModelError:raise
    except (zipfile.BadZipFile,ValueError,UnicodeError):raise ModelError('MinerU ZIP 结构化结果无效。') from None
    if payload is None:raise ModelError('MinerU ZIP 不含受支持的逐页结构化结果。')
    mapped={};content_list=isinstance(payload,list)
    if content_list:
        if payload and isinstance(payload[0],list):entries=[{'page_idx':index,'blocks':blocks} for index,blocks in enumerate(payload)]
        else:
            grouped={}
            for block in payload:
                _check(control)
                if not isinstance(block,dict) or type(block.get('page_idx')) is not int:raise ModelError('MinerU content_list 缺少物理页号。')
                grouped.setdefault(block['page_idx'],[]).append(block)
            entries=[{'page_idx':page,'blocks':blocks} for page,blocks in sorted(grouped.items())]
    else:
        if payload.get('schema') and (payload['schema']!='docvortex.middle' or str(payload.get('schema_version'))!='2.0'):raise ModelError('MinerU 新结构化协议版本不受支持。')
        entries=payload.get('pdf_info',payload.get('pages'))
    if not isinstance(entries,list):raise ModelError('MinerU 结果缺少页面数组。')
    layout={}
    if isinstance(payload,dict):
        layout_rows=(payload.get('extensions',{}).get('docvortex_layout',{}) or {}).get('pages',[])
        layout={item.get('page_idx'):item for item in layout_rows if isinstance(item,dict)}
    for entry in entries:
        _check(control)
        index=entry.get('page_idx',entry.get('page_index'))
        if type(index) is not int or not 0<=index<len(source_map) or index in mapped:raise ModelError('MinerU 结果物理页号无效或重复。')
        size=_page_size(entry,_page_size(layout.get(index,{}),sizes[index]))
        raw_blocks=entry.get('para_blocks',entry.get('blocks',entry.get('preproc_blocks',[])))
        blocks=[]
        for block in raw_blocks:
            _check(control)
            blocks.append(_block(block,size,normalized_1000=content_list))
        result=normalize_result(ParseResult('\n'.join(block['text'] for block in blocks if block['text']),blocks=blocks,page_size=size,engine=engine,source={'page_no':source_map[index]},metadata={'provider':'mineru','schema':payload.get('schema','legacy') if isinstance(payload,dict) else 'content_list'}))
        mapped[index]=result.to_dict()
    if len(mapped)!=len(source_map):raise ModelError('MinerU 结果没有覆盖上传分片的全部页面。')
    return {str(page):mapped[index] for index,page in enumerate(source_map)}


def _bounded_page_image(path: Path, dpi: int) -> str:
    """Render one selected page. Bound pixels before rasterizing a large PDF."""
    with PDF_IO_LOCK:
        if path.suffix.lower() == '.pdf':
            with pymupdf.open(str(path)) as document:
                page = document[0]
                area = page.rect.width * page.rect.height
                if area <= 0:
                    raise ModelError('OCR 无法读取空尺寸页面。')
                scale = min(dpi / 72, (8_388_608 / area) ** .5)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))
        else:
            pix = pymupdf.Pixmap(str(path))
            if pix.width * pix.height > 8_388_608:
                scale = (8_388_608 / (pix.width * pix.height)) ** .5
                pix = pymupdf.Pixmap(pix, max(1, int(pix.width * scale)), max(1, int(pix.height * scale)), None)
            if pix.colorspace and pix.colorspace.n not in (1, 3):
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        # DashScope limits the encoded string, not the original document size.
        for fmt, quality in (('png', 0), ('jpeg', 92), ('jpeg', 80)):
            if fmt == 'jpeg' and pix.alpha:
                pix = pymupdf.Pixmap(pix, 0)
            data = pix.tobytes(fmt, jpg_quality=quality)
            if 4 * ((len(data) + 2) // 3) + 32 <= 10_000_000:
                return f'data:image/{fmt};base64,' + base64.b64encode(data).decode('ascii')
    raise ModelError('OCR 单页图像编码超过 10 MB，请减小图片尺寸。')


def _bailian_page_text(data: dict, service: dict) -> str:
    if data.get('code') not in (None, '', 0, '0') or data.get('status_code', 200) not in (200, '200'):
        raise NativeAPIError(data, service)
    try:
        output = data['output']
        choice = output['choices'][0]
        if output.get('finish_reason') not in (None, 'stop') or choice.get('finish_reason') != 'stop':
            raise ModelError('百炼 OCR 转录未正常结束，可能被截断或拒绝，不保存为完成页。')
        content = choice['message']['content']
        if not isinstance(content, list):
            raise TypeError
        parts = []
        for item in content:
            # Preserve repetitions in the transcript when both forms exist.
            text = item.get('text') or (item.get('ocr_result') or {}).get('processed_text')
            if not isinstance(text, str):
                raise TypeError
            parts.append(text)
    except (AttributeError, IndexError, KeyError, TypeError):
        raise ModelError('百炼 OCR 响应缺少有效转录内容。') from None
    result = '\n'.join(parts)
    if not result.strip():
        raise ModelError('百炼 OCR 未返回有效正文。')
    return result


class CloudParser:
    capabilities=PARSER_CAPS
    retry_safe=False
    device='remote'
    def __init__(self,service,business,library,job_id=None,control=None,progress=None,*,frozen_capabilities=None,retry_vision=True):
        if service.get('type')!='ocr':raise ModelError('所选服务不是文档解析模型。')
        self.service=copy.deepcopy(service);self.protocol=_protocol(service)
        single_page=self.protocol in {'openai-compatible','dashscope-ocr','llamaparse','baidu-cloud-ocr',*OCR_ENDPOINTS}
        self.replay_vision=retry_vision and self.protocol in {'openai-compatible','dashscope-ocr'}
        if not single_page and self.protocol not in {'paddleocr-api','mineru-api'}:raise ModelError('该服务没有已实现的文档解析协议。')
        from .services import require_endpoint_compatibility
        require_endpoint_compatibility(service|{'protocol':self.protocol})
        if 'effective' in business:business=business['effective'].get('parser',{})
        elif 'parser' in business:business=business['parser']
        self.business=copy.deepcopy(business);self.caps=_service_caps(service,frozen_capabilities)
        self.recovery_policy=copy.deepcopy(self.business.get('_recovery_policy'))
        self.runtime=copy.deepcopy(self.caps.get('runtime_defaults',{}));self.runtime.update(self.business.get('runtime',{}))
        self.poll_timeout=self.runtime.get('poll_timeout',1800)
        if type(self.poll_timeout) not in (int,float) or not .001<=self.poll_timeout<=86400:
            raise ModelError('解析轮询总时限须在 0.001–86400 秒内。')
        self.http=CloudHTTP(service,self.runtime);self._external_control=control;self._stop=threading.Event();self.progress=progress;self.job_id=job_id
        def gate(source):
            if self._stop.is_set():return False
            return self._external_control(source) if self._external_control else True
        gate.cancel_only=lambda source:not self._stop.is_set() and (getattr(self._external_control,'cancel_only',self._external_control)(source) if self._external_control else True)
        gate.cancel_only.retry_control=gate
        self.control=gate;self.continuing_control=gate.cancel_only
        self.http.on_retry=lambda source,phase,message:self._report(source,phase,message)
        self.store=ParseRequestStore(library,job_id);self.name=f"{service['provider']}:{service['model']}";self.render_dpi=self.business.get('render_dpi',(service.get('legacy') or {}).get('parameters',{}).get('render_dpi',300))
        self.revision=service_semantics(service)
        self.recipe=parser_recipe(self.business,self.caps)
        limits=self.business.get('request_chunking',{})
        hard_pages=self.caps.get('max_pages_per_request',self.caps.get('per_file_pages',200))
        self.max_pages=min(limits.get('pages_per_chunk') or 20,hard_pages)
        self.max_bytes=min(limits.get('max_bytes') or self.caps.get('max_bytes',50_000_000),self.caps.get('max_bytes',50_000_000))
        if single_page:self.max_pages=1
        self._temp=tempfile.TemporaryDirectory(dir=temp_dir(),prefix='parse-cloud-')
        self.parallelism=max(1,min(4,self.runtime.get('concurrency',1),automatic_concurrency()))
        self._pool=ThreadPoolExecutor(max_workers=self.parallelism,thread_name_prefix='parse-cloud')
        self._lock=threading.RLock();self._wanted={};self._files={};self._fragment_progress={};self._closed=False
        self._preparation_errors={}
        self._hold_reason=None
        self._unavailable=0
        self.diagnostics={'protocol':self.protocol,'model':service['model'],'persistent_requests':True}

    def set_control(self,callback):self._external_control=callback
    def bind_source(self,source):pass # The original source is captured per future.
    def _report(self,source,phase,message,part=None,*,done=False):
        if not self.progress or not hasattr(self.progress,'parser_event'):return
        with self._lock:
            state=self._fragment_progress.get(source)
            if state:
                if done and part:state['done'].add(tuple(part['source_pages']))
                message=f"解析分片已完成 {len(state['done'])}/{state['total']}；"+message
            if part:
                pages=part['source_pages'];scope=str(pages[0]) if len(pages)==1 else f'{pages[0]}–{pages[-1]}'
                message+=f'（原件第 {scope} 页）'
        self.progress.parser_event(source,phase,message)
    def configure_file(self,file,pages):
        key=str(Path(file).resolve());pages=sorted(set(pages))
        if any(type(page) is not int or page<1 for page in pages):raise ModelError('解析物理页号无效。')
        with self._lock:
            if key in self._files and self._wanted.get(key)!=pages:raise ModelError('运行中的解析源页范围不能变更。')
            self._wanted[key]=pages

    def check_control(self,source,*,wait_only=False):
        _check(self.control,source,cancel_only=wait_only)

    def _check_submission(self):
        reason = self._hold_reason
        if not reason and hasattr(self.progress,'ocr_hold'):
            reason=self.progress.ocr_hold()
        if reason:
            raise ParserDeferred(reason)

    def _service_error(self,exc):
        """Stop new submissions only. Already issued jobs can still be queried."""
        if getattr(exc,'phase',None) in {'upload','download'}:
            return
        auth = getattr(exc,'service_blocked',False)
        busy = (getattr(exc,'code',None) in {'429','12001','12002','10010','QuotaExceeded','InsufficientQuota',
                                             'RateLimitExceeded','TooManyRequests','Throttling','rate_limit_exceeded'}
                or getattr(exc,'quota_exhausted',False)
                or getattr(exc,'status',None)==429 or (getattr(exc,'retry_after',0) or 0)>30)
        with self._lock:
            if self._hold_reason:
                return
            if getattr(exc,'temporarily_unavailable',False):
                self._unavailable+=1
                if hasattr(self.progress,'ocr_feedback'):
                    self._unavailable=max(self._unavailable,self.progress.ocr_feedback(False))
            if not (auth or busy or self._unavailable>=2):
                return
            reason = '请核对凭据、权限和连接' if auth else '请核对配额和限流时间' if busy else '请检查网络与服务状态'
            self._hold_reason = f'OCR 服务暂停提交。{reason}，恢复后继续原任务。'
        if hasattr(self.progress,'hold_ocr'):
            self.progress.hold_ocr(self._hold_reason)

    def _prepare(self,file):
        file = Path(file).resolve()
        key = str(file)
        self.check_control(key)
        with self._lock:
            if key in self._files:
                return self._files[key]
            if key in self._preparation_errors:
                raise ModelError(self._preparation_errors[key])
            try:
                state = self._window(file,key)
            except ProcessingCancelled:
                raise
            except Exception as exc:
                # A deterministic setup failure must not rehash and split the
                # whole PDF once for each page in the per-page error handler.
                self._preparation_errors[key] = str(exc)
                raise
            self._files[key] = state
        state.fill()
        return state

    def _window(self,file,key):
        self._report(key,'parser_prepare','正在核对物理页和已有远端任务…')
        if file.suffix.lower()=='.pdf':
            with PDF_IO_LOCK,pymupdf.open(str(file)) as document:
                total=document.page_count
        else:
            total=1
        wanted=set(source_pages(total,self.business.get('page_range'),self._wanted.get(key)))
        signature=self._signature(file)
        source_hash=file_digest(file,control=lambda:self.check_control(key))
        if self._signature(file)!=signature:
            raise ModelError('核对期间原件发生变化，请重新检查来源。')
        if self.recovery_policy:
            self.store.authorize_recovery(self.recovery_policy,self.job_id,source_hash,list(wanted),total)
        if self.job_id and not (self.recovery_policy or {}).get('resubmit_unknown'):
            self.store.check_pending(source_hash,wanted,self.service['id'],self.revision,self.recipe)

        # Keep row IDs, not the entire response history or one future per page.
        cached, previous, rejected_ids, cached_fragments = {}, [], set(), set()
        for row in self.store.selected_rows(source_hash,self.service['id'],self.revision,self.recipe,wanted):
            metadata=json.loads(row['remote_json'] or '{}')
            numbers=json.loads(row['source_pages_json'])
            if row['state']!='done':
                previous.append((row,numbers,metadata))
                continue
            values=json.loads(row['result_json'] or '{}')
            for page in wanted.intersection(numbers):
                if str(page) in values:
                    normalized=resolve_blank_echo(normalize_result(values[str(page)],engine=self.name),file,page)
                    if normalized.status=='done':
                        cached[page]=row['id']
                        cached_fragments.add(tuple(numbers))
                    else:
                        rejected_ids.add(row['id'])

        def priority(item):
            row,_,metadata=item
            if row['remote_id'] and row['state']!='remote_failed':return 0
            if row['state']=='new' and metadata.get('resubmission_of'):return 1
            return 2

        # Prefer a new known job over an immutable unknown audit record.
        remaining=wanted.difference(cached)
        restore, resubmit = [], []
        for row,numbers,metadata in sorted(reversed(previous),key=priority):
            selected=remaining.intersection(numbers)
            if not selected:
                continue
            if row['state']=='remote_failed':
                self.store.reset_remote_failed(row['id'])
                continue
            if row['state'] in {'submitting','unknown'} and not row['remote_id']:
                policy=self.recovery_policy or {}
                if policy.get('resubmit_unknown') and metadata.get('recovery_attempt_id')!=policy['attempt_id']:
                    resubmit.append((row['id'],sorted(selected)))
                else:
                    restore.append((row,numbers,metadata,False))
            elif row['state']=='new' and metadata.get('resubmission_of'):
                if not wanted.issuperset(numbers):
                    raise ModelError('已确认的重试分片超出本次选页，未另行提交。')
                restore.append((row,numbers,metadata,True))
            elif row['remote_id']:
                upload=self.protocol=='mineru-api' and not metadata.get('uploaded')
                if upload and not wanted.issuperset(numbers):
                    raise ModelError('原上传批次还含本次未选页，请核对并从原任务继续，未重复创建批次。')
                restore.append((row,numbers,metadata,upload))
            else:
                continue
            remaining.difference_update(selected)

        self.store.record_reuse(self.service['id'],len(cached),len(cached_fragments),
                                sum(bool(row['remote_id']) for row,_,_,_ in restore))
        if remaining:
            resubmit.append((None,sorted(remaining)))
        is_pdf=file.suffix.lower()=='.pdf'
        limit,target=pdf_upload_plan(self.protocol if is_pdf else None,self.max_pages,signature[2],total)
        # An explicit second attempt after an ambiguous upload should not
        # recreate a very large fragment even when the old recipe used one.
        plans=[(old,ns,min(limit,20) if old and target else limit) for old,ns in resubmit]
        count = len(cached_fragments) + len(restore) + sum(
            1 for _,numbers,cap in plans for _ in page_groups(numbers,cap))
        self._fragment_progress[key]={'done':cached_fragments,'total':count}
        budget=f'，多页目标 {target//(1024*1024)} MiB' if target else ''
        self._report(key,'parser_prepare',f"每片最多 {limit} 页{budget}，复用 {len(cached_fragments)} 个成功分片。")
        parts=self._parts(file,key,source_hash,total,restore,plans,rejected_ids,signature,target)
        return FragmentWindow(self,key,wanted,cached,parts)

    @staticmethod
    def _signature(path):
        info=path.stat()
        return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns

    def _parts(self,file,key,source_hash,total,restore,plans,rejected_ids,signature,target):
        folder=Path(self._temp.name)/uuid.uuid4().hex
        pdf=file.suffix.lower()=='.pdf'
        def control():
            self.check_control(key)
            if self._signature(file)!=signature:
                raise ParserDeferred('任务期间原件已改变。停止提交后续分片，请先核对原件。')
            if pdf:
                reserve_temp(self._temp.name,self.max_bytes)
        def split():
            with self._lock:
                self._fragment_progress[key]['total']+=1
        for row,numbers,metadata,upload in restore:
            part={'path':None,'source_pages':numbers,'page_sizes':metadata.get('page_sizes',[])}
            if upload:
                restored=split_selected(file,folder,numbers,max_pages=max(len(numbers),self.max_pages),
                                        max_bytes=self.max_bytes,control=control)
                if len(restored)!=1:
                    for item in restored:
                        remove_fragment(dict(item,temporary=pdf))
                    raise ModelError('既有远端分片不再符合字节上限，无法安全续传。')
                part=dict(restored[0],temporary=pdf)
            yield part,row
        for previous,numbers,cap in plans:
            self._check_submission()
            if previous and self.protocol=='paddleocr-api':
                # Explicit resubmission only. A delayed receipt can appear
                # between the original timeout and the user's retry. Check
                # once per old batch, before splitting its remaining pages.
                old=self.store.get(previous)
                try:
                    if not old['remote_id'] and old['state'] in ('unknown','submitting'):
                        self._report(key,'parser_poll','重新提交前按原批次核实 Paddle 任务。')
                        remote=self._lookup_paddle(key,old,self.control)
                        if remote:
                            old=self.store.update(previous,state='submitted',remote_id=remote)
                except ProcessingCancelled:
                    raise
                except ModelError as exc:
                    self._service_error(exc)
                    raise ParserDeferred('核实 Paddle 原批次失败，保留未决请求，未重新上传。'+str(exc)) from exc
                if old['remote_id'] or old['state']=='done':
                    original=json.loads(old['source_pages_json'])
                    data=json.loads(old['remote_json'] or '{}')
                    self.store.record_reuse(self.service['id'],0,0,1)
                    with self._lock:
                        self._fragment_progress[key]['total']-=sum(1 for _ in page_groups(numbers,cap))-1
                    self._report(key,'parser_poll','已找回原批次任务，继续查询，无需重新上传。')
                    yield dict(path=None,source_pages=original,selected_pages=numbers,
                               page_sizes=data.get('page_sizes',[])),old
                    continue
            for part in iter_selected(file,folder,numbers,max_pages=cap,max_bytes=self.max_bytes,target_bytes=target,
                                      control=control,isolate=True,split=split):
                if 'error' in part:
                    yield part,None
                    continue
                part['temporary']=pdf
                try:
                    self._check_submission()
                    if self._signature(file)!=signature:
                        raise ParserDeferred('任务期间原件已改变，未提交后续分片。')
                    row=self.store.ensure(source=file,source_hash=source_hash,service=self.service,
                        revision=self.revision,pages=part['source_pages'],recipe=self.recipe,job_id=self.job_id,
                        part=part,rejected_ids=rejected_ids,resubmission=previous,
                        recovery_policy=self.recovery_policy,total_pages=total)
                except BaseException:
                    remove_fragment(part)
                    raise
                yield part,row

    def ocr_file_page(self,file,page):
        return self._prepare(file).get(page)

    def ready_pages(self,file,pages):
        yield from self._prepare(file).ready(pages)

    def release_source(self,file):
        key=str(Path(file).resolve())
        with self._lock:
            window=self._files.get(key)
            if window and not window.active:
                self._files.pop(key).close()
                self._wanted.pop(key,None)
                self._fragment_progress.pop(key,None)

    def _page_result(self,value,source=None,page=None):
        result=normalize_result(value,engine=self.name)
        if source is not None:result=resolve_blank_echo(result,source,page)
        if result.status!='done':raise ModelError(result.error or '云端返回的页面内容未通过质量校验，请核对原件后重试。')
        return result

    def ocr_image(self,file):return self.ocr_file_page(file,1)

    def _execute(self,source,part,row):
        self._report(source,'parser_wait','等待自动共享服务额度；程序按资源和服务反馈控制并发。',part)
        row=self.store.get(row['id'])
        _check(self.control,source,cancel_only=bool(row['remote_id'] or row['state'] in {'unknown','submitting'}))
        if row['state']=='done':return json.loads(row['result_json'])
        if not row['remote_id'] and row['state'] not in {'unknown','submitting'}:
            self._check_submission()
        try:
            if self.protocol in {'paddleocr-api','mineru-api','llamaparse'}:
                with slots.fragment():
                    if self.protocol=='paddleocr-api':results=self._paddle(source,part,row)
                    elif self.protocol=='mineru-api':results=self._mineru(source,part,row)
                    else:
                        from .llama_parse import parse_llama
                        results=parse_llama(self,source,part,row)
            elif self.protocol=='baidu-cloud-ocr':
                from .baidu_cloud_ocr import parse_baidu_cloud
                results=parse_baidu_cloud(self,source,part,row)
            else:results=self._vision(source,part,row)
            self.store.update(row['id'],state='done',results=results,error=None,read_back=False)
            with self._lock:
                self._unavailable=0
            if hasattr(self.progress,'ocr_feedback'):
                self.progress.ocr_feedback(True)
            self._report(source,'ocr','解析结果已保存，正在写入对应的原页。',part,done=True)
            return results
        except ProcessingCancelled:raise
        except (RequestInProgress,ParserDeferred):raise
        except RemoteTaskFailed as exc:
            self.store.update(row['id'],state='remote_failed',error=str(exc))
            _check(self.control,source,cancel_only=True)
            raise
        except NativeAPIError as exc:
            self._service_error(exc)
            current=self.store.get(row['id'])
            state='recoverable' if current['remote_id'] else 'unknown' if current['state']=='unknown' or not exc.definite else 'failed'
            self.store.update(row['id'],state=state,error=str(exc))
            if state=='unknown':exc.inconclusive=True;exc.pending_recovery=True
            _check(self.control,source,cancel_only=True)
            raise
        except ProtocolHTTPError as exc:
            self._service_error(exc)
            current=self.store.get(row['id'])
            state='unknown' if not current['remote_id'] and (exc.uncertain or current['state']=='unknown') else 'recoverable' if current['remote_id'] else 'failed'
            self.store.update(row['id'],state=state,error=str(exc))
            if state=='unknown' or exc.network or exc.status in {429,500,502,503,504}:
                exc.inconclusive=True;exc.pending_recovery=state in {'unknown','recoverable'}
            _check(self.control,source,cancel_only=True)
            raise
        except ModelError as exc:
            current=self.store.get(row['id'])
            state='unknown' if current['state'] in {'submitting','unknown'} and not current['remote_id'] and not self.replay_vision else 'recoverable' if current['remote_id'] else 'failed'
            error=current['error'] if state=='unknown' and current.get('error') else str(exc)
            self.store.update(row['id'],state=state,error=error)
            if state=='unknown':exc.inconclusive=True;exc.pending_recovery=True
            _check(self.control,source,cancel_only=True)
            raise
        except Exception as exc:
            current=self.store.get(row['id'])
            message=f'云端解析结果处理失败（{type(exc).__name__}）；已有请求记录保留。'
            state='unknown' if current['state'] in {'submitting','unknown'} and not current['remote_id'] and not self.replay_vision else 'recoverable' if current['remote_id'] else 'failed'
            self.store.update(row['id'],state=state,error=message)
            _check(self.control,source,cancel_only=True)
            raise ModelError(message) from None

    def _claim(self,row,*,file_bytes=None):
        self._check_submission()
        if not self.store.begin_submission(row['id'],file_bytes=file_bytes):
            raise RequestInProgress('该分片已在提交或等待恢复，不会重复发送。')

    def _lookup_paddle(self, source, row, control, **limits):
        base=_url(self.service['base_url'],'/api/v2/ocr/jobs')
        data=_api_data(self.http.json('GET',base+'/batch/'+quote(row['id'],safe=''),
                        control=control,source=source,phase='poll',**limits),self.service)
        return _paddle_batch_job(data,row)

    def _paddle(self,source,part,row):
        base=_url(self.service['base_url'],'/api/v2/ocr/jobs')
        if row['state'] in {'unknown','submitting'} and not row['remote_id']:
            if row['state']!='unknown':
                self.store.update(row['id'],state='unknown',error=row.get('error'))
            job=self._lookup_paddle(source,row,self.continuing_control)
            if not job:raise ModelError('先前创建状态不确定，尚未找回任务 ID；不会重新上传。')
            row=self.store.update(row['id'],state='submitted',remote_id=job)
        if not row['remote_id']:
            if not part['path']:raise ModelError('解析分片未就绪。')
            _check(self.control,source)
            self._report(source,'parser_submit','正在上传并提交解析。',part)
            options={}
            if self.service['model']=='PP-StructureV3':
                for field,wire in (('enable_table','useTableRecognition'),('enable_formula','useFormulaRecognition')):
                    if field in self.business:options[wire]=self.business[field]
            with Path(part['path']).open('rb') as stream:
                try:
                    response=self.http.json('POST',base,creation=True,control=self.control,source=source,
                        before_send=lambda:self._claim(row,file_bytes=part.get('bytes')),
                        data={'model':self.service['model'],'batchId':row['id'],'optionalPayload':json.dumps(options)},
                        files={'file':('fragment'+Path(part['path']).suffix,stream)},phase='submit')
                except ProtocolHTTPError as exc:
                    if not exc.uncertain:raise
                    self.store.update(row['id'],state='unknown',error=str(exc))
                    self._report(source,'parser_poll','提交响应未能确认，正在按批次查询一次；不会重复提交。',part)
                    try:
                        job=self._lookup_paddle(source,row,self.continuing_control,retry_limit=0)
                        if not job:raise exc
                        response={'code':0,'data':{'jobId':job}}
                    except ProcessingCancelled:raise
                    except (ModelError,KeyError,TypeError):raise exc from None
                data=_api_data(response,self.service)
            id=data.get('jobId')
            if not isinstance(id,str) or not id:raise ModelError('Paddle 创建响应缺少任务 ID，状态不确定；不会自动重新上传。')
            row=self.store.update(row['id'],state='submitted',remote_id=id)
        deadline=time.monotonic()+self.poll_timeout
        while True:
            _check(self.control,source,cancel_only=True)
            response=self.http.json('GET',base+'/'+quote(row['remote_id'],safe=''),control=self.continuing_control,source=source,phase='poll',poll_deadline=deadline)
            if str(response.get('code'))=='11003' or isinstance(response.get('data'),dict) and response['data'].get('state')=='failed':
                raise RemoteTaskFailed(response,self.service)
            data=_api_data(response,self.service)
            state=data.get('state')
            self.store.update(row['id'],state='running' if state in {'pending','running'} else 'downloading' if state=='done' else 'recoverable')
            if state=='done':
                self._report(source,'parser_download','云端解析完成，正在读取结构化结果。',part)
                url=(data.get('resultUrl') or {}).get('jsonUrl')
                if not isinstance(url,str):raise ModelError('Paddle 完成响应缺少 JSONL 资源地址。')
                return paddle_results(self.http.request('GET',url,auth=False,control=self.continuing_control,source=source,phase='download'),part['source_pages'],part['page_sizes'],self.name)
            if state not in {'pending','running'}:raise ModelError('Paddle 返回未知任务状态。')
            self._report(source,'parser_poll','云端排队中，等待解析。' if state=='pending' else '云端正在 OCR／文档解析。',part)
            _wait(min(self.runtime.get('poll_interval',5),max(0,deadline-time.monotonic())),self.control,source)

    def _mineru(self,source,part,row):
        if row['state'] in {'unknown','submitting'} and not row['remote_id']:
            if row['state']!='unknown':self.store.update(row['id'],state='unknown',error=row.get('error'))
            raise ModelError('MinerU 创建状态不确定且缺少 batch_id；不会盲目重新创建。')
        fresh=False;metadata=json.loads(row['remote_json'] or '{}');upload_failures=0
        if not row['remote_id']:
            _check(self.control,source)
            self._report(source,'parser_submit','正在申请解析上传地址。',part)
            file={'name':row['id']+Path(part['path']).suffix,'data_id':row['id']}
            mode=self.business.get('ocr_mode','auto')
            if mode=='off':raise ModelError('MinerU 无可靠关闭 OCR 的协议，当前模式不受支持。')
            if mode=='force':file['is_ocr']=True
            payload={'files':[file],'model_version':self.service['model']}
            for field in ('language','enable_table','enable_formula'):
                if field in self.business:payload[field]=self.business[field]
            data=_api_data(self.http.json('POST',_url(self.service['base_url'],'/file-urls/batch','/api/v4'),creation=True,control=self.control,source=source,before_send=lambda:self._claim(row),json=payload),self.service)
            id=data.get('batch_id');urls=data.get('file_urls')
            if not isinstance(id,str) or not id or not isinstance(urls,list) or len(urls)!=1 or not isinstance(urls[0],str):raise ModelError('MinerU 创建响应缺少 batch_id／签名上传地址，状态不确定。')
            row=self.store.update(row['id'],state='created',remote_id=id,remote={'upload_url':urls[0],'file_name':file['name'],'uploaded':False})
            metadata=json.loads(row['remote_json']);fresh=True
        deadline=time.monotonic()+self.poll_timeout
        while True:
            _check(self.control,source,cancel_only=True)
            if fresh:
                state='waiting-file';fresh=False;item={}
            else:
                data=_api_data(self.http.json('GET',_url(self.service['base_url'],'/extract-results/batch/'+quote(row['remote_id'],safe=''),'/api/v4'),control=self.continuing_control,source=source,phase='poll',poll_deadline=deadline),self.service)
                items=data.get('extract_result')
                if not isinstance(items,list) or len(items)!=1:raise ModelError('MinerU 批次结果数量与上传分片不一致。')
                item=items[0]
                if item.get('data_id') not in (None,row['id']):raise ModelError('MinerU 结果 data_id 与本分片不一致。')
                state=item.get('state')
            if state in {'waiting-file','waiting_file'} and not metadata.get('uploaded'):
                if not part['path']:raise ModelError('签名上传分片尚未恢复，远端批次已保留。')
                _check(self.control,source);self.store.update(row['id'],state='uploading')
                self._report(source,'parser_submit','正在上传选定页分片。',part)
                with Path(part['path']).open('rb') as stream:
                    try:
                        # A signed PUT may trigger parsing. A lost response is
                        # resolved by querying this known batch before sending
                        # any more bytes, even though HTTP PUT is idempotent.
                        self.http.request('PUT',metadata['upload_url'],auth=False,creation=True,data=stream,phase='upload',control=self.control,source=source)
                    except ProtocolHTTPError as exc:
                        if not exc.temporarily_unavailable or upload_failures>=self.http.retries:raise
                        self.store.update(row['id'],state='recoverable',error=str(exc))
                        delay=min(2**upload_failures,10)
                        self.http._retry_event(source,'upload',exc,upload_failures,1+self.http.retries,delay)
                        upload_failures+=1
                        _wait(delay,self.control,source);_check(self.control,source)
                        # The next iteration always GETs the same remote ID.
                        # Only an explicit waiting-file state permits another
                        # PUT; running/done responses skip upload entirely.
                        continue
                self.store.update(row['id'],state='uploaded',remote={'uploaded':True});metadata['uploaded']=True
                # The service may already have finished while uploading. Query
                # once immediately; only a pending response needs backoff.
                continue
            elif state=='done':
                url=item.get('full_zip_url')
                if not isinstance(url,str):raise ModelError('MinerU 完成结果缺少 ZIP 资源地址。')
                self.store.update(row['id'],state='downloading')
                self._report(source,'parser_download','云端解析完成，正在读取 ZIP 结构化结果。',part)
                def downloaded(received,total):
                    def size(value):
                        return f'{value} B' if value<1024 else f'{value/1024:.1f} KB' if value<1024*1024 else f'{value/1024/1024:.1f} MB'
                    amount=size(received)+(f' / {size(total)}' if total is not None else '')
                    self._report(source,'parser_download','正在下载 ZIP 结果：'+amount+'。',part)
                with tempfile.TemporaryFile(dir=temp_dir(),prefix='mineru-') as archive:
                    self.http.request('GET',url,auth=False,control=self.continuing_control,source=source,
                        max_bytes=200*1024*1024,phase='download',download_progress=downloaded,download_file=archive)
                    self._report(source,'parser_download','ZIP 下载完成，正在核验逐页结构化结果。',part)
                    return mineru_results(archive,part['source_pages'],part['page_sizes'],self.name,
                                          control=lambda:self.continuing_control(source))
            elif state=='failed':raise RemoteTaskFailed({'errorMsg':item.get('err_msg',item.get('errorMsg'))},self.service)
            elif state not in {'pending','running','converting','waiting-file','waiting_file'}:raise ModelError('MinerU 返回未知任务状态。')
            self._report(source,'parser_poll','云端排队中，等待解析。' if state=='pending' else '云端正在 OCR／文档解析。',part)
            _wait(min(self.runtime.get('poll_interval',5),max(0,deadline-time.monotonic())),self.control,source)

    def _vision(self,source,part,row):
        if row['state'] in {'unknown','submitting'}:
            error=RequestInProgress('先前视觉请求的返回状态不确定；不会自动重新发送。')
            error.inconclusive=True;error.pending_recovery=True
            raise error
        _check(self.control,source)
        path=Path(part['path']);page=part['source_pages'][0]
        image = _bounded_page_image(path, self.render_dpi)
        if self.protocol in OCR_ENDPOINTS:
            self._report(source,'parser_submit','正在发送单页 OCR 请求，等待正文返回。',part)
            text = recognize_page(self.service, self.http, image, control=self.control,
                                  source=source, before_send=lambda: self._claim(row))
            return {str(page): ParseResult(text, engine=self.name, source={'page_no': page}).to_dict()}
        if self.protocol == 'dashscope-ocr':
            route = '/services/aigc/multimodal-generation/generation'
            base = self.service['base_url'].rstrip('/')
            url = base if base.endswith(route) else _url(base, route, '/api/v1')
            payload = {'model': self.service['model'],
                       'input': {'messages': [{'role': 'user', 'content': [{'image': image}]}]},
                       'parameters': {'ocr_options': {'task': 'text_recognition'}}}
        else:
            url=_url(self.service['base_url'],'/chat/completions')
            prompt = {'paddle-text':'OCR:', 'deepseek-text':'Free OCR.'}.get(
                self.caps.get('ocr_task'), '逐字转录图片中的全部正文，保留原语言、段落和标点。只返回转录文本，不作总结。')
            content = [{'type':'text','text':prompt},{'type':'image_url','image_url':{'url':image}}]
            if self.caps.get('ocr_task'):
                content.reverse()
            payload={'model':self.service['model'],'stream':False,'messages':[{'role':'user','content':content}]}
            legacy=self.business.get('legacy_options',(self.service.get('legacy') or {}).get('parameters',{}).get('options',{}))
            payload.update({key:value for key,value in legacy.items() if key in {'temperature','max_tokens'}})
        self._report(source,'parser_submit','正在发送单页视觉 OCR 请求，等待正文返回。',part)
        claimed=False
        def claim():
            nonlocal claimed
            self._claim(row)
            claimed=True
        try:
            data=self.http.json('POST',url,replayable=self.replay_vision,creation=not self.replay_vision,retry_limit=2,
                phase='vision',control=self.control,source=source,before_send=claim,json=payload)
        except ProcessingCancelled:
            if claimed and self.replay_vision:self.store.update(row['id'],state='failed',error='单页视觉转录已取消。')
            raise
        if self.protocol == 'dashscope-ocr':
            text = _bailian_page_text(data, self.service)
            return {str(page): ParseResult(text, engine=self.name, source={'page_no': page}).to_dict()}
        try:
            choice=data['choices'][0]
            if choice.get('finish_reason') in {'length','content_filter'}:raise ModelError('视觉转录被截断或拒绝，不作为完成页保存。')
            text=choice['message']['content']
            if not isinstance(text,str) or not text.strip():raise ModelError('视觉服务未返回有效正文。')
        except (KeyError,IndexError,TypeError):raise ModelError('视觉响应缺少有效转录内容。') from None
        return {str(page):ParseResult(text,engine=self.name,source={'page_no':page}).to_dict()}

    def close(self):
        with self._lock:
            if self._closed:return
            self._closed=True;self._stop.set()
        self._pool.shutdown(wait=True,cancel_futures=True)
        for window in self._files.values():
            window.close()
        self._files.clear()
        self.http.close()
        self._temp.cleanup()


def create_parser(service,business,library,job_id=None,control=None,progress=None,*,frozen_capabilities=None,retry_vision=True):
    return CloudParser(service,business,library,job_id,control,progress,frozen_capabilities=frozen_capabilities,retry_vision=retry_vision)
