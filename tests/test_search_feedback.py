"""Alpha 6 user feedback: complete Chinese atoms and bounded original previews."""
import pytest
from gui.catalogue_service import query_catalogue
from src import repo
from src.db import init_library
from src.search import search, search_grouped, search_total, highlight
from src.textnorm import prepare_for_index


def query(keyword, **patch):
    return dict(keyword=keyword,keywordField='fulltext',keywordOp='contains',conditions=[],pubFrom='',pubTo='',
        isbn='',docType='',tag='',timeFrom='',timeTo='',confirmedOnly=False,unknownYearOnly=False) | patch


@pytest.fixture
def library(tmp_path):
    root=tmp_path/'synthetic-feedback'
    conn,_=init_library(root)
    for title,texts in [('合成复合词资料',['上海的计划经济发展','经济发展','工作计划','计划与经济分散出现',
        '計劃經濟研究','计划经济体制改革','财政','经济 catalogue']),('合成独立经济资料',['上海经济发展']),
        ('合成国家与城市记录',['中华人民共和国在北京','中华 北京经济','中华人民共和国在南京','北京与世界',
         '中華人民共和國在北京','中华人民共和国AND北京','BRAND北京','中华人民共和国GDP北京','中华人民共和国gdp北京'])]:
        doc=repo.create_document(conn,title)
        for page,text in enumerate(texts,1):
            norm,seg=prepare_for_index(text)
            conn.execute("INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,?,?,?,?,'done')",(doc,page,text,norm,seg))
    conn.commit()
    yield root,conn
    conn.close()


@pytest.mark.parametrize(('source','expected'),[
    ('计划经济',[1,5,6]),('计划经济 OR 财政',[1,5,6,7]),('计划经济 OR cat',[1,5,6]),
    ('计划经济 AND 上海',[1]),('(计划经济 OR 财政) AND 上海',[1]),('计划经济 NEAR/5 上海',[1]),
    ('计划 经济',[1,2,3,4,5,6,8]),
])
def test_complete_chinese_atom_has_shared_gui_cli_boolean_semantics(library,source,expected):
    root,conn=library
    result=query_catalogue(conn,query(source),scope=[1])
    assert result['hits']['1']['pages']==expected
    assert sorted(row['page_no'] for row in search(root,source,doc_ids=[1],limit=100))==expected
    assert search_total(root,source,doc_ids=[1])==len(expected)
    grouped,total=search_grouped(root,source,doc_ids=[1])
    assert total==1 and grouped[0]['hits']==len(expected)


def test_document_wide_exclusion_does_not_exclude_a_subword_only(library):
    _,conn=library
    result=query_catalogue(conn,query('计划经济',keywordOp='not'))
    assert result['ids']==[2,3] and result['totalHits']==0
    assert highlight('经济与工作计划。計劃經濟研究。','计划经济')=='经济与工作计划。【計劃經濟】研究。'


def test_long_previews_never_reconvert_the_whole_normalized_page(library,monkeypatch):
    _,conn=library
    text='长页合成原文。'*12000+'上海的计划经济发展'+'尾部合成。'*12000
    norm,seg=prepare_for_index(text)
    conn.execute('UPDATE pages SET ocr_text=?,ocr_text_norm=?,ocr_text_seg=? WHERE document_id=1 AND page_no=1',(text,norm,seg))
    conn.commit()
    from src import textnorm
    from gui import catalogue_query
    normalize=textnorm.normalize
    lengths=[]
    def bounded(value):
        lengths.append(len(value))
        assert len(value)<=512,'Preview must reuse stored normalized OCR rather than convert an entire long page'
        return normalize(value)
    monkeypatch.setattr(textnorm,'normalize',bounded)
    monkeypatch.setattr(catalogue_query,'normalize',bounded)
    for sort in ['id','hits','year']:
        result=query_catalogue(conn,query('上海'),sort=sort)
        assert '上海' in result['hits']['1']['snippet']
    previews=catalogue_query.page_previews(conn,1,[1],query('计划经济'))
    assert '计划经济' in previews['rows'][0]['snippet']
    assert lengths and max(lengths)<=512


@pytest.mark.parametrize(('source','expected'),[
    ('中华人民共和国AND北京',[1,5,6,8,9]),('中华人民共和国 AND 北京',[1,5,6,8,9]),
    ('中华人民共和国AND(北京OR上海)',[1,5,6,8,9]),('中华人民共和国OR北京',list(range(1,10))),
    ('中华人民共和国ANDOR北京',[]),('中华人民共和国GDP北京',[8,9]),
    ('"中华人民共和国AND北京"',[6]),('BRAND',[7]),('ORANGE',[]),
])
def test_adjacent_operators_and_mixed_atoms_do_not_broaden_recall(library,source,expected):
    root,conn=library
    result=query_catalogue(conn,query(source),scope=[3])
    assert result['hits'].get('3',{}).get('pages',[])==expected
    assert sorted(row['page_no'] for row in search(root,source,doc_ids=[3],limit=100))==expected
    assert search_total(root,source,doc_ids=[3])==len(expected)
    grouped,total=search_grouped(root,source,doc_ids=[3])
    assert total==bool(expected)
    assert not grouped or grouped[0]['hits']==len(expected)


def test_gui_condition_rows_and_inline_and_match_the_same_complete_words(library):
    _,conn=library
    inline=query_catalogue(conn,query('中华人民共和国AND北京'),scope=[3])
    rows=query_catalogue(conn,query('中华人民共和国',conditions=[dict(id='city',field='fulltext',op='contains',value='北京',junction='AND')]),scope=[3])
    assert rows['ids']==inline['ids']==[3]
    assert rows['hits']['3']['pages']==inline['hits']['3']['pages']==[1,5,6,8,9]
