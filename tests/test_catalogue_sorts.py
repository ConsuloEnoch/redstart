"""Regression tests for restoring status sorts over books with large OCR bodies."""
from contextlib import closing
import hashlib

import pytest

from gui import catalogue_query
from gui.desktop_service import DesktopService, readonly
from gui.reader_service import close_monitor
from gui.tasks import TaskManager
from src import catalogue_fields, db, edition_scope, item_time
from src.catalogue_service import SORTS
from src.catalogue_status import PageStatus


@pytest.fixture
def books(tmp_path):
    root = tmp_path / 'synthetic-sort'
    conn, _ = db.init_library(root)
    with closing(conn), conn:
        conn.execute("INSERT INTO library_ingestion_defaults(singleton,config_json,index_space_id,updated_at) VALUES(1,'{}',NULL,'synthetic')")
        for did in range(1, 66):
            # Stale document-level counts and OCR flags must never decide the sort.
            conn.execute("""INSERT INTO documents(id,title,author,publisher,pub_place,doc_type,pub_year,page_count,ocr_status)
                VALUES(?,?,?,?,?,?,?,999,'done')""", (did, f'T{66-did:02}', str(did%3), str(did%4),
                    str(did%5), str(did%6), 1900+did%7 if did%8 else None))
            conn.execute("""INSERT INTO document_versions(id,document_id,version_uuid,kind,name,is_adopted)
                VALUES(?,?,lower(hex(randomblob(16))),'manual','adopted',1)""", (did,did))
            for number in range(1, did%4+1):
                status = 'pending' if number == 1 and did%5 == 0 else 'done'
                raw = '\u3000\n\u00a0' if did%7 == 0 else '  合成正文  '
                conn.execute("""INSERT INTO pages(document_id,version_id,page_no,ocr_status,ocr_text)
                    VALUES(?,?,?,?,?)""", (did,did,number,status,raw))
        conn.execute("""INSERT INTO document_versions(id,document_id,version_uuid,kind,name,is_adopted)
            VALUES(101,1,lower(hex(randomblob(16))),'manual','other',0)""")
        conn.executemany("""INSERT INTO pages(document_id,version_id,page_no,ocr_status,ocr_text)
            VALUES(1,101,?,'pending','ignored')""", [(n,) for n in range(1,6)])
        conn.execute("INSERT INTO tags(name) VALUES('a')")
        conn.execute("INSERT INTO document_tags(document_id,tag_id) SELECT id,1 FROM documents WHERE id%2=0")
        item_time.set_item_time(conn, 48, '1920')
        item_time.set_item_time(conn, 64, '1910')
        key = catalogue_fields.save_definition(conn, {'name':'卷次', 'kind':'number'})
        for did, number in [(27,10),(56,2),(61,10)]:
            catalogue_fields.set_values(conn,did,{key:str(number)})
        conn.execute("ANALYZE")
    return root, 'custom.'+key


def expected(sort, desc, ids):
    key = {
        'id': lambda i:i, 'title': lambda i:-i, 'author': lambda i:i%3, 'publisher': lambda i:i%4,
        'place': lambda i:i%5, 'type': lambda i:i%6, 'year': lambda i:i%7 if i%8 else None,
        'pages': lambda i:i%4, 'ocr': lambda i:i%4 != 0 and i%5 != 0,
        'vector': lambda i:i%4 != 0 and i%5 != 0 and i%7 == 0,
        'tag': lambda i:i%2==0, 'itemTime': {48:1920,64:1910}.get,
        'custom': {27:10,56:2,61:10}.get, 'hits': lambda i:0,
        'occurrences': lambda i:0, 'relevance': lambda i:None,
    }[sort.split('.')[0]]
    found = sorted(i for i in ids if key(i) is not None)
    return sorted(found, key=key, reverse=desc) + sorted(i for i in ids if key(i) is None)


@pytest.mark.parametrize('indexes', ['all','partial','none'])
def test_global_order_in_both_directions_is_independent_of_visible_page(books, indexes, monkeypatch):
    root, custom = books
    with closing(db.connect(root/db.LIB_DB_NAME)) as conn, conn:
        if indexes != 'all':
            conn.execute('DROP INDEX idx_pages_eligible')
        if indexes == 'none':
            conn.execute('DROP INDEX idx_pages_meta')
    calls = []
    metadata = catalogue_query.metadata

    def observed(*args, **kwargs):
        calls.append(kwargs['doc_ids'])
        return metadata(*args, **kwargs)

    monkeypatch.setattr(catalogue_query, 'metadata', observed)
    with readonly(root) as conn:
        for sort in [*sorted(SORTS), custom]:
            for desc in [False, True]:
                scope = [i for i in range(65, 0, -1) if i%11] if desc else None
                order = expected(sort, desc, scope or range(1,66))
                results = catalogue_query.execute(conn, {}, scope, 20, 20, sort, desc)
                assert results['ids'] == order, (sort, desc)
                assert results['total'] == len(order)
                assert [row['id'] for row in results['rows']] == order[20:40]
                assert calls == [order[20:40]]
                calls.clear()
                assert catalogue_query.execute(conn, {}, scope, sort=sort, descending=desc, ids_only=True) == order
                assert not calls
                assert all(row['pages'] == row['id']%4 for row in results['rows'])
        assert PageStatus(conn).meta == (indexes != 'none')
        assert PageStatus(conn).eligible == (indexes == 'all')


def test_global_status_query_plans_do_not_seek_into_body_table(books):
    root, _ = books
    with readonly(root) as conn:
        captured = []
        conn.set_trace_callback(captured.append)
        status = PageStatus(conn)
        status.counts([1,2,4], ocr=False)
        status.counts([1,2,4])
        status.eligible_counts([1,2,4])
        conn.set_trace_callback(None)
        plans = [list(conn.execute('EXPLAIN QUERY PLAN ' + sql)) for sql in captured if 'CROSS JOIN main.pages' in sql]
        pages, ocr, eligible = [' '.join(row[3] for row in plan) for plan in plans]
        assert 'COVERING INDEX' in pages and 'version_id=?' in pages
        assert 'COVERING INDEX idx_pages_meta' in ocr
        assert 'idx_pages_eligible' in eligible
        assert all('idx_pages_doc ' not in plan for plan in (pages,ocr,eligible))


def test_explicit_version_and_missing_editions_are_not_overridden(books):
    with readonly(books[0]) as conn:
        edition_scope.read_scope(conn, {1:101, 2:-1})
        for sort, order in [('pages',[2,3,1]),('ocr',[1,2,3]),('vector',[1,2,3])]:
            reply = catalogue_query.execute(conn, {}, [1,2,3], sort=sort)
            assert reply['ids'] == order
            assert {d['id']: d['pages'] for d in reply['rows']} == {1:5,2:0,3:3}


@pytest.mark.parametrize('modern', [False, True])
def test_vector_order_uses_exact_coverage_and_space(books, modern):
    root, _ = books
    space = 'space-v3:synthetic' if modern else 'legacy'
    with closing(db.connect(root/db.LIB_DB_NAME)) as conn, conn:
        conn.execute('UPDATE library_ingestion_defaults SET index_space_id=?', (space,))
        if modern:
            conn.execute("DROP INDEX idx_chunk_sets_document")
        for did in (1,9,13,17):
            page, raw = conn.execute('SELECT id,ocr_text FROM pages WHERE version_id=?', (did,)).fetchone()
            model = 'unrelated' if did == 17 else space
            if not modern:
                conn.execute('INSERT INTO page_vectors(page_id,model,dim,vec) VALUES(?,?,1,?)',
                             (page,model,bytes(4 if did==1 else 2)))
                continue
            conn.execute("""INSERT INTO files(id,document_id,role,file_path,content_hash)
                VALUES(?,?,'source',?,?)""", (did,did,f'storage/{did}',f'hash{did}'))
            conn.execute("""INSERT INTO text_chunk_sets(id,document_id,version_id,source_file_id,space_id,
                scope_json,recipe_json,source_manifest_json) VALUES(?,?,?,?,?,'{}','{}','{}')""",
                (str(did),did,did,did,model))
            for ordinal, (left,right) in enumerate([(2,5),(4,6)] if did != 9 else [(2,5)]):
                chunk = f'{did}-{ordinal}'
                digest = hashlib.sha256(('stale' if did == 13 else raw).encode()).hexdigest()
                conn.execute("""INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash,state)
                    VALUES(?,?,?,'chunk','test','active')""", (chunk,str(did),ordinal))
                conn.execute("INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES(?,?,1,?)",
                             (chunk,model,bytes(4)))
                conn.execute("""INSERT INTO chunk_spans(chunk_id,ordinal,page_id,page_start,page_end,chunk_start,chunk_end,page_text_hash)
                    VALUES(?,1,?,?,?,0,?,?)""", (chunk,page,left,right,right-left,digest))
    with readonly(root) as conn:
        result = catalogue_query.execute(conn, {}, [1,5,7,9,13,17], sort='vector', descending=True)
        assert result['ids'] == [1,7,5,9,13,17]
        rows = {doc['id']:doc for doc in result['rows']}
        assert [did for did,doc in rows.items() if doc['vectorComplete']] == [1,7]
        assert rows[7]['vectorSkipped']==3 and rows[7]['vectorEligible']==0
        assert rows[9]['vectorPartial']==int(modern)
        assert all(rows[did]['vectorDone']==0 for did in [5,9,13,17])


def test_batched_sort_yields_no_partial_rows_and_invalidates_on_commit(books, monkeypatch):
    root, _ = books
    with closing(db.connect(root/db.LIB_DB_NAME)) as conn, conn:
        conn.execute('DROP INDEX idx_pages_meta')
        conn.execute("DROP INDEX idx_pages_eligible")
        conn.executemany('INSERT INTO documents(id,title) VALUES(?,?)', ((n,str(n)) for n in range(66,321)))
    service = DesktopService(TaskManager())
    service.open(str(root))
    monkeypatch.setattr(catalogue_query, 'SORT_SLICE_SECONDS', 0)

    def read(sort='ocr', scope=None, desc=True):
        return service.catalogue(service.generation, {}, scope=scope, sort=sort, descending=desc, sort_progress=True)

    try:
        partial = read()
        assert not partial['rows'] and not partial['ids']
        assert partial['sortPending']['completed'] == 128
        assert read(scope=[1,2,4])['ids'] == [1,2,4]
        assert read()['sortPending']['completed'] == 256
        final = read()
        assert final['ids'][0] == 1 and len(final['ids']) == 320
        assert read(desc=False)['ids'][0] == 4
        with closing(db.connect(root/db.LIB_DB_NAME)) as conn, conn:
            conn.execute("UPDATE pages SET ocr_status='pending' WHERE version_id=1")
        new = read()
        assert new['sortPending']['epoch'] != partial['sortPending']['epoch']
        assert new['sortPending']['completed'] == 128
        assert read()['sortPending']['completed'] == 256
        assert read()['ids'][0] == 2
        assert read('vector')['sortPending']['completed'] == 128
        assert read('vector')['sortPending']['completed'] == 256
        assert read('vector')['ids'][0] == 7
    finally:
        close_monitor(service)


@pytest.mark.parametrize('sort', ['id', 'pages', 'ocr', 'vector', 'year'])
def test_long_books_limit_page_work_even_when_the_result_fits_one_screen(books, monkeypatch, sort):
    root, _ = books
    with closing(db.connect(root/db.LIB_DB_NAME)) as conn, conn:
        conn.execute('DROP INDEX idx_pages_meta')
        conn.execute('DROP INDEX idx_pages_eligible')
    monkeypatch.setattr(catalogue_query, 'SORT_BATCH_PAGES', 5)
    monkeypatch.setattr(catalogue_query, 'SORT_SLICE_SECONDS', 0)
    service = DesktopService(TaskManager())
    service.open(str(root))
    previous, stages = 0, []
    try:
        for _ in range(100):
            result = service.catalogue(service.generation, {}, limit=100, sort=sort, sort_progress=True)
            if 'sortPending' not in result:
                break
            progress = result['sortPending']
            assert not result['rows'] and not result['ids']
            if not stages or stages[-1] != progress['stage']:
                stages.append(progress['stage'])
                previous = 0
            assert previous < progress['completed'] < progress['total'] == 65
            previous = progress['completed']
        assert stages == (['order','rows'] if sort in ('ocr','vector') else ['rows'])
        assert result['ids'] == expected(sort, False, range(1,66))
        assert [doc['id'] for doc in result['rows']] == result['ids']
        again = service.catalogue(service.generation, {}, limit=100, sort=sort, sort_progress=True)
        assert again == result
    finally:
        close_monitor(service)
