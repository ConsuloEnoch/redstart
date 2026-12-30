"""Query-first catalogue reads, preserving page AND and document NOT semantics.

Only result documents need OCR/vector status and original-text previews. SQLite
combines hit addresses; Python never constructs the whole library's page set.
"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import time

from src import catalogue_fields, edition_scope, item_time
from src.catalogue_service import _selected_space, publication_rows
from src.catalogue_status import PageStatus
from src.filters import DocFilter, FieldCond, resolve_doc_ids
from src.search_expression import match_parts
from src.textnorm import normalize

from .catalogue_service import basic_metadata, bounded, metadata, positive_terms, segments, validate, MAX_IDS


class MetadataCache(dict):
    def __init__(self, space):
        super().__init__()
        self.space = space
        # Only boolean keys, bounded per stable SQLite epoch and vector space.
        # The separate 512-entry cache below is still for visible records only.
        self.sort_keys = {'ocr': {}, 'vector': {}}
        self.pending_sort = None


SORT_SLICE_SECONDS = 1.5
SORT_BATCH_PAGES = 2048


def page_batches(status, ids, size):
    """Cap page work as well as book count; keep each book indivisible."""
    for start in range(0, len(ids), size):
        batch = ids[start:start + size]
        if not status.adopted or len(batch) < 2:
            yield batch
            continue
        counts = status.counts(batch, ocr=False)
        first = pages = 0
        for pos, did in enumerate(batch):
            n = counts.get(did, (0, 0))[0]
            if pos > first and pages + n > SORT_BATCH_PAGES:
                yield batch[first:pos]
                first, pages = pos, 0
            pages += n
        yield batch[first:]


def status_sort_keys(conn, ids, sort, cache, progress, check_cancel):
    """Global keys before pagination. Slow reads yield between bounded batches.

    No cursor or transaction survives a reply. A later call can reuse a batch
    only through the desktop's snapshot-validated metadata cache.
    """
    status = PageStatus(conn)
    if sort == 'pages':
        counts = status.counts(ids, ocr=False)
        return {did: counts.get(did, (0, 0))[0] for did in ids}, None
    if sort == 'ocr' and status.meta:
        counts = status.counts(ids)
        return {did: n == done for did, (n, done) in counts.items()}, None

    keys = cache.sort_keys[sort] if cache is not None else {}
    missing = [did for did in ids if did not in keys]
    if len(keys) + len(missing) > MAX_IDS:
        keys.clear()
        missing = ids
    space = None
    if sort == 'vector':
        space = cache.space if cache is not None else _selected_space(conn)
    deadline = time.monotonic() + SORT_SLICE_SECONDS
    size = 128 if not status.meta or (space or '').startswith('space-v3:') else 512
    remaining = len(missing)
    for batch in page_batches(status, missing, size):
        check_cancel()
        if sort == 'ocr':
            counts = status.counts(batch)
            complete = {did for did, (n, done) in counts.items() if n == done}
        else:
            complete = status.complete_vectors(batch, space, check_cancel)
        keys.update((did, did in complete) for did in batch)
        remaining -= len(batch)
        if remaining and progress and cache is not None and time.monotonic() >= deadline:
            return None, {'stage': 'order', 'completed': len(ids) - remaining, 'total': len(ids), 'epoch': cache.epoch}
    return keys, None


def prepare_visible_rows(conn, ids, cache, check_cancel):
    """A page of 100 long books may itself need several read transactions."""
    missing = [did for did in ids if did not in cache]
    if len(missing) < 2:
        return None
    status = PageStatus(conn)
    if status.meta and status.eligible and not (cache.space or '').startswith('space-v3:'):
        return None
    # Keep this page resident while adding batches to the bounded row cache.
    for did in ids:
        if did in cache:
            cache[did] = cache.pop(did)
    deadline = time.monotonic() + SORT_SLICE_SECONDS
    remaining = len(missing)
    for batch in page_batches(status, missing, len(missing)):
        if len(batch) == remaining:
            break  # the regular hydration below will handle the last batch
        check_cancel()
        hydrated_metadata(conn, batch, cache, check_cancel=check_cancel)
        remaining -= len(batch)
        if time.monotonic() >= deadline:
            return {'stage': 'rows', 'completed': len(ids) - remaining, 'total': len(ids), 'epoch': cache.epoch}
    return None


def pending_response(cache, signature, ids, progress):
    cache.pending_sort = (signature, ids, progress['stage'])
    return {'rows': [], 'total': 0, 'ids': [], 'hits': {}, 'totalHits': 0,
            'publication': [], 'tags': [], 'types': [], 'sortPending': progress}


def hydrated_metadata(conn, ids, cache=None, *, check_cancel=lambda: None):
    """The service supplies a cache only after validating its SQLite epoch."""
    if cache is None:
        return metadata(conn, doc_ids=ids, check_cancel=check_cancel)
    missing = [doc_id for doc_id in ids if doc_id not in cache]
    if missing:
        cache.update(metadata(conn, doc_ids=missing, selected_space=cache.space, check_cancel=check_cancel))
    result = {doc_id: dict(cache[doc_id]) | {'tags': list(cache[doc_id]['tags']), 'searchPages': []}
              for doc_id in ids if doc_id in cache}
    # Never persist these derived values, bodies, or credentials to preferences.
    while len(cache) > 512:
        cache.pop(next(iter(cache)))
    return result


def preview(text, terms, page, label=None, normalized_text=None, location=None):
    # OCR writes already store this normalization. Re-converting long original
    # pages for every query/sort dominated real catalogue latency in Alpha 6.
    if location is not None:position=location['range']['start']
    else:
        normalized = normalize(text) if normalized_text is None else normalized_text
        needles = [normalize(term) for term in terms if term]
        if any('a' <= char <= 'z' or 'A' <= char <= 'Z' for term in needles for char in term):
            fold = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')
            normalized = normalized.translate(fold)
            needles = [term.translate(fold) for term in needles]
        positions = [normalized.find(term) for term in needles]
        position = min((item for item in positions if item >= 0), default=0)
    start, end = max(location['from'] if location else 0, position - 35), min(location['to'] if location else len(text), position + 110)
    snippet = ('…' if start else '') + text[start:end].replace('\n', ' ') + ('…' if end < len(text) else '')
    return {'pageNo': page, 'label': label, 'snippet': snippet, 'segments': segments(snippet, terms)}


def page_previews(conn, doc_id, pages, query):
    """Read bounded, explicit hit-page addresses; never rerun a global query."""
    from src import reader
    doc = reader.document(conn, doc_id)
    if not isinstance(pages, list) or not 1 <= len(pages) <= 20 or any(type(page) is not int or not 1 <= page <= 2**63 - 1 for page in pages):
        raise ValueError('片段请求请选择 1–20 个扫描页。')
    rows = validate(query, None, 0, 50, 'id')
    terms = positive_terms(rows)
    requested = list(dict.fromkeys(pages))
    values = {}
    for row in conn.execute('''SELECT p.id,p.uuid,p.page_no,p.ocr_text,p.ocr_text_norm,l.book_page_label FROM pages p
            LEFT JOIN page_labels l ON l.document_id=p.document_id AND l.scan_page_no=p.page_no
            WHERE p.document_id=? AND p.page_no IN (SELECT value FROM json_each(?))''', (doc_id, json.dumps(requested))):
        values[row['page_no']] = preview(row['ocr_text'] or '', terms, row['page_no'], row['book_page_label'], row['ocr_text_norm']) | {
            'pageId': row['id'], 'pageUuid': row['uuid'], 'documentRevision': doc['reader_revision']}
    return {'docId': doc_id, 'documentUuid': doc['uuid'], 'libraryUuid': reader.library_uuid(conn),
            'documentRevision': doc['reader_revision'], 'rows': [values.get(number, {
                'pageNo': number, 'label': None, 'snippet': '此扫描页已不存在，请重新检索。', 'segments': [], 'missing': True,
            }) for number in requested]}


def catalogue_options(conn, scope):
    restriction = ' AND d.id IN (SELECT value FROM json_each(?))' if scope is not None else ''
    params = (json.dumps(scope),) if scope is not None else ()
    return {
        'types': [row[0] for row in conn.execute("SELECT DISTINCT d.doc_type FROM documents d WHERE COALESCE(d.doc_type,'')<>''" + restriction + ' ORDER BY d.doc_type', params)],
        'tags': [row[0] for row in conn.execute('''SELECT DISTINCT t.name FROM document_tags dt JOIN tags t ON t.id=dt.tag_id
            JOIN documents d ON d.id=dt.document_id WHERE 1''' + restriction + ' ORDER BY t.name', params)],
    }


def anchored_documents(conn, query, scope, anchor):
    """An AND branch with a positive fulltext row can start at its FTS hits.

    An OR branch containing only metadata must keep the general planner; a
    global FTS prefilter there would silently lose bibliographic matches.
    """
    match, literal, args = match_parts(conn, anchor['value'], mode=anchor.get('mode', 'or'), near=anchor.get('near', 5))
    where, values = ['pages_fts MATCH ?'], [match]
    if literal:
        where.append(literal); values.extend(args)
    if scope is not None:
        where.append('+p.document_id IN (SELECT value FROM json_each(?))'); values.append(json.dumps(scope))
    if query.get('isbn'):
        where.append("UPPER(REPLACE(REPLACE(COALESCE(d.isbn,''),'-',''),' ',''))=?")
        values.append(query['isbn'].replace('-', '').replace(' ', '').upper())
    if query.get('docType'):
        where.append('d.doc_type=?'); values.append(query['docType'])
    if query.get('tag'):
        where.append('EXISTS(SELECT 1 FROM document_tags dt JOIN tags t ON t.id=dt.tag_id WHERE dt.document_id=d.id AND t.name=?)')
        values.append(query['tag'])
    pages_join = "JOIN pages p ON p.id=pages_fts.rowid" if literal else edition_scope.fast_adopted_pages_join(conn, "p")
    return [row[0] for row in conn.execute(f'''SELECT DISTINCT p.document_id FROM pages_fts
        {pages_join} JOIN documents d ON d.id=p.document_id WHERE ''' + ' AND '.join(where), values)]


class PagePlan:
    def __init__(self, conn, rows, query, ids):
        self.conn = conn
        self.query = query
        self.params = {'base': json.dumps(ids)}
        # Bound FTS posting scans for small or sorted batches. The ID predicate
        # below still enforces the exact (possibly non-contiguous) document set.
        fts_range = ''
        if ids and len(ids) <= 500 and any(r['field'] == 'fulltext' for r in rows):
            bounds = conn.execute("""SELECT min(id),max(id) FROM main.pages
                WHERE document_id IN (SELECT value FROM json_each(?))""", (self.params['base'],)).fetchone()
            self.params.update(first_row=0 if bounds[0] is None else bounds[0],
                               last_row=0 if bounds[1] is None else bounds[1])
            fts_range = ' AND pages_fts.rowid BETWEEN :first_row AND :last_row'
        self.ctes = []
        self.rows = []
        self.positives = []
        conn.create_function('sk_query_normalize', 1, lambda text: normalize(text or ''), deterministic=True)
        for index, row in enumerate(rows):
            positive = row['field'] == 'fulltext' and row['op'] != 'not' and row.get('junction') != 'NOT'
            if row['field'] == 'fulltext':
                name = f'h{index}'
                if row['op'] in {'contains', 'not'}:
                    match, literal, args = match_parts(conn, row['value'], mode=row.get('mode', 'or'), near=row.get('near', 5))
                    self.params[f'm{index}'] = match
                    for number, argument in enumerate(args):
                        key = f'l{index}_{number}'
                        self.params[key] = argument
                        literal = literal.replace('?', ':' + key, 1)
                    pages_join = "JOIN pages p ON p.id=pages_fts.rowid" if literal else edition_scope.fast_adopted_pages_join(conn, "p")
                    literal = ' AND (' + literal + ')' if literal else ''
                    score = 'pages_fts.rank' if positive else '0.0'
                    body = f'''SELECT p.document_id AS doc_id,p.page_no,{score} AS score
                        FROM pages_fts {pages_join}
                        WHERE pages_fts MATCH :m{index}{fts_range}
                        AND +p.document_id IN (SELECT value FROM json_each(:base)){literal}'''
                else:
                    self.params[f'm{index}'] = normalize(row['value'])
                    test = f'sk_query_normalize(p.ocr_text)=:m{index}' if row['op'] == 'eq' else f'instr(sk_query_normalize(p.ocr_text),:m{index})=1'
                    if positive and query.get('matchUnit')=='paragraph':
                        # A paragraph equality/prefix can occur inside a larger
                        # physical page. This is only its safe candidate filter.
                        test=f'instr(sk_query_normalize(p.ocr_text),:m{index})>0'
                    body = f'''SELECT p.document_id AS doc_id,p.page_no,0.0 AS score FROM pages p
                        WHERE p.document_id IN (SELECT value FROM json_each(:base)) AND {test}'''
                # FTS rank must be evaluated while its MATCH cursor is active,
                # before aggregates/unions consume the materialized addresses.
                self.ctes.append(f'{name} AS MATERIALIZED ({body})')
                if positive:
                    predicate = f'EXISTS(SELECT 1 FROM {name} r WHERE r.doc_id=d.id AND r.page_no=a.page_no)'
                    self.positives.append(name)
                else:
                    exists = f'EXISTS(SELECT 1 FROM {name} r WHERE r.doc_id=d.id)'
                    negative = (row['op'] == 'not') != (row.get('junction') == 'NOT')
                    predicate = f'NOT ({exists})' if negative else exists
                self.rows.append((row, predicate, name if positive else None))
            else:
                field = 'pub_place' if row['field'] == 'place' else row['field']
                selected = resolve_doc_ids(conn, DocFilter(conds=(FieldCond(field, row['value'], row['op']),)), ids)
                self.params[f'f{index}'] = json.dumps(selected or [])
                predicate = f'd.id IN (SELECT value FROM json_each(:f{index}))'
                if row.get('junction') == 'NOT':
                    predicate = f'NOT ({predicate})'
                self.rows.append((row, predicate, None))
        self.branches = [[]]
        for index, entry in enumerate(self.rows):
            if index and entry[0].get('junction') == 'OR':
                self.branches.append([])
            self.branches[-1].append(entry)
        self.timed = bool(query.get('timeFrom') or query.get('timeTo') or query.get('confirmedOnly'))
        self.params.update(lo=int(query.get('timeFrom') or 1), hi=int(query.get('timeTo') or 9999))

    def time_test(self, page='a.page_no'):
        if not self.timed:
            return '1'
        confidence = "pt.confidence='confirmed'" if self.query.get('confirmedOnly') else "pt.confidence IN ('pending','confirmed')"
        return f'''EXISTS(SELECT 1 FROM page_times pt WHERE pt.document_id=d.id AND pt.scan_page_no={page}
            AND pt.year_int<=:hi AND COALESCE(pt.year_end_int,pt.year_int)>=:lo AND {confidence})'''

    def execute(self, sql, **params):
        prefix = 'WITH ' + ','.join(self.ctes) + ' ' if self.ctes else ''
        return self.conn.execute(prefix + sql, self.params | params)

    def document_ids(self):
        branches = []
        for branch in self.branches:
            anchor = next((entry[2] for entry in branch if entry[2]), None)
            tests = ' AND '.join(entry[1] for entry in branch) or '1'
            if anchor:
                branches.append(f'''SELECT d.id AS doc_id FROM {anchor} a JOIN documents d ON d.id=a.doc_id
                    WHERE ({tests}) AND {self.time_test()}''')
            else:
                eligible = f'EXISTS(SELECT 1 FROM pages a WHERE a.document_id=d.id AND {self.time_test()})' if self.timed else '1'
                branches.append(f'''SELECT d.id AS doc_id FROM documents d
                    WHERE d.id IN (SELECT value FROM json_each(:base)) AND ({tests}) AND {eligible}''')
        return {row[0] for row in self.execute('SELECT DISTINCT doc_id FROM (' + ' UNION ALL '.join(branches) + ')')}

    def hit_sql(self):
        union = ' UNION ALL '.join(f'SELECT doc_id,page_no,score FROM {name}' for name in self.positives)
        expression = ' OR '.join('(' + (' AND '.join(entry[1] for entry in branch) or '1') + ')' for branch in self.branches)
        return f'''SELECT a.doc_id,a.page_no,SUM(a.score) AS score FROM ({union}) a
            JOIN documents d ON d.id=a.doc_id
            WHERE d.id IN (SELECT value FROM json_each(:result_ids)) AND {self.time_test()} AND ({expression})
            GROUP BY a.doc_id,a.page_no'''


def _filter_years(ids, docs, query):
    if query.get('unknownYearOnly'):
        return {i for i in ids if docs[i]['year'] is None}
    if query.get('pubFrom') or query.get('pubTo'):
        lo, hi = int(query.get('pubFrom') or 1), int(query.get('pubTo') or 9999)
        return {i for i in ids if docs[i]['year'] is not None and lo <= docs[i]['year'] <= hi}
    return ids


def execute(conn, query, scope=None, offset=0, limit=50, sort='id', descending=False, metadata_cache=None, analysis=None, ids_only=False, *, check_cancel=lambda: None, sort_progress=False, check_paragraphs=None, order_ids=None):
    if query.get("textSource","adopted") != "adopted":
        from .edition_search import catalogue
        return catalogue(conn,query,scope,offset,limit,sort,descending,ids_only=ids_only,check=check_cancel)
    rows = validate(query, scope, offset, limit, sort)
    resumable = sort_progress and not ids_only and metadata_cache is not None
    if resumable:
        # Keep only one unfinished ID list. Never retain the search input,
        # bodies or a live connection across batches. Revalidate the final
        # result and its order on a fresh snapshot before publishing rows.
        signature = hashlib.sha256(json.dumps([query, scope, offset, limit, sort, descending], sort_keys=True).encode()).digest()
        work = metadata_cache.pending_sort
        if work and work[0] == signature:
            if work[2] == 'rows':
                pending = prepare_visible_rows(conn, work[1], metadata_cache, check_cancel)
            else:
                _, pending = status_sort_keys(conn, work[1], sort, metadata_cache, True, check_cancel)
            if pending:
                return pending_response(metadata_cache, signature, work[1], pending)
        metadata_cache.pending_sort = None
    anchor = next((row for row in rows if row['field'] == 'fulltext' and row['op'] == 'contains' and row.get('junction') != 'NOT'), None)
    has_or = any(row.get('junction') == 'OR' for row in rows[1:])
    fast = anchor is not None and not has_or
    options = catalogue_options(conn, scope)
    # Apply selective non-FTS filters (custom fields, item_time, AND-only metadata rows)
    # BEFORE running the FTS anchor so narrow queries never scan 300k+ FTS postings.
    selected = scope
    conditions = query.get("customConditions", [])
    if conditions:
        matched = catalogue_fields.matching_ids(conn, conditions)
        selected = sorted(matched if selected is None else matched.intersection(selected))
    if query.get('itemTimeFrom') or query.get('itemTimeTo'):
        time_matched = item_time.matching_doc_ids(conn, query.get('itemTimeFrom', ''), query.get('itemTimeTo', ''))
        selected = sorted(time_matched if selected is None else time_matched.intersection(selected))
    if not has_or:
        meta_conds = []
        for row in rows:
            if row['field'] != 'fulltext' and row.get('junction') != 'NOT':
                field = 'pub_place' if row['field'] == 'place' else row['field']
                meta_conds.append(FieldCond(field, row['value'], row['op']))
        if meta_conds:
            meta_matched = resolve_doc_ids(conn, DocFilter(conds=tuple(meta_conds)), selected)
            selected = meta_matched
    if fast and selected != []:
        selected = anchored_documents(conn, query, selected, anchor)
    check_cancel()
    docs = basic_metadata(conn, selected)
    check_cancel()
    isbn = str(query.get('isbn', '')).replace('-', '').replace(' ', '').upper()
    base = [doc_id for doc_id, doc in docs.items()
            if (not isbn or doc['isbn'].replace('-', '').replace(' ', '').upper() == isbn)
            and (not query.get('docType') or doc['type'] == query['docType'])
            and (not query.get('tag') or query['tag'] in doc['tags'])]
    empty = {'rows': [], 'total': 0, 'ids': [], 'hits': {}, 'totalHits': 0, 'publication': [], **options}
    if not base:
        return [] if ids_only else empty
    plan = PagePlan(conn, rows, query, base)
    ids = set(base) if not plan.timed and (not rows or (fast and len(rows) == 1)) else plan.document_ids()
    paragraph_mode = query.get('matchUnit','page') == 'paragraph' and bool(plan.positives)
    if paragraph_mode:
        if analysis is None:raise ValueError('同段落和词次排序需要桌面词次统计接口。')
        if check_paragraphs is not None:
            # Bounded, synchronous readers can limit their analysis to the
            # requested years. Desktop needs all years for its timeline.
            ids = _filter_years(ids, docs, query)
            check_paragraphs(len(ids))
        if len(ids) > 4096:raise ValueError('一次同段统计最多4096篇，请先圈定范围；页级检索仍可使用。')
        missing = [ident for ident in ids if analysis.get(docs[ident]) is None]
        if missing:
            return empty | {'analysisPending': analysis.status(ids, docs)}
        ids = {ident for ident in ids if analysis.get(docs[ident])['matches']}
    year_map = {doc_id:docs[doc_id]['year'] for doc_id in ids}
    publication = publication_rows(year_map.values())
    ids = _filter_years(ids, docs, query)
    if len(ids) > MAX_IDS and not ids_only:
        raise ValueError('文献结果过多，请缩小范围。')
    if not ids:
        return [] if ids_only else empty | {'publication': publication}
    if sort == 'occurrences' and plan.positives:
        if analysis is None:raise ValueError('同段落和词次排序需要桌面词次统计接口。')
        if not paragraph_mode and hasattr(analysis, 'prepare_counts'):
            analysis.prepare_counts(ids)
        if any(analysis.get(docs[ident]) is None for ident in ids):
            return empty | {'analysisPending': analysis.status(ids, docs, page_ids=sorted(ids)[:limit])}
    if sort in {'pages', 'ocr', 'vector'}:
        status_ids = sorted(ids)
        status_keys, pending = status_sort_keys(conn, status_ids, sort, metadata_cache, resumable, check_cancel)
        if pending:
            return pending_response(metadata_cache, signature, status_ids, pending)
    counts, scores = {}, {}
    result_ids = json.dumps(sorted(ids))
    if plan.positives:
        for row in plan.execute(f'SELECT doc_id,COUNT(*) AS n,MIN(score) AS score FROM ({plan.hit_sql()}) GROUP BY doc_id', result_ids=result_ids, base=result_ids):
            counts[row['doc_id']], scores[row['doc_id']] = row['n'], row['score']
    if paragraph_mode:
        counts = {ident: len(analysis.get(docs[ident])['pages']) for ident in ids}
    check_cancel()
    # Use one normalized key per record; the bounded cache is local to this
    # query and eliminates repeated script conversion for categorical fields.
    normalized = lru_cache(maxsize=4096)(normalize)

    def value(doc_id):
        check_cancel()
        if sort == 'relevance':return scores.get(doc_id)
        if sort == 'hits':return counts.get(doc_id, 0)
        if sort == 'occurrences':return analysis.get(docs[doc_id])['count'] if plan.positives else 0
        if sort in {'pages', 'ocr', 'vector'}:return status_keys.get(doc_id, False)
        item = docs[doc_id][sort]
        return normalized(item) if isinstance(item, str) else item

    if order_ids is not None:
        ordered = order_ids(ids, docs)
    elif sort.startswith(catalogue_fields.PREFIX):
        ordered = catalogue_fields.sort_ids(conn, ids, sort[len(catalogue_fields.PREFIX):], descending)
    elif sort == 'itemTime':
        ordered = item_time.sort_doc_ids(conn, ids, descending)
    elif sort == 'id':
        ordered = sorted(ids, reverse=bool(descending))
    elif sort in {'year', 'relevance'}:
        keys = {did: value(did) for did in sorted(ids)}
        ordered = sorted((did for did in keys if keys[did] is not None), key=keys.get, reverse=bool(descending))
        ordered.extend(did for did in keys if keys[did] is None)
    else:
        ordered = sorted(sorted(ids), key=value, reverse=bool(descending))
    check_cancel()
    if ids_only=="metrics":
        return {"ids":ordered,"counts":counts,"scores":scores,"publication":year_map}
    if ids_only:
        return ordered
    page_ids = ordered[offset:offset + limit]
    if resumable:
        pending = prepare_visible_rows(conn, page_ids, metadata_cache, check_cancel)
        if pending:
            return pending_response(metadata_cache, signature, page_ids, pending)
    hydrated = hydrated_metadata(conn, page_ids, metadata_cache, check_cancel=check_cancel)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalogue_values'").fetchone():
        custom = catalogue_fields.document_values(conn, page_ids, brief=True)
        for did in page_ids:
            hydrated[did] = dict(hydrated[did], customValues=custom.get(did, {}), entryOrigin=docs[did].get('entryOrigin','import'))
    hit_rows = defaultdict(list)
    if plan.positives and page_ids:
        page_ids_json = json.dumps(page_ids)
        for row in plan.execute(plan.hit_sql() + ' ORDER BY a.doc_id,a.page_no', result_ids=page_ids_json, base=page_ids_json):
            hit_rows[row['doc_id']].append((row['page_no'], row['score']))
    if paragraph_mode:
        for ident in page_ids:
            allowed = set(analysis.get(docs[ident])['pages'])
            hit_rows[ident] = [item for item in hit_rows[ident] if item[0] in allowed]
    terms = positive_terms(rows)
    hits = {}
    for doc_id in page_ids:
        pages = [number for number, _ in hit_rows[doc_id]]
        labels = {str(row[0]): row[1] for row in conn.execute('''SELECT scan_page_no,book_page_label FROM page_labels
            WHERE document_id=? AND scan_page_no IN (SELECT value FROM json_each(?))''', (doc_id, json.dumps(pages)))} if pages else {}
        # The result table needs one representative page; the dock reads any
        # remaining pages explicitly instead of preparing unused group cards.
        best = [number for number, _ in sorted(hit_rows[doc_id], key=lambda item: (item[1], item[0]))[:1]]
        previews = []
        if best:
            locations=analysis.get(docs[doc_id]).get('firstLocations',{}) if paragraph_mode else {}
            values = {row[0]: preview(row[1] or '', terms, row[0], labels.get(str(row[0])), row[2],locations.get(str(row[0]))) for row in conn.execute('''SELECT page_no,ocr_text,ocr_text_norm FROM pages WHERE document_id=?
                AND page_no IN (SELECT value FROM json_each(?))''', (doc_id, json.dumps(best)))}
            previews = [values[number] for number in best]
        first = previews[0] if previews else {'snippet': '', 'segments': []}
        hits[str(doc_id)] = {'pages': pages, 'labels': labels, 'snippet': first['snippet'], 'segments': first['segments'],
                             'previews': previews, 'count': len(pages), 'bestPage': best[0] if best else None}
    result = {'rows': [hydrated[doc_id] for doc_id in page_ids], 'total': len(ordered), 'ids': ordered,
              'hits': hits, 'totalHits': sum(counts.values()), 'publication': publication, **options}
    if analysis is not None and plan.positives:
        result['statistics'] = analysis.status(ordered, docs, page_ids=page_ids)
    return bounded(result)
