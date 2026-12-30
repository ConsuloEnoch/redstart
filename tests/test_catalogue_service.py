import sqlite3
import pytest
from src.db import init_library,connect
from src.textnorm import prepare_for_index
from src import repo
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager

def query(**patch):
    return {'keyword':'','keywordField':'fulltext','keywordOp':'contains','conditions':[],'pubFrom':'','pubTo':'','isbn':'','docType':'','tag':'','timeFrom':'','timeTo':'','confirmedOnly':False,'unknownYearOnly':False}|patch

@pytest.fixture
def library(tmp_path):
    root=tmp_path/'真实合成库';conn,_=init_library(root)
    for title,year,texts in [('申報資料','1930',['鐵路交通 鐵路','地方教育','交通人物活動']),('地方教育報告','1935',['铁路教育','经济记录']),('未识别文献',None,[None]),('空登记','民國二十年',[])]:
        id=repo.create_document(conn,title);conn.execute('UPDATE documents SET pub_year=?,author=?,publisher=?,pub_place=?,doc_type=? WHERE id=?',(year,'张三','真实测试出版社','南京','报告',id))
        for pno,text in enumerate(texts,1):
            repo.ensure_page_placeholder(conn,id,pno,None)
            if text is not None:
                norm,seg=prepare_for_index(text);conn.execute("UPDATE pages SET ocr_text=?,ocr_text_norm=?,ocr_text_seg=?,ocr_status='done' WHERE document_id=? AND page_no=?",(text,norm,seg,id,pno))
    conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,year_end_int,confidence,source) VALUES(1,1,1937,1945,'confirmed','manual')")
    conn.execute("INSERT INTO tags(name) VALUES('自定义标签')");conn.execute('INSERT INTO document_tags(document_id,tag_id) VALUES(1,1)');conn.commit();conn.close()
    service=DesktopService(TaskManager());service.open(str(root));return service

def search(service,patch=None,**kwargs):return service.catalogue(service.generation,query(**(patch or {})),**kwargs)

def test_real_metadata_pagination_and_global_timeline(library):
    result=search(library,limit=20,sort='year')
    assert result['total']==4 and result['ids']==[1,4,2,3]
    assert result['rows'][0]['publisher']=='真实测试出版社'
    assert result['rows'][-1]['ocrDone']==0
    assert result['rows'][1]['pages']==0
    assert sorted(item['year'] for item in result['publication'] if item['year'])==[1930,1931,1935]
    assert result['tags']==['自定义标签'] and result['types']==['报告']
    filtered=search(library,{'pubFrom':'1935','pubTo':'1935'})
    assert filtered['ids']==[2] and len(filtered['publication'])==4
    assert search(library,{'unknownYearOnly':True})['ids']==[3]

def test_fts_counts_are_real_not_fixed_and_highlight_is_simplified_traditional(library):
    result=search(library,{'keyword':'铁路'})
    assert result['ids']==[1,2] and result['totalHits']==2
    assert result['hits']['1']['pages']==[1]
    assert any(segment['hit'] and '鐵路' in segment['text'] for segment in result['hits']['1']['segments'])
    assert search(library,{'keyword':'交通'})['totalHits']==2
    assert search(library,{'keyword':'教育'})['totalHits']==2
    assert search(library,{'keyword':'不存在'})['total']==0

def test_expression_boolean_near_and_field_combinations(library):
    assert search(library,{'keyword':'铁路 AND 交通'})['ids']==[1]
    assert search(library,{'keyword':'铁路 OR 经济'})['totalHits']==3
    assert search(library,{'keyword':'铁路 NEAR/5 交通'})['ids']==[1]
    assert search(library,{'keyword':'铁路','conditions':[{'id':'a','field':'title','op':'contains','value':'空登记','junction':'OR'}]})['ids']==[1,2,4]
    assert search(library,{'keyword':'铁路','conditions':[{'id':'a','field':'title','op':'contains','value':'教育','junction':'NOT'}]})['ids']==[1]
    assert search(library,{'keyword':'申报','keywordField':'title'})['ids']==[1]
    with pytest.raises(ValueError):search(library,{'keyword':'铁路 AND'})
    with pytest.raises(ValueError):search(library,{'pubFrom':'三十'})

def test_scope_empty_intersection_and_page_date_are_strict(library):
    assert search(library,{'keyword':'铁路'},scope=[])['ids']==[]
    assert search(library,{'keyword':'铁路'},scope=[3])['totalHits']==0
    assert search(library,{'keyword':'铁路'},scope=[2])['ids']==[2]
    assert search(library,{'keyword':'铁路','timeFrom':'1940','timeTo':'1940','confirmedOnly':True})['ids']==[1]
    assert search(library,{'keyword':'铁路','timeFrom':'1900','timeTo':'1910'})['ids']==[]

def test_page_text_highlight_version_and_no_writes(library):
    before=library.root.joinpath('library.sqlite3').read_bytes()
    result=library.catalogue_page(library.generation,1,1,query(keyword='铁路'))
    assert any(segment['hit'] and '鐵路' in segment['text'] for segment in result['segments'])
    assert result['doc']['title']=='申報資料'
    with pytest.raises(ValueError,match='不存在'):library.catalogue_page(library.generation,999,1,query())
    with pytest.raises(ValueError,match='改变'):library.catalogue_page(library.generation,1,1,query(),version='0'*64)
    assert before==library.root.joinpath('library.sqlite3').read_bytes()

def test_invalid_vector_is_not_reported_complete(library):
    conn=connect(library.root/'library.sqlite3');page=conn.execute('SELECT id FROM pages WHERE document_id=2 AND page_no=1').fetchone()[0]
    conn.execute('INSERT INTO page_vectors(page_id,model,dim,vec) VALUES(?,?,?,?)',(page,'test',512,b'bad'));conn.commit();conn.close()
    assert search(library)['rows'][1]['vectorDone']==0

def test_large_page_is_chunked_without_silent_truncation(library):
    conn=connect(library.root/'library.sqlite3');text='甲'*59998+'铁路交通'+'乙'*60010
    conn.execute('UPDATE pages SET ocr_text=? WHERE document_id=1 AND page_no=1',(text,));conn.commit();conn.close()
    parts=[];offset=0;version=None
    while True:
        result=library.catalogue_page(library.generation,1,1,query(keyword='铁路交通'),offset=offset,version=version)
        parts.extend(segment['text'] for segment in result['segments']);offset=result['nextOffset'];version=result['textVersion']
        if offset>=result['totalChars']:break
    assert ''.join(parts)==text


def test_status_cache_tracks_database_writes_even_without_reader_revision(library,monkeypatch):
    from gui import catalogue_service
    monkeypatch.setattr(catalogue_service,'_selected_space',lambda conn:'test-cache')
    before=search(library,{'keyword':'铁路'})
    second=next(row for row in before['rows'] if row['id']==2)
    assert second['vectorDone']==0
    conn=connect(library.root/'library.sqlite3')
    revision=conn.execute('SELECT reader_revision FROM documents WHERE id=2').fetchone()[0]
    page=conn.execute('SELECT id FROM pages WHERE document_id=2 AND page_no=1').fetchone()[0]
    conn.execute('INSERT INTO page_vectors(page_id,model,dim,vec) VALUES(?,?,?,?)',(page,'test-cache',2,b'\0'*8))
    conn.commit()
    assert conn.execute('SELECT reader_revision FROM documents WHERE id=2').fetchone()[0]==revision
    conn.close()
    after=search(library,{'keyword':'铁路'})
    assert next(row for row in after['rows'] if row['id']==2)['vectorDone']==1


def test_status_cache_tracks_selected_space_and_does_not_expose_mutable_entries(library,monkeypatch):
    from gui import catalogue_service
    chosen=['first-space']
    monkeypatch.setattr(catalogue_service,'_selected_space',lambda conn:chosen[0])
    conn=connect(library.root/'library.sqlite3')
    page=conn.execute('SELECT id FROM pages WHERE document_id=1 AND page_no=1').fetchone()[0]
    conn.execute('INSERT INTO page_vectors(page_id,model,dim,vec) VALUES(?,?,?,?)',(page,'first-space',2,b'\0'*8))
    conn.commit();conn.close()
    first=search(library,{'keyword':'铁路'})
    assert first['rows'][0]['vectorDone']==1
    first['rows'][0]['title']='外部修改响应'
    first['rows'][0]['tags'].append('不能进入缓存')
    fresh=search(library,{'keyword':'铁路'})
    assert fresh['rows'][0]['title']=='申報資料'
    assert '不能进入缓存' not in fresh['rows'][0]['tags']
    chosen[0]='second-space'
    assert search(library,{'keyword':'铁路'})['rows'][0]['vectorDone']==0


def test_status_cache_does_not_label_an_old_snapshot_with_a_new_commit_epoch(library,monkeypatch):
    from gui import catalogue_service,reader_service
    monkeypatch.setattr(catalogue_service,'_selected_space',lambda conn:'race-space')
    assert search(library,{'keyword':'铁路'})['rows'][0]['vectorDone']==0
    original=reader_service._changes
    calls=0
    def change_during_snapshot(desktop,root):
        nonlocal calls
        calls+=1
        if calls==2:
            conn=connect(library.root/'library.sqlite3')
            page=conn.execute('SELECT id FROM pages WHERE document_id=1 AND page_no=1').fetchone()[0]
            conn.execute('INSERT INTO page_vectors(page_id,model,dim,vec) VALUES(?,?,?,?)',(page,'race-space',2,b'\0'*8))
            conn.commit();conn.close()
        return original(desktop,root)
    monkeypatch.setattr(reader_service,'_changes',change_during_snapshot)
    old_snapshot=search(library,{'keyword':'铁路'})
    assert old_snapshot['rows'][0]['vectorDone']==0
    monkeypatch.setattr(reader_service,'_changes',original)
    assert search(library,{'keyword':'铁路'})['rows'][0]['vectorDone']==1
