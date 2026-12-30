"""The optional matrix must be disposable and agree with the SQLite scan."""
from contextlib import closing
import gc
import hashlib
from itertools import islice
import json
import os
import threading
import zipfile

import numpy as np
import pytest

from gui.desktop_service import readonly
from src import backup, chunk_index, db, editions, library_lifecycle, reader, vector_acceleration as fast, vector_search
from src.vector_retrieval import SearchOptions
from test_vector_search import DeterministicRaw, _add_doc, _bind, env


@pytest.fixture
def library(env):
    lib, svc, recipe = env
    _bind(lib, svc, recipe)
    model = chunk_index.ChunkEmbedder(svc, recipe, raw=DeterministicRaw())
    doc = _add_doc(lib, '甲报', ['铁路筹款 上海' * 20, '铁路邮递 火车站' * 8], pub_year='1930')
    _add_doc(lib, '乙报', ['铁路筹款 上海' * 20, '上海火车通行记录'], pub_year='1931')
    chunk_index.embed_missing(lib, model)
    # _add_doc uses connection context managers that commit but do not
    # explicitly close. Release their cycles before testing Windows rename.
    gc.collect()
    return lib, model, doc


def _compare(library, *, scope=None, filters=None, accelerated=True, exact=False):
    root, model, _ = library
    with readonly(root) as conn:
        prepared = vector_search.prepare_vector_query(conn, root, '上海', scope=scope, filters=filters)
        query = model.embed_query('上海')
        info, hits = fast.ranked_candidates(conn, prepared, query, exact=exact)
        if not accelerated:
            assert hits is None and info['fallbackReason'] and info['backend'] == 'sqlite'
            return
        assert info['backend'] == 'numpy_mmap', info
        expected = sorted(vector_search._scored_vector_units(conn, prepared, query, None))
        actual = list(hits)
        assert len(actual) == info['scannedUnits'] == len(expected)
        assert [item[1:] for item in actual] == [item[1:] for item in expected]
        assert [item[0] for item in actual] == pytest.approx([item[0] for item in expected])


def _published(root):
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn:
        manifest = conn.execute('SELECT manifest_json FROM vector_index_generation').fetchone()[0]
    return root / fast.INDEX_DIR / json.loads(manifest)['name']


def test_build_status_verify_remove_and_score_parity(library):
    root, model, doc = library
    assert fast.maintain_index(root)['state'] == 'missing'
    _compare(library, accelerated=False)
    plan = fast.maintain_index(root, 'estimate')
    assert plan['spaceId'] == model.name and plan['dimension'] == 16
    assert plan['units'] > 2 and plan['requiredBytes'] > plan['units'] * 16 * 4
    assert not (root / fast.INDEX_DIR).exists()
    recorded = []
    result = fast.maintain_index(root, 'build', progress=lambda done, total: recorded.append((done, total)))
    assert result['ready'] and result['verified']
    assert recorded[-1][0] == recorded[-1][1]
    assert _published(root).stat().st_size == result['indexBytes']
    assert fast.maintain_index(root, 'verify')['verified']
    _compare(library)
    _compare(library, scope=[doc])
    _compare(library, filters={'pubFrom': '1931'})
    _compare(library, filters={'confirmedOnly': True}, accelerated=False)
    _compare(library, filters={'confirmedOnly': True}, accelerated=False, exact=True)
    old = _published(root)
    assert fast.maintain_index(root, 'remove')['state'] == 'missing'
    assert not old.exists()
    _compare(library, accelerated=False)
    _compare(library, accelerated=False, exact=True)


def test_cancelled_rebuild_keeps_old_pointer_and_never_publishes_partial_data(library):
    root, model, _ = library
    fast.maintain_index(root, 'build')
    old = _published(root)
    stop = threading.Event()
    with pytest.raises(vector_search.VectorSearchError) as exc:
        fast.maintain_index(root, 'build', cancel_event=stop, progress=lambda *_: stop.set())
    assert exc.value.code == 'cancelled'
    assert list(old.parent.iterdir()) == [old]
    assert fast.maintain_index(root, 'verify')['verified']
    with readonly(root) as conn:
        prep = vector_search.prepare_vector_query(conn, root, '上海')
        with pytest.raises(vector_search.VectorSearchError) as exc:
            fast.ranked_candidates(conn, prep, model.embed_query('上海'), stop)
        assert exc.value.code == 'cancelled'


def test_corrupt_body_same_length_and_header_produce_no_candidates(library):
    root, _, _ = library
    fast.maintain_index(root, 'build')
    path = _published(root)
    before = path.stat()
    with path.open('r+b') as stream:
        stream.seek(fast._HEADER.size + 7)
        byte = stream.read(1)[0]
        stream.seek(-1, os.SEEK_CUR)
        stream.write(bytes([byte ^ 1]))
    # Simulate silent disk damage, undetectable from size and timestamps.
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert fast.maintain_index(root, 'verify')['state'] == 'corrupt'
    _compare(library, accelerated=False)
    _compare(library, accelerated=False, exact=True)
    fast.maintain_index(root, 'build')
    _published(root).unlink()
    assert fast.maintain_index(root)['state'] == 'missing'
    _compare(library, accelerated=False)


def test_edits_additions_and_deletions_merge_even_after_reopen(library):
    root, model, doc = library
    fast.maintain_index(root, 'build')
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        page = conn.execute('SELECT * FROM pages WHERE document_id=? AND page_no=1', (doc,)).fetchone()
        reader.save_text(conn, page, '上海铁路校订', expected_version=reader.text_hash(page['ocr_text']),
                         commit_id='matrix-edit')
    assert fast.maintain_index(root)['deltaUnits'] > 0
    _compare(library)
    chunk_index.embed_missing(root, model)
    _compare(library)
    _compare(library, scope=[doc])
    fresh = _add_doc(root, '新一期', ['上海' * 40])
    chunk_index.embed_missing(root, model)
    _compare(library)
    _compare(library, scope=[fresh])
    _compare(library, scope=[fresh], exact=True)
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM chunk_vectors WHERE rowid=(SELECT min(rowid) FROM chunk_vectors)')
    _compare(library)
    _compare(library, exact=True)
    assert fast.maintain_index(root, 'verify')['deltaUnits'] > 0
    assert fast.maintain_index(root, 'build')['deltaUnits'] == 0
    _compare(library)


def test_concurrent_commit_rejects_publication(library):
    root, _, _ = library
    fast.maintain_index(root, 'build')
    old = _published(root)
    changed = False

    def mutate(done, total):
        nonlocal changed
        if not changed:
            with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
                conn.execute('UPDATE chunk_vectors SET vec=? WHERE rowid=(SELECT min(rowid) FROM chunk_vectors)',
                             (np.eye(1, 16, dtype='<f4').tobytes(),))
            changed = True

    with pytest.raises(ValueError, match='生成期间'):
        fast.maintain_index(root, 'build', progress=mutate)
    assert changed and _published(root) == old and list(old.parent.iterdir()) == [old]
    _compare(library)


def _add_original_files(root):
    # The vector fixture registers synthetic sources without writing their
    # bytes. Copy/backup verification requires matching physical originals.
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        for row in conn.execute('SELECT id,file_path FROM files'):
            data = f"synthetic-{row['id']}".encode()
            (root / row['file_path']).write_bytes(data)
            conn.execute('UPDATE files SET content_hash=? WHERE id=?', (hashlib.sha256(data).hexdigest(), row['id']))


def test_snapshot_restore_disposes_only_recognized_derived_files(library, tmp_path):
    root, _, _ = library
    _add_original_files(root)
    fast.maintain_index(root, 'build')
    old = _published(root)
    # Matching extension, prefix and length are not proof of ownership.
    other = old.with_name(old.name[:33] + 'a' * 32 + '.skv')
    other.write_bytes(b'x' * old.stat().st_size)
    snapshot = backup.backup(root, out_dir=tmp_path / 'snapshots')['snapshot']
    with zipfile.ZipFile(snapshot) as archive:
        assert not any(fast.INDEX_DIR in name for name in archive.namelist())
    backup.restore(root, snapshot, pre_backup=False)
    assert fast.maintain_index(root)['state'] == 'missing'
    assert not old.exists() and other.read_bytes().startswith(b'x')
    _compare(library, accelerated=False)


@pytest.mark.parametrize('operation', ['copy', 'migrate'])
def test_library_transfer_excludes_derived_matrix(library, tmp_path, operation):
    root, model, _ = library
    _add_original_files(root)
    fast.maintain_index(root, 'build')
    old = _published(root)
    note = old.with_name('保留的其他文件.txt')
    note.write_text('注记', encoding='utf-8')
    target = tmp_path / '副本'
    args, _ = library_lifecycle.preview(operation, root, {'destination': str(target)})
    result = library_lifecycle.execute(operation, root, args, check=lambda: None, committing=lambda: None)
    assert not (target / fast.INDEX_DIR / old.name).exists()
    assert not fast.maintain_index(target)['ready']
    _compare((target, model, None), accelerated=False)
    if operation == 'migrate':
        assert not root.exists() and result['residue'] is None, result
        assert (target / fast.INDEX_DIR / note.name).read_text(encoding='utf-8') == '注记'
    else:
        assert old.is_file()
        _compare(library)


def test_malformed_manifest_cannot_read_or_delete_unrelated_files(library):
    root, model, _ = library
    fast.maintain_index(root, 'build')
    original = root / 'storage' / 'other.bin'
    original.write_bytes(b'keep')
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE vector_index_generation SET manifest_json=json_set(manifest_json,'$.name',?)",
                     ('../storage/other.bin',))
    assert fast.maintain_index(root, 'verify')['state'] == 'corrupt'
    _compare(library, accelerated=False)
    fast.maintain_index(root, 'remove', space_id=model.name)
    assert original.read_bytes() == b'keep'


def test_very_narrow_filter_and_unrelated_space(library):
    root, model, _ = library
    _add_doc(root, '追加长卷', ['交通' * 4000])
    small = _add_doc(root, '短讯', ['临时车次'])
    chunk_index.embed_missing(root, model)
    fast.maintain_index(root, 'build')
    _compare(library, scope=[small])
    _compare(library, scope=[small], exact=True)
    # Publishing a different model space must not age the first space.
    other = dict(model.business, text_chunking=dict(mode='custom', size=70, overlap=5))
    alt = chunk_index.ChunkEmbedder(model.service, other, raw=DeterministicRaw())
    chunk_index.embed_missing(root, alt, doc_ids=[small])
    assert fast.maintain_index(root, 'build', space_id=alt.name)['ready']
    assert fast.maintain_index(root, 'verify', space_id=model.name)['verified']
    _compare(library)


def test_nonunit_vectors_are_normalized_including_ties_and_scoped_queries(library):
    root, _, doc = library
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        for i, row in enumerate(conn.execute('SELECT rowid, vec FROM chunk_vectors ORDER BY rowid')):
            scaled = np.frombuffer(row['vec'], dtype='<f4') * (4 if i % 2 else 0.25)
            conn.execute('UPDATE chunk_vectors SET vec=? WHERE rowid=?', (scaled.tobytes(), row['rowid']))
    assert fast.maintain_index(root, 'build')['ready']
    _compare(library)
    _compare(library, scope=[doc])
    _compare(library, exact=True)
    _compare(library, scope=[doc], exact=True)


def test_complete_census_avoids_dedicated_hit_coverage_scan_only_for_same_scope(library, monkeypatch):
    from src.catalogue_status import PageStatus
    root, model, _ = library
    calls = []
    original = PageStatus.vector_counts

    def count_calls(self, *args, **kwargs):
        calls.append(True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(PageStatus, 'vector_counts', count_calls)
    with readonly(root) as conn:
        conn.execute('BEGIN')
        vector_search.inspect_vector_status(root, conn=conn, db_epoch='complete')
        query = model.embed_query('上海')

        def rank(epoch):
            prepared = vector_search.prepare_vector_query(conn, root, '上海', db_epoch=epoch, query_preflight=True)
            return vector_search.scan_ranked_documents(conn, prepared, query, rank_by='passage')['rankedDocs']

        warm = rank('complete')
        assert not calls and all(row['document']['vectorComplete'] for row in warm)
        assert rank('later') == warm
        assert calls == [True]


def test_library_unit_count_uses_only_the_unchanged_generation(library):
    root, model, _ = library
    with readonly(root) as conn:
        assert fast.published_unit_count(conn, model.name) is None
        count = vector_search._library_vector_units(conn, 'chunk', model.name)
    assert fast.maintain_index(root, 'build')['units'] == count
    with readonly(root) as conn:
        assert fast.published_unit_count(conn, model.name) == count
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("DELETE FROM chunk_vectors WHERE rowid=(SELECT min(rowid) FROM chunk_vectors)")
    with readonly(root) as conn:
        assert fast.published_unit_count(conn, model.name) is None
        assert vector_search._library_vector_units(conn, 'chunk', model.name) == count - 1


def test_fast_passage_contract_and_exact_fallback_after_index_damage(library):
    root, model, _ = library
    query = model.embed_query('上海')
    with readonly(root) as conn:
        prepared = vector_search.prepare_vector_query(conn, root, '上海')
        baseline = vector_search.scan_ranked_documents(
            conn, prepared, query, rank_by='passage', options=SearchOptions(mode='exact'))
        assert baseline['indexBackend'] == 'sqlite'
    fast.maintain_index(root, 'build')
    with readonly(root) as conn:
        prepared = vector_search.prepare_vector_query(conn, root, '上海')

        def rank(mode):
            return vector_search.scan_ranked_documents(
                conn, prepared, query, rank_by='passage', options=SearchOptions(mode=mode))

        exact = rank('exact')
        quick = rank('fast')
        assert exact['searchMode'] == 'exact' and exact['indexBackend'] == 'numpy_mmap'
        assert baseline['rankedDocs'] == exact['rankedDocs']
        assert baseline['passageGroups'] == exact['passageGroups']
        assert quick['searchMode'] == 'fast' and quick['indexBackend'] == 'numpy_mmap'
        assert quick['rankedDocs'] == exact['rankedDocs'] and quick['rankedDocs']
        assert quick['passageGroups'] == exact['passageGroups']
        _published(root).write_bytes(b'truncated')
        fallback = rank('fast')
        assert fallback['requestedMode'] == 'fast' and fallback['searchMode'] == 'exact'
        assert fallback['fallbackReason'] and fallback['indexBackend'] == 'sqlite'
        assert fallback['rankedDocs'] == exact['rankedDocs']
        assert rank('exact')['indexBackend'] == 'sqlite'
    assert model.raw_provider.query_calls == ['上海']


def test_insufficient_space_cannot_replace_a_verified_index(library, monkeypatch):
    root, _, _ = library
    fast.maintain_index(root, 'build')
    old = _published(root)
    original = fast.capacity.plan_space

    def no_room(*args):
        plan = original(*args)
        plan[0].update(free_bytes=0, enough=False)
        return plan

    monkeypatch.setattr(fast.capacity, 'plan_space', no_room)
    with pytest.raises(OSError, match='空间不足'):
        fast.maintain_index(root, 'build')
    assert list(old.parent.iterdir()) == [old]
    _compare(library)


def test_cold_read_verifies_bytes_once_and_warm_reads_do_not_rehash(library, monkeypatch):
    root, _, _ = library
    fast.maintain_index(root, 'build')
    fast.clear_verification_cache()
    verified_bytes = []
    verify = fast._verify

    def observe(stream, info, cancel, **kw):
        verify(stream, info, cancel, **kw)
        verified_bytes.append(stream.tell())

    monkeypatch.setattr(fast, '_verify', observe)
    _compare(library)
    _compare(library)
    assert verified_bytes == [_published(root).stat().st_size, fast._HEADER.size]


def test_same_key_vector_replacement_changes_order_and_is_only_counted_once(library):
    root, model, _ = library
    fast.maintain_index(root, 'build')
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        cid = conn.execute('SELECT chunk_id FROM chunk_vectors LIMIT 1').fetchone()[0]
        for factor in (-1, 1):
            conn.execute('UPDATE chunk_vectors SET vec=? WHERE chunk_id=?',
                         ((model.embed_query('上海') * factor).astype('<f4').tobytes(), cid))
    assert fast.maintain_index(root)['deltaUnits'] == 1
    _compare(library)
    with readonly(root) as conn:
        prepared = vector_search.prepare_vector_query(conn, root, '上海')
        info, hits = fast.ranked_candidates(conn, prepared, model.embed_query('上海'))
        assert info['deltaUnits'] == 1
        assert next(hits)[-1] == cid


def test_overflow_and_missing_ledger_require_rebuild(library):
    root, model, _ = library
    fast.maintain_index(root, 'build')
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute('UPDATE chunk_vectors SET vec=vec')
        conn.execute('DELETE FROM vector_index_delta')
    _compare(library, accelerated=False)
    fast.maintain_index(root, 'build')
    _add_doc(root, '大批新增', ['上海' * 19000])
    chunk_index.embed_missing(root, model)
    with readonly(root) as conn:
        assert [row[0] for row in conn.execute('SELECT chunk_id FROM vector_index_delta')] == ['']
    assert fast.maintain_index(root)['state'] == 'stale'
    _compare(library, accelerated=False)
    fast.maintain_index(root, 'build')
    _compare(library)


def test_adoption_forces_exact_scan_until_rebuilt(library):
    root, _, doc = library
    fast.maintain_index(root, 'build')
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        prior = conn.execute('SELECT version_uuid FROM document_versions WHERE document_id=?', (doc,)).fetchone()
        vid = editions.new_manual(conn, doc, '替换采用版', [{'text': '新版正文', 'label': '新版'}])
        current = conn.execute('SELECT * FROM document_versions WHERE id=?', (vid,)).fetchone()
        editions.adopt(conn, doc, current, prior[0])
    _compare(library, accelerated=False)
    fast.maintain_index(root, 'build')
    _compare(library)


@pytest.mark.parametrize('distribution', ['random', 'mixed-ties', 'all-tied'])
def test_partial_order_matches_full_stable_sort_including_tail(distribution):
    rng = np.random.default_rng(892)
    for size in (0, 1, 100, 255, 256, 257, 500, 2055, 10000):
        values = rng.standard_normal(size)
        if distribution == 'mixed-ties':
            values = np.round(values, 1)
        elif distribution == 'all-tied':
            values.fill(1.0)
        expected = np.argsort(-values, kind='stable').tolist()
        order = fast._ordered_positions(values)
        assert list(islice(order, 256)) == expected[:256]
        assert list(islice(order, 100)) == expected[256:356]
        assert list(order) == expected[356:]


def test_tail_is_not_sorted_until_requested_and_can_be_cancelled(monkeypatch):
    values = np.arange(4096, dtype='f8')
    cancel = threading.Event()
    original = np.argsort
    lengths = []

    def observe(array, **kwargs):
        lengths.append(len(array))
        return original(array, **kwargs)

    monkeypatch.setattr(np, 'argsort', observe)
    order = fast._ordered_positions(values, cancel)
    assert list(islice(order, 256)) == list(range(4095, 3839, -1))
    assert max(lengths) <= 256
    cancel.set()
    with pytest.raises(vector_search.VectorSearchError) as exc:
        next(order)
    assert exc.value.code == 'cancelled' and max(lengths) <= 256


def test_fast_ranking_refills_past_256_stale_tied_hits_without_rescoring(env, monkeypatch):
    root, svc, recipe = env
    recipe['text_chunking'].update(size=40, overlap=0)
    _bind(root, svc, recipe)
    model = chunk_index.ChunkEmbedder(svc, recipe, raw=DeterministicRaw())
    _add_doc(root, '合成报刊', ['铁路' * (20 * 320)])
    chunk_index.embed_missing(root, model)
    with closing(db.connect(root / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE chunk_spans SET page_text_hash='stale' WHERE page_start < ?", (264 * 40,))
    assert fast.maintain_index(root, 'build')['units'] == 320
    with readonly(root) as conn:
        prepared = vector_search.prepare_vector_query(conn, root, '铁路')
        query = model.embed_query('铁路')
        exact = vector_search.scan_ranked_documents(conn, prepared, query, rank_by='passage', max_docs=50)
        calls = []
        original = fast._score_file

        def score(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        monkeypatch.setattr(fast, '_score_file', score)
        quick = vector_search.scan_ranked_documents(conn, prepared, query, rank_by='passage', max_docs=50,
                                                    options=SearchOptions(mode='fast'))
    assert calls == [1] and quick['searchMode'] == 'fast'
    assert quick['rankedDocs'] == exact['rankedDocs']
    starts = [row['bestPassage']['spans'][0]['ranges'][0]['start'] for row in quick['rankedDocs']]
    assert starts == [n * 40 for n in range(264, 314)]


def test_exact_mmap_rechecks_all_vectors_without_fast_shortlist(library, monkeypatch):
    root, model, _ = library
    _add_doc(root, '增量前长卷', ['上海' * 5400])
    chunk_index.embed_missing(root, model)
    fast.maintain_index(root, 'build')
    _add_doc(root, '新一期', ['上海' * 40])
    chunk_index.embed_missing(root, model)
    with readonly(root) as conn:
        prepared = vector_search.prepare_vector_query(conn, root, '上海')
        query = model.embed_query('上海')
        expected = sorted(vector_search._scored_vector_units(conn, prepared, query, None))
        assert len(expected) > 256
        _, quick = fast.ranked_candidates(conn, prepared, query)
        list(islice(quick, 20))

        calls = []
        original = vector_search._scores

        def checked(matrix, vector):
            assert matrix.dtype == np.dtype('<f4')
            calls.append(len(matrix))
            return original(matrix, vector)

        monkeypatch.setattr(vector_search, '_scores', checked)
        monkeypatch.setattr(fast, '_ordered_positions', lambda *_: pytest.fail('used quick prefix'))
        info, complete = fast.ranked_candidates(conn, prepared, query, exact=True)
        assert info['backend'] == 'numpy_mmap' and info['deltaUnits'] > 0
        assert sum(calls) == info['scannedUnits'] == len(expected)
        actual = list(complete)
        assert [k[1:] for k in actual] == [k[1:] for k in expected]
        assert [k[0] for k in actual] == pytest.approx([k[0] for k in expected])


def test_cancel_mid_exact_mmap_releases_the_windows_file(library, monkeypatch):
    root, model, _ = library
    fast.maintain_index(root, 'build')
    old = _published(root)
    cancel = threading.Event()
    original = vector_search._scores

    def interrupt(matrix, query):
        result = original(matrix, query)
        cancel.set()
        return result

    monkeypatch.setattr(vector_search, '_scores', interrupt)
    monkeypatch.setattr(vector_search, 'SCAN_BATCH_SIZE', 2)
    with readonly(root) as conn:
        prepared = vector_search.prepare_vector_query(conn, root, '上海')
        with pytest.raises(vector_search.VectorSearchError) as exc:
            fast.ranked_candidates(conn, prepared, model.embed_query('上海'), cancel, exact=True)
        assert exc.value.code == 'cancelled'
    assert fast.maintain_index(root, 'remove')['pendingCleanup'] == 0
    assert not old.exists()
