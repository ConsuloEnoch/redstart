"""Synthetic Paddle layout, OCR recovery and structured evidence in one library."""
from contextlib import closing
import json
import socket
import sys
import uuid

import pytest

from gui.business_actions import submit_process
from gui.reader_service import close_monitor
from src import cli, location_uri, reader, repo
from src.db import LIB_DB_NAME, connect
from src.model_access import cloud_protocols, services
from src.ocr_usage import batch_usage
from src.ocredit import edit_page_with_text
from src.search import search
from test_cloud_protocols import server, service
from test_document_imports import setup
from test_pdf_text_import import import_pdf, make_pdf, options
from test_vector_ingestion import invoke


FIRST = '𠮷字晨报，铁路公债今日发行。'
SECOND = '乙社晚讯，铁路货栈改在西门。'
NOTE = '〔二〕原件载于水运档案附录。'
IMPRINT = '根据合成周报原件刊印'
OMITTED = '仅供核查的旧版面脚注'


def _synthetic_page(physical):
    first = FIRST if physical == 1 else '一九六二2年冬，河道工款议定。'
    blocks = [
        ('header', '不收录的常设报头'),
        ('text', first), ('text', SECOND),
        ('footnote', first),  # Already in the original Markdown.
        ('footnote', NOTE), ('footnote', NOTE),
        ('footer', IMPRINT), ('footer', '普通页尾文字不入库'),
    ]
    return {'markdown': {'text': first + SECOND},
            'prunedResult': {'page_size': [500, 700], 'parsing_res_list': [
                dict(block_label=kind, block_content=text, block_bbox=[0, i * 50, 450, i * 50 + 40])
                for i, (kind, text) in enumerate(blocks)]}}


@pytest.fixture
def paper(tmp_path, monkeypatch):
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    monkeypatch.setenv('NATIVE_TOKEN', 'synthetic-only')
    connect_socket = socket.socket.connect

    def loopback(sock, address):
        assert address[0] == '127.0.0.1'
        return connect_socket(sock, address)

    monkeypatch.setattr(socket.socket, 'connect', loopback)
    app, tasks = setup(tmp_path, monkeypatch)
    source = make_pdf(tmp_path / 'paper.pdf', ['Leaf 1', 'Leaf 2'])
    original = source.read_bytes()
    parse = cloud_protocols.paddle_results

    def decode(body, mapping, sizes, engine):
        # Replace the simulated download only. Preserve physical page mapping,
        # production JSONL normalization, saving, indexing and recovery.
        records = [json.dumps({'result': {'layoutParsingResults': [_synthetic_page(p)]}},
                              ensure_ascii=False) for p in mapping]
        return parse('\n'.join(records).encode(), mapping, sizes, engine)

    monkeypatch.setattr(cloud_protocols, 'paddle_results', decode)
    try:
        with server() as remote:
            services.save_service(service(remote, 'qwen') | {'region': 'cn-beijing'})
            yield app, tasks, source, remote
    finally:
        close_monitor(app)
        assert source.read_bytes() == original


def _active(conn, page_no):
    return conn.execute("""SELECT c.id, c.text, s.page_start, s.page_end, s.page_text_hash, p.ocr_text
        FROM chunk_spans s JOIN text_chunks c ON c.id=s.chunk_id
        JOIN adopted_pages p ON p.id=s.page_id JOIN chunk_vectors v ON v.chunk_id=c.id
        WHERE p.page_no=? AND c.state='active' ORDER BY s.page_start""", (page_no,)).fetchall()


def _check_note_row(result, page, current_text):
    hit, = [r for r in result['rows'] if r['bestPassage']['pageNo'] == page
            and NOTE in r['bestPassage']['text']]
    passage = hit['bestPassage']
    assert passage['lexicalRank'] and passage['retrieval'] == 'hybrid'
    span, = passage['spans']
    loc = location_uri.parse_location_uri(span['locationUri'])
    interval, = loc['ranges']
    assert loc['pageNo'] == page and loc['textVersion'] == reader.text_hash(current_text)
    assert current_text[interval['start']:interval['end']].strip() == NOTE
    assert interval['start'] <= current_text.index(NOTE) < interval['end']


def test_paddle_enrichment_is_searchable_as_independent_source_aligned_evidence(paper, monkeypatch, capsys):
    app, tasks, source, remote = paper
    request = options(remote)
    request['ingestion']['embedding'].update(
        enabled=True, model_id='qwen', dimension=64,
        text_chunking={'mode': 'structured', 'size': 240, 'overlap': 30})
    result = import_pdf(app, tasks, source, request)
    assert result.state == 'done', result.error
    expected = '\n\n'.join([FIRST + SECOND, NOTE, IMPRINT])
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        page = repo.get_page(conn, 1, 1)
        assert page['ocr_text'] == expected
        parsed = repo.get_page_parse_result(conn, page['id'])['result']
        assert parsed['metadata']['original_length'] == len(FIRST + SECOND)
        assert parsed['metadata']['appended_note_blocks'] == [4, 6]
        blocks = _active(conn, 1)
        assert [r['text'].strip() for r in blocks] == [FIRST, SECOND, NOTE, IMPRINT]
        for block in blocks:
            assert block['text'] == expected[block['page_start']:block['page_end']]
            assert block['page_text_hash'] == reader.text_hash(expected)
        usage = batch_usage(conn)['rows'][0]
        assert usage['note_blocks'] == 4 and usage['review_pages'] == 1
        assert usage['first_review'] == {'doc_id': 1, 'page': 2}
        stamp = conn.execute('SELECT count(*) FROM jobs').fetchone()[0]
    calls = len(remote['calls'])
    assert {r['page_no'] for r in search(app.root, '水运档案')} == {1, 2}
    assert not search(app.root, '常设报头')
    report = invoke(monkeypatch, capsys, 'ocr-audit', app.root, '--doc', 1)
    assert (report['scanned'], report['pending'], report['flagged']) == (2, 0, 1)
    assert report['rows'][0]['page_no'] == 2 and report['rows'][0]['reasons'] == ['year']
    assert NOTE not in json.dumps(report, ensure_ascii=False)
    state = invoke(monkeypatch, capsys, 'vector', app.root, 'spaces')
    space, = state['spaces']
    assert not state['currentSpaceId'] and space['mode'] == 'structured' and space['available']
    invoke(monkeypatch, capsys, 'vector', app.root, 'select', '--space-id', space['spaceId'], '--confirm')
    assert len(remote['calls']) == calls
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT count(*) FROM jobs').fetchone()[0] == stamp
    hits = invoke(monkeypatch, capsys, 'vector', app.root, 'search', '--rank-by', 'passage',
                  '--retrieval', 'hybrid', '--query', '查水运史料出处', '--lexical-query', '水运档案',
                  '--allow-remote')
    _check_note_row(hits, 1, expected)
    assert len([row for row in hits['rows'] if row['bestPassage']['lexicalRank']]) == 2


def test_recovered_ocr_keeps_corrected_vector_and_only_embeds_new_page(paper, monkeypatch, capsys):
    app, tasks, source, remote = paper
    assert import_pdf(app, tasks, source, None, 'store').state == 'done'
    corrected = '人工校对稿，原注从略。'
    edit_page_with_text(app.root, 1, 1, corrected)
    command = ['embed', app.root, '--doc', 1, '--embedding-model-id', 'qwen',
               '--vector-dimension', '64', '--structured']
    built = invoke(monkeypatch, capsys, *command, '--pages', '1', '--allow-remote')
    assert built['embedded_chunks'] == 1
    invoke(monkeypatch, capsys, 'vector', app.root, 'select', '--space-id', built['model'], '--confirm')
    assert invoke(monkeypatch, capsys, 'vector', app.root, 'build')['verified']
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        saved, = _active(conn, 1)
    with monkeypatch.context() as hold:
        hold.setattr(tasks, 'start_durable_batch', lambda _: [])
        selection = options(remote, page_range='1-2') | {'ocr_reprocess': {'scope': 'selected_pages'}}
        queued = submit_process(app, app.generation, [1], 'ocr', selection, uuid.uuid4().hex)
        job = queued['tasks'][0]['job_id']
    resume = ['sk', 'ingest', str(app.root), '--resume-job', str(job)]
    monkeypatch.setattr(sys, 'argv', [*resume, '--dry-run'])
    cli.main()
    assert json.loads(capsys.readouterr().out)['missing_pages'] == 1
    assert not remote['jobs']
    monkeypatch.setattr(sys, 'argv', [*resume, '--allow-remote'])
    cli.main()
    complete = json.loads(capsys.readouterr().out)
    assert complete['status'] == 'done' and complete['resume_of'] == job and complete['job_id'] != job
    assert [row['values'] for row in remote['jobs'].values()] == [['Leaf 2']]
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        page = repo.get_page(conn, 1, 1)
        assert (page['review_status'], page['ocr_text']) == ('corrected', corrected)
        assert _active(conn, 1) == [saved] and not _active(conn, 2)
        current = repo.get_page(conn, 1, 2)['ocr_text']
        assert current.count(NOTE) == 1
    prior = len(remote['calls'])
    audit = invoke(monkeypatch, capsys, 'ocr-audit', app.root)
    assert audit['corrected'] == 1 and [r['page_no'] for r in audit['rows']] == [2]
    estimate = invoke(monkeypatch, capsys, *command, '--pages', '2', '--dry-run')
    assert estimate['pending_chunks'] == 4 and len(remote['calls']) == prior
    added = invoke(monkeypatch, capsys, *command, '--pages', '2', '--allow-remote')
    assert added['model'] == built['model'] and added['embedded_chunks'] == 4
    assert corrected not in ''.join(remote['embedding']['input']['texts'])
    result = invoke(monkeypatch, capsys, 'vector', app.root, 'search', '--rank-by', 'passage',
                    '--search-mode', 'fast', '--retrieval', 'hybrid', '--query', '出处',
                    '--lexical-query', '水运档案', '--allow-remote')
    assert result['indexBackend'] == 'numpy_mmap' and result['deltaUnits'] == 4
    assert result['status']['coverage']['coveredPages'] == 2
    _check_note_row(result, 2, current)
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert _active(conn, 1) == [saved]


def test_retained_unadopted_note_is_only_an_audit_hint(paper, monkeypatch, capsys):
    app, tasks, source, remote = paper
    assert import_pdf(app, tasks, source, options(remote, page_range='1')).state == 'done'
    args = ['embed', app.root, '--doc', 1, '--pages', '1', '--embedding-model-id', 'qwen',
            '--vector-dimension', '64', '--structured', '--allow-remote']
    assert invoke(monkeypatch, capsys, *args)['embedded_chunks'] == 4
    with closing(connect(app.root / LIB_DB_NAME)) as conn, conn:
        page = repo.get_page(conn, 1, 1)
        # Replay a pre-enrichment layout with one extra note absent from the
        # adopted Markdown. Changing only that layout retires structured hits.
        conn.execute("""UPDATE page_parse_results SET result_json=json_insert(
            result_json,'$.blocks[#]',json_object('type','footnote','text',?)) WHERE page_id=?""",
                     (OMITTED, page['id']))
        assert not _active(conn, 1)
    before = len(remote['calls'])
    audit = invoke(monkeypatch, capsys, 'ocr-audit', app.root, '--doc', 1, '--limit', 1)
    assert audit['rows'][0]['reasons'] == ['layout_note']
    assert len(remote['calls']) == before
    rebuilt = invoke(monkeypatch, capsys, *args)
    assert rebuilt['reused_chunks'] == 4 and rebuilt['embedded_chunks'] == 0
    assert len(remote['calls']) == before and not search(app.root, OMITTED)
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert repo.get_page(conn, 1, 1)['ocr_text'] == page['ocr_text']
        assert len(_active(conn, 1)) == 4 and all(OMITTED not in row['text'] for row in _active(conn, 1))
    edit_page_with_text(app.root, 1, 1, '手工订正，现行稿件不含旧注。')
    assert not invoke(monkeypatch, capsys, 'ocr-audit', app.root, '--doc', 1)['rows']
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert not _active(conn, 1)
