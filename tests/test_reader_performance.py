"""Synthetic read-path and protocol scheduling regressions; no personal library."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import uuid

import pytest

from gui import catalogue_service
from gui.desktop_service import DesktopService, ReaderCancelled, readonly
from gui.electron_sidecar import PROTOCOL_VERSION, SidecarProtocol
from gui.tasks import TaskManager
from src.db import init_library


_COLD_SIDECAR = r'''
import importlib.abc
import json
import sys
forbidden = set(json.loads(sys.argv[1]))
class NoModelRuntime(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + '.') for name in forbidden):
            raise AssertionError('reading imported a numerical/model runtime: ' + fullname)
assert not any(name in sys.modules for name in forbidden)
sys.meta_path.insert(0, NoModelRuntime())
from gui.electron_sidecar import main
raise SystemExit(main())
'''


def request(method, **params):
    return {'v': PROTOCOL_VERSION, 'id': uuid.uuid4().hex, 'method': method, 'params': params}


@pytest.fixture
def library(tmp_path):
    root = tmp_path / 'synthetic-reader'
    conn, _ = init_library(root)
    conn.execute("INSERT INTO library_ingestion_defaults(singleton,config_json,index_space_id,updated_at) VALUES(1,'{}',NULL,'synthetic')")
    conn.execute("INSERT INTO documents(id,title) VALUES(1,'Target'),(2,'Unrelated')")
    conn.execute("INSERT INTO pages(document_id,page_no,ocr_text,ocr_status) VALUES(1,1,'Target page','done')")
    conn.executemany("INSERT INTO pages(document_id,page_no,ocr_text,ocr_status) VALUES(2,?,?,'done')",
                     ((number, 'Unrelated text' * 100) for number in range(1, 1001)))
    conn.commit()
    conn.close()
    service = DesktopService(TaskManager())
    service.open(str(root))
    return service


def test_target_page_skips_whole_library_checks_and_metadata(library, monkeypatch):
    import gui.desktop_service as desktop
    monkeypatch.setattr(desktop, 'inspect_library', lambda _root: pytest.fail('read performed a whole-library inspection'))
    original = catalogue_service.metadata
    selected = []

    def metadata(conn, doc_id=None, **kwargs):
        assert doc_id == 1, 'page read requested metadata for unrelated documents'
        selected.append(doc_id)
        return original(conn, doc_id, **kwargs)

    monkeypatch.setattr('src.catalogue_service.metadata', metadata)
    result = library.catalogue_page(library.generation, 1, 1, {})
    assert ''.join(segment['text'] for segment in result['segments']) == 'Target page'
    assert selected == [1]
    assert not library._readers


def test_target_metadata_matches_catalogue_metadata(library):
    with readonly(library.root) as conn:
        assert catalogue_service.metadata(conn, 1)[1] == catalogue_service.metadata(conn)[1]


def test_target_chunk_coverage_matches_catalogue_without_unrelated_pages(library):
    import hashlib
    from contextlib import closing
    from src.db import connect
    with closing(connect(library.root / 'library.sqlite3')) as conn:
        page_id = conn.execute('SELECT id FROM pages WHERE document_id=1').fetchone()[0]
        conn.execute("UPDATE library_ingestion_defaults SET index_space_id='space-v3:synthetic'")
        conn.execute("INSERT INTO files(id,document_id,role,file_path,content_hash) VALUES(1,1,'source','storage/synthetic.txt','synthetic')")
        conn.execute("INSERT INTO text_chunk_sets(id,document_id,source_file_id,space_id,scope_json,recipe_json,source_manifest_json) VALUES('set',1,1,'space-v3:synthetic','{}','{}','{}')")
        conn.execute("INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash,state) VALUES('chunk','set',1,'Target','synthetic','active')")
        conn.execute("INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES('chunk','space-v3:synthetic',1,?)", (bytes(4),))
        conn.execute("INSERT INTO chunk_spans(chunk_id,ordinal,page_id,page_start,page_end,chunk_start,chunk_end,page_text_hash) VALUES('chunk',1,?,0,6,0,6,?)", (page_id, hashlib.sha256(b'Target page').hexdigest()))
        conn.commit()
    with readonly(library.root) as conn:
        target = catalogue_service.metadata(conn, 1)[1]
        assert target == catalogue_service.metadata(conn)[1]
        assert target['vectorPartial'] == 1 and not target['vectorComplete']


def test_reader_page_has_light_summary_without_changing_legacy_shape(library):
    legacy = library.catalogue_page(library.generation, 1, 1, {})
    current = library.catalogue_page(library.generation, 1, 1, {}, identity=True)
    assert {name: current[name] for name in legacy if name != 'doc'} == {name: value for name, value in legacy.items() if name != 'doc'}
    assert current['doc'] == {name: legacy['doc'][name] for name in ('id', 'title', 'pages', 'itemTime')} | {'readerRevision': 0}
    assert current['pageId'] > 0 and current['textFormat'] == 'plain'
    for name in ('pageUuid', 'documentUuid', 'libraryUuid'):
        assert uuid.UUID(current[name]).hex == current[name].replace('-', '')
    assert current['sourceRefs'] == []


def test_modern_reader_never_computes_current_book_metadata_or_coverage(library, monkeypatch):
    from contextlib import closing
    from src.db import connect
    with closing(connect(library.root / 'library.sqlite3')) as conn, conn:
        conn.execute("UPDATE library_ingestion_defaults SET index_space_id='space-v3:synthetic'")
        # Use an offset valid in the destination edition while moving pages.
        conn.execute("""UPDATE pages SET document_id=1,page_no=page_no+1,version_id=
            (SELECT id FROM document_versions WHERE document_id=1 AND is_adopted=1)
            WHERE document_id=2""")
        # Leave the stored page_count at its old value: indexed MAX still makes
        # all physical pages accessible without loading their OCR text.
    monkeypatch.setattr('src.catalogue_service.metadata', lambda *_args, **_kwargs: pytest.fail('modern page computed book metadata'))
    monkeypatch.setattr('src.catalogue_service._document_coverage', lambda *_args, **_kwargs: pytest.fail('modern page computed book coverage'))
    result = library.catalogue_page(library.generation, 1, 1, {}, identity=True)
    assert result['doc'] == {'id': 1, 'title': 'Target', 'pages': 1001, 'readerRevision': 0, 'itemTime': None}
    assert ''.join(segment['text'] for segment in result['segments']) == 'Target page'


def test_light_reader_revision_tracks_navigation_data_not_unrelated_job_logs(library):
    from contextlib import closing
    from gui.reader_service import dispatch
    from src.db import connect
    before = library.catalogue_page(library.generation, 1, 1, {}, identity=True)
    with closing(connect(library.root / 'library.sqlite3')) as conn, conn:
        conn.execute("INSERT INTO ingest_log(document_id,action,detail) VALUES(2,'synthetic-task-progress','unrelated')")
    after_log = library.catalogue_page(library.generation, 1, 1, {}, identity=True)
    assert after_log['doc']['readerRevision'] == before['doc']['readerRevision']
    dispatch(library, 'reader.annotations-upsert', {'generation': library.generation, 'doc_id': 1,
        'page_id': before['pageId'], 'annotation': {'ranges': [{'start': 0, 'end': 6}], 'exact': 'Target',
          'textVersion': before['textVersion'], 'kind': 'highlight'}})
    after_mark = library.catalogue_page(library.generation, 1, 1, {}, identity=True)
    assert after_mark['doc']['readerRevision'] == before['doc']['readerRevision'] + 1
    assert after_mark['textVersion'] == before['textVersion']


def test_generation_switch_cancels_and_drains_private_read_connection(library, tmp_path):
    other = tmp_path / 'other-library'
    conn, _ = init_library(other)
    conn.close()
    entered = threading.Event()

    def read():
        with library.reader_connection(library.generation) as conn:
            entered.set()
            conn.execute('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT sum(x) FROM n').fetchone()

    previous = library.generation
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(read)
        assert entered.wait(2)
        result = library.open(str(other))
        with pytest.raises(ReaderCancelled):
            pending.result(timeout=2)
    assert result['generation'] != previous and not library._readers
    with pytest.raises(ValueError, match='改变'):
        library.catalogue_page(previous, 1, 1, {})


@pytest.fixture
def protocol(library, monkeypatch):
    protocol = SidecarProtocol(TaskManager())
    protocol.desktop = library
    responses = {}
    condition = threading.Condition()

    def write(response):
        with condition:
            if 'id' in response:
                responses[response['id']] = response
            condition.notify_all()

    monkeypatch.setattr(protocol, 'write', write)

    def response(frame):
        with condition:
            assert condition.wait_for(lambda: frame['id'] in responses, timeout=3)
            return responses[frame['id']]

    yield protocol, response
    protocol.close()


def test_busy_business_call_does_not_block_reader(protocol, library, monkeypatch):
    protocol, response = protocol
    entered, release = threading.Event(), threading.Event()

    def slow_catalogue(*_args, cancel, sort_progress):
        assert not cancel.is_set()
        entered.set()
        assert release.wait(3)
        return {'rows': []}

    monkeypatch.setattr(library, 'catalogue', slow_catalogue)
    business = request('catalogue.query', generation=library.generation, query={})
    protocol.submit(business)
    try:
        assert entered.wait(2)
        page = request('reader.page', generation=library.generation, doc_id=1, page=1, query={})
        protocol.submit(page)
        assert response(page)['ok']
        fields = request('catalogue.admin', generation=library.generation, operation='fields')
        protocol.submit(fields)
        assert response(fields)['result']['fields'] == []
    finally:
        release.set()
    assert response(business)['ok']


def test_timed_out_catalogue_reads_release_the_queue_and_writes_stay_serial(protocol, library, monkeypatch):
    protocol, response = protocol
    entered = threading.Event()
    original = catalogue_service.query_catalogue
    calls = []

    def slow_query(conn, *args, **kwargs):
        calls.append(args[0])
        entered.set()
        conn.execute('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT sum(x) FROM n').fetchone()
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(catalogue_service, 'query_catalogue', slow_query)
    active = request('catalogue.query', generation=library.generation, query={}, request_id='active')
    queued = request('catalogue.query', generation=library.generation, query={}, request_id='queued')
    protocol.submit(active)
    assert entered.wait(2)
    protocol.submit(queued)
    write = request('catalogue.admin', generation=library.generation, operation='field-save',
                    args={'name': '合成字段', 'kind': 'number'})
    future = protocol.submit(write)
    fields = request('catalogue.admin', generation=library.generation, operation='fields')
    protocol.submit(fields)
    assert not response(fields)['result']['fields'] and not future.done()
    for key in ('queued','active'):
        cancel = request('reader.cancel', request_id=key)
        protocol.submit(cancel)
        assert response(cancel)['result']['cancelled']
    assert response(active)['error']['code'] == response(queued)['error']['code'] == 'cancelled'
    assert len(calls) == 1
    assert response(write)['ok']
    monkeypatch.setattr(catalogue_service, 'query_catalogue', original)
    again = request('catalogue.query', generation=library.generation, query={}, request_id='active')
    protocol.submit(again)
    assert response(again)['result']['ids'] == [1, 2]


def test_cancel_reaches_running_sql_and_subsequent_read_succeeds(protocol, library, monkeypatch):
    protocol, response = protocol
    entered = threading.Event()
    original = catalogue_service.read_page

    def slow_read(conn, *args, **kwargs):
        entered.set()
        conn.execute('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT sum(x) FROM n').fetchone()
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(catalogue_service, 'read_page', slow_read)
    page = request('reader.page', generation=library.generation, doc_id=1, page=1, query={}, request_id='cancel-me')
    protocol.submit(page)
    assert entered.wait(2)
    cancel = request('reader.cancel', request_id='cancel-me')
    protocol.submit(cancel)
    assert response(cancel)['result']['cancelled']
    assert response(page)['error']['code'] == 'cancelled'
    assert not library._readers
    monkeypatch.setattr(catalogue_service, 'read_page', original)
    again = request('reader.page', generation=library.generation, doc_id=1, page=1, query={}, request_id='cancel-me')
    protocol.submit(again)
    assert response(again)['ok']


def test_read_pool_has_two_workers_and_bounded_waiting(protocol, library, monkeypatch):
    protocol, response = protocol
    active = 0
    maximum = 0
    entered = threading.Event()
    lock = threading.Lock()

    def slow_page(*_args, cancel=None, **_kwargs):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
            if active == 2:
                entered.set()
        try:
            assert cancel.wait(3)
            raise ReaderCancelled('读取已取消。')
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(library, 'catalogue_page', slow_page)
    frames = [request('reader.page', generation=library.generation, doc_id=1, page=1, query={}) for _ in range(9)]
    for frame in frames:
        protocol.submit(frame)
    assert entered.wait(2)
    assert response(frames[-1])['error']['code'] == 'busy'
    protocol.cancel_all_reads()
    for frame in frames[:-1]:
        assert response(frame)['error']['code'] == 'cancelled'
    assert maximum == 2


@pytest.mark.parametrize('selection', ['new-library', 'stored-space', 'legacy-cloud-profile'])
def test_real_cold_jsonl_read_does_not_import_numerical_or_model_runtime(library, tmp_path, selection):
    """A fresh process catches imports hidden by the full suite's warm modules."""
    from contextlib import closing
    from src.db import connect
    runtime = tmp_path / 'cold-runtime'
    runtime.mkdir()
    with closing(connect(library.root / 'library.sqlite3')) as conn, conn:
        if selection == 'stored-space':
            conn.execute("UPDATE library_ingestion_defaults SET index_space_id='space-v3:synthetic'")
        else:
            conn.execute('DELETE FROM library_ingestion_defaults')
    if selection == 'legacy-cloud-profile':
        (library.root / 'config.toml').write_text('[processing]\nprofile="cold-synthetic"\n', encoding='utf-8')
        profiles = runtime / 'models'
        profiles.mkdir()
        (profiles / 'cold-synthetic.toml').write_text('''schema_version=2
id="cold-synthetic"
name="Synthetic legacy profile"
vectorize=false
[embedding]
adapter="openai-embed"
deployment="cloud"
model="synthetic"
dim=2
max_tokens=512
base_url="http://127.0.0.1:9999/v1"
''', encoding='utf-8')
    forbidden = ['numpy', 'paddle', 'paddleocr', 'paddlex', 'fastembed', 'onnxruntime', 'torch', 'transformers', 'sentence_transformers']
    if selection != 'legacy-cloud-profile':
        forbidden.append('src.processing')
    repository = Path(__file__).resolve().parents[1]
    env = dict(os.environ, SK_RUNTIME_DIR=str(runtime), TMP=str(runtime), TEMP=str(runtime),
               SK_ELECTRON_USER_DATA=str(runtime / 'electron'), PYTHONIOENCODING='utf-8')
    messages = queue.Queue()
    with (tmp_path / 'cold-sidecar.stderr.log').open('w', encoding='utf-8') as errors:
        process = subprocess.Popen([sys.executable, '-X', 'utf8', '-c', _COLD_SIDECAR, json.dumps(forbidden)],
            cwd=repository, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
            text=True, encoding='utf-8', bufsize=1)
        def receive():
            for line in process.stdout:
                messages.put(json.loads(line))
        receiver = threading.Thread(target=receive, daemon=True)
        receiver.start()
        counter = 0
        def rpc(method, params):
            nonlocal counter
            counter += 1
            ident = f'cold-{counter}'
            process.stdin.write(json.dumps({'v': 1, 'id': ident, 'method': method, 'params': params}) + '\n')
            process.stdin.flush()
            deadline = time.monotonic() + 10
            while True:
                response = messages.get(timeout=max(.001, deadline - time.monotonic()))
                if response.get('id') == ident:
                    assert response.get('ok'), response
                    return response['result']
        try:
            generation = rpc('library.open', {'path': str(library.root)})['generation']
            result = rpc('reader.page', {'generation': generation, 'doc_id': 1, 'page': 1, 'query': {}})
            assert ''.join(item['text'] for item in result['segments']) == 'Target page'
            assert result['doc']['id'] == 1 and result['pageUuid']
            rpc('host.shutdown', {})
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            receiver.join(timeout=2)
            process.stdout.close()
