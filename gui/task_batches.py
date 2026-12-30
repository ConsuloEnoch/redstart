"""Submission controls for the document queue, independent of the list cursor."""
from contextlib import closing
import copy
import json
import logging

from src.business_pipeline import load_job_snapshot
from src.db import connect, LIB_DB_NAME
from src.editions import check_legacy_job
from src.jobs import job_write
from src.model_access.contracts import ModelError
from .admission import MAX_DOCUMENTS, windows
from .document_imports import TOKEN, _encode, _schedule, manifest_child, registered_child
from .recoverable_tasks import bind_recovery, recovery_diagnostics, recovery_scope


ACTIONS = ('pause', 'resume', 'cancel', 'recover', 'retry_failed')
PAGE_SIZE = 10


def failures(service, generation, sid, offset=0, *, cancel=None):
    """Read only unresolved attempts of this submission, never today's page state."""
    from .desktop_service import readonly
    from .recoverable_tasks import _safe_error
    if not isinstance(sid,str) or not TOKEN.fullmatch(sid) or type(offset) is not int or offset<0:
        raise ModelError('批次或失败清单分页无效。')
    root=service._library(generation)
    sql=""" FROM pending_jobs h JOIN jobs j ON j.id=h.job_id
        LEFT JOIN ingest_log l ON l.job_id=h.job_id
              AND l.action IN ('failed','reocr_failed','embed_failed')
        WHERE h.submission_id=? AND h.status IN ('partial','failed')"""
    with readonly(root,cancel=cancel) as conn:
        conn.execute('BEGIN')
        total=conn.execute('SELECT count(*)'+sql,(sid,)).fetchone()[0]
        rows=conn.execute("""SELECT h.job_id, h.status, h.kind, json_extract(h.summary,'$.titles[0]') title,
                   l.page_no,l.action,coalesce(l.detail,j.note) reason""" + sql +
            ' ORDER BY h.lineage_id, l.page_no, l.id LIMIT ? OFFSET ?', (sid,PAGE_SIZE,offset))
        items=[]
        for row in rows:
            stage = ('向量' if row['action']=='embed_failed' or row['kind']=='embed' else
                     'OCR' if row['page_no'] or row['kind']=='reocr' else '入库')
            items.append(dict(job_id=row['job_id'],title=row['title'] or '文献任务',
                              page_no=row['page_no'],stage=stage,status=row['status'],
                              reason=_safe_error(row['reason']) or '未取得完整成果，请查看任务诊断。'))
    return dict(generation=generation,submission_id=sid,offset=offset,total=total,rows=items)


def _summaries(conn, service, generation, submissions):
    live = {row['job_id']: row for row in service.tasks.list(all_records=True)['rows']
            if row.get('library_generation') == generation and row.get('submission_id') in submissions
            and row['state'] not in service.tasks.TERMINAL}
    # Read the indexed projection only. A retry replaces its parent, even
    # after the child succeeded, was dismissed, or moved to the archive.
    rows = conn.execute("""
        SELECT h.* FROM job_history h
        WHERE h.submission_id IN (SELECT value FROM json_each(?))
        AND h.kind IN ('ingest','reocr','embed')
        AND NOT EXISTS (SELECT 1 FROM job_history newer
            WHERE newer.lineage_id=h.lineage_id AND newer.job_id>h.job_id)
        ORDER BY h.lineage_id
    """, (json.dumps(submissions),))
    batches = {}
    for row in rows:
        sid, job = row['submission_id'], row['job_id']
        summary = json.loads(row['summary'])
        if sid not in batches:
            batches[sid] = {
                'submission_id': sid, 'number': row['lineage_id'], 'kind': row['kind'],
                'title': (summary.get('titles') or ['文献任务'])[0], 'models': [],
                'total': 0, 'done': 0, 'cancelled': 0, 'running': 0, 'pending': 0,
                'interrupted': 0, 'stopping': 0, 'service_paused': 0,
                'targets': {key: [] for key in ACTIONS},
            }
        batch = batches[sid]
        batch['total'] += 1
        targets = batch['targets']
        if row['status'] == 'done':
            batch['done'] += 1
            continue
        intent = summary['task_progress'].get('intent')
        if row['dismissed'] or row['status'] == 'cancelled' or (intent == 'cancel' and job not in live):
            batch['cancelled'] += 1
            continue
        for model in ((summary.get('model_business') or {}).get('services') or {}).values():
            label = model.get('model')
            if label and label not in batch['models']:
                batch['models'].append(label)
        task = live.get(job)
        if task:
            state = task['state']
            if state == 'stopping':
                batch['stopping'] += 1
                continue
            targets['cancel'].append(job)
            if state in ('paused', 'pausing'):
                targets['resume'].append(job)
                if task.get('phase')=='service_paused':
                    batch['service_paused']+=1
            elif state in ('pending', 'running'):
                batch[state] += 1
                if task.get('pausable'):
                    targets['pause'].append(job)
        elif row['status'] in ('pending', 'running'):
            batch['interrupted'] += 1
            targets['cancel'].append(job)
            targets['recover'].append(job)
        elif row['status'] in ('failed', 'partial'):
            targets['recover'].append(job)
            targets['retry_failed'].append(job)
    return batches


def batches(service, generation, offset=0):
    root = service._library(generation)
    if type(offset) is not int or offset < 0:
        raise ModelError('批次分页无效。')
    with closing(connect(root / LIB_DB_NAME)) as conn:
        conn.execute('BEGIN')
        groups = [row[0] for row in conn.execute("""
            SELECT submission_id FROM pending_jobs
            WHERE submission_id IS NOT NULL AND kind IN ('ingest','reocr','embed')
            GROUP BY submission_id ORDER BY max(job_id) DESC
        """) if TOKEN.fullmatch(row[0])]
        page = groups[offset:offset + PAGE_SIZE]
        summaries = _summaries(conn, service, generation, page)
    return {'generation': generation, 'offset': offset, 'total': len(groups),
            'rows': [summaries[sid] for sid in page]}


def _prepare(conn, root, job, action):
    original, params = load_job_snapshot(root, job)
    hashes = recovery_scope(conn, root, job, params)
    check_legacy_job(conn, root, job, hashes)
    diagnosis = recovery_diagnostics(conn, hashes, original, params)
    # A known remote ID can be polled during explicit recovery. It does
    # not prove failure. Never grant a new attempt for an unknown upload.
    if diagnosis['unknown_requests'] or (action == 'retry_failed' and diagnosis['pending_requests']):
        return None
    snapshot = copy.deepcopy(original)
    bind_recovery(snapshot, original, job)
    lineage = conn.execute('SELECT lineage_id FROM job_history WHERE job_id=?', (job,)).fetchone()[0]
    if params['operation_kind'] == 'ingest' and params.get('document_manifest'):
        child = manifest_child(job, params, snapshot, 'snapshot')
        if {file['digest'] for file in child['file_progress']} != set(hashes):
            raise ModelError('原件清单与已受理范围不一致。')
        child['task_progress']['lineage_id'] = lineage
    else:
        child = registered_child(root, job, params, snapshot, 'snapshot', lineage)
        if set(child['source_hashes']) != set(params.get('body_hashes') or hashes):
            raise ModelError('原任务部分正文原件已缺失。')
    return child


def _recover(service, root, generation, sid, action, jobs, result):
    # Build a durable queue, including previously registered imports. The
    # 64-slot non-durable queue must never truncate a large restart.
    prepared = []
    with closing(connect(root / LIB_DB_NAME)) as conn:
        for job in jobs:
            try:
                child = _prepare(conn, root, job, action)
                if child is None:
                    result['uncertain'] += 1
                else:
                    prepared.append((job, child))
            except (ValueError, KeyError, TypeError, OSError, AttributeError, IndexError):
                result['blocked'] += 1
                logging.getLogger('desktop').warning('cannot recover document job %s', job, exc_info=True)
    if not prepared:
        return
    committed = []
    with job_write(root) as conn:
        for parent, child in prepared:
            current = conn.execute("""SELECT status FROM pending_jobs
                WHERE job_id=? AND submission_id=?""", (parent, sid)).fetchone()
            if not current or action == 'retry_failed' and current['status'] not in ('failed', 'partial'):
                continue
            job = conn.execute("""INSERT INTO jobs(kind,status,engine,params)
                VALUES(?,'pending','model-services-v3',?)""",
                (child['operation_kind'], _encode(child))).lastrowid
            committed.append((job, child))
    if committed:
        _schedule(service, root, generation, committed)
        result['applied'] += len(committed)


def _control(service, root, generation, sid, action, jobs, interrupted, result):
    changed, writes = service.tasks.control_submission(generation, sid, jobs, action)
    intent = {'pause': 'pause', 'resume': 'run', 'cancel': 'cancel'}[action]
    with job_write(root) as conn:
        for write in writes:
            write(conn)
        if changed:
            conn.execute("""UPDATE jobs SET params=json_set(params,'$.task_progress.intent',?)
                WHERE id IN (SELECT value FROM json_each(?))""", (intent, json.dumps(list(changed))))
        if interrupted:
            # Only an orphaned pending/running job can be cancelled here.
            # A concurrently finished worker must keep its durable outcome.
            conn.execute("""UPDATE jobs SET status='cancelled',finished_at=datetime('now','localtime'),
                params=json_set(params,'$.task_progress.intent','cancel')
                WHERE id IN (SELECT value FROM json_each(?)) AND status IN ('pending','running')""",
                (json.dumps(list(interrupted)),))
            result['applied'] += conn.execute('SELECT changes()').fetchone()[0]
    result['applied'] += len(changed)


def operate(service, generation, sid, action, job_ids, confirmed=False, *, context=None):
    if (not isinstance(sid, str) or not TOKEN.fullmatch(sid) or action not in ACTIONS
            or not isinstance(job_ids, list) or not 1 <= len(job_ids) <= MAX_DOCUMENTS
            or any(type(job) is not int or not 0 < job <= 2**53 - 1 for job in job_ids)
            or len(set(job_ids)) != len(job_ids)):
        raise ModelError('批次操作或任务范围无效。')
    if action in ('recover', 'retry_failed', 'cancel') and confirmed is not True:
        raise ModelError('请先确认批次和处理范围。')
    result = {'generation': generation, 'submission_id': sid, 'action': action,
              'applied': 0, 'uncertain': 0, 'blocked': 0}
    with service._guard:
        root = service._library(generation)
        with closing(connect(root / LIB_DB_NAME)) as conn:
            targets = _summaries(conn, service, generation, [sid]).get(sid, {}).get('targets')
        if targets is None:
            raise ModelError('找不到该提交批次，请刷新。')
        # Recheck the preview against the latest attempts, never expanding
        # to a new attempt or an item that failed after confirmation opened.
        selected = set(job_ids)
        jobs = [job for job in targets[action] if job in selected]
        if jobs and action in ('recover', 'retry_failed'):
            for group in windows(jobs):
                if context:
                    if not context.checkpoint():
                        break
                    context.update(phase='admission', completed=sum(result[k] for k in ('applied','uncertain','blocked')),
                                   total=len(jobs),message='正在核对批次并恢复未完成的文献…')
                _recover(service, root, generation, sid, action, group, result)
        elif jobs:
            interrupted = set(jobs).intersection(targets['recover']) if action == 'cancel' else set()
            _control(service, root, generation, sid, action, set(jobs), interrupted, result)
    result['skipped'] = len(job_ids) - result['applied'] - result['uncertain'] - result['blocked']
    return result
