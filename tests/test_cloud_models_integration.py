"""Cloud-only application flows against a synthetic HTTP service."""
from argparse import Namespace
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from gui.desktop_service import DesktopError, DesktopService, StoreOnlyEngine
from gui.tasks import TaskManager
from src import cli, processing
from src.config import load_config, save_config
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost,::1')
    root = tmp_path / 'library'
    conn, _ = init_library(root)
    conn.close()
    return root


@contextmanager
def service(statuses=(), delay=0):
    state = {'requests': [], 'active': 0, 'peak': 0}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with lock:
                index = len(state['requests'])
                state['requests'].append({'path': self.path, 'body': body, 'authorization': self.headers.get('Authorization')})
                state['active'] += 1
                state['peak'] = max(state['peak'], state['active'])
            time.sleep(delay)
            status = statuses[index] if index < len(statuses) else 200
            payload = {'choices': [{'finish_reason': 'stop', 'message': {'content': '合成正文'}}]}
            if self.path.endswith('/embeddings'):
                payload = {'data': [{'index': i, 'embedding': [1, 2, 3]} for i, _ in enumerate(body['input'])]}
            if status != 200:
                payload = {'error': {'message': 'synthetic error'}}
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            with lock:
                state['active'] -= 1

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/v1', state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def cloud_profile(url, **ocr):
    return {'schema_version': 2, 'id': 'cloud', 'name': '合成云端配置', 'vectorize': False,
            'vision': {'deployment': 'cloud', 'adapter': 'openai-compatible',
                       'provider': '任意服务商品牌', 'base_url': url, 'model': 'vision-test',
                       'timeout': 5, 'retries': 0, 'concurrency': 1, **ocr}}


def pdf(root, pages):
    import pymupdf
    document = pymupdf.open()
    for n in range(pages):
        document.new_page().insert_text((30, 40), f'Synthetic page {n + 1}')
    document.save(root / 'consume' / 'synthetic.pdf')
    document.close()


def page_states(root):
    with connect(root / LIB_DB_NAME) as conn:
        return [tuple(row) for row in conn.execute('SELECT ocr_status,ocr_text FROM pages ORDER BY page_no')]


def test_empty_cloud_registry_still_lists_and_imports_text(library):
    desktop = DesktopService(TaskManager(step_delay=0.01))
    assert desktop.models()['profiles'] == []
    assert desktop.models()['default_id'] is None
    assert not desktop.ocr_status()['cpu_available']
    (library / 'consume' / 'text.txt').write_text('无需模型的合成正文', encoding='utf-8')
    cli.cmd_ingest(Namespace(library=library, engine='profile', device='auto', workers=1,
                            processing_profile=None, processing_config=None, embed=False,
                            allow_remote=False, dry_run=False, time_scan=False))
    assert page_states(library) == [('done', '无需模型的合成正文')]
    assert processing.profiles() == []


def test_unconfigured_pending_ocr_does_not_block_new_text(library):
    pdf(library, 1)
    ingest(library, StoreOnlyEngine(), register_only=True)
    (library / 'consume' / 'new-text.txt').write_text('待 OCR 页与新文本互不阻塞', encoding='utf-8')
    cli.cmd_ingest(Namespace(library=library, engine='profile', device='auto', workers=1,
                            processing_profile=None, processing_config=None, embed=False,
                            allow_remote=False, dry_run=False, time_scan=False))
    with connect(library / LIB_DB_NAME) as conn:
        rows=list(conn.execute('SELECT ocr_status,ocr_text FROM pages ORDER BY id'))
    assert [tuple(row) for row in rows] == [('pending',None),('done','待 OCR 页与新文本互不阻塞')]
    assert processing.profiles() == []


def test_old_local_selection_is_retained_but_cannot_run_or_be_selected(library):
    local = processing.save_profile(processing.default_profile() | {'vectorize': True})
    save_config(library, {'processing': {'profile': local['id']}})
    desktop = DesktopService(TaskManager(step_delay=0.01))
    desktop.open(library)
    assert desktop.models()['default_id'] == local['id']
    assert not desktop.models()['profiles'][0]['available']
    with pytest.raises(DesktopError, match='本地模型已暂停'):
        desktop.select_model(desktop.generation, local['id'])
    with pytest.raises(processing.ModelError, match='本地模型已暂停'):
        processing.create_vision(local)
    (library / 'consume' / 'local-paused-text.txt').write_text('旧本地自动向量配置不影响文本入库', encoding='utf-8')
    cli.cmd_ingest(Namespace(library=library, engine='profile', device='auto', workers=1,
                            processing_profile=None, processing_config=None, embed=False,
                            allow_remote=False, dry_run=False, time_scan=False))
    assert page_states(library) == [('done', '旧本地自动向量配置不影响文本入库')]
    assert load_config(library)['processing']['profile'] == local['id']


def test_cloud_pdf_retry_budget_and_failed_page_isolation(library):
    pdf(library, 3)
    with service([429, 200, 401, 200]) as (url, state):
        profile = processing.validate_profile(cloud_profile(url, retries=2))
        engines = processing.create_vision_pool(profile, allow_upload=True)
        try:
            result = ingest(library, engines[0], engines=engines)
        finally:
            processing.close_vision_pool(engines)
        assert len(state['requests']) == 4
        assert all(request['path'] == '/v1/chat/completions' for request in state['requests'])
    assert result['failed_pages'] == 1
    assert page_states(library) == [('done', '合成正文'), ('failed', None), ('done', '合成正文')]


def test_role_concurrency_bounds_actual_cloud_requests(library):
    pdf(library, 6)
    with service(delay=0.05) as (url, state):
        profile = processing.validate_profile(cloud_profile(url, concurrency=2) | {'workers': 7})
        engines = processing.create_vision_pool(profile, allow_upload=True)
        try:
            assert len(engines) == 2
            ingest(library, engines[0], engines=engines)
        finally:
            processing.close_vision_pool(engines)
        assert len(state['requests']) == 6
        assert state['peak'] == 2
    assert all(status == 'done' for status, _ in page_states(library))


def test_cancel_during_backoff_preserves_success_and_pending_pages(library):
    pdf(library, 3)
    cancel = threading.Event()
    outcome = {}
    with service([200, 429, 200]) as (url, state):
        engines = processing.create_vision_pool(processing.validate_profile(cloud_profile(url, retries=2)), allow_upload=True)

        def run():
            try:
                outcome['result'] = ingest(library, engines[0], should_cancel=cancel.is_set)
            except BaseException as exc:
                outcome['error'] = exc

        worker = threading.Thread(target=run)
        worker.start()
        deadline = time.monotonic() + 10
        while len(state['requests']) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(state['requests']) == 2
        cancel.set()
        worker.join(timeout=5)
        processing.close_vision_pool(engines)
        assert not worker.is_alive()
        assert 'error' not in outcome
        assert outcome['result']['cancelled']
        assert len(state['requests']) == 2
    assert page_states(library) == [('done', '合成正文'), ('pending', None), ('pending', None)]


def test_cloud_embedding_concurrency_and_measured_dimension(library):
    with service(delay=0.05) as (url, state):
        profile = processing.validate_profile({'id': 'embedding', 'name': '向量合成验收',
            'embedding': {'provider': '自填品牌', 'model': 'embedding-test', 'base_url': url,
                          'dim': 3, 'max_tokens': 64, 'batch_size': 1, 'concurrency': 2}})
        embedder = processing.create_embedder(profile)
        try:
            assert embedder.embed_query('这是完整的合成文本。' * 15).shape == (3,)
        finally:
            embedder.close()
        assert len(state['requests']) > 2 and state['peak'] == 2
        assert all('dimensions' not in item['body'] for item in state['requests'])
        result = processing.test_profile(profile)
        assert result['embedding']['dim'] == 3
        changed = processing.validate_profile(profile | {'embedding': profile['embedding'] | {'dim': 4, 'retries': 3}})
        before = len(state['requests'])
        with pytest.raises(processing.ModelError, match='配置 dim=4，实际 dim=3'):
            processing.test_profile(changed)
        assert len(state['requests']) == before + 1


def test_gui_saved_cloud_configuration_is_used_by_real_cli_and_gui_test(library, monkeypatch):
    monkeypatch.setenv('SK_CLOUD_TEST_KEY', 'synthetic-test-key')
    pdf(library, 1)
    with service() as (url, state):
        tasks = TaskManager(step_delay=0.01)
        desktop = DesktopService(tasks)
        desktop.open(library)
        saved = desktop.save_model(cloud_profile(url, key_env='SK_CLOUD_TEST_KEY', timeout=9, retries=1, concurrency=2))
        report = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'src.cli', 'ingest', str(library),
            '--processing-profile', saved['id'], '--allow-remote'], cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ), capture_output=True, text=True, encoding='utf-8', timeout=30)
        assert report.returncode == 0, report.stderr
        desktop.test_model(saved['id'], 'vision')
        deadline = time.monotonic() + 10
        while tasks.active and time.monotonic() < deadline:
            time.sleep(0.01)
        assert tasks.snapshot().state == 'done', tasks.snapshot().error
        assert len(state['requests']) == 2
        assert all(item['path'] == '/v1/chat/completions' and item['body']['model'] == 'vision-test'
                   and item['authorization'] == 'Bearer synthetic-test-key' for item in state['requests'])
        selected = desktop._processing('profile', {'profile_id': saved['id'], 'remote_confirmed': True}, roles=['vision'])
        assert selected['vision']['timeout'] == 9 and selected['vision']['retries'] == 1
        assert selected['vision']['concurrency'] == 2
