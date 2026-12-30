"""A grouped census must match the existing scope and single-document results."""
from contextlib import closing
from copy import deepcopy

import pytest

from src import chunk_index, db, editions, repo, vector_search as vs
from test_vector_search import DeterministicRaw, _add_doc, _bind, env


def _grouped(conn, ids, kind, space, filters=None):
    options = dict(index_kind=kind, space_id=space, filters=vs.validate_filters(filters)[0], library_units=0)
    collected = {}
    with vs._adopted_scope(conn):
        batch = vs._coverage_summary(conn, allowed_doc_ids=ids, per_doc=collected, **options)
        assert list(collected) == ids
        assert batch == vs._coverage_summary(conn, allowed_doc_ids=ids, **options)
        for did, item in collected.items():
            assert item == vs._coverage_summary(conn, allowed_doc_ids=[did], **options)
    merged = deepcopy(collected[ids[0]])
    for did in ids[1:]:
        vs._merge_coverage(merged, collected[did])
    assert merged == batch
    return collected


def test_grouped_chunk_counts_and_supplement_eligibility(env, monkeypatch):
    lib, service, recipe = env
    _bind(lib, service, recipe)
    full = _add_doc(lib, '完整', ['正文', '　\t'])
    partial = _add_doc(lib, '部分', ['前言正文' * 40])
    stale = _add_doc(lib, '跨度失效', ['正文'])
    replaced = _add_doc(lib, '切换采用版', ['旧正文'])
    model = chunk_index.ChunkEmbedder(service, recipe, raw=DeterministicRaw())
    chunk_index.embed_missing(lib, model)
    missing = _add_doc(lib, '待补', ['待处理', '已扫描'])
    monkeypatch.setattr(vs, 'MAX_EMBED_ACTION_IDS', 2)
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        empty = repo.create_document(conn, '空条目')
        conn.execute("""UPDATE chunk_vectors SET vec=X'00' WHERE chunk_id=(
            SELECT s.chunk_id FROM chunk_spans s JOIN pages p ON p.id=s.page_id
            WHERE p.document_id=? ORDER BY s.page_start LIMIT 1)""", (partial,))
        conn.execute("""UPDATE chunk_spans SET page_text_hash='stale' WHERE page_id IN
            (SELECT id FROM pages WHERE document_id=?)""", (stale,))
        conn.execute("UPDATE pages SET ocr_status='pending' WHERE document_id=? AND page_no=2", (missing,))
        old = conn.execute('SELECT version_uuid FROM document_versions WHERE document_id=?', (replaced,)).fetchone()
        vid = editions.new_manual(conn, replaced, '自录版', [{'text': '新正文'}])
        editions.adopt(conn, replaced, conn.execute('SELECT * FROM document_versions WHERE id=?', (vid,)).fetchone(), old[0])
        items = _grouped(conn, [full, partial, stale, replaced, missing, empty], 'chunk', model.name)
        assert items[full]['coveredPages'] == items[full]['eligiblePages'] == 1
        assert items[partial]['partialPages'] == 1 and items[partial]['partialCoverage']
        assert items[stale]['vectorUnits'] == 1 and not items[stale]['coveredPages']
        assert items[replaced]['editionOnlyDocs'] == 1 and not items[replaced]['vectorUnits']
        assert items[missing]['pendingOcrPages'] == 1 and items[missing]['embedCandidateIds'] == [missing]
        assert items[empty]['totalDocs'] == 1 and not items[empty]['eligiblePages']
        # Compare against the ordinary zero-vector aggregate's partial-index shortcut.
        _grouped(conn, [replaced, missing, empty], 'none', None)


def test_grouped_page_dates_keep_excluded_and_uncovered_distinct(env):
    lib, service, recipe = env
    _bind(lib, service, recipe)
    dates = {1: (1931, 1931, 'confirmed'), 2: (1945, 1945, 'confirmed')}
    excluded = _add_doc(lib, '跨页', ['第一版', '第二版'], page_times=dates)
    full = _add_doc(lib, '当年', ['第三版'], page_times={1: dates[1]})
    model = chunk_index.ChunkEmbedder(service, recipe, raw=DeterministicRaw())
    chunk_index.embed_missing(lib, model)
    missing = _add_doc(lib, '待补', ['第四版', '第五版'], page_times=dates)
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_status='pending' WHERE document_id=? AND page_no=2", (missing,))
        items = _grouped(conn, [excluded, full, missing], 'chunk', model.name,
                         {'timeFrom': '1931', 'timeTo': '1931', 'confirmedOnly': True})
        assert items[excluded]['timeExcludedDocs'] == items[excluded]['timeExcludedPages'] == 1
        assert not items[excluded]['embedCandidateIds'] and not items[excluded]['vectorUnits']
        assert items[full]['coveredDocs'] == 1
        assert items[missing]['embedCandidateIds'] == [missing] and not items[missing]['pendingOcrPages']


@pytest.mark.parametrize('kind', ['legacy_page', 'legacy_paused'])
def test_grouped_legacy_page_counts(env, kind):
    lib, _, _ = env
    dates = {1: (1931, 1931, 'confirmed'), 2: (1945, 1945, 'pending')}
    first = _add_doc(lib, '甲', ['上', '下'], page_times=dates)
    second = _add_doc(lib, '乙', ['缺失'])
    with closing(db.connect(lib / db.LIB_DB_NAME)) as conn, conn:
        page = conn.execute('SELECT id FROM pages WHERE document_id=? AND page_no=1', (first,)).fetchone()
        repo.set_page_vector(conn, page[0], 'legacy', 4, bytes(16), 1)
        assert _grouped(conn, [first, second], kind, 'legacy')[first]['partialCoverage']
        items = _grouped(conn, [first, second], kind, 'legacy', {'confirmedOnly': True})
        assert items[first]['coveredDocs'] == 1 and not items[second]['eligiblePages']
