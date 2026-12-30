"""Reader data operations. Callers own the connection and write transaction.

Text offsets are Unicode code points into unnormalised ``pages.ocr_text``.
Original source files are never written by this module.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid

from . import repo
from .edition_scope import adopted
from .textnorm import prepare_for_index

TEXT_WINDOW = 120_000
MAX_PAGE_TEXT = 32 * 1024 * 1024


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def has_reader(conn) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_identity'").fetchone())


def _id(value, label='目标'):
    if type(value) is not int or value < 1:
        raise ValueError(f'{label} ID 无效。')
    return value


def _string(value, label, maximum=4096, *, empty=True):
    if not isinstance(value, str) or len(value) > maximum or '\0' in value or (not empty and not value.strip()):
        raise ValueError(f'{label}无效。')
    # Reject unpaired surrogates before hashing, writing or protocol encoding.
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise ValueError(f'{label}含无效 Unicode 字符。') from None
    return value


def library_uuid(conn):
    if not has_reader(conn):
        return ''
    row = conn.execute('SELECT library_uuid FROM library_identity WHERE singleton=1').fetchone()
    return row[0] if row else ''


def document(conn, doc_id):
    row = conn.execute('SELECT * FROM documents WHERE id=?', (_id(doc_id, '文献'),)).fetchone()
    if row is None:
        raise ValueError('文献不存在或已删除。')
    return row


def target_page(conn, doc_id, *, page_id=None, page_uuid=None, page_no=None):
    document(conn, doc_id)
    if page_id is not None:
        row = conn.execute(f"SELECT * FROM {adopted(conn,'pages')} WHERE id=? AND document_id=?", (_id(page_id, '页面'), doc_id)).fetchone()
    elif page_uuid:
        row = conn.execute(f"SELECT * FROM {adopted(conn,'pages')} WHERE uuid=? AND document_id=?", (_string(page_uuid, '页面身份', 64), doc_id)).fetchone()
    else:
        row = conn.execute(f"SELECT * FROM {adopted(conn,'pages')} WHERE document_id=? AND page_no=?", (doc_id, _id(page_no, '扫描页'))).fetchone()
    if row is None or page_uuid is not None and ('uuid' not in row.keys() or row['uuid'] != page_uuid):
        raise ValueError('页面已删除或身份与文献不匹配。')
    return row


def page_identity(conn, doc_id, page_no):
    """Finite target-page queries; compatible with a read-only schema-11 library."""
    page = target_page(conn, doc_id, page_no=page_no)
    doc = document(conn, doc_id)
    reader = has_reader(conn)
    refs = []
    if reader:
        refs = [{'fileId': r['file_id'], 'sourcePageNo': r['source_page_no'], 'role': r['role']}
                for r in conn.execute('''SELECT l.* FROM page_source_links l JOIN files f ON f.id=l.file_id
                    WHERE l.page_id=? AND f.document_id=? AND f.content_hash=l.source_hash
                    AND l.confirmed=1 ORDER BY l.role,l.file_id,l.source_page_no LIMIT 100''', (page['id'], doc_id))]
    source = conn.execute('SELECT file_ext FROM files WHERE id=? AND document_id=?', (page['source_file_id'], doc_id)).fetchone()
    return {'pageId': page['id'], 'pageUuid': page['uuid'] if reader else '',
            'documentUuid': doc['uuid'] if reader else '', 'libraryUuid': library_uuid(conn),
            'textFormat': 'markdown' if source and source[0] == '.md' else 'plain', 'sourceRefs': refs}


def identity(conn, doc_id, offset=0, limit=100):
    doc = document(conn, doc_id)
    offset, limit = pagination(offset, limit)
    total = conn.execute(f"SELECT COUNT(*) FROM {adopted(conn,'pages')} WHERE document_id=?", (doc_id,)).fetchone()[0]
    pages = []
    for page in conn.execute(f"SELECT * FROM {adopted(conn,'pages')} WHERE document_id=? ORDER BY page_no LIMIT ? OFFSET ?", (doc_id, limit, offset)):
        pages.append(page_identity(conn, doc_id, page['page_no']) | {'id': page['id'], 'uuid': page['uuid'],
            'pageNo': page['page_no'], 'textVersion': text_hash(page['ocr_text'] or '')})
    return {'libraryUuid': library_uuid(conn), 'doc': {'id': doc_id, 'uuid': doc['uuid'], 'title': doc['title']},
            'pages': pages, 'total': total, 'offset': offset, 'nextOffset': offset + len(pages)}


def pagination(offset=0, limit=100):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('分页参数无效。')
    return offset, limit


def link_source(conn, page_id, file_id, source_page_no, *, basis='page-plan', role='body', confirmed=True):
    if not has_reader(conn):
        return
    page = conn.execute('SELECT document_id FROM pages WHERE id=?', (_id(page_id),)).fetchone()
    source = conn.execute('SELECT document_id,content_hash FROM files WHERE id=?', (_id(file_id),)).fetchone()
    if not page or not source or page[0] != source[0] or role not in {'body', 'comparison'}:
        raise ValueError('来源文件不属于此页面。')
    _id(source_page_no, '原件页')
    conn.execute('''INSERT INTO page_source_links(page_id,file_id,source_page_no,role,basis,confirmed,source_hash)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT(page_id,file_id,source_page_no,role)
        DO UPDATE SET basis=excluded.basis,confirmed=excluded.confirmed,source_hash=excluded.source_hash''',
        (page_id, file_id, source_page_no, role, basis, int(bool(confirmed)), source[1]))


def source_links(conn, doc_id, page=None, offset=0, limit=100):
    document(conn, doc_id)
    offset, limit = pagination(offset, limit)
    where, args = 'p.document_id=?', [doc_id]
    if page is not None:
        where += ' AND p.id=?'
        args.append(page['id'])
    query = '''FROM page_source_links l JOIN pages p ON p.id=l.page_id JOIN files f ON f.id=l.file_id
               WHERE ''' + where + ' AND f.document_id=p.document_id AND f.content_hash=l.source_hash'
    total = conn.execute('SELECT COUNT(*) ' + query, args).fetchone()[0]
    rows = [{'pageId': r['page_id'], 'pageUuid': r['uuid'], 'fileId': r['file_id'],
             'sourcePageNo': r['source_page_no'], 'role': r['role'], 'basis': r['basis'],
             'confirmed': bool(r['confirmed']), 'sourceHash': r['source_hash']}
            for r in conn.execute('SELECT l.*,p.uuid ' + query + ' ORDER BY p.page_no,l.file_id LIMIT ? OFFSET ?', [*args, limit, offset])]
    return {'rows': rows, 'total': total, 'offset': offset, 'nextOffset': offset + len(rows)}


def annotation_json(row):
    result = {'id': row['id'], 'pageId': row['page_id'], 'textVersion': row['text_version'],
            'ranges': json.loads(row['ranges_json']), 'exact': row['exact'], 'prefix': row['prefix'],
            'suffix': row['suffix'], 'status': row['status'], 'kind': row['kind'], 'note': row['note']}
    if row['color'] is not None:
        result['color'] = row['color']
    if row['display_exact'] is not None:
        result['displayExact'] = row['display_exact']
    return result


def annotations(conn, page_id, offset=0, limit=100):
    offset, limit = pagination(offset, limit)
    total = conn.execute('SELECT COUNT(*) FROM reader_annotations WHERE page_id=?', (page_id,)).fetchone()[0]
    rows, used = [], 0
    for row in conn.execute('SELECT * FROM reader_annotations WHERE page_id=? ORDER BY id LIMIT ? OFFSET ?', (page_id, limit, offset)):
        item = annotation_json(row)
        size = len(json.dumps(item, ensure_ascii=False).encode('utf-8'))
        if rows and used + size > 750_000:
            break
        rows.append(item)
        used += size
    return {'rows': rows, 'total': total, 'offset': offset, 'nextOffset': offset + len(rows)}


def _ranges(value, text):
    if not isinstance(value, list) or not 1 <= len(value) <= 64:
        raise ValueError('标记须有 1–64 个文本范围。')
    result, last = [], -1
    for span in value:
        if not isinstance(span, dict) or type(span.get('start')) is not int or type(span.get('end')) is not int:
            raise ValueError('标记偏移须为 Unicode 码点整数。')
        a, b = span['start'], span['end']
        if not 0 <= a < b <= len(text) or a < last:
            raise ValueError('标记范围越界或重叠。')
        result.append({'start': a, 'end': b})
        last = b
    return result


def _range_identity(ranges):
    result = []
    for span in ranges:
        if result and result[-1][1] == span['start']:
            result[-1] = (result[-1][0], span['end'])
        else:
            result.append((span['start'], span['end']))
    return result


def upsert_annotation(conn, page, values):
    if not isinstance(values, dict):
        raise ValueError('标记参数无效。')
    if values.get('deleted'):
        raise ValueError('请通过取消标记操作或保存草稿删除标记。')
    text = page['ocr_text'] or ''
    version = text_hash(text)
    expected = values.get('text_version', values.get('textVersion', version))
    if expected != version:
        return {'saved': False, 'conflict': True, 'textVersion': version}
    status = values.get('status', 'resolved')
    if status not in {'resolved', 'needs_review', 'orphaned'}:
        raise ValueError('标记定位状态无效。')
    if status == 'resolved':
        ranges = _ranges(values.get('ranges'), text)
        exact = ''.join(text[r['start']:r['end']] for r in ranges)
    else:
        ranges = values.get('ranges', [])
        if not isinstance(ranges, list) or len(ranges) > 64 or any(not isinstance(r, dict) or type(r.get('start')) is not int or type(r.get('end')) is not int or not 0 <= r['start'] < r['end'] <= MAX_PAGE_TEXT for r in ranges):
            raise ValueError('待重定位标记的旧范围无效。')
        exact = _string(values.get('exact', ''), '标记摘录', 8192)
    if len(exact) > 8192:
        raise ValueError('单条标记摘录过长，请拆分标记。')
    supplied = values.get('exact', exact)
    if status == 'resolved' and supplied != exact:
        raise ValueError('标记摘录与当前正文不匹配。')
    kind = values.get('kind', 'highlight')
    color = values.get('color')
    if kind not in {'highlight', 'underline', 'note'} or color not in {None, 'yellow', 'green', 'blue', 'pink', 'purple'}:
        raise ValueError('标记类型或颜色无效。')
    ident = _string(values.get('id') or uuid.uuid4().hex, '标记身份', 128, empty=False)
    old = conn.execute('SELECT * FROM reader_annotations WHERE id=?', (ident,)).fetchone()
    if old and old['page_id'] != page['id']:
        raise ValueError('标记身份不属于此页面。')
    note = _string(values.get('note', ''), '备注', 4000)
    if status == 'resolved':
        prefix, suffix = text[max(0, ranges[0]['start'] - 64):ranges[0]['start']], text[ranges[-1]['end']:ranges[-1]['end'] + 64]
    else:
        prefix, suffix = _string(values.get('prefix', ''), '摘录前文', 64), _string(values.get('suffix', ''), '摘录后文', 64)
    display = values.get('displayExact')
    if display is not None:
        _string(display, '显示摘录', 8192)
    if status == 'resolved':
        for duplicate in conn.execute('''SELECT * FROM reader_annotations
            WHERE page_id=? AND text_version=? AND kind=? AND status='resolved' AND id!=? ORDER BY id''',
            (page['id'], version, kind, ident)):
            if _range_identity(json.loads(duplicate['ranges_json'])) == _range_identity(ranges) and (kind != 'note' or duplicate['note'] == note):
                if old:
                    if old['kind'] != kind or _range_identity(json.loads(old['ranges_json'])) != _range_identity(ranges) or (kind == 'note' and old['note'] != note):
                        raise ValueError('该位置已有相同标记。')
                    break
                return {'saved': True, 'duplicate': True, 'row': annotation_json(duplicate)}
    conn.execute('''INSERT INTO reader_annotations(id,page_id,text_version,ranges_json,exact,display_exact,prefix,suffix,status,kind,color,note)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET text_version=excluded.text_version,
        ranges_json=excluded.ranges_json,exact=excluded.exact,prefix=excluded.prefix,suffix=excluded.suffix,
        display_exact=excluded.display_exact,status=excluded.status,kind=excluded.kind,color=excluded.color,note=excluded.note,updated_at=datetime('now')''',
        (ident, page['id'], version, json.dumps(ranges), exact, display, prefix, suffix, status, kind, color, note))
    bump(conn, page['document_id'])
    return {'saved': True, 'row': annotation_json(conn.execute('SELECT * FROM reader_annotations WHERE id=?', (ident,)).fetchone())}


def remove_annotations(conn, page, ids, *, expected_version=None):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 1000:
        raise ValueError('请选择 1–1000 条标记。')
    ids = list(dict.fromkeys(_string(ident, '标记身份', 128, empty=False) for ident in ids))
    version = text_hash(page['ocr_text'] or '')
    if expected_version is not None and expected_version != version:
        return {'removed': 0, 'conflict': True, 'textVersion': version}
    removed = conn.execute('DELETE FROM reader_annotations WHERE page_id=? AND id IN (' + ','.join('?' for _ in ids) + ')',
                           [page['id'], *ids]).rowcount
    if removed:
        bump(conn, page['document_id'])
    return {'removed': removed}


def _remove_draft_annotations(conn, page, values):
    for value in values:
        if not isinstance(value, dict):
            raise ValueError('标记映射参数无效。')
        if value.get('deleted') is not True:
            continue
        ident = _string(value.get('id'), '标记身份', 128, empty=False)
        old = conn.execute('SELECT * FROM reader_annotations WHERE id=?', (ident,)).fetchone()
        if not old:
            continue
        if old['page_id'] != page['id']:
            raise ValueError('标记身份不属于此页面。')
        snapshot = annotation_json(old)
        if any(snapshot.get(key) != value.get(key) for key in ('textVersion', 'ranges', 'kind', 'color', 'note', 'status')):
            raise ValueError('待取消的标记已被其他标签修改，请重新核对；草稿已保留。')
        conn.execute('DELETE FROM reader_annotations WHERE id=?', (ident,))
        bump(conn, page['document_id'])


def resolve_selector(text, selector):
    """Resolve only exact unique quotations, never fuzzy-neighbour matches."""
    exact = selector.get('exact', '')
    ranges = selector.get('ranges', [])
    if not isinstance(exact, str) or not exact:
        return {'status': 'orphaned', 'ranges': []}
    if selector.get('textVersion') == text_hash(text):
        try:
            checked = _ranges(ranges, text)
            if ''.join(text[r['start']:r['end']] for r in checked) == exact:
                return {'status': 'resolved', 'ranges': checked}
        except ValueError:
            pass
    if len(ranges) > 1:
        return {'status': 'needs_review', 'ranges': ranges}
    prefix, suffix = selector.get('prefix', ''), selector.get('suffix', '')
    hits, at = [], 0
    while len(hits) < 2:
        at = text.find(exact, at)
        if at < 0:
            break
        end = at + len(exact)
        if (not prefix or text[max(0, at - len(prefix)):at] == prefix) and (not suffix or text[end:end + len(suffix)] == suffix):
            hits.append({'start': at, 'end': end})
        at += 1
    if len(hits) == 1:
        return {'status': 'resolved', 'ranges': hits}
    return {'status': 'needs_review' if exact in text else 'orphaned', 'ranges': ranges}


def reanchor_annotations(conn, page_id, text):
    for row in conn.execute('SELECT * FROM reader_annotations WHERE page_id=?', (page_id,)).fetchall():
        result = resolve_selector(text, annotation_json(row))
        conn.execute('UPDATE reader_annotations SET ranges_json=?,status=?,text_version=?,updated_at=datetime(\'now\') WHERE id=?',
                     (json.dumps(result['ranges']), result['status'], text_hash(text), row['id']))


def bump(conn, doc_id):
    conn.execute("UPDATE documents SET reader_revision=reader_revision+1,updated_at=datetime('now','localtime') WHERE id=?", (doc_id,))


def _text_payload(text, offset=0):
    if type(offset) is not int or offset < 0:
        raise ValueError('文本偏移无效。')
    end = min(len(text), offset + TEXT_WINDOW)
    return {'text': text[offset:end], 'totalChars': len(text), 'nextOffset': end}


def save_text(conn, page, new_text, *, expected_version, commit_id, origin='manual', mapped_annotations=None):
    """No commit/connection ownership here: text, prior slot, FTS and annotations are atomic."""
    _string(new_text, '正文', MAX_PAGE_TEXT)
    _string(commit_id, '提交身份', 128, empty=False)
    current = conn.execute('SELECT * FROM pages WHERE id=? AND uuid=?', (page['id'], page['uuid'])).fetchone()
    if current is None:
        raise ValueError('页面已删除或替换。')
    current_text = current['ocr_text'] or ''
    version = text_hash(current_text)
    if mapped_annotations is not None and (not isinstance(mapped_annotations, list) or len(mapped_annotations) > 1000):
        raise ValueError('本次标记映射数量无效。')
    request_hash = text_hash(json.dumps([page['uuid'], expected_version, text_hash(new_text), origin, mapped_annotations or []], ensure_ascii=False, sort_keys=True))
    receipt = conn.execute('SELECT * FROM reader_commits WHERE commit_id=?', (commit_id,)).fetchone()
    if receipt:
        if receipt['page_id'] != page['id'] or receipt['request_hash'] != request_hash:
            raise ValueError('提交身份已用于不同内容。')
        return _save_result(conn, current, current_text) | {'saved': True, 'replayed': True, 'commitId': commit_id,
                'commitTextVersion': receipt['result_hash']}
    if expected_version != version:
        return _save_result(conn, current, current_text) | {'saved': False, 'conflict': True, 'commitId': commit_id}
    tracking = 'head_revision_id' in current.keys()
    if tracking and new_text != current_text:
        from . import edition_history
        old_revision = current['head_revision_id'] or edition_history.append(conn,page['id'],current_text)
        edition_history.remember_marks(conn,page['id'],old_revision)
    _remove_draft_annotations(conn, current, mapped_annotations or [])
    changed = new_text != current_text
    metadata_changed = current['ocr_status'] != 'done' or current['review_status'] != 'corrected'
    if changed or metadata_changed:
        norm, seg = prepare_for_index(new_text)
        engine = current['ocr_engine'] or 'manual'
        if not engine.endswith('+corrected') and engine != 'manual':
            engine += '+corrected'
        conn.execute("UPDATE pages SET ocr_text=?,ocr_text_norm=?,ocr_text_seg=?,ocr_status='done',review_status='corrected',ocr_engine=? WHERE id=?",
                     (new_text, norm, seg, engine, page['id']))
        if changed:
            repo.invalidate_page_vector(conn, page['id'])
            reanchor_annotations(conn, page['id'], new_text)
        elif metadata_changed:
            bump(conn, page['document_id'])
        repo.log(conn, 'ocr-edit' if origin == 'manual' else 'reader-restore', document_id=page['document_id'],
                 detail=f"page {page['page_no']} {origin} ({len(current_text)} → {len(new_text)} 字符)")
    if mapped_annotations:
        updated = conn.execute('SELECT * FROM pages WHERE id=?', (page['id'],)).fetchone()
        for values in mapped_annotations:
            if not isinstance(values, dict):
                raise ValueError('标记映射参数无效。')
            if values.get('deleted') is True:
                continue
            value = dict(values, textVersion=text_hash(new_text))
            value.pop('text_version', None)
            old = conn.execute('SELECT * FROM reader_annotations WHERE id=?', (value.get('id'),)).fetchone()
            if old:
                if old['page_id'] != page['id']:
                    raise ValueError('标记身份不属于此页面。')
                latest = annotation_json(old)
                if value.get('status', 'resolved') == 'resolved':
                    # A text draft carries position updates, not an optimistic
                    # replacement of another tab's newer note or styling.
                    latest.update({key: value[key] for key in ('ranges', 'exact', 'prefix', 'suffix', 'status', 'displayExact') if key in value})
                # Otherwise keep the conservative result already obtained from
                # the formal selector. Never replace it with stale draft ranges.
                value = latest
            elif value.get('draftOnly') is not True:
                # A formal mark deleted by another tab stays deleted. Only a
                # mark explicitly created in this text draft may be inserted.
                continue
            elif value.get('status', 'resolved') != 'resolved':
                value['status'] = 'needs_review'
            value.pop('draftOnly', None)
            result = upsert_annotation(conn, updated, value)
            if not result.get('saved'):
                raise ValueError('标记映射与新正文不一致，正文未保存。')
    if tracking and (changed or not current['head_revision_id']):
        from . import edition_history
        edition_history.append(conn,page['id'],new_text)
    conn.execute('INSERT INTO reader_commits(commit_id,page_id,request_hash,result_hash,expected_version) VALUES(?,?,?,?,?)',
                 (commit_id, page['id'], request_hash, text_hash(new_text), expected_version))
    return _save_result(conn, current, new_text) | {'saved': True, 'changed': changed, 'updated': changed or metadata_changed, 'commitId': commit_id}


def _save_result(conn, page, text):
    marks = annotations(conn, page['id'])
    return {'pageId': page['id'], 'pageUuid': page['uuid'], 'textVersion': text_hash(text),
            'previousAvailable': bool(conn.execute('SELECT 1 FROM page_previous_text WHERE page_id=?', (page['id'],)).fetchone()),
            'annotations': marks['rows'], 'annotationsTotal': marks['total']} | _text_payload(text)


def previous_text(conn, page, offset=0):
    previous = conn.execute('SELECT text FROM page_previous_text WHERE page_id=?', (page['id'],)).fetchone()
    return {'available': previous is not None, 'textVersion': text_hash(previous[0]) if previous else None,
            'currentTextVersion': text_hash(page['ocr_text'] or '')} | _text_payload(previous[0] if previous else '', offset)


def restore_text(conn, page, *, expected_version, commit_id, previous_version=None):
    previous = conn.execute('SELECT text FROM page_previous_text WHERE page_id=?', (page['id'],)).fetchone()
    # A replay must use the original request hash even though the previous slot has swapped.
    receipt = conn.execute('SELECT * FROM reader_commits WHERE commit_id=?', (commit_id,)).fetchone()
    if receipt:
        request_hash = text_hash(json.dumps([page['uuid'], expected_version, receipt['result_hash'], 'restore', []], ensure_ascii=False, sort_keys=True))
        if receipt['page_id'] != page['id'] or receipt['request_hash'] != request_hash:
            raise ValueError('提交身份不属于此页面。')
        return _save_result(conn, page, page['ocr_text'] or '') | {'saved': True, 'replayed': True, 'commitId': commit_id}
    if previous is None:
        raise ValueError('没有可恢复的上一版本。')
    if previous_version and previous_version != text_hash(previous[0]):
        return _save_result(conn, page, page['ocr_text'] or '') | {'saved': False, 'conflict': True}
    return save_text(conn, page, previous[0], expected_version=expected_version, commit_id=commit_id, origin='restore')


def outline_row(row):
    return {'id': row['id'], 'kind': row['kind'], 'parentId': row['parent_id'], 'order': row['sort_order'],
            'title': row['title'], 'level': row['level'], 'pageId': row['page_id'], 'pageNo': row['scan_page_no'],
            'pageLabel': row['book_page_label']}


def outline_list(conn, doc_id, offset=0, limit=100):
    document(conn, doc_id)
    offset, limit = pagination(offset, limit)
    total = conn.execute(f"SELECT COUNT(*) FROM {adopted(conn,'bookmarks')} WHERE document_id=?", (doc_id,)).fetchone()[0]
    rows = [outline_row(r) for r in conn.execute('''SELECT b.*,p.id AS page_id FROM bookmarks b LEFT JOIN pages p
        ON p.document_id=b.document_id AND p.page_no=b.scan_page_no WHERE b.document_id=?
        ORDER BY b.sort_order,b.id LIMIT ? OFFSET ?''', (doc_id, limit, offset))]
    return {'rows': rows, 'total': total, 'offset': offset, 'nextOffset': offset + len(rows)}


def _outline_depth(conn, doc_id, kind, parent, ident=None):
    depth = 1
    seen = {ident} if ident is not None else set()
    while parent is not None:
        if parent in seen or depth >= 64:
            raise ValueError('目录不能形成循环或超过64层。')
        seen.add(parent)
        row = conn.execute('SELECT parent_id,kind FROM bookmarks WHERE id=? AND document_id=?',
                           (_id(parent), doc_id)).fetchone()
        if not row or row['kind'] != kind:
            raise ValueError('父目录不存在或不属于同一目录类型。')
        depth += 1
        parent = row['parent_id']
    return depth


def _outline_subtree_depths(conn, doc_id, kind, ident, depth):
    rows = conn.execute('''WITH RECURSIVE descendants(id,depth) AS (
        SELECT id,? FROM bookmarks WHERE id=? UNION ALL
        SELECT b.id,d.depth+1 FROM bookmarks b JOIN descendants d ON b.parent_id=d.id WHERE d.depth<=64
    ) SELECT d.id,d.depth,b.document_id,b.kind FROM descendants d JOIN bookmarks b ON b.id=d.id''',
        (depth, ident)).fetchall()
    if any(row['depth'] > 64 or row['document_id'] != doc_id or row['kind'] != kind for row in rows):
        raise ValueError('目录子树不能形成循环、超过64层或跨文献、类型。')
    return [(row['depth'], row['id']) for row in rows]


def outline_upsert(conn, doc_id, values):
    title = _string(values.get('title'), '目录标题', 1000, empty=False)
    kind = values.get('kind', 'outline')
    if kind not in {'outline', 'bookmark'}:
        raise ValueError('目录类型无效。')
    page = target_page(conn, doc_id, page_id=values.get('page_id', values.get('pageId')), page_no=values.get('page_no', values.get('pageNo')))
    ident = values.get('id')
    old = None
    if ident is not None:
        old = conn.execute(f"SELECT * FROM {adopted(conn,'bookmarks')} WHERE id=? AND document_id=?", (_id(ident), doc_id)).fetchone()
        if not old:
            raise ValueError('目录条目不存在。')
        if old['kind'] != kind and conn.execute('SELECT 1 FROM bookmarks WHERE parent_id=? LIMIT 1', (ident,)).fetchone():
            raise ValueError('含子项的目录不能改变类型，请先处理子项。')
    same_kind = old is not None and old['kind'] == kind
    parent = values.get('parent_id', values.get('parentId', old['parent_id'] if same_kind else None))
    order = values.get('order', old['sort_order'] if same_kind else 0)
    if type(order) is not int or abs(order) > 1_000_000:
        raise ValueError('目录顺序无效。')
    level = _outline_depth(conn, doc_id, kind, parent, ident)
    label = conn.execute(f"SELECT book_page_label FROM {adopted(conn,'page_labels')} WHERE document_id=? AND scan_page_no=?", (doc_id, page['page_no'])).fetchone()
    data = (title, kind, parent, order, level, page['page_no'], label[0] if label else None)
    if old:
        depths = _outline_subtree_depths(conn, doc_id, old['kind'], ident, level)
        conn.execute('UPDATE bookmarks SET title=?,kind=?,parent_id=?,sort_order=?,level=?,scan_page_no=?,book_page_label=? WHERE id=?', (*data, ident))
        conn.executemany('UPDATE bookmarks SET level=? WHERE id=?', depths)
    else:
        ident = conn.execute('INSERT INTO bookmarks(title,kind,parent_id,sort_order,level,scan_page_no,book_page_label,document_id) VALUES(?,?,?,?,?,?,?,?)', (*data, doc_id)).lastrowid
    bump(conn, doc_id)
    row = conn.execute('''SELECT b.*,p.id AS page_id FROM bookmarks b LEFT JOIN pages p ON p.document_id=b.document_id
                          AND p.page_no=b.scan_page_no WHERE b.id=?''', (ident,)).fetchone()
    return {'saved': True, 'row': outline_row(row)}


def _outline_sibling_ids(conn, doc_id, kind, parent):
    return [row['id'] for row in conn.execute(
        f"SELECT id FROM {adopted(conn,'bookmarks')} WHERE document_id=? AND kind=? AND parent_id IS ? ORDER BY sort_order,id",
        (doc_id, kind, parent))]


def outline_move(conn, doc_id, ident, parent, before_id, expected_source_parent, expected_source_ids, expected_target_ids):
    """Move a chapter under the current transaction using the visible sibling order."""
    document(conn, doc_id)
    ident = _id(ident, '目录条目')
    if parent is not None:
        parent = _id(parent, '父目录')
    if before_id is not None:
        before_id = _id(before_id, '插入位置')
    row = conn.execute(f"SELECT parent_id FROM {adopted(conn,'bookmarks')} WHERE document_id=? AND kind='outline' AND id=?",
                       (doc_id, ident)).fetchone()
    if not row:
        raise ValueError('目录条目已改变，请刷新后重试。')
    source_parent = row['parent_id']
    if expected_source_parent is not None:
        expected_source_parent = _id(expected_source_parent, '原父目录')
    if source_parent != expected_source_parent:
        raise ValueError('目录父级已改变，请刷新后重试。')
    source = _outline_sibling_ids(conn, doc_id, 'outline', source_parent)
    target = source if source_parent == parent else _outline_sibling_ids(conn, doc_id, 'outline', parent)
    for expected, actual in ((expected_source_ids, source), (expected_target_ids, target)):
        if not isinstance(expected, list) or any(type(value) is not int for value in expected) or expected != actual:
            raise ValueError('目录顺序已改变，请刷新后重试。')
    target = [value for value in target if value != ident]
    if before_id is not None and before_id not in target:
        raise ValueError('插入位置已改变，请刷新后重试。')
    target.insert(len(target) if before_id is None else target.index(before_id), ident)
    depth = _outline_depth(conn, doc_id, 'outline', parent, ident)
    if source_parent != parent:
        depths = _outline_subtree_depths(conn, doc_id, 'outline', ident, depth)
        conn.execute('UPDATE bookmarks SET parent_id=? WHERE id=?', (parent, ident))
        conn.executemany('UPDATE bookmarks SET level=? WHERE id=?', depths)
        conn.executemany('UPDATE bookmarks SET sort_order=? WHERE id=?',
                         enumerate((value for value in source if value != ident), 1))
    conn.executemany('UPDATE bookmarks SET sort_order=? WHERE id=?', enumerate(target, 1))
    bump(conn, doc_id)
    return {'saved': True}


def outline_remove(conn, doc_id, ident):
    row = conn.execute(f"SELECT id,kind,parent_id FROM {adopted(conn,'bookmarks')} WHERE document_id=? AND id=?",
                       (doc_id, _id(ident))).fetchone()
    if not row:
        return {'removed': 0}
    if row['kind'] == 'bookmark':
        depth = _outline_depth(conn, doc_id, 'bookmark', row['parent_id'], ident)
        depths = _outline_subtree_depths(conn, doc_id, 'bookmark', ident, depth)
        # The flat bookmark view removes one bookmark and promotes its children.
        conn.execute('UPDATE bookmarks SET parent_id=? WHERE parent_id=?', (row['parent_id'], ident))
        conn.executemany('UPDATE bookmarks SET level=? WHERE id=?',
                         [(level - 1, child) for level, child in depths if child != ident])
        count = 1
    else:
        count = len(_outline_subtree_depths(conn, doc_id, 'outline', ident, 1))
    conn.execute('DELETE FROM bookmarks WHERE document_id=? AND id=?', (doc_id, ident))
    bump(conn, doc_id)
    return {'removed': count}


def label_rows(conn, doc_id, offset=0, limit=100, scan_page_no=None):
    document(conn, doc_id)
    offset, limit = pagination(offset, limit)
    where, args = 'document_id=?', [doc_id]
    if scan_page_no is not None:
        where += ' AND scan_page_no=?'
        args.append(_id(scan_page_no, '扫描页'))
    total = conn.execute(f"SELECT COUNT(*) FROM {adopted(conn,'page_labels')} WHERE " + where, args).fetchone()[0]
    rows = [{'scanPageNo': r['scan_page_no'], 'label': r['book_page_label'], 'volume': r['volume'],
             'issue': r['issue'], 'confidence': r['confidence'], 'source': r['source']}
            for r in conn.execute(f"SELECT * FROM {adopted(conn,'page_labels')} WHERE " + where + ' ORDER BY scan_page_no LIMIT ? OFFSET ?',
                                  [*args, limit, offset])]
    return {'rows': rows, 'total': total, 'offset': offset, 'nextOffset': min(total, offset + len(rows))}


_KEEP_LABEL_FIELD = object()


def label_set(conn, doc_id, scan_page_no, label, *, volume=_KEEP_LABEL_FIELD, issue=_KEEP_LABEL_FIELD):
    target_page(conn, doc_id, page_no=scan_page_no)
    _string(label, '原书页码', 200, empty=False)
    if volume is _KEEP_LABEL_FIELD or issue is _KEEP_LABEL_FIELD:
        previous = conn.execute(f"SELECT volume,issue FROM {adopted(conn,'page_labels')} WHERE document_id=? AND scan_page_no=?",
                                (doc_id, scan_page_no)).fetchone()
        if volume is _KEEP_LABEL_FIELD:
            volume = previous['volume'] if previous else None
        if issue is _KEEP_LABEL_FIELD:
            issue = previous['issue'] if previous else None
    for value in (volume, issue):
        if value is not None:
            _string(value, '卷册', 200)
    conn.execute('''INSERT INTO page_labels(document_id,scan_page_no,book_page_label,volume,issue,source,confidence)
        VALUES(?,?,?,?,?,'manual','confirmed') ON CONFLICT DO UPDATE SET
        book_page_label=excluded.book_page_label,volume=excluded.volume,issue=excluded.issue,source='manual',
        confidence='confirmed',updated_at=datetime('now','localtime')''', (doc_id, scan_page_no, label, volume, issue))
    conn.execute(f"UPDATE bookmarks SET book_page_label=? WHERE id IN(SELECT id FROM {adopted(conn,'bookmarks')} WHERE document_id=? AND scan_page_no=?)", (label, doc_id, scan_page_no))
    bump(conn, doc_id)
    return {'saved': True, 'scanPageNo': scan_page_no, 'label': label}
