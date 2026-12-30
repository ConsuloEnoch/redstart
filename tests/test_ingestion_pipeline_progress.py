"""Synthetic asynchronous progress, output-quality resume and vector accounting."""
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest

from gui.catalogue_service import metadata,query_catalogue
from src import chunk_index,repo
from src.db import LIB_DB_NAME,connect
from src.model_access import cloud_protocols as protocols
from src.model_access.contracts import ModelError,ParseResult
from src.model_access.parser_jobs import split_selected
from test_cloud_protocols import library,pdf,server,service,business
from test_chunk_index import add_text,engine
from test_parser_output_quality import EMPTY_INSTRUCTION


def test_native_wait_reports_real_stage_and_fragment_counts(library,tmp_path):
    events=[]
    with server() as state:
        state['pending']=True
        def event(source,phase,message):
            events.append((source,phase,message))
            if phase=='parser_poll':state['pending']=False
        parser=protocols.create_parser(service(state),business(),library,
            progress=SimpleNamespace(parser_event=event))
        source=pdf(tmp_path/'stages.pdf',3);parser.configure_file(source,[1,2,3])
        try:assert parser.ocr_file_page(source,3).text=='Physical 3'
        finally:parser.close()
    phases={event[1] for event in events}
    assert {'parser_prepare','parser_submit','parser_poll','parser_download','ocr'}<=phases
    assert any('0/2' in message and '云端排队' in message for _,_,message in events)
    assert any('2/2' in message and '对应的原页' in message for _,_,message in events)
    assert all(str(source.resolve())==original for original,_,_ in events)


def test_mineru_ready_result_has_no_fixed_wait_after_upload(library,tmp_path,monkeypatch):
    def no_wait(*args,**kwargs):raise AssertionError('completed upload must be queried before waiting')
    monkeypatch.setattr(protocols,'_wait',no_wait)
    with server() as state:
        parser=protocols.create_parser(service(state,'mineru'),business(),library)
        source=pdf(tmp_path/'ready.pdf',1);parser.configure_file(source,[1])
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        assert [method for method,path,_ in state['calls']]==['POST','PUT','GET','GET']


@pytest.mark.parametrize('bad_pages',[{2},{1,2,3}])
def test_rejected_pages_resume_without_reposting_successful_neighbors(library,tmp_path,monkeypatch,bad_pages):
    sent=[];bad=set(bad_pages)
    def synthetic(self,source,part,row):
        sent.append(list(part['source_pages']))
        return {str(page):ParseResult(EMPTY_INSTRUCTION if page in bad else f'source page {page}',
            metadata={'provider':'mineru'},source={'page_no':page}).to_dict() for page in part['source_pages']}
    monkeypatch.setattr(protocols.CloudParser,'_mineru',synthetic)
    model=service({'url':'http://127.0.0.1:9999'},'mineru')
    source=pdf(tmp_path/'quality.pdf',3)
    def run():
        parser=protocols.create_parser(model,business(pages=20),library);parser.configure_file(source,[1,2,3])
        try:
            for page in [1,2,3]:
                if page in bad:
                    with pytest.raises(ModelError,match='提示词'):parser.ocr_file_page(source,page)
                else:assert parser.ocr_file_page(source,page).text==f'source page {page}'
        finally:parser.close()
    run()
    # A second explicit attempt that is still rejected must not get stuck on
    # its predecessor's done transport; keep each raw response for inspection.
    run()
    bad.clear();run()
    assert sent==[[1,2,3],sorted(bad_pages),sorted(bad_pages)]
    with connect(library/LIB_DB_NAME) as conn:
        rows=conn.execute('SELECT result_json FROM parse_requests').fetchall()
        assert len(rows)==3
        assert sum(EMPTY_INSTRUCTION in row[0] for row in rows)==2


def test_nonempty_vector_denominator_excludes_done_blank_pages(library,monkeypatch):
    add_text(library,'正文第一页\f待改空白页\f正文第三页')
    with connect(library/LIB_DB_NAME) as conn:
        middle=conn.execute('SELECT id FROM pages WHERE page_no=2').fetchone()[0]
        repo.fill_page(conn,middle,text='',norm='',seg='',engine='synthetic',conf=None);conn.commit()
    embedder,_=engine(size=800,overlap=100)
    result=chunk_index.embed_missing(library,embedder)
    monkeypatch.setattr('src.catalogue_service._selected_space',lambda conn:embedder.name)
    with connect(library/LIB_DB_NAME) as conn:
        stats=chunk_index.coverage(conn,embedder.name)
        doc=metadata(conn)[1]
        assert stats['skipped_empty']==result['skipped_empty']==1
        assert (stats['done_pages'],stats['vectorized_pages'],stats['uncovered_pages'])==(2,2,0)
        assert (doc['pages'],doc['vectorDone'],doc['vectorEligible'],doc['vectorSkipped'])==(3,2,2,1)
        assert doc['vectorComplete']
        conn.execute("UPDATE pages SET ocr_status='pending' WHERE id=?",(middle,));conn.commit()
        assert not metadata(conn)[1]['vectorComplete']


def test_unready_source_is_partial_and_vector_errors_keep_cause(library):
    fid=add_text(library,'正文第一页\f待解析页\fFAIL正文第三页')
    with connect(library/LIB_DB_NAME) as conn:
        conn.execute("UPDATE pages SET ocr_status='pending' WHERE page_no=2")
    embedder,raw=engine(size=800,overlap=100);raw.fail='FAIL'
    result=chunk_index.embed_missing(library,embedder)
    assert result['unavailable_pages']==1 and result['failed_stages']==1
    assert result['embedding_errors']==[{'message':'synthetic chunk failure','chunks':1}]
    assert result['embedded']==1


def test_selected_pdf_fragment_preserves_shared_images_and_source_pages(tmp_path):
    source=tmp_path/'shared.pdf'
    with pymupdf.open() as document:
        pix=pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0,0,32,32), False);pix.clear_with(127)
        image=pix.tobytes('png');xref=0
        for number in range(8):
            page=document.new_page(width=200,height=100)
            page.insert_text((10,20),f'Physical {number+1}')
            xref=page.insert_image(pymupdf.Rect(20,30,52,62),stream=image if not xref else None,xref=xref)
        document.save(source)
    parts=split_selected(source,tmp_path/'parts',[2,3,4,7,8],max_pages=20)
    assert [part['source_pages'] for part in parts]==[[2,3,4],[7,8]]
    for part in parts:
        with pymupdf.open(part['path']) as fragment:
            assert [page.get_text().strip() for page in fragment]==[f'Physical {n}' for n in part['source_pages']]
            assert len({image[0] for page in fragment for image in page.get_images()})==1
