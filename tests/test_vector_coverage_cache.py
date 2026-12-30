"""Desktop status may reuse counters, never a stale document or a partial result."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from gui import reader_service, vector_service
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import chunk_index, db, vector_coverage_cache as disk, vector_search as vs
from test_vector_search import DeterministicRaw, _add_doc, _bind, env


@contextmanager
def desktop(root):
    app = DesktopService(TaskManager())
    app.open(str(root))
    try:
        yield app
    finally:
        reader_service.close_monitor(app)


def restart(root, **conditions):
    vs.clear_coverage_cache()
    with desktop(root) as app:
        response = vector_service.status(app, app.generation, progressive=True, **conditions)
        while 'coverageProgress' in response:
            assert 'coverage' not in response
            response = vector_service.status(app, app.generation, progressive=True,
                                             cursor=response['cursor'], **conditions)
    return response['coverage']


@pytest.fixture
def sample(env):
    root, service, recipe = env
    _bind(root, service, recipe)
    ids = [_add_doc(root, '合成文献' + str(i), ['独立正文' + str(i)], pub_year=str(1930 + i),
                    page_times={1: (1930 + i, None, 'confirmed')}) for i in range(4)]
    model = chunk_index.ChunkEmbedder(service, recipe, raw=DeterministicRaw())
    chunk_index.embed_missing(root, model)
    return root, model, ids


@pytest.fixture
def reads(monkeypatch):
    documents = []
    original = vs._coverage_summary

    def observed(conn, **options):
        if options.get('per_doc') is not None:
            documents.extend(options['allowed_doc_ids'])
        return original(conn, **options)

    monkeypatch.setattr(vs, '_coverage_summary', observed)
    return documents


def test_first_check_in_a_new_process_only_reads_changed_documents(sample, reads):
    root, model, ids = sample
    first = restart(root)
    assert reads == ids
    # No module cache, reader monitor, cursor, or Python connection survives.
    probe = """
import json, sys
from gui import reader_service, vector_service
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import vector_search as vs, vector_coverage_cache as disk
app = DesktopService(TaskManager())
app.open(sys.argv[1])
def reject(*args, **kwargs):
    raise AssertionError('unchanged library was scanned')
vs._coverage_parts = vs._text_hash = disk._count_units = reject
print(json.dumps(vector_service.status(app, app.generation, progressive=True)['coverage']))
reader_service.close_monitor(app)
"""
    out = subprocess.check_output([sys.executable, '-B', '-c', probe, str(root)], text=True)
    assert json.loads(out) == first
    reads.clear()
    new = _add_doc(root, '新增', ['新增正文'])
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_text='校对' WHERE document_id=?", (ids[1],))
        conn.execute('DELETE FROM documents WHERE id=?', (ids[2],))
    updated = restart(root)
    assert reads == [ids[1], new]
    assert updated == vs.inspect_vector_status(root)['coverage']
    assert updated['embedCandidateIds'] == [ids[1], new]
    assert updated['totalDocs'] == 4 and updated['coveredDocs'] == 2
    reads.clear()
    chunk_index.embed_missing(root, model, doc_ids=[new])
    assert restart(root) == vs.inspect_vector_status(root)['coverage']
    assert reads == [new]
    reads.clear()
    assert restart(root)['embedCandidateIds'] == [ids[1]]
    assert not reads


def test_filtered_membership_is_live_and_page_time_is_separate(sample, reads):
    root, model, ids = sample
    assert restart(root, scope=ids[:2])['libraryVectorUnits'] == 4
    assert reads == ids[:2]
    reads.clear()
    assert restart(root)['coveredDocs'] == 4
    assert reads == ids[2:]
    reads.clear()
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE documents SET pub_year='1940' WHERE id=?", (ids[0],))
    assert restart(root, filters={'pubFrom': '1940'})['coveredDocs'] == 1
    assert not reads
    dates = {'timeFrom': '1931', 'timeTo': '1932', 'confirmedOnly': True}
    assert restart(root, filters=dates) == vs.inspect_vector_status(root, filters=dates)['coverage']
    assert reads == ids
    reads.clear()
    assert restart(root, filters=dates)['coveredDocs'] == 2
    assert restart(root)['coveredDocs'] == 4 and not reads
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE page_times SET confidence='pending' WHERE document_id=?", (ids[1],))
    assert restart(root, filters=dates)['coveredDocs'] == 1
    assert reads == [ids[1]]


def test_cancelled_batches_resume_after_restart_and_candidates_stay_sorted(sample, reads, monkeypatch):
    root, _, ids = sample
    monkeypatch.setattr(vs, '_STATUS_PAGE_BUDGET', 1)
    monkeypatch.setattr(vs, '_STATUS_SECONDS', 0)
    monkeypatch.setattr(vs, 'MAX_EMBED_ACTION_IDS', 2)
    with desktop(root) as app:
        part = vector_service.status(app, app.generation, progressive=True)
        assert part['coverageProgress'] == {'completed': 1, 'total': 4}
        assert 'coverage' not in part and reads == ids[:1]
    reads.clear()
    assert restart(root)['coveredDocs'] == 4
    assert reads == ids[1:]
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM chunk_vectors WHERE chunk_id IN (SELECT chunk_id FROM chunk_spans s '
                     'JOIN pages p ON p.id=s.page_id WHERE p.document_id<>?)', (ids[0],))
    restart(root)
    reads.clear()
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM chunk_vectors')
    summary = restart(root)
    assert reads == ids[:1]
    assert summary == vs.inspect_vector_status(root)['coverage']
    assert summary['embedCandidatesTruncated'] and summary['embedCandidateIds'] == ids[:2]


def test_cache_is_optional_local_and_cannot_reuse_corrupt_counters(sample, reads, monkeypatch):
    root, _, ids = sample
    expected = vs.inspect_vector_status(root)['coverage']
    folder = disk.runtime_paths.runtime_dir() / 'cache' / 'vector-coverage'
    assert not folder.exists()  # plain inspection and read-only agent paths
    assert restart(root) == expected
    file, = folder.glob('*.sqlite3')
    assert '独立正文'.encode() not in file.read_bytes()
    with closing(sqlite3.connect(file)) as conn, conn:
        conn.execute('UPDATE counts SET payload=zeroblob(length(payload)) WHERE doc=?', (ids[2],))
    reads.clear()
    assert restart(root) == expected
    assert reads == [ids[2]]
    file.write_bytes(b'not a database')
    assert restart(root) == expected
    reads.clear()
    assert restart(root) == expected and not reads
    monkeypatch.setattr(disk.runtime_paths, 'runtime_dir', lambda: Path(root))
    assert restart(root) == expected
    assert not (root / 'cache').exists()


def test_blank_and_pending_documents_without_index_are_reusable(env, reads):
    root, _, _ = env
    first = _add_doc(root, '有正文', ['第一页', '　'])
    second = _add_doc(root, '未识别', ['暂存'])
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_status='pending' WHERE document_id=?", (second,))
    expected = vs.inspect_vector_status(root)['coverage']
    assert expected['pendingOcrPages'] == 1 and expected['embedCandidateIds'] == [first]
    assert restart(root) == expected and reads == [first, second]
    reads.clear()
    assert restart(root) == expected and not reads
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_status='done' WHERE document_id=?", (second,))
    assert restart(root)['embedCandidateIds'] == [first, second]
    assert reads == [second]


def test_missing_change_tracker_never_reuses_old_coverage(sample):
    root, _, ids = sample
    assert restart(root)['coveredDocs'] == 4
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute('DROP TRIGGER coverage_vector_delete')
        conn.execute('DELETE FROM chunk_vectors')
    summary = restart(root)
    assert summary['libraryVectorUnits'] == 0 and summary['embedCandidateIds'] == ids


def test_only_changed_documents_are_in_progress_denominator(sample, monkeypatch, reads):
    root, _, ids = sample
    assert restart(root)['coveredDocs'] == 4
    reads.clear()
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_text='新版' WHERE document_id IN (?,?)", (ids[1], ids[3]))
    monkeypatch.setattr(vs, '_STATUS_PAGE_BUDGET', 1)
    monkeypatch.setattr(vs, '_STATUS_SECONDS', 0)
    with desktop(root) as app:
        part = vector_service.status(app, app.generation, progressive=True)
        assert part['coverageProgress'] == {'completed': 1, 'total': 2}
        assert reads == [ids[1]] and 'coverage' not in part
        done = vector_service.status(app, app.generation, progressive=True, cursor=part['cursor'])
        assert reads == ids[1::2]
        assert done['coverage'] == vs.inspect_vector_status(root)['coverage']
        assert done['coverage']['totalDocs'] == 4
