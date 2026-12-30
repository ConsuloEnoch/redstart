from pathlib import Path

import numpy as np
import pytest

from src import chunk_index, repo
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.mock import MockEngine
from src.model_access.contracts import ModelError
from src.textnorm import prepare_for_index


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    root=tmp_path/'library'
    conn,_=init_library(root);conn.close()
    return root


class Raw:
    def __init__(self):self.calls=[];self.fail=None
    def raw(self,texts,query=False):
        self.calls.extend(texts)
        if self.fail and any(self.fail in text for text in texts):raise ModelError('synthetic chunk failure')
        return [[1, 10 if '关键词' in text else 0, 1] for text in texts]
    def close(self):pass
    def set_control(self,callback):self.control=callback


def engine(size=20,overlap=5,max_tokens=8192):
    service={'id':'synthetic','name':'显示名','provider':'custom','protocol':'openai-compatible',
             'model':'synthetic','base_url':'https://synthetic.invalid/v1',
             'capabilities':{'max_input_tokens':max_tokens,'max_batch_size':1}}
    raw=Raw()
    return chunk_index.ChunkEmbedder(service,{'dimension':3,'text_chunking':{'mode':'custom','size':size,'overlap':overlap}},raw=raw),raw


def add_text(root,text):
    (root/'consume'/'synthetic.txt').write_text(text,encoding='utf-8')
    ingest(root,MockEngine())
    with connect(root/LIB_DB_NAME) as conn:return conn.execute('SELECT id FROM files').fetchone()[0]


def test_cross_page_spans_are_exact_and_cover_all_source_characters(library):
    add_text(library,'  第一页十二个原始字符正文\f第二页也有十二个原始字符正文  ')
    embedder,raw=engine()
    result=chunk_index.embed_missing(library,embedder)
    assert result['embedded']>1
    with connect(library/LIB_DB_NAME) as conn:
        spans=conn.execute('''SELECT s.*,c.text,p.ocr_text FROM chunk_spans s JOIN text_chunks c ON c.id=s.chunk_id
            JOIN pages p ON p.id=s.page_id ORDER BY c.ordinal,s.ordinal''').fetchall()
        for span in spans:
            assert span['text'][span['chunk_start']:span['chunk_end']]==span['ocr_text'][span['page_start']:span['page_end']]
        assert conn.execute('SELECT MAX(n) FROM (SELECT COUNT(*) n FROM chunk_spans GROUP BY chunk_id)').fetchone()[0]==2
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==2
    assert len(raw.calls)==result['embedded']


def test_selected_pages_never_send_unselected_text_or_cross_gaps(library):
    fid=add_text(library,'允许第一页正文\f禁止外发的第二页\f允许第三页正文')
    embedder,raw=engine(size=800,overlap=100)
    chunk_index.embed_missing(library,embedder,page_selection={fid:[1,3]})
    assert len(raw.calls)==2 and all('禁止外发' not in text for text in raw.calls)
    with connect(library/LIB_DB_NAME) as conn:
        assert conn.execute('SELECT MAX(n) FROM (SELECT COUNT(*) n FROM chunk_spans GROUP BY chunk_id)').fetchone()[0]==1
        stats=chunk_index.coverage(conn,embedder.name)
        assert stats['vectorized_pages']==2 and stats['uncovered_pages']==1


def test_confirmed_only_without_year_requires_every_chunk_span_to_be_confirmed(library):
    add_text(library, '第一页确认正文' * 12 + '\f' + '第二页待确认正文' * 12 + '\f' + '第三页未标注正文' * 12)
    embedder, _ = engine(size=20, overlap=0)
    chunk_index.embed_missing(library, embedder)
    with connect(library / LIB_DB_NAME) as conn:
        doc_id = conn.execute('SELECT id FROM documents').fetchone()[0]
        conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence,source) VALUES(?,1,1937,'confirmed','manual')", (doc_id,))
        conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence,source) VALUES(?,2,1938,'pending','manual')", (doc_id,))
        conn.commit()
    all_hits = chunk_index.search(library, '正文', embedder, top_k=100)
    assert {page for hit in all_hits for page in hit['page_nos']} == {1, 2, 3}
    hits = chunk_index.search(library, '正文', embedder, top_k=100, confirmed_only=True)
    assert hits and all(hit['page_nos'] == [1] for hit in hits)


def test_failure_resumes_only_missing_chunks_and_publishes_complete_run(library):
    add_text(library,'第一段已成功文本\f失败关键词所在文本\f最后一段也应保存')
    embedder,raw=engine(size=12,overlap=0)
    raw.fail='失败'
    first=chunk_index.embed_missing(library,embedder)
    assert first['failed_chunks']>0 and first['embedded']>0
    with connect(library/LIB_DB_NAME) as conn:
        ready=conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==0
    raw.fail=None;raw.calls=[]
    second=chunk_index.embed_missing(library,embedder)
    assert second['embedded']==first['failed_chunks']==len(raw.calls)
    with connect(library/LIB_DB_NAME) as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]==ready+second['embedded']
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==3


@pytest.mark.parametrize('successes',[0,1])
@pytest.mark.parametrize('failure',['ConnectionError','SSLError',401])
def test_exhausted_network_budget_stops_later_batches_but_resumes_saved_chunks(library,successes,failure):
    from src.model_access.cloud_protocols import ProtocolHTTPError
    add_text(library,'first-source-segment-'*5+'\fignored-page\f'+'last-source-segment-'*5)
    embedder,raw=engine(size=10,overlap=0)
    original=raw.raw;attempts=[]
    def failing(texts,query=False):
        attempts.append(list(texts))
        if len(attempts)>successes:raise ProtocolHTTPError(failure if type(failure) is int else None,network=failure if isinstance(failure,str) else None,phase='embedding')
        return original(texts,query=query)
    raw.raw=failing
    first=chunk_index.embed_missing(library,embedder,page_selection='1,3')
    assert len(attempts)==successes+1 and first['embedded']==successes and first['failed_chunks']==1
    with connect(library/LIB_DB_NAME) as conn:
        assert conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]==successes
    raw.raw=original;raw.calls=[]
    second=chunk_index.embed_missing(library,embedder,page_selection='1,3')
    assert second['failed_chunks']==0 and len(raw.calls)==second['embedded']
    with connect(library/LIB_DB_NAME) as conn:
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==2


def test_changed_page_invalidates_shared_vector_without_sending_neighbor(library):
    fid=add_text(library,'第一页正文\f第二页正文')
    embedder,raw=engine(size=800,overlap=100)
    chunk_index.embed_missing(library,embedder)
    with connect(library/LIB_DB_NAME) as conn:
        pid=conn.execute('SELECT id FROM pages ORDER BY page_no').fetchone()[0]
        norm,seg=prepare_for_index('更改后的第一页正文')
        with conn:repo.fill_page(conn,pid,text='更改后的第一页正文',norm=norm,seg=seg,engine='manual',conf=None)
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==0
    raw.calls=[]
    chunk_index.embed_missing(library,embedder,page_selection={fid:[1]})
    assert all('第二页' not in text for text in raw.calls)
    with connect(library/LIB_DB_NAME) as conn:
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==1


def test_budget_reduction_makes_progress_and_preserves_unicode_offsets():
    pages=[{'id':1,'ocr_text':'繁體中文語句。'*25}]
    chunks=chunk_index.make_chunks(pages,size=800,overlap=100,max_tokens=64)
    assert len(chunks)>1
    assert all(len(__import__('src.textnorm',fromlist=['normalize']).normalize(c['text']).encode('utf-8'))+16<=64 for c in chunks)
    spans=[s for c in chunks for s in c['spans']]
    assert min(s['page_start'] for s in spans)==0 and max(s['page_end'] for s in spans)==len(pages[0]['ocr_text'])


def test_successful_reocr_invalidates_shared_chunks_even_when_text_is_identical(library):
    from src.ingest import reocr
    add_text(library,'第一页正文\f第二页正文')
    embedder,raw=engine(size=800,overlap=100)
    chunk_index.embed_missing(library,embedder)
    result=reocr(library,MockEngine(),doc_id=1)
    assert result['done_pages']==2
    with connect(library/LIB_DB_NAME) as conn:
        assert [row[0] for row in conn.execute('SELECT ocr_text FROM pages ORDER BY page_no')]==['第一页正文','第二页正文']
        assert conn.execute('SELECT state FROM text_chunks').fetchone()[0]=='stale'
        assert chunk_index.coverage(conn,embedder.name)['vectorized_pages']==0


def test_semantic_hit_returns_late_chunk_and_all_contributing_pages(library):
    add_text(library,'开头文字非常普通并没有目标内容\f后半段出现关键词并跨页引用')
    embedder,raw=engine(size=22,overlap=5)
    chunk_index.embed_missing(library,embedder)
    hits=chunk_index.search(library,'关键词',embedder,top_k=2)
    assert '关键词' in hits[0]['text']
    assert hits[0]['spans'] and hits[0]['chunk_id']
    assert hits[0]['ocr_text']==hits[0]['text']


@pytest.mark.parametrize('bad',['0','3','2-1','1--2','x','1,'])
def test_invalid_page_ranges_are_not_clipped(bad):
    with pytest.raises(ModelError):chunk_index.page_range(bad,2)


def test_display_and_credentials_do_not_change_space_but_recipe_does():
    embedder,_=engine()
    modified=embedder.service|{'name':'更名','key_ref':'different','timeout':3,'retries':2,'enabled':False}
    recipe=embedder.business['text_chunking']
    assert chunk_index.space_id(modified,3,recipe)==embedder.name
    assert chunk_index.space_id(modified,3,recipe|{'overlap':0})!=embedder.name
