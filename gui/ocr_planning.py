"""Select exactly the pages a catalogue OCR action may send or replace."""
from __future__ import annotations

from src.business_pipeline import _page_signature, ocr_page_locations, selected_ocr_pages
from src.ingest import PDF_EXTS, IMAGE_EXTS
from src.model_access.contracts import ModelError
from src.model_access.parser_jobs import check_unresolved, service_semantics, snapshot_recipe


def policy_for(options, *, preview=False):
    policy = options.pop('ocr_reprocess', None)
    if policy is None:
        return 'pending_only', False
    if not isinstance(policy,dict) or set(policy) - {'scope','include_corrected','confirmed'}:
        raise ModelError('重识别范围无效。')
    scope = policy.get('scope')
    include = policy.get('include_corrected',False)
    if scope not in {'pending_only','failed_only','selected_pages','all'} or type(include) is not bool:
        raise ModelError('重识别范围无效。')
    if include and (scope not in {'all','selected_pages'} or not preview and policy.get('confirmed') is not True):
        raise ModelError('覆盖已人工校对的正文须明确确认。')
    return scope, include


def validate_scope(snapshot, scope):
    expr = snapshot['config']['parser'].get('page_range')
    if scope == 'selected_pages' and not expr:
        raise ModelError('请输入要重新识别的物理页码。')
    if scope == 'all' and expr:
        raise ModelError('重新识别全部页时请清空指定页码。')


def source_selection(conn, source, snapshot, scope, include, *, check_pending=True):
    """Use the registered adopted physical map. Execution rechecks file bytes."""
    if source['format'] not in IMAGE_EXTS | PDF_EXTS:
        return [], []
    parser = snapshot['services']['parser']
    expr = snapshot['config']['parser'].get('page_range')
    rows = ocr_page_locations(conn,source['file_id'],metadata_only=scope == 'pending_only')
    selected = list(selected_ocr_pages(conn,rows,scope,include,expr))
    if selected and check_pending:
        check_unresolved(conn, source['digest'], [n for _,n in selected], service_id=parser['id'],
                         revision=service_semantics(parser),recipe=snapshot_recipe(snapshot))
    return rows, selected


def freeze_targets(conn, sources, snapshot, scope, include):
    missing = scope == 'pending_only'
    targets, selected_sources = {}, []
    for source in sources:
        _, selected = source_selection(conn,source,snapshot,scope,include)
        if not selected:
            continue
        selected_sources.append(source)
        for page, physical in selected:
            targets[page['uuid']] = ([source['file_id'], physical] if missing
                                      else [*_page_signature(page), physical])
    return selected_sources, {'missing_targets' if missing else 'ocr_targets': targets}
