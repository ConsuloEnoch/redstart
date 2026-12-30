"""CLI operations over the same saved services and recipes as the desktop UI.

Legacy profile and synthetic mock commands remain in cli.py. This module never
chooses the first service, and only prints public model data or operation counts.
"""
from __future__ import annotations

import copy
from contextlib import closing, contextmanager
import json
import sqlite3
import sys
import time
import tomllib
from pathlib import Path

from . import business_pipeline as pipeline
from .db import LIB_DB_NAME, connect
from .library_lock import library_lock
from .model_access.business import load_library_defaults, resolve_ingestion_config
from .model_access.contracts import ModelError


_NEW_OPTIONS = ('parser_model_id', 'embedding_model_id', 'ingestion_config',
                'vector_dimension', 'no_ocr', 'resume_job')


@contextmanager
def _read(library):
    uri = (Path(library) / LIB_DB_NAME).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        yield conn


def uses_business(args, operation=None):
    explicit = bool(getattr(args, 'no_ocr', False)) or any(getattr(args, key, None) is not None for key in _NEW_OPTIONS if key != 'no_ocr')
    if operation == 'embed' and (getattr(args, 'dry_run', False) or getattr(args, 'pages', None) is not None
                                  or getattr(args, 'structured', False) or getattr(args, 'segment_model_id', None)
                                  or getattr(args, 'allow_segmentation', False)):
        explicit = True
    legacy = bool(getattr(args, 'processing_profile', None) or getattr(args, 'processing_config', None))
    mock = getattr(args, 'engine', None) == 'mock' or getattr(args, 'mock', False)
    if explicit and (legacy or mock):raise ModelError('新版业务参数不能与旧 processing 配置或 mock 混用。')
    if mock:return False
    database = Path(args.library) / LIB_DB_NAME
    selected_v3 = False
    configured = False
    if database.is_file():
        with _read(args.library) as conn:
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_ingestion_defaults'").fetchone()
            if table:
                row = conn.execute('SELECT index_space_id FROM library_ingestion_defaults WHERE singleton=1').fetchone()
                configured = row is not None
                selected_v3 = bool(row and (row[0] or '').startswith('space-v3:'))
    # Retrieval must stay on the selected index, even when a legacy flag is given.
    if (operation or getattr(args, 'cmd', None)) == 'ask' and selected_v3:
        if legacy:raise ModelError('当前为文本块索引，请按本库当前索引查询，不要传旧 processing 配置。')
        return True
    return explicit or (configured and not legacy)


def _require_schema(library):
    database = Path(library) / LIB_DB_NAME
    if not database.is_file():raise ModelError(f'未找到资料库，请先运行 sk init "{library}"。')
    with _read(library) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'library_ingestion_defaults', 'text_chunk_sets', 'chunk_vectors'} <= names:
        raise ModelError(f'业务配置及文本块索引需要升级，请先运行 sk init "{library}"。')


def _merge(base, update):
    if not isinstance(update, dict):raise ModelError('业务配置必须是 TOML 表。')
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):_merge(base[key], value)
        else:base[key] = copy.deepcopy(value)
    return base


def _recipe(args, *, parser=None, embedding=None):
    with _read(args.library) as conn:
        defaults = load_library_defaults(conn)
        config = copy.deepcopy(defaults['config'])
    if embedding is True and defaults['index_config']:
        config['embedding'].update(copy.deepcopy(defaults['index_config']))
        # The selected retrieval fingerprint is not a new authorization to
        # send source text to an auxiliary model.
        config['embedding']['text_chunking'].pop('segmenter', None)
    if parser is False:
        config['parser']['page_range'] = None
    source = getattr(args, 'ingestion_config', None)
    provided_dimension = provided_budget = False
    if source:
        file = Path(source)
        try:
            if file.stat().st_size > 1024 ** 2:raise ModelError('业务 TOML 不得超过 1 MiB。')
            raw = tomllib.loads(file.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:raise ModelError(f'无法读取业务 TOML：{exc}') from None
        if 'ingestion' in raw:
            if set(raw) != {'ingestion'}:raise ModelError('业务 TOML 的 ingestion 节之外不能含服务连接或其他配置。')
            raw = raw['ingestion']
        if not isinstance(raw, dict):raise ModelError('业务配置 ingestion 必须是 TOML 表。')
        provided_dimension = isinstance(raw.get('embedding'), dict) and 'dimension' in raw['embedding']
        incoming = raw.get('embedding') or {}
        provided_budget = isinstance(incoming, dict) and 'max_input_tokens' in incoming
        if (isinstance(incoming, dict) and incoming.get('model_id')
                and incoming['model_id'] != config['embedding'].get('model_id')):
            if not provided_dimension:config['embedding'].pop('dimension', None)
            if not provided_budget:config['embedding']['max_input_tokens'] = None
        _merge(config, raw)
    if any(not isinstance(config.get(role), dict) for role in ('parser', 'embedding')):
        raise ModelError('业务配置 parser／embedding 必须是 TOML 表。')
    for key, role in (('parser_model_id', 'parser'), ('embedding_model_id', 'embedding')):
        reference = getattr(args, key, None)
        if reference is not None:
            if not isinstance(reference, str) or not reference.strip():raise ModelError('模型服务 ID 不能为空。')
            if role == 'embedding' and reference != config[role].get('model_id'):
                if not provided_dimension:config[role].pop('dimension', None)
                if not provided_budget:config[role]['max_input_tokens'] = None
            config[role].update(model_id=reference, enabled=True)
    if getattr(args, 'vector_dimension', None) is not None:config['embedding']['dimension'] = args.vector_dimension
    if getattr(args, 'embed', False):config['embedding']['enabled'] = True
    if getattr(args, 'no_ocr', False) or getattr(args, 'engine', None) == 'text':config['parser']['enabled'] = False
    if parser is not None:config['parser']['enabled'] = parser
    if embedding is not None:config['embedding']['enabled'] = embedding
    return config


def _consent(args, snapshot):
    if snapshot['services'] and not getattr(args, 'allow_remote', False) and not getattr(args, 'dry_run', False):
        raise ModelError('本次会向已选云端模型发送范围内的图片／正文，请检查范围后加 --allow-remote。')


def _output(args, value):
    # Operation summaries are useful to humans too and obey --json without banners.
    if getattr(args, 'json', False):
        from .cli_json import emit
        emit(value)
    else:
        print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


class _EmbeddingProgress:
    def __init__(self, job_id):
        self.job_id = job_id
        self.last = 0

    def embedding_progress(self, current, total, embedded, reused, failed):
        now = time.monotonic()
        if now - self.last < 1:
            return
        self.last = now
        print(f'向量任务 #{self.job_id} · 第 {current}/{total} 份原件 · 已生成 {embedded} 块，'
              f'复用 {reused} 块，失败 {failed} 块', file=sys.stderr, flush=True)


def _doc_ids(args):
    result = [args.doc] if getattr(args, 'doc', None) is not None else []
    if getattr(args,'docs',None) is not None and not all(v.strip() for v in args.docs.split(',')):
        raise ModelError('--docs 不可为空，须为逗号分隔的正整数文献 ID。')
    try:result += [int(v.strip()) for v in (getattr(args, 'docs', None) or '').split(',') if v.strip()]
    except ValueError:raise ModelError('--docs 应为逗号分隔的正整数文献 ID。') from None
    if any(v < 1 for v in result):raise ModelError('文献 ID 必须为正整数。')
    return sorted(set(result)) or None


def _files(conn, *, hashes=None, doc_ids=None, pending=False):
    where, params = [], []
    if hashes is not None:
        if not hashes:return []
        where.append('f.content_hash IN (SELECT value FROM json_each(?))');params.append(json.dumps(hashes))
    if doc_ids is not None:
        if not doc_ids:return []
        where.append('f.document_id IN (SELECT value FROM json_each(?))');params.append(json.dumps(doc_ids))
    if pending:
        from .edition_scope import adopted
        where.append(f"""f.role!='attachment' AND EXISTS (SELECT 1 FROM {adopted(conn, 'pages')} p
            WHERE p.document_id=f.document_id AND p.source_file_id=f.id AND p.ocr_status!='done')""")
    return [dict(r) for r in conn.execute('SELECT f.* FROM files f' + (' WHERE ' + ' AND '.join(where) if where else ''), params)]


def _physical(root, files):
    from .ingest import PDF_EXTS, TEXT_EXTS, DOCX_EXTS, split_text_pages, read_docx_text
    from .ocr.pdf import page_count
    result = []
    for row in files:
        file = Path(root) / row['file_path']
        if file.suffix.lower() in PDF_EXTS:count = page_count(file)
        elif file.suffix.lower() in TEXT_EXTS:count = len(split_text_pages(file.read_text(encoding='utf-8', errors='replace')))
        elif file.suffix.lower() in DOCX_EXTS:count = len(split_text_pages(read_docx_text(file)))
        else:count = 1
        result.append({'name': file.name, 'pages': count, 'status': 'new'})
    return result


def _needs_parser(conn, units, files):
    from .ingest import TEXT_EXTS, DOCX_EXTS, IMAGE_EXTS
    text = TEXT_EXTS | DOCX_EXTS
    groups = []
    for unit in units:
        formats = {p.suffix.lower() for p in unit.files}
        formats.update(r[0] for r in conn.execute('SELECT file_ext FROM files WHERE document_id IN (SELECT id FROM documents WHERE title=?)', (unit.title,)))
        groups.append(formats)
    for did in {row['document_id'] for row in files}:
        groups.append({r[0] for r in conn.execute('SELECT file_ext FROM files WHERE document_id=?', (did,))})
    return any(formats & (IMAGE_EXTS | {'.pdf'}) and not formats & text for formats in groups)


def _accept(args, kind, snapshot, params, *, remember, update_index=False):
    _consent(args, snapshot)
    with library_lock(args.library), closing(connect(Path(args.library) / LIB_DB_NAME)) as conn:
        job_id = pipeline.accept_job(conn, kind, snapshot, params=params, remember=remember, update_index=update_index)
    pipeline.start_accepted_job(args.library, job_id)
    return job_id


def _finish(args, job_id, result, *, note=None, emit=True):
    from .jobs import finish_job
    embedding = result.get('embedding') or {}
    state = ('cancelled' if result.get('cancelled') or embedding.get('cancelled') else
             'partial' if result.get('failed') or result.get('failed_pages') or result.get('failed_stages')
             or embedding.get('failed_stages') else 'done')
    if note is None and ('embedded_chunks' in result or 'embedded_chunks' in embedding):
        from gui.recoverable_tasks import embedding_note
        note = embedding_note(embedding or result)
    finish_job(args.library, job_id, state, note=note)
    result.update(job_id=job_id, status=state)
    if not emit:
        return
    _output(args, result)
    if state == 'partial':raise SystemExit(2)
    if state == 'cancelled':raise SystemExit(130)


def _failed(args, job_id, exc, *, partial=False):
    from .jobs import finish_job
    if isinstance(exc, KeyboardInterrupt):
        finish_job(args.library, job_id, 'cancelled', note='用户中断；已完成正文、分片和向量保留，可用 --resume-job 续传。')
        raise SystemExit(130)
    finish_job(args.library, job_id, 'partial' if partial else 'failed', note=f'业务阶段失败：{type(exc).__name__}')
    if isinstance(exc, ModelError):raise exc
    raise ModelError(f'业务阶段失败：{type(exc).__name__}；已完成正文和向量保留。') from exc


def _resume_desktop(args, snapshot, params, job_id):
    """Use the same immutable target, version and lineage checks as task history."""
    from .cli_tasks import execute
    from gui.recoverable_tasks import recovery_scope, recovery_diagnostics
    from types import SimpleNamespace
    with _read(args.library) as conn:
        if not conn.execute('SELECT 1 FROM pending_jobs WHERE job_id=?', (job_id,)).fetchone():
            raise ModelError('原任务已结束或已有恢复记录，请核对任务历史。')
        hashes = recovery_scope(conn, Path(args.library), job_id, params)
        diagnosis = recovery_diagnostics(conn, hashes, snapshot, params)
    if getattr(args,'dry_run',False):
        return _output(args,dict(dry_run=True,source_files=len(hashes),resume_job=job_id,
                                 missing_pages=diagnosis['missing_pages'],unknown_requests=diagnosis['unknown_requests'],
                                 resume_doc_ids=params.get('doc_ids',[]),config=snapshot['config'],
                                 service_revisions=snapshot.get('service_revisions',{})))
    _consent(args,snapshot)
    task = execute(SimpleNamespace(library=args.library, action='retry', job_id=job_id, confirm=True,
                                   allow_remote=getattr(args,'allow_remote',False), offset=0, limit=50,
                                   query='', status='all', submission_id=None, op=None, jobs=''))
    result = task.get('result') or {}
    status = task['state']
    _output(args, dict(resume_of=job_id, job_id=task['job_id'], status=status,
                       processed=result.get('processed',0), failed_pages=result.get('failed_pages',0)))
    if status != 'done':
        raise SystemExit(130 if status == 'cancelled' else 2)


def _ingest(args):
    from .ingest import scan_consume, scan_plan, Unit, ingest
    root = Path(args.library)
    resume_id = getattr(args, 'resume_job', None)
    if resume_id is not None and (type(resume_id) is not int or resume_id < 1):raise ModelError('续传任务 ID 必须为正整数。')
    with closing(connect(root / LIB_DB_NAME)) as conn:
        if resume_id:
            if any(getattr(args, key, None) for key in _NEW_OPTIONS if key != 'resume_job') or getattr(args, 'embed', False) or getattr(args, 'engine', None) == 'text':
                raise ModelError('续传沿用原任务配置，不能同时传新模型、业务配置或覆盖开关。')
            snapshot, params = pipeline.load_job_snapshot(root, resume_id)
            hashes = params.get('source_hashes')
            if not isinstance(hashes, list) or not hashes or any(not isinstance(h, str) or len(h) != 64 or any(c not in '0123456789abcdef' for c in h) for h in hashes):
                raise ModelError('原任务缺少可核验的原件范围，不能扩大范围自动续传。')
            kind = params.get('operation_kind')
            if kind not in {'ingest', 'attach', 'reocr', 'embed'}:raise ModelError('原任务类型不支持业务续传。')
            if kind == 'embed':
                return _resume_embedding(args, snapshot, params, resume_id)
            if kind in {'ingest', 'reocr'} and (params.get('source') == 'electron' or
                                                 'ocr_targets' in params or 'document_manifest' in params):
                return _resume_desktop(args, snapshot, params, resume_id)
            if kind == 'reocr' and ('doc_id' not in params or 'doc_ids' in params or snapshot.get('rerun_key')):
                raise ModelError('无法还原重识别目标，请在任务历史中核对原任务。')
            wanted = set(hashes)
            # Unrelated consume files are not part of this frozen operation,
            # including files whose page count cannot be parsed at all.
            from .ingest import sha256_of
            units = [Unit(unit.title, [file for file in unit.files if sha256_of(file) in wanted])
                     for unit in scan_consume(root)] if kind != 'reocr' else []
            units = [unit for unit in units if unit.files]
            plan = scan_plan(conn, root, units=units)
            files = _files(conn, hashes=hashes)
            available = {row['content_hash'] for row in files} | {e.digest for _, entries in plan for e in entries if e.digest in wanted}
            if not available:raise ModelError('原任务授权的原件已不存在，不能扩大到其他文献续传。')
            if kind == 'reocr' and (available != wanted or params['doc_id'] is not None and
                                      any(r['document_id'] != params['doc_id'] for r in files)):
                raise ModelError('重识别原件或归属已改变，请重新核对处理范围。')
        else:
            units = scan_consume(root)
            plan = scan_plan(conn, root, units=units)
            hashes = sorted({e.digest for _, entries in plan for e in entries if e.status == 'new' and e.digest})
            files = _files(conn, hashes=hashes) if units else _files(conn, pending=True)
            if not units:
                hashes = sorted({row['content_hash'] for row in files})
                if files:print('consume 为空：本次仅续传库内待处理原件，沿用所选页码范围。', file=sys.stderr)
            config = _recipe(args)
            needs = _needs_parser(conn, units, files)
            snapshot = resolve_ingestion_config(config, needs_parser=needs)
            params = {'source_hashes': hashes}
            kind = 'ingest'
        selected_hashes = set(hashes)
        source_ranges = _physical(root, files)
        source_ranges.extend({'name': e.src.name, 'pages': e.pages, 'status': 'new'}
                             for _, entries in plan for e in entries if e.status == 'new' and e.digest in selected_hashes)
        doc_ids = sorted({row['document_id'] for row in files})
    pipeline.validate_source_ranges(snapshot, source_ranges)
    if getattr(args, 'dry_run', False):
        _output(args, {'dry_run': True, 'source_files': len(set(hashes)), 'resume_doc_ids': doc_ids,
                       'config': snapshot['config'], 'service_revisions': snapshot.get('service_revisions', {})})
        return
    _consent(args, snapshot)
    job_id = resume_id or _accept(args, kind, snapshot, params, remember=True)
    if resume_id:pipeline.start_accepted_job(root, job_id)
    engine = None
    parsed = False
    try:
        engine = pipeline.BusinessParser(root, snapshot, job_id=job_id, allowed_hashes=hashes)
        if kind == 'reocr':
            from .ingest import reocr
            result = reocr(root, engine, doc_id=params.get('doc_id'), job_id=job_id)
        else:
            result = ingest(root, engine, job_id=job_id, units=units, resume_doc_ids=doc_ids)
        parsed = True
        if not result.get('cancelled') and snapshot['config']['embedding']['enabled']:
            with _read(root) as conn:
                if not resume_id and units:
                    file_ids = [r[0] for r in conn.execute("""SELECT f.id FROM job_items i
                        JOIN files f ON f.id=i.file_id AND f.content_hash=i.content_hash AND f.document_id=i.document_id
                        WHERE i.job_id=? AND i.status='done'
                          AND f.content_hash IN (SELECT value FROM json_each(?))""", (job_id, json.dumps(hashes)))]
                else:
                    file_ids = pipeline.selected_file_ids(conn, hashes)
            result['embedding'] = pipeline.embed_business(root, snapshot, job_id=job_id, file_ids=file_ids,
                progress=None if getattr(args, 'json', False) else _EmbeddingProgress(job_id), stop_on_service_failure=True)
        if getattr(args, 'time_scan', False) and result.get('doc_ids'):
            from .pagetime import scan_times
            result['time_scan'] = [scan_times(root, did) for did in result['doc_ids']]
    except (Exception, KeyboardInterrupt) as exc:
        _failed(args, job_id, exc, partial=parsed)
    finally:
        if engine is not None:engine.close()
    _finish(args, job_id, result)


def _embedding_files(conn, *, doc_ids=None, hashes=None):
    """Only original files with pages in the adopted edition can be sent."""
    from .edition_scope import adopted
    where = ["f.role!='attachment'", f"""EXISTS (SELECT 1 FROM {adopted(conn,'pages')} p
              WHERE p.document_id=f.document_id AND p.source_file_id=f.id)"""]
    params = []
    for key, values in [('document_id', doc_ids), ('content_hash', hashes)]:
        if values is not None:
            where.append(f'f.{key} IN (SELECT value FROM json_each(?))')
            params.append(json.dumps(values))
    rows = conn.execute('SELECT f.id,f.document_id,f.content_hash FROM files f WHERE ' +
                        ' AND '.join(where) + ' ORDER BY f.document_id,f.id', params).fetchall()
    if hashes is not None and {r['content_hash'] for r in rows} != set(hashes):
        raise ModelError('原任务的正文原件已缺失或归属已变化，未扩大范围。')
    if doc_ids is not None and set(doc_ids) != {r['document_id'] for r in rows}:
        raise ModelError('指定文献不存在或没有采用版正文原件。手录稿请使用版本向量化。')
    return rows


def embedding_snapshot(args, *, bulk=False):
    config = _recipe(args, parser=False if bulk else None, embedding=True)
    segment_id = getattr(args, 'segment_model_id', None)
    if getattr(args, 'structured', False) or segment_id is not None:
        recipe = config['embedding'].get('text_chunking', {})
        if recipe.get('mode') != 'structured':
            config['embedding']['text_chunking'] = {'mode': 'structured', 'size': 240, 'overlap': 30}
    snapshot = resolve_ingestion_config(config, needs_parser=False, needs_embedding=True)
    pipeline.configure_segmentation(snapshot, segment_id, getattr(args, 'allow_segmentation', False),
                                    preview=getattr(args, 'dry_run', False))
    if getattr(args, 'pages', None) is not None:
        from .model_access.business import validate_ingestion_config
        snapshot['source_page_range'] = validate_ingestion_config({'parser': {'page_range': args.pages}})['parser']['page_range']
    return snapshot


def bulk_vector_options(args):
    """Resolve and check consent before the local importer makes any changes."""
    from .chunk_index import preview_counts, preview_new_text
    snapshot = embedding_snapshot(args, bulk=True)
    if snapshot['config']['parser'].get('page_range') and args.ingestion_config:
        raise ModelError('批量文本入库按本次新增文献的全部正文向量化，不支持指定解析页码。')
    _consent(args, snapshot)
    if not args.dry_run:
        return snapshot, {'committed_sources': {}}, None
    engine = pipeline.make_embedder(snapshot, preview=True)
    counts = preview_counts(engine)
    return snapshot, {'preview_text': lambda texts: preview_new_text(counts, engine, texts)}, counts


def embed_bulk_sources(args, snapshot, committed, bulk_job):
    """Only work on this invocation's committed originals, after releasing the bulk lock."""
    if not committed:
        return {'status': 'skipped', 'documents': 0, 'embedded_chunks': 0, 'requested_batches': 0}
    from .maintenance_gate import access
    with access(Path(args.library)):
        with _read(args.library) as conn:
            files = _embedding_files(conn, doc_ids=list(committed), hashes=list(committed.values()))
            if any(committed.get(row['document_id']) != row['content_hash'] for row in files):
                raise ModelError('刚入库的文献原件已变化，未提交向量服务。')
        result = _run_embedding(args, snapshot, files, bulk_job=bulk_job)
        _finish(args, result['job_id'], result, emit=False)
        return result


def _run_embedding(args, snapshot, files, *, job_id=None, bulk_job=None):
    hashes = [r['content_hash'] for r in files]
    doc_ids = sorted({r['document_id'] for r in files})
    file_ids = [r['id'] for r in files]
    expression = pipeline.embedding_scope(snapshot)
    if getattr(args, 'dry_run', False):
        with _read(args.library) as conn:
            preview = pipeline.preview_business(conn, snapshot, file_ids=file_ids)
        return preview | {'dry_run': True, 'documents': len(doc_ids), 'page_range': expression}
    if not file_ids:
        raise ModelError('没有可处理的正文原件，未创建向量任务。')
    _consent(args, snapshot)
    if expression:
        # Reject an invalid range before binding a new space or sending the
        # first document, including bulk texts split by a custom page marker.
        with _read(args.library) as conn:
            pipeline.validate_embedding_pages(conn, file_ids, expression)
    if job_id is None:
        params = {'source_hashes': hashes, 'doc_ids': doc_ids}
        if bulk_job is not None:
            params['bulk_job_id'] = bulk_job
        job_id = _accept(args, 'embed', snapshot, params, remember=False, update_index=True)
    else:
        pipeline.start_accepted_job(args.library, job_id)
    try:
        result = pipeline.embed_business(args.library, snapshot, job_id=job_id, file_ids=file_ids, doc_ids=doc_ids,
            progress=None if getattr(args, 'json', False) else _EmbeddingProgress(job_id), stop_on_service_failure=True)
    except (Exception, KeyboardInterrupt) as exc:
        _failed(args, job_id, exc, partial=True)
    return result | {'job_id': job_id, 'documents': len(doc_ids)}


def _resume_embedding(args, snapshot, params, job_id):
    hashes = params.get('source_hashes')
    if (not isinstance(hashes, list) or not hashes or any(not isinstance(h, str) or len(h) != 64
            or any(c not in '0123456789abcdef' for c in h) for h in hashes)):
        raise ModelError('原任务缺少可核验的原件范围，不能扩大范围自动续传。')
    with _read(args.library) as conn:
        files = _embedding_files(conn, hashes=hashes, doc_ids=params.get('doc_ids'))
    result = _run_embedding(args, snapshot, files, job_id=job_id)
    if result.get('dry_run'):
        return _output(args, result)
    _finish(args, job_id, result)


def _embed(args):
    if getattr(args, 'rebuild', False):raise ModelError('文本块按模型和切块策略独立建索引并自动续传，无需 --rebuild；请移除此参数。')
    if getattr(args, 'batch', None) is not None:raise ModelError('新版向量服务按其能力确定批量大小，请移除旧 --batch。')
    resume_id = getattr(args, 'resume_job', None)
    if resume_id is not None:
        if (any(getattr(args, key, None) is not None for key in
                ('doc', 'docs', 'pages', 'parser_model_id', 'embedding_model_id', 'vector_dimension', 'ingestion_config',
                 'segment_model_id'))
                or getattr(args, 'no_ocr', False) or getattr(args, 'structured', False)):
            raise ModelError('续传沿用原任务配置，不能同时改变文献、页码或模型。')
        snapshot, params = pipeline.load_job_snapshot(args.library, resume_id)
        if params['operation_kind'] != 'embed':
            raise ModelError('仅可继续补向量任务，入库任务请使用 ingest --resume-job。')
        if snapshot['services'].get('segmentation') and not getattr(args, 'dry_run', False):
            if not getattr(args, 'allow_segmentation', False):
                raise ModelError('恢复辅助分段任务需另加 --allow-segmentation 确认原分段服务与正文范围。')
            snapshot['segment_authorized'] = True
        return _resume_embedding(args, snapshot, params, resume_id)
    snapshot = embedding_snapshot(args)
    with _read(args.library) as conn:
        files = _embedding_files(conn, doc_ids=_doc_ids(args))
    result = _run_embedding(args, snapshot, files)
    if result.get('dry_run'):
        return _output(args, result)
    _finish(args, result['job_id'], result)


def _reocr(args):
    if getattr(args, 'no_ocr', False):raise ModelError('reocr 不能同时关闭 OCR。')
    if getattr(args, 'doc_id', None) is None and not getattr(args, 'all', False):raise ModelError('请指定文献 ID，或用 --all 明确重跑全库 OCR。')
    snapshot = resolve_ingestion_config(_recipe(args, parser=True, embedding=False), needs_parser=True, needs_embedding=False)
    docs = [args.doc_id] if args.doc_id is not None else None
    with connect(Path(args.library) / LIB_DB_NAME) as conn:files = _files(conn, doc_ids=docs)
    pipeline.validate_source_ranges(snapshot, _physical(args.library, files))
    hashes = sorted({row['content_hash'] for row in files})
    job_id = _accept(args, 'reocr', snapshot, {'source_hashes': hashes, 'doc_id': args.doc_id}, remember=False)
    engine = None
    try:
        from .ingest import reocr
        engine = pipeline.BusinessParser(args.library, snapshot, job_id=job_id, allowed_hashes=hashes)
        result = reocr(args.library, engine, doc_id=args.doc_id, job_id=job_id)
    except (Exception, KeyboardInterrupt) as exc:_failed(args, job_id, exc)
    finally:
        if engine is not None:engine.close()
    _finish(args, job_id, result)


def _attach(args):
    from .ingest import attach, sha256_of, SUPPORTED, Unit, scan_plan
    file = Path(args.file)
    if not file.is_file() or file.suffix.lower() not in SUPPORTED:raise ModelError('挂载文件不存在或格式不受支持。')
    with connect(Path(args.library) / LIB_DB_NAME) as conn:
        doc = conn.execute('SELECT id,title FROM documents WHERE id=?', (args.doc_id,)).fetchone()
        if doc is None:raise ModelError('挂载目标文献不存在。')
        units = [Unit(doc['title'], [file])]
        plan = scan_plan(conn, Path(args.library), units=units)
        needs = _needs_parser(conn, units, [])
    snapshot = resolve_ingestion_config(_recipe(args), needs_parser=needs)
    pipeline.validate_source_ranges(snapshot, [{'name': e.src.name, 'pages': e.pages, 'status': e.status} for _, entries in plan for e in entries])
    hashes = [sha256_of(file)]
    job_id = _accept(args, 'attach', snapshot, {'source_hashes': hashes, 'doc_id': args.doc_id}, remember=False,
                     update_index=snapshot['config']['embedding']['enabled'])
    engine = None
    parsed = False
    try:
        engine = pipeline.BusinessParser(args.library, snapshot, job_id=job_id, allowed_hashes=hashes)
        result = attach(args.library, args.doc_id, file, engine=engine,job_id=job_id)
        parsed = True
        if result.get('attached') and snapshot['config']['embedding']['enabled']:
            result['embedding'] = pipeline.embed_business(args.library, snapshot, job_id=job_id, file_ids=[result['file_id']])
        # attach does not return OCR counts; inspect only the attached original.
        if result.get('attached'):
            with connect(Path(args.library) / LIB_DB_NAME) as conn:
                result['failed_pages'] = conn.execute("SELECT COUNT(*) FROM pages WHERE source_file_id=? AND ocr_status='failed'", (result['file_id'],)).fetchone()[0]
    except (Exception, KeyboardInterrupt) as exc:_failed(args, job_id, exc, partial=parsed)
    finally:
        if engine is not None:engine.close()
    _finish(args, job_id, result)


def _ask(args):
    if getattr(args, 'parser_model_id', None) or getattr(args, 'ingestion_config', None) or getattr(args, 'no_ocr', False):
        raise ModelError('ask 使用本库当前检索索引，不接受解析或入库业务配置。')
    with connect(Path(args.library) / LIB_DB_NAME) as conn:index = load_library_defaults(conn).get('index_config')
    if not index:raise ModelError('本库尚未建立文本块向量索引，请先运行 embed。')
    if getattr(args, 'embedding_model_id', None) not in (None, index['model_id']):raise ModelError('查询模型必须与本库当前检索索引一致；请先使用 embed 建立新索引。')
    if getattr(args, 'vector_dimension', None) not in (None, index['dimension']):raise ModelError('查询维度必须与本库当前检索索引一致。')
    if not getattr(args, 'allow_remote', False):raise ModelError('查询将向当前向量服务发送问题，请加 --allow-remote。')
    from .cli import _ask_with_embedder
    embedder = pipeline.current_embedder(args.library)
    try:_ask_with_embedder(args, embedder)
    finally:embedder.close()


def run(args, operation):
    _require_schema(args.library)
    if getattr(args, '_explicit_device', False) or getattr(args, '_explicit_workers', False):
        raise ModelError('新版云端业务使用服务的运行参数，请移除旧 --device／--workers。')
    from .cli import _prewarm_jieba
    if operation in {'ingest', 'attach', 'reocr'}:_prewarm_jieba()
    {'ingest': _ingest, 'embed': _embed, 'reocr': _reocr, 'attach': _attach, 'ask': _ask}[operation](args)


def model_services(args):
    from .model_access.services import (list_services, service_errors, service_presets,
                                        import_service, save_service, archive_service, get_service, service_capabilities)
    action = args.action
    if action == 'services':result = {'services': list_services(), 'errors': service_errors()}
    elif action == 'service-presets':result = {'presets': service_presets()}
    elif action == 'service-save':
        if not args.source:raise ModelError('请提供服务 JSON 文件路径或 "-"（从标准输入读取）。')
        raw_text = sys.stdin.read() if args.source == '-' else Path(args.source).read_text(encoding='utf-8')
        payload = json.loads(raw_text)
        api_key = sys.stdin.readline().rstrip('\r\n') if getattr(args, 'api_key_stdin', False) and args.source != '-' else ''
        result = save_service(
            payload,
            api_key=api_key,
            expected_revision=getattr(args, 'expected_revision', None),
            clear_key=bool(getattr(args, 'clear_key', False)),
        )
    elif action in ('check-bailian-direct', 'check-mineru-direct'):
        from .model_access import bailian_direct
        url = getattr(args, 'base_url', None) or args.source
        if not url:raise ModelError('请提供要验证的官方 HTTPS 地址（--base-url 或位置参数）。')
        result = bailian_direct.check_direct(url) if action == 'check-bailian-direct' else bailian_direct.check_mineru_direct(url)
    else:
        if not args.source:raise ModelError('请提供服务 TOML 文件路径或已保存的服务 ID。')
        if action == 'service-import':result = import_service(args.source)
        elif action == 'service-archive':result = archive_service(args.source, expected_revision=getattr(args, 'expected_revision', None))
        elif action == 'service-test':
            if not getattr(args, 'allow_remote', False):raise ModelError('连接测试会发送合成样本，请加 --allow-remote。')
            from .service_test import test_service
            service = get_service(args.source);service['capabilities'] = service_capabilities(service)
            result = test_service(service)
        else:raise ModelError('不支持的模型服务操作。')
    _output(args, result)
