from pathlib import Path
import sqlite3
import time
import pytest
from gui.desktop_service import DesktopService,DesktopError,inspect_library
from gui.tasks import TaskManager,TaskBusyError

def finish(tasks):
    deadline=time.monotonic()+20
    while tasks.active and time.monotonic()<deadline:time.sleep(.01)
    assert not tasks.active
    return tasks.snapshot()

def service(tmp_path):
    tasks=TaskManager();desktop=DesktopService(tasks);desktop.create(str(tmp_path),'中文资料库')
    return desktop,tasks

def plan(desktop,tasks,sources):
    desktop.plan_start([{'path':str(path),'kind':'directory' if path.is_dir() else 'file'} for path in sources],desktop.generation)
    snapshot=finish(tasks);assert snapshot.state=='done',snapshot.error
    return snapshot.result['plan']

def test_library_open_is_readonly_and_never_creates(tmp_path):
    missing=tmp_path/'does-not-exist'
    with pytest.raises(DesktopError):inspect_library(missing)
    assert not missing.exists()
    empty=tmp_path/'empty';empty.mkdir();sqlite3.connect(empty/'library.sqlite3').close()
    with pytest.raises(DesktopError,match='缺少'):inspect_library(empty)
    assert not (empty/'consume').exists()

@pytest.mark.parametrize(('change','reason'),[
    ('DELETE FROM schema_migrations','没有结构版本记录'),
    ('DELETE FROM schema_migrations WHERE version=8','迁移记录不连续'),
    ('INSERT INTO schema_migrations(version) VALUES(20)','结构版本为 20，当前程序最高支持 19'),
    ("UPDATE schema_migrations SET script_sha256='bad' WHERE version=14",'迁移 14 的摘要不匹配'),
])
def test_failed_switch_identifies_schema_problem_and_keeps_session(tmp_path, change, reason):
    from contextlib import closing
    from src.db import init_library, LIB_DB_NAME
    desktop, _ = service(tmp_path)
    before = desktop.snapshot()
    other = tmp_path / 'other'
    conn, _ = init_library(other)
    with closing(conn), conn:
        conn.execute(change)
    db = other / LIB_DB_NAME
    original = db.read_bytes()
    session = desktop._vector_session = object()
    with pytest.raises(DesktopError, match=reason):
        desktop.open(str(other))
    assert desktop.snapshot() == before
    assert desktop._vector_session is session
    assert db.read_bytes() == original

@pytest.mark.parametrize('schema',[13,14,15,16,17,18,19])
def test_current_desktop_upgrades_earlier_libraries_only_on_confirmation(tmp_path, schema):
    from contextlib import closing
    from src.db import connect, run_migrations, MIGRATIONS_DIR, LIB_DB_NAME
    from src.backup import verify_backup
    from src import repo
    root = tmp_path / 'legacy'
    root.mkdir()
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    for path in MIGRATIONS_DIR.glob('*.sql'):
        if int(path.name[:3]) <= schema:
            (scripts / path.name).write_bytes(path.read_bytes())
    db = root / LIB_DB_NAME
    with closing(connect(db)) as conn, conn:
        run_migrations(conn, scripts)
        doc = repo.create_document(conn, '示例书目')
        identity = conn.execute('SELECT uuid FROM documents WHERE id=?',(doc,)).fetchone()[0]
    before = db.read_bytes()
    desktop, tasks = service(tmp_path)
    info = desktop.open(str(root))
    assert info['schema_version'] == schema and info['target_schema'] == 19
    assert db.read_bytes() == before and not (root / 'backups').exists()
    if schema < 19:
        assert info['mode'] == 'needs_upgrade'
        desktop.upgrade(info['generation'])
        task = finish(tasks)
        assert task.state == 'done', task.error
        assert task.result['migrations'] == list(range(schema + 1, 20))
        snapshot, = (root / 'backups' / 'release').glob('*.zip')
        assert verify_backup(snapshot)['schema_version'] == schema
    else:
        assert info['mode'] == 'ready'
    reopened = desktop.open(str(root))
    assert reopened['mode'] == 'ready' and reopened['libraryUuid'] == info['libraryUuid']
    assert reopened['schema_version'] == 19 and not reopened['pending_migrations']
    with closing(connect(db)) as conn:
        assert conn.execute('SELECT uuid FROM documents WHERE id=?',(doc,)).fetchone()[0] == identity
        assert conn.execute('SELECT length(token) FROM vector_coverage_revision WHERE document_id=?',(doc,)).fetchone()[0] == 16
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()

def test_create_text_preflight_and_import_preserves_sources(tmp_path):
    desktop,tasks=service(tmp_path);source=tmp_path/'资料 原文.txt';source.write_text('第一逻辑页\f第二逻辑页',encoding='utf-8')
    original=source.read_bytes();preview=plan(desktop,tasks,[source])
    assert preview['units'][0]['pages']==2
    desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'研究文献'}],'text')
    snapshot=finish(tasks);assert snapshot.state=='done',snapshot.error
    assert source.read_bytes()==original
    info=desktop.snapshot();assert info['counts']['documents']==1 and info['counts']['pages']==2
    history=desktop.history(desktop.generation);assert history['rows'][0]['status']=='done'
    detail=desktop.detail(desktop.generation,snapshot.job_id);assert len(detail['items'])==1
    with sqlite3.connect(desktop.root/'library.sqlite3') as conn:
        assert conn.execute('SELECT title FROM documents').fetchone()[0]=='研究文献'
        assert [r[0] for r in conn.execute('SELECT ocr_text FROM pages ORDER BY page_no')]==['第一逻辑页','第二逻辑页']

def test_duplicate_import_cleans_only_staged_copy(tmp_path):
    desktop,tasks=service(tmp_path);source=tmp_path/'original.txt';source.write_text('重复试验',encoding='utf-8')
    for number in range(2):
        preview=plan(desktop,tasks,[source]);desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'文献'}],'text')
        result=finish(tasks);assert result.state=='done',result.error
        if number==1:assert result.result['skip_dup']==1
    assert source.is_file();assert desktop.snapshot()['counts']['documents']==1
    assert not list((desktop.root/'consume').rglob('*.txt'))

def test_preflight_change_and_stale_generation_rejected(tmp_path):
    desktop,tasks=service(tmp_path);source=tmp_path/'record.txt';source.write_text('A')
    preview=plan(desktop,tasks,[source]);source.write_text('B')
    desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'原件'}],'text')
    result=finish(tasks);assert result.state=='failed' and '改变' in result.error
    assert desktop.history(desktop.generation)['rows'][0]['status']=='failed'
    old=desktop.generation;desktop.open(str(desktop.root))
    with pytest.raises(DesktopError,match='改变'):desktop.history(old)

def test_selected_import_does_not_consume_unrelated_queue(tmp_path):
    desktop,tasks=service(tmp_path);other=desktop.root/'consume'/'agent.txt';other.write_text('CLI 排队资料',encoding='utf-8')
    source=tmp_path/'chosen.txt';source.write_text('仅导入所选资料',encoding='utf-8')
    preview=plan(desktop,tasks,[source]);desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'已选'}],'text')
    assert finish(tasks).state=='done';assert other.exists();assert desktop.snapshot()['counts']['documents']==1

def test_directory_group_and_job_failed_details(tmp_path):
    desktop,tasks=service(tmp_path);folder=tmp_path/'来源图录';folder.mkdir()
    (folder/'a.txt').write_text('图录第一卷',encoding='utf-8');(folder/'b.md').write_text('图录第二卷',encoding='utf-8')
    preview=plan(desktop,tasks,[folder]);assert preview['units'][0]['files']==2
    desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'同一部图录'}],'text')
    result=finish(tasks);assert result.state=='done',result.error
    assert desktop.snapshot()['counts']['documents']==1 and desktop.snapshot()['counts']['pages']==2

def test_busy_library_switch_and_invalid_title(tmp_path):
    desktop,tasks=service(tmp_path);tasks.start_probe()
    with pytest.raises(TaskBusyError):desktop.open(str(desktop.root))
    tasks.cancel_and_wait()
    for bad in ['../escape','CON','bad.']:
        with pytest.raises(DesktopError):desktop.create(str(tmp_path),bad)

@pytest.mark.parametrize('grouped',[True,False])
def test_same_batch_duplicates_are_confirmed_against_database(tmp_path,grouped):
    desktop,tasks=service(tmp_path);folder=tmp_path/'来源';folder.mkdir()
    first=folder/'one.txt';second=folder/'two.txt';first.write_text('同批次相同内容',encoding='utf-8');second.write_bytes(first.read_bytes())
    preview=plan(desktop,tasks,[folder] if grouped else [first,second])
    desktop.import_start(preview['id'],desktop.generation,[{'id':unit['id'],'title':unit['title']} for unit in preview['units']],'text')
    result=finish(tasks);assert result.state=='done',result.error
    assert result.result['files_in']==1 and result.result['skip_dup']==1
    assert desktop.snapshot()['counts']['documents']==1
    assert first.is_file() and second.is_file()

def synthetic_pdf(path,pages=3):
    import fitz
    pdf=fitz.open()
    for index in range(pages):pdf.new_page().insert_text((40,40),f'Synthetic page {index+1}')
    pdf.save(path);pdf.close()

def test_ocr_cancel_keeps_completed_pages_and_resumes(tmp_path,monkeypatch):
    import threading
    from src.ocr.base import PageResult
    desktop,tasks=service(tmp_path);source=tmp_path/'合成三页.pdf';synthetic_pdf(source)
    entered=threading.Event();release=threading.Event()
    class Engine:
        name='synthetic-reading-engine'
        calls=0
        def ocr_image(self,image_path):
            assert Path(image_path).read_bytes().startswith(b'\x89PNG')
            self.calls+=1
            if self.calls==1:entered.set();assert release.wait(5)
            return PageResult(f'合成识别页 {self.calls}',.99)
    desktop._engine_factory=lambda _:Engine()
    monkeypatch.setattr(desktop,'ocr_status',lambda:{'cpu_available':True})
    preview=plan(desktop,tasks,[source]);desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'OCR验收'}],'cpu')
    assert entered.wait(5)
    with pytest.raises(TaskBusyError):desktop.open(str(desktop.root))
    tasks.cancel();release.set();result=finish(tasks);assert result.state=='cancelled'
    assert desktop.snapshot()['counts']['pending_pages']==2
    desktop.resume(desktop.generation,'cpu');assert finish(tasks).state=='done'
    assert desktop.snapshot()['counts']['pending_pages']==0
    assert source.is_file()
    assert [job['status'] for job in desktop.history(desktop.generation)['rows']]==['done','cancelled']

def test_page_failure_is_partial_and_detail_is_real(tmp_path,monkeypatch):
    from src.ocr.base import PageResult
    desktop,tasks=service(tmp_path);source=tmp_path/'synthetic.pdf';synthetic_pdf(source)
    class Engine:
        name='failure-injection'
        calls=0
        def ocr_image(self,image_path):
            assert Path(image_path).read_bytes().startswith(b'\x89PNG');self.calls+=1
            if self.calls in (2,3):raise RuntimeError('合成第二页故障')
            return PageResult('合成成功正文',.98)
    desktop._engine_factory=lambda _:Engine();monkeypatch.setattr(desktop,'ocr_status',lambda:{'cpu_available':True})
    preview=plan(desktop,tasks,[source]);desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'部分完成验收'}],'cpu')
    result=finish(tasks);assert result.state=='partial' and result.failed_pages==1
    detail=desktop.detail(desktop.generation,result.job_id)
    assert detail['job']['status']=='partial' and detail['failed_pages'][0]['page_no']==2
    assert '第二页故障' in detail['failure_notes'][0]['detail']

def test_legacy_open_does_not_upgrade_and_explicit_upgrade_has_verified_backup(tmp_path):
    from src.db import connect,run_migrations,MIGRATIONS_DIR
    from src.backup import verify_backup
    legacy=tmp_path/'旧版资料库';legacy.mkdir();migrations=tmp_path/'旧迁移';migrations.mkdir()
    for script in MIGRATIONS_DIR.glob('*.sql'):
        if int(script.stem.split('_')[0])<=8:(migrations/script.name).write_bytes(script.read_bytes())
    conn=connect(legacy/'library.sqlite3');run_migrations(conn,migrations);conn.close()
    tasks=TaskManager();desktop=DesktopService(tasks);info=desktop.open(str(legacy))
    assert info['mode']=='needs_upgrade' and not (legacy/'backups').exists()
    assert info['libraryUuid'] is None
    desktop.upgrade(desktop.generation);result=finish(tasks);assert result.state=='done',result.error
    upgraded = desktop.snapshot()
    assert upgraded['mode'] == 'ready'
    assert upgraded['libraryUuid'] == result.result['library']['libraryUuid']
    assert upgraded['libraryUuid']
    assert desktop.open(str(legacy))['libraryUuid'] == upgraded['libraryUuid']
    snapshots=list((legacy/'backups'/'release').glob('*.zip'));assert len(snapshots)==1
    assert verify_backup(snapshots[0])['valid']

def test_external_pending_jobs_are_not_automatically_replayed(tmp_path):
    from src.jobs import create_job
    desktop,tasks=service(tmp_path);job=create_job(desktop.root,'ingest')
    rows=desktop.history(desktop.generation)['rows'];assert rows[0]['id']==job and rows[0]['interrupted']
    assert not tasks.active
