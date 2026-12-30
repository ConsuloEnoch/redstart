"""Electron 主进程专用的版本化 JSONL sidecar；stdout 只承载协议。"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import CancelledError, ThreadPoolExecutor, TimeoutError as FutureTimeout
from logging.handlers import RotatingFileHandler
import json
import logging
import os
import re
import sys
import threading
import time
from typing import Any

from src.runtime_paths import runtime_dir
from src.version import __version__
from gui.tasks import TaskBusyError, TaskManager
from gui.desktop_service import DesktopError, DesktopService, ReaderCancelled


PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 4 * 1024 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
CONTROL_METHODS = {'task.pause','task.resume','task.cancel','task.snapshot','task.list',
                   'task.documents','task.batches','task.concurrency','task.set-concurrency','host.shutdown'}


class SidecarProtocol:
    def __init__(self, tasks: TaskManager | None = None, *, demo: bool | None = None, stream=None) -> None:
        self.tasks = tasks or TaskManager(step_delay=0.08, total=60)
        self.desktop=DesktopService(self.tasks,demo=os.environ.get('SK_ELECTRON_DEMO')=='1' if demo is None else demo)
        self._wire=stream or sys.stdout
        self._write_lock = threading.Lock()
        self._cache: OrderedDict[str, dict] = OrderedDict()
        self._source_windows = OrderedDict()
        self._cache_lock=threading.Lock()
        self.running = True
        self._shutdown_jobs=set()
        self._business=ThreadPoolExecutor(max_workers=1,thread_name_prefix='sidecar-business')
        self._control=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sidecar-control')
        self._commands=ThreadPoolExecutor(max_workers=1,thread_name_prefix='sidecar-task-command')
        self._intent_writes=ThreadPoolExecutor(max_workers=1,thread_name_prefix='sidecar-task-intent')
        self._shutdown=ThreadPoolExecutor(max_workers=1,thread_name_prefix='sidecar-shutdown')
        self._draining=None
        self._control_slots=threading.BoundedSemaphore(64)
        self._reads=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sidecar-reader')
        self._vectors=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sidecar-vector')
        self._zotero=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sidecar-zotero')
        self._read_slots=threading.BoundedSemaphore(8)
        self._vector_slots=threading.BoundedSemaphore(4)
        self._zotero_slots=threading.BoundedSemaphore(8)
        self._business_slots=threading.BoundedSemaphore(128)
        self._request_lock=threading.Lock()
        self._inflight=set()
        self._business_pending=0
        self._shutdown_lock=threading.Lock()
        self._read_requests:dict[str,threading.Event]={}
        self._vector_requests:dict[str,threading.Event]={}
        self._zotero_requests:dict[str,threading.Event]={}
        self._closed=False
        self._closing=False
        self.tasks.subscribe(lambda snapshot: self.emit(
            "task.changed", snapshot.sequence, snapshot.json()))

    def write(self, payload: dict) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            self._wire.write(encoded + "\n")
            self._wire.flush()

    def stop_safely(self,timeout=10,*,drain_controls=False):
        self.cancel_all_reads()
        self.cancel_all_vectors()
        self.cancel_all_zotero()
        self._shutdown_jobs.update(row['job_id'] for row in self.tasks.list(all_records=True)['rows'] if row.get('job_id') and row['state'] not in self.tasks.TERMINAL)
        if self._closing:
            self.tasks.interrupt_waiting_documents()
        result=self.tasks.cancel_and_wait(timeout=timeout)
        if drain_controls:
            self._commands.submit(lambda:None).result()
            self._intent_writes.submit(lambda:None).result()
        self.desktop.cancel_reads(wait=True)
        active={row['job_id'] for row in self.tasks.list(all_records=True)['rows'] if row.get('job_id') and row['state'] not in self.tasks.TERMINAL}
        finished=self._shutdown_jobs-active
        if finished:
            from gui.document_imports import preserve_shutdown
            preserve_shutdown(self.desktop,finished)
        self._shutdown_jobs-=finished
        return result

    def persist_control(self,task_id,save):
        def run():
            try:save()
            except Exception:
                logging.getLogger('sidecar').exception('task control persistence failed')
                try:self.tasks._set_for(task_id,control_error='控制已生效，但历史状态保存失败。')
                except KeyError:pass
                raise
        future=self._intent_writes.submit(run)
        try:future.result(timeout=.05)
        except FutureTimeout:return False
        return True

    def emit(self, event: str, sequence: int, payload: dict) -> None:
        self.write({"v": PROTOCOL_VERSION, "event": event,
                    "sequence": sequence, "payload": payload})

    @staticmethod
    def _error(request_id: str, code: str, message: str,
               retryable: bool = False, details: dict | None = None) -> dict:
        payload: dict[str, Any] = {"code": code, "message": message,
                                   "retryable": retryable}
        if details:
            payload["details"] = details
        return {"v": PROTOCOL_VERSION, "id": request_id, "ok": False,
                "error": payload}

    @staticmethod
    def _ok(request_id: str, result: Any) -> dict:
        return {"v": PROTOCOL_VERSION, "id": request_id,
                "ok": True, "result": result}

    def cancel_all_reads(self):
        with self._request_lock:
            for event in self._read_requests.values():event.set()

    def cancel_all_vectors(self, *, clear_cache: bool = False):
        with self._request_lock:
            for event in self._vector_requests.values():event.set()
        if clear_cache and hasattr(self.desktop, '_vector_session'):
            self.desktop._vector_session = None

    def cancel_all_zotero(self):
        with self._request_lock:
            for event in self._zotero_requests.values():event.set()

    def submit(self, request):
        """Keep the JSONL receiver responsive; reads, vector queries, and zotero calls run on separate pools."""
        if not isinstance(request,dict) or request.get('v')!=PROTOCOL_VERSION or not isinstance(request.get('id'),str) or not _ID_RE.fullmatch(request['id']) or not isinstance(request.get('method'),str) or not isinstance(request.get('params',{}),dict):
            self.write(self.handle(request));return None
        method=request['method'];params=request.get('params',{});frame_id=request['id']
        if method in {'reader.cancel', 'vector.cancel', 'zotero.cancel'}:
            self.write(self.handle(request));return None
        # Only the schema list is an independent read. Previews, exports and
        # edits still share the ordered business queue with catalogue queries.
        fields_read=method=='catalogue.admin' and params.get('operation')=='fields'
        reading=fields_read or method in {'catalogue.page','reader.page','reader.analysis','vector.status','vector.passages','catalogue.preview-embed','catalogue.pending-ocr','task.failures'}
        vectoring=method in {'vector.search','vector.maintenance','services.check-bailian-direct','services.check-mineru-direct'}
        zoteroing=method.startswith('zotero.')
        batch_control=method=='task.batch' and params.get('action') in ('pause','resume','cancel')
        controlling=method in CONTROL_METHODS or batch_control
        business=not (reading or vectoring or zoteroing or controlling)
        slots=self._control_slots if controlling else self._vector_slots if vectoring else self._zotero_slots if zoteroing else self._read_slots if reading else self._business_slots
        if self._closing and method!='host.shutdown':
            self.write(self._error(frame_id,'busy','后端正在安全退出。'));return None
        if self._closed or not slots.acquire(blocking=False):
            self.write(self._error(frame_id,'busy','后端请求队列已满，请稍后重试。',True));return None
        # On Windows the first NumPy native import can wait for the Python main
        # thread. Initialise it here on explicit vector queries, before the
        # JSONL receiver goes back to sleep. Status and cached reads stay cold.
        if (os.name == 'nt' and vectoring and (params.get('expected_space_id') or
                (method == 'vector.maintenance' and params.get('action') in ('build','verify','estimate')))
                and params.get('scope') != [] and 'reuse_query_id' not in params):
            try:
                import numpy
            except (ImportError, OSError):
                slots.release()
                self.write(self._error(frame_id, 'model_error', '无法加载向量计算组件，请检查桌面程序是否完整。'))
                return None
        key=params.get('request_id',frame_id)
        # Keep query/cache access serial, but let a timed-out query release the
        # queue promptly, even if it was still waiting when cancelled.
        event=threading.Event() if (reading or vectoring or zoteroing or method=='catalogue.query') else None
        if event is not None:
            if not isinstance(key,str) or not _ID_RE.fullmatch(key):
                slots.release();self.write(self._error(frame_id,'invalid_request','请求 ID 无效。'));return None
            registry = self._vector_requests if vectoring else self._zotero_requests if zoteroing else self._read_requests
            with self._request_lock:
                if key in registry:
                    slots.release();self.write(self._error(frame_id,'invalid_request','请求 ID 正在使用。'));return None
                registry[key]=event
        with self._request_lock:
            if frame_id in self._inflight:
                if event is not None:registry.pop(key,None)
                slots.release();self.write(self._error(frame_id,'busy','同一请求正在处理。',True));return None
            self._inflight.add(frame_id)
            if business:self._business_pending+=1
        def release():
            with self._request_lock:
                self._inflight.discard(frame_id)
                if business:self._business_pending-=1
                if event is not None:registry.pop(key,None)
            slots.release()
        queued=time.monotonic()
        def run():
            started=time.monotonic()
            response=self.handle(request,read_cancel=event)
            if reading:
                logging.getLogger('sidecar.reader').info('read completed queue_ms=%.3f work_ms=%.3f ok=%s',
                    (started-queued)*1000,(time.monotonic()-started)*1000,response.get('ok',False))
            return response
        def completed(future):
            try:
                try:response=future.result()
                except CancelledError:response=self._error(frame_id,'cancelled','请求已取消。')
                except BaseException:
                    logging.getLogger('sidecar').exception('dispatch failed')
                    response=self._error(frame_id,'internal_error','后端调度失败。')
            finally:
                release()
            self.write(response)
        executor=self._control if controlling else self._vectors if vectoring else self._zotero if zoteroing else self._reads if reading else self._business
        if batch_control or method in {'task.pause','task.resume','task.cancel','task.set-concurrency'}:
            executor=self._commands
        try:
            future=executor.submit(run);future.add_done_callback(completed);return future
        except BaseException:
            release();raise

    def close(self):
        self._closed=True
        self.cancel_all_reads()
        self.cancel_all_vectors(clear_cache=True)
        self.cancel_all_zotero()
        self._vectors.shutdown(wait=False,cancel_futures=True)
        self._zotero.shutdown(wait=False,cancel_futures=True)
        self._reads.shutdown(wait=True,cancel_futures=True)
        self._shutdown.shutdown(wait=True)
        self._business.shutdown(wait=True,cancel_futures=True)
        self._control.shutdown(wait=True,cancel_futures=True)
        self._commands.shutdown(wait=True,cancel_futures=True)
        self._intent_writes.shutdown(wait=True)
        self.desktop.cancel_reads(wait=True)

    def handle(self, request: Any, *, read_cancel=None) -> dict:
        request_id = "invalid"
        try:
            if not isinstance(request, dict) or request.get("v") != PROTOCOL_VERSION:
                return self._error(request_id, "invalid_request", "协议版本无效。")
            request_id = request.get("id")
            if not isinstance(request_id, str) or not _ID_RE.fullmatch(request_id):
                return self._error("invalid", "invalid_request", "请求 ID 无效。")
            method = request.get("method")
            params = request.get("params", {})
            if not isinstance(method, str) or not isinstance(params, dict):
                return self._error(request_id, "invalid_request", "方法或参数无效。")
            with self._cache_lock:
                if request_id in self._cache:return self._cache[request_id]
            if method == "host.hello":
                result = {"protocol": PROTOCOL_VERSION, "app_version": __version__,
                          "pid": os.getpid(), "capabilities": [
                              "task.start", "task.snapshot", "task.list", "task.cancel",
                              "library.snapshot", "library.open", "library.create", "library.upgrade",
                              "catalogue.query", "catalogue.records", "catalogue.page",
                              "reader.page", "reader.analysis", "reader.cancel",
                              "vector.status", "vector.search", "vector.passages", "vector.cancel", "vector.maintenance",
                              "zotero.status", "zotero.collections", "zotero.links", "zotero.search", "zotero.bind",
                              "zotero.preview-create", "zotero.commit-create",
                              "zotero.preview-update", "zotero.commit-update",
                              "zotero.reconcile", "zotero.open", "zotero.unlink",
                              "zotero.word-prepare", "zotero.word-status", "zotero.word-revoke",
                              "zotero.export", "zotero.cancel",
                              "import.preflight", "import.plan", "import.estimate", "import.start", "import.resume", "import.pending", "import.retry", "import.dismiss", "task.concurrency", "task.set-concurrency", "job.history", "job.archive", "job.detail",
                              "import.files", "import.pdf-metadata", "import.review", "import.submit", "import.submission", "task.documents", "task.batches", "task.usage", "task.batch", "catalogue.submit-process", "catalogue.preview-embed",
                              "admission.start", "import.review-page", "import.submission-page", "import.source-window",
                              "catalogue.preview-ocr", "catalogue.pending-ocr", "task.failures",
                              "catalogue.admin", "library.maintenance", "services.check-bailian-direct",
                              "services.check-mineru-direct", "diagnostics.snapshot"]}
            elif method == "host.shutdown":
                with self._shutdown_lock:
                    self.tasks.stop_admissions()
                    self._closing=True
                    if self._draining is None:
                        self._draining=self._shutdown.submit(self.stop_safely,timeout=1,drain_controls=True)
                    try:
                        result=self._draining.result(timeout=.25).json()
                    except FutureTimeout:result=self.tasks.snapshot().json()
                    else:
                        self._draining=None
                        with self._request_lock:self.running=bool(self._business_pending or self.tasks.active)
                    result['stopped']=not self.running
            elif method == "task.start":
                result = self.tasks.start_probe().json()
            elif method == "task.snapshot":
                if params.get('task_id'):
                    from gui.document_imports import task_snapshot
                    result=task_snapshot(self.desktop,params['task_id'],params.get('offset',0))
                else:result=self.tasks.snapshot().json(params.get('offset',0))
            elif method == 'task.list':result=self.tasks.list()
            elif method == 'admission.start':
                from gui.admission import start
                result=start(self.desktop,params)
            elif method == 'import.review-page':
                from gui.admission import review_page
                result=review_page(self.desktop,params['generation'],params['plan_id'],
                                   params['revision'],params.get('offset',0))
            elif method == 'import.submission-page':
                from gui.admission import receipt_page
                result=receipt_page(self.desktop.import_submission(params['generation'],params['submission_id']),
                                    params.get('offset',0))
            elif method == 'task.documents':
                from gui.document_imports import documents
                result=documents(self.desktop,params['generation'],params.get('offset',0),params.get('limit',50),params.get('query',''),params.get('status','all'),params.get('submission_id'))
            elif method == 'task.batches':
                from gui.task_batches import batches
                result=batches(self.desktop,params['generation'],params.get('offset',0))
            elif method == 'task.failures':
                from gui.task_batches import failures
                result=failures(self.desktop,params['generation'],params['submission_id'],params.get('offset',0),cancel=read_cancel)
            elif method == 'task.usage':
                from gui.desktop_service import readonly
                from src.ocr_usage import batch_usage
                with readonly(self.desktop._library(params['generation'])) as usage_db:
                    usage_db.execute("BEGIN")
                    result = batch_usage(usage_db, params.get('offset', 0))
            elif method == 'task.batch':
                from gui.task_batches import operate
                if params['action'] in ('pause','resume','cancel'):
                    self._intent_writes.submit(lambda:None).result()
                result=operate(self.desktop,params['generation'],params['submission_id'],params['action'],
                               params['job_ids'],params.get('confirmed',False))
            elif method == 'task.concurrency':result=self.tasks.concurrency()
            elif method == 'task.set-concurrency':result=self.tasks.set_concurrency(params)
            elif method == "task.cancel":
                if params.get('task_id'):
                    from gui.document_imports import task_control
                    result=task_control(self.desktop,'cancel',params['task_id'],params.get('file_id'),persist=lambda save:self.persist_control(params['task_id'],save))
                else:result=self.tasks.cancel().json()
            elif method in {'task.pause','task.resume'}:
                from gui.document_imports import task_control
                result=task_control(self.desktop,method.split('.')[1],params['task_id'],params.get('file_id'),persist=lambda save:self.persist_control(params['task_id'],save))
            elif method == 'catalogue.admin':
                from gui.catalogue_admin import action
                result=action(self.desktop,params['generation'],params['operation'],params.get('args',{}))
            elif method == 'catalogue.sources':
                from gui.catalogue_actions import sources
                result=sources(self.desktop,params['generation'],params['ids'],params.get('offset',0))
            elif method == 'catalogue.metadata':
                from gui.catalogue_actions import metadata
                result=metadata(self.desktop,params['generation'],params['doc_id'],params.get('fields'))
            elif method == 'catalogue.process':
                from gui.catalogue_actions import process
                result=process(self.desktop,params['generation'],params['ids'],params['kind'],params.get('processing'))
            elif method == 'catalogue.submit-process':
                from gui.business_actions import submit_process
                result=submit_process(self.desktop,params['generation'],params['ids'],params['kind'],params.get('processing'),params['submission_id'])
            elif method == 'catalogue.preview-embed':
                from gui.business_actions import preview_embedding
                result=preview_embedding(self.desktop,params['generation'],params['ids'],params.get('processing'),cancel=read_cancel)
            elif method == 'catalogue.pending-ocr':
                from gui.ocr_preview import pending
                result=pending(self.desktop,params['generation'],params['ids'],cancel=read_cancel)
            elif method == 'catalogue.preview-ocr':
                from gui.ocr_preview import start
                result=start(self.desktop,params['generation'],params['ids'],params.get('processing'))
            elif method=='catalogue.delete-preview':
                from gui.delete_preview import preview
                result=preview(self.desktop,params['generation'],params['ids'])
            elif method=='catalogue.delete-confirm':
                from gui.delete_preview import confirm
                result=confirm(self.desktop,params['generation'],params['token'],params.get('confirmed',False))
            elif method == 'library.maintenance':
                if params['operation']=='confirm':
                    self.cancel_all_reads()
                from gui.library_maintenance import action
                result=action(self.desktop,params['generation'],params['operation'],params.get('args',{}))
            elif method == "library.snapshot":result=self.desktop.snapshot()
            elif method == "library.open":
                self.cancel_all_reads();self.cancel_all_vectors();result=self.desktop.open(params['path'])
            elif method == "library.create":
                self.cancel_all_reads();self.cancel_all_vectors();result=self.desktop.create(params['parent'],params['name'])
            elif method == "library.upgrade":
                self.cancel_all_reads();self.cancel_all_vectors();result=self.desktop.upgrade(params['generation'])
            elif method == "library.documents":result=self.desktop.documents(params['generation'],int(params.get('offset',0)))
            elif method == 'catalogue.query':
                if read_cancel is not None and read_cancel.is_set():raise ReaderCancelled('全目查询已取消。')
                result=self.desktop.catalogue(params['generation'],params['query'],params.get('scope'),params.get('offset',0),
                    params.get('limit',50),params.get('sort','id'),params.get('descending',False),
                    cancel=read_cancel,sort_progress=params.get('sort_progress') is True)
            elif method == 'catalogue.records':result=self.desktop.catalogue_records(params['generation'],params['ids'])
            elif method == 'reader.analysis':
                result=self.desktop.reader_analysis(params['generation'],params,cancel=read_cancel)
            elif method in {'catalogue.page','reader.page'}:
                if read_cancel is not None and read_cancel.is_set():raise ReaderCancelled('读取已取消。')
                result=self.desktop.catalogue_page(params['generation'],params['doc_id'],params['page'],params.get('query',{}),params.get('offset',0),params.get('version'),cancel=read_cancel,identity=method=='reader.page')
            elif method == 'reader.cancel':
                key=params.get('request_id')
                if not isinstance(key,str) or not _ID_RE.fullmatch(key):raise ValueError('读取请求 ID 无效。')
                with self._request_lock:
                    event=self._read_requests.get(key)
                    if event is not None:event.set()
                result={'requestId':key,'cancelled':event is not None}
            elif method == 'vector.status':
                from gui.vector_service import status as vector_status
                result=vector_status(self.desktop,params['generation'],filters=params.get('filters'),scope=params.get('scope'),
                    progressive=params.get('progressive') is True,cursor=params.get('cursor'),cancel=read_cancel)
            elif method == 'vector.maintenance':
                from gui.vector_service import maintenance
                result=maintenance(self.desktop,params['generation'],params,cancel=read_cancel)
            elif method == 'vector.search':
                from gui.vector_service import search as vector_search
                result=vector_search(self.desktop,params['generation'],params,cancel=read_cancel)
            elif method == 'vector.passages':
                from gui.vector_service import passages as vector_passages
                result=vector_passages(self.desktop,params['generation'],params,cancel=read_cancel)
            elif method == 'vector.cancel':
                key=params.get('request_id')
                if not isinstance(key,str) or not _ID_RE.fullmatch(key):raise ValueError('向量检索请求 ID 无效。')
                with self._request_lock:
                    event=self._vector_requests.get(key)
                    if event is not None:event.set()
                result={'requestId':key,'cancelled':event is not None}
            elif method == 'zotero.cancel':
                key=params.get('request_id')
                if not isinstance(key,str) or not _ID_RE.fullmatch(key):raise ValueError('Zotero 请求 ID 无效。')
                with self._request_lock:
                    event=self._zotero_requests.get(key)
                    if event is not None:event.set()
                result={'requestId':key,'cancelled':event is not None}
            elif method.startswith('zotero.'):
                from gui.zotero_service import dispatch as zotero_dispatch
                result=zotero_dispatch(self.desktop,method,params,cancel_event=read_cancel)
            elif method.startswith('reader.'):
                from gui.reader_service import dispatch
                result=dispatch(self.desktop,method,params)
            elif method == 'import.source-window':
                from gui.admission import MAX_DOCUMENTS
                from gui.document_imports import TOKEN
                generation, key = params['generation'],params['key']
                self.desktop._library(generation)
                sources,offset=params['sources'],params['offset']
                if (not isinstance(key,str) or not TOKEN.fullmatch(key) or type(offset) is not int
                        or not isinstance(sources,list) or not 1 <= len(sources) <= 512
                        or not 0 <= offset <= MAX_DOCUMENTS-len(sources)):
                    raise ValueError('预检来源分页无效。')
                if offset==0:
                    self._source_windows[generation,key]=[]
                    while len(self._source_windows)>4:self._source_windows.popitem(last=False)
                staged=self._source_windows.get((generation,key))
                if staged is None or len(staged)!=offset:
                    raise ValueError('预检清单已过期或顺序改变，请重新选择。')
                staged.extend(sources)
                result={'received':len(staged)}
            elif method == "import.preflight":
                if 'source_key' in params:
                    sources=self._source_windows.pop((params['generation'],params['source_key']),None)
                    if not sources or len(sources)!=params.get('source_count'):
                        raise ValueError('预检清单未完整接收，请重新选择。')
                else:
                    sources=params['sources']
                result = self.desktop.plan_start(sources, params['generation'], params.get('reuse_plan_id'),
                                                 params.get('folder_mode', 'single_doc'), params.get('measure_ocr') is True)
            elif method == "import.plan":result=self.desktop.plan_page(params['plan_id'],params['generation'],int(params.get('offset',0)),int(params.get('limit',50)))
            elif method == 'import.files':result=self.desktop.import_files(params['plan_id'],params['generation'],params['unit_id'],params.get('offset',0))
            elif method == 'import.pdf-metadata':
                from gui.document_imports import pdf_metadata
                result=pdf_metadata(self.desktop,params['plan_id'],params['generation'],params['unit_id'],params.get('file_id'))
            elif method == 'import.review':result=self.desktop.import_review(params['plan_id'],params['generation'],params['assignments'],params['engine'],params.get('processing'),params.get('offset',0),params.get('limit',50))
            elif method == 'import.submit':result=self.desktop.import_submit(params['plan_id'],params['generation'],params['revision'],params['assignments'],params['engine'],params.get('processing'),params['submission_id'])
            elif method == 'import.submission':result=self.desktop.import_submission(params['generation'],params['submission_id'])
            elif method == "import.estimate":result=self.desktop.plan_estimate(params['plan_id'],params['generation'],params['assignments'],params['engine'],params.get('processing'))
            elif method == "import.start":result=self.desktop.import_start(params['plan_id'],params['generation'],params['assignments'],params['engine'],params.get('processing'))
            elif method == "import.resume":result=self.desktop.resume(params['generation'],params['engine'],params.get('processing'))
            elif method == 'import.defaults':result=self.desktop.ingestion_defaults(params['generation'])
            elif method == 'import.pending':result=self.desktop.pending_imports(params['generation'],params.get('offset',0))
            elif method == 'import.retry':result=self.desktop.retry_import(params['generation'],params['job_id'],params.get('options'))
            elif method == 'import.dismiss':result=self.desktop.dismiss_import(params['generation'],params['job_id'])
            elif method == 'services.check-bailian-direct':
                from src.model_access.bailian_direct import check_direct
                result=check_direct(params.get('base_url'))
            elif method == 'services.check-mineru-direct':
                from src.model_access.bailian_direct import check_mineru_direct
                result=check_mineru_direct(params.get('base_url'))
            elif method == 'services.list':result=self.desktop.model_services()
            elif method == 'services.presets':
                from src.model_access.services import service_presets
                result=service_presets()
            elif method == 'services.save':result=self.desktop.model_service_save(params['service'],params.get('api_key',''),params.get('expected_revision'),params.get('clear_key',False))
            elif method == 'services.import':result=self.desktop.model_service_import(params['path'])
            elif method == 'services.archive':result=self.desktop.model_service_archive(params['id'],params.get('expected_revision'))
            elif method == 'services.test':result=self.desktop.model_service_test(params['id'])
            elif method == 'models.list':result=self.desktop.models()
            elif method == 'models.save':result=self.desktop.save_model(params['profile'],params.get('keys'),expected_revision=params.get('expected_revision'),clear_keys=params.get('clear_keys'))
            elif method == 'models.import':result=self.desktop.import_model_config(params['path'])
            elif method == 'models.test':result=self.desktop.test_model(params['profile_id'],params.get('role','both'))
            elif method == 'models.select':result=self.desktop.select_model(params['generation'],params['profile_id'])
            elif method == "job.history":
                result=self.desktop.history(params['generation'],int(params.get('offset',0)),
                                            int(params.get('limit',50)),archived=params.get('archived',False))
            elif method == "job.archive":
                if set(params)-{'generation','job_id','restore','confirm'}:raise ValueError('任务归档参数无效。')
                result=self.desktop.archive_job(params['generation'],params['job_id'],
                                                restore=params['restore'],confirm=params.get('confirm'))
            elif method == "job.detail":result=self.desktop.detail(params['generation'],int(params['job_id']),int(params.get('offset',0)),int(params.get('limit',50)))
            elif method == "ocr.status":result=self.desktop.ocr_status()
            elif method == "diagnostics.snapshot":
                result = {"protocol": PROTOCOL_VERSION, "pid": os.getpid(),
                          "real_library_access": self.desktop.root is not None,
                          "ocr_loaded": self.desktop.ocr_loaded, "vector_model_loaded": False,
                          "library_generation":self.desktop.generation,
                          "task": self.tasks.snapshot().json()}
            else:
                return self._error(request_id, "unknown_method", "未知 sidecar 方法。")
            response = self._ok(request_id, result)
            if method=='host.shutdown' and not result['stopped']:return response
            if method in {"task.start", "task.cancel", "task.batch", "job.archive", "host.shutdown","library.open","library.create","library.upgrade","import.preflight","import.start","import.resume","import.retry","import.dismiss","task.set-concurrency","models.save","models.import","models.select","models.test",'services.save','services.import','services.archive','services.test'}:
                with self._cache_lock:
                    self._cache[request_id] = response
                    while len(self._cache)>256:self._cache.popitem(last=False)
            return response
        except ReaderCancelled as exc:
            return self._error(request_id,'cancelled',str(exc))
        except TaskBusyError as exc:
            return self._error(request_id, "busy", str(exc), True)
        except (DesktopError,ValueError,KeyError,TypeError) as exc:
            if type(exc).__name__ == 'VectorSearchError' and isinstance(getattr(exc, 'code', None), str):
                code = exc.code
                return self._error(request_id, code, str(exc), code in {'network_error', 'rate_limited'}, getattr(exc, 'details', None))
            if type(exc).__name__ == 'ZoteroBridgeError' and isinstance(getattr(exc, 'code', None), str):
                return self._error(request_id, exc.code, str(exc), bool(getattr(exc, 'retryable', False)), getattr(exc, 'details', None))
            return self._error(request_id,"invalid_operation",str(exc))
        except BaseException as exc:
            logging.getLogger("sidecar").exception("request failed")
            return self._error(request_id, "internal_error",
                               f"sidecar 操作失败：{type(exc).__name__}")


def _configure() -> None:
    sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    sys.stdout.reconfigure(encoding="utf-8", errors="strict",
                           newline="\n", write_through=True)
    log_dir = runtime_dir() / "electron"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "sidecar.log", maxBytes=2_000_000,
                                  backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def main() -> int:
    if '__compiled__' in globals():
        from pathlib import Path
        from gui.pdf_runtime import install_packaged_pdf_hook
        install_packaged_pdf_hook(Path(sys.executable).parent)
        import multiprocessing
        multiprocessing.freeze_support()
    if len(sys.argv) >= 2 and sys.argv[1] == "--cli":
        from src.cli import main as cli_main
        sys.argv = ["sk", *sys.argv[2:]]
        if "--json" in sys.argv and sys.stdin is not None and not sys.stdin.isatty():
            sys.stdin.reconfigure(encoding="utf-8")
        raise SystemExit(cli_main())
    if len(sys.argv) >= 2 and sys.argv[1] == "--codex-plugin":
        for stream in (sys.stdout, sys.stderr):
            if stream is not None:
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        from src.codex_plugin import main as plugin_main
        raise SystemExit(plugin_main(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "--mcp":
        from src.mcp_server import main as mcp_main
        raise SystemExit(mcp_main(sys.argv[2:]))
    _configure()
    if '__compiled__' in globals():os.environ.setdefault('SK_OCR_MODE','external')
    # 保留协议 pipe 的独立 fd；第三方 Python/C/C++ stdout 均转 stderr。
    wire=os.fdopen(os.dup(sys.stdout.fileno()),'w',encoding='utf-8',buffering=1)
    os.dup2(sys.stderr.fileno(),sys.stdout.fileno());sys.stdout=sys.stderr
    protocol = SidecarProtocol(stream=wire)
    try:
        for line in sys.stdin.buffer:
            if len(line) > MAX_FRAME_BYTES:
                protocol.write(protocol._error("invalid", "frame_too_large",
                                               "JSONL 帧超过 4 MiB。"))
                continue
            try:
                request = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                protocol.write(protocol._error("invalid", "invalid_json",
                                               "JSONL 帧无法解析。"))
                continue
            pending=protocol.submit(request)
            if isinstance(request,dict) and request.get('method')=='host.shutdown' and pending is not None:
                pending.result()
            if not protocol.running:
                break
    finally:
        protocol.tasks.stop_admissions()
        try:protocol._shutdown.submit(protocol.stop_safely,timeout=10,drain_controls=True).result()
        finally:protocol.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
