"""Previews are local and disposable. Receipts and failures use real synthetic jobs."""
from contextlib import closing
import json
import threading
import uuid

import pytest

from gui import ocr_preview, task_batches
from gui.business_actions import submit_process
from gui.reader_service import close_monitor
from src.db import connect, LIB_DB_NAME
from src.model_access.contracts import ModelError, ProcessingCancelled
from src.ocredit import edit_page_with_text
from src.ocr_usage import batch_usage
from test_cloud_protocols import server
from test_desktop_service import finish
from test_document_imports import setup
from test_pdf_text_import import make_pdf, options, import_pdf


@pytest.fixture
def trial(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch)
    monkeypatch.setenv('NATIVE_TOKEN','synthetic')
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    source=make_pdf(tmp_path/'book.pdf',[
        'Leaf 1', 'A synthetic chapter about trade at the river ports.', 'Leaf 3', 'Leaf 4'])
    assert import_pdf(app,tasks,source,None,'store').state=='done'
    edit_page_with_text(app.root,1,1,'校对稿')
    with server() as remote:
        try:
            yield app,tasks,remote,options(remote)
        finally:
            close_monitor(app)


def snapshot(app):
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        return [conn.execute('SELECT count(*) FROM '+name).fetchone()[0]
                for name in ('jobs','parse_requests','ingest_log','library_ingestion_defaults')]


def test_pending_filter_and_preview_are_offline_and_match_submission(trial):
    app,tasks,remote,opts=trial
    before=snapshot(app)
    pending=ocr_preview.pending(app,app.generation,[1,999])
    assert pending['ids']==[1] and pending['pending_pages']==3 and pending['failed_pages']==0
    ocr_preview.start(app,app.generation,[1,999],{'ingestion':opts['ingestion']})
    result=finish(tasks)
    assert result.state=='done',result.error
    trial=result.result['ocr_preview']
    assert (trial['selected'],trial['protected'],trial['target_pages'])==(4,1,3)
    assert (trial['planned'],trial['local'],trial['fragments'])==(2,1,1)
    assert (trial['eligible_documents'],trial['excluded_documents'])==(1,1)
    assert trial['seconds'] is None and not remote['calls'] and snapshot(app)==before
    sid=uuid.uuid4().hex
    receipt=submit_process(app,app.generation,[1,999],'ocr',opts|{'ocr_preview_id':trial['token']},sid)
    assert receipt['accepted_count']==1
    assert finish(tasks).state=='done'
    assert [r['values'] for r in remote['jobs'].values()]==[['Leaf 3','Leaf 4']]
    assert not ocr_preview.pending(app,app.generation,[1])['ids']
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        row=batch_usage(conn)['rows'][0]
        assert row['planned']==row['pages']==2 and row['documents']==row['done_documents']==1


def test_preview_does_not_grant_overwrite_and_invalidates_on_change(trial):
    app,_,remote,opts=trial
    preview={'ingestion':opts['ingestion'],'ocr_reprocess':
             {'scope':'all','include_corrected':True,'confirmed':False}}
    trial=ocr_preview.estimate(app,app.generation,[1],preview)
    assert trial['planned']==4 and not trial['protected']
    with pytest.raises(ModelError,match='确认'):
        submit_process(app,app.generation,[1],'ocr',preview|{'remote_confirmed':True},uuid.uuid4().hex)
    edit_page_with_text(app.root,1,1,'后来修改')
    confirmed=preview|{'remote_confirmed':True,'ocr_preview_id':trial['token'],
                        'ocr_reprocess':dict(preview['ocr_reprocess'],confirmed=True)}
    with pytest.raises(ModelError,match='重新试算'):
        submit_process(app,app.generation,[1],'ocr',confirmed,uuid.uuid4().hex)
    signal=threading.Event()
    signal.set()
    with pytest.raises(ProcessingCancelled):
        ocr_preview.estimate(app,app.generation,[1],preview,cancel=signal)
    assert not remote['calls']


def test_preview_counts_cached_pending_and_unknown_requests(trial):
    app,tasks,remote,opts=trial
    submit_process(app,app.generation,[1],'ocr',opts,uuid.uuid4().hex)
    assert finish(tasks).state=='done'
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        conn.execute("UPDATE pages SET ocr_status='failed' WHERE page_no IN (3,4)")
    selection={'ingestion':opts['ingestion']}
    for state,field in [('done','cached'),('recoverable','resumable'),('unknown','unknown')]:
        with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
            conn.execute("UPDATE parse_requests SET state=?,remote_id=?",(state,None if state=='unknown' else 'synthetic'))
        count=len(remote['calls'])
        result=ocr_preview.estimate(app,app.generation,[1],selection)
        assert result[field]==2 and result['planned']==0 and len(remote['calls'])==count
    assert ocr_preview.pending(app,app.generation,[1])['failed_pages']==2
    preview=ocr_preview.estimate(app,app.generation,[1],selection|{'ocr_reprocess':{'scope':'failed_only'}})
    assert preview['excluded_documents']==1 and '未决' in preview['excluded'][0]['reason']


def test_batch_failure_list_is_paged_sanitized_and_tracks_latest_attempt(trial):
    app,tasks,remote,opts=trial
    remote['failed_jobs']={'job-1'}
    sid=uuid.uuid4().hex
    receipt=submit_process(app,app.generation,[1],'ocr',opts,sid)
    assert finish(tasks).state=='partial'
    job=receipt['tasks'][0]['job_id']
    failures=task_batches.failures(app,app.generation,sid)
    assert failures['total']==2 and [r['page_no'] for r in failures['rows']]==[3,4]
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        conn.executemany("""INSERT INTO ingest_log(action,job_id,page_no,detail)
                         VALUES('failed',?,?,'token=private-token https://private.invalid/signed')""",
                         [(job,i) for i in range(5,15)])
    page=task_batches.failures(app,app.generation,sid,10)
    assert page['total']==12 and len(page['rows'])==2
    assert 'private' not in json.dumps(page)
    assert not task_batches.failures(app,app.generation,uuid.uuid4().hex)['rows']
    app.retry_import(app.generation,job,{'mode':'snapshot','remote_confirmed':True})
    assert finish(tasks).state=='done'
    assert not task_batches.failures(app,app.generation,sid)['rows']
