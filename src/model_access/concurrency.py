"""Bounded, process-wide cloud inference slots; credential identities stay in RAM."""
from contextlib import contextmanager
import hashlib
import hmac
import os
import threading
import time
from urllib.parse import urlsplit,urlunsplit

from .contracts import ProcessingCancelled


def available_memory():
    try:
        if os.name=='nt':
            import ctypes
            class Memory(ctypes.Structure):
                _fields_=[('length',ctypes.c_ulong),('load',ctypes.c_ulong),
                          *[(name,ctypes.c_ulonglong) for name in ('total','available','page_total','page_available','virtual_total','virtual_available','extended')]]
            value=Memory();value.length=ctypes.sizeof(value)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(value)):return value.available
        return os.sysconf('SC_AVPHYS_PAGES')*os.sysconf('SC_PAGE_SIZE')
    except (AttributeError,OSError,ValueError):return None


def automatic_concurrency():
    cpu=os.cpu_count() or 1;memory=available_memory()
    if cpu<=2 or memory is None or memory<2*1024**3:return 1
    if cpu>=8 and memory>=8*1024**3:return 4
    if cpu>=4 and memory>=4*1024**3:return 3
    return 2


def runtime_defaults():
    return {'timeout':120,'retries':2,'concurrency':automatic_concurrency(),
            'concurrency_policy':'auto','poll_interval':5}


class CloudSlots:
    def __init__(self,maximum=None,*,clock=time.monotonic):
        self.maximum=maximum;self.clock=clock;self._secret=os.urandom(32)
        self._condition=threading.Condition();self._states={};self._active=0;self._local=threading.local();self._waiting=[]
        self._fragments=0

    @contextmanager
    def fragment(self):
        """Bound outstanding asynchronous OCR jobs separately from open HTTP requests.

        Acquire both permissions together on the first exchange. Polls for a
        submitted job and other models must be able to pass waiting submissions.
        """
        if getattr(self._local,'fragment',None) is not None:
            yield
            return
        current={'reserved':False}
        self._local.fragment=current
        try:
            yield
        finally:
            del self._local.fragment
            if current['reserved']:
                with self._condition:
                    self._fragments-=1
                    self._condition.notify_all()

    def identity(self,service):
        from ..processing import secret
        from .services import service_protocol
        url=urlsplit(service['base_url']);host=(url.hostname or '').lower()
        if ':' in host:host='['+host+']'
        port=url.port
        if port is not None and port!=({'http':80,'https':443}.get(url.scheme.lower())):host+=':'+str(port)
        endpoint=urlunsplit((url.scheme.lower(),host,url.path.rstrip('/'),'',''))
        # The random per-process HMAC key makes even a low-entropy credential
        # unguessable from an internal token. Neither token nor secret is logged.
        aliases={'paddle-jobs':'paddleocr-api','mineru-batch':'mineru-api','openai':'openai-compatible'}
        protocol=service_protocol(service|{'protocol':aliases.get(service.get('protocol'),service.get('protocol'))})
        data='\0'.join((service.get('type',''),endpoint,protocol,secret(service))).encode()
        return hmac.digest(self._secret,data,'sha256')

    def _state(self,key,maximum):
        return self._states.setdefault(key,{'maximum':maximum,'limit':maximum,'active':0,'until':0.,'successes':0})

    @contextmanager
    def lease(self,service,*,limit=None,control=None,source=None):
        key=self.identity(service);held=getattr(self._local,'held',{})
        if held.get(key):
            yield
            return
        maximum=max(1,min(4,limit or automatic_concurrency()))
        fragment=getattr(self._local,'fragment',None)
        start=fragment is not None and not fragment['reserved']
        acquired=False;ticket={'key':key,'maximum':maximum,'ready':False,'token':object(),'start':start}
        with self._condition:self._waiting.append(ticket)
        try:
            while not acquired:
                with self._condition:ticket['ready']=False
                if control is not None and not (control(source) if source is not None else control()):
                    raise ProcessingCancelled('云端任务已取消；尚未提交的分片不会发送。')
                with self._condition:
                    state=self._state(key,maximum)
                    state['maximum']=max(state['maximum'],maximum)
                    ticket['ready']=True
                    global_limit=max(1,min(4,self.maximum or automatic_concurrency()))
                    def ready(item):
                        if item['start'] and self._fragments>=global_limit:return False
                        shared=self._state(item['key'],item['maximum'])
                        return item['ready'] and shared['active']<min(item['maximum'],shared['limit']) and self.clock()>=shared['until']
                    eligible=next((item for item in self._waiting if ready(item)),None)
                    if eligible is ticket and self._active<global_limit:
                        self._active+=1;state['active']+=1;acquired=True
                        if start:
                            self._fragments+=1
                            fragment['reserved']=True
                        self._waiting.remove(ticket)
                        held=dict(held);held[key]=True;self._local.held=held
                    else:self._condition.wait(.05)
            yield
        finally:
            with self._condition:
                if ticket in self._waiting:self._waiting.remove(ticket);self._condition.notify_all()
            if acquired:
                with self._condition:
                    state=self._states[key];state['active']-=1;self._active-=1
                    held=dict(getattr(self._local,'held',{}));held.pop(key,None);self._local.held=held
                    self._condition.notify_all()

    def feedback(self,service,*,congested=False,success=False):
        key=self.identity(service)
        with self._condition:
            state=self._state(key,automatic_concurrency())
            if congested:
                state['limit']=max(1,state['limit']-1);state['successes']=0
                state['until']=max(state['until'],self.clock()+1.)
            elif success and self.clock()>=state['until']:
                state['successes']+=1
                if state['successes']>=8:
                    state['limit']=min(state['maximum'],state['limit']+1);state['successes']=0
            self._condition.notify_all()


slots=CloudSlots()
