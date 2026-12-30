"""Synthetic multi-thread/process checks for short writes and source leases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing,contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from src import chunk_index,repo
from src.db import LIB_DB_NAME,connect,init_library
from src.ingest import ingest
from src.library_lock import LibraryBusyError,library_lock,source_scope_lock
from src.model_access.contracts import ProcessingCancelled
from src.model_access.parser_jobs import ParseRequestStore
from src.model_access import services
from src.ocr.mock import MockEngine
from src.textnorm import prepare_for_index
from test_cloud_protocols import server as native_server,pdf


@pytest.fixture
def library(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token')
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    root=tmp_path/'library';conn,_=init_library(root);conn.close();return root


def add(root,name,text):
    (root/'consume'/f'{name}.txt').write_text(text,encoding='utf-8');ingest(root,MockEngine())
    with closing(connect(root/LIB_DB_NAME)) as conn:
        return conn.execute('SELECT f.id FROM files f JOIN documents d ON d.id=f.document_id WHERE d.title=?',(name,)).fetchone()[0]


def embedder(raw):
    service={'provider':'custom','protocol':'openai-compatible','model':'synthetic','base_url':'https://synthetic.invalid/v1',
             'capabilities':{'max_input_tokens':8192,'max_batch':1}}
    return chunk_index.ChunkEmbedder(service,{'dimension':3,'text_chunking':{'mode':'custom','size':800,'overlap':100}},raw=raw)


class Raw:
    def __init__(self,entered=None,release=None,on_enter=None):self.calls=0;self.entered=entered;self.release=release;self.on_enter=on_enter
    def raw(self,texts,query=False):
        self.calls+=1
        if self.on_enter:self.on_enter()
        if self.entered:self.entered.set()
        if self.release:assert self.release.wait(5)
        return [[1.,0.,0.] for _ in texts]
    def set_control(self,callback):self.control=callback
    def close(self):pass


def test_library_gate_serializes_threads_and_same_thread_can_reenter(library):
    entered=threading.Event()
    def other():
        with library_lock(library,timeout=2):entered.set()
    with ThreadPoolExecutor(1) as pool:
        with library_lock(library):
            with library_lock(library):pass
            future=pool.submit(other)
            assert not entered.wait(.1)
        future.result(2)
    assert entered.is_set()


def test_library_wait_is_cancellable_and_zero_timeout_still_reports_busy(library):
    cancel=threading.Event();waiting=threading.Event()
    def other():
        waiting.set()
        with library_lock(library,timeout=5,control=lambda:not cancel.is_set()):pass
    with ThreadPoolExecutor(1) as pool:
        with library_lock(library):
            future=pool.submit(other);assert waiting.wait(1);cancel.set()
            with pytest.raises(ProcessingCancelled):future.result(1)
            with pytest.raises(LibraryBusyError):pool.submit(lambda:library_lock_probe(library)).result(1)


def library_lock_probe(root):
    with library_lock(root,timeout=0):pass


def test_source_locks_sort_reenter_and_release_partial_acquisitions_on_cancel(library):
    cancel=threading.Event();waiting=threading.Event()
    def other():
        waiting.set()
        with source_scope_lock(library,[2,1],control=lambda:not cancel.is_set()):pass
    with ThreadPoolExecutor(1) as pool:
        with source_scope_lock(library,[2]):
            with source_scope_lock(library,[2]):pass
            future=pool.submit(other);assert waiting.wait(1);time.sleep(.1);cancel.set()
            with pytest.raises(ProcessingCancelled):future.result(1)
            # File 1 was acquired before blocked file 2, then released on cancel.
            pool.submit(lambda:source_probe(library,1)).result(1)


def test_legacy_coarse_owner_does_not_wait_on_a_gui_source_owner(library):
    source_ready=threading.Event();coarse_ready=threading.Event()
    def gui():
        with source_scope_lock(library,[1]):
            source_ready.set();assert coarse_ready.wait(2)
            with library_lock(library,timeout=2):pass
    def cli():
        assert source_ready.wait(2)
        with library_lock(library,timeout=2):
            coarse_ready.set()
            with pytest.raises(LibraryBusyError):
                with source_scope_lock(library,[1]):pass
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(gui),pool.submit(cli)]
        for future in futures:future.result(3)


def source_probe(root,fid):
    with source_scope_lock(root,[fid],timeout=0):pass


def test_request_creation_claim_and_metadata_merges_are_atomic(library):
    store=ParseRequestStore(library);barrier=threading.Barrier(6)
    def ensure(_):
        barrier.wait(2)
        return store.ensure(source=library/'synthetic.pdf',source_hash='digest',service={'id':'service'},revision='revision',pages=[1],recipe='recipe')['id']
    with ThreadPoolExecutor(6) as pool:ids=list(pool.map(ensure,range(6)))
    assert len(set(ids))==1
    with ThreadPoolExecutor(6) as pool:claims=list(pool.map(lambda _:store.begin_submission(ids[0]),range(6)))
    assert sum(claims)==1
    with ThreadPoolExecutor(6) as pool:list(pool.map(lambda n:store.update(ids[0],remote={f'piece{n}':n}),range(6)))
    remote=json.loads(store.get(ids[0])['remote_json'])
    assert all(remote[f'piece{n}']==n for n in range(6))


def test_parser_store_refreshes_cli_ownership_on_read_before_worker_write(library):
    store=ParseRequestStore(library)  # Constructed before CLI ingest takes its coarse gate.
    with ThreadPoolExecutor(1) as pool:
        with library_lock(library):
            store.rows('digest','service','revision')
            future=pool.submit(lambda:store.ensure(source=library/'synthetic.pdf',source_hash='digest',service={'id':'service'},revision='revision',pages=[1],recipe='recipe'))
            assert future.result(2)['state']=='new'
    assert store.get(future.result()['id'])['state']=='new'


def test_different_sources_run_requests_together_without_holding_database_gate(library):
    one=add(library,'one','第一部合成文献');two=add(library,'two','第二部合成文献')
    release=threading.Event();both=threading.Event();guard=threading.Lock();active=0
    def entered():
        nonlocal active
        with guard:
            active+=1
            if active==2:both.set()
    a=embedder(Raw(release=release,on_enter=entered));b=embedder(Raw(release=release,on_enter=entered))
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(chunk_index.embed_missing,library,engine,file_ids=[fid]) for engine,fid in [(a,one),(b,two)]]
        try:
            assert both.wait(3)
            with library_lock(library,timeout=1):pass
        finally:release.set()
        assert [future.result(3)['embedded'] for future in futures]==[1,1]
    with closing(connect(library/LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]==2
        assert conn.execute("SELECT COUNT(*) FROM text_chunk_sets WHERE state='active'").fetchone()[0]==2


def test_same_source_reuses_successful_chunks_without_second_paid_request(library):
    fid=add(library,'same','同一个来源的合成正文');entered=threading.Event();release=threading.Event()
    raw_a=Raw(entered,release);raw_b=Raw()
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(chunk_index.embed_missing,library,embedder(raw_a),file_ids=[fid]);assert entered.wait(2)
        second=pool.submit(chunk_index.embed_missing,library,embedder(raw_b),file_ids=[fid])
        try:time.sleep(.15);assert not second.done() and raw_b.calls==0
        finally:release.set()
        assert first.result(3)['embedded']==1 and second.result(3)['embedded']==0
    assert raw_a.calls==1 and raw_b.calls==0


def test_chunk_resource_wait_only_wraps_contended_acquisition_not_requests(library):
    fid=add(library,'resource-wait','同来源的不同索引任务');entered=threading.Event();release=threading.Event()
    class Progress:
        def __init__(self):self.waits=0;self.active=False;self.waiting=threading.Event()
        @contextmanager
        def resource_wait(self):
            self.waits+=1;self.active=True;self.waiting.set()
            try:yield
            finally:self.active=False
    progress=Progress();raw_a=Raw(entered,release)
    def second_request():assert not progress.active
    raw_b=Raw(on_enter=second_request);a=embedder(raw_a)
    b=chunk_index.ChunkEmbedder(a.service,{'dimension':3,'text_chunking':{'mode':'custom','size':400,'overlap':50}},raw=raw_b)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(chunk_index.embed_missing,library,a,file_ids=[fid]);assert entered.wait(2)
        second=pool.submit(chunk_index.embed_missing,library,b,file_ids=[fid],progress=progress)
        try:assert progress.waiting.wait(2) and progress.active
        finally:release.set()
        assert first.result(3)['embedded']==1 and second.result(3)['embedded']==1
    assert progress.waits==1 and not progress.active and raw_b.calls==1
    fast=Progress()
    assert chunk_index.embed_missing(library,b,file_ids=[fid],progress=fast)['embedded']==0
    assert fast.waits==0


def test_cancelled_source_wait_does_not_cancel_the_request_owner(library):
    fid=add(library,'cancel-wait','合成正文');entered=threading.Event();release=threading.Event();cancel=threading.Event()
    raw=Raw(entered,release)
    with ThreadPoolExecutor(2) as pool:
        owner=pool.submit(chunk_index.embed_missing,library,embedder(raw),file_ids=[fid]);assert entered.wait(2)
        waiter=pool.submit(chunk_index.embed_missing,library,embedder(Raw()),file_ids=[fid],should_cancel=cancel.is_set)
        try:
            cancel.set();result=waiter.result(2)
            assert result['cancelled'] and not result['embedded']
        finally:release.set()
        assert owner.result(3)['embedded']==1


def test_changed_source_during_request_cannot_publish_stale_vectors(library):
    fid=add(library,'version','网络请求开始前的正文');entered=threading.Event();release=threading.Event()
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(chunk_index.embed_missing,library,embedder(Raw(entered,release)),file_ids=[fid])
        try:
            assert entered.wait(2)
            with library_lock(library),closing(connect(library/LIB_DB_NAME)) as conn,conn:
                pid=conn.execute('SELECT id FROM pages WHERE source_file_id=?',(fid,)).fetchone()[0]
                norm,seg=prepare_for_index('后来校正的正文')
                repo.fill_page(conn,pid,text='后来校正的正文',norm=norm,seg=seg,engine='manual',conf=None)
        finally:release.set()
        result=future.result(3)
    assert result['failed_chunks']==1 and result['embedded']==0
    with closing(connect(library/LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]==0
        assert conn.execute('SELECT state FROM text_chunk_sets').fetchone()[0]=='stale'
        assert conn.execute('SELECT ocr_text FROM pages').fetchone()[0]=='后来校正的正文'


def test_deleted_source_span_during_request_cannot_hide_a_missing_manifest_page(library):
    fid=add(library,'deleted','原始第一页\f原始第二页');entered=threading.Event();release=threading.Event()
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(chunk_index.embed_missing,library,embedder(Raw(entered,release)),file_ids=[fid])
        try:
            assert entered.wait(2)
            with library_lock(library),closing(connect(library/LIB_DB_NAME)) as conn,conn:
                conn.execute('DELETE FROM pages WHERE source_file_id=? AND page_no=1',(fid,))
        finally:release.set()
        result=future.result(3)
    assert result['failed_chunks']==1 and result['embedded']==0
    with closing(connect(library/LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunk_spans').fetchone()[0]==1
        assert conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]==0


def test_real_cli_native_parser_workers_can_write_under_legacy_coarse_lock(library):
    pdf(library/'consume'/'synthetic.pdf',2)
    with native_server() as state:
        services.save_service({'id':'parser','name':'Synthetic parser','type':'ocr','provider':'paddleocr',
            'protocol':'paddleocr-api','model':'PP-StructureV3','base_url':state['url'],'key_env':'NATIVE_TOKEN'})
        result=subprocess.run([sys.executable,'-X','utf8','-m','src.cli','ingest',str(library),
            '--parser-model-id','parser','--allow-remote'],cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ),capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['status']=='done'
    with closing(connect(library/LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pages WHERE ocr_status='done'").fetchone()[0]==2
