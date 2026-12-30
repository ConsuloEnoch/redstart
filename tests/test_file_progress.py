"""Task progress keeps OCR page scopes separate from dense chunk counts."""
from dataclasses import replace
from types import SimpleNamespace

from gui.file_progress import FileProgress
from gui.tasks import TaskSnapshot
from src import chunk_index
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest, sha256_of, _process_pending
from src.model_access.contracts import ModelError
from src.ocr.mock import MockEngine
from src.business_pipeline import process_registered_files


class Context:
    def __init__(self, fid):
        self.value = TaskSnapshot('task', 'running', 1, 0, 0, '', kind='embed',
                                  files=[{'id': 'file', 'file_id': fid, 'state': 'pending',
                                          'total': 0, 'completed': 0, 'failed': 0}])

    def snapshot(self):return self.value
    def update(self, **changes):self.value = replace(self.value, **changes)
    def note(self, message):self.update(message=message)
    def file_update(self, id, **changes):
        self.update(files=[dict(row, **changes) if row['id'] == id else row for row in self.value.files])
    def checkpoint(self, _id):return True
    def stopped_file(self, _id):return False


def library_with_pages(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    library = tmp_path / 'library'
    conn, _ = init_library(library);conn.close()
    (library / 'consume' / 'sample.txt').write_text('abcdefghijk\fUnselected\fFAILmnopqr', encoding='utf-8')
    ingest(library, MockEngine())
    with connect(library / LIB_DB_NAME) as conn:
        fid = conn.execute('SELECT id FROM files').fetchone()[0]
    return library, fid


def test_failed_chunk_progress_accumulates_runs_and_finish_preserves_units(tmp_path, monkeypatch):
    library, fid = library_with_pages(tmp_path, monkeypatch)
    class Raw:
        fail = True
        def raw(self, texts, query=False):
            if self.fail and any('FAIL' in text for text in texts):raise ModelError('synthetic failure')
            return [[1, 2, 3] for _ in texts]
        def close(self):pass
        def set_control(self, callback):pass
    raw = Raw()
    service = {'id': 'model', 'model': 'synthetic', 'provider': 'custom',
               'protocol': 'openai-compatible', 'base_url': 'https://synthetic.invalid',
               'capabilities': {'max_input_tokens': 512, 'max_batch_size': 1}}
    embedder = chunk_index.ChunkEmbedder(service, {'dimension': 3,
        'text_chunking': {'mode': 'custom', 'size': 5, 'overlap': 0}}, raw=raw)
    context = Context(fid);progress = FileProgress(context, library)
    first = chunk_index.embed_missing(library, embedder, page_selection={fid: [1, 3]}, progress=progress)
    with connect(library / LIB_DB_NAME) as conn:
        total = conn.execute('SELECT COUNT(*) FROM text_chunks').fetchone()[0]
        ready = conn.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0]
    progress.finish()
    row = context.snapshot().files[0]
    assert total > 3 and first['failed_chunks'] > 0
    assert (row['unit'], row['total'], row['completed'], row['failed']) == ('chunk', total, ready, first['failed_chunks'])
    assert row['state'] == 'partial' and '文本块' in row['message']
    assert (context.snapshot().total, context.snapshot().completed) == (total, ready)

    raw.fail = False
    resumed_context = Context(fid);resumed_progress = FileProgress(resumed_context, library)
    resumed = chunk_index.embed_missing(library, embedder, page_selection={fid: [1, 3]}, progress=resumed_progress)
    resumed_progress.finish()
    row = resumed_context.snapshot().files[0]
    assert resumed['embedded'] == first['failed_chunks']
    assert (row['total'], row['completed'], row['failed'], row['state']) == (total, total, 0, 'done')


def test_ocr_scope_counts_physical_pages_without_touching_other_pages(tmp_path, monkeypatch):
    library, fid = library_with_pages(tmp_path, monkeypatch)
    with connect(library / LIB_DB_NAME) as conn:
        conn.execute("UPDATE pages SET ocr_status='failed' WHERE source_file_id=? AND page_no=2", (fid,))
        conn.execute("UPDATE pages SET ocr_status='pending' WHERE source_file_id=? AND page_no=3", (fid,))
    context = Context(fid);progress = FileProgress(context, library)
    progress.attach_scope(fid, [1, 3]);progress.refresh();progress.finish()
    row = context.snapshot().files[0]
    assert (row['unit'], row['total'], row['completed'], row['failed']) == ('page', 2, 1, 0)
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pages WHERE ocr_status='failed'").fetchone()[0] == 1


def test_finish_preserves_unfinished_chunk_state(tmp_path, monkeypatch):
    library, fid = library_with_pages(tmp_path, monkeypatch)
    context = Context(fid)
    context.file_update('file', unit='chunk', total=4, completed=2, failed=0, phase='embed')
    FileProgress(context, library).finish()
    assert context.snapshot().files[0]['state'] == 'partial'
    assert context.snapshot().files[0]['total'] == 4


def test_network_wait_updates_running_chunk_without_changing_user_control_state(tmp_path,monkeypatch):
    library,fid=library_with_pages(tmp_path,monkeypatch)
    context=Context(fid);progress=FileProgress(context,library)
    context.file_update('file',unit='chunk',state='running',phase='embed')
    progress.network_event(None,'network_wait','等待网络恢复；1秒后重试。')
    assert context.snapshot().phase=='network_wait'
    assert context.snapshot().files[0]['phase']=='network_wait'
    context.file_update('file',state='paused')
    progress.network_event(None,'network_wait','等待网络恢复；2秒后重试。')
    assert context.snapshot().files[0]['state']=='paused'
    context.update(state='cancelling')
    previous=context.snapshot()
    progress.network_event(None,'embed','迟到的恢复通知')
    assert context.snapshot()==previous


def test_chunk_cancellation_leaves_no_running_file(tmp_path, monkeypatch):
    library, fid = library_with_pages(tmp_path, monkeypatch)
    stopped = []
    def raw(texts, query=False):
        stopped.append(True)
        return [[1, 2, 3] for _ in texts]
    provider = SimpleNamespace(raw=raw, close=lambda: None, set_control=lambda _callback: None)
    embedder = chunk_index.ChunkEmbedder({'id': 'model', 'model': 'synthetic',
        'capabilities': {'max_input_tokens': 512, 'max_batch_size': 1}},
        {'dimension': 3, 'text_chunking': {'mode': 'custom', 'size': 5, 'overlap': 0}}, raw=provider)
    context = Context(fid)
    result = chunk_index.embed_missing(library, embedder, progress=FileProgress(context, library),
                                      should_cancel=lambda: bool(stopped))
    assert result['cancelled'] is True and result['embedded'] == 1
    assert context.snapshot().files[0]['state'] == 'cancelled'
    assert context.snapshot().files[0]['unit'] == 'chunk'


def test_restored_failed_pages_do_not_count_again_as_attempts(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    library = tmp_path / 'library'
    conn, _ = init_library(library);conn.close()
    (library / 'consume' / 'restored.txt').write_text('\f'.join(f'Page {n}' for n in range(98)), encoding='utf-8')
    ingest(library, MockEngine())
    with connect(library / LIB_DB_NAME) as conn:
        fid = conn.execute('SELECT id FROM files').fetchone()[0]
        pages = conn.execute('SELECT id FROM pages ORDER BY page_no').fetchall()
        conn.execute("UPDATE pages SET ocr_status='failed' WHERE page_no<=80")
    context = Context(fid);progress = FileProgress(context, library)
    progress.attach_scope(fid, range(1, 99))
    row = context.snapshot().files[0]
    assert (row['completed'], row['total'], row['failed']) == (18, 98, 80)
    for _ in range(2):
        for page in pages[:60]:
            progress.file_page_done(fid, True, page_id=page[0]);progress.page_done()
    row = context.snapshot().files[0]
    assert (row['completed'], row['total'], row['failed']) == (18, 98, 80)
    with connect(library / LIB_DB_NAME) as conn:
        conn.execute("UPDATE pages SET ocr_status='done' WHERE id=?", (pages[0][0],))
    for _ in range(2):
        progress.file_page_done(fid, False, page_id=pages[0][0]);progress.page_done()
    row = context.snapshot().files[0]
    assert (row['completed'], row['total'], row['failed']) == (19, 98, 79)
    assert (context.snapshot().completed, context.snapshot().total) == (19, 98)


def test_ocr_page_identity_respects_scope_and_preserved_reocr_failure(tmp_path, monkeypatch):
    library, fid = library_with_pages(tmp_path, monkeypatch)
    with connect(library / LIB_DB_NAME) as conn:
        pages = conn.execute('SELECT id FROM pages ORDER BY page_no').fetchall()
        conn.execute("UPDATE pages SET ocr_status='pending'")
    context = Context(fid);progress = FileProgress(context, library)
    progress.attach_scope(fid, [1, 3])
    with connect(library / LIB_DB_NAME) as conn:
        did = conn.execute('SELECT document_id FROM files WHERE id=?', (fid,)).fetchone()[0]
        selected = conn.execute('SELECT * FROM pages WHERE page_no IN (1,3) ORDER BY page_no').fetchall()
        result = _process_pending(conn, library, did, MockEngine(), pages=selected, progress=progress)
        assert result.done_pages == 2
        assert conn.execute('SELECT ocr_status FROM pages WHERE id=?', (pages[1][0],)).fetchone()[0] == 'pending'
    row = context.snapshot().files[0]
    assert (row['completed'], row['total'], row['failed']) == (2, 2, 0)
    # A failed forced re-OCR keeps the old valid body, but its failed attempt
    # must remain visible without counting the same page twice.
    for _ in range(2):progress.file_page_done(fid, True, page_id=pages[0][0])
    progress.file_page_done(fid, True, page_id=pages[1][0])  # not in this task
    row = context.snapshot().files[0]
    assert (row['completed'], row['total'], row['failed']) == (1, 2, 1)
    progress.file_page_done(fid, False, page_id=pages[0][0])
    progress.file_ocr_finished(fid)
    row = context.snapshot().files[0]
    assert (row['completed'], row['total'], row['failed'], row['state'], row['phase']) == (2, 2, 0, 'done', 'ocr_complete')


def test_first_import_page_counts_are_not_added_twice(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    library = tmp_path / 'library'
    conn, _ = init_library(library);conn.close()
    source = library / 'consume' / 'new.txt'
    source.write_text('First\fSecond\fThird', encoding='utf-8')
    context = Context(None)
    context.file_update('file', digest=sha256_of(source), bytes=source.stat().st_size)
    progress = FileProgress(context, library)
    result = ingest(library, MockEngine(), progress=progress)
    progress.finish()
    row = context.snapshot().files[0]
    assert result['processed'] == 3
    assert (row['completed'], row['total'], row['failed'], row['state']) == (3, 3, 0, 'done')
    assert (context.snapshot().completed, context.snapshot().total) == (3, 3)


def test_embedding_stage_replaces_page_units_and_restarts_finished_source(tmp_path, monkeypatch):
    library, fid = library_with_pages(tmp_path, monkeypatch)
    context = Context(fid);progress = FileProgress(context, library)
    progress.attach_scope(fid, [1, 2, 3]);progress.file_ocr_finished(fid)
    assert context.snapshot().files[0]['state'] == 'done'
    context.update(phase='embedding', completed=0, total=0)
    provider = SimpleNamespace(raw=lambda texts, query=False: [[1, 2, 3] for _ in texts],
                               close=lambda: None, set_control=lambda _callback: None)
    embedder = chunk_index.ChunkEmbedder({'id': 'model', 'model': 'synthetic',
        'capabilities': {'max_input_tokens': 512, 'max_batch_size': 1}},
        {'dimension': 3, 'text_chunking': {'mode': 'custom', 'size': 5, 'overlap': 0}}, raw=provider)
    result = chunk_index.embed_missing(library, embedder, progress=progress)
    progress.finish()
    row = context.snapshot().files[0]
    assert row['unit'] == 'chunk' and row['ocr_total'] == 3
    assert (row['total'], row['completed'], row['failed'], row['state']) == (result['embedded'], result['embedded'], 0, 'done')
    assert (context.snapshot().total, context.snapshot().completed) == (result['embedded'], result['embedded'])


def test_registered_sources_finish_their_ocr_stage_before_next_source(tmp_path, monkeypatch):
    library, first = library_with_pages(tmp_path, monkeypatch)
    (library / 'consume' / 'second.txt').write_text('Another source', encoding='utf-8')
    ingest(library, MockEngine())
    with connect(library / LIB_DB_NAME) as conn:
        second = conn.execute('SELECT id FROM files WHERE id!=?', (first,)).fetchone()[0]
        conn.execute("UPDATE pages SET ocr_status='pending'")
    observed = []
    class StageContext(Context):
        def checkpoint(self, id):
            if id == 'second':
                row = self.snapshot().files[0]
                observed.append((row['state'], row['phase'], row['completed'], row['total']))
            return True
    context = StageContext(first)
    context.update(files=context.snapshot().files + [{'id': 'second', 'file_id': second,
        'state': 'pending', 'total': 0, 'completed': 0, 'failed': 0}])
    result = process_registered_files(library, MockEngine(), file_ids=[first, second],
                                      progress=FileProgress(context, library))
    assert result['processed'] == 4 and not result['failed_pages']
    assert observed and set(observed) == {('done', 'ocr_complete', 3, 3)}
    assert all(row['state'] == 'done' and row['phase'] == 'ocr_complete' for row in context.snapshot().files)
    assert (context.snapshot().completed, context.snapshot().total) == (4, 4)
