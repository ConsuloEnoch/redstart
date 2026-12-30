"""Document-scoped admission, durable receipts and lazy execution manifests.

Jobs remain in the existing library transaction and are never replayed by a
listing or by opening the library. A receipt is a non-executing jobs record;
it is deliberately hidden from task history and contains no source paths.
"""
from contextlib import closing
from dataclasses import asdict,replace
import copy
import hashlib
import json
from pathlib import Path
import re
import uuid

from src.db import connect,LIB_DB_NAME
from src.capacity import import_plan, pending_imports, space_error
from src import ocr_usage
from .admission import MAX_DOCUMENTS, admission_lock, persist
from src.ingest import TEXT_EXTS,DOCX_EXTS,IMAGE_EXTS,PDF_EXTS
from src.library_lock import library_lock
from src.model_access.contracts import ModelError
from src.business_pipeline import is_snapshot,validate_source_ranges

TOKEN=re.compile(r'^[a-f0-9]{32}$')
TEXT=TEXT_EXTS|DOCX_EXTS
VISUAL=IMAGE_EXTS|PDF_EXTS
PREFILL_FIELDS={'author','doc_type','pub_year','publisher','source_archive','identifier'}


def prefill_metadata(value):
    if not isinstance(value,dict) or set(value)-PREFILL_FIELDS-{'tags'}:raise ModelError('预填元数据字段无效。')
    result={}
    for key,item in value.items():
        if key=='tags':
            if not isinstance(item,list) or len(item)>100 or any(not isinstance(tag,str) or not tag.strip() or len(tag)>100 or '\0' in tag for tag in item):
                raise ModelError('标签最多 100 个，每个标签限 100 字符。')
            result[key]=list(dict.fromkeys(tag.strip() for tag in item))
        elif not isinstance(item,str) or len(item)>2000 or '\0' in item:raise ModelError('预填元数据格式无效。')
        elif item.strip():result[key]=item.strip()
    return result


def _plan(service,id,generation):
    root=service._library(generation);plan=service._plans.get(id)
    if not plan or plan['generation']!=generation:raise ModelError('预检已失效，请重新检查来源。')
    return root,plan


def files(service,plan_id,generation,unit_id,offset=0):
    _,plan=_plan(service,plan_id,generation)
    if type(offset) is not int or offset<0:raise ModelError('原件分页无效。')
    unit=next((unit for unit in plan['units'] if unit['id']==unit_id),None)
    if unit is None:raise ModelError('预检文献不存在。')
    rows=[{'id':file.source_id,'name':file.path.name,'relative':file.relative,'format':file.path.suffix.lower(),
           'pages':file.pages,'bytes':file.size,'status':file.status,'error':file.error}
          for file in unit['files'][offset:offset+100]]
    return {'plan_id':plan_id,'unit_id':unit_id,'total':len(unit['files']),'offset':offset,'rows':rows}


def pdf_metadata(service,plan_id,generation,unit_id,file_id=None):
    from src.ocr.pdf import PDF_IO_LOCK,pymupdf
    from src.ingest import sha256_of
    _,plan=_plan(service,plan_id,generation)
    unit=next((unit for unit in plan['units'] if unit['id']==unit_id),None)
    matched=[file for file in unit['files'] if file_id is None or file.source_id==file_id] if unit else []
    if len(matched)!=1 or matched[0].path.suffix.lower()!='.pdf':raise ModelError('请选择含单个 PDF 原件的文献。')
    item=matched[0]
    if sha256_of(item.path)!=item.digest:raise ModelError('PDF 在预检后已改变，请重新检查来源。')
    with PDF_IO_LOCK,pymupdf.open(str(item.path)) as document:
        info=document.metadata or {}
    return {key:str(info.get(key) or '').strip()[:limit] for key,limit in (('title',500),('author',2000))}


def _groups(plan,assignments):
    if not isinstance(assignments,list) or not assignments or len(assignments)>MAX_DOCUMENTS:raise ModelError(f'请选择 1–{MAX_DOCUMENTS} 篇文献。')
    by_id={unit['id']:unit for unit in plan['units']};groups={};ids=set();seen_files=set()
    for item in assignments:
        if not isinstance(item,dict) or set(item)-{'id','title','source_id','file_ids','group_id','body_source','metadata'}:raise ModelError('文献归组字段无效。')
        id=item.get('id');title=item.get('title');source=by_id.get(item.get('source_id',id));group=item.get('group_id') or id
        if not isinstance(id,str) or not 1<=len(id)<=128 or id in ids or source is None:raise ModelError('文献清单已改变或重复，请重新检查。')
        if not isinstance(title,str) or not title.strip() or len(title)>500 or re.search(r'[\x00-\x1f]',title):raise ModelError('文献题名无效。')
        if not isinstance(group,str) or not 1<=len(group)<=128:raise ModelError('文献归组无效。')
        chosen=source['files'];selection=item.get('file_ids')
        if selection is not None:
            mapping={file.source_id:file for file in chosen}
            if not isinstance(selection,list) or not selection or any(not isinstance(key,str) or key not in mapping for key in selection):raise ModelError('原件选择无效。')
            chosen=[mapping[key] for key in selection]
        if any(file.source_id in seen_files for file in chosen) or len({file.source_id for file in chosen})!=len(chosen):raise ModelError('同一原件不能重复归属到多个文献。')
        body=item.get('body_source')
        if body not in {None,'text','ocr'}:raise ModelError('正文来源无效。')
        ids.add(id);seen_files.update(file.source_id for file in chosen)
        target=groups.setdefault(group,{'id':group,'title':title.strip(),'files':[],'assignment_ids':[],'body_source':body,'independent':True})
        if target['title']!=title.strip() or target['body_source']!=body:raise ModelError('合并文献须使用相同题名和正文来源。')
        if 'metadata' in item:
            fields=prefill_metadata(item['metadata'])
            if 'metadata' in target and fields!=target['metadata']:raise ModelError('同一文献归组的预填字段须一致。')
            target['metadata']=fields
        target['files'].extend(replace(file,relative=f"source-{len(target['assignment_ids'])}/{index}-{file.path.name}") for index,file in enumerate(chosen))
        target['assignment_ids'].append(id)
    return list(groups.values())


def _profile(service,engine,processing,needs_ocr):
    profile=service._processing(engine,processing,needs_ocr=needs_ocr)
    if is_snapshot(profile):return profile
    if profile is not None:raise ModelError('新文献任务请使用已保存的模型服务配置。')
    from src.model_access.business import default_ingestion_config
    config=default_ingestion_config();config['parser']['enabled']=False;config['embedding']['enabled']=False
    return {'version':1,'config':config,'services':{},'effective':{}}


def _evaluate(service,root,group,engine,processing,hashes,profiles):
    from src.ingest import sha256_of
    reasons=[];files=group['files'];body=group.get('body_source');formats={file.path.suffix.lower() for file in files}
    if not files:reasons.append('文献没有原件。')
    failed=[file.path.name for file in files if file.status=='error']
    if failed:reasons.append(f'原件读取失败，请修正或拆分后重试。读取失败项：{_file_names(failed)}')
    duplicate=[file.digest in hashes for file in files]
    if any(duplicate) and not all(duplicate):reasons.append('部分原件已在库内，请先拆分重复原件，避免正文归属冲突。')
    text=bool(formats&TEXT);visual=bool(formats&VISUAL)
    if engine!='store' and text and visual and body is None:reasons.append('同时包含文字稿和扫描件，请选择正文来源。')
    if body=='text' and not text or body=='ocr' and not visual:reasons.append('所选正文来源没有对应原件。')
    chosen=[file for file in files if body!='ocr' or file.path.suffix.lower() not in TEXT]
    if body=='text':chosen=[file for file in files if file.path.suffix.lower() in TEXT]
    group['body_hashes']=[file.digest for file in chosen]
    need=engine!='store' and (body=='ocr' or visual and not text)
    route='store' if engine=='store' else 'ocr' if need else 'text'
    for file in files:
        try:
            metadata=file.path.stat()
            if not file.path.is_file() or metadata.st_size!=file.size or file.mtime_ns and metadata.st_mtime_ns!=file.mtime_ns:
                reasons.append(f'{file.path.name}：来源在预检后改变，请重新检查。')
        except OSError:reasons.append(f'{file.path.name}：来源已不可读取。')
    profile=None
    if not all(duplicate):
        try:
            if engine!='store' and any(file.status=='unsupported' for file in files):raise ModelError('存在不支持的正文格式，请选择仅保存原件或拆分。')
            if need not in profiles:
                try:profiles[need]=(_profile(service,engine,processing,need),None)
                except (ValueError,KeyError,TypeError) as exc:profiles[need]=(None,str(exc))
            profile,error=profiles[need]
            if error:raise ModelError(error)
            service._validate_engine(engine,[group],profile)
            validate_source_ranges(profile,[{'name':file.path.name,'pages':file.pages,'status':file.status} for file in chosen])
        except (ValueError,KeyError,TypeError) as exc:reasons.append(str(exc))
    status='duplicate' if duplicate and all(duplicate) else 'blocked' if reasons else 'ready'
    return {'status':status,'reasons':list(dict.fromkeys(reasons)),'route':route,'profile':profile}


def _revision(plan,assignments,engine,processing):
    # Binding only to the draft, not transient network or running-job progress.
    body={'plan_id':plan['id'],'assignments':assignments,'engine':engine,'processing':processing}
    return hashlib.sha256(json.dumps(body,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def _file_names(names):
    return '、'.join(names[:3])+(f' 等 {len(names)} 件' if len(names)>3 else '')


def _check_conflicts(files,state,labels,seen,existing,reserved):
    current={}
    for file in files:
        digest=file.digest
        label=labels[file.source_id]
        if state['status']=='ready':
            if digest in current or digest in seen:
                other=current.get(digest) or seen[digest]
                state.update(status='blocked',reasons=[f'同一批次中「{label}」与「{other}」内容重复，请移除重复项或按文件拆篇。'])
            elif digest in reserved:
                state.update(status='blocked',reasons=[f'已有未完成任务正在处理与「{label}」相同的原件，请先管理原任务。'])
        if digest:current[digest]=label
    duplicates=[name for digest,name in current.items() if digest in existing]
    if duplicates:
        names=_file_names(duplicates)
        if state['status']=='duplicate':
            if len({existing[digest] for digest in current})>1:
                state.update(status='blocked',reasons=[f'重复原件已分属不同文献，请分别打开原文献或调整归组。重复项：{names}'])
            else:
                state['reasons']=[f'原件已在库中：{names}']
        else:
            state['reasons'].append(f'库内重复项：{names}')
    if state['status']=='ready':seen.update(current)


def _review(service,plan_id,generation,assignments,engine,processing):
    root,plan=_plan(service,plan_id,generation);groups=_groups(plan,assignments)
    with closing(connect(root/LIB_DB_NAME)) as conn:
        queued_bytes = pending_imports(conn)
        existing={row[0]:row[1] for row in conn.execute('SELECT content_hash,document_id FROM files')};hashes=set(existing)
        titles={row[0] for row in conn.execute('SELECT title FROM documents')}
        reserved={row[0] for row in conn.execute("""SELECT DISTINCT source.value FROM pending_jobs h JOIN jobs ON jobs.id=h.job_id,
            json_each(CASE WHEN json_valid(jobs.params) THEN jobs.params ELSE '{}' END,'$.source_hashes') AS source
            WHERE h.status IN ('pending','running') AND h.kind IN ('ingest','reocr','embed')""")}
    # _groups rewrites relative paths for private staging, so use the original
    # plan for feedback. Never show the library's staging path or absolute path.
    labels={file.source_id: (unit['_source_path'].name+'/'+Path(file.relative).as_posix()
            if unit.get('source_label') else file.path.name)
            for unit in plan['units'] for file in unit['files']}
    evaluated=[];seen={};profiles={}
    for group in groups:
        # The desktop sends "store" with a business config when both cloud
        # switches are off. Keep explicitly stored originals (no config) and
        # loose attachments separate from local PDF text extraction.
        config=processing.get('ingestion') if isinstance(processing,dict) else None
        local_pdf=(engine=='store' and isinstance(config,dict)
                   and all(isinstance(config.get(role),dict) and config[role].get('enabled') is False
                           for role in ('parser','embedding'))
                   and any(file.path.suffix.lower() in PDF_EXTS for file in group['files']))
        selected_engine='profile' if local_pdf else engine
        state=_evaluate(service,root,group,selected_engine,processing,hashes,profiles)
        state['engine']=selected_engine
        _check_conflicts(group['files'],state,labels,seen,existing,reserved)
        evaluated.append((group,state))
    admitted = [(file, state['route']) for group, state in evaluated if state['status'] == 'ready'
                for file in group['files']]
    space = import_plan(root, originals=sum(file.size for file, _ in admitted),
                        text_bytes=sum(file.size for file, route in admitted
                                       if route == 'text' and file.path.suffix.lower() in TEXT_EXTS),
                        pages=sum(file.pages or 0 for file, route in admitted if route != 'store'),
                        reserved=queued_bytes)
    problem = space_error(space)
    if problem:
        for _,state in evaluated:
            if state['status']=='ready':state.update(status='blocked',reasons=[problem])
    rows=[]
    for group,state in evaluated:
        for id in group['assignment_ids']:
            rows.append({'id':id,'group_id':group['id'],'title':group['title'],'files':len(group['files']),
                'pages':sum(file.pages for file in group['files']),'bytes':sum(file.size for file in group['files']),
                'formats':sorted({file.path.suffix.lower() for file in group['files']}),
                'needs_ocr':state['route']=='ocr','existing_title':group['title'] in titles,'duplicate':sum(file.digest in hashes for file in group['files']),
                'unsupported':sum(file.status=='unsupported' for file in group['files']),'errors':[],
                'body_source':group.get('body_source'),'requires_body_source':bool({file.path.suffix.lower() for file in group['files']}&TEXT and {file.path.suffix.lower() for file in group['files']}&VISUAL),
                **({'document_id':existing[group['files'][0].digest]} if state['status']=='duplicate' and group['files'] else {}),
                **{key:state[key] for key in ('status','reasons','route')}})
    result={'plan_id':plan_id,'generation':generation,'revision':_revision(plan,assignments,engine,processing),'total':len(rows),
        'space':space,'queued_original_bytes':queued_bytes,
        'ready_count':sum(state['status']=='ready' for _,state in evaluated),
        'blocked_count':sum(state['status']=='blocked' for _,state in evaluated),
        'duplicate_count':sum(state['status']=='duplicate' for _,state in evaluated),'units':rows}
    ready=[(group,state) for group,state in evaluated if state['status']=='ready']
    if ready and all(state['route']=='text' for _,state in ready):
        with closing(connect(root/LIB_DB_NAME)) as conn:
            count,mean=conn.execute("""SELECT count(*),avg(elapsed_ms) FROM (SELECT elapsed_ms FROM ingest_log
                WHERE action='ingest' AND engine='text-import' AND elapsed_ms>0 AND detail LIKE 'page % done'
                ORDER BY id DESC LIMIT 100)""").fetchone()
        if count>=5:
            pages=sum(file.pages for group,_ in ready for file in group['files'] if file.path.suffix.lower() in TEXT)
            if pages:result['estimated_body_seconds']=mean*pages/1000
    if '_local_text' in plan:
        with closing(connect(root/LIB_DB_NAME)) as conn:
            result['usage'] = ocr_usage.review_usage(conn, evaluated, plan['_local_text'])
        from src.business_pipeline import estimate_new_embedding
        estimate = estimate_new_embedding(ready, plan.get('_vector_lengths', {}))
        if estimate is not None:
            result['usage']['embedding'] = estimate
    else:
        ocr_usage.review_usage(None, evaluated, {})
    return root,result,evaluated


def review(service,plan_id,generation,assignments,engine,processing=None,offset=0,limit=50):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:raise ModelError('文献检查分页无效。')
    _,plan=_plan(service,plan_id,generation);key=_revision(plan,assignments,engine,processing)
    cached=plan.get('_review_cache')
    if offset and cached and cached['revision']==key:result=cached
    else:
        _,result,_=_review(service,plan_id,generation,assignments,engine,processing)
        plan['_review_cache']=result
    return result|{'offset':offset,'units':result['units'][offset:offset+limit]}


def _encode(value):return json.dumps(value,ensure_ascii=False,allow_nan=False)


def _request_digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def existing_submission(service,generation,submission_id,request_digest):
    receipt=submission(service,generation,submission_id)
    if receipt is not None:
        root=service._library(generation)
        with closing(connect(root/LIB_DB_NAME)) as conn:
            row=conn.execute("SELECT params FROM jobs WHERE kind='gui-submission' AND engine=? ORDER BY id DESC LIMIT 1",(submission_id,)).fetchone()
        if json.loads(row[0]).get('request_digest')!=request_digest:raise ModelError('此提交编号已经用于不同的文献或设置，请重新提交。')
    return receipt


def _file_rows(unit):
    return [{'id':file.task_file_id,'name':file.path.name,'title':unit['title'],'digest':file.digest,
        'bytes':file.size,'bytes_done':0,'total':file.pages,'completed':0,'state':'pending','phase':'queued','file_id':None}
        for file in unit['files']]


def _serialize_unit(unit):
    return {key:copy.deepcopy(value) for key,value in unit.items() if key!='files'}|{
        'files':[asdict(file)|{'path':str(file.path)} for file in unit['files']]}


def _decode_unit(value):
    from .desktop_service import SourceFile
    return {key:value for key,value in value.items() if key!='files'}|{
        'files':[SourceFile(**(file|{'path':Path(file['path'])})) for file in value['files']]}


def _load(root,job_id):
    with closing(connect(root/LIB_DB_NAME)) as conn:
        row=conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
    if row is None:raise ModelError('文献任务不存在。')
    return dict(row),json.loads(row['params'])


def _schedule(service,root,generation,entries):
    def spec(job_id,params):
        task_id=params['task_id']
        def describe():return _load(root,job_id)[1].get('file_progress',[])
        def run(context,cancel):
            _,current=_load(root,job_id)
            if current.get('operation_kind') in {'reocr','embed'} or not current.get('document_manifest'):
                from .business_actions import run_accepted
                return run_accepted(service,root,job_id,current,context,cancel)
            unit=_decode_unit(current['document_manifest'])
            if current.get('resume_of'):
                # A different import may have registered the same bytes while
                # this retry waited for its slot. Never adopt its document.
                from .recoverable_tasks import _check_sources
                from src.jobs import finish_job
                try:
                    with closing(connect(root/LIB_DB_NAME)) as conn:
                        conn.execute('BEGIN')
                        registered=_check_sources(conn,root,job_id,current,current['source_hashes'])
                except (ModelError, ValueError, OSError, KeyError, TypeError, AttributeError):
                    finish_job(root,job_id,'failed',note='恢复前原件或归属已改变，未处理其他文献。')
                    raise ModelError('恢复前原件或归属已改变，请核对后重新建立任务。') from None
                docs={row['document_id'] for row in registered}
                unit['registered_hashes']=[row['content_hash'] for row in registered]
                if docs:unit['document_id']=next(iter(docs))
                for row in registered:
                    record=next((value for value in context.snapshot().files if value['digest']==row['content_hash']),None)
                    if record:context.file_update(record['id'],file_id=row['id'],document_id=row['document_id'],bytes_done=record['bytes'])
            return service._import(root,[unit],current['engine'],context,cancel,current['model_business'],accepted_job_id=job_id)
        def cancelled(_,conn=None):
            from src.jobs import finish_job
            finish_job(root,job_id,'cancelled',note='排队期间取消，原件尚未处理；受理快照与历史保留。',connection=conn)
        parser=(params.get('model_business') or {}).get('services',{}).get('parser')
        group=(generation,params['submission_id'],parser['id'],parser.get('revision')) if parser else None
        return {'task_id':task_id,'job_id':job_id,'kind':params.get('operation_kind','ingest'),'generation':generation,
            'ocr_group':group,'recovering':bool(params.get('resume_of')),
            'title':params['titles'][0],'logical_task_id':params.get('logical_task_id',task_id),'submission_id':params['submission_id'],
            'document_id':(params.get('doc_ids') or [None])[0],
            'file_count':len(params['file_progress']),'runner':run,'describe':describe,'on_cancel_pending':cancelled}
    return service.tasks.start_durable_batch([spec(id,params) for id,params in entries])


def _compact(snapshot):
    result=snapshot.json();result['files']=[];result['logs']=[];result['result']=None
    return result


def submission(service,generation,submission_id):
    root=service._library(generation)
    if not isinstance(submission_id,str) or not TOKEN.fullmatch(submission_id):raise ModelError('提交编号无效。')
    with closing(connect(root/LIB_DB_NAME)) as conn:
        row=conn.execute("SELECT params FROM jobs WHERE kind='gui-submission' AND engine=? ORDER BY id DESC LIMIT 1",(submission_id,)).fetchone()
    if row is None:return None
    return json.loads(row[0])['receipt']


def submit(service,plan_id,generation,revision,assignments,engine,processing,submission_id,*,context=None):
    with service._submission_lock, admission_lock(service,context):
        request_digest=_request_digest({'plan_id':plan_id,'revision':revision,'assignments':assignments,'engine':engine,'processing':processing})
        existing=existing_submission(service,generation,submission_id,request_digest)
        if existing is not None:return existing
        root,result,evaluated=_review(service,plan_id,generation,assignments,engine,processing)
        if revision!=result['revision']:raise ModelError('文献清单或业务设置已改变，请重新检查后提交。')
        entries=[];rejected=[];accepted_ids=[]
        for unit,state in evaluated:
            if state['status']!='ready':
                rejected.extend({'id':id,'reason':'；'.join(state['reasons']) or '原件已在库内，请打开文献或执行补处理。'} for id in unit['assignment_ids']);continue
            unit=unit|{'files':[replace(file,task_file_id=uuid.uuid4().hex) for file in unit['files']]}
            id=uuid.uuid4().hex
            params={'source':'electron','scope':'selected','engine':state['engine'],'task_id':id,'logical_task_id':id,
                'submission_id':submission_id,'titles':[unit['title']],'source_hashes':[file.digest for file in unit['files']],
                'body_hashes':unit['body_hashes'],'model_business':state['profile'],'document_manifest':_serialize_unit(unit),
                'file_progress':_file_rows(unit),'task_progress':{'intent':'run'},
                'ocr_estimate':state.get('ocr_estimate')}
            entries.append(params);accepted_ids.extend(unit['assignment_ids'])
        return persist(service,generation,'ingest',submission_id,request_digest,entries,
                       accepted_ids,rejected,context=context)


def documents(service,generation,offset=0,limit=50,query='',status='all',submission_id=None):
    from .recoverable_tasks import _params,_safe_error,history_note
    root=service._library(generation)
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100 or not isinstance(query,str) or len(query)>500 or status not in {'all','pending','running','paused','attention'}:
        raise ModelError('文献任务查询条件无效。')
    live=service.tasks.list(all_records=True);by_task={row['job_id']:row for row in live['rows'] if row.get('job_id') and row.get('library_generation')==generation}
    with closing(connect(root/LIB_DB_NAME)) as conn:
        clause=' WHERE h.submission_id=?' if submission_id is not None else ''
        records=[dict(row) for row in conn.execute("""
            SELECT h.job_id AS id,h.kind,h.status,j.note,h.summary AS params
            FROM pending_jobs h JOIN jobs j ON j.id=h.job_id
            """+clause+" ORDER BY h.job_id DESC", (submission_id,) if clause else ())]
    output=[];counts={key:0 for key in ('all','pending','running','paused','attention')}
    for row in records:
        params=_params(row);marker=params.get('task_progress') or {}
        task=by_task.get(row['id'])
        title=('、'.join(str(value) for value in (params.get('titles') or [])[:3])
               or (task.get('title') if task else None)
               or {'reocr':'补 OCR','embed':'补向量'}.get(row['kind'],'文献任务'))
        if query.casefold() not in title.casefold():continue
        if task and task['state'] in service.tasks.TERMINAL:
            if task['state'] in {'done','cancelled'}:continue
        if task is None:
            intent=marker.get('intent');state='paused' if intent=='pause' else 'interrupted' if row['status'] in {'pending','running'} else row['status']
            task={'task_id':params.get('task_id') or f"job-{row['id']}",'logical_task_id':params.get('logical_task_id'),
                'submission_id':params.get('submission_id'),'job_id':row['id'],'document_id':(params.get('doc_ids') or [None])[0],
                'state':state,'phase':state,'sequence':0,'completed':0,'total':0,'title':title,'kind':row['kind'],
                'message':'已暂停；继续时核对原任务并恢复。' if state=='paused' else '上次会话中断，等待明确恢复。' if state=='interrupted' else '任务未完成，成功成果已保留。',
                'error':_safe_error(row.get('note')),'session_id':live['session_id'],'library_generation':generation,
                'files':[],'file_count':params.get('file_count',0),'pausable':True}
        else:task=task|{'title':title}
        category='pending' if task['state']=='pending' else 'paused' if task['state'] in {'paused','pausing'} else 'running' if task['state'] in {'running','stopping'} else 'attention'
        counts['all']+=1;counts[category]+=1
        if status=='all' or status==category:output.append(task)
    page=output[offset:offset+limit]
    problems={task['job_id']:task for task in page if task['state'] in {'failed','partial','interrupted'}
              or task['state']=='paused' and task['job_id'] not in by_task}
    if problems:
        from .recoverable_tasks import recovery_scope
        marks=','.join('?' for _ in problems)
        with closing(connect(root/LIB_DB_NAME)) as conn:
            for record in conn.execute(f'SELECT id,params,note FROM jobs WHERE id IN ({marks})',tuple(problems)):
                task=problems[record['id']];params=_params(record)
                task['requires_recovery']=True
                try:
                    recovery_scope(conn,root,record['id'],params)
                    task['retryable']=True
                except (ModelError,TypeError,ValueError) as exc:
                    task.update(retryable=False,retry_blocked_reason=str(exc))
                files=[row for row in params.get('file_progress',[]) if isinstance(row,dict)]
                task['missing_pages']=sum(row.get('ocr_missing',0) for row in files)
                live_error=task.get('error') if record['id'] in by_task else None
                ocr_error=next((row['ocr_error'] for row in files if row.get('ocr_error')),None)
                task['error']=_safe_error(live_error or ocr_error or history_note(record['note'],files))
                chunks=any(row.get('unit')=='chunk' for row in files)
                measured=[row for row in files if row.get('unit')==('chunk' if chunks else 'page')]
                if measured:
                    task.update(progress_unit='chunk' if chunks else 'page',
                        completed=sum(row.get('completed',0) for row in measured),total=sum(row.get('total',0) for row in measured))
    return {'generation':generation,'total':len(output),'offset':offset,'rows':page,
        'counts':counts,'session_id':live['session_id'],'sequence':live['sequence']}


def _find_task(service,task_id):
    from .recoverable_tasks import _params
    if service.root is None:raise ModelError('文献任务不存在。')
    with closing(connect(service.root/LIB_DB_NAME)) as conn:
        numeric=task_id[4:] if isinstance(task_id,str) and task_id.startswith('job-') else None
        row=conn.execute("""SELECT j.* FROM job_history h JOIN jobs j ON j.id=h.job_id
            WHERE h.kind IN ('ingest','reocr','embed','attach') AND j.archived_at IS NULL
            AND (h.task_id=? OR h.job_id=?) ORDER BY h.job_id DESC LIMIT 1""",(task_id,numeric)).fetchone()
    if row is not None:return dict(row),_params(row)
    raise ModelError('文献任务不存在。')


def task_snapshot(service,task_id,offset=0):
    try:return service.tasks.get(task_id).json(offset)
    except ValueError:pass
    row,params=_find_task(service,task_id)
    page=documents(service,service.generation,limit=100)
    snapshot=next((value for value in page['rows'] if value['task_id']==task_id),None)
    if snapshot is None:
        # Direct lookup remains available even outside the first list page.
        snapshot={'task_id':task_id,'job_id':row['id'],'logical_task_id':params.get('logical_task_id'),
            'submission_id':params.get('submission_id'),'title':'、'.join(params.get('titles') or []),'kind':row['kind'],
            'state':'interrupted' if row['status'] in {'pending','running'} else row['status'],'phase':'interrupted',
            'sequence':0,'completed':0,'total':0,'message':'等待明确恢复','library_generation':service.generation,
            'session_id':service.tasks._session_id,'pausable':True}
    rows=params.get('file_progress') or []
    return snapshot|{'files':rows[offset:offset+100],'file_count':len(rows),'file_offset':offset}


def task_control(service,action,task_id,file_id=None,*,persist=None):
    root=service.root
    generation=service.generation
    try:
        live=service.tasks.get(task_id)
    except ValueError:
        row,params=_find_task(service,task_id)
        if file_id is not None:raise ModelError('中断任务请先恢复文献任务，再控制原件。')
        if action=='resume':return service.retry_import(service.generation,row['id'],{'mode':'snapshot','remote_confirmed':True})
        if action=='cancel':
            service.dismiss_import(service.generation,row['id'])
            return task_snapshot(service,task_id)|{'state':'cancelled','phase':'cancelled','message':'已取消后续处理，历史与成果保留。'}
        result=task_snapshot(service,task_id)|{'state':'paused','phase':'paused','message':'已暂停，等待明确继续。'}
    else:
        if live.library_generation and live.library_generation!=generation:
            raise ModelError('任务属于其他资料库。')
        if action=='cancel':result=service.tasks.cancel(task_id,file_id,persist=persist).json()
        else:result={'pause':service.tasks.pause,'resume':service.tasks.resume_task}[action](task_id,file_id).json()
    if root is not None and result.get('job_id') and not file_id:
        from src.jobs import update_job_params
        def set_intent(params):
            params.setdefault('task_progress',{})['intent']={'pause':'pause','resume':'run','cancel':'cancel'}[action]
        def save():update_job_params(root,result['job_id'],set_intent)
        if persist is None:save()
        elif not persist(save):result['intent_pending']=True
    return result


def manifest_child(job,params,snapshot,mode):
    task_id=uuid.uuid4().hex;child=copy.deepcopy(params)
    marker=child.setdefault('task_progress',{});marker.update(intent='run',parent_job_id=job,retry_mode=mode,dismissed=False,interrupted=False)
    marker.setdefault('lineage_id',job)
    child.update(task_id=task_id,resume_of=job,model_business=snapshot)
    unit=_decode_unit(child['document_manifest'])
    child['file_progress']=_file_rows(unit)
    return child


def retry_manifest(service,generation,job,params,snapshot,mode):
    """Explicitly recover a pre-copy/partially registered document manifest."""
    root=service._library(generation)
    child=manifest_child(job,params,snapshot,mode)
    with library_lock(root,timeout=60),closing(connect(root/LIB_DB_NAME)) as conn,conn:
        _ensure_retryable(conn,job)
        id=conn.execute("INSERT INTO jobs(kind,status,engine,params) VALUES('ingest','pending','model-services-v3',?)",(_encode(child),)).lastrowid
    scheduled=_schedule(service,root,generation,[(id,child)])
    return scheduled[0].json()


def _ensure_retryable(conn,job):
    if not conn.execute("SELECT 1 FROM pending_jobs WHERE job_id=?", (job,)).fetchone():
        raise ModelError('原任务已结束或已有新的恢复记录，请刷新任务历史。')


def registered_child(root,job,params,snapshot,mode,lineage):
    """A supplemental operation resumes only its role, not the import switches."""
    from src.edition_scope import adopted
    task_id=uuid.uuid4().hex;child=copy.deepcopy(params)
    child.update(task_id=task_id,resume_of=job,model_business=snapshot)
    child.setdefault('logical_task_id',params.get('task_id') or task_id)
    child.setdefault('submission_id',uuid.uuid4().hex)
    if 'ocr_targets' in child:
        rerun_key=params['model_business']['rerun_key']
        child['model_business']=dict(snapshot,rerun_key=rerun_key)
        with closing(connect(root/LIB_DB_NAME)) as conn:
            done=conn.execute("""SELECT p.uuid FROM page_ocr_attempts a JOIN pages p ON p.id=a.page_id
                JOIN jobs j ON j.id=a.job_id WHERE a.status='done' AND json_extract(
                CASE WHEN json_valid(j.params) THEN j.params ELSE '{}' END,'$.model_business.rerun_key')=?""",(rerun_key,))
            for row in done:child['ocr_targets'].pop(row[0],None)
    marker=child.setdefault('task_progress',{})
    marker.update(lineage_id=lineage,intent='run',parent_job_id=job,retry_mode=mode,dismissed=False,interrupted=False)
    hashes=child.get('body_hashes') or child['source_hashes']
    with closing(connect(root/LIB_DB_NAME)) as conn:
        rows=conn.execute(f"""SELECT f.*,d.title FROM files f JOIN documents d ON d.id=f.document_id
            WHERE f.content_hash IN (SELECT value FROM json_each(?)) AND f.role!='attachment'
            AND EXISTS(SELECT 1 FROM {adopted(conn,'pages')} p
                WHERE p.document_id=f.document_id AND p.source_file_id=f.id)
            ORDER BY f.document_id,f.id""",(_encode(hashes),)).fetchall()
    docs={row['document_id'] for row in rows}
    if (not rows or len(docs)!=1 or {row['content_hash'] for row in rows}!=set(hashes)
            or params.get('doc_ids') and docs!=set(params['doc_ids'])):
        raise ModelError('补处理任务的正文原件归属已改变，请重新选择文献。')
    child['source_hashes']=[row['content_hash'] for row in rows];child['doc_ids']=list(docs);child['titles']=[rows[0]['title']]
    child['file_progress']=[{'id':uuid.uuid4().hex,'name':Path(row['file_path']).name,'title':row['title'],
        'digest':row['content_hash'],'file_id':row['id'],'document_id':row['document_id'],
        'bytes':(root/row['file_path']).stat().st_size,'bytes_done':(root/row['file_path']).stat().st_size,
        'completed':0,'total':0,'failed':0,'state':'pending','phase':'queued'} for row in rows]
    _check_recovery_pages(root, snapshot, rows, child.get('operation_kind'))
    return child


def _check_recovery_pages(root, snapshot, rows, operation):
    from src.business_pipeline import embedding_scope, validate_embedding_pages, validate_library_ranges
    ids = [row['id'] for row in rows]
    if operation == 'embed':
        with closing(connect(root / LIB_DB_NAME)) as conn:
            validate_embedding_pages(conn, ids, embedding_scope(snapshot))
    else:
        validate_library_ranges(root, snapshot, ids)


def retry_registered_action(service,generation,job,params,snapshot,mode,lineage):
    from src.business_pipeline import bind_index
    root=service._library(generation)
    child=registered_child(root,job,params,snapshot,mode,lineage)
    with library_lock(root,timeout=60),closing(connect(root/LIB_DB_NAME)) as conn,conn:
        _ensure_retryable(conn,job)
        id=conn.execute("INSERT INTO jobs(kind,status,engine,params) VALUES(?,'pending','model-services-v3',?)",(child['operation_kind'],_encode(child))).lastrowid
        if mode=='current' and child['operation_kind']=='embed':bind_index(conn,snapshot)
    return _schedule(service,root,generation,[(id,child)])[0].json()


def split_registered_retry(service,generation,parent,params,snapshot,mode):
    """Explicit old-batch recovery creates one independent lineage per document."""
    from .desktop_service import SourceFile
    from src.edition_scope import adopted
    root=service._library(generation);hashes=params['source_hashes']
    with closing(connect(root/LIB_DB_NAME)) as conn:
        rows=conn.execute('SELECT f.*,d.title FROM files f JOIN documents d ON d.id=f.document_id WHERE content_hash IN (SELECT value FROM json_each(?)) ORDER BY f.document_id,f.id',(_encode(hashes),)).fetchall()
        counts={row['id']:conn.execute(f"SELECT COUNT(*) FROM {adopted(conn,'pages')} WHERE document_id=? AND source_file_id=?",(row['document_id'],row['id'])).fetchone()[0] for row in rows}
    groups={}
    for row in rows:groups.setdefault(row['document_id'],[]).append(row)
    if len(groups)<2:return None
    if {row['content_hash'] for row in rows}!=set(hashes):raise ModelError('旧批次部分原件尚未登记，不能安全拆分；请按原件建立独立任务。')
    if params.get('task_progress',{}).get('split_children'):raise ModelError('原批次已经拆分，请在任务进程中逐篇继续，避免重复建立任务。')
    entries=[];submission_id=uuid.uuid4().hex
    for did,members in groups.items():
        _check_recovery_pages(root,snapshot,members,params.get('operation_kind'))
        task_id=uuid.uuid4().hex
        unit={'id':uuid.uuid4().hex,'title':members[0]['title'],'independent':True,'body_hashes':[row['content_hash'] for row in members if row['role']!='attachment'],
            'files':[SourceFile(root/row['file_path'],f"source-{index}/{Path(row['file_path']).name}",row['content_hash'],counts[row['id']],
                (root/row['file_path']).stat().st_size,'new',task_file_id=uuid.uuid4().hex) for index,row in enumerate(members)]}
        child={'source':'electron','scope':'resume','engine':'profile','operation_kind':params.get('operation_kind','ingest'),
            'resume_of':parent,'task_id':task_id,'logical_task_id':task_id,'submission_id':submission_id,'doc_ids':[did],
            'titles':[unit['title']],'source_hashes':[row['content_hash'] for row in members],'body_hashes':unit['body_hashes'],
            'document_manifest':_serialize_unit(unit),'file_progress':_file_rows(unit),'model_business':copy.deepcopy(snapshot),
            'task_progress':{'intent':'run','split_parent_id':parent,'parent_job_id':parent,'retry_mode':mode}}
        if child['operation_kind'] in {'reocr','embed'}:
            member_by_hash={row['content_hash']:row for row in members}
            child['file_progress']=[record|{'file_id':member_by_hash[record['digest']]['id'],'document_id':did,'bytes_done':record['bytes']}
                for record in child['file_progress'] if member_by_hash[record['digest']]['role']!='attachment' and counts[member_by_hash[record['digest']]['id']]>0]
        entries.append((None,child))
    with library_lock(root,timeout=60),closing(connect(root/LIB_DB_NAME)) as conn,conn:
        committed=[]
        for _,child in entries:
            id=conn.execute("INSERT INTO jobs(kind,status,engine,params) VALUES(?,'pending','model-services-v3',?)",(child['operation_kind'],_encode(child))).lastrowid
            child['task_progress']['lineage_id']=id
            conn.execute('UPDATE jobs SET params=? WHERE id=?',(_encode(child),id));committed.append((id,child))
        original=conn.execute('SELECT params FROM jobs WHERE id=?',(parent,)).fetchone()
        current=json.loads(original[0]);marker=current.setdefault('task_progress',{});marker['dismissed']=True
        marker['split_children']=[id for id,_ in committed]
        conn.execute('UPDATE jobs SET params=? WHERE id=?',(_encode(current),parent))
    scheduled=_schedule(service,root,generation,committed)
    return scheduled[0].json()|{'split_task_count':len(scheduled),'spawned_tasks':[_compact(value) for value in scheduled[:50]]}


def preserve_shutdown(service,job_ids):
    """A host exit interrupts work; it is not a user dismissal or cancellation."""
    if service.root is None or not job_ids:return
    from src.jobs import job_write
    with job_write(service.root) as conn:
        for job_id in job_ids:
            row=conn.execute('SELECT status,params FROM jobs WHERE id=?',(job_id,)).fetchone()
            if row is None or row['status'] not in {'cancelled','pending','running'}:continue
            params=json.loads(row['params'] or '{}');marker=params.setdefault('task_progress',{})
            if marker.get('intent')=='cancel':continue
            marker['interrupted']=True
            conn.execute("UPDATE jobs SET status='pending',finished_at=NULL,params=? WHERE id=?",(_encode(params),job_id))
