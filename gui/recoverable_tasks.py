"""Persistent, source-scoped problem tasks; listing never starts inference."""
from contextlib import closing
import copy
import json
from pathlib import Path
import re
import unicodedata
import uuid

from src.db import connect,LIB_DB_NAME
from src.library_lock import library_lock
from src.business_pipeline import is_snapshot,load_job_snapshot
from src.model_access.contracts import ModelError
from src.model_access.parser_jobs import service_semantics,snapshot_recipe
from src.model_access.services import same_parser_connection


def _params(row):
    try:value=json.loads(row['params'] or '{}')
    except (ValueError,TypeError):return {}
    return value if isinstance(value,dict) else {}


def _positive(value):return type(value) is int and value>0


def _live_lineages(conn,service,generation):
    live={r['job_id']:r['task_id'] for r in service.tasks.list(all_records=True)['rows']
          if r.get('job_id') and r['library_generation']==generation and r['state'] not in service.tasks.TERMINAL}
    if not live:return {}
    return {lineage:live[job] for job,lineage in conn.execute("""
        SELECT job_id,lineage_id FROM job_history WHERE job_id IN (SELECT value FROM json_each(?))
    """,(json.dumps(list(live)),))}


def _hashes(conn,id,params):
    values=params.get('source_hashes')
    if not isinstance(values,list) or not values:
        values=[row[0] for row in conn.execute('SELECT DISTINCT content_hash FROM job_items WHERE job_id=? AND content_hash IS NOT NULL',(id,))]
    if not values or any(not isinstance(value,str) or not re.fullmatch('[a-f0-9]{64}',value) for value in values):
        raise ModelError('原任务没有可核验的原件范围；不会改为处理全库。')
    return sorted(set(values))


def _check_sources(conn, root, job_id, params, hashes):
    """Only a source never registered by this import may use its external manifest."""
    from src.edition_scope import adopted
    from src.library_inspection import library_file
    missing = '原任务的原件或页面范围尚未完整入库，或原件已缺失；请核对后重新建立任务，不会处理其他文献。'
    changed = '原件归属已改变，不能自动并入其他文献。请核对后重新建立任务。'
    manifest = params.get('document_manifest') or {}
    members = manifest.get('files', [])
    files = {item['digest']: item for item in members}
    body = set(params.get('body_hashes') or hashes)
    if not body.issubset(hashes) or (manifest and (
            len(files) != len(members) or set(files) != set(hashes)
            or set(manifest.get('body_hashes', body)) != body)):
        raise ModelError('原件清单与已受理范围不一致。')
    # Progress can lag the registration commit or be reset on a child attempt.
    # Registration items survive deletion of the document and span the lineage.
    bound = {row['digest']: (row['file_id'], row['document_id'])
             for row in params.get('file_progress', []) if row.get('file_id')}
    for item in conn.execute("""
            SELECT i.content_hash, i.file_id, i.document_id FROM job_history h
            JOIN job_items i ON i.job_id=h.job_id
            WHERE h.lineage_id=(SELECT lineage_id FROM job_history WHERE job_id=?)
              AND h.job_id<=? AND i.status='done' AND i.file_id IS NOT NULL
        """, (job_id, job_id)):
        digest, fid, did = item
        if bound.setdefault(digest, (fid, did)) != (fid, did):
            raise ModelError(changed)
    expected_docs = set(params.get('doc_ids') or [])
    registered = {row['content_hash']: row for row in conn.execute(f"""
        SELECT f.id, f.document_id, f.content_hash, f.file_path, f.role,
               EXISTS(SELECT 1 FROM {adopted(conn,'pages')} p
                      WHERE p.document_id=f.document_id AND p.source_file_id=f.id) AS has_pages
        FROM files f WHERE f.content_hash IN (SELECT value FROM json_each(?))
    """, (json.dumps(hashes),))}
    if manifest and len({row['document_id'] for row in registered.values()}) > 1:
        raise ModelError(changed)
    # SQLite may reuse both integer IDs after deletion. Reject a later
    # registration by another lineage even when it stored identical bytes.
    if registered and conn.execute("""
            SELECT 1 FROM job_history original
            JOIN job_items i ON i.content_hash IN (SELECT value FROM json_each(?))
            JOIN job_history other ON other.job_id=i.job_id
            JOIN ingest_log log ON log.job_id=i.job_id AND log.file_id=i.file_id
            WHERE original.job_id=? AND i.job_id>original.lineage_id
              AND other.lineage_id!=original.lineage_id AND log.action='ingest' AND log.page_no IS NULL
            LIMIT 1
        """, (json.dumps(hashes), job_id)).fetchone():
        raise ModelError(changed)
    for digest in hashes:
        row = registered.get(digest)
        if row is None:
            if digest in bound or expected_docs or digest not in files:
                raise ModelError(missing)
            source = files[digest]
            path = Path(source['path'])
            if not path.is_file() or path.stat().st_size != source['size']:
                raise ModelError('尚未登记的来源已缺失或改变，请重新选择原件。')
            continue
        if ((expected_docs and row['document_id'] not in expected_docs)
                or (digest in bound and bound[digest] != (row['id'], row['document_id']))
                or (manifest and digest not in bound and not expected_docs)):
            raise ModelError(changed)
        if not library_file(root, row['file_path']).is_file():
            raise ModelError(missing)
        if digest in body and params.get('engine') != 'store' and (
                row['role'] == 'attachment' or not row['has_pages']):
            raise ModelError(missing)
    return registered.values()


def recovery_scope(conn,root,job_id,params):
    if not is_snapshot(params.get('model_business')):
        raise ModelError('旧任务没有可恢复的模型业务快照，请从原件重新建立任务。')
    if bool(params['model_business'].get('rerun_key')) != isinstance(params.get('ocr_targets'),dict):
        raise ModelError('重识别任务缺少冻结的目标页或操作标识，请核对原任务。')
    hashes=_hashes(conn,job_id,params)
    try:
        _check_sources(conn, root, job_id, params, hashes)
    except ModelError:
        raise
    except (KeyError, ValueError, AttributeError, TypeError, OSError):
        raise ModelError('原任务的原件清单无法核验，请核对后重新建立任务。') from None
    return hashes


def _safe_error(value):
    if not isinstance(value,str) or not value.strip():return None
    value=''.join(char for char in value if unicodedata.category(char) not in {'Cc','Cf'})
    value=re.sub(r'https?://[^\s；，。]+','[地址已隐藏]',value,flags=re.I)
    value=re.sub(r"[A-Za-z]:[\\/][^\s；，。]+",'[本地路径已隐藏]',value)
    value=re.sub(r'(?i)\bbearer\s+\S+','[凭据已隐藏]',value)
    value=re.sub(r'(?i)(?:bearer|api[_ -]?key|token|authorization)\s*[:=]\s*\S+','[凭据已隐藏]',value)
    return value[:600]


def embedding_note(result):
    """Report this attempt's writes and failures, excluding reused and unattempted chunks."""
    written=result.get('embedded_chunks',result.get('embedded',0))
    if 'failed_chunks' not in result:  # Older page-vector results have no chunk statistics.
        return '向量化未完成' if result.get('failed_stages') else f'本次新增向量 {written} 条'
    failed=result['failed_chunks']
    parts=[]
    if failed:
        parts.append(f'向量化失败 {failed} 块')
        first=_safe_error(next((row['message'] for row in result.get('embedding_errors',[]) if row.get('message')),None))
        if first:
            # Keep the cause visible even in the task list's first sentence.
            parts.append(first.removeprefix('阶段：请求向量化。').rstrip('。'))
    if written or failed:
        parts.append(f'本次新增向量 {written} 块')
    elif not result.get('cancelled'):
        parts.append('未请求向量服务')
    if result.get('reused_chunks'):
        parts.append(f"复用 {result['reused_chunks']} 块")
    if result.get('segmentation_pages'):
        parts.append(f"辅助分段涉及 {result['segmentation_pages']} 页，其中 {result['segmentation_fallbacks']} 页回退本地切分")
    if result.get('unpublished_runs'):
        parts.append(f"{result['unpublished_runs']} 段索引未发布，请核对正文后重试")
    if result.get('deferred_sources'):
        parts.append(f"其余 {result['deferred_sources']} 份原件尚未请求，可继续此任务")
    if result.get('unavailable_pages'):
        parts.append(f"{result['unavailable_pages']} 页正文未就绪")
    if result.get('skipped_empty'):
        parts.append(f"跳过 {result['skipped_empty']} 页空白正文")
    if result.get('cancelled'):
        parts.append('已取消后续向量化')
    return '，'.join(parts)


def import_note(summary):
    parts=[]
    if summary.get('ocr_deferred'):
        parts.append(_safe_error(summary['ocr_deferred']))
    error=_safe_error(summary.get('embedding_error'))
    if error:
        parts.append('向量化失败，'+error)
    elif summary.get('embedding') is None:
        parts.append('未执行向量化')
    else:
        parts.append(embedding_note(summary['embedding']))
    parts.extend([f"文件失败 {summary.get('failed',0)}",f"页面失败 {summary.get('failed_pages',0)}"])
    return '；'.join(parts)


def history_note(note,files=None):
    """Omit the old placeholder, using only the same job's frozen evidence when available."""
    legacy=re.fullmatch(r'(文件失败 \d+；页面失败 \d+)；向量失败 无',note or '')
    if note and not legacy:return note
    counts=legacy[1] if legacy else None
    if not isinstance(files,list):return counts
    failed=next((row for row in files if isinstance(row,dict) and row.get('unit')=='chunk'
                 and type(row.get('failed')) is int and row['failed']>0),None)
    if not failed:return counts
    reason=_safe_error(failed.get('message')) or '向量化失败'
    return f"{reason}；{counts}" if counts else reason


def _page_scope(conn,hashes,snapshot,targets=None,manifest_pages=None,missing_targets=None):
    from src.edition_scope import adopted
    from src.chunk_index import page_range
    expression=snapshot.get('source_page_range',snapshot['config']['parser'].get('page_range') if snapshot['config']['parser']['enabled'] else None)
    wanted={};done=set();missing=0
    frozen=targets if targets is not None else missing_targets
    successful=set()
    if targets is not None:
        successful={r[0] for r in conn.execute("""SELECT a.page_id FROM page_ocr_attempts a JOIN jobs j ON j.id=a.job_id
            WHERE a.status='done' AND json_extract(CASE WHEN json_valid(j.params) THEN j.params ELSE '{}' END,
            '$.model_business.rerun_key')=?""",(snapshot.get('rerun_key'),))}
    for digest in hashes:
        pages=conn.execute(f"""SELECT p.id,p.uuid,p.ocr_status,p.source_file_id FROM {adopted(conn,"pages")} p
            JOIN files f ON f.id=p.source_file_id AND f.document_id=p.document_id
            WHERE f.content_hash=? ORDER BY p.page_no""",(digest,)).fetchall()
        if pages and manifest_pages and len(pages) != manifest_pages[digest]:
            raise ModelError('原件对应的页面数量已改变，请重新核对页码范围。')
        locations=([(frozen[page['uuid']][-1],page) for page in pages if page['uuid'] in frozen]
                   if frozen is not None else list(enumerate(pages,1)))
        if missing_targets is not None and any(missing_targets[p['uuid']][0] != p['source_file_id'] for _,p in locations):
            raise ModelError('原任务指定页的来源已改变。')
        if targets is not None and any(len(targets[p['uuid']])==8 and targets[p['uuid']][4]!=p['source_file_id']
                                       for _,p in locations):
            raise ModelError('重识别目标的来源已改变。')
        total = len(pages) or (manifest_pages or {}).get(digest, 0)
        selected={physical for physical,_ in locations} if frozen is not None else set(page_range(expression,total))
        wanted[digest]=selected
        if not pages:missing+=len(selected)
        for physical,row in locations:
            if physical in selected:
                if (row['id'] in successful if targets is not None else row['ocr_status']=='done'):done.add((digest,physical))
                else:missing+=1
    if frozen is not None and sum(map(len, wanted.values())) != len(frozen):
        raise ModelError('原任务指定的页面已缺失或归属改变，请重新核对页码范围。')
    return wanted,done,missing


def recovery_diagnostics(conn, hashes, snapshot, params):
    # Before registration there are no pages in SQLite. Use the physical
    # counts frozen at admission, and never apply a body range to attachments.
    manifest = params.get('document_manifest') or {}
    counts = {item['digest']: item['pages'] for item in manifest.get('files', [])}
    return _diagnostics(conn, params.get('body_hashes') or hashes, snapshot, params.get('ocr_targets'), counts,params.get('missing_targets'))


def _diagnostics(conn,hashes,snapshot,targets=None,manifest_pages=None,missing_targets=None):
    wanted,done,missing=_page_scope(conn,hashes,snapshot,targets,manifest_pages,missing_targets)
    unknown=set();content=set();transport=set();unknown_requests=0;pending=[];errors=[]
    parser=snapshot['services'].get('parser')
    if parser:
        recipe=snapshot_recipe(snapshot)
        rows=conn.execute('''SELECT * FROM parse_requests WHERE service_id=? AND service_revision=?
            AND source_sha256 IN (SELECT value FROM json_each(?)) ORDER BY updated_at DESC,id DESC''',
            (parser['id'],service_semantics(parser),json.dumps(hashes))).fetchall()
        candidates=[];successful=set(done)
        for row in rows:
            digest=row['source_sha256']
            if digest not in wanted:continue
            try:
                metadata=json.loads(row['remote_json'] or '{}')
                if metadata.get('recipe')!=recipe:continue
                physical=json.loads(row['source_pages_json']);results=json.loads(row['result_json'] or '{}')
            except (ValueError,TypeError):continue
            allowed=wanted[digest]
            selected={(digest,page) for page in physical if page in allowed}
            if not selected:continue
            if row['state']=='done':
                for key,result in results.items():
                    if isinstance(result,dict) and result.get('status','done')=='done':
                        try:successful.add((digest,int(key)))
                        except (ValueError,TypeError):pass
            candidates.append((row,selected,results))
        for row,selected,results in candidates:
            selected-=successful
            if not selected:continue
            state=row['state']
            if state in {'unknown','submitting'} and not row['remote_id']:
                unknown.update(selected);unknown_requests+=1;pending.append(row['id'])
            elif state=='done':
                content.update((row['source_sha256'],int(key)) for key,result in results.items()
                               if isinstance(result,dict) and result.get('status','done')!='done' and str(key).isdigit() and (row['source_sha256'],int(key)) in selected)
                for result in results.values():
                    if isinstance(result,dict) and result.get('status','done')!='done':
                        error=_safe_error(result.get('error'))
                        if error and error not in errors:errors.append(error)
            elif state not in {'new'}:
                transport.update(selected)
                if row['remote_id'] and state!='remote_failed':pending.append(row['id'])
            error=_safe_error(row['error'])
            if error and error not in errors:errors.append(error)
    issues=[]
    if unknown:issues.append({'stage':'upload','pages':len(unknown),'message':'部分分片提交状态未知且没有远端任务 ID。默认不重复上传；明确勾选重新提交可能产生新的远端任务。'})
    if content:issues.append({'stage':'ocr','pages':len(content),'message':'供应商返回的正文未通过内容质量校验；成功页已保留，仅重新处理问题页。'})
    if transport:issues.append({'stage':'upload','pages':len(transport),'message':'存在未完成或失败的远端分片；已知任务 ID 优先恢复，成功分片不重复提交。'})
    if missing and not issues:issues.append({'stage':'ocr','pages':missing,'message':'部分页正文尚未完成，重试仅处理原任务范围内未完成页。'})
    return {'unknown_pages':len(unknown),'unknown_requests':unknown_requests,'content_error_pages':len(content),
            'transport_error_pages':len(transport),'missing_pages':missing,'issues':issues,
            'last_error':errors[0] if errors else None,'pending_requests':pending}


def pending(service,generation,offset=0,limit=50):
    root=service._library(generation)
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:raise ModelError('问题任务分页无效。')
    with closing(connect(root/LIB_DB_NAME)) as conn:
        conn.execute("BEGIN")
        active=json.dumps(list(_live_lineages(conn,service,generation)))
        where=" WHERE h.lineage_id NOT IN (SELECT value FROM json_each(?))"
        total=conn.execute("SELECT count(*) FROM pending_jobs h"+where,(active,)).fetchone()[0]
        records=conn.execute("""SELECT j.id,j.kind,j.status,j.started_at,j.params,j.note,h.lineage_id
            FROM pending_jobs h JOIN jobs j ON j.id=h.job_id"""+where+
            " ORDER BY h.job_id DESC LIMIT ? OFFSET ?",(active,limit,offset))
        output=[]
        for record in records:
            row=dict(record);params=_params(row);lineage=row['lineage_id']
            snapshot=params.get('model_business');blocked=None;hashes=[]
            try:
                hashes=recovery_scope(conn,root,row['id'],params)
                diagnosis=recovery_diagnostics(conn,hashes,snapshot,params)
            except (ModelError,ValueError,TypeError,KeyError,AttributeError):
                blocked='原任务的模型快照或原件范围不完整，不能自动扩大到全库处理。'
                diagnosis={'unknown_pages':0,'unknown_requests':0,'content_error_pages':0,'transport_error_pages':0,'missing_pages':0,'issues':[],'last_error':None,'pending_requests':[]}
            titles=params.get('titles') or []
            if not titles and hashes:
                placeholders=','.join('?' for _ in hashes)
                titles=[value[0] for value in conn.execute(f'SELECT DISTINCT d.title FROM documents d JOIN files f ON f.document_id=d.id WHERE f.content_hash IN ({placeholders})',hashes)]
            title='、'.join(str(value) for value in titles[:3]) or {'embed':'补向量','reocr':'补 OCR','attach':'挂载原件'}.get(row['kind'],'入库任务')
            labels=[]
            if is_snapshot(snapshot):
                for role,label in [('parser','解析'),('embedding','向量'),('segmentation','辅助分段')]:
                    model=snapshot['services'].get(role)
                    if isinstance(model,dict):labels.append(f"{label}：{model.get('model','未指定')}")
            chunk_failures=[value for value in params.get('file_progress',[]) if isinstance(value,dict) and value.get('unit')=='chunk' and (value.get('failed',0) or value.get('completed',0)<value.get('total',0))]
            if chunk_failures:
                diagnosis['issues'].append({'stage':'embedding','message':'部分文本块向量化未完成，成功向量保留，重试仅补缺失块。'})
                if diagnosis['last_error'] is None:diagnosis['last_error']=_safe_error(chunk_failures[0].get('message'))
            interrupted=row['status'] in {'running','pending'}
            diagnosis['last_error']=diagnosis['last_error'] or _safe_error(history_note(row.get('note')))
            summary=('上次会话中断，未自动重放。' if interrupted else '此前任务未全部完成，成功成果已保留。')+f"原件 {len(hashes)} 项；正文待补 {diagnosis['missing_pages']} 页。"
            output.append({'job_id':row['id'],'lineage_id':lineage,'kind':row['kind'],'title':title[:500],'status':row['status'],
                'created_at':row['started_at'] or '', 'interrupted':interrupted,'retryable':blocked is None,
                **({'retry_blocked_reason':blocked} if blocked else {}),'file_count':len(hashes),'summary':summary,'service_summary':labels,
                **{key:value for key,value in diagnosis.items() if key!='pending_requests'}})
    return {'generation':generation,'total':total,'offset':offset,'rows':output}


def bind_recovery(snapshot,original,job_id,*,resubmit=False,changed=False):
    snapshot['source_page_range']=original.get('source_page_range',original['config']['parser'].get('page_range') if original['config']['parser']['enabled'] else None)
    snapshot['recovery_policy']={'resubmit_unknown':resubmit,'attempt_id':uuid.uuid4().hex,'parent_job_id':job_id,'new_destination':bool(changed)}


def retry(service,generation,id,options=None):
    if not _positive(id):raise ModelError('任务 ID 无效。')
    options={} if options is None else options
    if not isinstance(options,dict) or set(options)-{'mode','ingestion','service_revisions','remote_confirmed','resubmit_unknown'}:raise ModelError('重试任务参数无效。')
    mode=options.get('mode','snapshot');resubmit=options.get('resubmit_unknown',False)
    if mode not in {'snapshot','current'} or type(resubmit) is not bool:raise ModelError('重试模式或重新提交选项无效。')
    with service._guard:
        root=service._library(generation)
        with closing(connect(root/LIB_DB_NAME)) as conn:
            target=conn.execute("SELECT h.lineage_id,h.kind FROM job_history h JOIN jobs j ON j.id=h.job_id WHERE j.id=? AND j.archived_at IS NULL",(id,)).fetchone()
            if target is None:raise ModelError('任务不存在或已归档。')
            lineage=target['lineage_id']
            existing=_live_lineages(conn,service,generation).get(lineage)
            if existing:return service.tasks.get(existing).json()
            if not conn.execute('SELECT 1 FROM pending_jobs WHERE job_id=?',(id,)).fetchone():
                raise ModelError('这项任务已结束或已有新的恢复记录，请刷新待处理任务。')
            original,params=load_job_snapshot(root,id);hashes=recovery_scope(conn,root,id,params)
            from src.editions import check_legacy_job
            check_legacy_job(conn,root,id,hashes)
            if target['kind'] in {'reocr','embed'}:params.setdefault('operation_kind',target['kind'])
            diagnosis=recovery_diagnostics(conn,hashes,original,params)
        snapshot=copy.deepcopy(original);snapshot.pop('recovery_policy',None)
        if mode=='current':
            if not isinstance(options.get('ingestion'),dict):raise ModelError('请提供当前业务设置后再选择按当前设置重新处理。')
            current=copy.deepcopy(options['ingestion'])
            current.setdefault('parser',{})['page_range']=original.get('source_page_range',original['config']['parser'].get('page_range') if original['config']['parser']['enabled'] else None)
            needs_parser=bool(original['services'].get('parser')) or bool(diagnosis['missing_pages'] and current['parser'].get('model_id'))
            kind=params.get('operation_kind');roles=['vision'] if kind=='reocr' else ['embedding'] if kind=='embed' else None
            if kind=='embed':
                if not current.get('embedding',{}).get('enabled'):
                    raise ModelError('当前入库设置已关闭向量化。请先启用并核对向量服务，或沿用原任务的设置。')
                needs_parser=False
            snapshot=service._processing('profile',{'ingestion':current,'service_revisions':options.get('service_revisions',{}),'remote_confirmed':options.get('remote_confirmed',False)},roles=roles,needs_ocr=needs_parser)
            old_parser=original['services'].get('parser');new_parser=snapshot['services'].get('parser')
            if original.get('rerun_key'):snapshot['rerun_key']=original['rerun_key']
            changed=not same_parser_connection(old_parser,new_parser) or bool(old_parser and new_parser and
                              snapshot_recipe(original)!=snapshot_recipe(snapshot))
            if diagnosis['pending_requests'] and changed and not resubmit:raise ModelError('原任务仍有未决远端请求。更换解析模型或参数会创建新请求；请先恢复原快照，或明确勾选重新提交。')
        else:changed=False
        if snapshot['services'] and options.get('remote_confirmed') is not True:raise ModelError('请确认重新处理原任务范围内的模型业务。')
        bind_recovery(snapshot,original,id,resubmit=resubmit,changed=changed)
        if not params.get('document_manifest') and not params.get('logical_task_id'):
            from .document_imports import split_registered_retry
            split=split_registered_retry(service,generation,id,params|{'source_hashes':hashes},snapshot,mode)
            if split is not None:return split
        if params.get('operation_kind') in {'reocr','embed'}:
            from .document_imports import retry_registered_action
            return retry_registered_action(service,generation,id,params,snapshot,mode,lineage)
        if params.get('document_manifest'):
            with closing(connect(root/LIB_DB_NAME)) as conn:
                marks=','.join('?' for _ in hashes)
                registered=conn.execute(f'SELECT COUNT(*) FROM files WHERE content_hash IN ({marks})',hashes).fetchone()[0]
            if registered<len(set(hashes)):
                from .document_imports import retry_manifest
                return retry_manifest(service,generation,id,params,snapshot,mode)
        return service._resume_business(generation,'profile',{'resume_job_id':id,'remote_confirmed':True},
            recovery={'snapshot':snapshot,'hashes':params.get('body_hashes') or hashes,'lineage_id':lineage,'mode':mode})


def dismiss(service,generation,id):
    if not _positive(id):raise ModelError('任务 ID 无效。')
    with service._guard:
        root=service._library(generation)
        with closing(connect(root/LIB_DB_NAME)) as conn:
            record=conn.execute('SELECT lineage_id FROM job_history WHERE job_id=?',(id,)).fetchone()
            if record is None:raise ModelError('任务不存在。')
            if record[0] in _live_lineages(conn,service,generation):
                raise ModelError('该任务仍在运行，请先取消并等待安全停止后再移除提示。')
        with library_lock(root,timeout=60),closing(connect(root/LIB_DB_NAME)) as conn,conn:
            row=conn.execute('SELECT * FROM jobs WHERE id=?',(id,)).fetchone()
            if row is None:raise ModelError('任务不存在。')
            params=_params(row);marker=params.setdefault('task_progress',{})
            if not isinstance(marker,dict):raise ModelError('任务提示记录格式无效。')
            marker['dismissed']=True
            conn.execute("UPDATE jobs SET params=?,status=CASE WHEN status IN ('pending','running') THEN 'cancelled' ELSE status END WHERE id=?",(json.dumps(params,ensure_ascii=False),id))
        return {'dismissed':True,'job_id':id}
