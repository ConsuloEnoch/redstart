"""User-local recoverable drafts, separate from formal library data and layout.

Writes use monotonic per-draft sequence numbers. Closed tombstones reject late
autosaves. Chunk staging never replaces the last complete draft until finalised.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3

from .reader import _string, TEXT_WINDOW, MAX_PAGE_TEXT
from .runtime_paths import runtime_dir


def store_path(*, create=True):
    root = runtime_dir()
    # runtime_dir's last-resort temporary fallback is suitable for caches, not drafts.
    explicit = os.environ.get('SK_RUNTIME_DIR', '').strip()
    expected = Path(explicit) if explicit else (Path(os.environ['LOCALAPPDATA']) / 'ShiliaoKB'
                if os.name == 'nt' and os.environ.get('LOCALAPPDATA') else Path.home() / '.shiliao')
    if root.resolve() != expected.resolve():
        raise OSError('用户持久草稿目录不可写；输入保留在当前编辑器，尚未持久保存。')
    folder = root / 'reader'
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder / 'reader-drafts.v1.sqlite3'


@contextmanager
def connection(path=None):
    conn = sqlite3.connect(str(path or store_path()), timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=FULL')
        conn.executescript('''CREATE TABLE IF NOT EXISTS drafts(
          draft_id TEXT PRIMARY KEY,library_uuid TEXT NOT NULL,library_path TEXT NOT NULL,
          document_uuid TEXT NOT NULL,page_uuid TEXT NOT NULL,doc_id INTEGER NOT NULL,page_id INTEGER NOT NULL,
          base_version TEXT NOT NULL,seq INTEGER NOT NULL,text TEXT NOT NULL DEFAULT '',
          annotations_json TEXT NOT NULL DEFAULT '[]',state TEXT NOT NULL DEFAULT 'open',updated_at TEXT NOT NULL DEFAULT (datetime('now')));
          CREATE INDEX IF NOT EXISTS drafts_target ON drafts(library_uuid,page_uuid,state);
          CREATE TABLE IF NOT EXISTS staging(draft_id TEXT PRIMARY KEY,seq INTEGER NOT NULL,text TEXT NOT NULL,
            metadata TEXT NOT NULL,total_chars INTEGER NOT NULL);''')
        if 'annotations_json' not in {r[1] for r in conn.execute('PRAGMA table_info(drafts)')}:
            conn.execute("ALTER TABLE drafts ADD COLUMN annotations_json TEXT NOT NULL DEFAULT '[]'")
            conn.commit()
        yield conn
    finally:
        conn.close()


def _seq(value):
    if type(value) is not int or not 0 <= value <= 9_007_199_254_740_991:
        raise ValueError('草稿序号无效。')
    return value


def _metadata(identity, library_path, base_version):
    for key in ('libraryUuid', 'documentUuid', 'pageUuid'):
        _string(identity.get(key), '草稿目标身份', 64, empty=False)
    _string(base_version, '草稿基础版本', 64, empty=False)
    return {'library_uuid': identity['libraryUuid'], 'library_path': str(Path(library_path).resolve()),
            'document_uuid': identity['documentUuid'], 'page_uuid': identity['pageUuid'],
            'doc_id': identity['docId'], 'page_id': identity['pageId'], 'base_version': base_version}


def put(identity, library_path, draft_id, seq, text, base_version, *, offset=0, complete=True,
        total_chars=None, annotations=None, path=None):
    _string(draft_id, '草稿身份', 128, empty=False)
    _string(text, '草稿正文分块', TEXT_WINDOW)
    _seq(seq)
    if type(offset) is not int or offset < 0 or type(complete) is not bool:
        raise ValueError('草稿分块参数无效。')
    total = offset + len(text) if total_chars is None else total_chars
    if type(total) is not int or not 0 <= total <= MAX_PAGE_TEXT or offset + len(text) > total:
        raise ValueError('草稿正文长度无效。')
    meta = _metadata(identity, library_path, base_version)
    if annotations is not None and (not isinstance(annotations, list) or len(annotations) > 1000):
        raise ValueError('草稿标记数量无效。')
    encoded_annotations = json.dumps(annotations or [], ensure_ascii=False, allow_nan=False)
    _string(encoded_annotations, '草稿标记', 750_000)
    if len(encoded_annotations.encode('utf-8')) > 750_000:
        raise ValueError('草稿标记超过单次恢复预算。')
    meta['annotations_json'] = encoded_annotations
    with connection(path) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        old = conn.execute('SELECT * FROM drafts WHERE draft_id=?', (draft_id,)).fetchone()
        if old:
            if any(old[key] != meta[key] for key in ('library_uuid', 'library_path')):
                raise ValueError('草稿身份已绑定其他资料或库副本。')
            if old['state'] == 'closed' or old['seq'] > seq:
                return {'saved': False, 'draftId': draft_id, 'seq': old['seq'], 'stale': True, 'closed': old['state'] == 'closed'}
            if any(old[key] != meta[key] for key in ('document_uuid', 'page_uuid')):
                raise ValueError('草稿身份已绑定其他页面。')
            if old['seq'] == seq:
                if complete and old['text'][offset:offset + len(text)] == text and offset + len(text) == len(old['text']) == total and old['base_version'] == base_version and (annotations is None or old['annotations_json'] == encoded_annotations):
                    return {'saved': True, 'draftId': draft_id, 'seq': seq, 'replayed': True}
                return {'saved': False, 'draftId': draft_id, 'seq': seq, 'stale': True}
        stage = conn.execute('SELECT * FROM staging WHERE draft_id=?', (draft_id,)).fetchone()
        if stage and stage['seq'] == seq and offset > 0 and annotations is None:
            encoded_annotations = json.loads(stage['metadata']).get('annotations_json', '[]')
            meta['annotations_json'] = encoded_annotations
        if stage and stage['seq'] > seq:
            return {'saved': False, 'draftId': draft_id, 'seq': stage['seq'], 'stale': True}
        if offset == 0:
            assembled = text
        else:
            if stage and stage['seq'] == seq and json.loads(stage['metadata']) == meta and stage['text'][offset:offset + len(text)] == text and offset + len(text) <= len(stage['text']):
                return {'saved': False, 'staged': True, 'replayed': True, 'draftId': draft_id, 'seq': seq, 'nextOffset': len(stage['text'])}
            if not stage or stage['seq'] != seq or len(stage['text']) != offset or json.loads(stage['metadata']) != meta or stage['total_chars'] != total:
                raise ValueError('草稿分块顺序或版本不一致；上一完整草稿仍保留。')
            assembled = stage['text'] + text
        if not complete:
            conn.execute('INSERT INTO staging(draft_id,seq,text,metadata,total_chars) VALUES(?,?,?,?,?) ON CONFLICT(draft_id) DO UPDATE SET seq=excluded.seq,text=excluded.text,metadata=excluded.metadata,total_chars=excluded.total_chars',
                         (draft_id, seq, assembled, json.dumps(meta, sort_keys=True), total))
            return {'saved': False, 'staged': True, 'draftId': draft_id, 'seq': seq, 'nextOffset': len(assembled)}
        if len(assembled) != total:
            raise ValueError('草稿尚未完整接收；上一完整草稿仍保留。')
        conn.execute('''INSERT INTO drafts(draft_id,library_uuid,library_path,document_uuid,page_uuid,doc_id,page_id,base_version,seq,text,annotations_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(draft_id) DO UPDATE SET base_version=excluded.base_version,
            seq=excluded.seq,text=excluded.text,annotations_json=excluded.annotations_json,state='open',updated_at=datetime('now')''',
            (draft_id, meta['library_uuid'], meta['library_path'], meta['document_uuid'], meta['page_uuid'],
             meta['doc_id'], meta['page_id'], base_version, seq, assembled, encoded_annotations))
        conn.execute('DELETE FROM staging WHERE draft_id=?', (draft_id,))
        return {'saved': True, 'draftId': draft_id, 'seq': seq}


def _public(row):
    return {'draftId': row['draft_id'], 'seq': row['seq'], 'docId': row['doc_id'], 'pageId': row['page_id'],
            'pageUuid': row['page_uuid'], 'documentUuid': row['document_uuid'], 'libraryUuid': row['library_uuid'],
            'baseVersion': row['base_version'], 'state': row['state'], 'updatedAt': row['updated_at'], 'totalChars': len(row['text'])}


def get(library_id, library_path, draft_id, *, offset=0, path=None, full=False):
    _string(draft_id, '草稿身份', 128, empty=False)
    if type(offset) is not int or offset < 0:
        raise ValueError('草稿偏移无效。')
    if path is None:
        path = store_path(create=False)
        if not path.exists():
            return {'draft': None}
    with connection(path) as conn:
        row = conn.execute('SELECT * FROM drafts WHERE draft_id=? AND library_uuid=? AND library_path=? AND state=\'open\'',
                           (draft_id, library_id, str(Path(library_path).resolve()))).fetchone()
        if not row:
            return {'draft': None}
        end = len(row['text']) if full else min(len(row['text']), offset + TEXT_WINDOW)
        extra = {'annotations': json.loads(row['annotations_json'])} if offset == 0 else {}
        return {'draft': _public(row) | {'text': row['text'][offset:end]} | extra, 'totalChars': len(row['text']), 'nextOffset': end}


def list_drafts(library_id, library_path, *, doc_ids=None, document_uuids=None, offset=0, limit=100, path=None):
    from .reader import pagination
    pagination(offset, limit)
    where, params = "library_uuid=? AND library_path=? AND state='open'", [library_id, str(Path(library_path).resolve())]
    if doc_ids is not None:
        if not doc_ids:
            return {'rows': [], 'total': 0, 'offset': offset, 'nextOffset': offset}
        where += ' AND doc_id IN (' + ','.join('?' for _ in doc_ids) + ')'
        params.extend(doc_ids)
    if document_uuids is not None:
        if not document_uuids:
            return {'rows': [], 'total': 0, 'offset': offset, 'nextOffset': offset}
        where += ' AND document_uuid IN (' + ','.join('?' for _ in document_uuids) + ')'
        params.extend(document_uuids)
    if path is None:
        path = store_path(create=False)
        if not path.exists():
            return {'rows': [], 'total': 0, 'offset': offset, 'nextOffset': offset}
    with connection(path) as conn:
        total = conn.execute('SELECT COUNT(*) FROM drafts WHERE ' + where, params).fetchone()[0]
        rows = [_public(row) for row in conn.execute('SELECT * FROM drafts WHERE ' + where + ' ORDER BY updated_at DESC,draft_id LIMIT ? OFFSET ?', [*params, limit, offset])]
        return {'rows': rows, 'total': total, 'offset': offset, 'nextOffset': offset + len(rows)}


def discard(library_id, library_path, draft_id, seq, *, path=None):
    _seq(seq)
    _string(draft_id, '草稿身份', 128, empty=False)
    with connection(path) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM drafts WHERE draft_id=?', (draft_id,)).fetchone()
        stage = conn.execute('SELECT * FROM staging WHERE draft_id=?', (draft_id,)).fetchone()
        if row and (row['library_uuid'] != library_id or row['library_path'] != str(Path(library_path).resolve())):
            raise ValueError('草稿不属于此资料库。')
        if row and row['seq'] > seq or stage and stage['seq'] > seq:
            return {'discarded': False, 'draftId': draft_id, 'seq': max(row['seq'] if row else 0, stage['seq'] if stage else 0), 'stale': True}
        if not row and stage:
            meta = json.loads(stage['metadata'])
            if meta['library_uuid'] != library_id or meta['library_path'] != str(Path(library_path).resolve()):
                raise ValueError('草稿不属于此资料库。')
            conn.execute('INSERT INTO drafts(draft_id,library_uuid,library_path,document_uuid,page_uuid,doc_id,page_id,base_version,seq,text,state) VALUES(?,?,?,?,?,?,?,?,?,\'\',\'closed\')',
                         (draft_id, meta['library_uuid'], meta['library_path'], meta['document_uuid'], meta['page_uuid'], meta['doc_id'], meta['page_id'], meta['base_version'], seq))
        elif row:
            conn.execute("UPDATE drafts SET state='closed',text='',annotations_json='[]',seq=?,updated_at=datetime('now') WHERE draft_id=?", (seq, draft_id))
        else:
            conn.execute("INSERT INTO drafts(draft_id,library_uuid,library_path,document_uuid,page_uuid,doc_id,page_id,base_version,seq,text,state) VALUES(?,?,?,'','',0,0,'',?,'','closed')",
                         (draft_id, library_id, str(Path(library_path).resolve()), seq))
        conn.execute('DELETE FROM staging WHERE draft_id=?', (draft_id,))
        return {'discarded': True, 'draftId': draft_id, 'seq': seq}
