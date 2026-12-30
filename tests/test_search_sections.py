import threading
import sqlite3

import pytest

from gui.desktop_service import DesktopService, ReaderCancelled
from gui.tasks import TaskManager
from src import repo
from src.db import init_library, connect
from src.search_sections import Atom, analyze_page, atoms, count_page_occurrences, source_blocks, indexed_tokens
from src.textnorm import prepare_for_index, segment


def query(**patch):
    return dict(keyword='北京AND上海',keywordField='fulltext',keywordOp='contains',conditions=[],pubFrom='',pubTo='',
        isbn='',docType='',tag='',timeFrom='',timeTo='',confirmedOnly=False,unknownYearOnly=False,matchUnit='page')|patch


def test_adjacent_repeats_are_distinct_and_terms_are_not_boolean_combinations():
    text='# 城市\n\n北京北京\n\n## 第二节\n\n上海在另一段。\n\n北京与上海。\n'
    result=analyze_page(text,text,[Atom('北京'),Atom('上海')])
    assert result['count']==5 and result['terms']=={'北京':3,'上海':2}
    assert [row['count'] for row in result['rows']]==[2,1,2]
    assert result['rows'][-1]['path']==('城市','第二节')
    assert text[result['rows'][0]['range']['start']:result['rows'][0]['range']['end']]=='北京'


def test_source_blocks_ignore_code_headings_and_keep_unicode_codepoint_positions():
    text='标题\n===\n\n😀 北京\n\n```md\n# 代码不是章节\n北京\n```\n\n## 正文章\n\n上海\n'
    blocks=source_blocks(text)
    code=next(row for row in blocks if row['kind']=='code')
    assert code['path']==('标题',)
    result=analyze_page(text,text,[Atom('北京')])
    assert result['count']==2 and result['rows'][0]['range']['start']==text.index('北京')


def test_english_tokens_and_phrase_occurrences_keep_source_ranges():
    text='alpha, beta alpha beta catalogue cat'
    result=analyze_page(text,text,[Atom('alpha beta',True),Atom('cat')])
    assert result['terms']=={'alpha beta':2,'cat':1}
    assert result['count']==3
    selected=atoms([dict(field='fulltext',op='contains',junction='AND',value='北京OR北京')])
    assert selected==[Atom('北京')]


def test_source_only_definitions_count_and_excerpts_mark_exact_bounded_ranges():
    from gui.search_analysis import section_excerpt
    text='# 原文\r\n\r\n[史料]: https://example.invalid/北京\r\n\r\ncatalogue cat\r\n'
    result=analyze_page(text,text,[Atom('北京'),Atom('cat')])
    assert result['count']==2
    assert result['rows'][0]['kind']=='source' and result['rows'][0]['path']==('原文',)
    excerpt=section_excerpt(text,result['rows'][1])
    assert [item['text'] for item in excerpt['segments'] if item['hit']]==['cat']
    long_phrase='alpha '+(' '*1000)+'beta'
    row=analyze_page(long_phrase,long_phrase,[Atom('alpha beta',True)])['rows'][0]
    excerpt=section_excerpt(long_phrase,row)
    assert len(excerpt['snippet'])<=182 and excerpt['snippet'].endswith('…')


@pytest.mark.parametrize('text',['café cafe','École','İ I','ΟΣ ος οσ','ộ o','cafe\u0301','A_B','北京alpha上海'])
def test_occurrence_token_names_match_the_actual_index_tokenizer(text):
    with sqlite3.connect(':memory:') as conn:
        conn.execute('CREATE VIRTUAL TABLE t USING fts5(text)')
        conn.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t,'instance')")
        conn.execute('INSERT INTO t(rowid,text) VALUES(1,?)',(segment(text),))
        actual=[row[0] for row in conn.execute('SELECT term FROM v ORDER BY offset')]
    from src.textnorm import SUPPLEMENT
    primary = [row[0] for row in indexed_tokens(text)]
    # The extra mixed-script anchors may never contribute primary positions.
    tail = [SUPPLEMENT + '京', SUPPLEMENT + '上'] if text == '北京alpha上海' else []
    assert actual == primary + tail


def test_commonmark_quote_paragraphs_and_table_rows_stay_separate(service):
    conn=connect(service.root/'library.sqlite3')
    ident=repo.create_document(conn,'结构化合成文献')
    text='> 北京\n>\n> 上海\n\n标题一\n标题二\n---\n\n|地点|说明|\n|-|-|\n|北京|单独|\n|单独|上海|\n'
    norm,seg=prepare_for_index(text)
    conn.execute("INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,1,?,?,?,'done')",(ident,text,norm,seg));conn.commit();conn.close()
    ordinary=service.catalogue(service.generation,query(),scope=[ident])
    assert ordinary['ids']==[ident]
    q=query(matchUnit='paragraph')
    pending=service.catalogue(service.generation,q,scope=[ident]);complete(service,pending,q)
    exact=service.catalogue(service.generation,q,scope=[ident])
    assert exact['ids']==[]
    assert next(block for block in source_blocks(text) if block['kind']=='heading')['path']==('标题一 标题二',)


@pytest.fixture
def service(tmp_path):
    root=tmp_path/'synthetic-section-library'
    conn,_=init_library(root)
    for title,text in [('分散条件','# 城市\n\n北京北京\n\n## 第二节\n\n上海\n\n北京与上海\n'),
                       ('同段条件','# 城市\n\n北京上海北京上海北京上海\n'),('只在不同段','北京\n\n上海\n')]:
        doc=repo.create_document(conn,title)
        norm,seg=prepare_for_index(text)
        conn.execute("INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,1,?,?,?,'done')",(doc,text,norm,seg))
    conn.commit();conn.close()
    desktop=DesktopService(TaskManager())
    desktop.open(str(root))
    yield desktop
    from gui.reader_service import close_monitor
    close_monitor(desktop)


def complete(desktop,response,q):
    state=response.get('analysisPending',response.get('statistics'))
    for doc in state['documents']:
        desktop.reader_analysis(desktop.generation,dict(doc_id=doc['id'],document_uuid=doc['uuid'],document_revision=doc['revision'],epoch=state['epoch'],query=q))


def test_fast_page_results_then_global_count_sort_and_paragraph_filter(service):
    q=query()
    page=service.catalogue(service.generation,q)
    assert page['ids']==[1,2,3] and not page['statistics']['complete']
    complete(service,page,q)
    counted=service.catalogue(service.generation,q,sort='occurrences',descending=True)
    assert counted['ids']==[2,1,3]
    assert counted['statistics']['complete'] and counted['statistics']['totalOccurrences']==13
    paragraph=query(matchUnit='paragraph')
    pending=service.catalogue(service.generation,paragraph)
    assert pending['analysisPending']['documents']
    complete(service,pending,paragraph)
    result=service.catalogue(service.generation,paragraph)
    assert result['ids']==[1,2] and result['totalHits']==2
    assert result['statistics']['ready']['1']['count']==2
    assert result['statistics']['ready']['2']['count']==6
    assert '北京与上海' in result['hits']['1']['snippet']


def test_occurrence_limit_keeps_page_counts_and_allows_scoped_recount(service):
    conn = connect(service.root / 'library.sqlite3')
    try:
        ids = [repo.create_document(conn, f'合成统计文献 {i}') for i in range(4097)]
        text = '运河运河'
        norm, seg = prepare_for_index(text)
        conn.executemany(
            """INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status)
               VALUES(?,1,?,?,?,'done')""",
            [(ident, text, norm, seg) for ident in ids],
        )
        conn.commit()
    finally:
        conn.close()

    q = query(keyword='运河')
    at_limit = service.catalogue(service.generation, q, scope=ids[:-1])
    assert at_limit['total'] == at_limit['totalHits'] == 4096
    assert not at_limit['statistics']['limited']
    assert at_limit['statistics']['batchMode'] is True
    assert len(at_limit['statistics']['documents']) == 4096
    assert len(at_limit['statistics']['pendingIds']) == 4096
    assert at_limit['statistics']['totalOccurrences'] is None

    # Page-level batch counting now exceeds 4,096 documents (up to MAX_IDS=200,000)
    over_limit = service.catalogue(service.generation, q)
    assert over_limit['total'] == over_limit['totalHits'] == 4097
    assert over_limit['ids'] == ids
    state = over_limit['statistics']
    assert not state['limited'] and not state['complete'] and state['batchMode'] is True
    assert state['totalDocs'] == 4097 and len(state['pendingIds']) == 4097
    assert state['documents'] == []  # omitted above 4096 to keep response bounded

    # Paragraph mode still enforces the 4,096-doc cap because it parses Markdown blocks
    with pytest.raises(ValueError, match='4096'):
        service.catalogue(service.generation, q | {'matchUnit': 'paragraph'})

    # Page-level sort='occurrences' on 4,097 docs requests batch-summary, then sorts globally!
    pending = service.catalogue(service.generation, q, sort='occurrences', descending=True)
    assert 'analysisPending' in pending
    pstate = pending['analysisPending']
    assert pstate['batchMode'] is True and len(pstate['pendingIds']) == 4097
    for off in range(0, len(pstate['pendingIds']), 500):
        chunk = pstate['pendingIds'][off:off + 500]
        service.reader_analysis(
            service.generation,
            {'operation': 'batch-summary', 'doc_ids': chunk, 'epoch': pstate['epoch'], 'query': q},
        )
    counted_all = service.catalogue(service.generation, q, sort='occurrences', descending=True)
    assert counted_all['total'] == 4097
    assert counted_all['statistics']['complete'] is True
    assert counted_all['statistics']['totalOccurrences'] == 4097 * 2

    narrowed = service.catalogue(service.generation, q, scope=ids[:2])
    complete(service, narrowed, q)
    counted = service.catalogue(service.generation, q, scope=ids[:2], sort='occurrences')
    assert counted['total'] == counted['totalHits'] == 2
    assert counted['statistics']['complete'] and counted['statistics']['totalOccurrences'] == 4
    empty = service.catalogue(service.generation, query(keyword='不存在的词'))
    assert empty['total'] == empty['totalHits'] == 0


def test_count_page_occurrences_matches_analyze_page_and_pub_year_precedes_occ_sort(service):
    samples = [
        ('# 标题\n\n北京北京\n\n上海与北京。', [Atom('北京'), Atom('上海')]),
        ('alpha, beta alpha beta catalogue cat\n\n中华人民共和国GDP北京', [Atom('alpha beta', True), Atom('cat'), Atom('中华人民共和国GDP北京')]),
    ]
    for text, term_list in samples:
        norm, _ = prepare_for_index(text)
        full = analyze_page(text, norm, term_list)
        fast = count_page_occurrences(len(text), norm, term_list)
        assert fast == full['terms']
    with pytest.raises(ValueError, match='长度不同'):
        count_page_occurrences(10, 'abc', [Atom('a')])

    # pubFrom/pubTo narrows before triggering sort='occurrences' pending docs
    conn = connect(service.root / 'library.sqlite3')
    try:
        conn.execute("UPDATE documents SET pub_year='1948' WHERE id=1")
        conn.execute("UPDATE documents SET pub_year='1920' WHERE id IN (2,3)")
        conn.commit()
    finally:
        conn.close()
    q_1948 = query(keyword='北京', pubFrom='1948', pubTo='1948')
    pending = service.catalogue(service.generation, q_1948, sort='occurrences', descending=True)
    assert 'analysisPending' in pending
    assert pending['analysisPending']['pendingIds'] == [1]
    service.reader_analysis(
        service.generation,
        {'operation': 'batch-summary', 'doc_ids': [1], 'epoch': pending['analysisPending']['epoch'], 'query': q_1948},
    )
    res = service.catalogue(service.generation, q_1948, sort='occurrences', descending=True)
    assert res['ids'] == [1] and res['statistics']['complete'] is True and res['statistics']['totalOccurrences'] == 3


def test_explicit_paragraph_equality_and_prefix_use_blocks_not_complete_pages(service):
    q=query(keyword='北京北京',keywordOp='eq',matchUnit='paragraph')
    pending=service.catalogue(service.generation,q)
    complete(service,pending,q)
    result=service.catalogue(service.generation,q)
    assert result['ids']==[1] and result['statistics']['ready']['1']['count']==1
    assert service.catalogue(service.generation,q|{'matchUnit':'page'})['ids']==[]
    prefix=q|{'keyword':'北京与','keywordOp':'prefix'}
    pending=service.catalogue(service.generation,prefix);complete(service,pending,prefix)
    assert service.catalogue(service.generation,prefix)['ids']==[1]


def test_unit_occurrences_keep_adjacent_repeats_and_paginate_without_changing_pages(service):
    q=query();first=service.catalogue(service.generation,q)
    doc=first['statistics']['documents'][0]
    target=dict(doc_id=doc['id'],document_uuid=doc['uuid'],document_revision=doc['revision'],epoch=first['statistics']['epoch'],query=q)
    section=service.reader_analysis(service.generation,target|{'operation':'sections','limit':1})['rows'][0]
    one=service.reader_analysis(service.generation,target|{'operation':'occurrences','unit_id':section['id'],'limit':1})
    two=service.reader_analysis(service.generation,target|{'operation':'occurrences','unit_id':section['id'],'limit':1,'offset':1})
    assert one['total']==2 and one['rows'][0]['range']=={'start':6,'end':8}
    assert two['rows'][0]['range']=={'start':8,'end':10}
    assert one['pageNo']==two['pageNo']==1


def test_paragraph_highlights_only_include_qualified_blocks_and_lock_text_version(service):
    q=query(matchUnit='paragraph')
    result=service.catalogue(service.generation,q)
    complete(service,result,q)
    summary=service.reader_analysis(service.generation,dict(doc_id=1,query=q,pages=[1],operation='sections'))
    row=summary['rows'][0]
    target=dict(doc_id=1,query=q,pages=[1],operation='ranges',version=row['textVersion'],limit=1000)
    ranges=service.reader_analysis(service.generation,target)
    assert ranges['total']==2
    assert all(value['start']>=row['from'] for value in ranges['rows'])
    with pytest.raises(ValueError,match='版本'):service.reader_analysis(service.generation,target|{'version':'bad'})


def test_slow_statistics_does_not_hold_the_catalogue_guard(service,monkeypatch):
    from gui import search_analysis
    entered=threading.Event();release=threading.Event();errors=[]
    def waiting(desktop,conn,generation,epoch,params,check):
        entered.set();release.wait(3);check();return {'count':0}
    monkeypatch.setattr(search_analysis,'read_analysis',waiting)
    def run():
        try:service.reader_analysis(service.generation,dict(doc_id=1,query=query()))
        except Exception as error:errors.append(error)
    thread=threading.Thread(target=run);thread.start()
    assert entered.wait(1)
    try:
        result=service.catalogue(service.generation,query())
        assert result['ids']==[1,2,3] and thread.is_alive()
    finally:release.set();thread.join(2)
    assert not errors and not thread.is_alive()


def test_section_pages_are_bounded_versioned_and_stale_reads_fail(service):
    q=query()
    first=service.catalogue(service.generation,q)
    doc=first['statistics']['documents'][0]
    params=dict(doc_id=doc['id'],document_uuid=doc['uuid'],document_revision=doc['revision'],epoch=first['statistics']['epoch'],query=q,operation='sections',limit=1)
    result=service.reader_analysis(service.generation,params)
    assert result['total']==3 and len(result['rows'])==1 and result['rows'][0]['textVersion']
    assert result['rows'][0]['range']=={'start':6,'end':8}
    altered=service.reader_analysis(service.generation,params|{'offset':1})
    assert altered['rows'][0]['path']==['城市','第二节']
    conn=connect(service.root/'library.sqlite3')
    conn.execute("UPDATE pages SET ocr_text=ocr_text||' 改动' WHERE document_id=1");conn.commit();conn.close()
    with pytest.raises(ValueError,match='更新'):service.reader_analysis(service.generation,params)
    event=threading.Event();event.set()
    with pytest.raises(ReaderCancelled):service.reader_analysis(service.generation,params,cancel=event)


def test_continuous_sections_read_all_units_in_bounded_batches_and_hash_each_page_once(service,monkeypatch):
    from src import reader
    conn=connect(service.root/'library.sqlite3')
    ident=repo.create_document(conn,'合成连续段落')
    text='\n\n'.join(f'北京第{index}条。' for index in range(260))
    norm,seg=prepare_for_index(text)
    conn.execute("INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,1,?,?,?,'done')",(ident,text,norm,seg));conn.commit();conn.close()
    params=dict(doc_id=ident,query=query(keyword='北京'),pages=[1])
    summary=service.reader_analysis(service.generation,params)
    assert summary['count']==summary['paragraphs']==260
    original=reader.text_hash;hashed=[]
    def measured(value):
        if value==text:hashed.append(len(value))
        return original(value)
    monkeypatch.setattr(reader,'text_hash',measured)
    first=service.reader_analysis(service.generation,params|dict(operation='sections',limit=128))
    assert len(first['rows'])==128 and first['nextOffset']==128 and len(hashed)==1
    second=service.reader_analysis(service.generation,params|dict(operation='sections',limit=128,offset=128))
    last=service.reader_analysis(service.generation,params|dict(operation='sections',limit=128,offset=256))
    units=[*first['rows'],*second['rows'],*last['rows']]
    assert len(units)==len({unit['id'] for unit in units})==260 and last['nextOffset']==260
    assert {unit['pageNo'] for unit in units}=={1}
    with pytest.raises(ValueError,match='批读'):service.reader_analysis(service.generation,params|dict(operation='sections',limit=129))
