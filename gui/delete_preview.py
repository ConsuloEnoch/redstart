"""删除只能从影响预览开始：固定目标、短期一次性令牌、明确确认和可恢复快照。"""
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing
from src.db import connect,LIB_DB_NAME
from src.library_lock import library_lock
from .catalogue_actions import checked_ids
from .desktop_service import readonly,within,reparse

def targets(root,ids):
    with readonly(root) as conn:
        conn.execute("BEGIN")
        return _targets(conn,ids)


def _targets(conn,ids):
    marks=','.join('?' for _ in ids)
    records=[dict(r) for r in conn.execute(f'SELECT * FROM documents WHERE id IN ({marks}) ORDER BY id',ids)]
    rows=[{key:r[key] for key in ('id','title','updated_at','page_count')} for r in records]
    pages=[(r['id'],r['document_id'],r['page_no'],r['ocr_status'],hashlib.sha256((r['ocr_text'] or '').encode()).hexdigest())
           for r in conn.execute(f'SELECT * FROM main.pages WHERE document_id IN ({marks}) ORDER BY id',ids)]
    labels=[tuple(r) for r in conn.execute(f'SELECT * FROM main.page_labels WHERE document_id IN ({marks}) ORDER BY id',ids)]
    bookmarks=[tuple(r) for r in conn.execute(f'SELECT * FROM main.bookmarks WHERE document_id IN ({marks}) ORDER BY id',ids)]
    if len(rows)!=len(ids):raise ValueError('删除目标已变化，请重新预览。')
    signature=hashlib.sha256(json.dumps([records,pages,labels,bookmarks],sort_keys=True).encode()).hexdigest()
    return rows,signature


def _draft_count(root,ids):
    from src import reader,reader_drafts
    with closing(connect(root/LIB_DB_NAME)) as conn:
        if not reader.has_reader(conn):return 0
        identity=reader.library_uuid(conn)
        uuids=[r[0] for r in conn.execute('SELECT uuid FROM documents WHERE id IN ('+','.join('?' for _ in ids)+')',ids)]
    # An unavailable draft store must not silently turn into "no unsaved work".
    return reader_drafts.list_drafts(identity,root,document_uuids=uuids,limit=1)['total']

def preview(service,generation,ids):
    root=service._library(generation);ids=checked_ids(ids);rows,signature=targets(root,ids)
    if not hasattr(service,'_delete_previews'):service._delete_previews={}
    token=uuid.uuid4().hex
    service._delete_previews[token]={'generation':generation,'ids':ids,'signature':signature,'expires':time.monotonic()+300}
    while len(service._delete_previews)>32:service._delete_previews.pop(next(iter(service._delete_previews)))
    with readonly(root) as conn:
        pages=conn.execute("SELECT count(*) FROM main.pages WHERE document_id IN ("+",".join("?" for _ in ids)+")",ids).fetchone()[0]
        editions=conn.execute("SELECT count(*) FROM document_versions WHERE document_id IN ("+",".join("?" for _ in ids)+")",ids).fetchone()[0] if conn.execute("SELECT 1 FROM sqlite_master WHERE name='document_versions'").fetchone() else None
    return {'token':token,'rows':rows,'pages':pages,'versions':editions,'draftCount':_draft_count(root,ids),'keep_files':True,'confirmation_required':True}

def confirm(service,generation,token,confirmed=False):
    if confirmed is not True:raise ValueError('必须在影响预览中明确点击确认删除；此接口拒绝直接删除。')
    record=getattr(service,'_delete_previews',{}).get(token)
    if not record or record['generation']!=generation or record['expires']<time.monotonic():raise ValueError('删除预览已失效，请重新检查。')
    root=service._library(generation);service._idle()
    with library_lock(root,timeout=0),closing(connect(root/LIB_DB_NAME)) as conn:
        if _draft_count(root,record['ids']):raise ValueError('目标有尚未提交的持久草稿，请先保存或明确放弃草稿。')
        rows,signature=_targets(conn,record['ids'])
        if signature!=record['signature']:raise ValueError('预览后目标有修改，请重新检查。')
        folder=root/'backups'
        if not within(root,folder) or folder.exists() and reparse(folder):raise ValueError('快照目录不安全，拒绝删除。')
        folder.mkdir(exist_ok=True);snapshot=folder/('before-confirmed-delete-'+uuid.uuid4().hex+'.sqlite3')
        with closing(sqlite3.connect(snapshot)) as backup:conn.backup(backup)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if _targets(conn,record["ids"])[1]!=record["signature"]:
                raise ValueError("预览后目标有修改，请重新检查。")
            conn.execute(f'DELETE FROM documents WHERE id IN ({",".join("?" for _ in record["ids"])})',record['ids'])
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='edition_chunks'").fetchone():
                conn.execute("DELETE FROM edition_chunks WHERE NOT EXISTS(SELECT 1 FROM edition_parts WHERE hash=edition_chunks.hash)")
        service._delete_previews.pop(token)
    return {'deleted':len(rows),'kept_sources':True,'recovery_database':str(snapshot),'library':service.snapshot()}
