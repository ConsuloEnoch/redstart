"""独占写入 FIFO + 独立只读预检通道。每个 runner 只能修改自己的任务。"""
from __future__ import annotations
from collections import OrderedDict,deque
from dataclasses import replace
from contextlib import contextmanager
import logging
import threading
import time
import uuid

class TaskContext:
    def __init__(self,manager,id):self.manager=manager;self.id=id
    def snapshot(self):return self.manager.get(self.id)
    def update(self,**changes):return self.manager._set_for(self.id,**changes)
    def begin_commit(self):
        self.manager.begin_commit(self.id)
    def note(self,message):
        state=self.snapshot();return self.update(message=message,logs=(state.logs+[message])[-200:])
    def file_update(self,id,**changes):return self.manager.file_update(self.id,id,**changes)
    def checkpoint(self,file_id=None):return self.manager._signals[self.id].checkpoint(file_id)
    def stopped_file(self,file_id):return file_id in self.manager._signals[self.id].cancelled_files
    def resource_wait(self):return self.manager.resource_wait(self.id)

class TaskSignal:
    """Event 兼容的协作控制：不冻结进程；只在业务边界等待。"""
    def __init__(self,manager,id):
        self.manager=manager;self.id=id;self.cancelled=threading.Event();self.condition=threading.Condition(manager._lock)
        self.paused=False;self.paused_files=set();self.cancelled_files=set()
        self.resource_wait_local=threading.local()
    def waiting_for_resource(self):return bool(getattr(self.resource_wait_local,'depth',0))
    def is_set(self):return not self.checkpoint()
    def wait(self,timeout):
        if not self.checkpoint():return True
        return self.cancelled.wait(timeout)
    def set(self):
        self.cancelled.set()
        with self.condition:self.condition.notify_all()
    def checkpoint(self,file_id=None):
        with self.condition:
            waiting=self.paused or file_id in self.paused_files
            if waiting and not self.cancelled.is_set() and file_id not in self.cancelled_files:
                # A parser fragment may reach its gate while the document
                # runner is still committing another page. Only the runner
                # can acknowledge that the document has yielded to a writer.
                worker=self.manager._cloud_threads.get(self.id)
                if worker is None or worker is threading.current_thread():
                    if file_id:self.manager.file_update(self.id,file_id,state='paused')
                    self.manager._set_for(self.id,state='paused',message='已在安全边界暂停；继续后处理剩余部分')
                    self.manager._release_cloud_slot(self.id)
                while (self.paused or file_id in self.paused_files) and not self.cancelled.is_set() and file_id not in self.cancelled_files:self.condition.wait(.2)
            allowed=not self.cancelled.is_set() and file_id not in self.cancelled_files
            if allowed and not self.waiting_for_resource():allowed=self.manager._cloud_checkpoint(self.id,file_id)
            if allowed and waiting:self.manager._set_for(self.id,state='pending' if self.waiting_for_resource() else 'running',message='等待原件处理资源…' if self.waiting_for_resource() else '继续处理…')
            return allowed

class TaskManager:
    TERMINAL=frozenset({'idle','done','partial','cancelled','failed'})
    FINISHED_FILES=frozenset({'done','partial','failed','cancelled','skipped'})
    def __init__(self,*,step_delay=.08,total=60,cloud_limit=None):
        from .tasks import TaskSnapshot
        self._Snapshot=TaskSnapshot;self._lock=threading.RLock();self._subscribers=[]
        self._records=OrderedDict();self._cancels={};self._signals={};self._lanes={};self._queue=deque();self._read_threads=set()
        self._finished = OrderedDict()
        self._ocr_pauses = OrderedDict()
        self._ocr_failures = OrderedDict()
        self.foreground = False
        self._unstarted=set();self._pending_cancel_hooks={}
        self._durable_describers={};self._durable_ids=set();self._durable_waiting=deque()
        self._active_count = self._pending_count = 0
        self._thread=None;self._writer=None;self._step_delay=step_delay;self._default_total=total
        from src.model_access.concurrency import automatic_concurrency
        self._automatic_limit=automatic_concurrency()
        self._concurrency_mode='auto' if cloud_limit is None else 'manual'
        self._concurrency_requested=cloud_limit
        if cloud_limit is None:cloud_limit=self._automatic_limit
        if type(cloud_limit) is not int or not 1<=cloud_limit<=4:raise ValueError('云任务并发必须为 1–4。')
        self._cloud_limit=cloud_limit;self._cloud_ready=deque();self._cloud_threads={};self._cloud_slots=set()
        self._dispatch_condition=threading.Condition(self._lock);self._admission_lock=threading.Lock();self._admitting=0
        self._stop_epoch=0;self._stopping_admissions=0
        self._batch_queued=None
        self._session_id=uuid.uuid4().hex;self._sequence=0
        self._snapshot=TaskSnapshot(None,'idle',0,0,0,'暂无任务',session_id=self._session_id)
    def _record(self, state):
        """Update queue counts under the existing lock, once per transition.

        A progress snapshot can be requested for every network read. Do not
        enumerate thousands of other documents there. Only terminal records
        are evicted, so eviction cannot change either count.
        """
        old = self._records.get(state.task_id)
        if old is None or old.state != state.state:
            if state.state in self.TERMINAL:
                self._finished[state.task_id] = None
            else:
                self._finished.pop(state.task_id, None)
            if old is not None:
                self._active_count -= old.state not in self.TERMINAL
                self._pending_count -= old.state == 'pending'
            self._active_count += state.state not in self.TERMINAL
            self._pending_count += state.state == 'pending'
        self._records[state.task_id] = state
    def _aggregate(self,state):
        active = self._active_count + self._admitting
        pending = self._pending_count
        return replace(state,active_count=active,pending_count=pending,concurrency_limit=self._cloud_limit,
                       concurrency_mode=self._concurrency_mode,concurrency_requested=self._concurrency_requested,
                       automatic_concurrency_limit=self._automatic_limit,
                       running_count=sum(id in self._records and self._records[id].state not in self.TERMINAL|{'paused','pending'} for id in self._cloud_slots)+int(self._writer in self._records and self._records[self._writer].state not in self.TERMINAL and self._records[self._writer].kind!='model-test'))
    def snapshot(self):
        with self._lock:return self._aggregate(self._snapshot)
    def get(self,id):
        with self._lock:entry=self._durable_describers.get(id)
        if entry:
            hydrate_lock,describe=entry
            with hydrate_lock:
                with self._lock:needed=self._durable_describers.get(id) is entry
                if needed:
                    files=describe()
                    with self._lock:
                        if self._durable_describers.pop(id,None) and id in self._records and not self._records[id].files:
                            self._records[id]=replace(self._records[id],files=files,file_count=len(files))
        with self._lock:
            if id not in self._records:raise ValueError('任务不存在或已超出会话保留范围。')
            return self._aggregate(self._records[id])
    def list(self,*,all_records=False):
        with self._lock:
            rows=[];summary=self._aggregate(self._snapshot)
            fields=('active_count','pending_count','concurrency_limit','running_count','concurrency_mode','concurrency_requested','automatic_concurrency_limit')
            aggregate={key:getattr(summary,key) for key in fields}
            records=list(self._records.values())
            for p in records if all_records else records[-128:]:
                row=p.json()|aggregate;row['logs']=[]
                row['file_count']=max(p.file_count,len(p.files));row['files']=[] # 逐文件详情由作用域 snapshot 获取，避免列表超过帧上限
                # 列表只发送进度和终态摘要，不重复传预检表或完整日志。
                if row['result'] and not row['result'].get('local_only'):
                    row['result']={k:v for k,v in row['result'].items() if k in {'job_id','cancelled','failed','failed_pages','failed_stages','embedding_error','files_in','processed','skip_dup'}}
                rows.append(row)
            return {'session_id':self._session_id,'sequence':self._sequence,'rows':rows,
                    'concurrency_limit':summary.concurrency_limit,'running_count':summary.running_count,'pending_count':summary.pending_count,
                    'concurrency_mode':summary.concurrency_mode,'concurrency_requested':summary.concurrency_requested,
                    'automatic_concurrency_limit':summary.automatic_concurrency_limit}
    def concurrency(self):
        with self._lock:
            state=self._aggregate(self._snapshot)
            return {'mode':self._concurrency_mode,'limit':self._cloud_limit,'automatic_limit':self._automatic_limit,
                    'configured_limit':self._concurrency_requested,'running_count':state.running_count,'pending_count':state.pending_count}
    def set_concurrency(self,value):
        if not isinstance(value,dict) or set(value)-{'mode','limit'}:raise ValueError('任务并发设置无效。')
        mode=value.get('mode');requested=value.get('limit')
        if mode not in {'auto','manual'} or mode=='manual' and (type(requested) is not int or not 1<=requested<=4):raise ValueError('请选择自动并发，或 1–4 项任务。')
        if mode=='auto' and requested is not None:raise ValueError('自动并发无需填写任务数。')
        from src.model_access.concurrency import automatic_concurrency
        with self._lock:
            self._automatic_limit=automatic_concurrency();self._concurrency_mode=mode
            self._concurrency_requested=requested if mode=='manual' else None
            self._cloud_limit=requested if mode=='manual' else self._automatic_limit
            self._pump_cloud_locked();self._sequence+=1
            self._snapshot=replace(self._snapshot,sequence=self._sequence)
            if self._snapshot.task_id in self._records:self._records[self._snapshot.task_id]=self._snapshot
            state=self._aggregate(self._snapshot)
        self._notify(state)
        return self.concurrency()
    @property
    def active(self):return self.snapshot().active_count>0
    @property
    def write_busy(self):
        with self._lock:return any(self._lanes.get(id) in {'write','cloud'} and p.state not in self.TERMINAL for id,p in self._records.items())
    def document_busy(self,generation,document_id):
        with self._lock:
            for state in self._records.values():
                if state.library_generation!=generation or state.state in self.TERMINAL:continue
                if (state.kind=='upgrade' or state.document_id==document_id
                        or any(row.get('document_id')==document_id for row in state.files)):
                    return True
            return False
    def subscribe(self,callback):self._subscribers.append(callback)
    def _notify(self,state):
        for callback in tuple(self._subscribers):
            try:callback(state)
            except Exception:logging.getLogger('desktop').debug('task subscriber failed',exc_info=True)
    def _set_for(self,id,**changes):
        with self._lock:
            self._sequence+=1;self._record(replace(self._records[id],sequence=self._sequence,**changes))
            self._snapshot=self._records[id]
            if self._batch_queued is not None:return self._snapshot
            state=self._aggregate(self._snapshot)
            if state.state in self.TERMINAL:self._trim_finished()
        self._notify(state);return state
    def _trim_finished(self):
        # Walking a backlog of N waiting documents after every completion
        # makes an otherwise streaming import quadratic.
        if len(self._finished)<=128:return
        for old in tuple(self._finished):
            if len(self._finished)<=128:break
            if (old==self._snapshot.task_id
                    or old in self._cloud_threads or old==self._writer):continue
            self._finished.pop(old)
            self._records.pop(old);self._signals.pop(old,None);self._cancels.pop(old,None)
            self._lanes.pop(old,None);self._unstarted.discard(old);self._pending_cancel_hooks.pop(old,None)
            self._durable_describers.pop(old,None);self._durable_ids.discard(old)
    def update(self,**changes):return self._set_for(self._snapshot.task_id,**changes)
    def note(self,message):return TaskContext(self,self._snapshot.task_id).note(message)
    def start_durable_batch(self,specs):
        """Admit compact references to already-committed document jobs.

        The full source manifest and frozen credentials remain in SQLite. Only
        the first 64 ready references enter the dispatch window, and runners
        load their manifest when they actually obtain an execution slot.
        """
        from .tasks import TaskBusyError
        with self._admission_lock,self._lock:
            if self._stopping_admissions:raise TaskBusyError('任务已保存，正在停止；下次打开可明确恢复。')
            created=[]
            for spec in specs:
                id=spec['task_id']
                if id in self._records:continue
                self._sequence+=1;self._signals[id]=TaskSignal(self,id);self._cancels[id]=self._signals[id]
                self._lanes[id]='cloud';self._unstarted.add(id)
                self._pending_cancel_hooks[id]=spec['on_cancel_pending']
                self._durable_describers[id]=(threading.Lock(),spec['describe'])
                self._durable_ids.add(id)
                self._record(self._Snapshot(id,'pending',self._sequence,0,0,'已保存，等待文献执行额度',
                    kind=spec.get('kind','ingest'),job_id=spec['job_id'],library_generation=spec['generation'],
                    phase='queued',session_id=self._session_id,title=spec['title'],pausable=True,
                    file_count=spec.get('file_count',0),submission_id=spec.get('submission_id'),
                    logical_task_id=spec.get('logical_task_id',id),document_id=spec.get('document_id')))
                self._signals[id].pending_runner=spec['runner'];self._durable_waiting.append((id,spec['runner']))
                group=spec.get('ocr_group')
                self._signals[id].ocr_group=group
                if group and not spec.get('recovering') and group in self._ocr_pauses:
                    self._hold_ocr(id,self._ocr_pauses[group])
                self._snapshot=self._records[id];created.append(id)
            self._trim_finished()
            self._pump_cloud_locked()
            summary=self._aggregate(self._snapshot)
            fields=('active_count','pending_count','concurrency_limit','running_count','concurrency_mode','concurrency_requested','automatic_concurrency_limit')
            aggregate={key:getattr(summary,key) for key in fields}
            result=[replace(self._records[id],**aggregate) for id in created]
        if result:self._notify(result[-1])
        return result

    def _hold_ocr(self, key, reason):
        signal = self._signals[key]
        signal.ocr_hold = reason
        # A foreground CLI must terminate. It can still register the remaining
        # originals, but those workers may not issue any new OCR requests.
        if (not self.foreground and key in self._unstarted and key not in self._cloud_threads
                and not signal.paused):
            signal.paused = True
            self._sequence += 1
            self._record(replace(self._records[key], state='paused', phase='service_paused',
                                 sequence=self._sequence, message=reason))

    def hold_ocr_group(self, task_id, reason):
        """Pause the queued siblings sharing this submission and frozen parser."""
        with self._lock:
            group = getattr(self._signals.get(task_id),'ocr_group',None)
            if not group:
                return
            self._ocr_pauses[group] = reason
            while len(self._ocr_pauses)>128:
                self._ocr_pauses.popitem(last=False)
            for key, signal in self._signals.items():
                if (getattr(signal,'ocr_group',None) == group and
                        self._records[key].state not in self.TERMINAL and not signal.cancelled.is_set()):
                    self._hold_ocr(key,reason)
            published = self._aggregate(self._snapshot)
        self._notify(published)

    def ocr_feedback(self,task_id,success):
        """Count consecutive transport failures across short documents as well."""
        with self._lock:
            group=getattr(self._signals.get(task_id),'ocr_group',None)
            if not group:return 0
            if success:
                self._ocr_failures.pop(group,None)
                return 0
            self._ocr_failures[group]=self._ocr_failures.get(group,0)+1
            while len(self._ocr_failures)>128:self._ocr_failures.popitem(last=False)
            return self._ocr_failures[group]
    def _refill_durable_locked(self):
        while self._durable_waiting and len(self._cloud_ready)<64:
            id,runner=self._durable_waiting.popleft()
            if id in self._records and self._records[id].state not in self.TERMINAL:
                self._cloud_ready.append((id,runner))
    def start_operation(self,kind,runner,*,generation=None,queue=False,lane='write',title='',files=None,pausable=False,on_accept=None,on_cancel_pending=None):
        from .tasks import TaskBusyError
        if lane not in {'read','write','cloud'}:raise ValueError('任务通道无效。')
        with self._lock:
            if self._stopping_admissions:raise TaskBusyError('正在安全停止任务，请稍后重试。')
            entry_epoch=self._stop_epoch
        # Acceptance can write SQLite. Never hold the progress/queue lock while
        # waiting for a library writer which may itself publish progress.
        with self._admission_lock:
            with self._lock:
                if self._stopping_admissions or entry_epoch!=self._stop_epoch:raise TaskBusyError('正在安全停止任务，请稍后重试。')
                if not queue and self.active:raise TaskBusyError('已有任务正在运行，请等待或停止后再操作。')
                if sum(p.state not in self.TERMINAL for key,p in self._records.items() if key not in self._durable_ids)+self._admitting>=64:raise TaskBusyError('最多排队 64 项非持久操作。')
                self._admitting+=1;id=uuid.uuid4().hex;epoch=self._stop_epoch
            try:changes=on_accept(id) or {} if on_accept else {}
            except BaseException:
                with self._lock:self._admitting-=1
                raise
            with self._lock:
                cancelled_admission=epoch!=self._stop_epoch
                if not cancelled_admission:self._admitting-=1
                self._sequence+=1;self._signals[id]=TaskSignal(self,id);self._cancels[id]=self._signals[id]
                self._unstarted.add(id)
                if on_cancel_pending is not None:self._pending_cancel_hooks[id]=on_cancel_pending
                state='running' if lane=='read' or not self.write_busy else 'pending';self._lanes[id]=lane
                entry=self._Snapshot(id,state,self._sequence,0,0,'正在预检…' if lane=='read' else '已加入队列',kind=kind,library_generation=generation,phase='preparing' if lane=='read' else 'queued',session_id=self._session_id,title=title,files=files or [],file_count=len(files or []),pausable=pausable)
                self._record(replace(entry,**changes) if changes else entry)
                self._snapshot=self._records[id]
                self._trim_finished()
                if cancelled_admission:
                    self._signals[id].set();self._unstarted.discard(id);self._pending_cancel_hooks.pop(id,None)
                    self._record(replace(self._records[id],state='cancelled',phase='cancelled',message='受理期间已收到停止请求，未启动处理。',result={'cancelled':True}))
                    self._snapshot=self._records[id]
                elif lane=='write':
                    self._queue.append((id,runner))
                    if self._thread is None or not self._thread.is_alive():
                        self._thread=threading.Thread(target=self._dispatch,name='shiliao-write-queue',daemon=False);self._thread.start()
                elif lane=='cloud':
                    self._signals[id].pending_runner=runner
                    self._cloud_ready.append((id,runner));self._pump_cloud_locked()
                else:
                    thread=threading.Thread(target=self._read_run,args=(id,runner),name='shiliao-preflight',daemon=False);self._read_threads.add(thread);thread.start()
                published=self._aggregate(self._records[id])
            if cancelled_admission:
                try:
                    if on_cancel_pending:on_cancel_pending(id)
                finally:
                    with self._lock:
                        self._admitting-=1;published=self._aggregate(self._records[id]);self._dispatch_condition.notify_all()
        self._notify(published);return published
    def _pump_cloud_locked(self):
        """FIFO cloud orchestration; no worker owns a library transaction here."""
        if self._batch_queued is not None:return
        self._refill_durable_locked()
        if self._writer is not None or self._queue or self._stopping_admissions:return
        while self._cloud_ready and len(self._cloud_slots)<self._cloud_limit:
            id,runner=self._cloud_ready.popleft();state=self._records.get(id)
            self._refill_durable_locked()
            if state is None or state.state in self.TERMINAL:continue
            signal=self._signals[id]
            if signal.paused:continue
            self._cloud_slots.add(id)
            if runner is None:
                self._set_for(id,state='running',message='已取得自动并发名额，继续处理…')
                signal.condition.notify_all();continue
            self._set_for(id,state='running',phase='preparing',message='正在准备并行云端任务…')
            thread=threading.Thread(target=self._cloud_run,args=(id,runner),name='shiliao-cloud-job',daemon=False)
            self._cloud_threads[id]=thread;thread.start()
    def _release_cloud_slot(self,id):
        with self._lock:
            if self._lanes.get(id)!='cloud':return
            self._cloud_slots.discard(id);self._pump_cloud_locked()
            self._dispatch_condition.notify_all()
    def _cloud_checkpoint(self,id,file_id=None):
        if self._lanes.get(id)!='cloud':return True
        signal=self._signals[id]
        with signal.condition:
            while id not in self._cloud_slots and not signal.cancelled.is_set() and file_id not in signal.cancelled_files:
                if signal.paused:
                    if self._records[id].state!='paused':self._set_for(id,state='paused',message='已暂停，自动并发名额已让出。')
                    signal.condition.wait(.1);continue
                if not any(key==id for key,_ in self._cloud_ready):self._cloud_ready.append((id,None))
                if self._records[id].state!='pending':self._set_for(id,state='pending',message='等待自动并发名额…')
                self._pump_cloud_locked()
                if id not in self._cloud_slots:signal.condition.wait(.1)
            return not signal.cancelled.is_set() and file_id not in signal.cancelled_files
    @contextmanager
    def resource_wait(self,id):
        """Waiting for a source cannot consume all slots needed by its owner."""
        if self._lanes.get(id)!='cloud':
            yield;return
        signal=self._signals[id];depth=getattr(signal.resource_wait_local,'depth',0)
        signal.resource_wait_local.depth=depth+1
        if not depth:
            self._release_cloud_slot(id)
            self._set_for(id,state='pending',phase='resource_wait',message='等待同一原件的处理任务完成，自动并发名额已让出。')
        try:yield
        finally:
            signal.resource_wait_local.depth=depth
            if not depth:signal.checkpoint()
    def _cloud_run(self,id,runner):
        try:self._execute(id,runner)
        finally:
            with self._lock:
                self._cloud_threads.pop(id,None);self._cloud_slots.discard(id)
                self._cloud_ready=deque((key,run) for key,run in self._cloud_ready if key!=id)
                self._pump_cloud_locked();self._dispatch_condition.notify_all()
    def _dispatch(self):
        while True:
            with self._dispatch_condition:
                if not self._queue:
                    self._writer=None;self._thread=None;self._pump_cloud_locked();return
                while self._queue and self._cloud_slots:self._dispatch_condition.wait()
                if not self._queue:continue
                id,runner=self._queue.popleft()
                if self._records[id].state=='cancelled':continue
                self._writer=id
            self._set_for(id,state='running',phase='preparing',message='正在准备…')
            self._execute(id,runner)
            with self._lock:
                self._writer=None
                if not self._queue:self._pump_cloud_locked()
    def _read_run(self,id,runner):
        try:self._execute(id,runner)
        finally:
            with self._lock:self._read_threads.discard(threading.current_thread())
    def _execute(self,id,runner):
        context=TaskContext(self,id);cancel=self._cancels[id]
        try:
            if id in self._durable_ids:self.get(id)
            allowed=cancel.checkpoint()
            # Claim execution and discard the pending-only hook atomically with
            # cancel(). A paused queued task has not started its runner yet.
            with self._lock:
                started=allowed and not cancel.cancelled.is_set()
                self._unstarted.discard(id)
                if started:self._pending_cancel_hooks.pop(id,None)
            if started:result=dict(runner(context,cancel) or {})
            else:result={'cancelled':True}
            # A generated connection probe has already checked cancellation
            # before committing its verified result. A late stop while that
            # metadata is being saved must not contradict the durable verdict.
            current = context.snapshot()
            verified_probe=(current.kind=='model-test' and result.get('synthetic_only') is True
                            and result.get('success') is True and not result.get('cancelled'))
            state='cancelled' if result.get('cancelled') or (cancel.cancelled.is_set() and not verified_probe) else 'partial' if result.get('failed') or result.get('failed_pages') or result.get('failed_stages') else 'done'
            completion = {}
            # The active step is counted only in the terminal event. This avoids
            # briefly reporting a ninth stage, or claiming an aborted scan finished.
            if (state == 'done' and current.maintenance_detail is not None
                    and current.completed + 1 == current.total
                    and ('report' not in result or len(result['report'].get('timings', {})) == current.total)):
                completion['completed'] = current.total
            self._set_for(id, state=state, phase=state, result=result, **completion,
                          failed_pages=int(result.get('failed_pages', 0)),
                          message={'done':'已完成','partial':'部分完成，请查看失败详情','cancelled':'已取消，已完成成果保留'}[state])
        except BaseException as exc:
            from src.model_access.contracts import ProcessingCancelled
            if isinstance(exc, ProcessingCancelled) and cancel.cancelled.is_set():
                self._set_for(id,state='cancelled',phase='cancelled',result={'cancelled':True},message='已取消')
                return
            logging.getLogger('desktop').exception('operation failed')
            self._set_for(id,state='failed',phase='failed',error=f'{type(exc).__name__}: {exc}',message=f'任务失败：{type(exc).__name__}: {exc}',result=getattr(exc,'public_result',None))
    def file_update(self,id,file_key,**changes):
        with self._lock:
            rows=self._records[id].files
            signal=self._signals[id]
            positions=getattr(signal,'positions',{})
            index=positions.get(file_key)
            if index is None or index>=len(rows) or rows[index]['id']!=file_key:
                signal.positions={row['id']:i for i,row in enumerate(rows)}
                index=signal.positions.get(file_key)
            if index is not None:
                rows=rows.copy()
                if rows[index]['state']=='cancelled':changes=dict(changes,state='cancelled')
                row=rows[index]=dict(rows[index],**changes)
                if row.get('phase')=='ocr_complete' and row['state'] in self.FINISHED_FILES:
                    signal.paused_files.discard(file_key);signal.condition.notify_all()
            return self._set_for(id,files=rows)
    def _scope(self,id,file_id):
        if id not in self._records:raise ValueError('任务不存在。')
        if file_id and not any(p['id']==file_id for p in self._records[id].files):raise ValueError('文件任务不存在。')
        return self._records[id],self._signals[id]
    def pause(self,id,file_id=None):
        with self._lock:
            state,signal=self._scope(id,file_id)
            if not state.pausable:raise ValueError('此任务不支持暂停。')
            if state.state in self.TERMINAL:return self._aggregate(state)
            if file_id:
                if next(row for row in state.files if row['id']==file_id)['state'] in self.FINISHED_FILES:return self._aggregate(state)
                signal.paused_files.add(file_id)
                return self.file_update(id,file_id,state='paused' if state.state=='pending' else 'pausing')
            signal.paused=True
            if id in self._unstarted and id not in self._cloud_threads:
                return self._set_for(id,state='paused',message='已暂停，尚未启动文献处理。')
            return self._set_for(id,state='pausing',message='暂停请求已收到，等待当前页／请求结束')
    def resume_task(self,id,file_id=None):
        with self._lock:
            state,signal=self._scope(id,file_id)
            if state.state in self.TERMINAL:return self._aggregate(state)
            if file_id and next(row for row in state.files if row['id']==file_id)['state'] in self.FINISHED_FILES:return self._aggregate(state)
            if file_id:signal.paused_files.discard(file_id)
            else:
                signal.paused=False;signal.paused_files.clear()
                signal.ocr_hold=None
                self._ocr_pauses.pop(getattr(signal,'ocr_group',None),None)
                self._ocr_failures.pop(getattr(signal,'ocr_group',None),None)
            signal.condition.notify_all()
            if self._lanes.get(id)=='cloud' and id in self._unstarted and id not in self._cloud_threads:
                # A queued paused cloud task has not created a worker yet.
                queued=(id in self._batch_queued if self._batch_queued is not None else
                        any(key==id for key,_ in self._cloud_ready) or any(key==id for key,_ in self._durable_waiting))
                if not queued and hasattr(signal,'pending_runner'):
                    queue=self._durable_waiting if id in self._durable_ids else self._cloud_ready
                    queue.append((id,signal.pending_runner))
                self._pump_cloud_locked()
            return self.file_update(id,file_id,state='pending') if file_id else self._set_for(id,state='running' if id in self._cloud_slots else 'pending',message='继续请求已收到')
    def begin_commit(self, id):
        from src.model_access.contracts import ProcessingCancelled
        with self._lock:
            state, signal = self._scope(id, None)
            if signal.cancelled.is_set():
                raise ProcessingCancelled("操作在写入前已取消")
            signal.committing = True
            self._set_for(id, phase='committing', message='正在提交，等待完成或回滚')

    def control_submission(self,generation,submission_id,job_ids,action):
        """Apply live controls together, before a freed slot can start a sibling.

        Use compact queue records. Never hydrate a waiting manifest or run a
        cancellation's database hook while holding the scheduling lock.
        """
        changed=set();writes=[]
        with self._lock:
            self._batch_queued={key for key,_ in self._cloud_ready}
            self._batch_queued.update(key for key,_ in self._durable_waiting)
            try:
                for key,task in tuple(self._records.items()):
                    if (task.library_generation!=generation or task.submission_id!=submission_id
                            or task.job_id not in job_ids or task.state in self.TERMINAL
                            or task.state=='stopping' or getattr(self._signals[key],'committing',False)):
                        continue
                    if action=='pause' and task.pausable and task.state in {'pending','running'}:
                        self.pause(key)
                    elif action=='resume' and task.state in {'paused','pausing'}:
                        self.resume_task(key)
                    elif action=='cancel':
                        self.cancel(key,persist=writes.append)
                    else:continue
                    changed.add(task.job_id)
            finally:
                if action=='cancel':
                    self._cloud_ready=deque(entry for entry in self._cloud_ready if entry[0] in self._batch_queued)
                    self._durable_waiting=deque(entry for entry in self._durable_waiting if entry[0] in self._batch_queued)
                    self._trim_finished()
                self._batch_queued=None
                self._pump_cloud_locked()
            # One refresh event, as at admission. Per-document state and
            # sequence numbers are still available through list/snapshot.
            published=self._aggregate(self._snapshot)
        if changed:self._notify(published)
        return changed,writes

    def cancel(self,id=None,file_id=None,*,persist=None):
        with self._lock:
            id=id or self._writer or self._snapshot.task_id
            if id is None:return self.snapshot()
            state,signal=self._scope(id,file_id)
            if state.state in self.TERMINAL or getattr(signal, 'committing', False):return self._aggregate(state)
            if file_id:
                with signal.condition:signal.cancelled_files.add(file_id);signal.paused_files.discard(file_id);signal.condition.notify_all()
                updated=self.file_update(id,file_id,state='cancelled',message='已取消后续步骤；已经入库的成果保留')
                if id not in self._unstarted or not all(row['state'] in {'cancelled','skipped','done'} for row in updated.files):return updated
            state=self._records[id]
            if state.state in self.TERMINAL:return self._aggregate(state)
            not_started=id in self._unstarted
            hook=self._pending_cancel_hooks.pop(id,None) if not_started else None
            if not_started:self._unstarted.discard(id)
            self._cancels[id].set()
            if self._batch_queued is not None:
                self._batch_queued.discard(id)
            else:
                self._cloud_ready=deque((key,run) for key,run in self._cloud_ready if key!=id)
                self._durable_waiting=deque((key,run) for key,run in self._durable_waiting if key!=id)
            if not_started and self._lanes.get(id)=='write':
                self._queue=deque((key,run) for key,run in self._queue if key!=id)
            if not_started:self._cloud_slots.discard(id)
            self._sequence+=1
            self._record(replace(state,sequence=self._sequence,state='cancelled' if not_started else 'stopping',phase='cancelled' if not_started else state.phase,message='已移出队列，未处理来源' if not_started else '正在安全停止，等待当前处理单元结束',result=(dict(state.result or {})|{'cancelled':True}) if not_started else state.result))
            self._snapshot=self._records[id]
            if self._batch_queued is not None:
                if hook is not None:persist(lambda conn:hook(id,conn))
                self._dispatch_condition.notify_all()
                return self._snapshot
            published=self._aggregate(self._snapshot)
            self._trim_finished()
            self._pump_cloud_locked();self._dispatch_condition.notify_all()
        # Accepted business jobs already exist in SQLite. Finish them before
        # returning, without holding the queue lock while waiting for a writer.
        if hook is not None:
            try:
                if persist:persist(lambda:hook(id))
                else:hook(id)
            except Exception as exc:
                self._set_for(id,error=f'{type(exc).__name__}: {exc}',message='任务已取消，但历史状态保存失败，请检查资料库。')
                raise
        self._notify(published);return published
    def stop_admissions(self):
        """Permanently close this manager when its host starts shutting down."""
        with self._lock:
            if not self._stopping_admissions:
                self._stopping_admissions=1;self._stop_epoch+=1

    def interrupt_waiting_documents(self):
        """Leave unstarted durable jobs in SQLite for explicit recovery.

        Only the closing host uses this. A user cancellation still invokes
        the normal per-job hook. Do not write a cancelled job and immediately
        change it back to pending for every document in a large submission.
        """
        with self._lock:
            if not self._stopping_admissions:
                raise RuntimeError('须先停止接收新任务。')
            waiting = self._unstarted.intersection(self._durable_ids)
            if not waiting:
                return
            self._cloud_ready = deque(item for item in self._cloud_ready if item[0] not in waiting)
            self._durable_waiting = deque(item for item in self._durable_waiting if item[0] not in waiting)
            for key in waiting:
                self._pending_cancel_hooks.pop(key, None)
                self._unstarted.discard(key)
                self._signals[key].set()
                self._sequence += 1
                self._snapshot = replace(self._records[key], sequence=self._sequence,
                    state='cancelled', phase='cancelled', message='正在退出，尚未开始的任务保留供恢复。')
                self._record(self._snapshot)
            self._trim_finished()
            self._dispatch_condition.notify_all()

    def cancel_and_wait(self,timeout=10):
        with self._lock:
            self._stop_epoch+=1;self._stopping_admissions+=1
            ids=[p.task_id for p in self._records.values() if p.state not in self.TERMINAL]
        try:
            for id in ids:self.cancel(id)
            deadline=time.monotonic()+timeout
            while self.active and time.monotonic()<deadline:time.sleep(.02)
            return self.snapshot()
        finally:
            with self._lock:self._stopping_admissions-=1;self._dispatch_condition.notify_all()
    def start_probe(self):
        def run(context,cancel):
            context.update(total=self._default_total)
            for n in range(1,self._default_total+1):
                if cancel.wait(self._step_delay):return {'cancelled':True}
                context.update(completed=n,message=f'合成任务 {n}/{self._default_total}')
            return {}
        return self.start_operation('probe',run,title='合成任务')
