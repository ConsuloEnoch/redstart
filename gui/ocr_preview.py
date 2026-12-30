"""Local OCR planning. Never create an inference client, a database job or a request."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import time
import uuid

from src.chunk_index import page_range
from src.ingest import PDF_EXTS, IMAGE_EXTS
from src.model_access.business import resolve_ingestion_config
from src.model_access.contracts import ModelError, ProcessingCancelled
from src.model_access.parser_jobs import (digest_json, matching_requests, page_groups, pdf_upload_plan, service_semantics,
                                         snapshot_recipe, unresolved_pages)
from src.ocr_usage import seconds_per_page
from .admission import MAX_DOCUMENTS, windows
from .catalogue_actions import checked_ids, processing_sources
from .desktop_service import readonly
from .ocr_planning import policy_for, source_selection, validate_scope
from .reader_service import _changes


def _epoch(service, root):
    return _changes(service, root)['token']


def pending(service, generation, ids, *, cancel=None):
    """Quick filter on the adopted edition, independent of any service choice."""
    root = service._library(generation)
    ids = checked_ids(ids, maximum=512)
    before = _epoch(service, root)
    with readonly(root,cancel=cancel) as conn:
        rows = conn.execute("""SELECT p.document_id,count(*),sum(p.ocr_status='failed')
            FROM document_versions v JOIN main.pages p ON p.version_id=v.id AND p.document_id=v.document_id
            JOIN files f ON f.id=p.source_file_id AND f.document_id=p.document_id
            WHERE v.document_id IN (SELECT value FROM json_each(?)) AND v.is_adopted=1
              AND f.role!='attachment' AND f.file_ext IN (SELECT value FROM json_each(?))
              AND p.ocr_status!='done' AND coalesce(p.review_status,'')!='corrected'
            GROUP BY p.document_id""",(json.dumps(ids),json.dumps(sorted(PDF_EXTS | IMAGE_EXTS)))).fetchall()
    if root!=service._library(generation) or before!=_epoch(service,root):
        raise ModelError('核对期间资料库已改变，请重新筛选。')
    wanted={r[0] for r in rows}
    return dict(generation=generation,epoch=before,ids=[i for i in ids if i in wanted],
                pending_pages=sum(r[1] for r in rows),failed_pages=sum(r[2] for r in rows))


def _reuse(conn, source, snapshot, remote):
    """Only successful normalized results of the same effective recipe can count."""
    from src.model_access.normalizers import normalize_result
    from src.model_access.blank_pages import resolve_blank_echo
    parser=snapshot['services']['parser']
    cached=set()
    if remote and not snapshot.get('rerun_key'):
        recipe=snapshot_recipe(snapshot)
        with closing(conn.cursor()) as cursor:
            for row in matching_requests(cursor,source['digest'],parser['id'],service_semantics(parser),
                                         recipe,remote,completed_only=True):
                pages=remote.intersection(json.loads(row['source_pages_json']))
                results=json.loads(row['result_json'] or '{}')
                for page in pages:
                    if str(page) not in results:
                        continue
                    parsed=normalize_result(results[str(page)],engine=f"{parser['provider']}:{parser['model']}")
                    if resolve_blank_echo(parsed,Path(source['path']),page).status=='done':
                        cached.add(page)
    outstanding=unresolved_pages(conn,source['digest']) if remote-cached else {}
    known,unknown=set(),set()
    for number in (remote-cached).intersection(outstanding):
        row=outstanding[number]
        (known if row['remote_id'] else unknown).add(number)
    return cached,known,unknown


def _measure(conn,sources,snapshot,scope,include,check):
    from src.ocr.pdf import body_text_pages
    config=snapshot['config']['parser']
    per=snapshot['effective']['parser']['request_chunking']['pages_per_chunk']
    counts=Counter()
    for source in sources:
        check()
        rows, selected=source_selection(conn,source,snapshot,scope,include)
        if not rows:
            continue
        total=max(n for _,n in rows)
        wanted=set(page_range(config.get('page_range'), total))
        counts['selected']+=sum(n in wanted for _,n in rows)
        counts['protected']+=sum(n in wanted and p['review_status']=='corrected' and not include
                                 for p,n in rows)
        if not selected:
            continue
        numbers={n for _,n in selected}
        counts['target_pages']+=len(numbers)
        local=set()
        if (scope=='pending_only' and config.get('ocr_mode')!='force'
                and source['format'] in PDF_EXTS):
            def ordered():
                for number in sorted(numbers):
                    check()
                    yield number
            local={n for n,_ in body_text_pages(source['path'],ordered())}
        remote=numbers-local
        cached,known,unknown=_reuse(conn,source,snapshot,remote)
        fresh=remote-cached-known-unknown
        limit=per
        if fresh and source['format'] in PDF_EXTS:
            limit,_=pdf_upload_plan(snapshot['services']['parser'].get('protocol'),per,
                                    source['bytes'],total)
        counts.update(local=len(local),cached=len(cached),resumable=len(known),unknown=len(unknown),
                      planned=len(fresh),fragments=sum(1 for _ in page_groups(sorted(fresh),limit)))
    return counts


def _identity(ids,snapshot,scope,include):
    return digest_json([ids,snapshot['config']['parser'],snapshot['service_revisions'],scope,include])


def checked_preview(service,root,token,ids,snapshot,scope,include):
    if token is None:
        return None
    preview=getattr(service,'_ocr_preview',None)
    if (not preview or not isinstance(token,str) or preview['token']!=token
            or preview['epoch']!=_epoch(service,root)
            or preview['identity']!=_identity(ids,snapshot,scope,include)):
        raise ModelError('未受理，资料库或设置已改变，请重新试算。')
    return preview


def estimate(service,generation,ids,options,*,context=None,cancel=None):
    root=service._library(generation)
    ids=checked_ids(ids,maximum=MAX_DOCUMENTS)
    if not isinstance(options,dict) or set(options)-{'ingestion','service_revisions','ocr_reprocess'}:
        raise ModelError('试算仅接受 OCR 配置和处理范围。')
    options=dict(options)
    scope,include=policy_for(options,preview=True)
    snapshot=resolve_ingestion_config(options.get('ingestion'),needs_parser=True,needs_embedding=False,
                                      expected_revisions=options.get('service_revisions'))
    if not snapshot['services'].get('parser'):
        raise ModelError('请选择 OCR 服务。')
    validate_scope(snapshot,scope)
    if scope!='pending_only':
        # A new replacement deliberately bypasses any earlier successful recipe.
        snapshot['rerun_key']=uuid.uuid4().hex
    epoch=_epoch(service,root)
    counts=Counter()
    by_doc={}
    excluded=[]
    completed=0
    last=0.
    def check():
        if cancel is not None and cancel.is_set():
            raise ProcessingCancelled('已停止 OCR 试算。')
    for group in windows(ids,64):
        check()
        sources,errors=processing_sources(root,generation,group)
        with readonly(root,cancel=cancel) as conn:
            conn.execute('BEGIN')
            for did in group:
                check()
                try:
                    if did in errors:
                        raise ModelError(errors[did])
                    if not sources.get(did):
                        raise ModelError('文献没有可处理的原件。')
                    metrics=_measure(conn,sources.get(did,()),snapshot,scope,include,check)
                    counts.update(metrics)
                    if metrics['target_pages']:
                        by_doc[did]=dict(metrics)
                except ProcessingCancelled:
                    raise
                except (OSError, ValueError, RuntimeError) as exc:
                    from .recoverable_tasks import _safe_error
                    excluded.append({'id': did,'reason':_safe_error(str(exc))})
                completed+=1
                if context and (time.monotonic()-last>.15 or completed==len(ids)):
                    context.update(phase='preview',completed=completed,total=len(ids),message='正在本机核对待识别页面…')
                    last=time.monotonic()
        if service._library(generation)!=root or _epoch(service,root)!=epoch:
            raise ModelError('资料库在试算期间发生变化，请重新试算。')
    check()
    parser=snapshot['services']['parser']
    with readonly(root) as conn:
        speed=seconds_per_page(conn,parser['id'])
    # Re-read the revision after the potentially long local PDF walk.
    resolve_ingestion_config(options['ingestion'],needs_parser=True,needs_embedding=False,
                             expected_revisions=snapshot['service_revisions'])
    token=uuid.uuid4().hex
    service._ocr_preview=dict(token=token,epoch=epoch,identity=_identity(ids,snapshot,scope,include),by_doc=by_doc)
    return dict(generation=generation,token=token,model=parser['model'],eligible_documents=len(by_doc),
                skipped_documents=len(ids)-len(by_doc)-len(excluded),excluded_documents=len(excluded),
                excluded=excluded[:10],seconds=round(counts['planned']*speed) if speed is not None else None,
                **{key:counts[key] for key in ('selected','target_pages','protected','local','cached',
                                               'resumable','unknown','planned','fragments')})


def start(service,generation,ids,options):
    service._library(generation)
    def run(ctx,stop):
        return {'ocr_preview':estimate(service,generation,ids,options,context=ctx,cancel=stop.cancelled)}
    return service.tasks.start_operation('ocr-preview',run,generation=generation,lane='read',
                                         queue=True,title='试算 OCR 用量').json()
