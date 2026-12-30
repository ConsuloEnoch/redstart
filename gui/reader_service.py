"""Narrow reader commands; no renderer-supplied SQL or filesystem paths."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from src import reader, reader_drafts
from src.db import LIB_DB_NAME, connect
from src.library_lock import library_lock
from src.edition_scope import adopted
from src.maintenance_gate import access


WRITE_METHODS = {'commit', 'restore', 'outline-upsert', 'outline-move', 'outline-remove', 'outline-import',
                 'labels-set', 'labels-apply', 'annotations-upsert', 'annotations-remove', 'source-map'}


def close_monitor(desktop):
    guard = getattr(desktop, '_reader_monitor_guard', None)
    if guard is None:
        return
    with guard:
        monitor = getattr(desktop, '_reader_monitor', None)
        if monitor:
            monitor[1].close()
            desktop._reader_monitor = None


def _root(desktop, params):
    if getattr(desktop,'_maintenance',False):
        raise ValueError('资料库正在维护，请稍候。')
    if desktop.root is None or params.get('generation') != desktop.generation:
        raise ValueError('资料库已改变，请明确打开目标库后重试。')
    return Path(desktop.root)


def _page(conn, params):
    return reader.target_page(conn, params['doc_id'], page_id=params.get('page_id'),
                              page_uuid=params.get('page_uuid'), page_no=params.get('page_no', params.get('page')))


def _window(params):
    return params.get('offset', 0), params.get('limit', 100)


def _changes(desktop, root):
    if not hasattr(desktop, '_reader_monitor_guard'):
        desktop._reader_monitor_guard = threading.RLock()
    with desktop._reader_monitor_guard:
        key = (desktop.generation, str(root), (root / LIB_DB_NAME).stat().st_ino)
        old = getattr(desktop, '_reader_monitor', None)
        if not old or old[0] != key:
            if old:
                old[1].close()
            conn = sqlite3.connect((root / LIB_DB_NAME).resolve().as_uri() + '?mode=ro', uri=True, check_same_thread=False)
            desktop._reader_monitor = (key, conn)
        conn = desktop._reader_monitor[1]
        value = conn.execute('PRAGMA data_version').fetchone()[0]
        return {'generation': desktop.generation, 'token': f'{key[0]}:{key[2]}:{value}'}


def _fingerprint(conn, doc_id):
    doc = reader.document(conn, doc_id)
    data = [doc['uuid'], doc['reader_revision'],
            [tuple(row) for row in conn.execute('SELECT scan_page_no,book_page_label,volume,issue,confidence,source FROM page_labels WHERE document_id=? ORDER BY scan_page_no', (doc_id,))],
            [tuple(row) for row in conn.execute('SELECT id,uuid,page_no FROM pages WHERE document_id=? ORDER BY page_no', (doc_id,))]]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def _label_preview_entry(desktop, doc_id, token):
    entry = getattr(desktop, '_reader_label_previews', {}).get(token) if isinstance(token, str) else None
    if not entry or entry['generation'] != desktop.generation or entry['doc_id'] != doc_id or entry['expires'] < time.monotonic():
        raise ValueError('页码预览已过期或目标已改变，请重新预览。')
    return entry


def _label_preview(desktop, conn, params):
    previews = getattr(desktop, '_reader_label_previews', {})
    desktop._reader_label_previews = previews
    token = params.get('token')
    doc_id = params['doc_id']
    if token:
        entry = _label_preview_entry(desktop, doc_id, token)
    else:
        reader.document(conn, doc_id)
        first = reader._id(params.get('from_scan_page', 1), '起始扫描页')
        last = reader._id(params.get('to_scan_page', 2**63 - 1), '结束扫描页')
        if max(first, last) > 2**63 - 1 or first > last:
            raise ValueError('结束扫描页不能小于起始扫描页。')
        pages = conn.execute('''SELECT p.page_no, l.book_page_label FROM pages p
            LEFT JOIN page_labels l ON l.document_id=p.document_id AND l.scan_page_no=p.page_no
            WHERE p.document_id=? AND p.page_no BETWEEN ? AND ? ORDER BY p.page_no LIMIT 4097''',
            (doc_id, first, last)).fetchall()
        if not pages:
            raise ValueError('所选范围内没有扫描页。')
        if len(pages) > 4096:
            raise ValueError('单次页码预览最多4096页，请缩小范围。')
        mode = params.get('mode', 'anchor')
        overwrite = params.get('overwrite', True)
        if type(overwrite) is not bool:
            raise ValueError('页码覆盖选项无效。')
        rows = []
        if mode == 'anchor':
            anchor = params.get('scan_page', params.get('scan_page_no', params.get('anchor_page')))
            book = params.get('book_page')
            reader.target_page(conn, doc_id, page_no=anchor)
            if type(book) is not int:
                raise ValueError('原书数字页无效。')
            delta = book - anchor
        elif mode == 'shift':
            delta = params.get('delta')
            if type(delta) is not int or abs(delta) > 1_000_000:
                raise ValueError('页码位移无效。')
        else:
            raise ValueError('页码预览方式无效。')
        for number, old in pages:
            if mode == 'shift':
                skipped = not old or not old.removeprefix('-').isdecimal()
                new = str(int(old) + delta) if not skipped else old
            else:
                skipped = False
                new = str(number + delta) if number + delta > 0 else f'front-{number}'
            same = not skipped and new == old
            conflict = not skipped and old is not None and not same
            blocked = conflict and not overwrite
            rows.append({'scanPageNo': number, 'oldLabel': old, 'newLabel': new,
                         'skipped': skipped or same or blocked,
                         'action': 'unchanged' if same else 'conflict' if blocked else 'skipped' if skipped else 'replace' if conflict else 'add'})
        token = uuid.uuid4().hex
        updates = sum(not row['skipped'] for row in rows)
        summary = {
            'added': sum(row['action'] == 'add' for row in rows),
            'replaced': sum(row['action'] == 'replace' for row in rows),
            'unchanged': sum(row['action'] == 'unchanged' for row in rows),
            'conflicts': sum(row['oldLabel'] is not None and row['oldLabel'] != row['newLabel'] and row['action'] != 'skipped' for row in rows),
            'samples': [rows[index] for index in sorted({0, min(1, len(rows) - 1), max(0, len(rows) - 2), len(rows) - 1})],
        }
        entry = {'generation': desktop.generation, 'doc_id': doc_id, 'fingerprint': _fingerprint(conn, doc_id),
                 'expires': time.monotonic() + 300, 'rows': rows, 'updates': updates, 'summary': summary}
        previews[token] = entry
        while len(previews) > 16:
            previews.pop(next(iter(previews)))
    offset, limit = reader.pagination(*_window(params))
    rows = entry['rows'][offset:offset + limit]
    return {'token': token, 'rows': rows, 'total': len(entry['rows']), 'updates': entry['updates'], **entry['summary'],
            'offset': offset, 'nextOffset': offset + len(rows)}


def _outline_import(conn, root, params):
    from .desktop_service import within, reparse
    from src.ocr.pdf import extract_toc
    doc_id, file_id = params['doc_id'], reader._id(params.get('file_id'), '原件')
    source = conn.execute('SELECT * FROM files WHERE document_id=? AND id=?', (doc_id, file_id)).fetchone()
    if not source or source['file_ext'] != '.pdf':
        raise ValueError('请选择此文献的一份 PDF 原件。')
    path = root / source['file_path']
    if not path.is_file() or not within(root, path) or reparse(path):
        raise ValueError('原件缺失、越界或为链接。')
    imported, skipped, parents = 0, 0, {}
    for order, (level, title, source_page) in enumerate(extract_toc(path)):
        if not title or source_page < 1:
            skipped += 1
            continue
        matches = conn.execute(f'''SELECT p.* FROM {adopted(conn,'pages')} p JOIN page_source_links l ON l.page_id=p.id
            WHERE p.document_id=? AND l.file_id=? AND l.source_page_no=? AND l.source_hash=? AND l.confirmed=1''',
            (doc_id, file_id, source_page, source['content_hash'])).fetchall()
        if len(matches) != 1:
            skipped += 1
            continue
        page = matches[0]
        existing = conn.execute(f"SELECT id FROM {adopted(conn,'bookmarks')} WHERE document_id=? AND kind='outline' AND title=? AND scan_page_no=?", (doc_id, title, page['page_no'])).fetchone()
        value = reader.outline_upsert(conn, doc_id, {'id': existing[0] if existing else None, 'page_id': page['id'],
                   'title': title, 'kind': 'outline', 'order': order, 'parent_id': parents.get(level - 1)})
        parents[level] = value['row']['id']
        parents = {key: val for key, val in parents.items() if key <= level}
        imported += 1
    return {'imported': imported, 'skipped': skipped}


def _source_alignment(conn, root, doc_id):
    """Recover a complete source page stream, including OCR from older imports."""
    from .desktop_service import within, reparse
    from src.ingest import sha256_of
    from src.ocr.pdf import page_count

    reader.document(conn, doc_id)
    layout = conn.execute('''SELECT COUNT(*) AS total, MIN(page_no) AS first, MAX(page_no) AS last,
        COUNT(source_file_id) AS sourced, MIN(source_file_id) AS source_id,
        MAX(source_file_id) AS last_source_id FROM pages WHERE document_id=?''', (doc_id,)).fetchone()
    total = layout['total']
    if not total or layout['first'] != 1 or layout['last'] != total or layout['sourced'] != total or layout['source_id'] != layout['last_source_id']:
        return None
    body = conn.execute("SELECT * FROM files WHERE id=? AND document_id=? AND role!='attachment'",
                        (layout['source_id'], doc_id)).fetchone()
    if not body:
        return None
    if body['file_ext'] in {'.pdf', '.png', '.jpg', '.jpeg'}:
        scan = body
    elif body['file_ext'] == '.md':
        originals = conn.execute('''SELECT * FROM files WHERE document_id=? AND role='original'
            AND file_ext IN ('.pdf','.png','.jpg','.jpeg','.tif','.tiff') LIMIT 2''', (doc_id,)).fetchall()
        if len(originals) != 1 or originals[0]['file_ext'] in {'.tif', '.tiff'}:
            return None
        scan = originals[0]
    else:
        return None
    conflict = conn.execute('''SELECT 1 FROM page_source_links l JOIN pages p ON p.id=l.page_id
        JOIN files f ON f.id=l.file_id WHERE p.document_id=? AND l.file_id IN (?,?) AND l.confirmed=1
        AND (l.source_page_no!=p.page_no OR l.source_hash!=f.content_hash) LIMIT 1''',
        (doc_id, body['id'], scan['id'])).fetchone()
    if conflict:
        return None
    body_path, scan_path = root / body['file_path'], root / scan['file_path']
    try:
        if any(not within(root, path) or reparse(path) or not path.is_file() for path in (body_path, scan_path)):
            return None
        if (page_count(scan_path) if scan['file_ext'] == '.pdf' else 1) != total:
            return None
        if body['file_ext'] == '.md':
            md_hash, md_pages = hashlib.sha256(), 1
            with body_path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    md_hash.update(chunk)
                    md_pages += chunk.count(b'\f')
            if md_pages != total or md_hash.hexdigest() != body['content_hash']:
                return None
        if sha256_of(scan_path) != scan['content_hash']:
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return {'fileId': scan['id'], 'pageCount': total, 'sourceHash': scan['content_hash']}


def _dispatch(desktop, root, conn, method, params):
    doc_id = params.get('doc_id')
    if params.get('library_uuid') not in (None, reader.library_uuid(conn)):
        raise ValueError('持久链接不属于此资料库。')
    if doc_id is None and params.get('document_uuid'):
        row = conn.execute('SELECT id FROM documents WHERE uuid=?', (params['document_uuid'],)).fetchone()
        if not row:
            raise ValueError('出处文献已删除。')
        doc_id = params['doc_id'] = row[0]
    expected_document = params.get('document_uuid')
    if expected_document is not None and reader.document(conn, doc_id)['uuid'] != expected_document:
        raise ValueError('文献已删除或身份已改变，请重新打开目标文献。')
    if method == 'identity':
        return reader.identity(conn, doc_id, *_window(params))
    if method == 'hit-pages':
        from .catalogue_query import page_previews
        return page_previews(conn, doc_id, params.get('pages'), params.get('query', {}))
    if method == 'draft-list':
        return reader_drafts.list_drafts(reader.library_uuid(conn), root, doc_ids=[doc_id] if doc_id else None,
                                        offset=params.get('offset', 0), limit=params.get('limit', 100))
    if method in {'draft-get', 'draft-discard'}:
        if method == 'draft-get':
            return reader_drafts.get(reader.library_uuid(conn), root, params['draft_id'], offset=params.get('offset', 0))
        return reader_drafts.discard(reader.library_uuid(conn), root, params['draft_id'], params['seq'])
    if method == 'sources':
        page = _page(conn, params) if any(params.get(key) is not None for key in ('page_id', 'page_uuid', 'page_no', 'page')) else None
        return reader.source_links(conn, doc_id, page, *_window(params))
    if method == 'source-alignment':
        return {'alignment': _source_alignment(conn, root, doc_id)}
    if method == 'outline-list':
        return reader.outline_list(conn, doc_id, *_window(params))
    if method == 'outline-upsert':
        return reader.outline_upsert(conn, doc_id, params.get('row', params))
    if method == 'outline-move':
        return reader.outline_move(conn, doc_id, params['id'], params['parent_id'], params['before_id'],
                                   params['expected_source_parent_id'], params['expected_source_ids'],
                                   params['expected_target_ids'])
    if method == 'outline-remove':
        return reader.outline_remove(conn, doc_id, params['id'])
    if method == 'outline-import':
        return _outline_import(conn, root, params)
    if method == 'labels-list':
        return reader.label_rows(conn, doc_id, *_window(params), scan_page_no=params.get('scan_page_no'))
    if method == 'labels-set':
        label_fields = {key: params[key] for key in ('volume', 'issue') if key in params}
        return reader.label_set(conn, doc_id, params.get('scan_page_no', params.get('page_no')),
                                params['label'], **label_fields)
    if method == 'labels-preview':
        return _label_preview(desktop, conn, params)
    if method == 'labels-apply':
        entry = _label_preview_entry(desktop, doc_id, params.get('token'))
        if entry.get('result') is not None:
            return entry['result']
        if entry['fingerprint'] != _fingerprint(conn, doc_id):
            raise ValueError('页码目标或原值已改变，请重新预览。')
        applied = 0
        for row in entry['rows']:
            if not row['skipped']:
                reader.label_set(conn, doc_id, row['scanPageNo'], row['newLabel'])
                applied += 1
        return {'applied': applied, 'skipped': len(entry['rows']) - applied}
    if method == 'resolve' and params.get('file_id') is not None and params.get('source_page_no') is not None and not any(params.get(key) is not None for key in ('page_id', 'page_uuid', 'page_no', 'page')):
        reader.document(conn, doc_id)
        matches = conn.execute('''SELECT DISTINCT p.id FROM page_source_links l JOIN pages p ON p.id=l.page_id
            JOIN files f ON f.id=l.file_id WHERE p.document_id=? AND f.document_id=? AND l.file_id=?
            AND l.source_page_no=? AND l.confirmed=1 AND l.source_hash=f.content_hash LIMIT 2''',
            (doc_id, doc_id, reader._id(params['file_id'], '原件'), reader._id(params['source_page_no'], '原件页'))).fetchall()
        if len(matches) != 1:
            return {'resolved': False, 'status': 'needs_review', 'docId': doc_id, 'ranges': []}
        params['page_id'] = matches[0][0]
    page = _page(conn, params)
    if params.get('document_uuid') not in (None, reader.document(conn, doc_id)['uuid']):
        raise ValueError('文献身份已改变。')
    if method == 'source-map':
        from .desktop_service import within, reparse
        from src.ingest import sha256_of
        from src.ocr.pdf import page_count
        file_id = reader._id(params.get('file_id'), '原件')
        source_page = reader._id(params.get('source_page_no'), '原件页')
        source = conn.execute('SELECT * FROM files WHERE id=? AND document_id=?', (file_id, doc_id)).fetchone()
        if not source or source['file_ext'] not in {'.pdf', '.txt', '.md', '.png', '.jpg', '.jpeg'}:
            raise ValueError('请选择此文献支持的原件格式。')
        if params.get('confirmed') is not True:
            raise ValueError('必须明确确认页面来源映射。')
        path = root / source['file_path']
        if not path.is_file() or not within(root, path) or reparse(path) or sha256_of(path) != source['content_hash']:
            raise ValueError('原件缺失、越界、为链接或内容摘要已改变。')
        ext = source['file_ext']
        total = page_count(path) if ext == '.pdf' else len(path.read_text('utf-8-sig').split('\f')) if ext in {'.txt', '.md'} else 1
        if source_page > total:
            raise ValueError('指定原件页超出实际范围。')
        role = 'body' if file_id == page['source_file_id'] else 'comparison'
        # A manual correction replaces the one prior mapping for this file/role.
        conn.execute('DELETE FROM page_source_links WHERE page_id=? AND file_id=? AND role=?', (page['id'], file_id, role))
        reader.link_source(conn, page['id'], file_id, source_page, basis='manual', role=role, confirmed=True)
        reader.bump(conn, doc_id)
        return {'saved': True} | reader.page_identity(conn, doc_id, page['page_no'])
    if method == 'draft-put':
        identity = reader.page_identity(conn, doc_id, page['page_no']) | {'docId': doc_id}
        return reader_drafts.put(identity, root, params['draft_id'], params['seq'], params['text'],
            params.get('base_version', params.get('expected_version')), offset=params.get('offset', 0),
            complete=params.get('complete', True), total_chars=params.get('total_chars'), annotations=params.get('annotations'))
    if method == 'previous':
        return reader.previous_text(conn, page, params.get('offset', 0))
    if method == 'citation':
        from src.cite import citation
        doc = reader.document(conn, doc_id)
        return {'text': citation(root, doc_id, page['page_no'], style=params.get('style', 'gb')),
                'location': {'libraryUuid': reader.library_uuid(conn), 'documentUuid': doc['uuid'],
                    'pageUuid': page['uuid'], 'docId': doc_id, 'pageId': page['id'], 'page': page['page_no'],
                    'textVersion': reader.text_hash(page['ocr_text'] or '')}}
    if method in {'commit', 'restore'}:
        if method == 'commit' and params.get('text') is not None and params.get('draft_id') is not None:
            raise ValueError('提交正文时不能同时指定正文和草稿。')
        if params.get('draft_id') is not None:
            reader._string(params['draft_id'], '草稿身份', 128, empty=False)
            reader_drafts._seq(params.get('seq'))
        if method == 'restore':
            result = reader.restore_text(conn, page, expected_version=params['expected_version'], commit_id=params['commit_id'], previous_version=params.get('previous_version'))
        else:
            text = params.get('text')
            if text is None and params.get('draft_id'):
                receipt = conn.execute('SELECT * FROM reader_commits WHERE commit_id=?', (params['commit_id'],)).fetchone()
                if receipt:
                    if receipt['page_id'] != page['id'] or receipt['draft_id'] != params['draft_id'] or receipt['draft_seq'] != params.get('seq') or receipt['expected_version'] != params['expected_version']:
                        raise ValueError('提交身份已绑定其他草稿或版本。')
                    if 'annotations' in params:
                        digest = reader.text_hash(json.dumps([page['uuid'], params['expected_version'], receipt['result_hash'], 'manual', params['annotations'] or []], ensure_ascii=False, sort_keys=True))
                        if digest != receipt['request_hash']:
                            raise ValueError('提交身份已用于不同标记。')
                    return reader._save_result(conn, page, page['ocr_text'] or '') | {'saved': True, 'replayed': True,
                        'commitId': params['commit_id'], 'commitTextVersion': receipt['result_hash']}
                draft = reader_drafts.get(reader.library_uuid(conn), root, params['draft_id'], full=True)['draft']
                if not draft or draft['seq'] != params.get('seq') or draft['pageUuid'] != page['uuid']:
                    raise ValueError('草稿不完整、版本已改变或不属于此页面。')
                text = draft['text']
                if 'annotations' not in params:
                    params['annotations'] = draft.get('annotations')
            result = reader.save_text(conn, page, text, expected_version=params['expected_version'], commit_id=params['commit_id'], mapped_annotations=params.get('annotations'))
            if result.get('saved') and params.get('draft_id'):
                conn.execute('UPDATE reader_commits SET draft_id=?,draft_seq=? WHERE commit_id=?', (params['draft_id'], params.get('seq'), params['commit_id']))
        return result
    if method == 'annotations-list':
        return reader.annotations(conn, page['id'], *_window(params))
    if method == 'annotations-upsert':
        return reader.upsert_annotation(conn, page, params.get('annotation', params))
    if method == 'annotations-remove':
        return reader.remove_annotations(conn, page, params.get('ids', [params.get('id')]),
                                         expected_version=params.get('expected_version'))
    if method == 'resolve':
        text = page['ocr_text'] or ''
        selector = params.get('selector', params)
        result = reader.resolve_selector(text, selector) if selector.get('exact') else {'status': 'resolved', 'ranges': []}
        return result | {'resolved': result['status'] == 'resolved', 'pageId': page['id'], 'pageUuid': page['uuid'],
                         'pageNo': page['page_no'], 'docId': doc_id, 'textVersion': reader.text_hash(text)}
    raise ValueError('不支持的阅读操作。')


def dispatch(desktop, method, params):
    if not isinstance(params, dict):
        raise ValueError('阅读参数无效。')
    params = dict(params)
    method = method.removeprefix('reader.')
    with desktop._guard:
        root = _root(desktop, params)
        if method == 'changes':
            with access(root,timeout=.25):
                return _changes(desktop, root)
        write = method in WRITE_METHODS
        if write:
            desktop._idle()
        from .desktop_service import readonly
        # Concurrent page prefetch holds the short Windows admission mutex
        # while registering a shared ticket. Treat reads like reader_connection;
        # keep writes fail-fast and never wait through long maintenance.
        with library_lock(root, timeout=0) if write else access(root, timeout=.25):
            connection = closing(connect(root / LIB_DB_NAME)) if write else readonly(root)
            with connection as conn:
                if not reader.has_reader(conn):
                    raise ValueError('阅读编辑需要先显式升级资料库。')
                if write:
                    with conn:
                        conn.execute('BEGIN IMMEDIATE')
                        result = _dispatch(desktop, root, conn, method, params)
                else:
                    if method == 'hit-pages':conn.execute('BEGIN')
                    result = _dispatch(desktop, root, conn, method, params)
        if method == 'labels-apply':
            desktop._reader_label_previews[params['token']]['result'] = dict(result)
        if method == 'commit' and result.get('saved') and params.get('draft_id'):
            try:
                closed = reader_drafts.discard(result.get('libraryUuid') or _library_id(root), root, params['draft_id'], params['seq'])
                result['draftClosed'] = closed['discarded']
            except Exception as exc:
                # The formal library transaction has already committed. A local
                # recovery-store failure must never turn that into a failed save.
                import logging
                logging.getLogger(__name__).warning('reader draft cleanup incomplete: %s', type(exc).__name__)
                result['draftClosed'] = False
                result['draftWarning'] = '正文已保存，草稿清理未完成；可在恢复列表中核对后移除。'
        return result | {'generation': desktop.generation}


def _library_id(root):
    with closing(connect(root / LIB_DB_NAME)) as conn:
        return reader.library_uuid(conn)
