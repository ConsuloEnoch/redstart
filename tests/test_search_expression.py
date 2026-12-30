"""Grouped search against isolated SQLite FTS, desktop service and CLI."""
from argparse import Namespace
import json
from pathlib import Path

import pytest

from gui.catalogue_service import segments
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import repo
from src.cli import cmd_search
from src.cli_ui import _mark_plain
from src.db import LIB_DB_NAME, connect, init_library
from src.filters import DocFilter, FieldCond
from src.search import highlight, search, search_grouped, search_total
from src.search_expression import QuerySyntaxError, compile_expression, expression_terms
from src.textnorm import build_match, prepare_for_index

CASES = json.loads((Path(__file__).parent / 'fixtures/search-expressions.json').read_text(encoding='utf-8'))


def query(keyword='', **patch):
    return dict(keyword=keyword, keywordField='fulltext', keywordOp='contains', conditions=[],
                pubFrom='', pubTo='', isbn='', docType='', tag='', timeFrom='', timeTo='',
                confirmedOnly=False, unknownYearOnly=False) | patch


@pytest.fixture
def library(tmp_path):
    root = tmp_path / 'search-library'
    conn, _ = init_library(root)
    for title, texts in [
        ('English sample', ['alpha beta', 'beta alpha', 'alpha quiet quiet beta', 'beta gamma',
                            'alpha gamma', 'gamma', 'alpha delta beta gamma', 'literal (alpha) OR NEAR']),
        ('繁體合成記錄', ['鐵路 上海', '教育 南京']),
        ('Empty metadata record', []),
    ]:
        doc_id = repo.create_document(conn, title)
        conn.execute('UPDATE documents SET author=?,pub_year=? WHERE id=?', ('Tester', '1930', doc_id))
        for page, text in enumerate(texts, 1):
            repo.ensure_page_placeholder(conn, doc_id, page, None)
            norm, seg = prepare_for_index(text)
            conn.execute("UPDATE pages SET ocr_text=?,ocr_text_norm=?,ocr_text_seg=?,ocr_status='done' WHERE document_id=? AND page_no=?",
                         (text, norm, seg, doc_id, page))
    conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,year_end_int,confidence,source) VALUES(1,1,1937,1945,'confirmed','manual')")
    conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence,source) VALUES(1,3,1940,'pending','manual')")
    conn.commit()
    conn.close()
    return root


@pytest.mark.parametrize('source', CASES['valid'])
def test_valid_syntax_is_executable_fts(library, source):
    search(library, source, limit=100)


@pytest.mark.parametrize('case', CASES['invalid'], ids=lambda case: case['query'])
def test_invalid_syntax_is_rejected_even_for_empty_scope(library, case):
    for operation in (search, search_grouped, search_total):
        with pytest.raises(QuerySyntaxError, match=case['error']):
            operation(library, case['query'], doc_ids=[])


@pytest.mark.parametrize(('source', 'pages'), [
    ('alpha OR beta AND gamma', [1, 2, 3, 4, 5, 7, 8]),
    ('(alpha OR beta) AND gamma', [4, 5, 7]),
    ('alpha AND (beta OR (gamma AND delta))', [1, 2, 3, 7]),
    ('(alpha beta) AND gamma', [4, 5, 7]),
    ('alpha(beta OR gamma)', list(range(1, 9))),
    ('"alpha beta"', [1]),
    ('"beta alpha"', [2]),
    ('"alpha beta" OR gamma', [1, 4, 5, 6, 7]),
    ('alpha NEAR/1 beta', [1, 2, 7]),
    ('(alpha OR gamma) NEAR/1 beta', [1, 2, 4, 7]),
    ('(alpha AND gamma) NEAR/2 beta', [7]),
    ('alpha NEAR/1 (beta OR gamma)', [1, 2, 5, 7]),
    ('(alpha NEAR/1 beta) NEAR/2 gamma', [7]),
    ('"OR"', [8]),
    ('"NEAR"', [8]),
])
def test_gui_and_cli_core_have_identical_page_hits(library, source, pages):
    rows = search(library, source, doc_ids=[1], limit=100)
    assert sorted(row['page_no'] for row in rows) == pages
    assert search_total(library, source, doc_ids=[1]) == len(pages)
    grouped, total = search_grouped(library, source, doc_ids=[1])
    assert total == bool(pages)
    if pages:
        assert grouped[0]['hits'] == len(pages)
    service = DesktopService(TaskManager())
    service.open(str(library))
    result = service.catalogue(service.generation, query(source), scope=[1])
    assert result['hits'].get('1', {}).get('pages', []) == pages
    assert result['totalHits'] == len(pages)
    assert all(row['body'] == '' and row['searchPages'] == [] for row in result['rows'])


def test_normalization_ranges_and_field_filters_stay_in_the_same_scope(library):
    source = '铁路 AND (上海 OR 南京)'
    fields = DocFilter(conds=(FieldCond('author', 'Tester', 'eq'),), pub_year_from=1930, pub_year_to=1930)
    assert [(row['doc_id'], row['page_no']) for row in search(library, source, fields=fields)] == [(2, 1)]
    assert search(library, source, doc_ids=[1], fields=fields) == []
    service = DesktopService(TaskManager())
    service.open(str(library))
    result = service.catalogue(service.generation, query(source, pubFrom='1930', pubTo='1930',
        conditions=[dict(id='author', field='author', op='eq', value='Tester')]), scope=[2])
    assert result['ids'] == [2] and result['hits']['2']['pages'] == [1]
    assert any(part['hit'] and '鐵路' in part['text'] for part in result['hits']['2']['segments'])


def test_page_dates_and_confirmed_only_filter_counts_and_snippets(library):
    source = '(alpha OR beta)'
    for confirmed, expected in [(False, [1, 3]), (True, [1])]:
        kw = dict(doc_ids=[1], year=(1940, 1940), confirmed_only=confirmed)
        assert sorted(row['page_no'] for row in search(library, source, **kw)) == expected
        assert search_total(library, source, **kw) == len(expected)
        grouped, _ = search_grouped(library, source, **kw)
        assert grouped[0]['hits'] == len(expected)
        assert grouped[0]['snippet'] in {'alpha beta', 'alpha quiet quiet beta'}
        service = DesktopService(TaskManager())
        service.open(str(library))
        result = service.catalogue(service.generation, query(source, timeFrom='1940', timeTo='1940', confirmedOnly=confirmed), scope=[1])
        assert result['hits']['1']['pages'] == expected


def test_confirmed_only_without_year_matches_gui_cli_and_page_vectors(library, capsys):
    from src.vectors import MockEmbedder, embed_missing, semantic_search
    source = '(alpha OR beta)'
    kw = dict(doc_ids=[1], confirmed_only=True)
    assert [row['page_no'] for row in search(library, source, **kw)] == [1]
    assert search_total(library, source, **kw) == 1
    grouped, total = search_grouped(library, source, **kw)
    assert total == 1 and grouped[0]['hits'] == 1 and grouped[0]['snippet'] == 'alpha beta'
    service = DesktopService(TaskManager())
    service.open(str(library))
    result = service.catalogue(service.generation, query(source, confirmedOnly=True), scope=[1])
    assert result['hits']['1']['pages'] == [1]
    args = cli_args(library, source)
    args.doc, args.confirmed_only = 1, True
    cmd_search(args)
    assert [row['page_no'] for row in json.loads(capsys.readouterr().out)['rows']] == [1]
    embedder = MockEmbedder()
    embed_missing(library, embedder)
    assert {(row['doc_id'], row['page_no']) for row in semantic_search(library, 'alpha', embedder=embedder, top_k=20, confirmed_only=True)} == {(1, 1)}


def test_plain_modes_and_phrase_order(library):
    assert sorted(row['page_no'] for row in search(library, 'alpha beta', doc_ids=[1], mode='all')) == [1, 2, 3, 7]
    assert sorted(row['page_no'] for row in search(library, 'alpha beta', doc_ids=[1], mode='near', near=1)) == [1, 2, 7]
    assert build_match('alpha beta gamma', mode='near', near=10).startswith('NEAR(')
    # Quoted words remain one ordered phrase even when they occur elsewhere.
    assert [row['page_no'] for row in search(library, '"alpha beta"', doc_ids=[1])] == [1]


@pytest.mark.parametrize(('op', 'value', 'ids'), [
    ('contains', 'sample', [1]), ('eq', 'English sample', [1]), ('eq', 'English', []),
    ('prefix', 'English', [1]), ('prefix', 'sample', []), ('not', 'sample', [2, 3]),
])
def test_main_and_condition_metadata_operations_are_identical(library, op, value, ids):
    service = DesktopService(TaskManager())
    service.open(str(library))
    main = service.catalogue(service.generation, query(value, keywordField='title', keywordOp=op))
    condition = service.catalogue(service.generation, query(conditions=[dict(id='field', field='title', op=op, value=value)]))
    assert main['ids'] == condition['ids'] == ids
    assert main['totalHits'] == condition['totalHits'] == 0


def test_highlighting_uses_shared_terms_and_not_syntax():
    source = '(铁路 OR bank) AND "上海"'
    text = 'AND OR NEAR，鐵路 BANK 上海'
    parts = segments(text, expression_terms(source))
    assert [part['text'] for part in parts if part['hit']] == ['鐵路', 'BANK', '上海']
    plain = _mark_plain(text, source)
    assert plain == 'AND OR NEAR，【鐵路】 【BANK】 【上海】'
    assert highlight(text, source) == plain


def test_expression_budgets_are_explicit():
    for source, error in [
        ('a' * 2049, '2048'),
        (' '.join(['a'] * 257), '256'),
        ('(' * 17 + 'a' + ')' * 17, '16'),
        ('(' + ' OR '.join(f'a{i}' for i in range(9)) + ') NEAR (' + ' OR '.join(f'b{i}' for i in range(8)) + ')', '64'),
        ('(' + ' OR '.join(f'a{i}' for i in range(64)) + ') NEAR ' + 'x' * 1100, '展开过长'),
    ]:
        with pytest.raises(QuerySyntaxError, match=error):
            compile_expression(source)


@pytest.mark.parametrize('source', [
    ' '.join(['alpha'] * 256),
    ' AND '.join(['alpha'] * 128),
    '(' * 16 + 'alpha' + ')' * 16,
    'alpha AND (beta OR ' * 16 + 'gamma' + ')' * 16,
])
def test_valid_budget_boundaries_do_not_overflow_the_fts_parser(library, source):
    search(library, source)


def test_cli_entrypoint_reports_invalid_expressions_without_traceback(library, capsys, monkeypatch):
    from src.cli import main
    monkeypatch.setattr('sys.argv', ['sk', 'search', str(library), '(alpha OR)', '--json'])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert 'error' in json.loads(capsys.readouterr().out)


def test_grouped_pagination_exposes_all_records_without_loading_table_bodies(library):
    conn = connect(library / LIB_DB_NAME)
    norm, seg = prepare_for_index('alpha gamma')
    for index in range(217):
        doc_id = repo.create_document(conn, f'Large synthetic record {index}')
        repo.ensure_page_placeholder(conn, doc_id, 1, None)
        conn.execute("UPDATE pages SET ocr_text=?,ocr_text_norm=?,ocr_text_seg=?,ocr_status='done' WHERE document_id=?",
                     ('alpha gamma', norm, seg, doc_id))
    conn.commit()
    conn.close()
    service = DesktopService(TaskManager())
    service.open(str(library))
    source = '(alpha OR beta) AND gamma'
    gui_ids, cli_ids = [], []
    for offset in (0, 100, 200):
        result = service.catalogue(service.generation, query(source), offset=offset, limit=100)
        rows, total = search_grouped(library, source, offset=offset, limit=100)
        assert result['total'] == total == 218
        assert result['totalHits'] == 220
        assert all(row['body'] == '' and row['searchPages'] == [] for row in result['rows'])
        gui_ids.extend(row['id'] for row in result['rows'])
        cli_ids.extend(row['doc_id'] for row in rows)
    assert gui_ids == cli_ids == [1, *range(4, 221)]


def cli_args(library, source, **patch):
    return Namespace(library=str(library), query=source, all=False, near=None, year=None,
                     confirmed_only=False, tag=None, type=None, doc=None, docs=None, full=False,
                     interactive=False, explain=False, limit=50, offset=0, json=True, **patch)


def test_cli_json_executes_groups_and_reports_validation_errors(library, capsys):
    args = cli_args(library, '(alpha OR beta) AND gamma')
    args.doc = 1
    cmd_search(args)
    payload = json.loads(capsys.readouterr().out)
    assert sorted(row['page_no'] for row in payload['rows']) == [4, 5, 7]
    args.query = '(alpha OR)'
    with pytest.raises(SystemExit) as error:
        cmd_search(args)
    assert error.value.code == 2
    assert 'error' in json.loads(capsys.readouterr().out)
    args.query, args.near = 'alpha beta', 0
    with pytest.raises(SystemExit):
        cmd_search(args)
    assert '1–100' in json.loads(capsys.readouterr().out)['error']
