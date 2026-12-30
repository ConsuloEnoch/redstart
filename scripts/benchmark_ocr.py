"""Exercise large OCR imports through a real JSONL sidecar and loopback Paddle protocol.

No existing library, user documents or service URLs are accepted. The mock
reads the PDF that actually arrived and uses a short printed page identifier
for deterministic responses. It measures scope and persistence, not OCR quality.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing, contextmanager
import email
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import uuid

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.benchmark_reader import PipeClient
from src.db import LIB_DB_NAME, init_library
from src.model_access import business, services
from src.ocr.pdf import PDF_IO_LOCK

try:
    import psutil
except ImportError:
    psutil = None


def emit(event, **values):
    print(json.dumps(dict(event=event, **values), ensure_ascii=False, sort_keys=True), flush=True)


def require(test, message):
    if not test:
        raise AssertionError(message)


def elapsed(start):
    return round(time.monotonic()-start, 3)


def token():
    return uuid.uuid4().hex


def mark(number, page):
    return f'X{number:05d}Y{page:05d}'


def local_text(number):
    return f'Archival survey of harbour traffic and river navigation volume {number:05d}.'


def transcription(label):
    return label + ' 合成航运档案。' + (
        '本埠商会登记过往货轮，沿江各站按日抄送船期、件数与货价。'
        '雨季水位变动，码头卸货延后。客船抵岸后，逐项核对旅客人数及行李。'
    ) * 2


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def generate(folder, docs, pages, *, all_scan=False, scan_kib=0):
    folder.mkdir()
    # Shared grayscale image within each file. Only the first leaf of a mixed
    # file is reliable searchable text. The other captions are deliberately short.
    pixels = bytes(75 if y % 12 < 2 and x % 13 > 2 else 248
                   for y in range(132) for x in range(240))
    tile = pymupdf.Pixmap(pymupdf.csGRAY, 240, 132, pixels, False)
    hashes = {}
    for number in range(1,docs+1):
        path=folder/f'volume-{number:05d}.pdf'
        rng=random.Random(number)
        with pymupdf.open() as pdf:
            xref=0
            for i in range(1,pages+1):
                page=pdf.new_page(width=340,height=210)
                if i==1 and not all_scan:
                    page.insert_text((14,42), local_text(number), fontsize=8)
                else:
                    if scan_kib:
                        # Separate incompressible raster per page, in contrast
                        # to the tiny shared image of the many-document test.
                        image=pymupdf.Pixmap(pymupdf.csGRAY,512,2*scan_kib,rng.randbytes(1024*scan_kib),False)
                        page.insert_image(pymupdf.Rect(20,52,312,202),pixmap=image)
                    elif not xref:
                        xref=page.insert_image(pymupdf.Rect(20,52,312,202),pixmap=tile)
                    else:
                        page.insert_image(pymupdf.Rect(20,52,312,202),xref=xref)
                    page.insert_text((14,38),mark(number,i),fontsize=10)
            pdf.save(str(path),deflate=True,no_new_id=True)
        hashes[number]=digest(path)
    return hashes


@contextmanager
def loopback(*, fail_once=False):
    """Count every POST. Never deduplicate or repair a client mistake here."""
    state={'jobs':{},'bytes':{},'labels':Counter(),'errors':[],'fault':None,'polls':0,'downloads':0}
    lock=threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def send(self, value):
            data=json.dumps(value,ensure_ascii=False).encode()+b'\n'
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):
                pass

        def do_POST(self):
            try:
                if self.path!='/api/v2/ocr/jobs':
                    raise ValueError('unexpected endpoint')
                header=('Content-Type: '+self.headers['Content-Type']+'\r\n\r\n').encode()
                message=email.message_from_bytes(header+self.rfile.read(int(self.headers['Content-Length'])))
                parts={part.get_param('name',header='Content-Disposition'):part.get_payload(decode=True)
                       for part in message.walk() if part.get_param('name',header='Content-Disposition')}
                with PDF_IO_LOCK,pymupdf.open(stream=parts['file'],filetype='pdf') as doc:
                    labels=[page.get_text().strip() for page in doc]
                if not labels or any(not re.fullmatch(r'X\d{5}Y\d{5}',value) for value in labels):
                    raise ValueError('unexpected text-layer page')
                with lock:
                    job=str(len(state['jobs'])+1)
                    if fail_once and state['fault'] is None and mark(1,21) in labels:
                        state['fault']=job
                    state['jobs'][job]=labels
                    state['bytes'][job]=len(parts['file'])
                    state['labels'].update(labels)
                self.send({'code':0,'data':{'jobId':job}})
            except Exception as exc:
                state['errors'].append(type(exc).__name__)
                self.send_error(400)

        def do_GET(self):
            job=self.path.rsplit('/',1)[-1]
            if job not in state['jobs']:
                self.send_error(404)
                return
            if self.path.startswith('/api/v2/ocr/jobs/'):
                state['polls']+=1
                result='failed' if job==state['fault'] else 'done'
                self.send({'code':0,'data':{'state':result,'resultUrl':{'jsonUrl':state['url']+'/result/'+job}}})
            elif self.path.startswith('/result/'):
                state['downloads']+=1
                items=[{'markdown':{'text':transcription(label)}} for label in state['jobs'][job]]
                self.send({'result':{'layoutParsingResults':items}})
            else:
                self.send_error(404)

    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    state['url']=f'http://127.0.0.1:{server.server_port}'
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


def selection(state):
    model=services.save_service(dict(id='bench-ocr',name='Synthetic loopback OCR',type='ocr',
        provider='paddleocr',protocol='paddleocr-api',model='PP-StructureV3',
        base_url=state['url'],key_env='SK_BENCHMARK_OCR_TOKEN'))
    config=business.default_ingestion_config()
    config['parser'].update(enabled=True,model_id=model['id'],
                            request_chunking={'mode':'custom','pages_per_chunk':20})
    config['embedding']['enabled']=False
    return {'ingestion':config,'service_revisions':{model['id']:model['revision']}}


def db(lib):
    conn=sqlite3.connect((lib/LIB_DB_NAME).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
    conn.execute('PRAGMA query_only=ON')
    return conn


class Run:
    def __init__(self,work,case,workers,state,docs,pages,*,scan_kib=0,request_pages=20):
        self.case=case
        self.runtime=work/'runtime'
        self.lib=work/'library'
        self.source=work/'sources'
        self.workers=workers
        self.state=state
        self.docs=docs
        self.pages=pages
        self.peak=0
        self.max_frame=0
        self.events=0
        self.max_task_ms=0
        self.max_batch_ms=0
        self.host=None
        self.session=None
        self.options=selection(state)
        self.scan_kib=scan_kib
        self.request_pages=request_pages
        self.options['ingestion']['parser']['request_chunking']['pages_per_chunk']=request_pages
        self.estimated_fragments=None
        init_library(self.lib)[0].close()

    def log(self,event,**values):
        emit(event,case=self.case,**values)

    def open(self):
        self.host=PipeClient(self.runtime,discard_events=True)
        self.monitor=psutil.Process(self.host.process.pid) if psutil else None
        self.session=self.host.rpc('library.open',{'path':str(self.lib)},timeout=20)['generation']
        self.host.rpc('task.set-concurrency',{'mode':'manual','limit':self.workers})

    def sample(self):
        if self.monitor:
            # Windows venv launchers may delegate work to the base interpreter.
            for proc in [self.monitor,*self.monitor.children(recursive=True)]:
                try:
                    memory=proc.memory_info()
                except psutil.NoSuchProcess:
                    continue
                self.peak=max(self.peak,getattr(memory,'peak_wset',memory.rss))

    def close(self):
        if self.host:
            self.sample()
            self.host.close()
            self.events+=self.host.events
            self.max_frame=max(self.max_frame,self.host.max_frame_bytes)
            require(self.host.process.returncode==0,'sidecar exit')
            self.host=None

    def call(self,method,**params):
        t=time.perf_counter()
        result=self.host.rpc(method,{'generation':self.session,**params},timeout=20)
        duration=round((time.perf_counter()-t)*1000,1)
        if method=='task.documents':
            self.max_task_ms=max(self.max_task_ms,duration)
        if method=='task.batches':
            self.max_batch_ms=max(self.max_batch_ms,duration)
        self.sample()
        return result

    def wait(self,state,step):
        start=time.monotonic()
        report=start
        while state['state'] not in ('done','partial','failed','cancelled'):
            if time.monotonic()-report>=30:
                self.log('wait',step=step,seconds=elapsed(start),completed=state['completed'],total=state['total'])
                report=time.monotonic()
            time.sleep(.1)
            state=self.call('task.snapshot',task_id=state['task_id'])
        require(state['state']=='done',f"{step} status {state['state']}: {state.get('error')}")
        return state['result']

    def admit(self,action,**args):
        task=self.call('admission.start',action=action,**args)
        return self.wait(task,action)

    def import_all(self,remote):
        start=time.monotonic()
        options=self.options if remote else {'ingestion':business.default_ingestion_config()}
        if not remote:
            options['ingestion']['parser']['enabled']=False
        task=self.call('import.preflight',folder_mode='by_file',measure_ocr=remote,
                       sources=[{'path':str(self.source),'kind':'directory','grant_id':token()}])
        plan=self.wait(task,'preflight')['plan']
        require(plan['total_units']==self.docs and not plan['excluded_total'],'preflight document count')
        selection=[]
        while True:
            selection.extend(row['id'] for row in plan['units'])
            if len(selection)>=self.docs:
                break
            plan=self.call('import.plan',plan_id=plan['id'],offset=len(selection))
            require(plan['units'],'empty source page')
        self.log('preflight',seconds=elapsed(start),documents=len(selection))
        args=dict(plan_id=plan['id'],ids=selection,engine='profile' if remote else 'store',
                  processing=options|{'remote_confirmed':True})
        revision=self.admit('review',**args)['review_revision']
        review=self.call('import.review-page',plan_id=plan['id'],revision=revision,offset=0)
        require(review['ready_count']==self.docs and not review['blocked_count'],'source review')
        if remote:
            planned=self.docs*(self.pages if self.case=='thick' else self.pages-1)
            require(review['usage']['planned']==planned,'OCR estimate')
            self.estimated_fragments=review['usage']['fragments']
        sid=token()
        before=time.monotonic()
        result=self.admit('submit',**args,revision=revision,submission_id=sid)
        require(result['receipt_id']==sid,'receipt identity')
        self.receipt(sid,self.docs)
        self.log('admission',seconds=elapsed(before),documents=self.docs,with_ocr=remote)
        return sid,start

    def receipt(self,sid,expected):
        first=self.call('import.submission-page',submission_id=sid)
        require(first['accepted_count']==expected and not first['rejected_count'],'unexpected rejections')
        require(first['skipped_count']==self.docs-expected,'skipped')
        require(first['window_count']==math.ceil(expected/128),'admission window count')
        seen=first['accepted_ids']+first['skipped_ids']
        for n in range(128,max(expected,self.docs-expected),128):
            page=self.call('import.submission-page',submission_id=sid,offset=n)
            require(page['receipt_offset']==n and page['submission_id']==sid,'receipt page')
            seen.extend(page['accepted_ids']+page['skipped_ids'])
        require(len(set(seen))==self.docs==len(seen),'partial/duplicated receipt')
        return first

    def wait_queue(self,sid,label):
        start=last_progress=last_log=time.monotonic()
        last_done=-1
        while True:
            current=self.call('task.snapshot')
            if not current['active_count']:
                break
            if last_done<0 or time.monotonic()-last_log>=45:
                docs=self.call('task.documents',submission_id=sid,limit=50)
                require(len(docs['rows'])<=50,'unpaged queue')
                batches=self.call('task.batches')['rows']
                row=next((b for b in batches if b['submission_id']==sid),None)
                if row:
                    require(not row['targets']['resume'],'service paused')
                    if row['done']!=last_done:
                        last_done=row['done']
                        last_progress=time.monotonic()
                    self.log('progress',phase=label,done=last_done,total=row['total'],waiting=row['pending'],
                             posts=len(self.state['jobs']),elapsed=elapsed(start),peak_mib=round(self.peak/2**20,1))
                last_log=time.monotonic()
            require(time.monotonic()-last_progress<300,'queue stalled for five minutes')
            time.sleep(.35 if self.docs>1 else .1)
        with closing(db(self.lib)) as conn:
            states=dict(conn.execute("""SELECT h.status,count(*) FROM job_history h
                WHERE h.submission_id=? AND NOT EXISTS(
                  SELECT 1 FROM job_history n WHERE n.lineage_id=h.lineage_id AND n.job_id>h.job_id)
                GROUP BY h.status""",(sid,)))
        return states

    def pending(self,ids):
        result=[]
        count=0
        epoch=None
        for i in range(0,len(ids),512):
            part=self.call('catalogue.pending-ocr',ids=ids[i:i+512])
            if epoch:
                require(epoch==part['epoch'],'changing pending query')
            epoch=part['epoch']
            result.extend(part['ids'])
            count+=part['pending_pages']
        return result,count

    def supplement(self):
        start=time.monotonic()
        require(not self.state['jobs'],'OCR unexpectedly ran during local import')
        with closing(db(self.lib)) as conn:
            ids=[row[0] for row in conn.execute('SELECT id FROM documents ORDER BY id')]
        selected,count=self.pending(ids)
        require(selected==ids and count==self.docs*(self.pages-1),'catalogue missing page scope')
        estimate=self.wait(self.call('catalogue.preview-ocr',ids=selected,processing=self.options),'preview')['ocr_preview']
        require(not self.state['jobs'] and estimate['planned']==count and
                estimate['eligible_documents']==self.docs,'supplement estimate')
        self.estimated_fragments=estimate['fragments']
        self.log('supplement_preview',seconds=elapsed(start),planned=estimate['planned'],documents=len(ids))
        before=time.monotonic()
        sid=token()
        opts=self.options|{'ocr_preview_id':estimate['token'],'remote_confirmed':True}
        result=self.admit('ocr',ids=ids,processing=opts,submission_id=sid)
        require(result['receipt_id']==sid,'supplement identity')
        self.receipt(sid,self.docs)
        self.log('supplement_admission',seconds=elapsed(before),documents=len(ids))
        states=self.wait_queue(sid,'supplement')
        require(states=={'done':self.docs},f'supplement outcome: {states}')
        self.log('supplement_complete',seconds=elapsed(start))
        self.test_idempotence(sid,ids,opts)

    def test_idempotence(self,sid,ids,opts):
        start=time.monotonic()
        old=len(self.state['jobs'])
        with closing(db(self.lib)) as conn:
            before=conn.execute('SELECT count(*) FROM job_history').fetchone()[0]
        replay=self.admit('ocr',ids=ids,processing=opts,submission_id=sid)
        require(replay['receipt_id']==sid,'replayed identity')
        repeat=token()
        self.admit('ocr',ids=ids,processing=self.options|{'remote_confirmed':True},submission_id=repeat)
        self.receipt(repeat,0)
        with closing(db(self.lib)) as conn:
            after=conn.execute('SELECT count(*) FROM job_history').fetchone()[0]
        require(old==len(self.state['jobs']) and before==after,'repeat created an inference or job')
        self.log('repeat',seconds=elapsed(start),skipped=len(ids),extra_posts=0,extra_jobs=0)

    def interrupt(self,sid):
        # Stop during processing, not before the original and its pages exist.
        deadline=time.monotonic()+120
        with closing(db(self.lib)) as conn:
            while time.monotonic()<deadline:
                current=self.call('task.snapshot')
                require(current['active_count'],'book finished before interruption')
                if conn.execute("SELECT count(*) FROM pages WHERE ocr_status='done'").fetchone()[0]>=20:
                    break
                time.sleep(.025)
        batch,=self.call('task.batches')['rows']
        result=self.call('task.batch',submission_id=sid,action='pause',
                         job_ids=batch['targets']['pause'],confirmed=False)
        require(result['applied']==1,'pause thick PDF')
        while time.monotonic()<deadline:
            item=self.call('task.documents',submission_id=sid)['rows'][0]
            if item['state']=='paused':
                break
            time.sleep(.1)
        require(item['state']=='paused','pause boundary')
        self.close()
        before=len(self.state['jobs'])
        with closing(db(self.lib)) as conn:
            done=conn.execute("SELECT count(*) FROM pages WHERE ocr_status='done'").fetchone()[0]
        require(0<done<self.pages, 'interruption needs a partially committed book')
        self.open()
        row,=self.call('task.batches')['rows']
        require(row['interrupted']==1 and row['submission_id']==sid,'restart interrupted manifest')
        require(not self.call('task.snapshot')['active_count'] and len(self.state['jobs'])==before,'silent replay')
        recovery=self.admit('recover',ids=row['targets']['recover'],submission_id=sid,confirmed=True)['batch']
        require(recovery['applied']==1,'recover original scope')
        self.log('restart',saved=done,created_before_restart=before,unauthorized_replays=0)

    def verify(self,hashes):
        start=time.monotonic()
        expected=self.pages*self.docs
        scan=self.case=='thick'
        first=1 if scan else 2
        seen=self.state['labels']
        require(not self.state['errors'],'loopback rejected a submitted PDF')
        sent=Counter(mark(n,i) for n in range(1,self.docs+1) for i in range(first,self.pages+1))
        retry=self.state['fault']
        if retry:
            sent.update(self.state['jobs'][retry])
        require(seen==sent,'unexpected, missing or repeated upload pages')
        sizes=self.state['bytes']
        actual=len(self.state['jobs'])
        if self.scan_kib:
            require(actual==self.estimated_fragments,'uniform image sizes should match preview')
            for key,labels in self.state['jobs'].items():
                require(len(labels)<=self.request_pages and sizes[key]<=8*2**20,'fragment budget')
        else:
            require(actual==self.docs*math.ceil((self.pages-first+1)/self.request_pages)+int(bool(retry)),
                    'unexpected fragment count')
        with closing(db(self.lib)) as conn:
            for table in ('documents','files','document_versions'):
                require(conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]==self.docs,table)
            for table in ('pages','page_source_links','page_parse_results','pages_fts_docsize'):
                require(conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]==expected,table)
            require(conn.execute('PRAGMA quick_check').fetchone()[0]=='ok','SQLite quick_check')
            require(not conn.execute('PRAGMA foreign_key_check').fetchone(),'foreign keys')
            require(not conn.execute('SELECT 1 FROM pending_jobs LIMIT 1').fetchone(),'dangling pending job')
            require(not conn.execute("SELECT 1 FROM documents WHERE ocr_status!='done' OR page_count!=?",(self.pages,)).fetchone(),
                    'document completion counts')
            docs={}
            for did,title,digest,relative in conn.execute("""SELECT d.id,d.title,f.content_hash,f.file_path
                    FROM documents d JOIN files f ON f.document_id=d.id"""):
                number=int(title.rsplit('-',1)[-1])
                original=self.source/f'volume-{number:05d}.pdf'
                stored=self.lib/relative
                require(not stored.samefile(original),'source and stored original must be independent')
                for path in [original,stored]:
                    with path.open('rb') as stream:
                        require(hashlib.file_digest(stream,'sha256').hexdigest()==hashes[number]==digest,'modified original')
                docs[did]=number
            require(set(docs.values())==set(hashes),'document mapping')
            verified=0
            for did,page,text,engine,physical,parsed in conn.execute("""SELECT p.document_id,p.page_no,
                       p.ocr_text,p.ocr_engine,l.source_page_no,json_extract(r.result_json,'$.source.page_no')
                FROM adopted_pages p JOIN files f ON p.source_file_id=f.id AND f.document_id=p.document_id
                JOIN page_source_links l ON l.page_id=p.id AND l.file_id=f.id AND l.source_hash=f.content_hash
                JOIN page_parse_results r ON r.page_id=p.id
                WHERE p.ocr_status='done' AND l.confirmed=1 AND l.role='body'"""):
                number=docs[did]
                local=page==1 and not scan
                want=local_text(number) if local else transcription(mark(number,page))
                require(text==want and page==physical==parsed and (engine=='text-import:pdf')==local,
                        f'body or page correspondence mismatch, volume {number} page {page}')
                verified+=1
            require(verified==expected,'lost page associations')
            # Check live FTS lookups as well as the size of its document table.
            for number,page in {(1,first),(max(self.docs//2,1),self.pages),(self.docs,self.pages)}:
                hits=conn.execute("""SELECT p.document_id,p.page_no FROM pages_fts
                    JOIN adopted_pages p ON p.id=pages_fts.rowid WHERE pages_fts MATCH ?""",
                    (mark(number,page),)).fetchall()
                require([(docs[did],n) for did,n in hits]==[(number,page)],'FTS page identity')
            states=dict(conn.execute('SELECT state,count(*) FROM parse_requests GROUP BY state'))
            require(set(states)=={'done'},f'outstanding fragment state {states}')
            require(not list(conn.execute('SELECT 1 FROM page_vectors LIMIT 1')),'unexpected vectors')
            require(conn.execute("SELECT count(*) FROM ingest_log WHERE action='ocr-usage' AND json_extract(detail,'$.event')='submit'").fetchone()[0]
                    ==len(self.state['jobs']),'usage count does not match loopback')
            observed=[r[0] for r in conn.execute("""SELECT json_extract(detail,'$.file_bytes')
                FROM ingest_log WHERE action='ocr-usage' AND json_extract(detail,'$.event')='submit'""")]
            require(sorted(observed)==sorted(sizes.values()),'receipt bytes differ from uploaded files')
        require(self.pending(list(docs))==([],0),'catalogue poll still reports pending OCR')
        require(not list((self.runtime/'tmp').glob('parse-cloud-*')),'leaked temporary OCR files')
        self.log('integrity',seconds=elapsed(start),documents=self.docs,verified_pages=verified,
                 local_pages=0 if scan else self.docs,unique_sent=len(seen),
                 submitted_pages=sum(seen.values()),posts=len(self.state['jobs']),
                 estimated_fragments=self.estimated_fragments,peak_upload_bytes=max(sizes.values()),
                 total_upload_bytes=sum(sizes.values()),
                 extra_posts=int(bool(retry)),db_mib=round((self.lib/LIB_DB_NAME).stat().st_size/2**20,1))

    def run(self):
        start=time.monotonic()
        metadata=generate(self.source,self.docs,self.pages,all_scan=self.case=='thick',scan_kib=self.scan_kib)
        self.log('generated',seconds=elapsed(start),documents=self.docs,pages=self.docs*self.pages,
                 request_pages=self.request_pages,source_bytes=sum(p.stat().st_size for p in self.source.glob('*.pdf')))
        try:
            self.open()
            sid,t0=self.import_all(self.case!='deferred')
            if self.case=='thick':
                self.interrupt(sid)
            states=self.wait_queue(sid,'registration' if self.case=='deferred' else 'direct')
            if self.case=='failure':
                require(states.get('partial')==1,'failure did not isolate one document')
                batch,=self.call('task.batches')['rows']
                rows=self.call('task.failures',submission_id=sid,offset=0)
                require(rows['total']==len(self.state['jobs'][self.state['fault']]),'failure detail count')
                recovered=self.admit('retry_failed',ids=batch['targets']['retry_failed'],submission_id=sid,
                                     confirmed=True)['batch']
                require(recovered['applied']==1,'unexpected number of recovered documents')
                states=self.wait_queue(sid,'retry')
            require(states=={'done':self.docs},f'unexpected import outcomes {states}')
            self.log('import_complete',seconds=elapsed(t0))
            if self.case=='deferred':
                self.supplement()
            self.log('workflow_complete',seconds=elapsed(t0))
            self.verify(metadata)
        finally:
            self.close()
        require(self.max_frame<=4*1024*1024,'sidecar frame too large')
        self.log('passed',seconds=elapsed(start),peak_sidecar_mib=round(self.peak/2**20,1) if self.peak else None,
                 max_task_list_ms=self.max_task_ms,max_batch_list_ms=self.max_batch_ms,
                 max_frame_bytes=self.max_frame,events=self.events)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',choices=['direct','deferred','thick','failure','all'],default='all')
    parser.add_argument('--documents',type=int,default=20)
    parser.add_argument('--pages',type=int,default=10)
    parser.add_argument('--thick-pages',type=int,default=240)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--scan-kib',type=int,default=0,help='unique synthetic image KiB per scanned page')
    parser.add_argument('--request-pages',type=int,default=20,help='custom upper page count per request')
    args=parser.parse_args()
    if not 0<=args.scan_kib<=2048 or not 1<=args.request_pages<=1000:
        parser.error('invalid scan size or request page count')
    if (args.scan_kib or args.request_pages!=20) and args.case not in ('direct','deferred'):
        parser.error('select direct or deferred to vary the image size or page budget')
    if not (1<=args.documents<=50000 and 2<=args.pages<=5000 and
            120<=args.thick_pages<=50000 and 1<=args.workers<=4):
        parser.error('invalid synthetic corpus size or concurrency')
    parent=(ROOT/'.tmp').resolve()
    require(parent.parent==ROOT.resolve(),'work directory must be inside the checkout')
    parent.mkdir(exist_ok=True)
    for case in ('failure','thick','direct','deferred') if args.case=='all' else [args.case]:
        docs,pages={'thick':(1,args.thick_pages),'failure':(3,61)}.get(case,(args.documents,args.pages))
        require(shutil.disk_usage(parent).free>512*2**20+docs*pages*(32768+args.scan_kib*3072),
                'insufficient synthetic library space')
        with tempfile.TemporaryDirectory(prefix='ocr-stress-',dir=parent) as sandbox:
            work=Path(sandbox)
            runtime=work/'runtime'
            runtime.mkdir()
            os.environ.update(SK_RUNTIME_DIR=str(runtime),SK_TEMP_DIR=str(runtime),
                              TMP=str(runtime),TEMP=str(runtime),NO_PROXY='127.0.0.1,localhost',
                              no_proxy='127.0.0.1,localhost',SK_BENCHMARK_OCR_TOKEN='synthetic')
            with loopback(fail_once=case=='failure') as state:
                Run(work,case,args.workers,state,docs,pages,
                    scan_kib=args.scan_kib,request_pages=args.request_pages).run()
    emit('complete',verified=True)


if __name__=='__main__':
    main()
