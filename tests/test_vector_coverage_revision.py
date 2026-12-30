"""Coverage tokens must survive reopen and track only committed changes to source evidence."""
from contextlib import closing
from shutil import copyfile

import pytest

from src import chunk_index, db
from test_vector_search import DeterministicRaw, _add_doc, _bind, env


def tokens(conn):
    return dict(conn.execute('SELECT document_id,token FROM vector_coverage_revision'))


def change(conn, sql, *affected):
    before = tokens(conn)
    conn.execute(sql)
    after = tokens(conn)
    assert {did for did in after if after[did] != before[did]} == set(affected), sql


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    with closing(db.connect(tmp_path / db.LIB_DB_NAME)) as conn:
        db.run_migrations(conn)
        with conn:
            for did in (1, 2, 3):
                conn.execute("INSERT INTO documents(id,title) VALUES(?,?)", (did, f'合成资料 {did}'))
                conn.execute("""INSERT INTO files(id,document_id,role,file_path,content_hash)
                                VALUES(?,?,'source',?,?)""", (did, did, f'{did}.txt', f'hash-{did}'))
                conn.execute("""INSERT INTO pages(id,document_id,page_no,source_file_id,ocr_status,ocr_text)
                                VALUES(?,?,1,?,'done','甲乙丙丁')""", (did, did, did))
                conn.execute("""INSERT INTO text_chunk_sets(id,document_id,source_file_id,space_id,
                                scope_json,recipe_json,source_manifest_json)
                                VALUES(?,?,?,'test','{}','{}','{}')""", (f'set-{did}', did, did))
        yield conn


def test_migration_seeds_existing_documents_and_reopen_preserves_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    previous = tmp_path / 'before'
    previous.mkdir()
    for path in db.MIGRATIONS_DIR.glob('*.sql'):
        if int(path.name.split('_')[0]) < 19:
            copyfile(path, previous / path.name)
    path = tmp_path / db.LIB_DB_NAME
    with closing(db.connect(path)) as conn:
        db.run_migrations(conn, previous)
        with conn:
            conn.execute("INSERT INTO documents(title) VALUES('旧甲'),('旧乙')")
        assert 19 in db.run_migrations(conn)
        with conn:
            conn.execute("INSERT INTO documents(title) VALUES('新丙')")
        original = tokens(conn)
        assert original.keys() == {1, 2, 3}
        assert all(isinstance(t, bytes) and len(t) == 16 for t in original.values())
        assert len(set(original.values())) == 3
    with closing(db.connect(path)) as conn:
        assert not db.run_migrations(conn)
        assert tokens(conn) == original
        conn.execute("DELETE FROM documents WHERE id=1")
        assert 1 not in tokens(conn)
        conn.execute("INSERT INTO documents(id,title) VALUES(1,'复用编号')")
        assert tokens(conn)[1] != original[1]
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_page_update_is_transactional_and_ignores_bookmarks(library, tmp_path):
    conn = library
    initial = tokens(conn)
    change(conn, "UPDATE pages SET ocr_text='改稿' WHERE id=1", 1)
    with closing(db.connect(tmp_path / db.LIB_DB_NAME)) as other:
        assert tokens(other) == initial
        conn.rollback()
        assert tokens(conn) == initial
        with conn:
            change(conn, "UPDATE pages SET ocr_status='pending' WHERE id=1", 1)
        assert tokens(other) == tokens(conn)
    change(conn, "INSERT INTO bookmarks(document_id,title,scan_page_no) VALUES(1,'书签',1)")
    change(conn, "UPDATE documents SET title='更正题名' WHERE id=1")
    change(conn, "UPDATE pages SET ocr_status=ocr_status,ocr_text=ocr_text WHERE id=1")
    change(conn, "INSERT INTO pages(id,document_id,page_no) VALUES(9,1,2)", 1)
    change(conn, "UPDATE pages SET source_file_id=1,page_no=3 WHERE id=9", 1)
    change(conn, """UPDATE pages SET document_id=2,version_id=(SELECT version_id FROM pages WHERE id=2),
                     source_file_id=2 WHERE id=9""", 1, 2)
    change(conn, "DELETE FROM pages WHERE id=9", 2)


def test_adoption_file_role_and_page_times(library):
    conn = library
    change(conn, """INSERT INTO document_versions(document_id,version_uuid,kind,name,is_adopted)
                     VALUES(1,'manual','manual','手录版',0)""")
    change(conn, "UPDATE document_versions SET is_adopted=0 WHERE document_id=1 AND is_adopted=1", 1)
    change(conn, "UPDATE document_versions SET is_adopted=1 WHERE version_uuid='manual'", 1)
    change(conn, "DELETE FROM document_versions WHERE version_uuid='manual'", 1)
    change(conn, "UPDATE files SET role='attachment' WHERE id=1", 1)
    change(conn, "UPDATE files SET document_id=2 WHERE id=1", 1, 2)
    change(conn, "INSERT INTO page_times(document_id,scan_page_no,year_int) VALUES(2,1,1937)", 2)
    change(conn, "UPDATE page_times SET year_end_int=1939,confidence='confirmed' WHERE document_id=2", 2)
    change(conn, "UPDATE page_times SET document_id=3 WHERE document_id=2", 2, 3)
    change(conn, "DELETE FROM page_times WHERE document_id=3", 3)


def test_pending_chunk_becomes_visible_on_publication_and_repair(library):
    conn = library
    change(conn, """INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash)
                     VALUES('chunk','set-1',1,'甲乙','h')""")
    change(conn, "INSERT INTO chunk_spans VALUES('chunk',0,1,0,2,0,2,'hash')")
    change(conn, "INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES('chunk','test',1,zeroblob(4))")
    change(conn, "UPDATE text_chunks SET state='active' WHERE id='chunk'", 1)
    change(conn, "UPDATE chunk_vectors SET vec=zeroblob(3) WHERE chunk_id='chunk'", 1)
    change(conn, "DELETE FROM chunk_vectors WHERE chunk_id='chunk'", 1)
    change(conn, "INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES('chunk','test',1,zeroblob(4))", 1)
    change(conn, "UPDATE chunk_spans SET page_start=1 WHERE chunk_id='chunk'", 1)
    change(conn, "DELETE FROM chunk_spans WHERE chunk_id='chunk'", 1)
    change(conn, "INSERT INTO chunk_spans VALUES('chunk',0,1,0,2,0,2,'hash')", 1)
    change(conn, "UPDATE text_chunks SET state='stale' WHERE id='chunk'", 1)
    change(conn, "DELETE FROM text_chunks WHERE id='chunk'")


def test_changed_chunk_ownership_and_cascades(library):
    conn = library
    change(conn, """INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash,state)
                     VALUES('a','set-1',1,'甲','h','active'),('b','set-2',2,'乙','h','active')""", 1, 2)
    change(conn, "INSERT INTO chunk_spans VALUES('a',0,1,0,1,0,1,'hash')", 1)
    change(conn, "UPDATE chunk_spans SET chunk_id='b',page_id=2 WHERE chunk_id='a'", 1, 2)
    change(conn, "INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES('a','test',1,zeroblob(4))", 1)
    change(conn, "UPDATE chunk_vectors SET chunk_id='b' WHERE chunk_id='a'", 1, 2)
    change(conn, "UPDATE text_chunks SET set_id='set-2' WHERE id='a'", 1, 2)
    change(conn, "DELETE FROM text_chunks WHERE id='a'", 2)
    change(conn, "UPDATE text_chunk_sets SET space_id='other' WHERE id='set-2'", 2)
    change(conn, "UPDATE text_chunk_sets SET document_id=3 WHERE id='set-2'", 2, 3)
    change(conn, "DELETE FROM text_chunk_sets WHERE id='set-2'", 3)
    assert not conn.execute('SELECT 1 FROM chunk_spans').fetchone()
    assert not conn.execute('SELECT 1 FROM chunk_vectors').fetchone()


def test_legacy_vectors(library):
    conn = library
    change(conn, "INSERT INTO page_vectors(page_id,model,dim,vec) VALUES(1,'old',1,zeroblob(4))", 1)
    change(conn, "UPDATE page_vectors SET page_id=2 WHERE page_id=1", 1, 2)
    change(conn, "INSERT OR REPLACE INTO page_vectors(page_id,model,dim,vec) VALUES(2,'old',1,zeroblob(4))", 2)
    change(conn, "DELETE FROM page_vectors WHERE page_id=2", 2)


def test_actual_chunk_publication_and_supplement_revise_only_the_target(env):
    root, service, recipe = env
    _bind(root, service, recipe)
    first = _add_doc(root, '合成报纸甲', ['火车站的建设进度' * 8])
    second = _add_doc(root, '合成报纸乙', ['商会筹款' * 8])
    model = chunk_index.ChunkEmbedder(service, recipe, raw=DeterministicRaw())
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn:
        before = tokens(conn)
        chunk_index.embed_missing(root, model, doc_ids=[first])
        published = tokens(conn)
        assert published[first] != before[first] and published[second] == before[second]
        with conn:
            conn.execute("UPDATE pages SET ocr_text='校订后的建设进度' WHERE document_id=?", (first,))
        corrected = tokens(conn)
        assert corrected[first] != published[first]
        chunk_index.embed_missing(root, model, doc_ids=[first])
        after = tokens(conn)
        assert after[first] != corrected[first] and after[second] == before[second]
