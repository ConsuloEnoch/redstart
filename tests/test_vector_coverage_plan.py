"""A one-document coverage update must not walk every other set or legacy vector."""
from contextlib import closing

import pytest

from src import db, edition_scope, vector_search as vs


def _seed(conn):
    conn.execute("INSERT INTO documents(id,title) VALUES(1,'目标文献'),(2,'其他文献')")
    conn.execute("""INSERT INTO document_versions(id,document_id,version_uuid,kind,name,is_adopted)
                    VALUES(1,1,'adopted','manual','采用版',1),
                          (2,2,'background','manual','其他',1),
                          (3,1,'old','manual','旧版',0)""")
    for vid, did in [(1, 1), (2, 2), (3, 1)]:
        conn.execute("""INSERT INTO pages(id,document_id,version_id,page_no,ocr_status,ocr_text)
                        VALUES(?,?,?,1,'done','正文')""", (vid, did, vid))
        conn.execute("""INSERT INTO text_chunk_sets(id,document_id,version_id,space_id,scope_json,
                        recipe_json,source_manifest_json) VALUES(?,?,?,'same','{}','{}','{}')""",
                     (str(vid), did, vid))
        conn.execute("""INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash,state)
                        VALUES(?,?,1,'正文','hash','active')""", (str(vid), str(vid)))
        conn.execute("INSERT INTO chunk_spans VALUES(?,0,?,0,2,0,2,?)",
                     (str(vid), vid, vs._text_hash('正文')))
        conn.execute("INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES(?,'same',1,zeroblob(4))",
                     (str(vid),))
        conn.execute("INSERT INTO page_vectors(page_id,model,dim,vec) VALUES(?,'same',1,zeroblob(4))", (vid,))
    conn.execute("""INSERT INTO page_times(document_id,scan_page_no,year_int,confidence)
                    VALUES(1,1,1935,'confirmed')""")


def _measure(conn, kind, year=None):
    ticks = 0

    def tick():
        nonlocal ticks
        ticks += 1
        return 0

    filters = vs.validate_filters({'timeFrom': year} if year else None)[0]
    with vs._adopted_scope(conn):
        conn.set_progress_handler(tick, 1)
        try:
            summary = vs._coverage_summary(conn, index_kind=kind, space_id='same', filters=filters,
                                           allowed_doc_ids=[1], library_units=0, per_doc={})
        finally:
            conn.set_progress_handler(None, 0)
    return summary, ticks


@pytest.mark.parametrize('kind', ['chunk', 'legacy_page'])
@pytest.mark.parametrize('indexes', [False, True])
def test_one_changed_document_does_not_scan_unrelated_sets_or_page_vectors(kind, indexes):
    with closing(db.connect(':memory:')) as conn:
        db.run_migrations(conn)
        if indexes:
            db.ensure_performance_indexes(conn)
        _seed(conn)
        summary, first = _measure(conn, kind)
        assert summary['eligiblePages'] == summary['coveredPages'] == summary['vectorUnits'] == 1
        conn.executemany("""INSERT INTO text_chunk_sets(id,document_id,version_id,space_id,scope_json,
                            recipe_json,source_manifest_json) VALUES(?,2,2,'same','{}','{}','{}')""",
                         ((f'extra-{i}',) for i in range(512)))
        conn.executemany("""INSERT INTO pages(id,document_id,version_id,page_no,ocr_status,ocr_text)
                            VALUES(?,2,2,?,'done','无关')""", ((i, i) for i in range(10, 522)))
        conn.execute("""INSERT INTO page_vectors(page_id,model,dim,vec)
                        SELECT id,'same',1,zeroblob(4) FROM pages WHERE id>=10""")
        repeated, second = _measure(conn, kind)
        assert repeated == summary
        # Count individual instructions so re-preparing the temporary adopted
        # views cannot change rounding at statement boundaries.
        assert second <= first + 30


def test_scoped_coverage_keeps_adopted_filter_and_restores_the_preview():
    with closing(db.connect(':memory:')) as conn:
        db.run_migrations(conn)
        _seed(conn)
        edition_scope.read_scope(conn, {1: 3})
        for kind in ('chunk', 'legacy_page'):
            current, _ = _measure(conn, kind, '1935')
            assert current['coveredPages'] == current['vectorUnits'] == 1
            excluded, _ = _measure(conn, kind, '1936')
            assert excluded['coveredPages'] == excluded['vectorUnits'] == 0
            assert conn.execute('SELECT version_id FROM pages WHERE document_id=1').fetchone()[0] == 3
        conn.execute('DROP INDEX main.vector_sets_version_space')
        assert _measure(conn, 'chunk', '1935')[0]['coveredPages'] == 1
