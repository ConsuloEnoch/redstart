"""Phase-three import workflows use only generated files and local HTTP."""
from contextlib import closing
from pathlib import Path
import threading
import uuid

import pytest

from gui.business_actions import submit_process
from gui.desktop_service import StoreOnlyEngine
from gui.document_imports import pdf_metadata
from src import reader,repo
from src.db import LIB_DB_NAME,connect
from src.doctor import storage_orphans
from src.ingest import Unit,ingest,sha256_of
from src.model_access import business,services
from src.ocredit import edit_page_with_text
from test_cloud_protocols import pdf,server
from test_desktop_service import finish,plan
from test_document_imports import setup,submit


def _directory(app, tasks, folder, mode, previous=None):
    source = {'path': str(folder), 'kind': 'directory', 'grant_id': 'folder'}
    app.plan_start([source], app.generation, previous, folder_mode=mode)
    task = finish(tasks)
    assert task.state == 'done', task.error
    return task.result['plan']


@pytest.mark.parametrize('mode', ['by_subfolder', 'by_file', 'single_doc'])
def test_mixed_directory_filters_before_grouping_and_duplicate_checks(tmp_path, monkeypatch, mode):
    app, tasks = setup(tmp_path, monkeypatch)
    folder = tmp_path / 'collection'
    for index, name in enumerate(['first', 'second'], 1):
        book = folder / name
        book.mkdir(parents=True)
        pdf(book / 'document.pdf', index)
        (book / '.lock').touch()
        (book / 'record.json').write_text(f'{{"id":{index}}}')
        (book / '~$draft.docx').write_bytes(b'not an Office document')
    (folder / 'notes.xyz').write_bytes(b'unknown')
    original = _directory(app, tasks, folder, mode)
    preview = _directory(app, tasks, folder, mode, original['id'])
    for result in (original, preview):
        assert result['excluded_total'] == 7
        assert {row['path'] for row in result['excluded']} == {
            'collection/notes.xyz',
            *(f'collection/{name}/{file}' for name in ('first', 'second')
              for file in ('.lock', 'record.json', '~$draft.docx')),
        }
        assert all(row['reason'] for row in result['excluded'])
        assert all(row['formats'] == ['.pdf'] and not row['errors'] for row in result['units'])
        assert result['total_units'] == (1 if mode == 'single_doc' else 2)
    rows = [{'id': row['id'], 'title': row['title']} for row in preview['units']]
    receipt = submit(app, preview, rows, 'store')
    finish(tasks)
    assert not receipt['rejected'] and receipt['accepted_count'] == len(rows)
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert [row[0] for row in conn.execute('SELECT file_ext FROM files')] == ['.pdf', '.pdf']
        assert conn.execute('SELECT count(*) FROM pages').fetchone()[0] == 3
        assert conn.execute('SELECT count(*) FROM documents').fetchone()[0] == len(rows)
    assert len(list(folder.rglob('.lock'))) == 2


def test_directory_reports_inaccessible_paths_without_reading_lock_files(tmp_path, monkeypatch):
    from gui import desktop_service
    app, tasks = setup(tmp_path, monkeypatch)
    folder = tmp_path / 'collection'
    folder.mkdir()
    for name in ['a.txt', 'blocked.txt', 'linked.txt', '.lock']:
        (folder / name).write_text(name)
    reparse = desktop_service.reparse

    def inspect(path):
        assert path.name != '.lock'
        if path.name == 'blocked.txt':
            raise PermissionError('synthetic')
        return path.name == 'linked.txt' or reparse(path)

    monkeypatch.setattr(desktop_service, 'reparse', inspect)
    preview = _directory(app, tasks, folder, 'by_file')
    assert [unit['source_label'] for unit in preview['units']] == ['collection/a.txt']
    assert [row['path'] for row in preview['excluded']] == [
        'collection/.lock', 'collection/blocked.txt', 'collection/linked.txt']


def test_directory_duplicate_diagnostics_name_the_conflicting_originals(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    folder = tmp_path / 'collection'
    for name, content in [('a/same.txt', 'first'), ('b/same.txt', 'second'), ('c/copy.txt', 'first')]:
        path = folder / name
        path.parent.mkdir(parents=True)
        path.write_text(content)
    preview = _directory(app, tasks, folder, 'by_file')
    rows = [{'id': row['id'], 'title': row['title']} for row in preview['units']]
    report = app.import_review(preview['id'], app.generation, rows, 'text')
    assert [row['status'] for row in report['units']] == ['ready', 'ready', 'blocked']
    reason = report['units'][2]['reasons'][0]
    assert 'a/same.txt' in reason and 'c/copy.txt' in reason
    receipt = submit(app, preview, rows)
    finish(tasks)
    assert receipt['accepted_count'] == 2
    assert app.snapshot()['counts']['documents'] == 2
    preview = _directory(app, tasks, folder, 'by_file')
    rows = [{'id': row['id'], 'title': row['title']} for row in preview['units']]
    report = app.import_review(preview['id'], app.generation, rows, 'text')
    assert report['duplicate_count'] == 3
    assert report['units'][0]['document_id'] == report['units'][2]['document_id']
    assert report['units'][1]['document_id'] != report['units'][2]['document_id']
    assert 'c/copy.txt' in report['units'][2]['reasons'][0]


def test_directory_exclusions_page_separately_and_explicit_attachment_can_be_stored(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    folder = tmp_path / 'collection'
    folder.mkdir()
    for index in range(51):
        (folder / f'{index:02}.json').write_text(str(index))
    preview = _directory(app, tasks, folder, 'by_subfolder')
    assert not preview['units'] and preview['total_units'] == 0
    assert preview['excluded_total'] == 51 and len(preview['excluded']) == 50
    last = app.plan_page(preview['id'], app.generation, 50)
    assert [row['path'] for row in last['excluded']] == ['collection/50.json']
    attachment = plan(app, tasks, [folder / '50.json'])
    receipt = submit(app, attachment, [{'id': attachment['units'][0]['id'], 'title': 'Metadata'}], 'store')
    finish(tasks)
    assert receipt['accepted_count'] == 1 and app.snapshot()['counts']['files'] == 1


@pytest.mark.parametrize('mode,expected',[
    ('by_subfolder',{'book':2,'loose':1,'other':1}),
    ('by_file',{'volume-a':1,'volume-b':1,'loose':1,'other':1}),
    ('single_doc',{'collection':4}),
])
def test_directory_modes_and_metadata_reach_registered_documents(tmp_path,monkeypatch,mode,expected):
    app,tasks=setup(tmp_path,monkeypatch)
    folder=tmp_path/'collection'
    for name in ('book/volume-a.txt','book/nested/volume-b.md','loose.txt','other.txt'):
        source=folder/name;source.parent.mkdir(parents=True,exist_ok=True);source.write_text(name)
    app.plan_start([{'path':str(folder),'kind':'directory','grant_id':'folder'}],app.generation,folder_mode=mode)
    preview=finish(tasks).result['plan']
    assert {r['title']:r['files'] for r in preview['units']}==expected
    assert {r['grant_id'] for r in preview['units']}=={'folder'}
    fields={'author':'A','doc_type':'档案','pub_year':'1933','publisher':'P','source_archive':'Archive','identifier':'X-7','tags':['交通','铁路']}
    rows=[{'id':r['id'],'title':r['title'],'metadata':fields} for r in preview['units']]
    receipt=submit(app,preview,rows);finish(tasks)
    assert receipt['accepted_count']==len(expected)
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        for r in conn.execute('SELECT * FROM documents'):
            assert r['page_count']==expected[r['title']]
            assert all(str(r[key])==value for key,value in fields.items() if key!='tags')
            assert {tag['name'] for tag in repo.list_tags(conn,r['id'])}==set(fields['tags'])
    assert all(source.is_file() for source in folder.rglob('*') if source.suffix)
    assert all(r['existing_title'] for r in app.import_review(preview['id'],app.generation,rows,'text')['units'])


def test_failed_registration_rolls_back_document_storage_metadata_and_pages(tmp_path,monkeypatch):
    app,_=setup(tmp_path,monkeypatch);files=[]
    for n in range(2):
        source=app.root/'consume'/f'{n}.txt';source.write_text(str(n));files.append(source)
    def fail(*args):raise OSError('synthetic page write failure')
    monkeypatch.setattr(repo,'ensure_page_placeholder',fail)
    with pytest.raises(OSError,match='synthetic'):
        ingest(app.root,StoreOnlyEngine(),units=[Unit('Rollback',files,metadata={'author':'A','tags':['T']})])
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        for table in ('documents','files','pages','tags'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]==0
    assert not any(p.is_file() for p in (app.root/'storage').rglob('*'))
    assert [p.read_text() for p in files]==['0','1']


def test_cancelling_during_registration_keeps_all_committed_pages(tmp_path,monkeypatch):
    app,_=setup(tmp_path,monkeypatch)
    files=[]
    for n in range(2):
        source=app.root/'consume'/f'{n}.pdf';pdf(source,n+1);files.append(source)
    cancelled=threading.Event()
    add_file=repo.add_file
    def cancel_after_insert(*args):
        inserted=add_file(*args)
        cancelled.set()
        return inserted
    monkeypatch.setattr(repo,'add_file',cancel_after_insert)
    result=ingest(app.root,StoreOnlyEngine(),units=[Unit('Register first',files)],should_cancel=cancelled.is_set,register_only=True)
    assert result['cancelled'] and result['files_in']==2
    with closing(connect(app.root/LIB_DB_NAME)) as conn:
        assert [row[0] for row in conn.execute('SELECT ocr_status FROM pages')]==['pending']*3


def test_cancel_copy_cleans_only_owned_stage(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch);source=tmp_path/'large.txt';source.write_bytes(b'x'*2100000)
    foreign=app.root/'consume'/'other.txt';foreign.write_text('other')
    preview=plan(app,tasks,[source]);entered=threading.Event();release=threading.Event()
    original=tasks.file_update
    def hold(task_id,file_key,**changes):
        result=original(task_id,file_key,**changes)
        if changes.get('bytes_done')==1048576:entered.set();release.wait(5)
        return result
    monkeypatch.setattr(tasks,'file_update',hold)
    try:
        receipt=submit(app,preview,[{'id':preview['units'][0]['id'],'title':'Large'}])
        assert entered.wait(3);tasks.cancel(receipt['tasks'][0]['task_id'])
    finally:release.set();finish(tasks)
    assert list((app.root/'consume').iterdir())==[foreign]
    assert source.stat().st_size==2100000


def test_pdf_metadata_is_opt_in_and_rejects_changed_source(tmp_path,monkeypatch):
    import pymupdf
    app,tasks=setup(tmp_path,monkeypatch)
    source=pdf(tmp_path/'source.pdf',1)
    with pymupdf.open(source) as document:
        document.set_metadata({'title':'Embedded title','author':'Embedded author'})
        document.saveIncr()
    preview=plan(app,tasks,[source])
    unit=preview['units'][0]
    assert unit['title']=='source'
    assert pdf_metadata(app,preview['id'],app.generation,unit['id'])=={'title':'Embedded title','author':'Embedded author'}
    source.write_bytes(b'replaced')
    with pytest.raises(ValueError,match='已改变'):
        pdf_metadata(app,preview['id'],app.generation,unit['id'])


def test_review_estimates_local_text_from_at_least_five_samples(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch)
    source=tmp_path/'sample.txt';source.write_text('First page\fSecond page')
    preview=plan(app,tasks,[source])
    rows=[{'id':preview['units'][0]['id'],'title':'Estimate'}]
    def report(engine):
        return app.import_review(preview['id'],app.generation,rows,engine)
    assert 'estimated_body_seconds' not in report('text')
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        for page in range(5):repo.log(conn,'ingest',engine='text-import',detail=f'page {page+1} done',elapsed_ms=200)
    assert report('text')['estimated_body_seconds']==.4
    assert 'estimated_body_seconds' not in report('store')


def test_quarantine_requires_current_preview_and_idle_jobs(tmp_path,monkeypatch):
    app,_=setup(tmp_path,monkeypatch)
    def orphan(text):
        source=tmp_path/'orphan.txt';source.write_text(text);digest=sha256_of(source)
        dest=app.root/'storage'/'originals'/digest[:2]/(digest+'.txt');dest.parent.mkdir(exist_ok=True);dest.write_text(text);return dest
    one=orphan('one');first=storage_orphans(app.root)
    two=orphan('two')
    with pytest.raises(ValueError,match='改变'):storage_orphans(app.root,first['token'])
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
        did=repo.create_document(conn,'Owned');repo.add_file(conn,did,'original',two.relative_to(app.root).as_posix(),'.txt',sha256_of(two))
        conn.execute("INSERT INTO jobs(kind,status) VALUES('ingest','pending')")
    preview=storage_orphans(app.root)
    assert [r['path'] for r in preview['files']]==[one.relative_to(app.root).as_posix()]
    with pytest.raises(ValueError,match='未收尾'):storage_orphans(app.root,preview['token'])
    with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:conn.execute("UPDATE jobs SET status='done'")
    result=storage_orphans(app.root,preview['token'])
    assert not one.exists() and two.is_file()
    assert (Path(result['directory'])/preview['files'][0]['path']).read_text()=='one'


def test_rerun_is_fresh_scoped_and_preserves_corrected_text_and_vectors(tmp_path,monkeypatch):
    app,tasks=setup(tmp_path,monkeypatch)
    monkeypatch.setenv('NATIVE_TOKEN','synthetic');monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    source=pdf(tmp_path/'source.pdf',2)
    with server() as remote:
        model=services.save_service(dict(id='rerun',name='Synthetic',type='ocr',provider='paddleocr',protocol='paddleocr-api',
            model='PP-StructureV3',base_url=remote['url'],key_env='NATIVE_TOKEN'))
        config=business.default_ingestion_config();config['parser']['model_id']=model['id']
        options={'ingestion':config,'remote_confirmed':True}
        preview=plan(app,tasks,[source]);submit(app,preview,[{'id':preview['units'][0]['id'],'title':'OCR'}],'profile',options)
        assert finish(tasks).state=='done'
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            did=conn.execute('SELECT id FROM documents').fetchone()[0]
        edit_page_with_text(app.root,did,1,'手工校对')
        with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
            conn.execute("INSERT INTO page_vectors(page_id,model,dim,vec) SELECT id,'test',1,zeroblob(4) FROM pages")
        def rerun(scope,include=False,confirmed=False):
            return submit_process(app,app.generation,[did],'ocr',options|{'ocr_reprocess':dict(scope=scope,include_corrected=include,confirmed=confirmed)},uuid.uuid4().hex)
        with pytest.raises(ValueError,match='确认'):rerun('all',True)
        rerun('all');assert finish(tasks).state=='done'
        assert list(remote['jobs'].values())[-1]['values']==['Physical 2']
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            first=repo.get_page(conn,did,1)
            assert first['ocr_text']=='手工校对' and first['review_status']=='corrected'
            assert [r[0] for r in conn.execute('SELECT page_id FROM page_vectors')]==[first['id']]
        config['parser']['page_range']='1'
        rerun('selected_pages',True,True);assert finish(tasks).state=='done'
        assert list(remote['jobs'].values())[-1]['values']==['Physical 1']
        assert len(remote['jobs'])==3
        with closing(connect(app.root/LIB_DB_NAME)) as conn,conn:
            first=repo.get_page(conn,did,1)
            assert first['ocr_text']=='Physical 1' and first['review_status']=='pending'
            assert conn.execute('SELECT count(*) FROM page_vectors').fetchone()[0]==0
            assert conn.execute("SELECT count(*) FROM page_ocr_attempts WHERE status='done'").fetchone()[0]==2
            assert conn.execute('SELECT text FROM page_previous_text WHERE page_id=?',(first['id'],)).fetchone()[0]=='手工校对'
            reader.restore_text(conn,first,expected_version=reader.text_hash(first['ocr_text']),commit_id=uuid.uuid4().hex)
            assert repo.get_page(conn,did,1)['ocr_text']=='手工校对'
        entered=threading.Event();release=threading.Event()
        tasks.start_operation('block-write',lambda *_:(entered.set(),release.wait(5),{})[-1],queue=True)
        try:
            assert entered.wait(2)
            receipt=rerun('selected_pages',True,True)
            assert receipt['accepted_count']==1
            edit_page_with_text(app.root,did,1,'受理后另一次校对')
        finally:
            release.set()
            finish(tasks)
        result=tasks.get(receipt['tasks'][0]['task_id'])
        assert (result.state,result.completed,result.total)==('partial',0,1)
        assert len(remote['jobs'])==3
        with closing(connect(app.root/LIB_DB_NAME)) as conn:
            assert repo.get_page(conn,did,1)['ocr_text']=='受理后另一次校对'
