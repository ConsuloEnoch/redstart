"""Cancellable, read-only occurrence summaries and source-unit navigation."""
from __future__ import annotations

from collections import Counter, OrderedDict
from copy import deepcopy
import base64
import hashlib
import sys
import heapq
import json
import sqlite3
import threading

from src import edition_scope, reader
from src.search_expression import compile_expression, literal_filter, _literal_word
from src.search_sections import analyze_page, atoms, count_page_occurrences, source_blocks, unit_key, indexed_tokens, occurrence_ranges
from src.textnorm import normalize, segment
from .catalogue_service import MAX_IDS, basic_metadata, bounded, validate
from .catalogue_query import PagePlan

MAX_ANALYSIS_DOCS = 4096
MAX_PARAGRAPH_DOCS = MAX_ANALYSIS_DOCS
MAX_PAGE_COUNT_DOCS = MAX_IDS
MAX_BATCH_SUMMARY_DOCS = 500


def public_summary(value):
    return deepcopy({key:item for key,item in value.items() if key!='firstLocations'})


def query_key(query):
    if isinstance(query,dict):query={'matchUnit':'page',**query}
    return hashlib.sha256(json.dumps(query, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


class AnalysisCache:
    def __init__(self):
        self.lock = threading.RLock()
        self.summaries = OrderedDict()
        self.summary_sizes = {}
        self.summary_bytes = 0
        self.units = OrderedDict()
        self.unit_bytes = 0
        # Totals drive global ordering. Retain term detail only for recent
        # pages, and recompute visible details on eviction in the same snapshot.
        self.batch_counts = OrderedDict()
        self.batch_bytes = 0
        self.detail = OrderedDict()
        self.detail_bytes = 0

    def get(self, key, *, units=False, internal=False):
        with self.lock:
            store = self.units if units else self.summaries
            value = store.get(key)
            if value is not None:store.move_to_end(key)
            return value[1] if units and value is not None else value if internal else public_summary(value) if value is not None else None

    @staticmethod
    def _total_bytes(bucket):
        return sys.getsizeof(bucket) + 72 * len(bucket)

    def get_batch(self, generation, epoch, qhash, doc_id):
        key = (generation, epoch, qhash)
        with self.lock:
            bucket = self.batch_counts.get(key)
            if bucket is None or doc_id not in bucket:
                return None
            self.batch_counts.move_to_end(key)
            detail = self.detail.get((key, doc_id))
            return bucket[doc_id], detail[1] if detail is not None else None

    def put_batch(self, generation, epoch, qhash, items):
        key = (generation, epoch, qhash)
        with self.lock:
            bucket = self.batch_counts.get(key)
            if bucket is None:
                bucket = {}
                self.batch_counts[key] = bucket
            else:
                self.batch_bytes -= self._total_bytes(bucket)
                self.batch_counts.move_to_end(key)
            for did, (total, pairs) in items.items():
                bucket[did] = total
                item_key = (key, did)
                self.detail_bytes -= self.detail.pop(item_key, (0,))[0]
                size = 512 + sum(256 + 4 * len(text) for text, _ in pairs)
                self.detail[item_key] = (size, pairs)
                self.detail_bytes += size
            self.batch_bytes += self._total_bytes(bucket)
            while self.batch_bytes > 48 * 1024**2 or len(self.batch_counts) > 16:
                _, old = self.batch_counts.popitem(last=False)
                self.batch_bytes -= self._total_bytes(old)
            while self.detail_bytes > 8 * 1024**2 or len(self.detail) > 2048:
                _, (size, _) = self.detail.popitem(last=False)
                self.detail_bytes -= size

    def put(self, key, summary, units):
        encoded = len(json.dumps(units, ensure_ascii=False).encode())
        summary_size = len(json.dumps(summary,ensure_ascii=False).encode())*4
        with self.lock:
            self.summary_bytes-=self.summary_sizes.pop(key,0)
            self.summaries[key] = summary
            self.summary_sizes[key]=summary_size;self.summary_bytes+=summary_size
            self.summaries.move_to_end(key)
            while len(self.summaries)>8192 or self.summary_bytes>64*1024*1024:
                old,_=self.summaries.popitem(last=False);self.summary_bytes-=self.summary_sizes.pop(old)
            if encoded <= 32 * 1024 * 1024:
                if key in self.units:self.unit_bytes -= self.units.pop(key)[0]
                self.units[key] = (encoded, units); self.unit_bytes += encoded
                while self.unit_bytes > 32 * 1024 * 1024 or len(self.units) > 64:
                    _, old = self.units.popitem(last=False); self.unit_bytes -= old[0]


def cache_for(desktop):
    with desktop._guard:
        if not hasattr(desktop, '_search_analysis'):desktop._search_analysis = AnalysisCache()
        return desktop._search_analysis


def cache_key(generation, epoch, query, doc, pages=None):
    return generation, epoch, query_key(query), doc['id'], doc.get('uuid'), doc['readerRevision'], None if pages is None else query_key(pages)


def unit_occurrences(text, normalized, unit, terms, query, check):
    start,stop=unit['from'],max(unit['to'],unit.get('matchTo',unit['to']))
    value=normalized[start:stop]
    tokens=indexed_tokens(value,check) if any(not _literal_word(term.text) for term in terms) else None
    def stream(term,number):
        for left,right in occurrence_ranges(value,term,tokens,check):
            left+=start;right+=start
            if left>=unit['to']:continue
            if query.get('matchUnit','page')=='paragraph' and right>unit['to']:continue
            yield (left,right,number,term.text)
    yield from heapq.merge(*(stream(term,index) for index,term in enumerate(terms)))


def section_excerpt(text, unit):
    """Bounded context marks the known exact first occurrence, never substrings."""
    first = unit['range']
    start = max(unit['from'], first['start'] - 32)
    stop = min(len(text), max(unit['to'], unit.get('matchTo',unit['to'])), start + 180)
    points = sorted({start, stop, max(start,min(stop,first['start'])), max(start,min(stop,first['end']))})
    segments = [{'text':text[left:right].replace('\n',' ').replace('\r',' '),
                 'hit':left>=first['start'] and right<=first['end']}
                for left,right in zip(points,points[1:]) if right>left]
    if start>unit['from']:segments.insert(0,{'text':'…','hit':False})
    if stop<max(unit['to'],unit.get('matchTo',unit['to'])):segments.append({'text':'…','hit':False})
    return {'snippet':''.join(item['text'] for item in segments),'segments':segments}


class AnalysisView:
    def __init__(self, desktop, epoch, query, conn=None):
        self.conn = conn
        self.desktop, self.epoch, self.query = desktop, epoch, query
        self.cache = cache_for(desktop)
        self.query_hash = query_key(query)
        self.paragraph_mode = (isinstance(query, dict) and query.get('matchUnit', 'page') == 'paragraph')

    def get(self, doc):
        full = self.cache.get((self.desktop.generation,self.epoch,self.query_hash,doc['id'],doc.get('uuid'),doc['readerRevision'],None),internal=True)
        if full is not None or self.paragraph_mode:
            return full
        compact = self.cache.get_batch(self.desktop.generation, self.epoch, self.query_hash, doc['id'])
        if compact is None:
            return None
        total, term_pairs = compact
        return {
            'docId': doc['id'], 'documentUuid': doc.get('uuid'), 'libraryUuid': None,
            'documentRevision': doc['readerRevision'], 'matches': True,
            'count': total, 'terms': None if term_pairs is None else [{'text': t, 'count': c} for t, c in term_pairs],
            'paragraphs': 0, 'pages': [], 'firstLocations': {},
        }

    def describe(self, ids, docs):
        return [{'id': ident, 'uuid': docs[ident].get('uuid'), 'revision': docs[ident]['readerRevision']} for ident in sorted(ids)]

    def status(self, ids, docs, *, page_ids=None):
        if self.paragraph_mode:
            if len(ids) > MAX_PARAGRAPH_DOCS:
                return {'epoch':self.epoch,'queryKey':self.query_hash,'documents':[],'ready':{},'complete':False,'limited':True,'totalOccurrences':None}
            ready = {str(ident): public_summary(value)|{'pages':[]} for ident in ids if (value := self.get(docs[ident])) is not None}
            complete = len(ready) == len(ids)
            return {'epoch': self.epoch, 'queryKey': self.query_hash, 'documents': self.describe(ids, docs), 'ready': ready,
                    'complete': complete, 'limited': False,
                    'totalOccurrences': sum(value['count'] for value in ready.values()) if complete else None}

        # Page-level fast batch counting supports up to MAX_PAGE_COUNT_DOCS (200k).
        if len(ids) > MAX_PAGE_COUNT_DOCS:
            return {'epoch':self.epoch,'queryKey':self.query_hash,'documents':[],'ready':{},'complete':False,'limited':True,'totalOccurrences':None}

        visible_list = list(page_ids) if page_ids is not None else []
        visible_set = set(visible_list)
        keep_all_ready = len(ids) <= 500 and self.conn is None
        missing_detail = []
        ready = {}
        pending_visible = []
        pending_rest = []
        completed_docs = 0
        completed_occ = 0
        for ident in ids:
            value = self.get(docs[ident])
            if value is not None:
                completed_docs += 1
                completed_occ += value['count']
                if keep_all_ready or ident in visible_set:
                    ready[str(ident)] = public_summary(value) | {'pages': []}
                    if value["terms"] is None:
                        missing_detail.append(ident)
            else:
                if ident in visible_set:
                    pending_visible.append(ident)
                else:
                    pending_rest.append(ident)
        complete = completed_docs == len(ids)
        if missing_detail and self.conn is not None:
            details = batch_count_documents(self.conn, self.query, missing_detail)
            self.cache.put_batch(self.desktop.generation, self.epoch, self.query_hash, details)
            for did, (_, pairs) in details.items():
                ready[str(did)]["terms"] = [{"text": text, "count": n} for text, n in pairs]
        # The result already includes its ordered IDs. For large lists a mask
        # represents unfinished positions without sending every ID twice.
        pending = {'pendingIds': [*pending_visible, *pending_rest]}
        if isinstance(ids, list) and len(ids) > 32_768 and not complete:
            remaining = set(pending['pendingIds'])
            mask = bytearray((len(ids) + 7) // 8)
            for index, did in enumerate(ids):
                if did in remaining:
                    mask[index // 8] |= 1 << (index % 8)
            pending = {'pendingMask': base64.b64encode(mask).decode("ascii")}
        return {
            'epoch': self.epoch,
            'queryKey': self.query_hash,
            'batchMode': True,
            'totalDocs': len(ids),
            'completedDocs': completed_docs,
            'completedOccurrences': completed_occ,
            **pending, **pack_terms(ready),
            'documents': self.describe(ids, docs) if len(ids) <= MAX_PARAGRAPH_DOCS else [],
            'ready': ready,
            'complete': complete,
            'limited': False,
            'totalOccurrences': completed_occ if complete else None,
        }


def _unit_matches(real, query, doc_id, plan, blocks, normalized, check):
    """Positive rows are local; exclusions and metadata retain document scope."""
    all_units = set(range(len(blocks)))
    constants = {}
    for index, (row, predicate, positive) in enumerate(plan.rows):
        if positive is None:
            constants[index] = bool(plan.execute('SELECT 1 FROM documents d WHERE d.id=:analysis_doc AND (' + predicate + ')', analysis_doc=doc_id).fetchone())
    selected = {}
    with sqlite3.connect(':memory:') as memory:
        memory.execute('CREATE TABLE pages(id INTEGER PRIMARY KEY,ocr_text_norm TEXT)')
        memory.execute('CREATE VIRTUAL TABLE pages_fts USING fts5(text)')
        for index, block in enumerate(blocks):
            if index % 32 == 0:check()
            value = normalized[block['from']:block['to']]
            memory.execute('INSERT INTO pages VALUES(?,?)', (index, value))
            memory.execute('INSERT INTO pages_fts(rowid,text) VALUES(?,?)', (index, segment(value)))
        for index, (row, _, positive) in enumerate(plan.rows):
            check()
            if positive is None:selected[index] = all_units if constants[index] else set(); continue
            if row['op'] in {'eq', 'prefix'}:
                value = normalize(row['value'])
                selected[index] = {at for at, block in enumerate(blocks)
                    if (normalized[block['from']:block['to']].rstrip('\r\n') == value if row['op'] == 'eq' else normalized[block['from']:block['to']].startswith(value))}
            else:
                mode, near = row.get("mode", "or"), row.get("near", 5)
                guard, args = literal_filter(row['value'], mode=mode, near=near)
                sql = 'SELECT p.id FROM pages_fts JOIN pages p ON p.id=pages_fts.rowid WHERE pages_fts MATCH ?'
                if guard:sql += ' AND (' + guard + ')'
                selected[index] = {value[0] for value in memory.execute(sql, [compile_expression(row['value'], mode=mode, near=near), *args])}
    branches = [set(all_units)]
    metadata_branch = [[]]
    for index, (row, _, positive) in enumerate(plan.rows):
        if index and row.get('junction') == 'OR':branches.append(set(all_units)); metadata_branch.append([])
        branches[-1] &= selected[index]
        metadata_branch[-1].append((positive, constants.get(index, False)))
    matched = set().union(*branches) if branches else all_units
    pure_metadata = any(all(positive is None and value for positive, value in branch) for branch in metadata_branch)
    return matched, pure_metadata


def analyze_document(conn, query, doc_id, *, pages=None, check=lambda: None, unit_window=None):
    rows = validate(query, None, 0, 50, 'id')
    doc = basic_metadata(conn, [doc_id]).get(doc_id)
    if doc is None:raise ValueError('文献已不存在，请刷新检索。')
    plan = PagePlan(conn, rows, query, [doc_id])
    matches = doc_id in plan.document_ids()
    if pages is not None:
        if not isinstance(pages, list) or len(pages) > 200_000 or any(type(value) is not int or value < 1 for value in pages):raise ValueError('命中页快照无效。')
        addresses = sorted(set(pages))
        matches = True
    elif matches and plan.positives:
        addresses = [row['page_no'] for row in plan.execute(plan.hit_sql() + ' ORDER BY a.page_no', result_ids=json.dumps([doc_id]))]
    else:addresses = []
    terms = atoms(rows)
    counts = Counter(); units = []; matched_pages = []; first_locations = {}
    total_units = 0
    paragraph_mode = query.get('matchUnit', 'page') == 'paragraph'
    paragraph_matches = False
    pure_metadata = False
    if paragraph_mode:
        # Empty documents/metadata-only OR branches still belong to the result.
        _, pure_metadata = _unit_matches(conn, query, doc_id, plan, [], '', check)
    for number in addresses:
        check()
        page = conn.execute('''SELECT p.id,p.uuid,p.page_no,p.ocr_text,p.ocr_text_norm,l.book_page_label FROM pages p
            LEFT JOIN page_labels l ON l.document_id=p.document_id AND l.scan_page_no=p.page_no
            WHERE p.document_id=? AND p.page_no=?''', (doc_id, number)).fetchone()
        if page is None:continue
        text = page['ocr_text'] or ''
        if len(text)>reader.MAX_PAGE_TEXT:raise ValueError('单页正文超过阅读接口预算，暂不能统计精确词次。')
        normalized = page['ocr_text_norm'] if page['ocr_text_norm'] is not None else normalize(text)
        allowed = None
        if paragraph_mode:
            blocks = source_blocks(text, check)
            allowed, metadata = _unit_matches(conn, query, doc_id, plan, blocks, normalized, check)
            paragraph_matches |= bool(allowed); pure_metadata |= metadata
        result = analyze_page(text, normalized, terms, allowed=allowed, check=check)
        counts.update(result['terms'])
        if result['rows']:
            matched_pages.append(number)
            first=result['rows'][0]
            first_locations[str(number)]={'range':first['range'],'from':first['from'],'to':first['to']}
        rows_to_send = result['rows']
        if unit_window is not None:
            start, stop = unit_window
            rows_to_send = rows_to_send[max(0, start - total_units):max(0, stop - total_units)]
        total_units += len(result['rows'])
        if not rows_to_send:
            continue
        version = reader.text_hash(text)
        for block in rows_to_send:
            units.append(block | {'id': unit_key(page['id'], version, block['from'], block['to']),
                'pageNo': number, 'pageId': page['id'], 'pageUuid': page['uuid'], 'label': page['book_page_label'], 'textVersion': version})
    summary = {'docId': doc_id, 'documentUuid': doc.get('uuid'), 'libraryUuid': reader.library_uuid(conn),
        'documentRevision': doc['readerRevision'], 'matches': matches and (not paragraph_mode or paragraph_matches or pure_metadata),
        'count': sum(counts.values()), 'terms': [{'text': term.text, 'count': counts[term.text]} for term in terms],
        'paragraphs': total_units, 'pages': matched_pages,
        'firstLocations':first_locations}
    check()
    return summary, units


def batch_count_documents(conn, query, doc_ids: list[int], check=lambda: None) -> dict[int, tuple[int, tuple[tuple[str, int], ...]]]:
    """Compute exact page-level occurrence counts for a batch of up to 500 documents."""
    if query.get('matchUnit', 'page') != 'page':
        raise ValueError('批量词次统计仅支持同页匹配。')
    rows = validate(query, None, 0, 50, 'id')
    terms = atoms(rows)
    unique_ids = list(dict.fromkeys(doc_ids))
    if not unique_ids:
        return {}
    if not terms:
        return {did: (0, ()) for did in unique_ids}

    plan = PagePlan(conn, rows, query, unique_ids)
    if not plan.positives:
        return {did: (0, ()) for did in unique_ids}

    batch_json = json.dumps(unique_ids)
    matched_by_doc: dict[int, set[int]] = {did: set() for did in unique_ids}
    for row in plan.execute(plan.hit_sql(), result_ids=batch_json, base=batch_json):
        matched_by_doc.setdefault(int(row['doc_id']), set()).add(int(row['page_no']))
    check()

    # Fetch ONLY the exact matched (doc_id, page_no) pages via (document_id, page_no)
    # index; read length(ocr_text) + ocr_text_norm to verify length invariance without
    # allocating raw ocr_text unless ocr_text_norm is missing.
    doc_counters: dict[int, Counter] = {did: Counter() for did in unique_ids}
    matched_pairs = [
        [did, pno]
        for did in unique_ids
        for pno in sorted(matched_by_doc.get(did, ()))
    ]
    if matched_pairs:
        sql = '''SELECT p.document_id, p.page_no, length(COALESCE(p.ocr_text,'')) AS raw_len,
                        p.ocr_text_norm, CASE WHEN p.ocr_text_norm IS NULL THEN p.ocr_text ELSE NULL END AS raw_fallback
                 FROM json_each(?) AS t
                 JOIN pages p
                   ON p.document_id = CAST(json_extract(t.value, '$[0]') AS INTEGER)
                  AND p.page_no = CAST(json_extract(t.value, '$[1]') AS INTEGER)'''
        processed = 0
        for row in conn.execute(sql, (json.dumps(matched_pairs),)):
            did = int(row[0])
            processed += 1
            if processed % 16 == 0:
                check()
            raw_len = int(row[2] or 0)
            if raw_len > reader.MAX_PAGE_TEXT:
                raise ValueError('单页正文超过阅读接口预算，暂不能统计精确词次。')
            norm = row[3]
            if norm is None:
                raw_text = row[4] or ''
                page_counts = count_page_occurrences(raw_text, None, terms, check=check)
            else:
                page_counts = count_page_occurrences(raw_len, norm, terms, check=check)
            if page_counts:
                doc_counters[did].update(page_counts)
    check()
    result: dict[int, tuple[int, tuple[tuple[str, int], ...]]] = {}
    for did in unique_ids:
        cnt = doc_counters[did]
        term_pairs = tuple((t.text, int(cnt[t.text])) for t in terms if cnt[t.text])
        result[did] = (sum(c for _, c in term_pairs), term_pairs)
    return result


def pack_terms(rows):
    """Switch large breakdowns to one dictionary per response, keeping all positive terms."""
    if sum(40 + 4 * len(item["text"]) for row in rows.values()
           for item in (row.get("terms") or ())) < 512 * 1024:
        return {}
    keys = {}
    for row in rows.values():
        row["termRefs"] = [
            [keys.setdefault(item["text"], len(keys)), item["count"]]
            for item in row.get("terms") or () if item["count"]
        ]
        row["terms"] = []
    return {"termTable": list(keys)}


class SynchronousAnalysis:
    """CLI, MCP and export share batch counting without a persistent desktop host."""
    def __init__(self, conn, query, check=lambda: None):
        self.conn, self.query, self.check = conn, query, check
        self.items = {}

    def prepare_counts(self, ids):
        missing = sorted(set(ids).difference(self.items))
        for start in range(0, len(missing), MAX_BATCH_SUMMARY_DOCS):
            self.check()
            batch = missing[start:start + MAX_BATCH_SUMMARY_DOCS]
            counts = batch_count_documents(self.conn, self.query, batch, check=self.check)
            self.items.update({did: {'count': count} for did, (count, _) in counts.items()})

    def get(self, doc):
        did = doc['id']
        if did not in self.items:
            self.items[did] = analyze_document(self.conn, self.query, did, check=self.check, unit_window=(0, 0))[0]
        return self.items[did]

    def status(self, ids, docs, *, page_ids=None):
        complete = all(did in self.items for did in ids)
        return {"limited": False, "complete": complete, "documents": [],
                "ready": {str(did): {"count": self.items[did]["count"]} for did in page_ids or () if did in self.items},
                "totalOccurrences": sum(self.items[did]["count"] for did in ids) if complete else None}


def read_analysis(desktop, conn, generation, epoch, params, check):
    query = params.get('query', {})
    operation = params.get('operation', 'summary')
    if operation == 'batch-summary':
        if params.get('epoch') not in (None, epoch):
            raise ValueError('资料库已更新，请刷新检索后重试词次统计。')
        raw_ids = params.get('doc_ids')
        if (not isinstance(raw_ids, list) or not 1 <= len(raw_ids) <= MAX_BATCH_SUMMARY_DOCS
                or any(type(x) is not int or x < 1 for x in raw_ids)):
            raise ValueError(f'批量词次统计请选择 1–{MAX_BATCH_SUMMARY_DOCS} 部有效文献。')
        qhash = query_key(query)
        cache = cache_for(desktop)
        computed = batch_count_documents(conn, query, raw_ids, check=check)
        check()
        counts = {
            str(did): {'count': total, 'terms': [{'text': t, 'count': c} for t, c in pairs]}
            for did, (total, pairs) in computed.items()
        }
        response = bounded({
            'epoch': epoch, 'queryKey': qhash, 'generation': generation,
            'counts': counts, **pack_terms(counts),
        })
        check()
        cache.put_batch(generation, epoch, qhash, computed)
        return response
    doc_id = reader._id(params.get('doc_id'), '文献')
    doc = basic_metadata(conn, [doc_id]).get(doc_id)
    if not doc or params.get('document_uuid') not in (None, doc.get('uuid')) or params.get('library_uuid') not in (None, reader.library_uuid(conn)):
        raise ValueError('词次所属资料或身份已改变，请重新检索。')
    if params.get('document_revision') not in (None, doc['readerRevision']):raise ValueError('正文已更新，旧词次快照已失效，请重新检索。')
    if params.get('epoch') not in (None, epoch):raise ValueError('资料库已更新，请刷新检索后重试词次统计。')
    pages = params.get('pages')
    key = cache_key(generation, epoch, query, doc, pages)
    cache = cache_for(desktop)
    summary = cache.get(key)
    units = cache.get(key, units=True)
    operation = params.get('operation', 'summary')
    if operation not in ('summary','sections','occurrences','ranges'):raise ValueError('词次读取操作无效。')
    offset, limit = params.get('offset', 0), params.get('limit', 20)
    maximum = 1000 if operation=='ranges' else 128 if operation=='sections' else 20
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= maximum:raise ValueError('段落批读参数无效。')
    if summary is None or operation != 'summary' and units is None:
        summary, units = analyze_document(conn, query, doc_id, pages=pages, check=check)
        check(); cache.put(key, summary, units)
    identity = {'epoch': epoch, 'queryKey': query_key(query), 'generation': generation}
    if operation == 'summary':return bounded(public_summary(summary) | identity)
    if operation == 'ranges':
        if not isinstance(pages,list) or len(pages)!=1:raise ValueError('高亮范围请选择一个真实扫描页。')
        page=conn.execute('SELECT id,ocr_text,ocr_text_norm FROM pages WHERE document_id=? AND page_no=?',(doc_id,pages[0])).fetchone()
        if page is None:raise ValueError('扫描页已不存在。')
        text=page[1] or '';version=reader.text_hash(text)
        if params.get('version')!=version:raise ValueError('命中正文版本已改变，请重新载入。')
        normalized=page[2] if page[2] is not None else normalize(text)
        terms=atoms(validate(query,None,0,50,'id'))
        output=[];seen=0
        for unit in units or []:
            if seen+unit['count']<=offset:seen+=unit['count'];continue
            for item in unit_occurrences(text,normalized,unit,terms,query,check):
                if seen>=offset:output.append({'start':item[0],'end':item[1]})
                seen+=1
                if len(output)==limit:break
            if len(output)==limit:break
        return bounded(identity|{'rows':output,'offset':offset,'nextOffset':offset+len(output),'total':summary['count'],'textVersion':version,'docId':doc_id,'pageNo':pages[0]})
    if operation == 'occurrences':
        unit = next((row for row in units or [] if row['id']==params.get('unit_id')),None)
        if unit is None:raise ValueError('命中段落已改变，请重新读取段落列表。')
        page=conn.execute('SELECT ocr_text,ocr_text_norm FROM pages WHERE id=? AND document_id=?',(unit['pageId'],doc_id)).fetchone()
        text=page[0] or ''
        if reader.text_hash(text)!=unit['textVersion']:raise ValueError('段落正文已更新，请重新检索。')
        normalized=page[1] if page[1] is not None else normalize(text)
        terms=atoms(validate(query,None,0,50,'id'))
        output=[]
        for number,item in enumerate(unit_occurrences(text,normalized,unit,terms,query,check)):
            if number%256==0:check()
            if number<offset:continue
            output.append({'range':{'start':item[0],'end':item[1]},'term':item[3],'index':number})
            if len(output)==limit:break
        return bounded(public_summary(summary)|identity|{'rows':output,'offset':offset,'nextOffset':offset+len(output),'total':unit['count'],
            'pageNo':unit['pageNo'],'pageId':unit['pageId'],'pageUuid':unit['pageUuid'],'textVersion':unit['textVersion'],'unitId':unit['id']})
    output = []; page_texts = {}
    for row in (units or [])[offset:offset + limit]:
        check()
        if row['pageId'] not in page_texts:
            page = conn.execute('SELECT ocr_text FROM pages WHERE id=? AND document_id=?', (row['pageId'], doc_id)).fetchone()
            text = page[0] or ''
            page_texts[row['pageId']] = text, reader.text_hash(text)
        text, version = page_texts[row['pageId']]
        if version != row['textVersion']:raise ValueError('段落正文已更新，请重新检索。')
        output.append(row | {'path': list(row['path']), 'terms':dict(row['terms']), **section_excerpt(text,row)})
    return bounded(public_summary(summary) | identity | {'rows': output, 'offset': offset, 'total': len(units or []), 'nextOffset': offset + len(output)})
