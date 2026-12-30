"""逐文件进程，使用真实 source_file_id 和页提交结果。"""
import time
from contextlib import closing
from contextlib import contextmanager
from pathlib import Path
from src.db import connect,LIB_DB_NAME

class FileProgress:
    def __init__(self,context,root):
        self.context=context;self.root=root;self.last_save=0;self.scopes={};self.original_ids={};self.atomic=False;self.waiting_resource=False
        self.page_states={};self.attempt_failures={}
        self.page_counts={};self.missing_targets=None
        self._registered_index={};self._digest_index={}
        self._published={};self._total=0;self._completed=0
        self._has_chunks=False
        self.rerun_targets=None;self.rerun_states={}
    @contextmanager
    def atomic_registration(self):
        """Registration commits promptly; a pause waits outside its short lock."""
        self.atomic=True
        try:yield
        finally:self.atomic=False
    def checkpoint(self,id):
        if not self.atomic:return self.context.checkpoint(id)
        return not self.context.manager._signals[self.context.id].cancelled.is_set() and not self.context.stopped_file(id)
    @contextmanager
    def resource_wait(self):
        from contextlib import nullcontext
        previous=self.waiting_resource;self.waiting_resource=True
        try:
            with self.context.resource_wait() if hasattr(self.context,'resource_wait') else nullcontext():yield
        finally:self.waiting_resource=previous
    def start(self,total_units,total_pages=None):self.context.update(phase='processing',completed=0,total=int(total_pages or 0))
    def unit(self,index,title):self.context.note(f'文献 {index}：{title}')
    def note(self,text):self.context.note(text)
    def close(self,*args):pass
    def page_done(self):
        # OCR callbacks report committed page identities. Recount their current
        # states instead of adding attempts to pages restored from an old job.
        if self._sync_page_totals():return
        state=self.context.snapshot()
        self.context.update(completed=state.completed+1)
    def row(self,fid=None,digest=None):
        rows=self.context.snapshot().files
        if not self._registered_index and not self._digest_index:
            for i,row in enumerate(rows):
                if row.get('file_id'):self._registered_index[row['file_id']]=i
                if row.get('digest'):self._digest_index.setdefault(row['digest'],i)
        index=self._registered_index.get(fid) if fid is not None else self._digest_index.get(digest)
        def matches(row):
            return ((fid is not None and row.get('file_id')==fid) or
                    (digest and row.get('digest')==digest and not row.get('file_id') and row['state']!='cancelled'))
        if index is not None and index<len(rows) and matches(rows[index]):return rows[index]
        for i,row in enumerate(rows):
            if matches(row):
                if fid is not None:self._registered_index[fid]=i
                elif digest:self._digest_index[digest]=i
                return row
        return None
    def before_file(self,digest):
        row=self.row(digest=digest)
        return bool(row and self.checkpoint(row['id']))
    def file_registered(self,digest,fid,did):
        row=self.row(digest=digest)
        if row:
            self._registered_index[fid]=self._digest_index[digest]
            self.context.file_update(row['id'],file_id=fid,document_id=did,state='pending',phase='stored',bytes_done=row['bytes'])
        self.persist()
    def file_duplicate(self,digest):
        row=self.row(digest=digest)
        if row:self.context.file_update(row['id'],state='skipped',phase='duplicate',message='同内容已在库内，未重复保存')
    def doc_pages(self,title,total):self.refresh()
    def attach_scope(self,fid,physical_pages):
        """Count this task's physical source pages without changing library totals."""
        self.scopes[fid]=set(physical_pages)
        row=self.row(fid=fid)
        if row and row.get('unit')!='chunk':
            with closing(connect(self.root/LIB_DB_NAME)) as conn:self._refresh_page_row(conn,row)
    def _refresh_page_row(self,conn,row):
        from src.edition_scope import adopted
        pages=list(conn.execute(f"""SELECT id,ocr_status,uuid FROM {adopted(conn,'pages')}
            WHERE document_id=(SELECT document_id FROM files WHERE id=?) AND source_file_id=?
            ORDER BY page_no""",(row['file_id'],row['file_id'])))
        scope=self.scopes.get(row['file_id'])
        if self.rerun_targets is not None:
            self.page_states[row['file_id']]={page['id']:self.rerun_states.get(page['id'],'pending') for page in pages if page['uuid'] in self.rerun_targets}
        elif self.missing_targets is not None:
            self.page_states[row['file_id']]={p['id']:p['ocr_status'] for p in pages if p['uuid'] in self.missing_targets}
        else:self.page_states[row['file_id']]={page[0]:page[1] for number,page in enumerate(pages,1) if scope is None or number in scope}
        statuses=self.page_states[row['file_id']]
        failures=self.attempt_failures.get(row['file_id'],set())
        done=sum(status=='done' and page_id not in failures for page_id,status in statuses.items())
        failed=sum(status=='failed' or page_id in failures for page_id,status in statuses.items())
        self.page_counts[row['file_id']]=(done,failed)
        self._publish_page_row(row)
    def _publish_page_row(self,row):
        statuses=self.page_states[row['file_id']]
        done,failed=self.page_counts[row['file_id']]
        old_total,old_done=self._published.get(row['file_id'],(0,0))
        self._total+=len(statuses)-old_total
        self._completed+=done-old_done
        self._published[row['file_id']]=(len(statuses),done)
        self.context.file_update(row['id'],total=len(statuses),completed=done,failed=failed,unit='page',
            ocr_total=len(statuses),ocr_completed=done,ocr_failed=failed,ocr_missing=len(statuses)-done)
        self._sync_page_totals()
    def _sync_page_totals(self):
        state=self.context.snapshot()
        if state.phase in {'embedding','embed','index'} or self._has_chunks or not self._published:return False
        total,completed=self._total,self._completed
        if (state.total,state.completed)!=(total,completed):
            self.context.update(total=total,completed=completed)
        return True
    def refresh(self):
        files=self.context.snapshot().files
        self._has_chunks=any(row.get('unit')=='chunk' for row in files)
        with closing(connect(self.root/LIB_DB_NAME)) as conn:
            for row in files:
                if not row.get('file_id') or row.get('unit')=='chunk':continue
                self._refresh_page_row(conn,row)
    def before_page(self,fid):
        row=self.row(fid=fid)
        if not row or not self.checkpoint(row['id']):return False
        if self.waiting_resource:
            self.context.file_update(row['id'],state='pending',phase='resource_wait',message='等待同一原件的其他任务，自动并发名额已让出。');return True
        phase='embed' if row.get('unit')=='chunk' or row.get('phase')=='embed' or self.context.snapshot().kind=='embed' else 'ocr'
        if row.get('state')!='running' or row.get('phase')!=phase:
            self.context.file_update(row['id'],state='running',phase=phase)
        return True
    def parser_event(self,original,phase,message):
        """Expose an asynchronous request stage before its first page returns."""
        row=self._original_row(original)
        if row and row.get('state') not in {'cancelled','skipped'}:
            self.context.file_update(row['id'],state=row['state'] if row.get('state') in {'paused','pausing'} else 'running',phase=phase,message=message)
            self.context.update(phase=phase,message=message)
    def network_event(self,original,phase,message):
        """Show a bounded retry without hiding a requested pause or cancel."""
        if original is not None:return self.parser_event(original,phase,message)
        state=self.context.snapshot()
        if state.state in {'cancelled','cancelling','failed','done'}:return
        for row in state.files:
            if row.get('unit')=='chunk' and row.get('state')=='running':
                self.context.file_update(row['id'],phase=phase,message=message)
        self.context.update(phase=phase,message=message)
    def _original_row(self,original):
        if original is None:return None
        try:path=str(Path(original).relative_to(self.root)).replace('\\','/')
        except ValueError:return None
        fid=self.original_ids.get(path)
        if fid is None:
            with closing(connect(self.root/LIB_DB_NAME)) as conn:record=conn.execute('SELECT id FROM files WHERE REPLACE(file_path,?,?)=?',('\\','/',path)).fetchone()
            if record:self.original_ids[path]=fid=record[0]
        return self.row(fid=fid) if fid is not None else None
    def upload_gate(self,original):
        row=self._original_row(original)
        return bool(row and self.context.checkpoint(row['id']))
    def upload_active(self,original):
        signal=self.context.manager._signals[self.context.id]
        if signal.cancelled.is_set():return False
        row=self._original_row(original)
        return bool(row and not self.context.stopped_file(row['id']))
    def attach_engines(self,engines):
        gate=lambda original:self.upload_gate(original)
        gate.cancel_only=lambda original:self.upload_active(original)
        for engine in {id(e):e for e in engines}.values():
            if hasattr(engine,'set_control'):engine.set_control(gate)
    def ocr_hold(self):
        manager=getattr(self.context,'manager',None)
        if manager:
            return getattr(manager._signals.get(self.context.id),'ocr_hold',None)
    def hold_ocr(self,reason):
        manager=getattr(self.context,'manager',None)
        if manager:
            manager.hold_ocr_group(self.context.id,reason)
    def ocr_feedback(self,success):
        manager=getattr(self.context,'manager',None)
        return manager.ocr_feedback(self.context.id,success) if manager else 0
    def pause_requested(self,fid):
        row=self.row(fid=fid);signal=self.context.manager._signals[self.context.id]
        return signal.paused or bool(row and row['id'] in signal.paused_files)
    def file_stopped(self,fid):
        row=self.row(fid=fid)
        return bool(row and self.context.stopped_file(row['id']))
    def file_page_done(self,fid,failed,page_id=None):
        row=self.row(fid=fid)
        if self.rerun_targets is not None and page_id is not None:self.rerun_states[page_id]='failed' if failed else 'done'
        if row:
            with closing(connect(self.root/LIB_DB_NAME)) as conn:
                if page_id is None or fid not in self.page_states:self._refresh_page_row(conn,row)
                if page_id in self.page_states.get(fid,{}):
                    current=conn.execute('SELECT ocr_status FROM pages WHERE id=? AND source_file_id=?',(page_id,fid)).fetchone()
                    if current is None:self._refresh_page_row(conn,row)
                    else:
                        self._transition(row,fid,page_id,self.rerun_states.get(page_id,current[0]),failed)
        self.persist()
    def committed_page(self,conn,fid,page_id,failed):
        """Called after commit, from the document runner holding the page identity."""
        row=self.row(fid=fid)
        if row is None:return
        if self.rerun_targets is not None:self.rerun_states[page_id]='failed' if failed else 'done'
        if fid not in self.page_states:self._refresh_page_row(conn,row)
        if page_id in self.page_states[fid]:
            self._transition(row,fid,page_id,'failed' if failed else 'done',failed)
        self.persist()
    def _transition(self,row,fid,page_id,status,failed):
        failures=self.attempt_failures.setdefault(fid,set())
        before='failed' if page_id in failures else self.page_states[fid][page_id]
        after='failed' if failed else status
        self.page_states[fid][page_id]=status
        if failed:failures.add(page_id)
        else:failures.discard(page_id)
        if before!=after:
            done,errors=self.page_counts[fid]
            self.page_counts[fid]=(done+(after=='done')-(before=='done'),
                                   errors+(after=='failed')-(before=='failed'))
            self._publish_page_row(row)
    def file_ocr_finished(self,fid):
        """Finish this source's OCR stage before another source starts."""
        row=self.row(fid=fid)
        if not row:return
        with closing(connect(self.root/LIB_DB_NAME)) as conn:self._refresh_page_row(conn,row)
        row=self.row(fid=fid)
        partial=bool(row.get('ocr_missing') or row.get('ocr_failed'))
        message=row.get('message','') if partial else 'OCR 正文已保存。'
        self.context.file_update(row['id'],state='partial' if partial else 'done',phase='ocr_complete',message=message)
        self.persist()
    def file_page_error(self,fid,error):
        from .recoverable_tasks import _safe_error
        row=self.row(fid=fid)
        if row:self.context.file_update(row['id'],ocr_error=_safe_error(str(error)),message=_safe_error(str(error)) or 'OCR 页面处理失败。')
    def finish(self,*,register_only=False,cancelled=False):
        self.refresh()
        for row in self.context.snapshot().files:
            if row['state'] in {'cancelled','skipped'}:continue
            incomplete=not register_only and row.get('completed',0)<row.get('total',0)
            state='cancelled' if cancelled else 'partial' if row.get('failed') or incomplete or row.get('state')=='partial' or not register_only and row.get('ocr_missing',0)>0 else 'done' if row.get('file_id') else 'failed'
            message='原件已入库，OCR 留待后续处理' if register_only else row.get('message','') if state=='partial' or row.get('unit')=='chunk' else ''
            if row.get('unit')=='chunk' and row.get('ocr_missing',0)>0:
                message=f"OCR 尚有 {row['ocr_missing']} 页未完成"+(f"：{row['ocr_error']}" if row.get('ocr_error') else '。')+' '+message
            self.context.file_update(row['id'],state=state,phase='stored' if register_only else 'finished',message=message)
        self.persist(force=True)
    def persist(self,force=False):
        state=self.context.snapshot()
        if not state.job_id or not force and time.monotonic()-self.last_save<1:return
        from src.jobs import update_job_params
        update_job_params(self.root,state.job_id,lambda params:params.update(file_progress=state.files))
        self.last_save=time.monotonic()
