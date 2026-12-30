"""Persist a complete manifest first, then admit bounded groups to one queue."""
from contextlib import closing, nullcontext
import logging

from src.db import connect, LIB_DB_NAME
from src.library_lock import library_lock
from src.model_access.contracts import ModelError
from src.ocr_usage import record

# Bound the number of handles built in one pass. A physical document is never
# divided between groups. The wire path sends only IDs for large selections.
WINDOW = 128
MAX_DOCUMENTS = 50_000


def admission_lock(service, context):
    # An asynchronous preparation is an active task and already prevents a
    # library switch. Leave the UI control lock available during PDF reads.
    return service._guard if context is None else nullcontext()


def windows(values, size=WINDOW):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _summary(service, generation, job, params, kind):
    return dict(task_id=params['task_id'], logical_task_id=params['logical_task_id'],
                job_id=job, submission_id=params['submission_id'],
                document_id=(params.get('doc_ids') or [None])[0], title=params['titles'][0],
                kind=kind, library_generation=generation, state='pending', phase='queued',
                completed=0, total=0, sequence=0, message='已受理，等待执行',
                session_id=service.tasks._session_id, files=[],
                file_count=len(params['file_progress']), pausable=True)


def _save_defaults(conn, snapshot, job):
    from src.model_access.business import save_library_defaults
    from src.business_pipeline import _embedding_index_config
    from src.chunk_index import space_id
    index = config = None
    if snapshot['config']['embedding']['enabled'] and snapshot['services'].get('embedding'):
        config = _embedding_index_config(snapshot)
        index = space_id(snapshot['services']['embedding'], config['dimension'],
                         config['text_chunking'], config['max_input_tokens'])
    save_library_defaults(conn, snapshot['config'], accepted_job_id=job,
                          index_space_id=index, index_config=config)


def persist(service, generation, kind, submission_id, digest, entries, accepted, rejected, skipped=(), *,
            context=None):
    """Commit manifests, defaults and receipt together. No network under the lock.

    The individual pending jobs are the durable work list. Each has an ordinal
    and shared submission ID. Dispatch can stop at any window without losing
    the suffix. Only an explicit recovery may run work from a previous session.
    """
    from .document_imports import _encode, _schedule, existing_submission
    from src.business_pipeline import bind_index

    # A batch command must observe the entire set of queue handles or none.
    # The slow preflight/selection pass has already released the control lock.
    with service._guard:
        root = service._library(generation)
        count = len(entries)
        receipt = dict(submission_id=submission_id, accepted_count=count, accepted_ids=accepted,
                       accepted_id_count=len(accepted),
                       rejected_count=len(rejected), rejected=rejected,
                       skipped_count=len(skipped), skipped_ids=list(skipped), tasks=[],
                       task_count=count, task_total=count, total=count, task_offset=0,
                       window_count=(count + WINDOW - 1) // WINDOW, state='accepted')
        if context:
            context.begin_commit()
            context.update(phase='admission', message='正在保存文献清单和任务回执…')
        # Check the receipt again *under* the cross-process writer lock. Two
        # simultaneous retries must not each create a new set of pending jobs.
        with library_lock(root,timeout=60), closing(connect(root / LIB_DB_NAME)) as conn, conn:
            existing = existing_submission(service,generation,submission_id,digest)
            if existing is not None:
                return existing
            for offset, group in enumerate(windows(entries)):
                for index, params in enumerate(group):
                    ordinal = offset * WINDOW + index
                    params['submission_position'] = ordinal
                    job = conn.execute("""INSERT INTO jobs(kind,status,engine,params)
                            VALUES(?,'pending','model-services-v3',?)""",(kind,_encode(params))).lastrowid
                    # job_history defaults the lineage of an original to its own ID.
                    entries[ordinal] = (job, params)
                    if ordinal < 50:
                        receipt['tasks'].append(_summary(service,generation,job,params,kind))
                    estimate = params.get('ocr_estimate')
                    if estimate:
                        record(conn,job,'plan',params['model_business']['services']['parser']['id'],
                               pages=estimate['planned'],fragments=estimate['fragments'])
            if entries and kind == 'ingest':
                _save_defaults(conn, entries[0][1]['model_business'], entries[-1][0])
            elif entries and kind == 'embed':
                bind_index(conn,entries[0][1]['model_business'])
            conn.execute("""INSERT INTO jobs(kind,status,engine,params,finished_at)
                  VALUES('gui-submission','done',?,?,datetime('now'))""",
                         (submission_id,_encode({'receipt': receipt, 'request_digest': digest})))
        for group in windows(entries):
            try:
                _schedule(service,root,generation,group)
            except Exception:
                logging.getLogger('desktop').exception('durable document dispatch interrupted')
                break
    return receipt


def receipt_page(receipt, offset=0):
    """Bound even the all-rejected response. The desktop reconstructs the receipt."""
    if type(offset) is not int or offset < 0:
        raise ModelError('受理回执分页无效。')
    if receipt is None:
        return None
    result = dict(receipt, receipt_offset=offset, accepted_id_count=len(receipt['accepted_ids']))
    for key in ('accepted_ids', 'rejected', 'skipped_ids'):
        result[key] = receipt.get(key, [])[offset:offset+WINDOW]
    if offset:
        result['tasks'] = []
    return result


def direct_assignments(service, params):
    """The renderer may choose preflight IDs, never supply external paths."""
    from .document_imports import _plan, TOKEN
    _, plan = _plan(service, params['plan_id'],params['generation'])
    ids = params['ids']
    body = params.get('body_source')
    if (not isinstance(ids,list) or not 1 <= len(ids) <= MAX_DOCUMENTS
            or any(not isinstance(item,str) or not TOKEN.fullmatch(item) for item in ids)
            or len(set(ids)) != len(ids) or body not in (None,'ocr','text')):
        raise ModelError('直接导入清单无效。')
    titles = {unit['id']: unit['title'] for unit in plan['units']}
    if not set(ids).issubset(titles):
        raise ModelError('预检来源已改变，请重新选择。')
    return [dict(id=key,title=titles[key],**({'body_source':body} if body else {})) for key in ids]


def review_page(service, generation, plan_id, revision, offset):
    from .document_imports import _plan
    _, plan = _plan(service, plan_id,generation)
    cached = plan.get('_review_cache')
    if not cached or cached['revision'] != revision or type(offset) is not int or offset < 0:
        raise ModelError('预检结果已改变，请重新检查。')
    return cached | {'offset':offset,'units':cached['units'][offset:offset+50]}


def start(service, params):
    """Return a compact handle immediately. Receipts and previews stay paged."""
    from .business_actions import submit_process
    from .document_imports import review, submit
    from .task_batches import operate
    generation, action = params['generation'], params['action']
    if action not in {'review','submit','ocr','recover','retry_failed'}:
        raise ModelError('文献批量操作无效。')
    service._library(generation)
    def run(ctx, cancel):
        if action in {'recover','retry_failed'}:
            return {'batch':operate(service,generation,params['submission_id'],action,
                                    params['ids'],params.get('confirmed',False),context=ctx)}
        if action == 'ocr':
            receipt = submit_process(service,generation,params['ids'],'ocr',params.get('processing'),
                                     params['submission_id'],context=ctx)
        else:
            rows = direct_assignments(service,params)
            if action == 'review':
                result = review(service,params['plan_id'],generation,rows,params['engine'],params.get('processing'))
                return {'review_revision':result['revision']}
            receipt = submit(service,params['plan_id'],generation,params['revision'],rows,
                             params['engine'],params.get('processing'),params['submission_id'],context=ctx)
        return {'receipt_id':receipt['submission_id']}
    return service.tasks.start_operation('admission',run,generation=generation,queue=True,lane='read',
                                         title='分批核对文献').json()
