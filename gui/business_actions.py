"""Existing-document OCR and embedding share the same frozen business pipeline."""
import uuid
import json
from contextlib import closing

from src import repo
from src.db import connect,LIB_DB_NAME
from src.library_lock import library_lock
from src.business_pipeline import (accept_job, bind_index, start_accepted_job, BusinessParser,
    configure_segmentation, embed_business, embedding_scope, process_registered_files, preview_business, validate_embedding_pages)
from src.ingest import _process_pending
from src.jobs import finish_job
from .file_progress import FileProgress
from .recoverable_tasks import embedding_note,import_note


def _embedding_range(value):
    from src.model_access.business import validate_ingestion_config
    return validate_ingestion_config({'parser': {'page_range': value}})['parser']['page_range']


def preview_embedding(service, generation, ids, options, *, cancel=None):
    """One local, bounded part of the optional supplement estimate. No job or remote client."""
    from .catalogue_actions import checked_ids, processing_sources
    from .desktop_service import readonly, ReaderCancelled
    from src.model_access.business import resolve_ingestion_config, load_library_defaults
    from .reader_service import _changes
    root = service._library(generation)
    ids = checked_ids(ids)
    if len(ids) > 128 or not isinstance(options, dict) or set(options) - {
            'ingestion', 'service_revisions', 'embedding_page_range', 'segment_model_id', 'allow_segmentation'}:
        raise ValueError('向量试算每批最多 128 篇，须提供有效业务设置。')
    snapshot = resolve_ingestion_config(options.get('ingestion'), needs_parser=False, needs_embedding=True,
                                        expected_revisions=options.get('service_revisions'))
    if not snapshot['config']['embedding']['enabled']:
        raise ValueError('请启用向量化并选择模型服务。')
    configure_segmentation(snapshot, options.get('segment_model_id'), options.get('allow_segmentation', False),
                           preview=True, expected_revisions=options.get('service_revisions'))
    snapshot['source_page_range'] = _embedding_range(options.get('embedding_page_range', embedding_scope(snapshot)))
    epoch = _changes(service, root)['token']
    groups, errors = processing_sources(root, generation, ids)
    files = [row['file_id'] for did in ids if did not in errors for row in groups.get(did, ())]
    with readonly(root, cancel=cancel) as conn:
        conn.execute('BEGIN')
        saved = load_library_defaults(conn)['index_space_id']
        preview = preview_business(conn, snapshot, file_ids=files, control=lambda: not (cancel and cancel.is_set()))
    if cancel and cancel.is_set():
        raise ReaderCancelled('向量试算已取消。')
    if root != service._library(generation) or _changes(service, root)['token'] != epoch:
        raise ValueError('资料库在试算时发生变化，请重新试算。')
    structured = snapshot['config']['embedding']['text_chunking']['mode'] == 'structured'
    return preview | {'generation': generation, 'epoch': epoch,
                      'switches_index': bool(not structured and saved and saved != preview['model']),
                      'requires_selection': structured and saved != preview['model'],
                      'excluded_documents': sum(did in errors or not groups.get(did) for did in ids)}


def run_accepted(service,root,job_id,params,context,cancel):
    """Execute exactly one accepted document, after loading its frozen record."""
    records=params['file_progress'];snapshot=params['model_business'];kind=params['operation_kind']
    progress=FileProgress(context,root);engine=None
    progress.rerun_targets=params.get('ocr_targets')
    progress.missing_targets=params.get('missing_targets')
    start_accepted_job(root,job_id)
    with closing(connect(root/LIB_DB_NAME)) as conn:
        for expected in records:
            actual=conn.execute('SELECT document_id,content_hash FROM files WHERE id=?',(expected['file_id'],)).fetchone()
            if actual is None or actual[0]!=expected['document_id'] or actual[1]!=expected['digest']:
                finish_job(root,job_id,'failed',note='原件身份已改变，未发起模型调用。')
                raise ValueError('原件身份已改变，请刷新后重新提交。')
    try:
        if kind in {'reocr','ingest'}:
            engine=BusinessParser(root,snapshot,job_id=job_id,allowed_hashes=params['source_hashes'],progress=progress)
            progress.attach_engines([engine])
            result=process_registered_files(root,engine,file_ids=[record['file_id'] for record in records],
                progress=progress,should_cancel=cancel.cancelled.is_set,job_id=job_id,targets=params.get('ocr_targets'),
                missing_targets=params.get('missing_targets'))
            engine.close();engine=None
        if kind=='embed' or (kind=='ingest' and snapshot['config']['embedding']['enabled']
                             and not result.get('cancelled') and not cancel.is_set()):
            context.update(phase='embedding',message='按业务参数补齐缺失文本块向量…',completed=0,total=0)
            embedded=embed_business(root,snapshot,job_id=job_id,file_ids=[record['file_id'] for record in records],
                progress=progress,should_cancel=cancel.cancelled.is_set)
            if kind=='embed':result={'processed':embedded['embedded']}
            result.update(embedding=embedded,failed_stages=result.get('failed_stages',0)+embedded.get('failed_stages',0),cancelled=embedded.get('cancelled',False))
        if cancel.cancelled.is_set():result['cancelled']=True
        state='cancelled' if result.get('cancelled') else 'partial' if result.get('failed_pages') or result.get('failed_stages') else 'done'
        progress.finish(cancelled=result.get('cancelled',False))
        note=embedding_note(result['embedding']) if kind=='embed' else import_note(result) if kind=='ingest' else result.get('ocr_deferred')
        finish_job(root,job_id,state,note=note)
        # Coalesce whole-library counts while other documents are waiting.
        if context.snapshot().pending_count:
            return result | {'job_id': job_id}
        return result|{'job_id':job_id,'library':service.task_library_snapshot()}
    except BaseException as exc:
        cancel.set();finish_job(root,job_id,'failed',note=str(exc)[:500]);raise
    finally:
        if engine:engine.close()


def submit_process(service,generation,ids,kind,options,submission_id,*,context=None):
    """Freeze a selection in bounded reads, with one receipt for the full list."""
    from .catalogue_actions import checked_ids, processing_sources
    from .admission import MAX_DOCUMENTS, admission_lock, persist, windows
    from .document_imports import existing_submission, _request_digest
    from .ocr_planning import freeze_targets, policy_for, validate_scope
    from .ocr_preview import checked_preview
    from src.model_access.contracts import ProcessingCancelled

    if kind not in {'ocr','embed'} or not isinstance(options, dict):
        raise ValueError('补处理设置无效。')
    with service._submission_lock, admission_lock(service,context):
        request_digest = _request_digest({'ids': ids, 'kind': kind, 'processing': options})
        existing = existing_submission(service, generation, submission_id, request_digest)
        if existing is not None:
            return existing
        root = service._library(generation)
        ids = checked_ids(ids, maximum=MAX_DOCUMENTS if kind == 'ocr' else 4096)
        options = dict(options)
        if kind != 'ocr' and 'ocr_reprocess' in options:
            raise ValueError('重识别范围无效。')
        scope, include = policy_for(options)
        preview_id=options.pop('ocr_preview_id',None) if kind=='ocr' else None
        vector_range = _embedding_range(options.pop('embedding_page_range',None)) if kind == 'embed' else None
        if kind == 'embed':
            segment_id = options.pop('segment_model_id', None)
            segment_consent = options.pop('allow_segmentation', False)
        snapshot = service._processing('profile',options,roles=['vision' if kind=='ocr' else 'embedding'])
        if not snapshot['config']['parser' if kind=='ocr' else 'embedding']['enabled']:
            raise ValueError('请启用对应处理并选择模型服务。')
        if kind == 'embed':
            configure_segmentation(snapshot, segment_id, segment_consent,
                                   expected_revisions=options.get('service_revisions'))
            vector_range = vector_range or embedding_scope(snapshot)
            snapshot['source_page_range'] = vector_range
        else:
            validate_scope(snapshot,scope)
            if scope != 'pending_only':
                snapshot['rerun_key'] = submission_id

        trial=checked_preview(service,root,preview_id,ids,snapshot,scope,include)
        entries, rejected, accepted, skipped = [], [], [], []
        operation = 'reocr' if kind == 'ocr' else 'embed'
        with closing(connect(root / LIB_DB_NAME)) as conn:
            for group in windows(ids):
                if context and not context.checkpoint():
                    raise ProcessingCancelled('已停止核对，未提交。')
                sources, errors = processing_sources(root,generation,group)
                # Release each read snapshot before starting the next one.
                with conn:
                    conn.execute('BEGIN')
                    for did in group:
                        try:
                            if did in errors:
                                raise ValueError(errors[did])
                            rows = sources.get(did, ())
                            if not rows:
                                raise ValueError('文献没有可处理的原件。')
                            targets = {}
                            if kind == 'ocr':
                                rows, targets = freeze_targets(conn, rows, snapshot, scope, include)
                                if not rows:
                                    skipped.append(str(did))
                                    continue
                            elif vector_range:
                                validate_embedding_pages(conn,[row['file_id'] for row in rows],vector_range)
                            records = [dict(id=uuid.uuid4().hex, name=row['name'], title=row['title'],
                                            digest=row['digest'], bytes=row['bytes'], bytes_done=row['bytes'],
                                            file_id=row['file_id'], document_id=did, completed=0, total=0,
                                            state='pending', phase='queued') for row in rows]
                        except (ValueError,OSError) as exc:
                            rejected.append({'id':str(did),'reason':str(exc)})
                            continue
                        task_id = uuid.uuid4().hex
                        if trial and did not in trial['by_doc']:
                            raise ValueError('未受理，待处理范围与试算不一致，请重新核对。')
                        if trial:
                            targets['ocr_estimate']=trial['by_doc'][did]
                        entries.append(dict(source='electron',scope='selected',operation_kind=operation,
                                            task_id=task_id,logical_task_id=task_id,submission_id=submission_id,
                                            doc_ids=[did],titles=[records[0]['title']],
                                            source_hashes=[row['digest'] for row in records],
                                            file_progress=records,model_business=snapshot,
                                            task_progress={'intent':'run'},**targets))
                        accepted.append(str(did))
                if context:
                    context.update(phase='admission', completed=len(accepted)+len(skipped)+len(rejected),
                                   total=len(ids),message='正在按原件核对待处理页面…')
        if trial:
            checked_preview(service,root,preview_id,ids,snapshot,scope,include)
        return persist(service,generation,operation,submission_id,request_digest,entries,accepted,
                       rejected,skipped,context=context)


def process(service,generation,ids,kind,options):
    from .catalogue_actions import checked_ids,sources
    root=service._library(generation);ids=checked_ids(ids)
    if kind not in {'ocr','embed'}:raise ValueError('处理动作无效。')
    snapshot=service._processing('profile',options,roles=['vision' if kind=='ocr' else 'embedding'])
    if kind=='ocr' and not snapshot['config']['parser']['enabled']:raise ValueError('请启用文档解析并选择模型服务。')
    if kind=='embed' and not snapshot['config']['embedding']['enabled']:raise ValueError('请启用向量化并选择模型服务。')
    records=[];offset=0
    while True:
        page=sources(service,generation,ids,offset)
        for row in page['rows']:
            records.append({'id':uuid.uuid4().hex,'name':row['name'],'title':row['title'],'digest':row['digest'],
                'bytes':row['bytes'],'bytes_done':row['bytes'],'file_id':row['file_id'],'document_id':row['document_id'],
                'completed':0,'total':0,'state':'pending','phase':'queued'})
        offset+=len(page['rows'])
        if offset>=page['total']:break
    if not records:raise ValueError('目标文献没有原件。')
    from src.business_pipeline import validate_library_ranges
    validate_library_ranges(root,snapshot,[row['file_id'] for row in records])
    accepted={}
    def on_accept(task_id):
        with library_lock(root,timeout=60),closing(connect(root/LIB_DB_NAME)) as conn:
            with conn:
                accepted['job_id']=accept_job(conn,'reocr' if kind=='ocr' else 'embed',snapshot,
                    params={'source':'electron','doc_ids':ids,'source_hashes':[row['digest'] for row in records],
                            'task_id':task_id,'file_progress':records},remember=False,update_index=kind=='embed')
        return {'job_id':accepted['job_id']}
    def on_cancel_pending(_task_id):
        finish_job(root,accepted['job_id'],'cancelled',note='排队期间取消，尚未处理文献；已受理的任务快照保留。')
    def run(context,cancel):
        progress=FileProgress(context,root);failed=0;processed=0;engine=None
        job_id=accepted['job_id'];start_accepted_job(root,job_id)
        from contextlib import nullcontext
        with nullcontext():
            try:
                if kind=='ocr':
                    engine=BusinessParser(root,snapshot,job_id=job_id,allowed_hashes=[row['digest'] for row in records],progress=progress)
                    progress.attach_engines([engine])
                    result=process_registered_files(root,engine,file_ids=[record['file_id'] for record in records],
                        progress=progress,should_cancel=cancel.cancelled.is_set,job_id=job_id)
                else:
                    context.update(phase='embedding',message='按业务参数建立跨页文本块索引…',completed=0,total=0)
                    embedded=embed_business(root,snapshot,job_id=job_id,file_ids=[row['file_id'] for row in records],
                        progress=progress,should_cancel=cancel.cancelled.is_set)
                    result={'processed':embedded['embedded'],'embedding':embedded,'failed_stages':embedded.get('failed_stages',0),
                            'cancelled':embedded.get('cancelled',False)}
                state='cancelled' if result.get('cancelled') else 'partial' if result.get('failed_pages') or result.get('failed_stages') else 'done'
                progress.finish(cancelled=result.get('cancelled',False))
                finish_job(root,job_id,state,note=embedding_note(result['embedding']) if kind=='embed' else None)
                return result|{'job_id':job_id,'library':service.task_library_snapshot()}
            except BaseException as exc:
                cancel.set();finish_job(root,job_id,'failed',note=str(exc)[:500]);raise
            finally:
                if engine:engine.close()
    return service.tasks.start_operation(kind,run,generation=generation,queue=True,lane='cloud',title='OCR' if kind=='ocr' else '向量化',
        files=records,pausable=True,on_accept=on_accept,on_cancel_pending=on_cancel_pending).json()
