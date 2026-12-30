"""Repeatable synthetic JSONL reader benchmark; never opens a personal library.

Run from the repository root with its Python environment. The report distinguishes
pipe round-trip latency from visible Electron/PDF rendering, which is not measured.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import queue
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))

from src.db import LIB_DB_NAME, connect, init_library


class PipeClient:
    def __init__(self, runtime: Path, *, discard_events=False):
        env = dict(os.environ, SK_RUNTIME_DIR=str(runtime), TMP=str(runtime), TEMP=str(runtime),
                   SK_ELECTRON_USER_DATA=str(runtime / 'electron'), PYTHONIOENCODING='utf-8')
        self.errors = (runtime / 'sidecar.stderr.log').open('w', encoding='utf-8')
        self.output = (runtime / 'sidecar.stdout.log').open('w', encoding='utf-8')
        self.process = subprocess.Popen([sys.executable, '-m', 'gui.electron_sidecar'], cwd=REPOSITORY,
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors,
            text=True, encoding='utf-8', bufsize=1)
        self.messages = queue.Queue()
        self.counter = 0
        self.events = 0
        self.max_frame_bytes = 0
        def receive():
            for line in self.process.stdout:
                try:
                    message = json.loads(line)
                    if discard_events:
                        self.max_frame_bytes = max(self.max_frame_bytes, len(line.encode('utf-8')))
                        # A long OCR run can send millions of progress events.
                        # Drain the real pipe without queuing or logging them all.
                        if message.get('event'):
                            self.events += 1
                            continue
                    self.output.write(line)
                    self.output.flush()
                    self.messages.put(message)
                except json.JSONDecodeError:
                    self.messages.put({'fatal': 'invalid sidecar JSON'})
        self.receiver = threading.Thread(target=receive, daemon=True)
        self.receiver.start()

    def rpc(self, method, params, *, timeout=15):
        self.counter += 1
        ident = f'benchmark-{self.counter}'
        request = {'v': 1, 'id': ident, 'method': method, 'params': params}
        self.process.stdin.write(json.dumps(request, ensure_ascii=False) + '\n')
        self.process.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                response = self.messages.get(timeout=max(.001, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError(f'{method} did not respond within {timeout}s; child status={self.process.poll()}; inspect retained sidecar logs') from None
            if response.get('fatal'):
                raise RuntimeError(response['fatal'])
            if response.get('id') != ident:
                continue
            if not response.get('ok'):
                raise RuntimeError(response.get('error'))
            return response['result']

    def close(self):
        try:
            self.rpc('host.shutdown', {})
        finally:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            self.receiver.join(timeout=2)
            self.process.stdout.close()
            self.output.close()
            self.errors.close()


def populate(root, previous, count, document_id):
    raw = 'unrelated synthetic page ' * 12
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        shift = 1 if document_id == 1 else 0
        conn.executemany('''INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status)
            VALUES(?,?,?,?,?,'done')''', ((document_id, i + shift, raw, raw, raw) for i in range(previous + 1, count + 1)))
        conn.execute("UPDATE documents SET page_count=?,ocr_status='done' WHERE id=?", (count + shift, document_id))
    return len(raw.encode('utf-8'))


def initialise(root):
    conn, _ = init_library(root)
    try:
        with conn:
            conn.execute("INSERT INTO documents(title,page_count,ocr_status) VALUES('target',1,'done')")
            conn.execute("INSERT INTO documents(title) VALUES('unrelated')")
            text = ('target synthetic text ' * 205)[:4096]
            conn.execute("INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(1,1,?,?,?,'done')", (text, text, text))
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=30)
    parser.add_argument('--output', type=Path, default=REPOSITORY / '.tmp/reader-benchmark/results.json')
    args = parser.parse_args()
    if not 5 <= args.samples <= 200:
        parser.error('samples must be 5–200')
    workspace = (REPOSITORY / '.tmp/reader-benchmark').resolve()
    if REPOSITORY.resolve() not in workspace.parents:
        raise RuntimeError('benchmark workspace must stay inside repository')
    workspace.mkdir(parents=True, exist_ok=True)
    report = {'method': 'synthetic Python sidecar JSONL pipe round trip; no Electron paint/PDF/model',
              'samples': args.samples, 'warmup': 5, 'targetBytes': 4096, 'measurements': []}
    with tempfile.TemporaryDirectory(prefix='synthetic-', dir=workspace) as temporary:
        task = Path(temporary)
        try:
            for placement in ('other-document', 'same-document'):
                root = task / placement
                initialise(root)
                previous = 0
                document_id = 1 if placement == 'same-document' else 2
                for count in (10_000, 100_000):
                    print(json.dumps({'phase': 'seed', 'placement': placement, 'noisePages': count}), flush=True)
                    noise_bytes = populate(root, previous, count, document_id)
                    previous = count
                    runtime = task / f'runtime-{placement}-{count}'
                    runtime.mkdir()
                    client = PipeClient(runtime)
                    try:
                        generation = client.rpc('library.open', {'path': str(root)})['generation']
                        params = {'generation': generation, 'doc_id': 1, 'page': 1, 'query': {}}
                        start = time.perf_counter()
                        assert client.rpc('reader.page', params)['totalChars'] == 4096
                        first_read = (time.perf_counter() - start) * 1000
                        for _ in range(report['warmup'] - 1):
                            assert client.rpc('reader.page', params)['totalChars'] == 4096
                        samples = []
                        for _ in range(args.samples):
                            start = time.perf_counter()
                            result = client.rpc('reader.page', params)
                            samples.append((time.perf_counter() - start) * 1000)
                            assert result['page'] == 1 and result['doc']['id'] == 1 and result['totalChars'] == 4096
                        ordered = sorted(samples)
                        row = {'placement': placement, 'noisePages': count, 'noisePageBytes': noise_bytes,
                               'targetDocumentPages': count + 1 if document_id == 1 else 1,
                               'firstReadMs': round(first_read, 3), 'medianMs': round(statistics.median(samples), 3),
                               'p95Ms': round(ordered[min(len(ordered)-1, int(.95*len(ordered)))], 3),
                               'minMs': round(min(samples), 3), 'maxMs': round(max(samples), 3)}
                        report['measurements'].append(row)
                        print(json.dumps(row), flush=True)
                    finally:
                        client.close()
        except BaseException:
            failure = workspace / f'failed-{time.time_ns()}'
            shutil.copytree(task, failure)
            print(f'Failed synthetic benchmark artifacts retained: {failure}', file=sys.stderr, flush=True)
            raise
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(str(args.output.resolve()))


if __name__ == '__main__':
    main()
