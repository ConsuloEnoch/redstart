"""Thread-confined HTTP connections for one frozen cloud service lifetime.

API and signed object requests have separate sessions. Authentication is set
only on each API request; ambient netrc and cookies never supply credentials.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from urllib.parse import urlsplit

import requests


class _NoAmbientAuth(requests.auth.AuthBase):
    def __call__(self,request):
        return request


class CloudTransport:
    def __init__(self, service=None):
        self._lock=threading.Lock();self._sessions={};self._closed=False
        self._direct_host = None
        self._mineru_direct = bool(service and service.get("mineru_direct") is True)
        if service and (self._mineru_direct or service.get("bailian_direct") is True):
            from .bailian_direct import mineru_host, official_host
            from .contracts import ModelError
            from .services import service_protocol
            role = service_protocol(service), service.get("type")
            if self._mineru_direct:
                if service.get("bailian_direct") or role != ("mineru-api", "ocr"):
                    raise ModelError("仅 MinerU 官方解析服务可启用 MinerU 直连。")
                self._direct_host = mineru_host(service.get("base_url"))
            else:
                if role not in {("dashscope", "embedding"), ("dashscope-ocr", "ocr")}:
                    raise ModelError("仅百炼原生向量或解析服务可启用百炼直连。")
                self._direct_host = official_host(service.get("base_url"))

    def _environment(self,url):
        # Keep proxy/CA behavior supported by requests, but never expose these
        # potentially credential-bearing values in diagnostics or persistence.
        values={'proxies':{} if self._direct_host else requests.utils.get_environ_proxies(url),
                'ca':os.environ.get('REQUESTS_CA_BUNDLE'),
                'curl_ca':os.environ.get('CURL_CA_BUNDLE')}
        return hashlib.sha256(json.dumps(values,sort_keys=True).encode()).digest()

    def _key(self,url,authenticated):
        parsed=urlsplit(url)
        return threading.get_ident(),bool(authenticated),parsed.scheme,parsed.hostname,parsed.port

    def request(self,method,url,*,authenticated=True,**kwargs):
        if self._direct_host:
            from .bailian_direct import DirectAdapter, ca_bundle, official_host, validate_mineru_request
            from .contracts import ModelError
            if self._mineru_direct:
                validate_mineru_request(method, url, authenticated=authenticated)
            elif not authenticated or official_host(url) != self._direct_host:
                raise ModelError("百炼直连目标与已确认的服务不一致。")
            kwargs.update(proxies={}, verify=ca_bundle(), allow_redirects=False)
        key=self._key(url,authenticated);environment=self._environment(url)
        with self._lock:
            if self._closed:raise RuntimeError('Cloud transport is closed')
            previous=self._sessions.get(key)
            if previous and previous[0]!=environment:
                previous[1].close();self._sessions.pop(key,None);previous=None
            if previous is None:
                # A provider may return a different signed-object host per
                # fragment. Bound idle origins rather than retaining one pool
                # for every page of a large source until the job ends.
                origins=[item for item in self._sessions if item[:2]==key[:2]]
                if len(origins)>=4:
                    _,evicted=self._sessions.pop(origins[0]);evicted.close()
                session=requests.Session()
                session.auth=_NoAmbientAuth()
                if self._direct_host:
                    session.trust_env=False
                adapter=DirectAdapter if self._direct_host else requests.adapters.HTTPAdapter
                session.mount('https://',adapter(max_retries=0,pool_connections=1,pool_maxsize=1))
                session.mount('http://',requests.adapters.HTTPAdapter(max_retries=0,pool_connections=1,pool_maxsize=1))
                self._sessions[key]=(environment,session)
            else:session=previous[1]
        # Every session belongs to one worker thread, so these operations never
        # race another request even when parser fragments execute concurrently.
        session.cookies.clear()
        if not authenticated:
            kwargs['headers']={name:value for name,value in kwargs.get('headers',{}).items()
                               if name.lower() not in {'authorization','cookie','proxy-authorization'}}
            kwargs.pop('auth',None);kwargs.pop('cookies',None)
        return session.request(method,url,**kwargs)

    def invalidate(self,url,authenticated=True):
        """Discard a failed connection before retrying on the current network."""
        if self._direct_host:
            from .bailian_direct import forget
            # An OSS or CDN failure invalidates only that origin's route.
            forget(urlsplit(url).hostname)
        key=self._key(url,authenticated)
        with self._lock:previous=self._sessions.pop(key,None)
        if previous:previous[1].close()

    def close(self):
        with self._lock:
            if self._closed:return
            self._closed=True;sessions=list(self._sessions.values());self._sessions.clear()
        for _,session in sessions:session.close()
