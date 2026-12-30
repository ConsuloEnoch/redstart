"""Search result semantics, bounded hydration and original-text previews."""
import json
import pytest

from src import repo
from src.db import init_library
from src.textnorm import prepare_for_index
from gui.catalogue_service import query_catalogue, metadata
from gui.catalogue_query import page_previews


def query(**patch):
    return dict(keyword='', keywordField='fulltext', keywordOp='contains', conditions=[], pubFrom='', pubTo='',
                isbn='', docType='', tag='', timeFrom='', timeTo='', confirmedOnly=False, unknownYearOnly=False) | patch


def add_page(conn, doc, number, text):
    norm, segmented = prepare_for_index(text)
    conn.execute("INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,?,?,?,?,'done')",
                 (doc, number, text, norm, segmented))


@pytest.fixture
def conn(tmp_path):
    connection, _ = init_library(tmp_path / 'synthetic-results')
    first = repo.create_document(connection, '上海資料')
    second = repo.create_document(connection, '南京资料')
    third = repo.create_document(connection, '空登记')
    add_page(connection, first, 1, '普通正文 ' * 500 + '南京')
    add_page(connection, first, 2, '南京')
    add_page(connection, second, 1, '上海 教育')
    connection.execute("INSERT INTO page_labels(document_id,scan_page_no,book_page_label,confidence,source) VALUES(1,2,'乙二','confirmed','manual')")
    connection.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence,source) VALUES(1,2,1937,'confirmed','manual')")
    connection.commit()
    yield connection
    connection.close()


def test_best_previews_are_relevant_while_page_navigation_stays_in_scan_order(conn):
    result = query_catalogue(conn, query(keyword='南京'))
    hit = result['hits']['1']
    assert hit['pages'] == [1, 2] and hit['count'] == 2
    assert hit['bestPage'] == 2
    assert [item['pageNo'] for item in hit['previews']] == [2]
    assert hit['previews'][0]['label'] == '乙二'
    assert hit['previews'][0]['segments'] == [{'text': '南京', 'hit': True}]
    assert result['rows'][0]['body'] == ''
    assert result['rows'][0]['searchPages'] == []


def test_metadata_or_branch_does_not_invent_hits_and_not_is_document_wide(conn):
    both = query_catalogue(conn, query(keyword='南京', conditions=[
        dict(id='meta', field='title', op='contains', value='空登记', junction='OR')]))
    assert both['ids'] == [1, 3]
    assert both['hits']['3']['previews'] == [] and both['hits']['3']['count'] == 0
    excluded = query_catalogue(conn, query(conditions=[dict(id='exclude', field='fulltext', op='not', value='南京')]))
    assert excluded['ids'] == [2, 3] and excluded['totalHits'] == 0
    double = query_catalogue(conn, query(conditions=[dict(id='double', field='fulltext', op='not', value='南京', junction='NOT')]))
    assert double['ids'] == [1] and double['totalHits'] == 0


def test_real_hits_can_come_from_a_positive_row_in_an_otherwise_unsatisfied_branch(conn):
    # Keep the existing union/intersection contract for metadata-only OR rows.
    value = query(keyword='南京', conditions=[
        dict(id='no', field='title', op='contains', value='不存在', junction='AND'),
        dict(id='yes', field='title', op='contains', value='上海資料', junction='OR'),
    ])
    result = query_catalogue(conn, value)
    assert result['ids'] == [1]
    assert result['hits']['1']['pages'] == [1, 2]


def test_preview_requests_are_bounded_and_read_current_original_text(conn):
    value = query(keyword='南京')
    result = page_previews(conn, 1, [2, 1, 99], value)
    assert [row['pageNo'] for row in result['rows']] == [2, 1, 99]
    assert result['rows'][0]['label'] == '乙二'
    assert result['rows'][1]['snippet'].endswith('南京')
    assert result['rows'][2]['missing']
    assert result['documentUuid'] and result['libraryUuid']
    for invalid in ([], [True], [0], [1] * 21):
        with pytest.raises(ValueError):page_previews(conn, 1, invalid, value)


def test_empty_scope_still_validates_and_does_not_hydrate_any_documents(conn):
    assert query_catalogue(conn, query(keyword='南京'), scope=[])['rows'] == []
    assert metadata(conn, doc_ids=[]) == {}
    with pytest.raises(ValueError):query_catalogue(conn, query(keyword='()'), scope=[])


def test_relevance_hits_and_time_filters_preserve_membership(conn):
    value = query(keyword='南京 OR 教育')
    assert query_catalogue(conn, value, sort='hits', descending=True)['ids'] == [1, 2]
    assert set(query_catalogue(conn, value, sort='relevance')['ids']) == {1, 2}
    filtered = query_catalogue(conn, value | {'confirmedOnly': True}, sort='relevance')
    assert filtered['ids'] == [1] and filtered['hits']['1']['pages'] == [2]


def test_rare_hit_cost_does_not_grow_with_unrelated_page_bodies(conn):
    def cost():
        steps = 0
        def tick():
            nonlocal steps
            steps += 1
            return 0
        conn.set_progress_handler(tick, 100)
        result = query_catalogue(conn, query(keyword='南京'))
        conn.set_progress_handler(None, 0)
        assert result['ids'] == [1] and result['totalHits'] == 2
        return steps
    before = cost()
    text = '完全无关的合成页面 ' * 100
    norm, seg = prepare_for_index(text)
    conn.executemany("INSERT INTO pages(document_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(2,?,?,?,?, 'done')",
                     ((page, text, norm, seg) for page in range(2, 10002)))
    conn.commit()
    assert cost() <= before + 100
