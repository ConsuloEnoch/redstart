"""Shared passage retrieval pipeline. Network reranking runs after the read snapshot."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import heapq
from itertools import islice
import json
import re
import time

from . import vector_search as vs
from .model_access.contracts import ModelError, ProcessingCancelled
from .textnorm import normalize, query_terms

WINDOW = 100
RRF_K = 60
PUBLIC_FIELDS = ('requestedMode', 'searchMode', 'indexBackend', 'fallbackReason', 'retrieval',
                 'scoreKind', 'rerankStatus', 'rerankReason', 'rerankCandidates', 'rerankChars',
                 'rerankMs', 'lexicalCandidates', 'vectorCandidates', 'deltaUnits')


@dataclass(frozen=True)
class SearchOptions:
    mode: str = 'exact'
    retrieval: str = 'vector'
    lexical_query: str = ''
    rerank_id: str | None = None
    rerank_revision: str | None = None
    rerank_limit: int = 20

    def fulltext_only(self, prepared):
        return (self.retrieval == 'hybrid' and prepared.empty_reason == 'no_vectors_in_scope'
                and prepared.allowed_doc_ids != [] and prepared.scope != [])

    @classmethod
    def parse(cls, args, rank_by, *, require_revision=False):
        mode = args.get('search_mode', 'exact')
        retrieval = args.get('retrieval', 'vector')
        lexical = args.get('lexical_query')
        if lexical is None:
            lexical = ''
        service_id = args.get('rerank_service_id')
        revision = args.get('rerank_revision')
        limit = args.get('rerank_limit', 20)
        consent = args.get('allow_rerank', False)
        if mode not in ('fast', 'exact') or retrieval not in ('vector', 'hybrid'):
            raise vs.VectorSearchError('invalid_filter', '未知检索方式或召回来源。')
        if (not isinstance(lexical, str) or len(lexical) > vs.MAX_QUERY_CHARS
                or (lexical.strip() and retrieval != 'hybrid')):
            raise vs.VectorSearchError('invalid_filter', '关键词仅用于混合检索，最多 4000 字符。')
        if rank_by != 'passage' and (mode != 'exact' or retrieval != 'vector' or service_id or consent):
            raise vs.VectorSearchError('invalid_filter', '快速检索、混合召回和候选重排需选择按片段排名。')
        if retrieval == 'hybrid':
            # Reject invalid term counts before any model invocation.
            query = args.get('query')
            if lexical.strip() or (isinstance(query, str) and 0 < len(query.strip()) <= vs.MAX_QUERY_CHARS):
                words = _lexical_expression(lexical.strip() or query, bool(lexical.strip()))
                if lexical.strip() and not words:
                    raise vs.VectorSearchError('invalid_filter', '全文关键词至少要包含一个可检索的词。')
                if words:
                    from .search_expression import QuerySyntaxError, compile_expression
                    try:
                        compile_expression(' OR '.join(words))
                    except QuerySyntaxError as exc:
                        raise vs.VectorSearchError('invalid_filter', str(exc)) from None
        if type(limit) is not int or limit not in (20, 50):
            raise vs.VectorSearchError('invalid_filter', '重排数量须为 20 或 50。')
        if type(consent) is not bool or bool(service_id) != consent:
            raise vs.VectorSearchError('invalid_filter', '重排需要指定服务并单独允许发送问题和候选正文。')
        if service_id:
            if not isinstance(service_id, str) or (require_revision and not revision):
                raise vs.VectorSearchError('invalid_filter', '请先核实重排服务及其配置。')
            from .vector_ai import rerank_service
            try:
                service = rerank_service(service_id, revision)
            except ModelError as exc:
                raise vs.VectorSearchError('service_mismatch', str(exc)) from None
            revision = service['revision']
        return cls(mode, retrieval, lexical.strip(), service_id, revision, limit)


def public_ranking(result):
    return {key: result[key] for key in PUBLIC_FIELDS if key in result}


def _ranked_keys(conn, prepared, query, options, info, cancel):
    if query is None:
        info.update(retrieval='fulltext', indexBackend='fts5', fallbackReason='当前范围没有有效向量，仅返回全文命中。')
        return iter(())
    if prepared.index_kind == 'chunk':
        from .vector_acceleration import ranked_candidates
        # Both readers traverse the original floats. Exact rechecks every norm
        # and orders the full filtered set; it never receives the fast shortlist.
        state, iterator = ranked_candidates(conn, prepared, query, cancel_event=cancel,
                                             exact=options.mode == 'exact')
        if iterator is not None:
            info.update(searchMode=options.mode, indexBackend=state['backend'], scannedUnits=state['scannedUnits'],
                        deltaUnits=state.get('deltaUnits', 0))
            return iterator
        if options.mode == 'fast':
            info['fallbackReason'] = state.get('fallbackReason') or '快速索引不可用，已转为精确扫描。'
    elif options.mode == 'fast':
        info['fallbackReason'] = '旧页级索引使用精确扫描。'
    units = vs._scored_vector_units(conn, prepared, query, cancel)
    runs = []
    while run := sorted(islice(units, vs.SCAN_BATCH_SIZE)):
        info['scannedUnits'] += len(run)
        runs.append(iter(run))
    return heapq.merge(*runs)


@dataclass
class Candidate:
    key: str
    doc_id: int
    passage: dict
    vector_rank: int | None = None
    lexical_rank: int | None = None

    def annotate(self, hybrid):
        source = ('hybrid' if self.vector_rank else 'fulltext') if self.lexical_rank else 'vector'
        self.passage.update(retrieval=source, vectorRank=self.vector_rank, lexicalRank=self.lexical_rank,
                            vectorScore=self.passage['score'] if self.vector_rank else None)
        if hybrid:
            score = sum(1 / (RRF_K + i) for i in (self.vector_rank, self.lexical_rank) if i is not None)
            self.passage.update(score=score, fusionScore=score, scoreKind='rrf')
        else:
            self.passage['scoreKind'] = 'cosine'


def _lexical_expression(query, explicit):
    # Only positive literal terms. Quoting syntax, exclusions and time restrictions
    # in ordinary fulltext search retain their own, separate contract.
    words = re.findall(r'[\w]+', query, re.UNICODE)
    if not explicit:
        words = [t for t in query_terms(query) if t.isalnum() and len(t) > 1] or words
    words = [t for t in dict.fromkeys(words) if t.upper() not in ('OR', 'AND', 'NEAR', 'NOT', 'XOR')]
    if len(words) > 32 or any(len(t) > 128 for t in words):
        raise vs.VectorSearchError('invalid_filter', '混合检索最多 32 个关键词，每词最多 128 个字符。')
    return words


def _mapped_block(conn, prepared, info, start, end, cache, known, doc_uuid):
    """Do not transfer a page's lexical vote to an unrelated hit on that page."""
    if prepared.index_kind == 'legacy_page':
        return known.get(f"page:{info['pageId']}")
    if prepared.index_kind != 'chunk':
        return None
    cursor = conn.execute(
        """SELECT c.id FROM chunk_spans s
           JOIN text_chunks c ON c.id=s.chunk_id JOIN text_chunk_sets cs ON cs.id=c.set_id
           JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=cs.space_id
           WHERE s.page_id=? AND s.page_start<=? AND s.page_end>=? AND cs.document_id=?
             AND c.state='active' AND cs.space_id=?
           ORDER BY MIN(?-s.page_start,s.page_end-?) DESC,c.id""",
        (info['pageId'], start, end, info['docId'], prepared.space_id, start, end))
    for row in cursor:
        cid = row[0]
        key = f'chunk:{cid}'
        if key in known:
            return known[key]
        if not vs._chunk_matches_time_filter(conn, cid, prepared.filters):
            continue
        piece = vs._load_valid_chunk_passage(conn, cid, 0.0, doc_uuid=doc_uuid,
                                              library_uuid=prepared.library_uuid, page_cache=cache)
        if piece is not None:
            return Candidate(key, info['docId'], vs._public_passage(piece))
    return None


def _literal_hit(prepared, page, start, end, doc_uuid):
    # Keep a bounded excerpt around the actual match. Its range always refers
    # to the adopted page, even if no chunk covers this part of the text.
    text = page['text']
    left = max(0, start - 60)
    right = min(len(text), max(end, start + 100))
    for separator in ('\n', '。', '！', '？'):
        left = max(left, text.rfind(separator, left, start) + 1)
        stop = text.find(separator, end, right)
        if stop != -1:
            right = stop + 1
    span = {key: page[key] for key in ('pageId', 'pageUuid', 'pageNo', 'docId', 'sourceFileId',
                                        'textVersion', 'bookPageLabel')}
    span.update(libraryUuid=prepared.library_uuid or '', documentUuid=doc_uuid,
                ranges=[{'start': left, 'end': right}])
    passage = {'chunkId': None, 'granularity': 'chunk', 'score': 0.0, 'text': text[left:right],
               'snippet': vs._snippet(text[left:right]), 'pageNo': page['pageNo'],
               'bookPageLabel': page['bookPageLabel'], 'pageNos': [page['pageNo']], 'spans': [span]}
    return Candidate(f"literal:{page['pageId']}:{left}:{right}", page['docId'], passage)


def _occurrences(raw, terms):
    # Preserve code-point offsets, as in textnorm.find_ranges, without building
    # an unbounded list of every occurrence on a very long newspaper page.
    folded = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')
    text = normalize(raw).translate(folded)

    def occurrences(term):
        word = normalize(term).translate(folded)
        start = 0
        while word and (pos := text.find(word, start)) >= 0:
            start = pos + len(word)
            yield pos, start
    return heapq.merge(*(occurrences(term) for term in terms))


def _match_excerpt(hit, page, start, end):
    # Show the passage around the matched term, even on a later source page.
    for span in hit.passage['spans']:
        if span['pageId'] != page['pageId']:
            continue
        for interval in span['ranges'] or [{'start': 0, 'end': len(page['text'])}]:
            if interval['start'] <= start < end <= interval['end']:
                left = max(interval['start'], min(start - 70, interval['end'] - 240))
                right = min(interval['end'], left + 240)
                hit.passage['snippet'] = vs._snippet(page['text'][left:right])
                hit.passage['lexicalMatch'] = {'pageId': page['pageId'], 'start': start, 'end': end}
                return


def _add_lexical(conn, prepared, options, known, cancel):
    from .search import _match_query
    from .search_expression import QuerySyntaxError
    terms = _lexical_expression(options.lexical_query or prepared.query, bool(options.lexical_query))
    if not terms or prepared.allowed_doc_ids == []:
        return 0
    try:
        join, where, params = _match_query(conn, ' OR '.join(terms), 'or', 5, None, None,
                                           prepared.allowed_doc_ids, None, False)
    except QuerySyntaxError as exc:
        raise vs.VectorSearchError('invalid_filter', str(exc)) from None
    clause, values = vs._time_clause_for_pages(prepared.filters, 'p')
    if clause:
        where += ' AND ' + clause
        params.extend(values)
    pages = conn.execute(
        f"""SELECT p.id,d.uuid FROM pages_fts {join}
            JOIN documents d ON d.id=p.document_id
            WHERE pages_fts MATCH ? AND p.ocr_status='done' {where}
            ORDER BY bm25(pages_fts),p.id LIMIT ?""", (*params, WINDOW))
    rank = 0
    for page_id, doc_uuid in pages:
        vs._check_cancel(cancel)
        cache = {}
        vs._page_info_lookup(conn, [page_id], cache)
        page = cache.get(page_id)
        if not page:
            continue
        matches = _occurrences(page['text'], terms)
        # One vote per evidence unit, even if a page contains many repeated words.
        for i, (start, end) in enumerate(matches):
            if i % 32 == 0:
                vs._check_cancel(cancel)
            hit = _mapped_block(conn, prepared, page, start, end, cache, known, doc_uuid or '')
            if hit is None:
                hit = _literal_hit(prepared, page, start, end, doc_uuid or '')
            hit = known.setdefault(hit.key, hit)
            if hit.lexical_rank is None:
                rank += 1
                hit.lexical_rank = rank
                _match_excerpt(hit, page, start, end)
                if rank >= WINDOW:
                    return rank
    return rank


class _Groups:
    """Track representatives once across refill windows, including extreme overlaps."""

    def __init__(self, capacity):
        self.capacity = capacity
        self.anchors = defaultdict(list)
        self.rows = []
        self.members = {}

    def add(self, item):
        ranges = vs._source_ranges(item.passage)
        for key, anchor in self.anchors[item.doc_id]:
            if vs._same_evidence(anchor, ranges):
                self.members[key].append(item.passage)
                return
        if len(self.rows) < self.capacity:
            if ranges:
                self.anchors[item.doc_id].append((item.key, ranges))
            self.members[item.key] = []
            self.rows.append(item)


def _fold(candidates, capacity, cancel):
    grouped = _Groups(capacity)
    for item in candidates:
        vs._check_cancel(cancel)
        grouped.add(item)
    return grouped


def _pack(grouped, documents):
    chosen, groups = grouped.rows, grouped.members
    rows = []
    for i, item in enumerate(chosen, 1):
        piece = item.passage
        rows.append({
            'rank': i, 'docId': item.doc_id, 'hitId': item.key, 'groupId': item.key,
            'document': documents[item.doc_id], 'granularity': piece['granularity'],
            'passageCount': len(groups[item.key]) + 1, 'bestPassage': piece,
            **{k: piece[k] for k in ('score', 'scoreKind', 'retrieval')},
        })
    return dict(rankedDocs=rows, matchedDocsTotal=vs.count_result_documents(rows), passageGroups=groups)


def rank_passages(conn, prepared, query, limit, cancel, options: SearchOptions):
    """All I/O here is local. Stop hydrating when a complete group prefix exists."""
    started = time.perf_counter()
    hybrid = options.retrieval == 'hybrid'
    info = dict(rankBy='passage', requestedMode=options.mode, searchMode='exact', indexBackend='sqlite',
                retrieval=options.retrieval, fallbackReason=None, rerankStatus='off', rerankReason=None,
                scoreKind='rrf' if hybrid else 'cosine', scannedUnits=0, lexicalCandidates=0)
    capacity = max(vs.MAX_CACHED_DOCS, limit)
    keys = _ranked_keys(conn, prepared, query, options, info, cancel)
    load = vs._load_valid_chunk_passage if prepared.index_kind == 'chunk' else vs._load_legacy_page_passage
    known = {}
    prefix = _Groups(capacity)
    while batch := list(islice(keys, max(WINDOW, capacity * 2))):
        ids = sorted({key[1] for key in batch})
        uuids = {int(row['id']): row['uuid'] or '' for row in conn.execute(
            'SELECT id, uuid FROM documents WHERE id IN (SELECT value FROM json_each(?))', (json.dumps(ids),))}
        cache = {}
        for neg, did, _pno, _start, ident in batch:
            vs._check_cancel(cancel)
            if did not in uuids:
                continue
            # A later hit from a different document cannot join an existing
            # overlap group. Avoid loading those pages once the prefix is
            # complete, unless fusion or reranking can promote the hit.
            if (len(prefix.rows) >= capacity and not hybrid and not options.rerank_id
                    and did not in prefix.anchors):
                continue
            if len(cache) >= 128:
                cache.clear()
            piece = load(conn, ident, -neg, doc_uuid=uuids[did], library_uuid=prepared.library_uuid, page_cache=cache)
            if piece is None or any(span['docId'] != did for span in piece['spans']):
                continue
            key = f"{piece['granularity']}:{ident}"
            known[key] = Candidate(key, did, vs._public_passage(piece), vector_rank=len(known) + 1)
            prefix.add(known[key])
        if len(prefix.rows) >= capacity:
            break
    del keys
    info['vectorCandidates'] = len(known)
    if hybrid:
        info['lexicalCandidates'] = _add_lexical(conn, prepared, options, known, cancel)
    ordered = list(known.values())
    for item in ordered:
        item.annotate(hybrid)
    if hybrid:
        ordered.sort(key=lambda h: (-h.passage['score'], h.doc_id, h.passage['pageNo'],
                                    h.passage['spans'][0]['ranges'][0]['start'] if h.passage['spans'][0]['ranges'] else 0,
                                    h.key))
    vs._check_cancel(cancel)
    selected = _fold(ordered, limit, cancel) if hybrid or limit != capacity else prefix
    doc_ids = {item.doc_id for item in selected.rows}
    if options.rerank_id and ordered and query is not None:
        # Reordering overlaps may promote a later candidate. Hydrate its metadata
        # in this snapshot, before releasing the read lock for the model call.
        doc_ids.update(item.doc_id for item in ordered)
    meta = vs._doc_metadata_map(conn, sorted(doc_ids), prepared.space_id, prepared=prepared)
    info.update(_pack(selected, meta))
    if options.rerank_id and ordered and query is not None:
        info['_rerank'] = (ordered, meta, limit)
    info['scanMs'] = (time.perf_counter() - started) * 1000
    return info


def finish_rerank(result, question, options: SearchOptions, cancel=None):
    """One opt-in POST after the DB transaction, with all-or-nothing restoration."""
    work = result.pop('_rerank', None)
    if not work:
        return
    from .vector_ai import MAX_RERANK_CHARS, rerank_service, score_passages
    ordered, meta, limit = work
    seen, unique = set(), []
    for item in ordered:
        source = tuple(vs._source_ranges(item.passage).items())
        if source and source in seen:
            continue
        seen.add(source)
        unique.append(item)
    head = unique[:options.rerank_limit]
    # The renderer may have appended an ellipsis after the 240th source
    # character. It is not part of the authorized text budget.
    documents = [item.passage['snippet'][:MAX_RERANK_CHARS] for item in head]
    vs._check_cancel(cancel)
    started = time.perf_counter()
    try:
        service = rerank_service(options.rerank_id, options.rerank_revision)
        result.update(rerankCandidates=len(documents), rerankChars=sum(map(len, documents)))
        scores = score_passages(service, question, documents,
                                control=(lambda: not cancel.is_set()) if cancel is not None else None)
    except ProcessingCancelled:
        raise vs.VectorSearchError('cancelled', '重排已取消。') from None
    except (ModelError, OSError, TimeoutError):
        vs._check_cancel(cancel)
        result.update(rerankStatus='fallback', rerankReason='重排失败或返回不完整，已保留原始排名。')
        return
    finally:
        result['rerankMs'] = round((time.perf_counter() - started) * 1000, 2)
    vs._check_cancel(cancel)
    for item, score in zip(head, scores, strict=True):
        item.passage.update(score=score, scoreKind='rerank', rerankScore=score)
    head.sort(key=lambda item: -item.passage['score'])
    result.update(_pack(_fold(head + unique[len(head):], limit, cancel), meta))
    result.update(rerankStatus='applied', scoreKind='rerank')
