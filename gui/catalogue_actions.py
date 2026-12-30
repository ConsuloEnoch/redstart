"""全目处理与原件访问的窄业务接口；不向 renderer 暴露通用文件系统。"""
from pathlib import Path
import json
import uuid
from src import repo
from src.edition_scope import adopted
from src.db import connect,LIB_DB_NAME
from src.library_lock import library_lock
from .file_progress import FileProgress

def checked_ids(ids, *, maximum=4096):
    if not isinstance(ids,list) or not ids or len(ids)>maximum or any(type(id) is not int or id<1 or id>2**53-1 for id in ids):raise ValueError('文献目标无效。')
    return list(dict.fromkeys(ids))


def _body_filter(conn):
    # source_file_id alone has no supporting index in schema 17. Constrain
    # both the owning document and the adopted edition before checking it.
    return f""" AND f.role!='attachment' AND EXISTS(
        SELECT 1 FROM {adopted(conn,'pages')} p
        WHERE p.document_id=f.document_id AND p.source_file_id=f.id)"""


def _source_info(root, row, generation):
    from .desktop_service import within, reparse
    file = root / row['file_path']
    if not file.is_file() or not within(root, file) or reparse(file):
        raise ValueError('原件缺失、越界或为链接。')
    return {'file_id': row['id'], 'document_id': row['document_id'], 'title': row['title'],
            'name': Path(row['original_name']).name if row['original_name'] else file.name,
            'digest': row['content_hash'], 'format': row['file_ext'], 'bytes': file.stat().st_size,
            'path': str(file.resolve()), 'generation': generation}


_SOURCE_SELECT = """SELECT f.*,d.title,
    (SELECT j.item_path FROM job_items j WHERE j.content_hash=f.content_hash AND j.file_id=f.id
     ORDER BY j.id LIMIT 1) AS original_name
    FROM files f JOIN documents d ON d.id=f.document_id"""


def processing_sources(root, generation, ids):
    """One read snapshot for a submission. A bad original rejects just its document."""
    from .desktop_service import readonly
    groups, rejected = {}, {}
    with readonly(root) as conn:
        sql = (_SOURCE_SELECT + ' WHERE f.document_id IN (SELECT value FROM json_each(?))'
               + _body_filter(conn) + ' ORDER BY f.document_id,f.id')
        rows = conn.execute(sql, (json.dumps(ids),)).fetchall()
    for row in rows:
        did = row['document_id']
        if did in rejected:
            continue
        try:
            groups.setdefault(did, []).append(_source_info(root, row, generation))
        except (ValueError, OSError) as exc:
            rejected[did] = str(exc)
    return groups, rejected


def sources(service,generation,ids,offset=0,*,body_only=False):
    from .desktop_service import readonly
    root=service._library(generation);ids=checked_ids(ids);marks=','.join('?' for _ in ids)
    with readonly(root) as conn:
        body=_body_filter(conn) if body_only else ''
        total=conn.execute(f'SELECT COUNT(*) FROM files f WHERE document_id IN ({marks}){body}',ids).fetchone()[0]
        rows=conn.execute(_SOURCE_SELECT+f' WHERE f.document_id IN ({marks}){body} ORDER BY f.document_id,f.id LIMIT 100 OFFSET ?',[*ids,max(0,offset)]).fetchall()
        result=[_source_info(root,row,generation) for row in rows]
    return {'total':total,'offset':offset,'rows':result}

def metadata(service,generation,id,fields=None):
    root=service._library(generation);checked_ids([id])
    if fields is None:
        with connect(root/LIB_DB_NAME) as conn:
            row=repo.get_document(conn,id)
            if row is None:raise ValueError('文献已不存在。')
            return {k:row[k] for k in repo.META_FIELDS_ALL}
    if not isinstance(fields,dict) or set(fields)-set(repo.META_FIELDS_ALL) or any(not isinstance(v,str) or len(v)>2000 or '\0' in v for v in fields.values()):raise ValueError('元数据字段无效。')
    if 'title' in fields and (not fields['title'].strip() or len(fields['title'])>500):raise ValueError('题名不能为空或超过 500 字符。')
    with library_lock(root,timeout=2),connect(root/LIB_DB_NAME) as conn:
        if service.tasks.document_busy(generation,id):
            from .tasks import TaskBusyError
            raise TaskBusyError('这部文献正在处理，请在任务结束后保存元数据。')
        if not repo.get_document(conn,id):raise ValueError('文献已不存在。')
        repo.apply_meta(conn,id,fields,'manual')
    return {'updated':True,'library':service.task_library_snapshot()}

def process(service,generation,ids,kind,options):
    if isinstance(options,dict) and 'ingestion' in options:
        from .business_actions import process as process_business
        return process_business(service,generation,ids,kind,options)
    from .desktop_service import readonly
    from src.processing import create_vision_pool,close_vision_pool,create_embedder
    from src.jobs import create_job,finish_job
    from src.ingest import _process_pending
    from src.vectors import embed_missing
    root=service._library(generation);ids=checked_ids(ids)
    if kind not in {'ocr','embed'}:raise ValueError('处理动作无效。')
    profile=service._processing('profile',options,roles=['vision' if kind=='ocr' else 'embedding'])
    with readonly(root) as conn:
        if conn.execute(f'SELECT COUNT(*) FROM documents WHERE id IN ({",".join("?" for _ in ids)})',ids).fetchone()[0]!=len(ids):raise ValueError('文献目标已变化。')
    records=[];offset=0
    while True:
        page=sources(service,generation,ids,offset)
        for f in page['rows']:records.append({'id':uuid.uuid4().hex,'name':f['name'],'title':f['title'],'digest':f['digest'],'bytes':f['bytes'],'bytes_done':f['bytes'],'file_id':f['file_id'],'document_id':f['document_id'],'completed':0,'total':0,'state':'pending','phase':kind})
        offset+=len(page['rows'])
        if offset>=page['total']:break
    if not records:raise ValueError('目标文献没有原件。')
    def run(context,cancel):
        engines=[];embedder=None;progress=FileProgress(context,root)
        with library_lock(root,timeout=0):
            with connect(root/LIB_DB_NAME) as conn:
                for source in records:
                    current=conn.execute('SELECT content_hash,document_id FROM files WHERE id=?',(source['file_id'],)).fetchone()
                    if current is None or current[0]!=source['digest'] or current[1]!=source['document_id']:raise ValueError('任务来源已变化，请刷新后重新提交。')
            job=create_job(root,kind,engine=profile['vision' if kind=='ocr' else 'embedding']['adapter'],params={'processing':profile,'doc_ids':ids,'file_progress':records})
            context.update(job_id=job,phase='loading');failed=0;processed=0
            try:
                if kind=='ocr':engines=create_vision_pool(profile,allow_upload=True);progress.attach_engines(engines)
                else:embedder=create_embedder(profile)
                for initial in records:
                    if cancel.is_set():break
                    if not context.checkpoint(initial['id']):continue
                    fid=initial['file_id'];context.file_update(initial['id'],state='running',phase=kind,completed=0)
                    with connect(root/LIB_DB_NAME) as conn:
                        if kind=='ocr':
                            pages=conn.execute(f"SELECT * FROM {adopted(conn,'pages')} WHERE document_id=? AND source_file_id=? AND ocr_status!='done' ORDER BY page_no",(initial['document_id'],fid)).fetchall()
                            context.file_update(initial['id'],total=len(pages))
                            result=_process_pending(conn,root,initial['document_id'],engines[0],engines=engines,progress=progress,should_cancel=cancel.cancelled.is_set,pages=pages,job_id=job)
                            repo.update_document_status(conn,initial['document_id']);conn.commit();failed+=result.failed_pages;processed+=result.processed
                        else:
                            n=len(repo.missing_vector_pages(conn,embedder.name,file_ids=[fid]));context.file_update(initial['id'],total=n)
                            result=embed_missing(root,embedder,doc_ids=[initial['document_id']],file_ids=[fid],batch=1,progress=progress,should_cancel=cancel.cancelled.is_set,job_id=job)
                            processed+=result['embedded']
                    row=progress.row(fid=fid)
                    context.file_update(initial['id'],state='partial' if row.get('failed') else 'done' if row['total'] else 'skipped',phase=kind,message='没有待处理正文页；不会伪造完成状态' if not row['total'] else '')
                    progress.persist(force=True)
                progress.persist(force=True)
                finish_job(root,job,'cancelled' if cancel.cancelled.is_set() else 'partial' if failed else 'done')
                return {'processed':processed,'failed_pages':failed,'cancelled':cancel.cancelled.is_set(),'library':service.task_library_snapshot()}
            except BaseException as exc:
                cancel.set()
                for row in context.snapshot().files:
                    if row['state'] not in {'done','cancelled','skipped'}:context.file_update(row['id'],state='failed',message=str(exc)[:300])
                progress.persist(force=True);finish_job(root,job,'failed',note=str(exc)[:500]);raise
            finally:
                close_vision_pool(engines)
                if embedder:embedder.close()
    return service.tasks.start_operation(kind,run,generation=generation,queue=True,title='OCR' if kind=='ocr' else '向量化',files=records,pausable=True).json()
