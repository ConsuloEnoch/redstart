"""Tests for document-ranked vector retrieval core (src/vector_search.py)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import ssl
import threading
import numpy as np
import pytest
import requests

from src import chunk_index, repo
from src.business_pipeline import bind_index
from src.db import LIB_DB_NAME, connect, init_library
from src.model_access.services import save_service, service_capabilities
from src.textnorm import prepare_for_index
from src.vector_search import (
    VectorQuerySession,
    VectorSearchError,
    encode_query_vector,
    fetch_document_passages,
    inspect_vector_status,
    prepare_vector_query,
    scan_ranked_documents,
    search_documents,
)


class DeterministicRaw:
    """Deterministic unit-vector embedder with call counting for offline tests."""

    def __init__(self, dim: int = 16, *, mapping: dict[str, list[float]] | None = None):
        self.dim = dim
        self.mapping = mapping or {}
        self.query_calls: list[str] = []
        self.passage_calls: list[list[str]] = []
        self._control = None

    def set_control(self, callback):
        self._control = callback

    def _vec(self, text: str) -> np.ndarray:
        for needle, values in self.mapping.items():
            if needle in text:
                arr = np.asarray(values, dtype=np.float32)
                return arr / np.linalg.norm(arr)
        vec = np.zeros(self.dim, dtype=np.float32)
        for ch in text:
            vec[ord(ch) % self.dim] += 1.0
        n = float(np.linalg.norm(vec))
        return vec / n if n > 0 else np.eye(1, self.dim, dtype=np.float32)[0]

    def raw(self, texts, query: bool = False):
        if query:
            self.query_calls.extend(texts)
        else:
            self.passage_calls.append(list(texts))
        return np.stack([self._vec(t) for t in texts], axis=0)

    def close(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    lib = tmp_path / 'lib'
    conn, _ = init_library(lib)
    conn.close()
    svc = save_service({
        'id': 'emb-test',
        'name': 'Test Embedder',
        'type': 'embedding',
        'provider': 'custom',
        'protocol': 'openai-compatible',
        'model': 'test-emb-v1',
        'base_url': 'http://127.0.0.1:9999/v1',
        'enabled': True,
        'capabilities': {'max_input_tokens': 512},
    })
    svc['capabilities'] = service_capabilities(svc)
    business = {
        'dimension': 16,
        'max_input_tokens': 512,
        'text_chunking': {'mode': 'custom', 'size': 40, 'overlap': 5},
    }
    return lib, svc, business


def _bind(lib, svc, business):
    snapshot = {
        'config': {
            'parser': {'enabled': False, 'model_id': None},
            'embedding': {'enabled': True, 'model_id': svc['id'], **business},
        },
        'services': {'embedding': svc},
    }
    with connect(lib / LIB_DB_NAME) as conn:
        bind_index(conn, snapshot)


def _add_doc(lib, title: str, pages: list[str], *, pub_year: str | None = None,
             doc_type: str | None = None, tag: str | None = None, isbn: str | None = None,
             page_times: dict[int, tuple[int, int | None, str]] | None = None,
             page_labels: dict[int, str] | None = None, separate_files: bool = False) -> int:
    with connect(lib / LIB_DB_NAME) as conn, conn:
        doc_id = repo.create_document(conn, title)
        meta = {'author': '编者'}
        if doc_type:
            meta['doc_type'] = doc_type
        if pub_year is not None:
            meta['pub_year'] = pub_year
        if isbn:
            meta['isbn'] = isbn
        repo.apply_meta(conn, doc_id, meta, 'manual')
        shared_fid = None
        if not separate_files:
            shared_fid = repo.add_file(conn, doc_id, 'source', f'storage/{doc_id}.txt', '.txt', f'hash-{doc_id}')
        for idx, text in enumerate(pages, 1):
            fid = (
                repo.add_file(conn, doc_id, 'source', f'storage/{doc_id}_{idx}.txt', '.txt', f'hash-{doc_id}-{idx}')
                if separate_files else shared_fid
            )
            repo.ensure_page_placeholder(conn, doc_id, idx, fid)
            pid = conn.execute('SELECT id FROM pages WHERE document_id=? AND page_no=?', (doc_id, idx)).fetchone()[0]
            norm, seg = prepare_for_index(text)
            repo.fill_page(conn, pid, text=text, norm=norm, seg=seg, engine='test', conf=1.0)
        repo.update_document_status(conn, doc_id)
        if tag:
            repo.add_tag(conn, doc_id, tag)
        if page_times:
            for pno, (y1, y2, conf) in page_times.items():
                conn.execute(
                    'INSERT INTO page_times(document_id,scan_page_no,year_int,year_end_int,confidence) VALUES(?,?,?,?,?)',
                    (doc_id, pno, y1, y2, conf),
                )
        if page_labels:
            for pno, label in page_labels.items():
                conn.execute(
                    'INSERT INTO page_labels(document_id,scan_page_no,book_page_label) VALUES(?,?,?)',
                    (doc_id, pno, label),
                )
        return doc_id


def test_document_ranking_prevents_one_book_monopolizing_top_20(env):
    lib, svc, business = env
    raw = DeterministicRaw(16, mapping={
        '铁路垄断': [1.0, 0.0] + [0.0] * 14,
        '铁路次优': [0.8, 0.6] + [0.0] * 14,
        '铁路问题': [1.0, 0.0] + [0.0] * 14,
    })
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)

    # Doc A has 80+ high-scoring chunks; Doc B has only 1 chunk.
    doc_a = _add_doc(lib, '长篇铁路全集', [f'铁路垄断材料第{i}条，详述铁道建设与经费。' * 2 for i in range(45)], pub_year='1935')
    doc_b = _add_doc(lib, '单页铁路史料', ['铁路次优记录，简述沪宁铁路筹款。'], pub_year='1936', page_labels={1: '页 12'})
    chunk_index.embed_missing(lib, embedder)

    result = search_documents(lib, '铁路问题', limit=20, embedder=embedder)
    assert result['total'] == 2
    assert [row['docId'] for row in result['rows']] == [doc_a, doc_b]
    assert len(raw.query_calls) == 1
    assert result['rows'][0]['passageCount'] >= 45
    assert result['rows'][1]['bestPassage']['bookPageLabel'] == '页 12'
    assert result['rows'][1]['bestPassage']['spans'][0]['ranges']


def test_vector_metadata_and_custom_conditions_narrow_before_egress(env):
    from src import catalogue_fields
    lib, svc, business = env
    raw = DeterministicRaw()
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)
    first = _add_doc(lib, '合成金融公報', ['春季财政金融'])
    other = _add_doc(lib, '合成金融公报乙', ['秋季财政金融'])
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        repo.apply_meta(conn, first, {"author": "合成編者", "source_archive": "上海档案馆",
                                     "identifier": "档 1", "publisher": "中华", "pub_place": "上海"}, "manual")
        key = catalogue_fields.save_definition(conn, {"name": "卷次", "kind": "number"})
        catalogue_fields.set_values(conn, first, {key: "3"})
    chunk_index.embed_missing(lib, embedder)
    filters = dict(title="公报", author="编者", archive="上海", identifier="档 1",
                   publisher="中華", pub_place="上海",
                   customConditions=[dict(fieldId=key, op="range", min="2", max="4")])
    result = search_documents(lib, '金融', filters=filters, embedder=embedder)
    assert [row["docId"] for row in result["rows"]] == [first]
    assert search_documents(lib, '金融', filters=filters, scope=[other], embedder=embedder)["rows"] == []
    with pytest.raises(VectorSearchError, match="字段"):
        search_documents(lib, '金融', filters={"customConditions":[{"fieldId":"absent"}]}, embedder=embedder)
    assert raw.query_calls == ["金融"]


def test_zero_norm_stored_chunk_is_not_a_valid_match(env):
    lib, svc, business = env
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=DeterministicRaw())
    _bind(lib, svc, business)
    _add_doc(lib, '样本', ['财政金融'])
    chunk_index.embed_missing(lib, embedder)
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE chunk_vectors SET vec=zeroblob(dim*4)")
    with pytest.raises(VectorSearchError, match="零向量"):
        search_documents(lib, '金融', embedder=embedder)


def test_filters_scope_empty_unknown_year_cross_page_time_and_ties(env):
    lib, svc, business = env
    vec_same = [1.0, 0.0] + [0.0] * 14
    raw = DeterministicRaw(16, mapping={
        '金融': vec_same,
        '查金融': vec_same,
    })
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)

    # Cross-page doc: page 1 is 1931 confirmed, page 2 is 1945 pending -> chunk spanning 1 & 2 fails year=1930-1935
    d1 = _add_doc(
        lib, '跨页金融卷',
        ['金融第一页正文内容' * 3, '金融第二页正文内容' * 3],
        pub_year='1935', doc_type='档案', tag='经济',
        page_times={1: (1931, 1931, 'confirmed'), 2: (1945, 1945, 'pending')},
    )
    # Tie docs: same score, unknown pub_year on d3
    d2 = _add_doc(
        lib, '金融同分甲', ['金融单一页记录。'],
        pub_year='1932', doc_type='档案', tag='经济',
        page_times={1: (1932, 1932, 'confirmed')},
    )
    d3 = _add_doc(
        lib, '金融同分乙', ['金融单一页记录。'],
        pub_year=None, doc_type='档案', tag='经济',
        page_times={1: (1932, 1932, 'confirmed')},
    )
    chunk_index.embed_missing(lib, embedder)

    # 1. Explicit empty scope -> 0 results and 0 model calls
    empty_res = search_documents(lib, '查金融', scope=[], embedder=embedder)
    assert empty_res['rows'] == []
    assert empty_res['emptyReason'] == 'scope_empty'
    assert len(raw.query_calls) == 0

    # 2. unknownYearOnly selects only d3
    unk_res = search_documents(lib, '查金融', filters={'unknownYearOnly': True}, embedder=embedder)
    assert [row['docId'] for row in unk_res['rows']] == [d3]
    assert len(raw.query_calls) == 1

    # 3. Cross-page time + confirmedOnly excludes cross-page chunk spanning page 2 (1945/pending)
    # Note: page 1 itself might have a non-spanning chunk inside page 1; verify returned spans all match 1930-1935 confirmed.
    time_res = search_documents(
        lib, '查金融',
        filters={'timeFrom': '1930', 'timeTo': '1935', 'confirmedOnly': True, 'docType': '档案', 'tag': '经济'},
        embedder=embedder,
    )
    for row in time_res['rows']:
        for span in row['bestPassage']['spans']:
            assert not (row['docId'] == d1 and span['pageNo'] == 2)

    # 4. Tie breaking between d2 and d3 is deterministic by doc_id ascending
    tie_res = search_documents(lib, '查金融', scope=[d3, d2], embedder=embedder)
    assert [row['docId'] for row in tie_res['rows']] == [d2, d3]


def test_stale_top_chunk_falls_back_to_next_valid_chunk_and_passage_pagination(env):
    lib, svc, business = env
    raw = DeterministicRaw(16, mapping={
        '高分首段': [1.0, 0.0] + [0.0] * 14,
        '次优有效': [0.8, 0.6] + [0.0] * 14,
        '目标查询': [1.0, 0.0] + [0.0] * 14,
    })
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)

    # Create doc with separate files so chunks don't span across pages
    did = _add_doc(
        lib, '部分失效测试书',
        ['高分首段内容甲。', '次优有效内容乙。' * 12],
        pub_year='1930', separate_files=True,
    )
    chunk_index.embed_missing(lib, embedder)

    # Simulate a hash drift on page 1's chunk_span without changing chunk state (defense in depth)
    with connect(lib / LIB_DB_NAME) as conn, conn:
        p1_id = conn.execute('SELECT id FROM pages WHERE document_id=? AND page_no=1', (did,)).fetchone()[0]
        conn.execute("UPDATE chunk_spans SET page_text_hash='deadbeef' WHERE page_id=?", (p1_id,))

    with connect(lib / LIB_DB_NAME) as conn:
        prepared = prepare_vector_query(conn, lib, '目标查询', db_epoch='ep1')
    q_vec, encode_ms = encode_query_vector(prepared, embedder=embedder)
    with connect(lib / LIB_DB_NAME) as conn:
        scanned = scan_ranked_documents(conn, prepared, q_vec)
        assert len(scanned['rankedDocs']) == 1
        assert scanned['rankedDocs'][0]['docId'] == did
        assert scanned['rankedDocs'][0]['bestPassage']['pageNo'] == 2

        session = VectorQuerySession(
            query_id='q1', generation='g1', query='目标查询', db_epoch='ep1',
            library_uuid=prepared.library_uuid, index_kind='chunk',
            space_id=prepared.space_id, dimension=16,
            filters=prepared.filters, scope=None, allowed_doc_ids=None,
            service_info=prepared.status['service'], coverage=prepared.status['coverage'],
            query_vector=q_vec, ranked_docs=scanned['rankedDocs'],
            matched_docs_total=scanned['matchedDocsTotal'], scanned_units=scanned['scannedUnits'],
            encode_ms=encode_ms, scan_ms=scanned['scanMs'],
        )
        page1 = fetch_document_passages(conn, session, did, offset=0, limit=2, current_epoch='ep1')
        assert page1['stale'] is False
        assert len(page1['passages']) == 2
        assert all(p['pageNo'] == 2 for p in page1['passages'])
        # CORE-VECTOR-003: epoch drift refuses mixed-snapshot pagination instead of skipping rows
        with pytest.raises(VectorSearchError) as exc_stale:
            fetch_document_passages(conn, session, did, offset=2, limit=2, current_epoch='ep2')
        assert exc_stale.value.code == 'session_stale'
        # Out-of-result doc_id is also rejected
        with pytest.raises(VectorSearchError) as exc_out:
            fetch_document_passages(conn, session, did + 999, offset=0, limit=2, current_epoch='ep1')
        assert exc_out.value.code == 'invalid_filter'


def test_legacy_paused_and_legacy_compatible_and_budget_and_mismatch(env):
    lib, svc, business = env
    # 1. Empty library -> no_index
    status0 = inspect_vector_status(lib)
    assert status0['state'] == 'no_index'

    # 2. Insert legacy page_vectors for local bge-small-zh-v1.5 -> legacy_paused
    did = _add_doc(lib, '旧库文献', ['旧索引测试正文内容'])
    with connect(lib / LIB_DB_NAME) as conn, conn:
        pid = conn.execute('SELECT id FROM pages WHERE document_id=?', (did,)).fetchone()[0]
        vec = np.ones(4, dtype='<f4')
        vec /= np.linalg.norm(vec)
        repo.set_page_vector(conn, pid, 'bge-small-zh-v1.5', 4, vec.tobytes(), 9)
    status_legacy = inspect_vector_status(lib)
    assert status_legacy['state'] == 'legacy_paused'
    assert status_legacy['indexKind'] == 'legacy_paused'

    # 3. Bind chunk index and embed, then test query_too_long & service_mismatch
    raw = DeterministicRaw(16)
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)
    chunk_index.embed_missing(lib, embedder)

    with connect(lib / LIB_DB_NAME) as conn:
        with pytest.raises(VectorSearchError) as exc_empty:
            prepare_vector_query(conn, lib, '   ')
        assert exc_empty.value.code == 'empty_query'

        with pytest.raises(VectorSearchError) as exc_long:
            prepare_vector_query(conn, lib, '史料' * 200)
        assert exc_long.value.code == 'query_too_long'

        with pytest.raises(VectorSearchError) as exc_mismatch:
            prepare_vector_query(conn, lib, '正常查询', expected_space_id='space-v3:wrong')
        assert exc_mismatch.value.code == 'service_mismatch'

    assert len(raw.query_calls) == 0


def test_cancellation_stops_before_encoding_and_during_scan(env):
    lib, svc, business = env
    raw = DeterministicRaw(16)
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)
    _add_doc(lib, '取消测试', ['取消测试文本内容'])
    chunk_index.embed_missing(lib, embedder)

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(VectorSearchError) as exc:
        search_documents(lib, '取消测试', embedder=embedder, cancel_event=cancel)
    assert exc.value.code == 'cancelled'
    assert len(raw.query_calls) == 0


def test_standalone_vector_cancels_during_precheck_before_query_encoding(env, monkeypatch):
    from src import vector_search
    lib, svc, business = env
    raw = DeterministicRaw()
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    cancelled = threading.Event()
    def slow_precheck(conn, *args, **kwargs):
        cancelled.set()
        conn.execute("""WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<100000)
                        SELECT sum(i) FROM n""").fetchone()
        pytest.fail('pre-check scan was not interrupted')
    monkeypatch.setattr(vector_search, 'prepare_vector_query', slow_precheck)
    with pytest.raises(VectorSearchError) as result:
        search_documents(lib, '取消测试', embedder=embedder, cancel_event=cancelled)
    assert result.value.code == 'cancelled' and not raw.query_calls


def test_partial_page_coverage_not_counted_as_full_and_stays_embed_candidate(env):
    """CORE-VECTOR-004: A page with only partial span coverage is not counted as covered."""
    lib, svc, business = env
    raw = DeterministicRaw(16)
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)

    # 2-page single-file doc so chunks span across page 1 and page 2
    p1 = '第一页史料正文甲乙丙丁戊己庚辛壬癸' * 4
    p2 = '第二页史料正文子丑寅卯辰巳午未申酉' * 4
    did = _add_doc(lib, '部分覆盖验证书', [p1, p2], pub_year='1935')
    chunk_index.embed_missing(lib, embedder)

    # Simulate partial invalidation on page 2 (delete one chunk covering part of page 2)
    with connect(lib / LIB_DB_NAME) as conn, conn:
        p2_id = conn.execute('SELECT id FROM pages WHERE document_id=? AND page_no=2', (did,)).fetchone()[0]
        p2_chunks = [
            row[0]
            for row in conn.execute(
                'SELECT DISTINCT chunk_id FROM chunk_spans WHERE page_id=? ORDER BY chunk_id',
                (p2_id,),
            ).fetchall()
        ]
        assert len(p2_chunks) >= 2
        conn.execute('DELETE FROM text_chunks WHERE id=?', (p2_chunks[-1],))

    status = inspect_vector_status(lib)
    cov = status['coverage']
    assert cov['eligiblePages'] == 2
    assert cov['coveredPages'] == 1
    assert cov['partialPages'] == 1
    assert cov['partialCoverage'] is True
    assert cov['coveredDocs'] == 0
    assert cov['uncoveredDocs'] == 1
    assert did in cov['embedCandidateIds']


def test_legacy_page_response_is_bounded_well_under_4mib_ipc_limit(env, monkeypatch):
    """CORE-VECTOR-005: Legacy page_vectors results bound text/snippet to avoid >4 MiB IPC failure."""
    lib, _svc, _business = env
    from src import config as cfg_mod, processing as proc_mod

    legacy_emb = {
        'deployment': 'cloud',
        'adapter': 'openai-compatible',
        'provider': 'custom',
        'model': 'legacy-cloud-v1',
        'dim': 8,
        'max_tokens': 512,
    }
    legacy_space = proc_mod.vector_space(legacy_emb)
    monkeypatch.setattr(cfg_mod, 'load_config', lambda _library=None: {'processing': {'profile': 'legacy-cloud'}})
    monkeypatch.setattr(
        proc_mod,
        'resolve_profile',
        lambda library=None: {'id': 'legacy-cloud', 'name': 'Legacy Cloud', 'embedding': legacy_emb},
    )
    vec = np.ones(8, dtype='<f4')
    vec /= np.linalg.norm(vec)
    vec_bytes = vec.tobytes()

    big_text = '民国史料长正文段落测试内容。' * 6000  # ~84,000 chars per page
    for i in range(20):
        did = _add_doc(lib, f'旧页级长书{i}', [big_text], pub_year='1935')
        with connect(lib / LIB_DB_NAME) as conn, conn:
            pid = conn.execute('SELECT id FROM pages WHERE document_id=?', (did,)).fetchone()[0]
            repo.set_page_vector(conn, pid, legacy_space, 8, vec_bytes, len(big_text))

    class LegacyEmbedder:
        def embed_query(self, text: str):
            return vec

        def close(self):
            pass

    res = search_documents(lib, '民国史料', limit=20, embedder=LegacyEmbedder())
    assert len(res['rows']) == 20
    payload_bytes = len(json.dumps(res, ensure_ascii=False).encode('utf-8'))
    assert payload_bytes < 512 * 1024  # far below the 4 MiB Electron IPC cap
    for row in res['rows']:
        assert len(row['bestPassage']['text']) <= 241
        assert len(row['bestPassage']['snippet']) <= 241


def test_tied_chunks_representative_matches_first_expanded_passage(env):
    """CORE-VECTOR-006: When chunks have identical scores, bestPassage matches passage[0] by page/offset."""
    lib, svc, business = env
    vec_same = [1.0, 0.0] + [0.0] * 14
    raw = DeterministicRaw(16, mapping={'同分': vec_same, '查同分': vec_same})
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)

    pages = [f'同分史料记录内容文本。' for _ in range(16)]
    did = _add_doc(lib, '十六页同分书', pages, pub_year='1935', separate_files=True)
    chunk_index.embed_missing(lib, embedder)

    with connect(lib / LIB_DB_NAME) as conn:
        prepared = prepare_vector_query(conn, lib, '查同分', db_epoch='ep1')
    q_vec, encode_ms = encode_query_vector(prepared, embedder=embedder)
    with connect(lib / LIB_DB_NAME) as conn:
        scanned = scan_ranked_documents(conn, prepared, q_vec)
        assert len(scanned['rankedDocs']) == 1
        best = scanned['rankedDocs'][0]['bestPassage']
        assert best['pageNo'] == 1

        session = VectorQuerySession(
            query_id='q-tie', generation='g1', query='查同分', db_epoch='ep1',
            library_uuid=prepared.library_uuid, index_kind='chunk',
            space_id=prepared.space_id, dimension=16,
            filters=prepared.filters, scope=None, allowed_doc_ids=None,
            service_info=prepared.status['service'], coverage=prepared.status['coverage'],
            query_vector=q_vec, ranked_docs=scanned['rankedDocs'],
            matched_docs_total=scanned['matchedDocsTotal'], scanned_units=scanned['scannedUnits'],
            encode_ms=encode_ms, scan_ms=scanned['scanMs'],
        )
        first_batch = fetch_document_passages(conn, session, did, offset=0, limit=5, current_epoch='ep1')
        assert first_batch['passages'][0]['chunkId'] == best['chunkId']
        assert [p['pageNo'] for p in first_batch['passages']] == [1, 2, 3, 4, 5]


def test_passage_expansion_hydrates_lazily_without_scanning_all_chunks_sql(env):
    """CORE-VECTOR-007: Expanding 5 passages on a 250-chunk doc only hydrates needed rows."""
    lib, svc, business = env
    raw = DeterministicRaw(16)
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)

    # 250 single-chunk pages
    pages = [f'第{i}页史料正文内容记录。' for i in range(1, 251)]
    did = _add_doc(lib, '二百五十页长书', pages, pub_year='1935', separate_files=True)
    chunk_index.embed_missing(lib, embedder)

    with connect(lib / LIB_DB_NAME) as conn:
        prepared = prepare_vector_query(conn, lib, '史料正文', db_epoch='ep1')
    q_vec, encode_ms = encode_query_vector(prepared, embedder=embedder)
    with connect(lib / LIB_DB_NAME) as conn:
        scanned = scan_ranked_documents(conn, prepared, q_vec)
        session = VectorQuerySession(
            query_id='q-lazy', generation='g1', query='史料正文', db_epoch='ep1',
            library_uuid=prepared.library_uuid, index_kind='chunk',
            space_id=prepared.space_id, dimension=16,
            filters=prepared.filters, scope=None, allowed_doc_ids=None,
            service_info=prepared.status['service'], coverage=prepared.status['coverage'],
            query_vector=q_vec, ranked_docs=scanned['rankedDocs'],
            matched_docs_total=scanned['matchedDocsTotal'], scanned_units=scanned['scannedUnits'],
            encode_ms=encode_ms, scan_ms=scanned['scanMs'],
        )

        sql_count = 0
        def _trace(stmt: str):
            nonlocal sql_count
            if stmt.lstrip().upper().startswith('SELECT'):
                sql_count += 1

        conn.set_trace_callback(_trace)
        b1 = fetch_document_passages(conn, session, did, offset=0, limit=5, current_epoch='ep1')
        first_queries = sql_count
        sql_count = 0
        b2 = fetch_document_passages(conn, session, did, offset=5, limit=5, current_epoch='ep1')
        second_queries = sql_count
        conn.set_trace_callback(None)

    assert len(b1['passages']) == 5 and b1['hasMore'] is True
    assert len(b2['passages']) == 5 and b2['hasMore'] is True
    # Must be O(limit) SQL queries (~15-30), NOT O(total_chunks) (~500+)
    assert first_queries < 45
    assert second_queries < 40


def test_commit_as_vector_snapshot_opens_does_not_reuse_old_year_filter(env, monkeypatch):
    from gui import vector_service
    from gui.desktop_service import DesktopService
    from gui.tasks import TaskManager

    lib, svc, business = env
    raw = DeterministicRaw()
    _bind(lib, svc, business)
    moved = _add_doc(lib, '改年卷', ['合成原文甲'], pub_year='1935')
    kept = _add_doc(lib, '保留卷', ['合成原文乙'], pub_year='1935')
    chunk_index.embed_missing(lib, chunk_index.ChunkEmbedder(svc, business, raw=raw))
    desktop = DesktopService(TaskManager())
    desktop._vector_embedder_factory = lambda prepared: chunk_index.ChunkEmbedder(
        svc, business, raw=raw
    )
    generation = desktop.open(str(lib))['generation']
    try:
        status = vector_service.status(desktop, generation)
        epoch = vector_service._current_epoch
        wrote = False

        def publish_edit_then_read_epoch(service, root):
            nonlocal wrote
            if not wrote:
                with closing(connect(lib / LIB_DB_NAME)) as writer, writer:
                    repo.apply_meta(writer, moved, {'pub_year': '1945'}, 'manual')
                wrote = True
            return epoch(service, root)

        monkeypatch.setattr(vector_service, '_current_epoch', publish_edit_then_read_epoch)
        result = vector_service.search(desktop, generation, {
            'query': '合成史料', 'filters': {'pubFrom': '1935', 'pubTo': '1935'},
            'expected_space_id': status['spaceId'], 'expected_service_id': svc['id'],
            'expected_service_revision': svc['revision'],
        })
        assert wrote
        assert [row['docId'] for row in result['rows']] == [kept]
        assert not result['stale']
        assert len(raw.query_calls) == 1
    finally:
        desktop.cancel_reads(wait=True)


def test_cancelled_and_overlapping_passage_reads_keep_one_cursor(env, monkeypatch):
    from src import vector_search as search_core

    lib, svc, business = env
    _bind(lib, svc, business)
    did = _add_doc(lib, '同分卷', ['同文'] * 20, separate_files=True)
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=DeterministicRaw())
    chunk_index.embed_missing(lib, embedder)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        prepared = prepare_vector_query(conn, lib, '同文', db_epoch='epoch')
        vector, encode_ms = encode_query_vector(prepared, embedder=embedder)
        scan = scan_ranked_documents(conn, prepared, vector)
    session = VectorQuerySession(
        'cursor', 'gen', prepared.query, 'epoch', prepared.library_uuid, prepared.index_kind,
        prepared.space_id, prepared.dimension, prepared.filters, None, None,
        prepared.status['service'], prepared.status['coverage'], vector,
        scan['rankedDocs'], scan['matchedDocsTotal'], scan['scannedUnits'], encode_ms, scan['scanMs'],
    )

    def page_numbers(offset, cancel=None):
        with closing(connect(lib / LIB_DB_NAME)) as conn:
            batch = fetch_document_passages(conn, session, did, offset=offset, limit=5,
                                            cancel_event=cancel, current_epoch='epoch')
            return [item['pageNo'] for item in batch['passages']]

    assert page_numbers(0) == [1, 2, 3, 4, 5]
    load = search_core._load_valid_chunk_passage
    cancel = threading.Event()

    def interrupt_after_one(*args, **kwargs):
        result = load(*args, **kwargs)
        cancel.set()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(search_core, '_load_valid_chunk_passage', interrupt_after_one)
        with pytest.raises(VectorSearchError) as error:
            page_numbers(5, cancel)
        assert error.value.code == 'cancelled'
    assert page_numbers(5) == [6, 7, 8, 9, 10]

    entered, release = threading.Event(), threading.Event()

    def pause_first_read(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return load(*args, **kwargs)

    monkeypatch.setattr(search_core, '_load_valid_chunk_passage', pause_first_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(page_numbers, 10)
        try:
            assert entered.wait(5)
            second = pool.submit(page_numbers, 10)
        finally:
            release.set()
        assert first.result(5) == second.result(5) == [11, 12, 13, 14, 15]
    assert page_numbers(15) == [16, 17, 18, 19, 20]


def test_unicode_blank_pages_are_excluded_from_vector_coverage(env):
    from src.vector_search import inspect_vector_status

    lib, svc, business = env
    _bind(lib, svc, business)
    _add_doc(lib, '正文和空白', ['合成有效正文', '\t\n\u3000'], separate_files=True)
    blank_book = _add_doc(lib, '全空卷', ['\u3000\n\t'])
    chunk_index.embed_missing(lib, chunk_index.ChunkEmbedder(svc, business, raw=DeterministicRaw()))
    coverage = inspect_vector_status(lib)['coverage']
    assert coverage['eligiblePages'] == coverage['coveredPages'] == 1
    assert coverage['coveredDocs'] == 1
    assert not coverage['partialCoverage']
    assert blank_book not in coverage['embedCandidateIds']


def test_standalone_search_uses_publication_year_at_ranking_time(env, monkeypatch):
    lib, svc, business = env
    raw = DeterministicRaw()
    _bind(lib, svc, business)
    doc = _add_doc(lib, '改年卷', ['合成史料'], pub_year='1935')
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    chunk_index.embed_missing(lib, embedder)
    encode = embedder.embed_query

    def edit_then_encode(query):
        with closing(connect(lib / LIB_DB_NAME)) as writer, writer:
            repo.apply_meta(writer, doc, {'pub_year': '1945'}, 'manual')
        return encode(query)

    monkeypatch.setattr(embedder, 'embed_query', edit_then_encode)
    result = search_documents(lib, '合成史料', filters={'pubTo': '1935'}, embedder=embedder)
    assert result['rows'] == []
    assert result['emptyReason'] == 'no_vectors_in_scope'
    assert len(raw.query_calls) == 1


@pytest.mark.parametrize('failure,expected', [
    (ssl.SSLCertVerificationError('private.invalid'), '证书验证失败'),
    (ssl.SSLEOFError('private.invalid'), '连接意外中断'),
    (ssl.SSLError('private.invalid'), '安全连接失败'),
    (requests.exceptions.ProxyError('private.invalid'), '代理连接失败'),
])
def test_vector_transport_diagnostics_are_redacted_and_never_replay(env, monkeypatch, failure, expected):
    from urllib3.exceptions import MaxRetryError, SSLError
    from src.model_access import cloud_protocols

    lib, svc, business = env
    _bind(lib, svc, business)
    _add_doc(lib, '模拟连接', ['向量化合成正文'])
    chunk_index.embed_missing(lib, chunk_index.ChunkEmbedder(svc, business, raw=DeterministicRaw()))
    calls = []

    def interrupted(method, url, **kwargs):
        calls.append(method)
        if isinstance(failure, requests.exceptions.ProxyError):
            raise failure
        wrapped = MaxRetryError(None, 'https://private.invalid/?key=SECRET', SSLError(failure))
        raise requests.exceptions.SSLError(wrapped)

    monkeypatch.setattr(cloud_protocols, 'send_request', interrupted)
    with pytest.raises(VectorSearchError) as caught:
        search_documents(lib, 'synthetic-query')
    error = caught.value
    assert calls == ['POST']
    assert error.code == 'network_error' and expected in str(error)
    assert error.details['network'] == ('ProxyError' if isinstance(failure, requests.exceptions.ProxyError) else 'SSLError')
    for secret in ('private.invalid', 'SECRET', 'synthetic-query'):
        assert secret not in str(error) + repr(error.details)


@pytest.mark.parametrize('status,code', [
    (401, 'auth_error'), (403, 'auth_error'), (404, 'endpoint_error'), (429, 'rate_limited'),
])
def test_vector_http_failures_are_classified_by_status(status, code):
    from src.model_access.cloud_protocols import ProtocolHTTPError
    from src.vector_search import _classify_model_error
    assert _classify_model_error(ProtocolHTTPError(status)).code == code


def test_pending_ocr_and_missing_edition_vectors_are_separate(env):
    from src import editions
    lib, svc, business = env
    _bind(lib, svc, business)
    _add_doc(lib, '已建索引', ['正文'])
    chunk_index.embed_missing(lib, chunk_index.ChunkEmbedder(svc, business, raw=DeterministicRaw()))
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        pending = repo.create_document(conn, '待识别')
        repo.ensure_page_placeholder(conn, pending, 1, None)
    cov = inspect_vector_status(lib)['coverage']
    assert (cov['totalDocs'], cov['coveredDocs'], cov['pendingOcrPages']) == (2, 1, 1)
    assert cov['coveredPages'] == cov['eligiblePages'] == 1
    assert not cov['partialCoverage'] and not cov['embedCandidateIds']
    missing = _add_doc(lib, '缺少向量', ['可批量补向量的正文'])
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        manual = repo.create_document(conn, '手录本')
        editions.new_manual(conn, manual, '手录稿', [{'text': '手录内容'}])
    cov = inspect_vector_status(lib)['coverage']
    assert cov['pendingOcrPages'] == 1 and cov['partialCoverage']
    assert cov['uncoveredDocs'] == 2 and cov['editionOnlyDocs'] == 1
    assert cov['embedCandidateIds'] == [missing]


def test_vector_uses_only_adopted_edition_for_search_labels_and_navigation(env):
    from gui import vector_service
    from gui.desktop_service import DesktopService
    from gui.tasks import TaskManager
    from src import editions, edition_scope

    lib, svc, business = env
    _bind(lib, svc, business)
    raw = DeterministicRaw()
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    did = _add_doc(lib, '前后两版', ['原版正文'], page_labels={1: '原版页'}, page_times={1: (1928, None, 'confirmed')})
    chunk_index.embed_missing(lib, embedder)
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        old = conn.execute('SELECT * FROM document_versions WHERE document_id=?', (did,)).fetchone()
        vid = editions.new_manual(conn, did, '校勘稿', [{'text': '新版本正文', 'label': '新稿页'}])
        current = conn.execute('SELECT * FROM document_versions WHERE id=?', (vid,)).fetchone()
        new_page = conn.execute('SELECT uuid FROM pages WHERE version_id=?', (vid,)).fetchone()[0]
    assert inspect_vector_status(lib)['coverage']['eligiblePages'] == 1
    desktop = DesktopService(TaskManager())
    desktop._vector_embedder_factory = lambda _prepared: embedder
    generation = desktop.open(str(lib))['generation']
    request = {'query': '合成查询', 'expected_space_id': embedder.name,
               'expected_service_id': svc['id'], 'expected_service_revision': svc['revision']}
    try:
        old_result = vector_service.search(desktop, generation, request)
        assert old_result['rows'][0]['bestPassage']['bookPageLabel'] == '原版页'
        with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
            editions.adopt(conn, did, current, old['version_uuid'])
        with pytest.raises(VectorSearchError) as stale:
            vector_service.passages(desktop, generation, {'query_id': old_result['queryId'], 'doc_id': did})
        assert stale.value.code == 'session_stale'
        assert inspect_vector_status(lib)['state'] == 'no_index'
        chunk_index.embed_missing(lib, embedder, doc_ids=[did], version_uuid=current['version_uuid'])
        with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
            # Even a leftover active flag on the older set must not re-introduce it.
            conn.execute("UPDATE text_chunks SET state='active'")
            conn.execute("UPDATE text_chunk_sets SET state='active'")
        with closing(connect(lib / LIB_DB_NAME)) as conn:
            edition_scope.read_scope(conn, {did: old['id']})
            assert inspect_vector_status(lib, conn=conn)['coverage']['libraryVectorUnits'] == 1
            assert conn.execute('SELECT ocr_text FROM pages').fetchone()[0] == '原版正文'
        filtered = search_documents(lib, '合成查询', embedder=embedder, filters={'timeFrom': '1928'})
        assert filtered['rows'] == [] and len(raw.query_calls) == 1
        standalone = search_documents(lib, '合成查询', embedder=embedder)
        result = vector_service.search(desktop, generation, request)
        assert standalone['rows'] == result['rows'] and result['scannedUnits'] == 1
        best = result['rows'][0]['bestPassage']
        assert best['bookPageLabel'] == '新稿页' and best['text'] == '新版本正文'
        expanded = vector_service.passages(desktop, generation, {'query_id': result['queryId'], 'doc_id': did})
        assert expanded['passages'] == [best]
        link = best['spans'][0]
        assert link['pageUuid'] == new_page
        reading = desktop.catalogue_page(generation, did, link['pageNo'], {}, identity=True)
        for key in ('pageUuid', 'documentUuid', 'libraryUuid', 'pageId', 'textVersion'):
            assert reading[key] == link[key]
    finally:
        desktop.cancel_reads(wait=True)


def test_multi_original_edition_rebuild_after_edit_keeps_sources_separate(env):
    from src import reader
    lib, svc, business = env
    _bind(lib, svc, business)
    did = _add_doc(lib, '多原件文献', ['甲本原文', '乙本原文'], separate_files=True)
    raw = DeterministicRaw()
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        version = conn.execute('SELECT version_uuid FROM document_versions WHERE document_id=?', (did,)).fetchone()[0]
    assert chunk_index.embed_missing(lib, embedder, version_uuid=version)['embedded'] == 2
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        page = reader.target_page(conn, did, page_no=1)
        reader.save_text(conn, page, '甲本校订', expected_version=reader.text_hash(page['ocr_text']), commit_id='edit-alpha18')
    assert chunk_index.embed_missing(lib, embedder, version_uuid=version)['embedded'] == 1
    assert raw.passage_calls == [['甲本原文'], ['乙本原文'], ['甲本校订']]
    result = search_documents(lib, '甲本校订', embedder=embedder)
    assert result['scannedUnits'] == 2
    assert result['rows'][0]['bestPassage']['text'] == '甲本校订'
    assert result['coverage']['coveredPages'] == 2


def test_schema13_vector_space_and_page_link_survive_explicit_upgrade(env, tmp_path):
    import hashlib
    import shutil
    from src.db import MIGRATIONS_DIR, run_migrations
    from src.backup import verify_backup

    _, svc, business = env
    lib, migrations = tmp_path / 'schema13', tmp_path / 'old-migrations'
    migrations.mkdir()
    (lib / 'storage').mkdir(parents=True)
    for sql in MIGRATIONS_DIR.glob('*.sql'):
        if int(sql.name[:3]) <= 13:
            shutil.copyfile(sql, migrations / sql.name)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert run_migrations(conn, migrations)[-1] == 13
    _bind(lib, svc, business)
    did = _add_doc(lib, '旧库', ['保留旧向量'])
    payload = '保留旧向量'.encode()
    (lib / 'storage' / f'{did}.txt').write_bytes(payload)
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        conn.execute('UPDATE files SET content_hash=?', (hashlib.sha256(payload).hexdigest(),))
    raw = DeterministicRaw()
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    assert chunk_index.embed_missing(lib, embedder)['embedded'] == 1
    before = search_documents(lib, '旧向量', embedder=embedder)
    conn, upgraded = init_library(lib)
    conn.close()
    assert upgraded == [14, 15, 16, 17, 18, 19]
    snapshot, = (lib / 'backups' / 'release').glob('*.zip')
    assert verify_backup(snapshot)['manifest']['schema_version'] == 13
    after = search_documents(lib, '旧向量', embedder=embedder)
    assert after['service'] == before['service'] and after['coverage'] == before['coverage']
    assert after['rows'][0]['bestPassage'] == before['rows'][0]['bestPassage']
    assert raw.passage_calls == [['保留旧向量']]


def test_isbn_key_normalizes_lowercase_x():
    from src.filters import _isbn_key
    assert _isbn_key('978-7-101-00001-x') == '978710100001X'


def test_zero_vector_query_is_rejected(env):
    from src.vector_search import encode_query_vector, prepare_vector_query
    lib, svc, business = env
    _bind(lib, svc, business)
    _add_doc(lib, '零向量检查', ['上海铁路融资'])
    raw = DeterministicRaw(16, mapping={'上海铁路融资': [1.0] + [0.0] * 15})
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    chunk_index.embed_missing(lib, embedder)

    class ZeroEmbedder:
        is_chunk_embedder = True
        def embed_query(self, _text):
            return [0.0] * 16

    with closing(connect(lib / LIB_DB_NAME)) as conn:
        prepared = prepare_vector_query(conn, lib, '测试零向量')
    with pytest.raises(VectorSearchError) as exc:
        encode_query_vector(prepared, embedder=ZeroEmbedder())
    assert exc.value.code == 'model_error'


def test_unknown_year_only_ignores_disabled_pub_range(env):
    from src.vector_search import validate_filters
    norm, _ = validate_filters({'unknownYearOnly': True, 'pubFrom': '1950', 'pubTo': '1930'})
    assert norm['unknownYearOnly'] is True
    assert norm['pubFrom'] == '' and norm['pubTo'] == ''


def test_coverage_summary_cache_respects_db_epoch(env, monkeypatch):
    from src import vector_search as vs
    lib, svc, business = env
    _bind(lib, svc, business)
    _add_doc(lib, '缓存测一', ['第一页正文内容'])
    raw = DeterministicRaw(16, mapping={'第一页正文内容': [1.0] + [0.0] * 15})
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    chunk_index.embed_missing(lib, embedder)

    vs.clear_coverage_cache()
    calls = 0
    orig_hash = vs._text_hash

    def counted_hash(value):
        nonlocal calls
        calls += 1
        return orig_hash(value)

    monkeypatch.setattr(vs, '_text_hash', counted_hash)
    first = inspect_vector_status(lib, db_epoch='ep-1')
    first_calls = calls
    assert first_calls > 0
    second = inspect_vector_status(lib, db_epoch='ep-1')
    assert calls == first_calls  # cached hit: zero extra SHA-256 calls
    assert second['coverage'] == first['coverage']
    inspect_vector_status(lib, db_epoch='ep-2')
    assert calls > first_calls  # new epoch invalidates immediately


def test_cross_page_date_filter_separates_time_excluded_from_needs_embed(env):
    lib, svc, business = env
    _bind(lib, svc, business)
    d1 = _add_doc(
        lib, '跨页年代档案',
        ['一九三一年第一页内容' * 2, '一九四五年第二页内容' * 2],
        page_times={1: (1931, 1931, 'confirmed'), 2: (1945, 1945, 'confirmed')},
    )
    raw = DeterministicRaw(16)
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    chunk_index.embed_missing(lib, embedder)

    st = inspect_vector_status(lib, filters={'timeFrom': '1931', 'timeTo': '1931'}, scope=[d1])
    assert st['state'] == 'no_vectors_in_scope'
    assert st['coverage']['timeExcludedPages'] == 1
    assert st['coverage']['timeExcludedDocs'] == 1
    assert st['coverage']['embedCandidateIds'] == []
    assert '无需重复补向量化' in st['reason']


def test_spanless_chunk_does_not_pass_time_filter(env):
    lib, svc, business = env
    _bind(lib, svc, business)
    did = _add_doc(lib, '无跨度测试', ['测试文本'], page_times={1: (1935, 1935, 'confirmed')})
    raw = DeterministicRaw(16, mapping={'测试文本': [1.0] + [0.0] * 15})
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    chunk_index.embed_missing(lib, embedder)
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        cid = conn.execute('SELECT id FROM text_chunks LIMIT 1').fetchone()[0]
        conn.execute('DELETE FROM chunk_spans WHERE chunk_id=?', (cid,))
    assert chunk_index.search(lib, '测试文本', embedder, year=(1930, 1940)) == []
    from src.vector_search import _time_clause_for_chunks
    clause, params = _time_clause_for_chunks({'timeFrom': '1930', 'timeTo': '1940', 'confirmedOnly': False})
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        row = conn.execute(f'SELECT 1 FROM text_chunks c WHERE c.id=? AND {clause}', [cid, *params]).fetchone()
        assert row is None


def test_matched_docs_total_excludes_fully_stale_docs(env):
    lib, svc, business = env
    _bind(lib, svc, business)
    d1 = _add_doc(lib, '有效文献', ['上海金融档案'], page_times={1: (1935, 1935, 'confirmed')})
    d2 = _add_doc(lib, '失配文献', ['上海金融档案'], page_times={1: (1935, 1935, 'confirmed')})
    vec = [1.0] + [0.0] * 15
    raw = DeterministicRaw(16, mapping={'上海金融档案': vec})
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    chunk_index.embed_missing(lib, embedder)
    # Tamper only d2's span hash while leaving chunk active to simulate stale verification catch
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        conn.execute(
            """UPDATE chunk_spans SET page_text_hash='deadbeef'
               WHERE chunk_id IN (SELECT c.id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE cs.document_id=?)""",
            (d2,),
        )
    res = search_documents(lib, '上海金融档案', embedder=embedder)
    assert [r['docId'] for r in res['rows']] == [d1]
    assert res['matchedDocsTotal'] == 1


def test_get_chunk_context_dedups_overlap_and_respects_boundaries(env):
    from src.vector_search import get_chunk_context
    lib, svc, business = env
    business = {**business, 'text_chunking': {'mode': 'custom', 'size': 40, 'overlap': 10}}
    _bind(lib, svc, business)
    long_p1 = ''.join(f'第{i:02d}句沪宁铁路筹款档案记录；' for i in range(1, 10))
    long_p2 = ''.join(f'续{i:02d}句江海关关税担保条款；' for i in range(1, 6))
    did = _add_doc(lib, '扩读测试卷', [long_p1, long_p2],
                   page_times={1: (1934, 1934, 'confirmed'), 2: (1940, 1940, 'confirmed')})
    raw = DeterministicRaw(16)
    embedder = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    chunk_index.embed_missing(lib, embedder)

    with closing(connect(lib / LIB_DB_NAME)) as conn:
        chunks = [dict(r) for r in conn.execute(
            """SELECT c.id, c.ordinal FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id
               WHERE cs.document_id=? AND c.state='active' ORDER BY c.ordinal""",
            (did,),
        )]
        assert len(chunks) >= 3
        mid = chunks[1]['id']
        ctx = get_chunk_context(conn, did, mid, window=1)
        assert ctx['chunkIds'] == [chunks[0]['id'], mid, chunks[2]['id']]
        assert any(seg['isAnchor'] for seg in ctx['segments'])
        # Exact overlap deduplication: contiguous segments on page 1 must never repeat characters
        p1_segs = [s for s in ctx['segments'] if s['pageNo'] == 1]
        for a, b in zip(p1_segs, p1_segs[1:]):
            assert a['range']['end'] <= b['range']['start']
        reconstructed_p1 = ''.join(s['text'] for s in p1_segs)
        p1_start, p1_end = p1_segs[0]['range']['start'], p1_segs[-1]['range']['end']
        assert reconstructed_p1 == long_p1[p1_start:p1_end]

        # Era filter stops neighbor expansion at page 2 (1940) without leaking text
        filtered_ctx = get_chunk_context(conn, did, chunks[0]['id'], window=5,
                                         filters={'timeFrom': '1934', 'timeTo': '1934'})
        assert all(seg['pageNo'] == 1 for seg in filtered_ctx['segments'])
        assert filtered_ctx['stoppedAfter'] in {'filtered', 'boundary'}

        # Window=2 from ordinal 0 reports boundary before
        head_ctx = get_chunk_context(conn, did, chunks[0]['id'], window=2)
        assert head_ctx['stoppedBefore'] == 'boundary'
        assert len(raw.query_calls) == 0  # strictly zero model calls


def test_synthetic_vector_cli_mcp_and_expansion_use_core_contract(env, monkeypatch, capsys):
    import sys
    import socket
    from src import cli, location_uri, vector_search
    from src.mcp_server import ShiliaoMcpServer
    from src.service_errors import ServiceError

    lib, svc, business = env
    raw = DeterministicRaw(16)
    engine = chunk_index.ChunkEmbedder(svc, business, raw=raw)
    _bind(lib, svc, business)
    did = _add_doc(lib, "通报", ["合成铁路档案。" * 25])
    other = _add_doc(lib, "通报乙", ["轮船记录。" * 8])
    chunk_index.embed_missing(lib, engine)
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("offline only"))
    monkeypatch.setattr(vector_search, "_build_interactive_embedder", lambda *_: engine)
    base = ["sk", "vector", str(lib), "search", "--query", "档案", "--json"]
    monkeypatch.setattr(sys, "argv", base)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2 and not raw.query_calls
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "remote_disabled"
    monkeypatch.setattr(sys, "argv", base + ["--allow-remote"])
    cli.main()
    cli_result = json.loads(capsys.readouterr().out)
    assert cli_result["matchedDocsTotal"] == 2
    assert {r["docId"] for r in cli_result["rows"]} == {did, other}
    server = ShiliaoMcpServer({"a": lib}, allow_remote=True)
    result = server.call_tool("vector_search", {"library_id": "a", "query": "档案", "scope": [did]})
    assert result["matchedDocsTotal"] == 1 and len(raw.query_calls) == 2
    span = result["rows"][0]["bestPassage"]["spans"][0]
    assert location_uri.parse_location_uri(span["locationUri"])["pageUuid"] == span["pageUuid"]
    args = {"library_id": "a", "query_id": result["queryId"], "doc_id": did, "limit": 1}
    first = server.call_tool("vector_passages", args)
    second = server.call_tool("vector_passages", args | {"offset": 1})
    assert first["passages"][0]["chunkId"] == result["rows"][0]["bestPassage"]["chunkId"]
    assert first["hasMore"] and first["passages"][0]["chunkId"] != second["passages"][0]["chunkId"]
    assert second["passages"][0]["spans"][0]["locationUri"].startswith("shiliao:loc/")
    assert len(raw.query_calls) == 2
    with pytest.raises(ServiceError) as outside:
        server.call_tool("vector_passages", args | {"doc_id": other})
    assert outside.value.code == "not_found"
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE documents SET author='新作者' WHERE id=?", (did,))
    with pytest.raises(ServiceError) as stale:
        server.call_tool("vector_passages", args)
    assert stale.value.code == "session_stale" and len(raw.query_calls) == 2


def test_mcp_inspection_does_not_reuse_cross_connection_data_version(env):
    from src.mcp_server import ShiliaoMcpServer
    lib, _, _ = env
    server = ShiliaoMcpServer({"a": lib})
    for n in (1, 2, 3):
        _add_doc(lib, f"合成{n}", ["正文"])
        result = server.call_tool("library_inspect", {"library_id": "a"})
        cov = result["vectorStatus"]["coverage"]
        assert result["counts"]["documents"] == cov["totalDocs"] == cov["eligiblePages"] == n


def test_zero_vector_coverage_threshold_matches_unicode_and_file_roles(env):
    from src import editions
    lib, _, _ = env
    ordinary = _add_doc(lib, "正常", ["待向量化", "\u2003\u2007\u202f\u3000"])
    _add_doc(lib, "空白", ["\r\n\t \u00a0"])
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        text = repo.create_document(conn, "手录")
        editions.new_manual(conn, text, "自录版", [{"text": "手录正文"}])
        conn.executemany("INSERT INTO documents(title) VALUES(?)", ((f"仅题录{i}",) for i in range(4094)))
    small = inspect_vector_status(lib, scope=list(range(1, 4097)))["coverage"]
    large = inspect_vector_status(lib, scope=list(range(1, 4098)))["coverage"]
    assert small["eligiblePages"] == 2
    assert small["editionOnlyDocs"] == 1
    assert small["embedCandidateIds"] == [ordinary]
    assert large == small | {"totalDocs": 4097}
