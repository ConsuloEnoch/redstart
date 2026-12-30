"""Application orchestration for saved model services and business requests."""
from __future__ import annotations

from collections import Counter
import copy
import hashlib
import json
from contextlib import closing,ExitStack,nullcontext
from pathlib import Path

from .db import LIB_DB_NAME, connect
from .model_access.contracts import Capabilities, ModelError
from .chunk_index import ChunkEmbedder, page_range, space_id


def is_snapshot(value):
    return isinstance(value,dict) and isinstance(value.get('config'),dict) and isinstance(value.get('services'),dict)


def configure_segmentation(snapshot, model_id, consent, *, preview=False, expected_revisions=None):
    """Attach an optional service only to this task, never to import defaults."""
    from .model_access.services import get_service, service_capabilities, require_endpoint_compatibility
    if model_id is None and consent is False:
        return
    if not isinstance(model_id, str) or not model_id.strip():
        raise ModelError('请选择辅助分段服务。')
    if snapshot['config']['embedding']['text_chunking']['mode'] != 'structured':
        raise ModelError('辅助分段只适用于结构化切分。')
    if consent is not True and not preview:
        raise ModelError('向分段服务发送正文需单独授权，请确认辅助分段或使用 --allow-segmentation。')
    service = get_service(model_id)
    if (service.get('type') != 'llm' or not service.get('enabled') or service.get('archived')
            or service.get('protocol') != 'openai-compatible' or (service.get('legacy') or {}).get('paused')):
        raise ModelError('辅助分段需要已启用的兼容文本对话服务。')
    require_endpoint_compatibility(service)
    revision = (expected_revisions or {}).get(model_id)
    if revision is not None and service['revision'] != revision:
        raise ModelError('辅助分段服务配置已改变，请重新确认发送目标。')
    service['capabilities'] = service_capabilities(service)
    snapshot['services']['segmentation'] = service
    snapshot['service_revisions'][model_id] = service['revision']
    snapshot['segment_authorized'] = not preview and consent is True


def _embedding_index_config(snapshot):
    from .model_access.business import embedding_input_budget
    settings=snapshot['config']['embedding'];service=snapshot['services']['embedding']
    config={key:copy.deepcopy(settings[key]) for key in ('model_id','dimension','text_chunking')}
    config['max_input_tokens']=embedding_input_budget(service,settings.get('max_input_tokens'))
    segmenter = snapshot['services'].get('segmentation')
    if segmenter:
        # Service bindings and credentials must not be copied to the public
        # index recipe. Distinguish segmentation algorithms by their inputs.
        identity = [segmenter.get(k) for k in ('protocol','provider','model','base_url','region','workspace_id')]
        config['text_chunking']['segmenter'] = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
    return config


def accept_job(conn, kind, snapshot, *, params=None, remember=True,update_index=False):
    """Job acceptance and last confirmed business settings share a transaction."""
    from .model_access.business import save_library_defaults
    values=dict(params or {}) | {'model_business':snapshot}
    with conn:
        job_id=conn.execute("INSERT INTO jobs(kind,status,engine,params) VALUES(?,'pending',?,?)",
            (kind,'model-services-v3',json.dumps(values,ensure_ascii=False,allow_nan=False))).lastrowid
        if remember:
            business=snapshot['config'];service=snapshot['services'].get('embedding')
            index=None;index_config=None
            if business['embedding']['enabled'] and service:
                index_config=_embedding_index_config(snapshot)
                index=space_id(service,index_config['dimension'],index_config['text_chunking'],index_config['max_input_tokens'])
            save_library_defaults(conn,business,accepted_job_id=job_id,index_space_id=index,index_config=index_config)
        elif update_index:bind_index(conn,snapshot)
    return job_id


def start_accepted_job(library,job_id):
    from .library_lock import library_lock
    with library_lock(library),closing(connect(Path(library)/LIB_DB_NAME)) as conn,conn:
        if not conn.execute("UPDATE jobs SET status='running',started_at=datetime('now','localtime') WHERE id=? AND archived_at IS NULL",(job_id,)).rowcount:
            raise ModelError('任务不存在或已归档，未执行续传。')


def bind_index(conn,snapshot):
    """A standalone embedding operation changes retrieval, not import switches."""
    from .model_access.business import load_library_defaults,save_library_defaults
    settings=snapshot['config']['embedding'];service=snapshot['services'].get('embedding')
    if not settings['enabled'] or service is None:return
    old=load_library_defaults(conn)
    if old.get('accepted_job_id') is None:
        save_library_defaults(conn,old['config'])
    config=_embedding_index_config(snapshot)
    space = space_id(service,settings['dimension'],config['text_chunking'],config['max_input_tokens'])
    if config['text_chunking']['mode'] == 'structured':
        from .vector_spaces import register_candidate
        register_candidate(conn, space, config)
        return
    conn.execute('UPDATE library_ingestion_defaults SET index_space_id=?,index_config_json=? WHERE singleton=1',
        (space,json.dumps(config,ensure_ascii=False)))


def load_job_snapshot(library,job_id):
    if type(job_id) is not int or job_id<1:raise ModelError('续传任务 ID 无效。')
    with connect(Path(library)/LIB_DB_NAME) as conn:
        row=conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
    if row is None:raise ModelError('原任务不存在。')
    if 'archived_at' in row.keys() and row['archived_at']:raise ModelError('任务已归档，请先从归档恢复。')
    try:
        params=json.loads(row['params'] or '{}');snapshot=params['model_business']
    except (ValueError,KeyError,TypeError):raise ModelError('该历史任务没有新版业务快照，不能自动转换后续传。') from None
    if not is_snapshot(snapshot):raise ModelError('原任务快照格式无效。')
    # Validate the frozen values, without replacing them with current settings.
    from .model_access.business import validate_ingestion_config
    from .model_access.services import validate_service
    validate_ingestion_config(snapshot['config'])
    for service in snapshot['services'].values():validate_service(service)
    snapshot.pop('segment_authorized', None)
    return snapshot,params|{'operation_kind':row['kind']}


def validate_source_ranges(snapshot,files):
    expression=snapshot['config']['parser'].get('page_range') if snapshot['config']['parser']['enabled'] else None
    expression=snapshot.get('source_page_range',expression)
    if expression is None:return
    for file in files:
        if file.get('status') in {'duplicate','unsupported','error'}:continue
        total=int(file.get('pages') or 1)
        try:page_range(expression,total)
        except ModelError as exc:raise ModelError(f"{file.get('name','原件')}：{exc}") from None


def physical_page_count(file):
    from .ingest import PDF_EXTS,TEXT_EXTS,DOCX_EXTS,split_text_pages,read_docx_text
    file=Path(file)
    if file.suffix.lower() in PDF_EXTS:
        from .ocr.pdf import page_count
        return page_count(file)
    if file.suffix.lower() in DOCX_EXTS:return len(split_text_pages(read_docx_text(file)))
    if file.suffix.lower() in TEXT_EXTS:return len(split_text_pages(file.read_text('utf-8',errors='replace')))
    return 1


def validate_library_ranges(library,snapshot,file_ids,extra_paths=()):
    from .ingest import SUPPORTED
    root=Path(library);descriptors=[]
    with connect(root/LIB_DB_NAME) as conn:
        for fid in file_ids:
            row=conn.execute('SELECT file_path FROM files WHERE id=?',(fid,)).fetchone()
            if row is None:raise ModelError('原件记录已变化。')
            file=root/row[0]
            if not file.resolve().is_relative_to(root.resolve()) or not file.is_file():raise ModelError('原件缺失或越界。')
            descriptors.append({'name':file.name,'pages':physical_page_count(file),'status':'new' if file.suffix.lower() in SUPPORTED else 'unsupported'})
    descriptors.extend({'name':Path(file).name,'pages':physical_page_count(file),'status':'new' if Path(file).suffix.lower() in SUPPORTED else 'unsupported'} for file in extra_paths)
    validate_source_ranges(snapshot,descriptors)


class BusinessParser:
    """Narrow scope guard over cloud parsers; registration still uses ingest."""
    retry_safe=False
    capabilities=Capabilities(parse_image=True,file_pages=True,thread_safe=True,cancellation=True,retry_safe=False)
    device='remote'
    def __init__(self,library,snapshot,*,job_id=None,allowed_hashes=None,progress=None,control=None):
        self.root=Path(library);self.snapshot=snapshot;self.allowed_hashes=set(allowed_hashes) if allowed_hashes is not None else None
        self.config=snapshot['config']['parser'];self._allowed={};self._verified={};self._control=control;self.progress=progress
        service=snapshot['services'].get('parser')
        self.skip_ocr=not self.config['enabled'] or service is None
        self.name=f"{service['provider']}:{service['model']}" if not self.skip_ocr else 'text-import'
        self.render_dpi=300;self.adapter=None
        self._registered = {}
        if not self.skip_ocr:
            from .model_access.cloud_protocols import create_parser
            effective=copy.deepcopy((snapshot.get('effective') or {}).get('parser',self.config))
            if snapshot.get('rerun_key'):effective['rerun_key']=snapshot['rerun_key']
            if snapshot.get('recovery_policy'):effective['_recovery_policy']=copy.deepcopy(snapshot['recovery_policy'])
            self.adapter=create_parser(service,effective,self.root,job_id=job_id,control=control,progress=progress,frozen_capabilities=service['capabilities'])

    def register_source(self, row, count):
        relative = Path(row['file_path']).as_posix()
        self._registered[relative] = {'id':row['id'], 'content_hash':row['content_hash'], 'count':count}
        if self.progress and hasattr(self.progress,'original_ids'):
            self.progress.original_ids[relative] = row['id']

    def _registered_source(self, relative):
        # On a per-document desktop job the unique digest key is far cheaper
        # than evaluating REPLACE(file_path,...) on every other original.
        if relative in self._registered:
            return self._registered[relative]
        where, params = "", []
        if self.allowed_hashes is not None:
            where = "content_hash IN (SELECT value FROM json_each(?)) AND "
            params.append(json.dumps(list(self.allowed_hashes)))
        with closing(connect(self.root/LIB_DB_NAME)) as conn:
            row = conn.execute("SELECT id,content_hash FROM files WHERE " + where +
                "REPLACE(file_path,?,?)=?", (*params, '\\', '/', relative)).fetchone()
            if row:self._registered[relative] = dict(row)
            return row

    def _file(self,file):
        candidate=Path(file).resolve()
        if not candidate.is_relative_to(self.root.resolve()) or not candidate.is_file():raise ModelError('任务原件缺失或越出资料库。')
        key=str(candidate)
        if key not in self._verified:
            relative=candidate.relative_to(self.root.resolve()).as_posix()
            row=self._registered_source(relative)
            if row is None:raise ModelError('原件尚未登记，不能提交云端解析。')
            digest=hashlib.sha256()
            with candidate.open('rb') as stream:
                for data in iter(lambda:stream.read(1024*1024),b''):digest.update(data)
            if digest.hexdigest()!=row['content_hash']:raise ModelError('资料库原件已改变，未向云端发送。')
            self._verified[key]=dict(row)
        return self._verified[key]

    def allows_source(self,file):
        if self.allowed_hashes is None:return True
        try:relative=Path(file).absolute().relative_to(self.root.absolute()).as_posix()
        except ValueError:return False
        row=self._registered_source(relative)
        return bool(row and row['content_hash'] in self.allowed_hashes)

    def _selected_pages(self,file,pages):
        """Bind local text extraction and cloud parsing to the same source and range."""
        key=str(Path(file).resolve())
        if key in self._allowed:return sorted(self._allowed[key].intersection(pages))
        if not self.allows_source(file):
            self._allowed[key]=set();return []
        info=self._file(file)
        if self.allowed_hashes is not None and info['content_hash'] not in self.allowed_hashes:
            self._allowed[key]=set();return []
        if info.get('count'):
            total=info['count']
        elif Path(file).suffix.lower()=='.pdf':
            from .ocr.pdf import page_count
            total=page_count(file)
        else:total=1
        expression=self.snapshot.get('source_page_range',self.config.get('page_range') if self.config['enabled'] else None)
        wanted=set(page_range(expression,total))
        selected=sorted(wanted & set(pages))
        if self.progress and hasattr(self.progress,'attach_scope'):
            self.progress.attach_scope(info['id'],selected if self.snapshot.get('rerun_key') else sorted(wanted))
        self._allowed[key]=set(selected)
        return selected

    def pdf_text_pages(self,file,pages):
        from .ocr.pdf import body_text_pages
        from .model_access.contracts import ProcessingCancelled
        if not self.skip_ocr and self.config.get('ocr_mode')=='force':return
        selected=self._selected_pages(file,pages)
        if not selected:return
        remaining=self._allowed[str(Path(file).resolve())]
        def numbers():
            for number in selected:
                if self._control and not self._control(file):raise ProcessingCancelled('读取 PDF 文字层已取消。')
                yield number
        for number,text in body_text_pages(file,numbers()):
            # A later adapter call must never widen the OCR scope to local pages.
            remaining.discard(number)
            yield number,text

    def configure_file(self,file,pages):
        if self.skip_ocr or not pages:return
        selected=self._selected_pages(file,pages)
        if selected:self.adapter.configure_file(file,selected)

    def should_process_page(self,file,page):
        if self.skip_ocr:return False
        key=str(Path(file).resolve())
        if key not in self._allowed:self.configure_file(file,[page])
        return page in self._allowed.get(key,set())

    def ocr_file_page(self,file,page):
        if not self.should_process_page(file,page):raise ModelError('该页不在本次授权范围内。')
        return self.adapter.ocr_file_page(file,page)

    def release_source(self,file):
        if hasattr(self.adapter,'release_source'):
            self.adapter.release_source(file)

    def ready_pages(self,file,pages):
        if self.skip_ocr:return
        selected=[page for page in pages if self.should_process_page(file,page)]
        if not selected:return
        if hasattr(self.adapter,'ready_pages'):
            yield from self.adapter.ready_pages(file,selected)
        else:
            yield from selected

    def ocr_image(self,file):return self.ocr_file_page(file,1)
    def set_control(self,callback):
        self._control=callback
        if self.adapter is not None:self.adapter.set_control(callback)
    def close(self):
        if self.adapter is not None:
            adapter,self.adapter=self.adapter,None
            adapter.close()


def make_embedder(snapshot, *, preview=False):
    settings=copy.deepcopy(snapshot['config']['embedding'])
    if snapshot['services'].get('segmentation'):
        settings['text_chunking'] = _embedding_index_config(snapshot)['text_chunking']
    effective=snapshot.get('effective',{}).get('embedding',{})
    if effective.get('max_input_tokens') is not None:settings['max_input_tokens']=effective['max_input_tokens']
    if preview:
        # The local planner needs only the recipe and space. Do not construct
        # a transport, load credentials or allow a query during a dry run.
        return ChunkEmbedder(snapshot['services']['embedding'],settings,raw=object())
    engine = ChunkEmbedder(snapshot['services']['embedding'],settings)
    if snapshot.get('segment_authorized') is True:
        engine.segment_service = snapshot['services'].get('segmentation')
    return engine


def embedding_scope(snapshot):
    parser = snapshot['config']['parser']
    return snapshot.get('source_page_range', parser.get('page_range') if parser['enabled'] else None)


def validate_embedding_pages(conn, file_ids, expression):
    """Check against adopted body links, including bulk marker-based pages."""
    if expression is None:
        return
    for fid in file_ids:
        physical = {number for _, number in ocr_page_locations(conn, fid)}
        if not set(page_range(expression, max(physical, default=0))) <= physical:
            raise ModelError('指定页码不在当前采用版的可核对原件范围中。')


def preview_business(conn, snapshot, *, file_ids, control=None):
    from .chunk_index import preview_embedding
    engine = make_embedder(snapshot, preview=True)
    return preview_embedding(conn, engine, file_ids=file_ids, page_selection=embedding_scope(snapshot),
                             control=control) | {'model': engine.name, 'dim': engine.dim}


def estimate_new_embedding(ready, lengths):
    """Estimate from per-page lengths only. Do not retain text or guess OCR output."""
    from .chunk_batches import batch_size
    from .ingest import PDF_EXTS
    metrics = None
    for group, state in ready:
        snapshot = state.get('profile') or {}
        service = snapshot.get('services', {}).get('embedding')
        if not service or state['route'] == 'store':
            continue
        if metrics is None:
            engine = make_embedder(snapshot, preview=True)
            recipe = engine.business['text_chunking']
            size, overlap = recipe['size'], recipe['overlap']
            batch = batch_size(engine)
            metrics = dict(model=service['model'], dimension=engine.dim, eligible_pages=0,
                           unknown_pages=0, skipped_empty=0, estimated_chunks=0, estimated_batches=0,
                           characters=0, budget_limited=size*4+16 > engine.document_budget)
        def count_run(lengths):
            if not lengths:
                return
            # Only page lengths are available before admission. Keep the
            # structured length estimate page-local. The exact paragraph
            # extraction runs when the adopted text becomes available.
            if recipe['mode'] != 'structured':
                lengths = [sum(lengths) + (len(lengths) - 1) * 2]
            step = size - overlap
            chunks = sum(1 + (max(0, length - size) + step - 1) // step for length in lengths)
            metrics['estimated_chunks'] += chunks
            metrics['estimated_batches'] += (chunks + batch - 1) // batch
            metrics['characters'] += sum(lengths) + (chunks - len(lengths)) * overlap

        parser = snapshot['config']['parser']
        for file in group['files']:
            if file.digest not in group['body_hashes']:
                continue
            known = lengths.get(file.digest, {})
            if parser['enabled'] and parser['ocr_mode'] == 'force' and file.path.suffix.lower() in PDF_EXTS:
                known = {}
            run, previous = [], 0
            for page in page_range(embedding_scope(snapshot), file.pages):
                length = known.get(page)
                if not length or page != previous + 1:
                    count_run(run)
                    run = []
                if length:
                    run.append(length)
                    metrics['eligible_pages'] += 1
                elif length is None:
                    metrics['unknown_pages'] += 1
                else:
                    metrics['skipped_empty'] += 1
                previous = page
            count_run(run)
    return metrics


def selected_file_ids(conn,hashes):
    return [row[0] for row in conn.execute(
        'SELECT id FROM files WHERE content_hash IN (SELECT value FROM json_each(?)) ORDER BY id',
        (json.dumps(list(hashes)),))]


def _page_signature(page):
    from .reader import text_hash
    return [text_hash(page['ocr_text'] or ''),page['ocr_status'],page['review_status'],page['ocr_engine'],
            page['source_file_id'],page['version_id'],page['head_revision_id']]


def _matches_target(target, page, physical):
    # Older schema-17 jobs froze text, state, review flag, engine and physical page.
    fields = _page_signature(page)
    if isinstance(target,list) and len(target)==5:
        fields=fields[:4]
    return target==[*fields,physical]


def ocr_page_locations(conn,file_id,*,metadata_only=False):
    """Use confirmed physical links where available and refuse ambiguous links."""
    from .edition_scope import adopted
    fields = """p.id,p.uuid,p.page_no,p.review_status,p.ocr_status,p.document_id,
                p.source_file_id,p.ocr_engine,p.version_id,p.head_revision_id,"""
    fields += ("CASE WHEN p.ocr_status!='done' THEN p.ocr_text END AS ocr_text"
               if metadata_only else 'p.ocr_text')
    entries=conn.execute(f"""SELECT {fields},min(l.source_page_no) AS physical_page,count(l.source_page_no) AS link_count
        FROM {adopted(conn,'pages')} p JOIN files f ON f.id=p.source_file_id
        LEFT JOIN page_source_links l ON l.page_id=p.id AND l.file_id=f.id AND l.source_hash=f.content_hash
            AND l.role='body' AND l.confirmed=1
        WHERE p.document_id=f.document_id AND p.source_file_id=? GROUP BY p.id ORDER BY p.page_no""",(file_id,)).fetchall()
    locations=[(row,row['physical_page'] or number) for number,row in enumerate(entries,1) if row['link_count']<=1]
    duplicates=Counter(physical for _,physical in locations)
    if any(row['link_count']>1 for row in entries) or any(count>1 for count in duplicates.values()):
        raise ModelError('同一原件存在冲突的物理页映射，请先核对原件。')
    return locations


def ocr_targets(conn,file_ids,scope,include_corrected,expression):
    """Freeze both the selected pages and the version the user agreed to replace."""
    result={}
    for fid in file_ids:
        rows=ocr_page_locations(conn,fid)
        for row,physical in selected_ocr_pages(conn,rows,scope,include_corrected,expression):
            result[row['uuid']]=[*_page_signature(row),physical]
    return result


def selected_ocr_pages(conn, rows, scope, include_corrected, expression):
    selected = set(page_range(expression, max((n for _, n in rows), default=0)))
    failed = failed_replacements(conn, rows) if scope == 'failed_only' else set()
    for row, physical in rows:
        if physical not in selected or row['review_status'] == 'corrected' and not include_corrected:
            continue
        if scope == 'pending_only' and row['ocr_status'] == 'done':
            continue
        if scope == 'failed_only' and row['ocr_status'] != 'failed' and row['id'] not in failed:
            continue
        yield row, physical


def failed_replacements(conn, locations):
    """Retry a failed replacement only if its previous text is still current."""
    pages = {p['id']: (p, physical) for p, physical in locations
             if p['ocr_status'] == 'done' and p['review_status'] != 'corrected'}
    if not pages:
        return set()
    attempts = conn.execute("""SELECT a.page_id,a.job_id FROM page_ocr_attempts a
        WHERE a.id IN (SELECT max(id) FROM page_ocr_attempts
                       WHERE page_id IN (SELECT value FROM json_each(?)) GROUP BY page_id)
          AND a.status='failed'""", (json.dumps(list(pages)),))
    by_job = {}
    for page, job in attempts:
        by_job.setdefault(job, []).append(page)
    result = set()
    for job, ids in by_job.items():
        row = conn.execute("SELECT params FROM jobs WHERE id=?", (job,)).fetchone()
        if not row:
            continue
        targets = json.loads(row[0] or '{}').get('ocr_targets') or {}
        for pid in ids:
            page, physical = pages[pid]
            if _matches_target(targets.get(page['uuid']),page,physical):
                result.add(pid)
    return result


def process_registered_files(library,engine,*,file_ids,progress=None,should_cancel=None,job_id=None,
                             targets=None,missing_targets=None):
    """Network parsing outside the library lock; each page commits briefly.

    Source scopes prevent concurrent OCR operations on the same original. A
    different original, including one in the same document, may progress now.
    """
    from . import repo
    from .ingest import _process_pending
    from .library_lock import library_lock,source_scope_lock,LibraryBusyError
    from .model_access.contracts import ProcessingCancelled
    root=Path(library);result={'processed':0,'failed_pages':0,'cancelled':False}
    unmatched = set(targets or missing_targets or ())
    changed = set()
    stopped = False
    try:
        for fid in sorted(set(file_ids)):
            if should_cancel and should_cancel():result['cancelled']=True;break
            def active():
                if should_cancel and should_cancel():return False
                return not progress or not hasattr(progress,'before_page') or progress.before_page(fid)
            try:
                if not active():
                    stopped = True
                    continue
                with ExitStack() as scopes:
                    try:scopes.enter_context(source_scope_lock(root,[fid],control=active,timeout=0))
                    except LibraryBusyError:
                        with progress.resource_wait() if progress and hasattr(progress,'resource_wait') else nullcontext():
                            scopes.enter_context(source_scope_lock(root,[fid],control=active))
                    conn=scopes.enter_context(closing(connect(root/LIB_DB_NAME)))
                    record=conn.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
                    if record is None:raise ModelError('任务原件已不存在；未写入解析结果。')
                    did=record['document_id']
                    if record['role']=='attachment':
                        if targets or missing_targets:
                            raise ModelError('原任务正文来源已改为附件，未向模型发送。')
                        continue
                    if targets is None:
                        pages=[];physical_pages={}
                        for page, physical in ocr_page_locations(conn,fid,metadata_only=True):
                            if missing_targets is not None and page['uuid'] not in missing_targets:
                                continue
                            if missing_targets is not None and missing_targets[page['uuid']] != [fid,physical]:
                                raise ModelError('受理后原件或物理页码已改变，请重新核对。')
                            unmatched.discard(page['uuid'])
                            if page['ocr_status']!='done' and page['review_status']!='corrected':
                                pages.append(page)
                                physical_pages[page['id']]=physical
                    else:
                        pages=[];physical_pages={}
                        for page,physical in ocr_page_locations(conn,fid):
                            if page['uuid'] not in targets:continue
                            unmatched.discard(page['uuid'])
                            if not _matches_target(targets[page['uuid']],page,physical):
                                with library_lock(root,timeout=60),conn:
                                    repo.record_page_ocr_attempt(conn,page['id'],job_id,engine.name,'failed','受理后正文或校对状态已改变，已保留当前版本。')
                                    repo.log(conn,'reocr_failed',job_id=job_id,document_id=did,file_id=fid,
                                             page_no=page['page_no'],engine=engine.name,detail='受理后正文或校对状态已改变，已保留当前版本。')
                                if progress and hasattr(progress,'file_page_done'):
                                    progress.file_page_error(fid,'受理后正文或校对状态已改变。')
                                    progress.file_page_done(fid,True,page_id=page['id'])
                                result['failed_pages']+=1
                                continue
                            pages.append(page)
                            physical_pages[page['id']]=physical
                    if pages:changed.add(did)
                    parsed=_process_pending(conn,root,did,engine,pages=pages,progress=progress,
                        should_cancel=should_cancel,job_id=job_id,cooperative_writes=True,reocr=targets is not None,
                        physical_pages=physical_pages,registered_source=record)
                    if progress and hasattr(progress,'file_ocr_finished'):progress.file_ocr_finished(fid)
                    result['processed']+=parsed.processed;result['failed_pages']+=parsed.failed_pages
                    if parsed.deferred_reason:
                        result.update(failed_stages=1,ocr_deferred=parsed.deferred_reason)
                        stopped=True
                        break
                    if parsed.cancelled:result['cancelled']=True;break
            except ProcessingCancelled:
                if should_cancel and should_cancel():result['cancelled']=True;break
    finally:
        if changed:
            with closing(connect(root/LIB_DB_NAME)) as conn:
                for did in sorted(changed):
                    with library_lock(root,timeout=60),conn:
                        repo.update_document_status(conn,did)
    if unmatched and not stopped and not result['cancelled']:
        raise ModelError('受理时指定的页面已缺失或归属改变，请核对后重试。')
    return result


def embed_business(library,snapshot,*,job_id=None,doc_ids=None,file_ids=None,progress=None,should_cancel=None,
                   stop_on_service_failure=False):
    from .chunk_index import embed_missing
    if not snapshot['config']['embedding']['enabled']:return None
    embedder=make_embedder(snapshot)
    raw=getattr(embedder,'raw_provider',None)
    if progress is not None and hasattr(raw,'http'):
        def network_event(source,phase,message):
            if hasattr(progress,'network_event'):progress.network_event(source,phase,message)
            elif hasattr(progress,'context'):progress.context.update(phase=phase,message=message)
        raw.http.on_retry=network_event
    try:return embed_missing(library,embedder,job_id=job_id,doc_ids=doc_ids,file_ids=file_ids,
        page_selection=embedding_scope(snapshot),progress=progress,should_cancel=should_cancel,
        stop_on_service_failure=stop_on_service_failure)
    finally:embedder.close()


def current_embedder(library):
    from .model_access.business import load_library_defaults
    from .model_access.services import get_service,service_capabilities
    with connect(Path(library)/LIB_DB_NAME) as conn:defaults=load_library_defaults(conn)
    config=defaults.get('index_config')
    if not config or not defaults.get('index_space_id'):raise ModelError('本库尚未选择并建立文本块向量索引。')
    service=get_service(config['model_id'])
    service['capabilities']=service_capabilities(service)
    if not service.get('enabled',True):raise ModelError('当前索引对应的向量服务已停用，请重新选择可用服务。')
    candidate=space_id(service,config['dimension'],config['text_chunking'],config.get('max_input_tokens'))
    if candidate!=defaults['index_space_id']:raise ModelError('向量服务的模型、地址或编码策略已变化，不能使用新查询向量检索旧索引。')
    return ChunkEmbedder(service,config)
