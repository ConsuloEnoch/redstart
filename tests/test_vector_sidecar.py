"""Sidecar concurrency, mock HTTP outbound check, cancellation and session cache tests."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import threading
import time
import numpy as np
import pytest

from gui.electron_sidecar import PROTOCOL_VERSION, SidecarProtocol
from src import chunk_index, repo
from src.business_pipeline import bind_index
from src.db import LIB_DB_NAME, connect, init_library
from src.model_access.services import save_service, service_capabilities
from src.textnorm import prepare_for_index


def test_first_vector_query_returns_on_an_idle_jsonl_pipe(tmp_path, monkeypatch):
    """A standalone client can wait for its first answer without polling the GUI."""
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('SK_VECTOR_TEST_KEY', 'synthetic-loopback-only')
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    server = MockEmbeddingServer()
    try:
        svc = save_service({
            'id': 'pipe-model', 'name': '合成服务', 'type': 'embedding', 'provider': 'custom',
            'protocol': 'openai-compatible', 'model': 'mock-emb', 'base_url': server.url,
            'key_env': 'SK_VECTOR_TEST_KEY', 'capabilities': {'max_input_tokens': 512},
        })
        svc['capabilities'] = service_capabilities(svc)
        library = tmp_path / 'library'
        _create_library(library, svc, {
            'dimension': 8, 'max_input_tokens': 512,
            'text_chunking': {'mode': 'custom', 'size': 30, 'overlap': 5},
        }, [('合成卷', ['铁路建设与经费。'])])
        server.requests.clear()
        frames = Queue()
        with (tmp_path / 'stderr.log').open('w', encoding='utf-8') as errors:
            child = subprocess.Popen(
                [sys.executable, '-X', 'utf8', '-m', 'gui.electron_sidecar'],
                cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=errors, env=os.environ.copy(), text=True, encoding='utf-8',
            )
            def receive():
                for line in child.stdout:
                    frame = json.loads(line)
                    if 'id' in frame:
                        frames.put(frame)

            def rpc(method, params):
                child.stdin.write(json.dumps({'v': PROTOCOL_VERSION, 'id': method,
                                              'method': method, 'params': params}) + '\n')
                child.stdin.flush()
                reply = frames.get(timeout=15)
                assert reply['id'] == method and reply['ok'], reply
                return reply['result']

            receiver = threading.Thread(target=receive, daemon=True)
            receiver.start()
            try:
                generation = rpc('library.open', {'path': str(library)})['generation']
                status = rpc('vector.status', {'generation': generation})
                result = rpc('vector.search', {
                    'generation': generation, 'query': '铁路', 'expected_space_id': status['spaceId'],
                    'expected_service_id': svc['id'], 'expected_service_revision': svc['revision'],
                })
                assert [row['document']['title'] for row in result['rows']] == ['合成卷']
                assert len(server.requests) == 1
            finally:
                child.stdin.close()
                try:
                    child.wait(5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(5)
                receiver.join(5)
                child.stdout.close()
    finally:
        server.close()


class SinkStream:
    """Thread-safe JSONL capture sink for SidecarProtocol responses."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self.frames: dict[str, dict] = {}

    def write(self, data: str) -> int:
        for line in data.splitlines():
            if not line.strip():
                continue
            msg = json.loads(line)
            if 'id' in msg:
                with self._cond:
                    self.frames[msg['id']] = msg
                    self._cond.notify_all()
        return len(data)

    def flush(self):
        pass

    def wait_for(self, req_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        with self._cond:
            while req_id not in self.frames:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f'timed out waiting for response {req_id}')
                self._cond.wait(remaining)
            return self.frames[req_id]


class MockEmbeddingServer:
    def __init__(self):
        self.requests: list[dict] = []
        self.delay_event: threading.Event | None = None
        self.status_code = 200
        self.entered = threading.Event()
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                with parent._lock:
                    parent.requests.append({'path': self.path, 'body': body})
                    delay = parent.delay_event
                    code = parent.status_code
                parent.entered.set()
                if delay is not None:
                    delay.wait(timeout=5.0)
                if code != 200:
                    payload = json.dumps({'error': {'code': str(code), 'message': 'Unauthorized' if code == 401 else 'Too Many Requests'}}).encode('utf-8')
                    self.send_response(code)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                inputs = body.get('input', [])
                data = []
                for idx, text in enumerate(inputs):
                    vec = np.zeros(8, dtype=np.float32)
                    for ch in text:
                        vec[ord(ch) % 8] += 1.0
                    n = float(np.linalg.norm(vec))
                    vec = (vec / n) if n > 0 else np.eye(1, 8, dtype=np.float32)[0]
                    data.append({'index': idx, 'embedding': vec.tolist()})
                payload = json.dumps({'data': data}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}/v1'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


def _create_library(root, svc, business, docs: list[tuple[str, list[str]]]):
    conn, _ = init_library(root)
    conn.close()
    with connect(root / LIB_DB_NAME) as conn, conn:
        for title, pages in docs:
            did = repo.create_document(conn, title)
            repo.apply_meta(conn, did, {'author': '编者', 'pub_year': '1935'}, 'manual')
            fid = repo.add_file(conn, did, 'source', f'storage/{did}.txt', '.txt', f'h-{did}')
            for pno, text in enumerate(pages, 1):
                repo.ensure_page_placeholder(conn, did, pno, fid)
                pid = conn.execute('SELECT id FROM pages WHERE document_id=? AND page_no=?', (did, pno)).fetchone()[0]
                norm, seg = prepare_for_index(text)
                repo.fill_page(conn, pid, text=text, norm=norm, seg=seg, engine='test', conf=1.0)
            repo.update_document_status(conn, did)
        bind_index(conn, {
            'config': {'parser': {'enabled': False, 'model_id': None}, 'embedding': {'enabled': True, 'model_id': svc['id'], **business}},
            'services': {'embedding': svc},
        })
    embedder = chunk_index.ChunkEmbedder(svc, business)
    try:
        res = chunk_index.embed_missing(root, embedder)
        assert res['embedded'] > 0, res
    finally:
        embedder.close()


def test_sidecar_vector_outbound_cache_nonblocking_reads_and_switch(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost,::1')
    monkeypatch.setenv('SK_VECTOR_TEST_KEY', 'synthetic-loopback-only')
    server = MockEmbeddingServer()
    sink = SinkStream()
    proto = SidecarProtocol(demo=False, stream=sink)
    try:
        svc = save_service({
            'id': 'emb-http',
            'name': 'Local Mock Emb',
            'type': 'embedding',
            'provider': 'custom',
            'protocol': 'openai-compatible',
            'model': 'mock-emb',
            'base_url': server.url,
            'key_env': 'SK_VECTOR_TEST_KEY',
            'enabled': True,
            'capabilities': {'max_input_tokens': 512},
        })
        svc['capabilities'] = service_capabilities(svc)
        business = {'dimension': 8, 'max_input_tokens': 512, 'text_chunking': {'mode': 'custom', 'size': 30, 'overlap': 5}}

        lib1 = tmp_path / 'lib1'
        lib2 = tmp_path / 'lib2'
        _create_library(lib1, svc, business, [
            ('上海铁路文献', ['上海铁路建设规划与融资记录。' * 4, '沪宁铁路第二页补充资料。' * 4]),
            ('南京教育调查', ['南京地方学校师资调查报告。' * 3]),
        ])
        _create_library(lib2, svc, business, [('北平档案', ['北平市政档册记录。'])])
        server.requests.clear()

        def call(req_id, method, params=None):
            proto.submit({'v': PROTOCOL_VERSION, 'id': req_id, 'method': method, 'params': params or {}})

        # 1. Open lib1 & read status (0 network calls)
        call('open1', 'library.open', {'path': str(lib1)})
        gen1 = sink.wait_for('open1')['result']['generation']
        call('st1', 'vector.status', {'generation': gen1})
        st = sink.wait_for('st1')
        assert st['ok'] is True
        assert st['result']['state'] == 'ready'
        assert len(server.requests) == 0

        # 2. Submit query -> exactly 1 POST with only query text
        call('vs1', 'vector.search', {
            'generation': gen1,
            'request_id': 'req-vs1',
            'query': '上海铁路融资',
            'filters': {},
            'scope': None,
            'limit': 20,
            'expected_space_id': st['result']['spaceId'],
            'expected_service_id': svc['id'],
            'expected_service_revision': svc['revision'],
        })
        res1 = sink.wait_for('vs1')
        assert res1['ok'] is True
        assert len(server.requests) == 1
        assert server.requests[0]['body']['input'] == ['上海铁路融资']
        query_id = res1['result']['queryId']
        first_doc_id = res1['result']['rows'][0]['docId']

        # 3. Switch limit to 10 & expand passages -> 0 extra HTTP requests
        call('vs1-10', 'vector.search', {
            'generation': gen1,
            'request_id': 'req-vs1-10',
            'query': '上海铁路融资',
            'filters': {},
            'scope': None,
            'limit': 10,
            'reuse_query_id': query_id,
        })
        res10 = sink.wait_for('vs1-10')
        assert res10['ok'] is True and res10['result']['reusedCache'] is True
        call('vp1', 'vector.passages', {'generation': gen1, 'query_id': query_id, 'doc_id': first_doc_id, 'offset': 0, 'limit': 5})
        vp = sink.wait_for('vp1')
        assert vp['ok'] is True and len(vp['result']['passages']) >= 1
        assert len(server.requests) == 1

        # 4. Slow HTTP search MUST NOT block reader.page or library.open!
        release = threading.Event()
        server.delay_event = release
        server.entered.clear()
        call('vs-slow', 'vector.search', {
            'generation': gen1,
            'request_id': 'req-slow',
            'query': '慢查询测试',
            'filters': {},
            'scope': None,
            'limit': 20,
            'expected_space_id': st['result']['spaceId'],
            'expected_service_id': svc['id'],
            'expected_service_revision': svc['revision'],
        })
        assert server.entered.wait(timeout=3.0)

        # While slow HTTP is blocked, reader.page finishes immediately
        t0 = time.monotonic()
        call('rp1', 'reader.page', {'generation': gen1, 'doc_id': first_doc_id, 'page': 1, 'request_id': 'r-page-1'})
        rp = sink.wait_for('rp1', timeout=3.0)
        assert rp['ok'] is True
        assert time.monotonic() - t0 < 2.5

        # Switch library while slow HTTP is still hung -> must NOT block or fail!
        call('open2', 'library.open', {'path': str(lib2)})
        open2 = sink.wait_for('open2', timeout=3.0)
        assert open2['ok'] is True
        release.set()
        slow_res = sink.wait_for('vs-slow', timeout=5.0)
        assert slow_res['ok'] is False
        assert slow_res['error']['code'] == 'cancelled'

        # 5. Auth 401 returns structured auth_error with single POST (no retries!)
        gen2 = open2['result']['generation']
        call('st2', 'vector.status', {'generation': gen2})
        st2 = sink.wait_for('st2')
        assert st2['ok'] is True
        server.delay_event = None
        server.status_code = 401
        before_count = len(server.requests)
        call('vs-401', 'vector.search', {
            'generation': gen2,
            'request_id': 'req-401',
            'query': '北平档案',
            'filters': {},
            'scope': None,
            'limit': 20,
            'expected_space_id': st2['result']['spaceId'],
            'expected_service_id': svc['id'],
            'expected_service_revision': svc['revision'],
        })
        res401 = sink.wait_for('vs-401')
        assert res401['ok'] is False
        assert res401['error']['code'] == 'auth_error'
        assert len(server.requests) == before_count + 1
    finally:
        proto.close()
        server.close()


def test_sidecar_qa_regressions_service_binding_cache_reuse_and_atomic_snapshot(tmp_path, monkeypatch):
    """Regressions for GUI-VECTOR-001 (backend binding), CORE-VECTOR-001, and CORE-VECTOR-002."""
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost,::1')
    monkeypatch.setenv('SK_VECTOR_TEST_KEY', 'synthetic-loopback-only')
    server = MockEmbeddingServer()
    sink = SinkStream()
    proto = SidecarProtocol(demo=False, stream=sink)
    try:
        svc = save_service({
            'id': 'emb-qa',
            'name': 'QA Mock Emb',
            'type': 'embedding',
            'provider': 'custom',
            'protocol': 'openai-compatible',
            'model': 'mock-emb',
            'base_url': server.url,
            'key_env': 'SK_VECTOR_TEST_KEY',
            'enabled': True,
            'capabilities': {'max_input_tokens': 512},
        })
        svc['capabilities'] = service_capabilities(svc)
        business = {'dimension': 8, 'max_input_tokens': 512, 'text_chunking': {'mode': 'custom', 'size': 30, 'overlap': 5}}

        lib = tmp_path / 'lib-qa'
        _create_library(lib, svc, business, [
            ('民国铁路甲', ['民国铁路融资建设第一卷。' * 3]),
            ('民国铁路乙', ['民国铁路融资建设第二卷。' * 3]),
        ])
        server.requests.clear()

        def call(req_id, method, params=None):
            proto.submit({'v': PROTOCOL_VERSION, 'id': req_id, 'method': method, 'params': params or {}})

        call('open', 'library.open', {'path': str(lib)})
        gen = sink.wait_for('open')['result']['generation']
        call('st', 'vector.status', {'generation': gen})
        st = sink.wait_for('st')['result']
        assert st['state'] == 'ready'

        # 1. GUI-VECTOR-001: Missing expected_space_id / expected_service_id rejected locally (0 HTTP POSTs)
        call('vs-unbound', 'vector.search', {
            'generation': gen,
            'request_id': 'req-unbound',
            'query': '铁路融资',
            'filters': {},
            'scope': None,
            'limit': 20,
        })
        unbound = sink.wait_for('vs-unbound')
        assert unbound['ok'] is False
        assert unbound['error']['code'] == 'service_mismatch'
        assert len(server.requests) == 0

        # 2. CORE-VECTOR-002: Mutate doc 1 pub_year 1935 -> 1945 WHILE waiting for model encoding
        release = threading.Event()
        server.delay_event = release
        server.entered.clear()
        call('vs-year', 'vector.search', {
            'generation': gen,
            'request_id': 'req-year',
            'query': '铁路融资',
            'filters': {'pubFrom': '1935', 'pubTo': '1935'},
            'scope': None,
            'limit': 20,
            'expected_space_id': st['spaceId'],
            'expected_service_id': svc['id'],
            'expected_service_revision': svc['revision'],
        })
        assert server.entered.wait(timeout=3.0)
        with connect(lib / LIB_DB_NAME) as conn, conn:
            doc1_id = conn.execute("SELECT id FROM documents WHERE title='民国铁路甲'").fetchone()[0]
            conn.execute("UPDATE documents SET pub_year='1945' WHERE id=?", (doc1_id,))
        release.set()
        year_res = sink.wait_for('vs-year', timeout=5.0)
        assert year_res['ok'] is True
        assert [r['document']['title'] for r in year_res['result']['rows']] == ['民国铁路乙']
        assert len(server.requests) == 1
        qid = year_res['result']['queryId']

        # 3. CORE-VECTOR-001: Failed library.open MUST NOT clear cache or cause a 2nd remote POST
        bad_dir = tmp_path / 'not-a-library'
        bad_dir.mkdir()
        call('open-bad', 'library.open', {'path': str(bad_dir)})
        bad_res = sink.wait_for('open-bad')
        assert bad_res['ok'] is False

        call('vs-limit-10', 'vector.search', {
            'generation': gen,
            'request_id': 'req-limit-10',
            'query': '铁路融资',
            'filters': {'pubFrom': '1935', 'pubTo': '1935'},
            'scope': None,
            'limit': 10,
            'reuse_query_id': qid,
        })
        res10 = sink.wait_for('vs-limit-10')
        assert res10['ok'] is True
        assert res10['result']['reusedCache'] is True
        assert res10['result']['stale'] is False
        assert len(server.requests) == 1

        # 4. CORE-VECTOR-002 (stale persistence on limit switch): Mutate DB after search -> stale=True on reuse
        with connect(lib / LIB_DB_NAME) as conn, conn:
            conn.execute("UPDATE documents SET author='新编者' WHERE title='民国铁路乙'")
        call('vs-limit-50', 'vector.search', {
            'generation': gen,
            'request_id': 'req-limit-50',
            'query': '铁路融资',
            'filters': {'pubFrom': '1935', 'pubTo': '1935'},
            'scope': None,
            'limit': 50,
            'reuse_query_id': qid,
        })
        res50 = sink.wait_for('vs-limit-50')
        assert res50['ok'] is True
        assert res50['result']['reusedCache'] is True
        assert res50['result']['stale'] is True
        assert len(server.requests) == 1

        # 5. CORE-VECTOR-001 (cache miss never sends remote request): Save service clears cache -> session_expired, 0 POST
        call('svc-save', 'services.save', {
            'service': {
                'id': 'emb-qa',
                'name': 'QA Mock Emb Renamed',
                'type': 'embedding',
                'provider': 'custom',
                'protocol': 'openai-compatible',
                'model': 'mock-emb',
                'base_url': server.url,
                'enabled': True,
                'capabilities': {'max_input_tokens': 512},
            },
        })
        assert sink.wait_for('svc-save')['ok'] is True

        call('vs-expired', 'vector.search', {
            'generation': gen,
            'request_id': 'req-expired',
            'query': '铁路融资',
            'filters': {'pubFrom': '1935', 'pubTo': '1935'},
            'scope': None,
            'limit': 20,
            'reuse_query_id': qid,
        })
        expired = sink.wait_for('vs-expired')
        assert expired['ok'] is False
        assert expired['error']['code'] == 'session_expired'
        assert len(server.requests) == 1
    finally:
        proto.close()
        server.close()
