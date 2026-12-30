"""Job-scoped history, active queue query plans and reversible archives."""
from contextlib import closing
import json
import shutil
import sqlite3
import subprocess
import sys

import pytest

from gui.desktop_service import DesktopService
from gui.document_imports import documents
from gui.recoverable_tasks import pending
from gui.tasks import TaskManager
from src import chunk_index, repo
from src.backup import backup, restore
from src.business_pipeline import start_accepted_job
from src.db import connect, LIB_DB_NAME, MIGRATIONS_DIR, run_migrations
from src.ingest import ingest, reocr
from src.jobs import archive_jobs, create_job, finish_job, list_jobs, job_detail, update_job_params
from src.model_access.contracts import ModelError
from src.ocr.mock import MockEngine
from test_chunk_index import engine


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    app=DesktopService(TaskManager())
    app.create(str(tmp_path),'library')
    return app


def test_upgrade_preserves_legacy_lineage_and_does_not_invent_log_ownership(tmp_path):
    scripts=tmp_path/'scripts'
    scripts.mkdir()
    for path in MIGRATIONS_DIR.glob('*.sql'):
        if int(path.name[:3])<=15:shutil.copy2(path,scripts/path.name)
    with closing(connect(tmp_path/LIB_DB_NAME)) as conn:
        run_migrations(conn,scripts)
        with conn:
            conn.executemany("INSERT INTO jobs(kind,status,params) VALUES('reocr','failed',?)",[
                (None,),('{"resume_of":1}',),('{"resume_of":2}',),('bad JSON',)])
            repo.log(conn,'failed',document_id=11,detail='unrelated legacy failure')
        assert run_migrations(conn)==[16, 17, 18, 19]
        assert conn.execute("SELECT job_id FROM ingest_log").fetchone()[0] is None
        assert list(map(tuple,conn.execute("SELECT job_id,lineage_id FROM pending_jobs ORDER BY job_id")))==[(3,1),(4,4)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_history_does_not_load_completed_snapshots_for_polling(desktop):
    with closing(connect(desktop.root/LIB_DB_NAME)) as conn,conn:
        old=json.dumps({'document_manifest':'s'*16000,'task_id':'old','model_business':{
            'services':{'parser':{'model':'example','base_url':'https://synthetic.invalid','key_ref':'not-public'}}}})
        conn.executemany("INSERT INTO jobs(kind,status,params) VALUES('ingest','done',?)",[(old,)]*1200)
        brief=conn.execute('SELECT summary FROM job_history WHERE job_id=1').fetchone()[0]
        assert len(brief)<700 and 'not-public' not in brief and 'manifest' not in brief
        plan=' '.join(r[-1] for r in conn.execute('EXPLAIN QUERY PLAN SELECT * FROM pending_jobs ORDER BY job_id DESC'))
        assert 'job_history_attention' in plan and 'job_history_lineage' in plan
    failed=create_job(desktop.root,'reocr',params={'titles':['核对'], 'task_id':'current', 'submission_id':'receipt'})
    finish_job(desktop.root,failed,'failed')
    assert pending(desktop,desktop.generation)['total']==1
    queue=documents(desktop,desktop.generation,query='核对',submission_id='receipt')
    assert queue['total']==1 and queue['rows'][0]['job_id']==failed
    assert desktop.history(desktop.generation,offset=40)['rows'][0]['engine']=='example'
    update_job_params(desktop.root,failed,lambda p:p.update(task_progress={'dismissed':True}))
    assert not pending(desktop,desktop.generation)['rows']
    assert not documents(desktop,desktop.generation)['rows']


def test_archive_is_confirmed_and_preserves_chain_backup_and_details(desktop,tmp_path):
    lib=desktop.root
    (lib/'consume'/'source.txt').write_text('合成正文',encoding='utf8')
    parent=create_job(lib,'ingest')
    finish_job(lib,parent,'failed')
    done=create_job(lib,'ingest',params={'resume_of':parent})
    ingest(lib,MockEngine(),job_id=done)
    finish_job(lib,done,'done')
    before=job_detail(lib,done)
    assert len(before['items'])==1
    pending_id=create_job(lib,'reocr')
    ids=[pending_id,parent]
    for kind,state in [('reocr','partial'),('embed','cancelled'),('gui-submission','done')]:
        ident=create_job(lib,kind)
        finish_job(lib,ident,state)
        ids.append(ident)
    uncertain=create_job(lib,'reocr')
    finish_job(lib,uncertain,'done')
    with closing(connect(lib/LIB_DB_NAME)) as c,c:
        c.execute("""INSERT INTO parse_requests(id,job_id,request_key,source_sha256,service_id,service_revision,
                  source_pages_json,state) VALUES('s',?,'req','source','svc','rev','[1]','unknown')""",(uncertain,))
    for ident in ids+[uncertain]:
        with pytest.raises(ValueError):archive_jobs(lib,ident)
    preview=archive_jobs(lib,uncertain,through=True)
    assert preview['job_ids']==[done] and not list_jobs(lib,archived=True)
    with pytest.raises(ValueError,match='预览'):archive_jobs(lib,done,confirm=preview['token'])
    assert archive_jobs(lib,uncertain,through=True,confirm=preview['token'])['changed']==1
    assert [r['id'] for r in list_jobs(lib,archived=True)]==[done]
    assert done not in [r['id'] for r in desktop.history(desktop.generation)['rows']]
    assert parent not in [r['job_id'] for r in documents(desktop,desktop.generation)['rows']]
    assert parent not in [r['job_id'] for r in pending(desktop,desktop.generation)['rows']]
    assert list(map(dict,job_detail(lib,done)['items']))==list(map(dict,before['items']))
    with pytest.raises(ModelError):start_accepted_job(lib,done)
    target=tmp_path/'restored'
    restore(target,backup(lib)['snapshot'])
    assert [r['id'] for r in list_jobs(target,archived=True)]==[done]
    restored=archive_jobs(target,done,restore=True)
    assert archive_jobs(target,done,restore=True,confirm=restored['token'])['changed']==1
    assert done in [r['id'] for r in list_jobs(target)]
    with closing(connect(target/LIB_DB_NAME)) as c:
        assert c.execute("SELECT COUNT(*) FROM ingest_log WHERE job_id=?",(done,)).fetchone()[0]>=1
        assert c.execute("SELECT COUNT(*) FROM parse_requests WHERE job_id=?",(uncertain,)).fetchone()[0]==1
        assert not c.execute("PRAGMA foreign_key_check").fetchall()


def test_cli_archive_undo_and_stale_token(desktop):
    lib=desktop.root
    job=create_job(lib,'ingest')
    finish_job(lib,job,'done')
    def cli(*args,fail=False):
        proc=subprocess.run([sys.executable,'-m','src.cli','job',str(lib),*map(str,args),'--json'],
                            text=True,capture_output=True,encoding='utf8')
        assert (proc.returncode!=0)==fail,(proc.stderr,proc.stdout)
        return json.loads(proc.stdout)
    token=cli('archive',job)['token']
    assert len(cli('list'))==1
    assert cli('archive',job,'--confirm',token)['changed']==1
    assert cli('archive',job,'--confirm',token,fail=True)['error']
    assert not cli('list') and cli('list','--archived')[0]['id']==job
    assert cli('status',job)['job']['archived_at']
    assert cli('restore',job,'--confirm',cli('restore',job)['token'])['changed']==1
    assert cli('list')[0]['id']==job


def test_desktop_archive_rechecks_generation_eligibility_and_request_id(desktop):
    from gui.electron_sidecar import SidecarProtocol
    from test_electron_sidecar import _request
    protocol=SidecarProtocol(desktop.tasks)
    protocol.desktop=desktop
    root=desktop.root
    ident=create_job(root,'reocr')
    finish_job(root,ident,'done')
    args=dict(generation=desktop.generation,job_id=ident,restore=False)
    def submit(**changes):
        return protocol.handle(_request('job.archive',**(args|changes)))
    assert not submit(through=True)['ok']
    assert not submit(generation='old')['ok']
    assert not submit(job_id=True)['ok']
    assert not submit(restore='yes')['ok']
    assert not submit(confirm='invalid')['ok']
    assert desktop.history(desktop.generation)['rows'][0]['can_archive']
    token=submit()['result']['token']
    followup=create_job(root,'reocr',params={'resume_of':ident})
    assert not submit(confirm=token)['ok']
    assert not any(r['can_archive'] for r in desktop.history(desktop.generation)['rows'])
    finish_job(root,followup,'done')
    request=_request('job.archive',confirm=submit()['result']['token'],**args)
    first=protocol.handle(request)
    assert first['result']['changed']==1
    assert protocol.handle(request)==first
    assert not submit(confirm=token)['ok']
    archived=protocol.handle(_request('job.history',generation=desktop.generation,archived=True))['result']
    assert [row['id'] for row in archived['rows']]==[ident]
    assert not archived['rows'][0]['resumable']
    restore=submit(restore=True)['result']['token']
    assert submit(restore=True,confirm=restore)['result']['changed']==1
    token=submit()['result']['token']
    desktop.open(str(root))
    assert not submit(confirm=token)['ok']
    assert desktop.history(desktop.generation)['total']==2


def test_reocr_and_resume_logs_follow_their_job_even_after_page_repair(desktop):
    lib=desktop.root
    class Broken:
        name='test-broken'
        def ocr_image(self,path):raise RuntimeError('first failure')
    (lib/'consume'/'image.jpg').write_bytes(b'fake image')
    ingest(lib,MockEngine())
    failed=create_job(lib,'reocr')
    assert reocr(lib,Broken(),job_id=failed)['failed_pages']==1
    finish_job(lib,failed,'partial')
    with closing(connect(lib/LIB_DB_NAME)) as c,c:
        repo.log(c,'failed',document_id=1,file_id=1,detail='not owned')
        c.execute("UPDATE pages SET ocr_status='pending'")
    fixed=create_job(lib,'ingest',params={'scope':'resume','resume_of':failed})
    assert ingest(lib,MockEngine(),job_id=fixed)['processed']==1
    finish_job(lib,fixed,'done')
    bad=desktop.detail(desktop.generation,failed)
    good=desktop.detail(desktop.generation,fixed)
    assert bad['job']['failed_items']==bad['total']==1
    assert bad['items'][0]['file_id']==1 and bad['items'][0]['status']=='failed'
    assert bad['failed_pages']==[dict(document_id=1,page_no=1,ocr_status='failed')]
    assert len(bad['failure_notes'])==1 and 'first failure' in bad['failure_notes'][0]['detail']
    assert not good['failure_notes'] and not good['failed_pages']
    assert good['job']['done_items']==good['total']==1 and good['items'][0]['file_id']==1


def test_embed_file_outcomes_and_logs_are_isolated(desktop):
    lib=desktop.root
    for n,text in enumerate(('失败样本','成功样本')):
        (lib/'consume'/f'body{n}.txt').write_text(text,encoding='utf8')
    ingest(lib,MockEngine())
    model,raw=engine()
    raw.fail='失败样本'
    job=create_job(lib,'embed')
    assert chunk_index.embed_missing(lib,model,job_id=job)['failed_stages']==1
    finish_job(lib,job,'partial')
    detail=desktop.detail(desktop.generation,job)
    assert detail['job']['total_items']==2
    assert detail['job']['failed_items']==detail['job']['done_items']==1
    assert len(detail['failure_notes'])==1 and 'synthetic chunk failure' in detail['failure_notes'][0]['detail']
    assert not detail['failed_pages']
    raw.fail=None
    next_job=create_job(lib,'embed',params={'resume_of':job})
    assert chunk_index.embed_missing(lib,model,job_id=next_job)['failed_stages']==0
    finish_job(lib,next_job,'done')
    assert not desktop.detail(desktop.generation,next_job)['failure_notes']
    assert len(desktop.detail(desktop.generation,job)['failure_notes'])==1
