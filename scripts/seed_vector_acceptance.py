"""Generate an isolated SQLite library for screen and engine timing, never a user library."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import chunk_index, repo, vector_acceleration
from src.business_pipeline import bind_index
from src.db import init_library
from src.model_access.services import save_service, record_test_result, get_service, service_capabilities
from src.textnorm import prepare_for_index


def digest(data):
    return hashlib.sha256(data).hexdigest()


def generate(base: Path, docs: int, dimension: int, port: int):
    if docs < 1000 or docs % 1000 or not 1 <= dimension <= 8192 or not 1024 <= port <= 65535:
        raise ValueError('篇数必须是正的 1000 的倍数。请核对维度与本机端口。')
    base.mkdir(parents=True, exist_ok=False)
    os.environ['SK_RUNTIME_DIR'] = str(base / 'runtime')
    library = base / 'library'
    conn, _ = init_library(library)
    config = {'dimension': dimension, 'max_input_tokens': 512,
              'text_chunking': {'mode':'custom', 'size':120, 'overlap':20}}
    service = save_service({'id':'bench-screen-v7', 'name':'本机合成查询', 'type':'embedding',
                            'provider':'custom', 'protocol':'openai-compatible', 'model':'bench-screen-v7',
                            'base_url':f'http://127.0.0.1:{port}/v1', 'key_env':'SK_VECTOR_TEST_KEY',
                            'enabled':True, 'capabilities':{'max_input_tokens':512}})
    record_test_result(service['id'], {'success':True, 'actual_dim':dimension})
    service = get_service(service['id'])
    service['capabilities'] = service_capabilities(service)
    space = chunk_index.space_id(service, dimension, config['text_chunking'], 512)
    rng = np.random.default_rng(42)
    queries = rng.standard_normal((100, dimension), dtype=np.float32)
    queries /= np.linalg.norm(queries, axis=1, keepdims=True)
    templates = []
    for i in range(10):
        text = (f'第{i+1}版 刊登交通、水利、铁路筹款、开仓赈济和报馆告示。\n\n' * 50)[:1000].rstrip().ljust(1000, '文')
        templates.append((text, *prepare_for_index(text)))
    scopes = [
        dict(name=name, filters={'pubTo':str(year)} if year else {}, startDocId=1, endDocId=docs//div)
        for name, year, div in [('all',0,1), ('10%',1902,10), ('1%',1901,100), ('0.1%',1900,1000)]
    ]
    started = time.perf_counter()
    with closing(conn):
        conn.execute('PRAGMA cache_size=-65536')
        conn.execute('PRAGMA synchronous=NORMAL')
        with conn:
            bind_index(conn, {'services':{'embedding':service}, 'config':{'embedding':dict(config,enabled=True,model_id=service['id'])}})
        uid = conn.execute('SELECT library_uuid FROM library_identity').fetchone()[0]
        for i in range(1, docs+1):
            did = repo.create_document(conn, f'合成日报第{i}期')
            assert did == i
            year = 1900 if i <= docs//1000 else 1901 if i <= docs//100 else 1902 if i <= docs//10 else 1935
            repo.apply_meta(conn, did, {'pub_year':str(year),'doc_type':'报刊'}, 'manual')
            for div, tag in ((10,'范围10'),(100,'范围1'),(1000,'范围01')):
                if i <= docs // div:
                    repo.add_tag(conn, did, tag)
            pages = templates[i%10:] + templates[:i%10]
            header = f'合成第{i:06d}期。'
            first = header + pages[0][0][len(header):]
            pages[0] = (first, *prepare_for_index(first))
            if i % 7 == 0:
                last = pages[-1][0][:903].rstrip().ljust(903, '文')
                pages[-1] = (last, *prepare_for_index(last))
            data = '\f'.join(t[0] for t in pages).encode('utf-8')
            relative = f'storage/originals/paper-{i}.txt'
            (library / relative).write_bytes(data)
            fid = repo.add_file(conn, did, 'source', relative, '.txt', digest(data))
            sources = []
            for pno, (body, norm, seg) in enumerate(pages, 1):
                repo.ensure_page_placeholder(conn, did, pno, fid)
                pid, version = conn.execute('SELECT id,version_id FROM pages WHERE document_id=? AND page_no=?',
                                            (did,pno)).fetchone()
                repo.fill_page(conn, pid, text=body, norm=norm, seg=seg, engine='synthetic', conf=1.0)
                sources.append({'id':pid,'ocr_text':body})
            repo.update_document_status(conn, did)
            pieces = chunk_index.make_chunks(sources, size=120, overlap=20, max_tokens=512)
            assert len(pieces) == 100
            sid = f'set-{did}'
            conn.execute("""INSERT INTO text_chunk_sets(id,document_id,source_file_id,space_id,version_id,
                         scope_json,recipe_json,source_manifest_json,state) VALUES(?,?,?,?,?,'{}','{}','{}','active')""",
                         (sid,did,fid,space,version))
            vecs = rng.standard_normal((len(pieces), dimension), dtype=np.float32)
            # Include tied windows and a high-overlap pair among otherwise independent pages.
            vecs[11] = vecs[10]
            vecs[34] = vecs[33] + .02 * vecs[34]
            if i % 7 == 0:
                vecs[-1] = vecs[-2]
            vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
            keys = [f'{i:016x}{j:016x}' for j in range(len(pieces))]
            conn.executemany("INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash,state) VALUES (?,?,?,?,?,'active')",
                             ((keys[j],sid,j,c['text'], digest(c['text'].encode())) for j,c in enumerate(pieces)))
            conn.executemany("""INSERT INTO chunk_spans(chunk_id,ordinal,page_id,page_start,page_end,chunk_start,
                             chunk_end,page_text_hash) VALUES (?,?,?,?,?,?,?,?)""",
                             ((keys[j], k, span['page_id'],span['page_start'],span['page_end'],span['chunk_start'],
                               span['chunk_end'],span['page_text_hash']) for j,c in enumerate(pieces)
                              for k,span in enumerate(c['spans'])))
            conn.executemany('INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES(?,?,?,?)',
                             ((keys[j],space,dimension,vec.tobytes()) for j,vec in enumerate(vecs)))
            if i % 100 == 0:
                conn.commit()
                if i % 500 == 0:
                    print(f'{i} / {docs} documents ({time.perf_counter()-started:.1f}s)', flush=True)
    info = dict(synthetic=True, port=port, count=docs*100, dimension=dimension, docCount=docs,
                libraryUuid=uid, spaceId=space, scopes=scopes)
    (base / 'metadata.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf8')
    index = vector_acceleration.maintain_index(library, 'build', space_id=space)
    assert index['verified'] and index['units'] == info['count']
    info['queries'] = [{'text':f'q{i:03d}', 'vector':v.tolist()} for i,v in enumerate(queries)]
    (base / 'bench.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf8')
    print('Ready:', base, index['units'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path, help='New, disposable fixture directory (must not exist)')
    parser.add_argument('--docs', type=int, default=10000)
    parser.add_argument('--dimension', type=int, default=1024)
    parser.add_argument('--port', type=int, default=48178)
    args = parser.parse_args()
    generate(args.base.resolve(), args.docs, args.dimension, args.port)
