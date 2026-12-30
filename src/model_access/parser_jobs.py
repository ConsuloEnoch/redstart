"""Durable cloud parse attempts and physical-page-only upload fragments."""
from __future__ import annotations

from contextlib import closing,contextmanager,nullcontext
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import uuid

import pymupdf

from ..db import LIB_DB_NAME, connect
from ..library_lock import library_lock,_library_lock_owner
from ..ocr.pdf import PDF_IO_LOCK
from .contracts import ModelError


# A transport target for *new* Paddle PDF fragments. The provider's hard
# upload limit still applies, including to a single indivisible page.
PADDLE_PDF_TARGET = 8 * 1024 * 1024


def pdf_upload_plan(protocol, page_limit, source_bytes, total_pages):
    """Cheap shared estimate for preflight, existing documents and upload.

    Never use a selected range as the denominator for the whole PDF. Keep
    some headroom for uneven scans and the PDF wrapper. Enforce the target
    on the saved fragment as the estimate can miss a dense section.
    """
    if protocol != 'paddleocr-api':
        return page_limit, None
    target = PADDLE_PDF_TARGET
    if source_bytes and total_pages:
        estimate = max(1, target * 9 * total_pages // (10 * source_bytes))
        page_limit = min(page_limit, estimate)
    return page_limit, target


def digest_json(value) -> str:
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def parser_recipe(settings, capabilities, rerun_key=None):
    """Stable identity used by both the transport and read-only recovery checks."""
    recipe = digest_json({key: settings.get(key) for key in
                          ('ocr_mode', 'language', 'enable_table', 'enable_formula')})
    if capabilities.get('ocr_task'):
        recipe = digest_json({'recipe': recipe, 'ocr_task': capabilities['ocr_task']})
    rerun = rerun_key or settings.get('rerun_key')
    return digest_json({'recipe': recipe, 'rerun': rerun}) if rerun else recipe


def snapshot_recipe(snapshot):
    parser = snapshot['services']['parser']
    effective = snapshot.get('effective', {}).get('parser', snapshot['config']['parser'])
    return parser_recipe(effective, parser.get('capabilities', {}), snapshot.get('rerun_key'))


def unresolved_pages(conn, source_hash):
    """Return unresolved attempts by physical page, including other services.

    Keep the original unknown record for audit after an authorized second
    attempt. A later completed response supersedes it *only* on covered pages.
    """
    rows = conn.execute("""SELECT rowid, id, job_id, service_id, service_revision, state,
                   remote_id, source_pages_json, remote_json
            FROM parse_requests WHERE source_sha256=? AND
            (state IN ('submitting','unknown') OR
             (remote_id IS NOT NULL AND state NOT IN ('done','remote_failed')))
            ORDER BY rowid DESC""", (source_hash,)).fetchall()
    if not rows:
        return {}
    resolved = {}
    for row in conn.execute("""SELECT rowid, source_pages_json FROM parse_requests
            WHERE source_sha256=? AND state='done' AND rowid>?""", (source_hash, rows[-1][0])).fetchall():
        for page in json.loads(row[1]):
            resolved[page] = max(resolved.get(page, 0), row[0])
    result = {}
    for row in rows:
        for page in json.loads(row['source_pages_json']):
            if resolved.get(page, 0) < row[0]:
                result.setdefault(page, row)
    return result


def check_unresolved(conn, source_hash, pages, *, service_id, revision, recipe):
    """Never turn a pending request into a fresh submission via another entry point."""
    unresolved = unresolved_pages(conn, source_hash)
    for number in pages:
        row = unresolved.get(number)
        if not row:
            continue
        metadata = json.loads(row['remote_json'] or '{}')
        if (row['service_id'] == service_id and row['service_revision'] == revision
                and metadata.get('recipe') == recipe):
            continue
        job = f" #{row['job_id']}" if row['job_id'] else ''
        raise ModelError(f'物理页 {number} 有未决远端请求。请先在任务历史中继续原任务{job}，核实前不另行提交。')


def file_digest(path, *, control=None) -> str:
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for index,block in enumerate(iter(lambda:stream.read(1024*1024),b'')):
            if control is not None and index%8==0:
                control()
            digest.update(block)
    return digest.hexdigest()


def service_semantics(service:dict) -> str:
    value={key:service.get(key) for key in ('id','provider','protocol','model','base_url','workspace_id','region')}
    protocol=service.get('protocol') or {'paddleocr':'paddleocr-api','mineru':'mineru-api','qwen':'dashscope','custom':'openai-compatible'}.get(service.get('provider'),'openai-compatible')
    value['provider']={'paddleocr-api':'paddleocr','mineru-api':'mineru','dashscope':'qwen','dashscope-ocr':'qwen-ocr','openai-compatible':'custom'}.get(protocol,service.get('provider'))
    value['legacy_parameters']=(service.get('legacy') or {}).get('parameters',{})
    return digest_json(value)


def source_pages(total:int,selection=None,requested=None) -> list[int]:
    if type(total) is not int or total<1:raise ModelError('原件没有可解析页面。')
    if selection is None or selection=='':chosen=set(range(1,total+1))
    elif isinstance(selection,str):
        chosen=set()
        try:
            for part in selection.split(','):
                values=part.strip().split('-')
                if len(values)==1:start=end=int(values[0])
                elif len(values)==2:start,end=map(int,values)
                else:raise ValueError()
                if start<1 or end<start or end>total:raise ValueError()
                chosen.update(range(start,end+1))
        except ValueError:raise ModelError('解析页范围须使用有效物理页号，例如 1-3,7；不得越界。') from None
    elif isinstance(selection,(list,tuple)):
        if any(type(page) is not int or not 1<=page<=total for page in selection):raise ModelError('选定物理页号无效或越界。')
        chosen=set(selection)
    else:raise ModelError('解析页范围格式无效。')
    if requested is not None:
        if any(type(page) is not int or not 1<=page<=total for page in requested):raise ModelError('请求物理页号无效或越界。')
        chosen.intersection_update(requested)
    return sorted(chosen)


def _runs(pages):
    run=[]
    for page in pages:
        if run and page!=run[-1]+1:
            yield run;run=[]
        run.append(page)
    if run:yield run


def page_groups(pages, maximum):
    for run in _runs(pages):
        for start in range(0, len(run), maximum):
            yield run[start:start+maximum]


def matching_requests(cursor, source_hash, service_id, revision, recipe, pages, *, completed_only=False):
    """Filter by recipe and physical overlap before returning potentially large JSON bodies.

    The uncorrelated IN subquery materializes the selection once. Do not
    cross-join thousands of pages with each row in the request history.
    """
    if not pages:
        return
    completed = "AND state='done'" if completed_only else ''
    cursor.execute(f"""SELECT * FROM parse_requests
        WHERE source_sha256=? AND service_id=? AND service_revision=? {completed}
          AND json_extract(remote_json,'$.recipe')=?
          AND EXISTS (SELECT 1 FROM json_each(source_pages_json)
                      WHERE value IN (SELECT value FROM json_each(?)))
        ORDER BY updated_at,id""",
        (source_hash,service_id,revision,recipe,json.dumps(sorted(pages))))
    for row in iter(cursor.fetchone, None):
        yield dict(row)


def iter_selected(source, folder, pages, *, max_pages=20, max_bytes=50_000_000,
                  control=None, isolate=False, split=None, target_bytes=None):
    """Write just the next fragment. Never yield or await HTTP under PDF_IO_LOCK."""
    from ..ocr.pdf import _document
    source = Path(source)
    folder = Path(folder)
    if type(max_pages) is not int or max_pages < 1 or type(max_bytes) is not int or max_bytes < 1:
        raise ModelError('解析分片限制无效。')
    if target_bytes is not None and (type(target_bytes) is not int or target_bytes < 1):
        raise ModelError('解析分片目标大小无效。')
    selected = sorted(set(pages))
    if not selected:
        return
    if source.suffix.lower() != '.pdf':
        if selected != [1]:
            raise ModelError('图片原件仅有物理页 1。')
        size = source.stat().st_size
        if size > max_bytes:
            raise ModelError('单页原件超过服务上传字节上限。')
        with PDF_IO_LOCK:
            pix = pymupdf.Pixmap(str(source))
            sizes = [[pix.width,pix.height]]
            del pix
        yield dict(path=str(source),source_pages=[1],page_sizes=sizes,bytes=size)
        return
    folder.mkdir(parents=True,exist_ok=True)
    with _document(source) as document:
        with PDF_IO_LOCK:
            total=document.page_count
            if any(type(page) is not int or not 1 <= page <= total for page in selected):
                raise ModelError('请求物理页号无效或越界。')

        def save(group):
            if control is not None:
                control()
            target = folder / (uuid.uuid4().hex+'.pdf')
            issue = None
            try:
                with PDF_IO_LOCK, pymupdf.open() as fragment:
                    # Keep shared image/font resources in one contiguous graft.
                    fragment.insert_pdf(document,from_page=group[0]-1,to_page=group[-1]-1)
                    sizes = [[p.rect.width,p.rect.height] for p in fragment]
                    fragment.save(str(target),garbage=4,deflate=True,no_new_id=True)
                size = target.stat().st_size
                if size > max_bytes:
                    issue = '单页 PDF 超过服务上传字节上限，无法继续拆分。'
                elif target_bytes and size > target_bytes and len(group) > 1:
                    issue = '多页分片超过上传目标，继续拆分。'
            except (RuntimeError, ValueError) as exc:
                target.unlink(missing_ok=True)
                if not isolate:
                    raise
                issue = f'无法读取单页 PDF（{type(exc).__name__}），请核对原件。'
            except BaseException:
                target.unlink(missing_ok=True)
                raise
            if issue is None:
                yield dict(path=str(target),source_pages=group,page_sizes=sizes,bytes=size)
                return
            target.unlink(missing_ok=True)
            if len(group) == 1:
                if not isolate:
                    raise ModelError(issue)
                yield dict(source_pages=group, error=issue)
                return
            if split is not None:
                split()
            middle = len(group)//2
            yield from save(group[:middle])
            yield from save(group[middle:])

        for group in page_groups(selected,max_pages):
            yield from save(group)


def split_selected(source,folder,pages,*,max_pages=20,max_bytes=50_000_000,control=None):
    """Compatibility API for callers that explicitly own the full set of files."""
    parts = []
    try:
        for part in iter_selected(source,folder,pages,max_pages=max_pages,max_bytes=max_bytes,control=control):
            parts.append(part)
        return parts
    except BaseException:
        if Path(source).suffix.lower() == '.pdf':
            for part in parts:
                Path(part['path']).unlink(missing_ok=True)
        raise


class ParseRequestStore:
    """Private rows never expose service credentials or signed URLs to the UI."""
    def __init__(self,library,job_id=None):
        self.root=Path(library);self.database=self.root/LIB_DB_NAME
        self.job_id = job_id
        self._starts = {}
        self._owner=_library_lock_owner(self.root)
        if not self.database.is_file():raise ModelError('解析请求需要已初始化的资料库。')
        with self._cursor() as cursor:
            if not cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='parse_requests'").fetchone():raise ModelError('资料库需要升级后才能持久化云端解析任务。')
            if not cursor.execute("SELECT 1 FROM sqlite_master WHERE name='job_history'").fetchone():
                self.job_id = None

    @contextmanager
    def _cursor(self,*,write=False):
        # A SQLite transaction context only commits/rolls back. Close its cursor
        # and connection explicitly, including returns and exceptional exits.
        # BusinessParser may be constructed before ingest acquires its legacy
        # coarse lock. Main-thread reads on prepare/resume refresh ownership
        # before futures are submitted, including an already-known remote ID.
        owner=_library_lock_owner(self.root)
        if owner is not None:self._owner=owner
        gate=library_lock(self.root,_owner=self._owner) if write else nullcontext()
        with gate,closing(connect(self.database)) as conn,conn,closing(conn.cursor()) as cursor:
            if write:cursor.execute('BEGIN IMMEDIATE')
            yield cursor

    def iter_rows(self,source_hash,service_id,revision):
        with self._cursor() as cursor:
            cursor.execute('SELECT * FROM parse_requests WHERE source_sha256=? AND service_id=? AND service_revision=? ORDER BY updated_at,id',(source_hash,service_id,revision))
            for row in iter(cursor.fetchone,None):
                yield dict(row)

    def rows(self,source_hash,service_id,revision):
        return list(self.iter_rows(source_hash,service_id,revision))

    def selected_rows(self,source_hash,service_id,revision,recipe,pages):
        with self._cursor() as cursor:
            yield from matching_requests(cursor,source_hash,service_id,revision,recipe,pages)

    def check_pending(self,source_hash,pages,service_id,revision,recipe):
        with self._cursor() as cursor:
            check_unresolved(cursor,source_hash,pages,service_id=service_id,revision=revision,recipe=recipe)

    def get(self,id):
        with self._cursor() as cursor:row=cursor.execute('SELECT * FROM parse_requests WHERE id=?',(id,)).fetchone()
        return dict(row) if row else None

    def authorize_recovery(self,policy,job_id,source_hash,pages,total_pages):
        """Bind explicit recovery to immutable accepted job/source/page scope."""
        if not isinstance(policy,dict) or type(job_id) is not int or job_id<1:raise ModelError('重新提交必须绑定已受理的历史任务。')
        if set(policy)-{'resubmit_unknown','attempt_id','parent_job_id','new_destination'}:raise ModelError('任务恢复策略含无效字段。')
        attempt=policy.get('attempt_id');parent=policy.get('parent_job_id')
        if not isinstance(attempt,str) or len(attempt)!=32 or any(char not in '0123456789abcdef' for char in attempt):raise ModelError('任务恢复尝试标识无效。')
        if type(parent) is not int or parent<1 or parent==job_id or type(policy.get('resubmit_unknown')) is not bool:raise ModelError('任务恢复策略无效。')
        if 'new_destination' in policy and type(policy['new_destination']) is not bool:raise ModelError('任务恢复目的地策略无效。')
        with self._cursor() as cursor:
            current=cursor.execute('SELECT params FROM jobs WHERE id=?',(job_id,)).fetchone()
            original=cursor.execute('SELECT params FROM jobs WHERE id=?',(parent,)).fetchone()
            if current is None or original is None:raise ModelError('任务恢复所需的作业记录不存在。')
            try:accepted=json.loads(current['params'] or '{}');old=json.loads(original['params'] or '{}')
            except (TypeError,ValueError):raise ModelError('任务恢复快照无效。') from None
            if accepted.get('resume_of')!=parent or (accepted.get('model_business') or {}).get('recovery_policy')!=policy:raise ModelError('任务恢复策略未绑定当前已受理作业。')
            old_hashes=old.get('source_hashes')
            if not isinstance(old_hashes,list) or not old_hashes:
                old_hashes=[row[0] for row in cursor.execute('SELECT content_hash FROM job_items WHERE job_id=? AND content_hash IS NOT NULL',(parent,)).fetchall()]
            current_hashes=accepted.get('source_hashes')
            if not old_hashes or source_hash not in old_hashes or not isinstance(current_hashes,list) or source_hash not in current_hashes:raise ModelError('恢复原件不在历史任务的明确范围内，不会扩大到全库。')
            original_config=((old.get('model_business') or {}).get('config') or {}).get('parser')
            if not isinstance(original_config,dict):raise ModelError('历史任务缺少原始页面范围。')
            allowed=source_pages(total_pages,original_config.get('page_range'))
            if not set(pages).issubset(allowed):raise ModelError('恢复页面超出历史任务原始范围，不会扩大重发。')

    def ensure(self,*,source,source_hash,service,revision,pages,recipe,job_id=None,part=None,rejected_ids=(),
               resubmission=None,recovery_policy=None,total_pages=None):
        key=digest_json({'source':source_hash,'service':revision,'recipe':recipe,'pages':pages})
        id=uuid.uuid4().hex
        remote={'recipe':recipe,'source_map':pages}
        if part:remote['page_sizes']=part.get('page_sizes',[])
        if resubmission is not None:
            self.authorize_recovery(recovery_policy,job_id,source_hash,pages,total_pages)
            if recovery_policy.get('resubmit_unknown') is not True:raise ModelError('创建结果未知的片段需要明确选择重新提交。')
            key=digest_json({'base':key,'resubmission_of':resubmission,'attempt_id':recovery_policy['attempt_id']})
            remote.update(resubmission_of=resubmission,recovery_attempt_id=recovery_policy['attempt_id'],recovery_parent_job_id=recovery_policy['parent_job_id'])
        with self._cursor(write=True) as cursor:
            if resubmission is not None:
                old=cursor.execute('SELECT * FROM parse_requests WHERE id=?',(resubmission,)).fetchone()
                if old is None or old['state'] not in {'unknown','submitting'} or old['remote_id']:raise ModelError('原片段已具备可恢复状态，不能作为未知创建重新提交。')
                if old['source_sha256']!=source_hash or old['service_id']!=service['id'] or old['service_revision']!=revision or not set(pages).issubset(json.loads(old['source_pages_json'])):raise ModelError('重新提交片段不匹配原任务与页面范围。')
            # A completed transport with rejected page content is an audit
            # record, not a reusable successful inference. Preserve that row
            # and deterministically create the next explicit retry attempt.
            rejected=set(rejected_ids)
            while True:
                old=cursor.execute('SELECT id FROM parse_requests WHERE request_key=?',(key,)).fetchone()
                if old is None or old['id'] not in rejected:break
                key=digest_json({'previous_key':key,'rejected_request':old['id']})
            source_file=cursor.execute('SELECT id FROM files WHERE content_hash=? LIMIT 1',(source_hash,)).fetchone()
            cursor.execute('INSERT OR IGNORE INTO parse_requests(id,job_id,file_id,request_key,source_sha256,service_id,service_revision,source_pages_json,state,remote_json) VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (id,job_id,source_file[0] if source_file else None,key,source_hash,service['id'],revision,json.dumps(pages),'new',json.dumps(remote)))
            row=cursor.execute('SELECT * FROM parse_requests WHERE request_key=?',(key,)).fetchone()
        return dict(row)

    def update(self,id,*,state=None,remote_id=None,remote=None,results=None,error=None,read_back=True):
        # Encode a large response before taking the shared library writer.
        encoded=json.dumps(results,ensure_ascii=False) if results is not None else None
        with self._cursor(write=True) as cursor:
            row=cursor.execute('SELECT state,remote_id,remote_json,service_id,source_pages_json FROM parse_requests WHERE id=?',(id,)).fetchone()
            if row is None:raise ModelError('解析请求记录已不存在。')
            values=dict(row);metadata=json.loads(values.get('remote_json') or '{}')
            if remote is not None:metadata.update(remote)
            cursor.execute("UPDATE parse_requests SET state=?,remote_id=?,remote_json=?,result_json=coalesce(?,result_json),error=?,updated_at=datetime('now') WHERE id=?",
                         (state or values['state'],remote_id if remote_id is not None else values['remote_id'],json.dumps(metadata,ensure_ascii=False),encoded,error,id))
            if self.job_id is not None and id in self._starts and state in {
                'done', 'failed', 'remote_failed', 'unknown', 'submitted', 'recoverable', 'uploaded'
            }:
                from ..ocr_usage import record
                record(cursor, self.job_id, state, row['service_id'], request_id=id,
                       pages=len(json.loads(row['source_pages_json'])),
                       elapsed_ms=round((time.monotonic() - self._starts[id]) * 1000))
                if state in ('done', 'failed', 'remote_failed'):
                    self._starts.pop(id, None)
        if read_back:
            return self.get(id)

    def begin_submission(self,id,*,file_bytes=None):
        """Claim the one creation attempt before any billable remote POST."""
        with self._cursor(write=True) as cursor:
            changed=cursor.execute("UPDATE parse_requests SET state='submitting',error=NULL,updated_at=datetime('now') WHERE id=? AND remote_id IS NULL AND state IN ('new','failed')",(id,)).rowcount
            if changed and self.job_id is not None:
                from ..ocr_usage import record
                row = cursor.execute("SELECT service_id,source_pages_json FROM parse_requests WHERE id=?", (id,)).fetchone()
                record(cursor, self.job_id, "submit", row[0], request_id=id, pages=len(json.loads(row[1])),
                       file_bytes=file_bytes)
                self._starts[id] = time.monotonic()
        return bool(changed)

    def record_reuse(self, service_id, cached, fragments, resumed):
        if self.job_id is None or not (cached or resumed):
            return
        from ..ocr_usage import record
        with self._cursor(write=True) as cursor:
            if cached:
                record(cursor, self.job_id, "reuse", service_id, pages=cached, fragments=fragments)
            if resumed:
                record(cursor, self.job_id, "resume", service_id, pages=0, fragments=resumed)

    def reset_remote_failed(self,id):
        """Explicit new-run retry of a confirmed terminal remote failure."""
        with self._cursor(write=True) as cursor:
            row=cursor.execute('SELECT * FROM parse_requests WHERE id=?',(id,)).fetchone()
            if row is None or row['state']!='remote_failed':return False
            metadata=json.loads(row['remote_json'] or '{}')
            metadata.setdefault('previous_attempts',[]).append({'remote_id':row['remote_id'],'state':'remote_failed','updated_at':row['updated_at']})
            for field in ('upload_url','uploaded','file_name'):metadata.pop(field,None)
            cursor.execute("UPDATE parse_requests SET state='new',remote_id=NULL,result_json=NULL,error=NULL,remote_json=?,updated_at=datetime('now') WHERE id=? AND state='remote_failed'",(json.dumps(metadata,ensure_ascii=False),id))
        return True
