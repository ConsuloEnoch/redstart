"""Generated model-test libraries release Windows file handles without GC."""
from pathlib import Path
import json
import threading
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from src import service_test
from src.db import LIB_DB_NAME,connect,init_library
from src.model_access import cloud_protocols,parser_jobs,services
from src.model_access.contracts import ModelError,ParseResult,ProcessingCancelled
from test_cloud_protocols import server as synthetic_server


class CursorLease:
    def __init__(self,cursor):self.cursor=cursor;self.closed=False
    def execute(self,*args,**kwargs):self.cursor.execute(*args,**kwargs);return self
    def close(self):self.cursor.close();self.closed=True
    def __getattr__(self,name):return getattr(self.cursor,name)


class ConnectionLease:
    def __init__(self,connection):self.connection=connection;self.closed=False;self.cursors=[]
    def cursor(self):
        cursor=CursorLease(self.connection.cursor());self.cursors.append(cursor);return cursor
    def execute(self,*args,**kwargs):return self.cursor().execute(*args,**kwargs)
    def close(self):self.connection.close();self.closed=True
    def __enter__(self):self.connection.__enter__();return self
    def __exit__(self,*args):return self.connection.__exit__(*args)


@pytest.fixture
def resources(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token')
    leases=[];directories=[];events=[];records=[];engines=[]
    def tracked_connect(path):
        lease=ConnectionLease(connect(path));leases.append(lease);return lease
    monkeypatch.setattr(service_test,'connect',tracked_connect)
    monkeypatch.setattr(parser_jobs,'connect',tracked_connect)
    original_directory=tempfile.TemporaryDirectory
    class Directory(original_directory):
        def __init__(self,*args,**kwargs):super().__init__(*args,**kwargs);directories.append(self)
        def cleanup(self):
            if Path(self.name).name.startswith('service-test-'):
                events.append('directory-cleanup')
                assert all(engine.closed for engine in engines)
                assert all(lease.closed and all(cursor.closed for cursor in lease.cursors) for lease in leases)
            return super().cleanup()
    monkeypatch.setattr(tempfile,'TemporaryDirectory',Directory)
    original_recovery=service_test._recoverable_directory
    @contextmanager
    def recovery(model,active):
        with original_recovery(model,active) as folder:
            directories.append(SimpleNamespace(name=str(folder)))
            yield folder
    monkeypatch.setattr(service_test,'_recoverable_directory',recovery)
    original_remove=service_test.shutil.rmtree
    def remove(folder,*args,**kwargs):
        if Path(folder).parent.name=='service-tests':
            events.append('directory-cleanup')
            assert all(engine.closed for engine in engines)
            assert all(lease.closed and all(cursor.closed for cursor in lease.cursors) for lease in leases)
        return original_remove(folder,*args,**kwargs)
    monkeypatch.setattr(service_test.shutil,'rmtree',remove)
    def record(reference,metadata,*,expected_revision,cancelled=False):
        records.append((reference,dict(metadata),expected_revision,cancelled))
        return {'id':reference,'revision':expected_revision,'test':{'success':metadata['success']}}
    monkeypatch.setattr(services,'record_test_result',record)
    state={'leases':leases,'directories':directories,'events':events,'records':records,'engines':engines,
           'connect':tracked_connect,'directory_type':Directory,'remove':remove}
    try:yield state
    finally:
        # Retain strong references during assertions: neither connection nor
        # cursor refcounting/GC can hide an unclosed handle in this regression.
        for lease in leases:
            for cursor in lease.cursors:
                if not cursor.closed:cursor.close()
            if not lease.closed:lease.close()
        for directory in directories:
            if isinstance(directory,original_directory):original_directory.cleanup(directory)
            elif Path(directory.name).exists():original_remove(directory.name)


def model(provider='mineru',base='http://127.0.0.1:9999'):
    return {'id':'synthetic-service','revision':'synthetic-revision','type':'ocr','provider':provider,
        'protocol':'mineru-api' if provider=='mineru' else 'paddleocr-api',
        'model':'pipeline' if provider=='mineru' else 'PP-StructureV3','base_url':base,'key_env':'NATIVE_TOKEN'}


def fake_parser(resources,monkeypatch,*,failure=None,cancel=None,close_failure=False):
    class Engine:
        name='synthetic-parser'
        def __init__(self,root):
            self.root=Path(root);self.closed=False;self.connection=resources['connect'](self.root/LIB_DB_NAME)
            self.cursor=self.connection.cursor();self.cursor.execute('SELECT 1').fetchone()
            resources['engines'].append(self)
        def configure_file(self,path,pages):assert Path(path).is_file() and pages==[1]
        def ocr_file_page(self,*args):
            if cancel:cancel.set();raise ProcessingCancelled('连接测试已取消。')
            if failure:raise failure
            return ParseResult('完全合成的识别正文')
        def close(self):
            assert self.root.is_dir()
            resources['events'].append('engine-close')
            self.cursor.close();self.connection.close();self.closed=True
            if close_failure:raise PermissionError('synthetic-private-path/library.sqlite3')
    monkeypatch.setattr(cloud_protocols,'create_parser',lambda service,business,root,**kwargs:Engine(root))


def assert_removed(resources):
    assert resources['directories']
    assert all(not Path(directory.name).exists() for directory in resources['directories'])
    assert resources['events'].index('engine-close')<resources['events'].index('directory-cleanup')


def assert_recoverable(resources):
    persistent=[Path(directory.name) for directory in resources['directories'] if Path(directory.name).parent.name=='service-tests']
    assert persistent and all(path.is_dir() for path in persistent)
    assert all(engine.closed for engine in resources['engines'])
    assert all(lease.closed and all(cursor.closed for cursor in lease.cursors) for lease in resources['leases'])


def test_parse_request_store_closes_all_connections_and_cursors(resources,tmp_path):
    root=tmp_path/'library';conn,_=init_library(root);conn.close()
    store=parser_jobs.ParseRequestStore(root)
    assert resources['leases'][-1].closed
    assert store.rows('digest','model','revision')==[] and store.get('missing') is None
    row=store.ensure(source=root/'fixture.pdf',source_hash='digest',service={'id':'model'},revision='revision',pages=[1],recipe='recipe')
    assert store.begin_submission(row['id']) and not store.begin_submission(row['id'])
    store.update(row['id'],state='remote_failed',remote_id='prior-task')
    assert store.reset_remote_failed(row['id']) and not store.reset_remote_failed(row['id'])
    assert store.get(row['id'])['state']=='new'
    with pytest.raises(ModelError):store.update('missing',state='done')
    assert all(lease.closed and all(cursor.closed for cursor in lease.cursors) for lease in resources['leases'])
    # On Windows this fails with WinError 32 while any SQLite handle survives.
    database=root/LIB_DB_NAME;renamed=database.with_suffix('.released')
    database.rename(renamed);renamed.unlink()


def test_ocr_success_releases_engine_and_database_before_generated_cleanup(resources,monkeypatch):
    fake_parser(resources,monkeypatch)
    result=service_test.test_service(model())
    assert result['success'] and result['parser']['chars']>0
    assert resources['records'][0][0::2]==('synthetic-service','synthetic-revision')
    assert_removed(resources)


def test_ocr_original_http_error_releases_handles_and_keeps_recovery(resources,monkeypatch):
    failure=ModelError('云端协议请求失败（HTTP 403）。')
    fake_parser(resources,monkeypatch,failure=failure,close_failure=True)
    with pytest.raises(ModelError) as caught:service_test.test_service(model())
    assert caught.value is failure
    assert caught.value.public_result['error']=='云端协议请求失败（HTTP 403）。'
    assert not resources['records'][0][1]['success']
    assert 'synthetic-private-path' not in json.dumps(caught.value.public_result)
    assert_recoverable(resources)


def test_ocr_cancel_releases_engine_and_keeps_only_generated_recovery(resources,monkeypatch):
    cancel=threading.Event();fake_parser(resources,monkeypatch,cancel=cancel)
    with pytest.raises(ProcessingCancelled) as caught:service_test.test_service(model(),cancel)
    assert not caught.value.public_result['success'] and not resources['records'][0][1]['success']
    assert caught.value.public_result['cancelled'] and resources['records'][0][3]
    assert_recoverable(resources)


def test_precancelled_test_records_cancel_without_creating_fixture(resources):
    cancel=threading.Event();cancel.set()
    with pytest.raises(ProcessingCancelled) as caught:service_test.test_service(model(),cancel)
    assert caught.value.public_result['cancelled'] and resources['records'][0][3]
    assert not resources['directories'] and not resources['engines']


def test_result_recording_oserror_does_not_replace_original_service_failure(resources,monkeypatch):
    failure=ModelError('云端协议请求失败（HTTP 401）。')
    fake_parser(resources,monkeypatch,failure=failure)
    def denied(*args,**kwargs):raise PermissionError('synthetic-private-path/model.toml')
    monkeypatch.setattr(services,'record_test_result',denied)
    with pytest.raises(ModelError) as caught:service_test.test_service(model())
    assert caught.value is failure and caught.value.public_result['recording_failed']
    assert 'synthetic-private-path' not in json.dumps(caught.value.public_result)
    assert_recoverable(resources)


def test_generated_cleanup_oserror_keeps_successful_service_verdict(resources,monkeypatch):
    fake_parser(resources,monkeypatch)
    original=resources['remove']
    def failing_cleanup(folder,*args,**kwargs):
        original(folder,*args,**kwargs)
        if Path(folder).parent.name=='service-tests':raise PermissionError('synthetic-private-cleanup-path')
    monkeypatch.setattr(service_test.shutil,'rmtree',failing_cleanup)
    result=service_test.test_service(model())
    assert result['success'] and resources['records'][0][1]['success']
    assert 'synthetic-private-cleanup-path' not in json.dumps(result)
    assert_removed(resources)


def test_preparation_oserror_records_safe_failure_bound_to_service_revision(resources,monkeypatch):
    def denied(*args,**kwargs):raise PermissionError('synthetic-private-path/credentials/library.sqlite3')
    monkeypatch.setattr(service_test,'init_library',denied)
    with pytest.raises(ModelError) as caught:service_test.test_service(model())
    result=caught.value.public_result
    assert result['service_id']=='synthetic-service' and result['service_revision']=='synthetic-revision'
    assert not result['success'] and not resources['records'][0][1]['success']
    assert 'PermissionError' in str(caught.value) and 'synthetic-private-path' not in str(caught.value)
    assert 'synthetic-private-path' not in json.dumps(result)
    assert_recoverable(resources)


@pytest.mark.parametrize('provider',['paddleocr','mineru'])
def test_real_native_test_cleans_generated_database_with_retained_handle_references(resources,provider):
    with synthetic_server() as state:
        service=model(provider,state['url']+('/api/v4' if provider=='mineru' else ''))
        result=service_test.test_service(service)
        assert result['success'] and result['parser']['pages']==1
        assert all(lease.closed and all(cursor.closed for cursor in lease.cursors) for lease in resources['leases'])
        assert all(not Path(directory.name).exists() for directory in resources['directories'])


def test_native_mineru_http_failure_preserves_status_handles_and_generated_recovery(resources):
    with synthetic_server() as state:
        service=model('mineru',state['url']+'/synthetic-denied')
        with pytest.raises(cloud_protocols.ProtocolHTTPError,match='HTTP 404') as caught:
            service_test.test_service(service)
        assert not caught.value.public_result['success']
        assert 'library.sqlite3' not in str(caught.value)
        assert all(lease.closed and all(cursor.closed for cursor in lease.cursors) for lease in resources['leases'])
        assert_recoverable(resources)
