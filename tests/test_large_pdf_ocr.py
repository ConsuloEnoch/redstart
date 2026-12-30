"""Large PDF transport, recovery and content checks. Synthetic files and loopback only."""
from contextlib import closing
import json
import math
from pathlib import Path
import subprocess
import sys
import uuid

import numpy as np
import pymupdf
import pytest

from gui.business_actions import submit_process
from gui.ocr_preview import estimate
from src import jobs
from src.business_pipeline import start_accepted_job
from src.db import LIB_DB_NAME, connect, init_library
from src.doctor import doctor, storage_orphans
from src.model_access import cloud_protocols as cloud, parser_jobs
from src.model_access.contracts import ModelError, ParserDeferred, ProcessingCancelled
from src.ocr.audit import audit
from src.ocr.quality import missing_notes, warnings
from src.ocr_usage import batch_usage
from src.search import search
from test_cloud_protocols import pdf, service, business, server
from test_desktop_service import finish
from test_document_imports import setup
from test_explicit_parser_recovery import snapshot, job, unknown, recovery
from test_pdf_text_import import options, import_pdf, make_pdf


@pytest.fixture()
def local(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path/'runtime'))
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    monkeypatch.setenv('NATIVE_TOKEN', 'test-only')
    root = tmp_path/'synthetic'
    init_library(root)[0].close()
    return root


def illustrated(path, widths):
    with pymupdf.open() as doc:
        for n, width in enumerate(widths, 1):
            page = doc.new_page(width=220, height=240)
            page.insert_text((22, 34), f'Leaf {n}')
            img = np.random.default_rng(n).bytes(width * 100)
            pix = pymupdf.Pixmap(pymupdf.csGRAY, width, 100, img, False)
            page.insert_image(pymupdf.Rect(10, 40, 210, 232), pixmap=pix)
        doc.save(path, deflate=True)
    return path


def test_target_may_split_dense_region_but_single_page_can_exceed_it(tmp_path):
    path = illustrated(tmp_path/'mixed.pdf', [10, 10, 420, 10, 25, 10, 10, 10])
    folder = tmp_path/'parts'
    target = 15_000
    pages = [1, 2, 3, 4, 6, 7, 8]
    seen = []
    for part in parser_jobs.iter_selected(path, folder, pages, max_pages=60, max_bytes=60_000,
                                          target_bytes=target, isolate=True):
        assert 'error' not in part
        if part['bytes'] > target:
            assert part['source_pages'] == [3]
        assert part['bytes'] == Path(part['path']).stat().st_size
        with pymupdf.open(part['path']) as doc:
            assert [p.get_text().strip() for p in doc] == [f'Leaf {i}' for i in part['source_pages']]
        seen.extend(part['source_pages'])
        Path(part['path']).unlink()
    assert seen == pages and not list(folder.iterdir())
    assert parser_jobs.pdf_upload_plan('paddleocr-api', 60, 30*2**20, 600) == (60, 8*2**20)
    assert parser_jobs.pdf_upload_plan('mineru-api', 60, 250*2**20, 600) == (60, None)
    with pytest.raises(ModelError):
        list(parser_jobs.iter_selected(path, folder, pages, target_bytes=-1))


@pytest.mark.parametrize('deferred', [False, True])
def test_preview_and_dispatch_share_the_large_scan_budget(local, tmp_path, monkeypatch, deferred):
    monkeypatch.setattr(parser_jobs, 'PADDLE_PDF_TARGET', 50_000)
    path = illustrated(tmp_path/'volume.pdf', [100]*12)
    limit, _ = parser_jobs.pdf_upload_plan('paddleocr-api', 60, path.stat().st_size, 12)
    assert 1 < limit < 12
    app, tasks = setup(tmp_path, monkeypatch)
    with server() as remote:
        opts = options(remote)
        opts['ingestion']['parser']['request_chunking'] = {'mode':'custom', 'pages_per_chunk':60}
        sid = uuid.uuid4().hex
        if deferred:
            assert import_pdf(app, tasks, path, options(), engine='store').state == 'done'
            forecast = estimate(app, app.generation, [1], {'ingestion':opts['ingestion']})
            assert not remote['calls']
            submit_process(app, app.generation, [1], 'ocr', opts | {'ocr_preview_id':forecast['token']}, sid)
        else:
            app.plan_start([{'path':str(path),'kind':'file'}], app.generation, measure_ocr=True)
            plan = finish(tasks).result['plan']
            rows = [dict(id=plan['units'][0]['id'], title='synthetic')]
            review = app.import_review(plan['id'],app.generation,rows,'profile',opts)
            forecast = review['usage']
            assert not remote['calls']
            app.import_submit(plan['id'],app.generation,review['revision'],rows,'profile',opts,sid)
        assert forecast['planned'] == 12 and forecast['fragments'] == math.ceil(12/limit)
        assert finish(tasks).state == 'done'
        assert len(remote['jobs']) == forecast['fragments']
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            usage = batch_usage(conn)['rows'][0]
            assert usage['pages'] == usage['completed'] == 12
            assert usage['measured_fragments'] == usage['attempts'] == len(remote['jobs'])
            assert 0 < usage['largest_file_bytes'] <= 50_000 < usage['file_bytes']
            assert [row[0] for row in conn.execute('select ocr_text from pages order by page_no')] == [
                f'Leaf {i}' for i in range(1,13)]


@pytest.mark.parametrize('late', [True,False])
def test_explicit_paddle_retry_checks_late_receipt_before_any_new_upload(local,tmp_path,late):
    path = pdf(tmp_path/'source.pdf', 44)
    with server() as remote:
        model = service(remote)
        settings = business(pages=44)['parser']
        value = snapshot(model,settings)
        parent = job(local,value,[parser_jobs.file_digest(path)])
        old = unknown(local,path,model,settings,parent,list(range(1,45)))
        if late:
            remote['jobs']['late'] = {'batch':old['id'],'values':[f'Physical {i}' for i in range(1,45)]}
        child,_,recipe = recovery(local,value,path,parent)
        wanted = [1,*range(4,45)]
        with closing(cloud.create_parser(model,recipe,local,job_id=child)) as engine:
            engine.configure_file(path,wanted)
            assert sorted(engine.ready_pages(path,wanted)) == wanted
            assert [engine.ocr_file_page(path,n).text for n in wanted] == [f'Physical {n}' for n in wanted]
            with pytest.raises(ModelError,match='选定'):
                engine.ocr_file_page(path,2)
        methods = [r[0] for r in remote['calls']]
        assert methods[0]=='GET' and remote['calls'][0][1].endswith('/batch/'+old['id'])
        if late:
            assert 'POST' not in methods
        else:
            assert methods.count('POST') == 4
            assert max(len(j['values']) for j in remote['jobs'].values()) <= 20
            assert [v for j in remote['jobs'].values() for v in j['values']] == [
                f'Physical {n}' for n in wanted]
            with closing(connect(local/LIB_DB_NAME)) as conn:
                assert conn.execute("select state from parse_requests where id=?", (old['id'],)).fetchone()[0]=='unknown'
        again = len(remote['calls'])
        with closing(cloud.create_parser(model,recipe,local,job_id=child)) as engine:
            engine.configure_file(path,wanted)
            assert engine.ocr_file_page(path,4).text == 'Physical 4'
        assert len(remote['calls']) == again


@pytest.mark.parametrize('bad', [{}, {'extractResult':None}, {'batchId':'wrong','extractResult':[]},
    {'extractResult':[{'jobId':'a'},{}]}, {'extractResult':[{'jobId':'a'},{'jobId':'b'}]}])
def test_incomplete_batch_reply_never_permits_reupload(local,tmp_path,bad):
    path = pdf(tmp_path/'uncertain.pdf',2)
    model = service({'url':'http://127.0.0.1:12345'})
    settings = business()['parser']
    value = snapshot(model,settings)
    parent = job(local,value,[parser_jobs.file_digest(path)])
    row = unknown(local,path,model,settings,parent,[1,2])
    child,_,opts = recovery(local,value,path,parent)
    calls = []
    with closing(cloud.create_parser(model,opts,local,job_id=child)) as engine:
        def reply(method,url,**kwargs):
            calls.append(method)
            return {'code':0,'data':bad}
        engine.http.json = reply
        with pytest.raises(ParserDeferred,match='未重新上传'):
            engine.ocr_file_page(path,1)
        assert calls == ['GET'] and engine.store.get(row['id'])==row



def layout_page(text, *blocks):
    return {'markdown':{'text':text}, 'prunedResult':{'parsing_res_list':[
        {'block_label':kind,'block_content':value} for kind,value in blocks]}}


def response(*pages):
    return json.dumps({'result':{'layoutParsingResults':pages}},ensure_ascii=False).encode()


def test_layout_notes_preserve_exact_primary_text_and_avoid_running_heads():
    text = '卷首说明\n\n正文已有的合成脚注内容。\n'
    result = cloud.paddle_results(response(layout_page(text,
        ('number','18'), ('header','合成卷的重复题名'), ('footer','本页不应作为正文的页眉页脚'),
        ('footnote','〔1〕正文已有的合成脚注内容。'),
        ('footnote','〔2〕来自水运档案的出处。'),
        ('footnote','来自水运档案的出处。'),
        ('footer','根据合成资料原件刊印'),
        ('image','<img src="sample">'),
        ('vision_footnote','https://example.invalid/?secret=example'),
    )),[11],[[500,700]],'synthetic')['11']
    assert result['text'] == text + '\n\n〔2〕来自水运档案的出处。\n\n根据合成资料原件刊印'
    assert result['metadata']['original_length']==len(text)
    assert result['metadata']['appended_note_blocks']==[4,6]
    assert result['source']['page_no']==11
    assert len(result['blocks'])==9 and not missing_notes(result['text'], result['blocks'])


def test_ocr_warnings_do_not_delete_editorial_marks_or_poetry():
    line = '合成对照样本中的长行可能是排印时的重复或识别时的循环所以必须保留原句并通知核查原始页面'
    doubled = line+'\n\n'+line
    assert 'repeated_paragraph' in warnings(doubled)
    assert not warnings(doubled, [{'type':'table','text':doubled}])
    assert not warnings(doubled, [{'type':'text','text':line}]*2)
    assert not warnings('原件以□代难辨的字。一九五〇年。')
    assert warnings('一九五。年和一九六二2年的数量有五万☐。') == ['year','box']
    assert warnings('一九六二一年') == ['year']
    assert warnings('二〇一。年') == ['year']
    assert not warnings('二〇一七年一月')
    assert warnings('   ') == ['empty']
    res=cloud.paddle_results(response(layout_page(doubled,('text',doubled))),[1],[[330,500]],'synthetic')['1']
    assert res['status']=='done' and res['text']==doubled
    assert res['metadata']['review_reasons']==['repeated_paragraph']


def test_quality_in_database_batch_and_readonly_scan(tmp_path,local,monkeypatch):
    app,tasks = setup(tmp_path,monkeypatch)
    original=cloud.paddle_results
    def parsed(body,mapping,sizes,engine):
        raw=response(*(layout_page('一九六二2年档案' if n==2 else '合成正文',
                    ('text','合成正文'),('footnote','〔2〕航线变化的出处说明。')) for n in mapping))
        return original(raw,mapping,sizes,engine)
    monkeypatch.setattr(cloud,'paddle_results',parsed)
    path=make_pdf(tmp_path/'source.pdf',['L1','L2','L3'])
    with server() as remote:
        result=import_pdf(app,tasks,path,options(remote))
        assert result.state=='done',result.error
        calls=len(remote['calls'])
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            usage=batch_usage(conn)['rows'][0]
            assert (usage['completed'],usage['review_pages'],usage['note_blocks'])==(3,1,3)
            assert usage['first_review']=={'doc_id':1,'page':2}
            assert len(search(app.root,'航线变化'))==3
            assert not conn.execute('SELECT 1 FROM chunk_vectors').fetchone()
            stamp=conn.execute('SELECT count(*) FROM jobs').fetchone()[0]
        page1=audit(app.root,limit=1)
        assert not page1['rows'] and page1['next_after'] is not None
        page2=audit(app.root,doc_id=1,limit=2,after=page1['next_after'])
        assert page2['scanned']==2 and page2['next_after'] is None
        assert page2['rows'][0]['page_no']==2 and page2['rows'][0]['reasons']==['year']
        assert '航线' not in json.dumps(page2,ensure_ascii=False)
        assert len(remote['calls'])==calls
        with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
            assert conn.execute('SELECT count(*) FROM jobs').fetchone()[0]==stamp
            # Simulate a retained note absent from an older Markdown result.
            # Changing the page itself would invalidate its entire layout.
            conn.execute("""UPDATE page_parse_results SET result_json=json_insert(
                result_json,'$.blocks[#]',json_object('type','footnote','text','另一条未收录的注脚'))
                WHERE page_id IN (1,3)""")
            conn.execute("UPDATE pages SET ocr_text='已校对的新正文' WHERE page_no=3")
            assert conn.execute("select stale from page_parse_results where page_id=3").fetchone()[0]==1
        q=audit(app.root)
        assert [(r['page_no'],r['reasons']) for r in q['rows']]==[(1,['layout_note']),(2,['year'])]
        assert len(remote['calls'])==calls


def test_cli_audit_has_a_bounded_readonly_contract(local):
    def run(*args):
        p=subprocess.run([sys.executable,'-m','src.cli','ocr-audit',str(local),'--json',*args],
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)
        return p.returncode,json.loads(p.stdout)
    db=local/LIB_DB_NAME
    prior=db.read_bytes()
    code,body=run()
    assert code==0 and body['scanned']==body['pending']==body['flagged']==0
    for args in [('--after','-1'),('--limit','0'),('--limit','10001'),('--doc','999')]:
        code,body=run(*args)
        assert code==2 and set(body)=={'error'}
    assert db.read_bytes()==prior
    assert not list((local/'logs').glob('*.log'))


@pytest.mark.parametrize('child_state,old_status,interrupted,expected',[
    ('done','pending',True,0),('partial','pending',True,1),('failed','pending',True,1),
    ('running','pending',True,2),('done','running',True,1),('done','pending',False,1)])
def test_doctor_counts_only_proven_superseded_queued_parents(local,child_state,old_status,interrupted,expected):
    sid=uuid.uuid4().hex
    with closing(connect(local/LIB_DB_NAME)) as conn,conn:
        for n,state in enumerate([old_status,child_state],1):
            params=dict(submission_id=sid,task_progress=dict(lineage_id=1,interrupted=n==1 and interrupted))
            if n==2:params['resume_of']=1
            conn.execute("insert into jobs(kind,status,params)values('ingest',?,?)",(state,json.dumps(params)))
        assert jobs.unfinished_count(conn)==expected
    assert doctor(local,quick=True)['checks']['unfinished_jobs']==expected
    assert storage_orphans(local)['unfinished_jobs']==expected
    if expected==0:
        with closing(connect(local/LIB_DB_NAME)) as conn,conn:
            assert conn.execute('select status from jobs where id=1').fetchone()[0]=='pending'
            conn.execute("insert into job_items(job_id,item_path,status) values(1,'sample','pending')")
            assert jobs.unfinished_count(conn)==1


def test_ocr_job_timing_uses_library_local_time(local):
    with closing(connect(local/LIB_DB_NAME)) as conn,conn:
        jid=conn.execute("insert into jobs(kind,status) values('ingest','pending')").lastrowid
    start_accepted_job(local,jid)
    jobs.finish_job(local,jid,'done')
    with closing(connect(local/LIB_DB_NAME)) as conn:
        created,started,finished=conn.execute(
            'select created_at,started_at,finished_at from jobs where id=?',(jid,)).fetchone()
        assert created<=started<=finished
        assert conn.execute("select abs(strftime('%s',?)-strftime('%s',?))<60",(started,finished)).fetchone()[0]


def test_request_history_only_returns_intersections_and_charges_a_late_success_once(local):
    sid=uuid.uuid4().hex
    parent=jobs.create_job(local,'ingest',params=dict(submission_id=sid,
        model_business={'services':{'parser':{'model':'synthetic'}}}))
    store=parser_jobs.ParseRequestStore(local,parent)
    first=None
    for page in range(1,8):
        r=store.ensure(source=None,source_hash='scan',service={'id':'svc'},revision='rev',
                       pages=[page],recipe='old' if page==7 else 'current',job_id=parent)
        assert store.begin_submission(r['id'],file_bytes=100*page)
        if page==1:
            first=r['id']
            store.update(first,state='unknown',error='unconfirmed')
        else:
            store.update(r['id'],state='done',results={str(page):{'text':'X'*32768}},read_back=False)
    rows=list(store.selected_rows('scan','svc','rev','current',{1,4,7}))
    assert len(rows)==2 and {r['source_pages_json'] for r in rows}=={'[1]','[4]'}
    with closing(connect(local/LIB_DB_NAME)) as conn:
        assert batch_usage(conn)['rows'][0]['unknown']==1
        resumed=parser_jobs.ParseRequestStore(local)
        resumed.update(first,state='submitted',remote_id='recovered')
        resumed.update(first,state='done',results={'1':{'text':'restored'}},read_back=False)
        counts=batch_usage(conn)['rows'][0]
        assert counts['attempts']==counts['completed']==counts['measured_fragments']==7
        assert not counts['unknown'] and counts['file_bytes']==2800 and counts['largest_file_bytes']==700


def test_jsonl_handles_multiple_records_and_unicode_separators():
    first=layout_page('甲\u2028乙',('text','甲乙'))
    second=layout_page('第二张',('text','第二张'))
    def data(item,width):
        return json.dumps({'result':{'layoutParsingResults':[item],
                          'dataInfo':{'pages':[{'width':width,'height':200}]}}},ensure_ascii=False).encode()
    content=b'\xef\xbb\xbf'+data(first,300)+b'\r\n\n'+data(second,500)+b'\n'
    parsed=cloud.paddle_results(content,[11,14],[[1,1],[1,1]],'test')
    assert parsed['11']['text']=='甲\u2028乙' and parsed['14']['source']=={'page_no':14}
    assert parsed['14']['page_size']==[500,200] and parsed['14']['metadata']['geometry_known']
    for bad in [b'[]',b'null',b'{not json',b'\xff']:
        with pytest.raises(ModelError,match='JSONL'):
            cloud.paddle_results(bad,[1],[[1,1]],'test')


def test_large_hash_cancellation_before_building_any_fragments(tmp_path):
    path=tmp_path/'long.pdf'
    with path.open('wb') as f:
        f.truncate(12*2**20)
    checks=[]
    def cancel():
        checks.append(1)
        if len(checks)>1:
            raise ProcessingCancelled('interrupted')
    with pytest.raises(ProcessingCancelled):
        parser_jobs.file_digest(path,control=cancel)
    assert len(checks)==2


def test_queued_parent_with_live_request_is_not_suppressed(local):
    with closing(connect(local/LIB_DB_NAME)) as conn,conn:
        for n,state in enumerate(['pending','done'],1):
            params={'task_progress':{'lineage_id':1,'interrupted':n==1}}
            conn.execute("insert into jobs(kind,status,params)values('ingest',?,?)",(state,json.dumps(params)))
    store=parser_jobs.ParseRequestStore(local,1)
    r=store.ensure(source=None,source_hash='scan',service={'id':'svc'},revision='rev',pages=[1],recipe='r',job_id=1)
    store.update(r['id'],state='unknown')
    assert doctor(local,quick=True)['checks']['unfinished_jobs']==1
