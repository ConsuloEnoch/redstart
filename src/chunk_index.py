"""Persistent dense chunks with exact cross-page source spans.

Cloud request fragments never define text chunk boundaries. Only consecutive,
selected, completed pages from one original file may contribute to one run.
"""
from __future__ import annotations

import copy
from contextlib import contextmanager,ExitStack,nullcontext
from dataclasses import dataclass
import hashlib
import heapq
import json
import math
from pathlib import Path
import re


from .db import LIB_DB_NAME, connect
from .library_lock import LibraryBusyError,library_lock,source_scope_lock
from .model_access.contracts import ModelError, ProcessingCancelled
from .model_access.embedding_endpoints import embedding_prefixes
from .textnorm import normalize

STRATEGY = 'cross-page-unicode-v1+utf8-budget-v1+opencc-v1'


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256((value if isinstance(value, str) else _json(value)).encode('utf-8')).hexdigest()


def available(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='text_chunks'").fetchone())


def page_range(value, total):
    """Return 1-based physical source pages; reject out of bounds, never clip."""
    if value is None or value == '':
        return list(range(1, total + 1))
    if not isinstance(value, str) or len(value) > 4000:
        raise ModelError('页码范围须为 2,4-6 形式。')
    result = set()
    for item in value.split(','):
        match = re.fullmatch(r'\s*(\d+)\s*(?:-\s*(\d+)\s*)?', item)
        if not match:
            raise ModelError('页码范围须为 2,4-6 形式。')
        start, end = int(match[1]), int(match[2] or match[1])
        if not 1 <= start <= end <= total:
            raise ModelError(f'页码范围超出原件的 1–{total} 页，未静默裁剪。')
        result.update(range(start, end + 1))
    return sorted(result)


def space_id(service, dimension, text_chunking, max_input_tokens=None):
    from .model_access.services import service_protocol
    from .model_access.business import embedding_input_budget
    caps = service.get('capabilities') or {}
    protocol=service_protocol(service)
    provider={'dashscope':'qwen','paddleocr-api':'paddleocr','mineru-api':'mineru','openai-compatible':'custom'}.get(protocol,protocol)
    identity = {
        'protocol': protocol, 'provider': provider,
        'model': service['model'], 'endpoint': str(service.get('base_url', '')).rstrip('/'),
        'workspace_id': service.get('workspace_id'), 'region': service.get('region'),
        'dimension': dimension, 'encoding': 'dense-float+document-query-v1',
        'normalization': STRATEGY, 'size': text_chunking.get('size', 800),
        'overlap': text_chunking.get('overlap', 100),
        'max_input_tokens': caps.get('max_input_tokens', 512),
        'legacy_prefixes': embedding_prefixes(service),
    }
    if max_input_tokens is not None or text_chunking.get('mode')=='auto':
        identity['max_input_tokens']=embedding_input_budget(service,max_input_tokens)
    if text_chunking.get('mode')=='auto':identity['chunking_mode']='auto'
    if text_chunking.get('mode') == 'structured':
        from .structured_chunks import STRATEGY as structured_strategy
        identity.update(chunking_mode=structured_strategy, segmenter=text_chunking.get('segmenter'))
    return f"space-v3:{protocol}:{service['model']}:{dimension}:{_hash(identity)[:24]}"


class ChunkEmbedder:
    """One input is one persistent chunk; there is no page-vector averaging."""
    is_chunk_embedder = True
    full_text = True

    def __init__(self, service, business, *, raw=None):
        from .model_access.business import embedding_input_budget,embedding_text_chunking
        self.service, self.business = copy.deepcopy(service), copy.deepcopy(business)
        self.dim = int(business['dimension'])
        self.max_tokens=embedding_input_budget(service,business.get('max_input_tokens'))
        prefixes = embedding_prefixes(service)
        self.document_prefix=str(prefixes.get('document_prefix',''))
        self.query_prefix=str(prefixes.get('query_prefix',''))
        self.business['text_chunking']=embedding_text_chunking(business['text_chunking'],self.max_tokens,self.document_prefix)
        self.name = space_id(service, self.dim, self.business['text_chunking'],business.get('max_input_tokens'))
        self.segment_service = None
        self.segmentation_stats = {'segmentation_pages': 0, 'segmentation_characters': 0,
                                   'segmentation_fallbacks': 0}
        if raw is None:
            from .model_access.cloud_protocols import create_raw_embedder
            caps=copy.deepcopy(service.get('capabilities') or {})
            caps['max_input_tokens']=self.max_tokens
            raw = create_raw_embedder(service, self.dim, frozen_capabilities=caps)
        self.raw_provider, self._cancel = raw, None
        self.device = 'remote'
        self.document_budget=self.max_tokens-len(self.document_prefix.encode('utf-8'))

    def set_cancel(self, callback):
        self._cancel = callback
        if hasattr(self.raw_provider, 'set_control'):
            def gate(): return not bool(callback and callback())
            cancel_only = getattr(callback, 'cancel_only', callback)
            gate.cancel_only = lambda: not bool(cancel_only and cancel_only())
            self.raw_provider.set_control(gate)

    def embed_passages(self, texts):
        from .processing import validate_vectors
        values=[normalize(text) for text in texts]
        if any(len(text.encode('utf-8'))+16>self.document_budget for text in values):
            raise ModelError('正文文本块超出所选向量输入预算；不会截断正文。')
        return validate_vectors(self.raw_provider.raw(values, query=False), len(texts), self.dim)

    embed_documents = embed_passages

    def embed_query(self, text):
        from .processing import validate_vectors
        normalized = normalize(text)
        if len(normalized.encode('utf-8')) + len(self.query_prefix.encode('utf-8')) + 16 > self.max_tokens:
            raise ModelError('查询超出所选向量模型输入预算，请缩短查询；不会截断查询。')
        return validate_vectors(self.raw_provider.raw([normalized], query=True), 1, self.dim)[0]

    def close(self):
        self.raw_provider.close()


def _runs(rows, wanted):
    run = []
    for physical, row in enumerate(rows, 1):
        value = dict(row)
        physical = value.setdefault('physical_page', physical)
        usable = physical in wanted and value['ocr_status'] == 'done' and bool((value['ocr_text'] or '').strip())
        # An edition can span several originals or contain newly split pages.
        # Never join across an original boundary or a gap in the adopted text.
        if not usable or (run and (
            value['source_file_id'] != run[-1]['source_file_id']
            or value['page_no'] != run[-1]['page_no'] + 1
            or physical != run[-1]['physical_page'] + 1
        )):
            if run: yield run
            run = []
        if usable: run.append(value)
    if run: yield run


def make_chunks(pages, *, size=800, overlap=100, max_tokens=512, control=None, structured=False):
    if type(size) is not int or type(overlap) is not int or not 0 <= overlap < size:
        raise ModelError('切块大小须为正整数，重叠须小于切块大小。')
    if type(max_tokens) is not int or max_tokens <= 16:
        raise ModelError('模型输入上限不足以容纳安全预算。')
    texts, positions, cursor = [], [], 0
    for page in pages:
        raw = page['ocr_text']
        left, right = (0, len(raw)) if structured else (len(raw) - len(raw.lstrip()), len(raw.rstrip()))
        if texts: texts.append('\n\n'); cursor += 2
        value = raw[left:right]
        texts.append(value)
        positions.append((cursor, cursor + len(value), page['id'], left, _hash(raw)))
        cursor += len(value)
    joined, start, result = ''.join(texts), 0, []
    first_page = 0
    while start < len(joined):
        if control and not control():
            raise ProcessingCancelled('已停止准备文本块。')
        end = min(len(joined), start + size)
        # The bundled t2s mappings do not expand codepoint counts or turn
        # whitespace into text. Four bytes per character is therefore an upper
        # bound. Always normalize and check the exact payload before sending.
        encoded = joined[start:end]
        if (end - start) * 4 + 16 > max_tokens:
            encoded = normalize(encoded)
        if len(encoded.encode('utf-8')) + 16 > max_tokens:
            low, high = start + 1, end
            while low <= high:
                middle = (low + high) // 2
                if len(normalize(joined[start:middle]).encode('utf-8')) + 16 <= max_tokens:
                    end = middle; low = middle + 1
                else: high = middle - 1
            if end > high: end = high
            encoded = normalize(joined[start:end])
        if end <= start:
            raise ModelError('单个字符超出模型输入预算，请检查模型能力声明。')
        while end > start and len(encoded.encode('utf-8')) + 16 > max_tokens:
            end -= 1
            encoded = normalize(joined[start:end])
        if end <= start:raise ModelError('单个字符超出模型输入预算。')
        if structured and end < len(joined):
            from .structured_chunks import sentence_end
            cut = sentence_end(joined, start, end)
            if cut != end and len(normalize(joined[start:cut]).encode('utf-8')) + 16 <= max_tokens:
                end = cut
                encoded = joined[start:end]
        text, spans = joined[start:end], []
        # Chunk starts are monotone even with overlap. Visit only the pages
        # intersected by this window and hash each source text just once.
        while first_page < len(positions) and positions[first_page][1] <= start:
            first_page += 1
        for pos in range(first_page, len(positions)):
            begin, finish, page_id, trim, digest = positions[pos]
            if begin >= end:
                break
            a, b = max(start, begin), min(end, finish)
            if b > a:
                spans.append({'page_id': page_id, 'page_start': trim + a - begin,
                              'page_end': trim + b - begin, 'chunk_start': a - start,
                              'chunk_end': b - start, 'page_text_hash': digest})
        if encoded.strip() and spans:
            result.append({'text': text, 'spans': spans})
        if end == len(joined): break
        effective_overlap = min(overlap, max(0, end - start - 1), overlap * (end - start) // size)
        start = end - effective_overlap
    return result


@contextmanager
def _write_transaction(conn,library=None,control=None):
    if library is None:library=Path(conn.execute('PRAGMA database_list').fetchone()[2]).parent
    with library_lock(library,control=control),conn:
        if not conn.in_transaction:conn.execute('BEGIN IMMEDIATE')
        yield


@dataclass
class _RunPlan:
    set_id: str
    document_id: int
    file_id: int | None
    version_id: int | None
    space: str
    dimension: int
    recipe: dict
    manifest: list
    chunks: list
    existing: bool
    active: bool
    reused: dict
    checked_epoch: int | None = None

    @property
    def pending(self):
        return [item for item in self.chunks if item['id'] not in self.reused]


def _valid_blob(row, dimension):
    if row['dim'] != dimension or not isinstance(row['vec'], bytes) or len(row['vec']) != dimension * 4:
        return False
    import numpy as np
    values = np.frombuffer(row['vec'], dtype='<f4')
    return np.isfinite(values).all() and np.any(values != 0)


def _prior_vectors(conn, plan):
    """Reuse exact encoder inputs only within this source, version and space.

    Start at the selected pages, not all the chunk sets in this library.
    Spans and chunk IDs are always built for the new manifest. The old set
    remains searchable until the new one is complete.
    """
    wanted = {(item['text_hash'], item['text']) for item in plan.chunks}
    if not wanted:
        return {}
    rows = conn.execute("""
        WITH prior AS (
          SELECT DISTINCT s.chunk_id FROM json_each(?) pages
          CROSS JOIN chunk_spans s ON s.page_id=pages.value
        )
        SELECT c.id,c.text,c.text_hash,v.dim,v.vec FROM prior
        CROSS JOIN text_chunks c ON c.id=prior.chunk_id
        CROSS JOIN text_chunk_sets cs ON cs.id=c.set_id
        CROSS JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=cs.space_id
        WHERE cs.document_id=? AND cs.source_file_id IS ? AND cs.space_id=?
          AND cs.version_id IS ? AND cs.id!=?
        """, (_json([item['page_id'] for item in plan.manifest]), plan.document_id,
              plan.file_id, plan.space, plan.version_id, plan.set_id))
    # Keep IDs only, so a large source never loads all vector blobs in RAM.
    found = {}
    for row in rows:
        key = row['text_hash'], row['text']
        if key in wanted and _valid_blob(row, plan.dimension):
            found[key] = row['id']
            wanted.discard(key)
            if not wanted:
                break
    return {item['id']: found[key] for item in plan.chunks
            if (key := (item['text_hash'], item['text'])) in found}


def _plan_run(conn, rows, embedder, *, control=None, preview=False):
    """Shared read-only plan for preview, initial embedding and recovery."""
    recipe = dict(embedder.business['text_chunking']) | {'max_tokens': embedder.document_budget, 'strategy': STRATEGY}
    manifest = [{'page_id': row['id'], 'hash': _hash(row['ocr_text']), 'physical_page': row['physical_page']} for row in rows]
    if recipe.get('mode') == 'structured':
        from .structured_chunks import STRATEGY as structured_strategy, layout_cuts, make_structured_chunks
        from .vector_spaces import require_catalogue
        require_catalogue(conn)
        recipe['strategy'] = structured_strategy
        layouts = {}
        for item, row in zip(manifest, rows):
            if control and not control():
                raise ProcessingCancelled('已停止准备分段。')
            cuts = layout_cuts(conn, row['id'], item['hash'], row['ocr_text'])
            layouts[row['id']] = cuts
            item['layout'] = _hash(cuts)
    identity = {'file': rows[0]['source_file_id'], 'space': embedder.name, 'manifest': manifest, 'recipe': recipe}
    version_id = rows[0].get('version_id')
    if version_id is not None:
        for item, row in zip(manifest, rows):
            item.update(version_id=version_id,page_no=row['page_no'],file=row['source_file_id'],revision=row.get('head_revision_id'))
        identity['version_id'] = version_id
    set_id = _hash(identity)[:32]
    saved = conn.execute('SELECT state FROM text_chunk_sets WHERE id=?', (set_id,)).fetchone()
    plan = _RunPlan(set_id, rows[0]['document_id'], rows[0]['source_file_id'], version_id,
                    embedder.name, embedder.dim, recipe, manifest, [], saved is not None,
                    bool(saved and saved['state'] == 'active'), {})
    if saved:
        # Same manifest + recipe: no need to normalize, re-cut or rewrite the run.
        for row in conn.execute("""SELECT c.id,c.text,c.text_hash,c.state,v.dim,v.vec FROM text_chunks c
                LEFT JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=?
                WHERE c.set_id=? ORDER BY c.ordinal""", (plan.space, set_id)):
            plan.chunks.append({'id': row['id'], 'text': row['text'], 'text_hash': row['text_hash']})
            if _hash(row['text']) != row['text_hash']:
                raise ModelError('索引文本块与原摘要不一致，请检查资料库后重试。')
            if _valid_blob(row, plan.dimension):
                plan.reused[row['id']] = row['id']
            else:
                plan.active = False
            if row['state'] != 'active':
                plan.active = False
        if not plan.chunks:
            raise ModelError('索引缺少已登记的文本块，请检查资料库。')
    else:
        if recipe.get('mode') == 'structured':
            plan.chunks = make_structured_chunks(rows, embedder, layouts=layouts, control=control, preview=preview)
        else:
            plan.chunks = make_chunks(rows, size=recipe['size'], overlap=recipe['overlap'],
                                      max_tokens=embedder.document_budget, control=control)
        for ordinal, item in enumerate(plan.chunks):
            item.update(id=_hash([set_id, ordinal, item['text']])[:32], text_hash=_hash(item['text']))
        if version_id is not None:
            plan.reused = _prior_vectors(conn, plan)
    return plan


def _sources_match(conn, plan):
    """Recheck every contributing page under the current write transaction."""
    if not plan.manifest:
        return False
    modern = plan.version_id is not None
    source = 'adopted_pages' if modern else 'pages'
    columns = ',version_id,page_no,head_revision_id' if modern else ''
    expected = {item['page_id']: item for item in plan.manifest}
    current = conn.execute(f"""SELECT id,document_id,source_file_id,ocr_status,ocr_text{columns}
        FROM {source} WHERE id IN (SELECT value FROM json_each(?))""", (_json(list(expected)),))
    for page in current:
        item = expected.pop(page['id'])
        if modern and (page['version_id'], page['page_no'], page['head_revision_id']) != (
                item['version_id'], item['page_no'], item['revision']):
            return False
        if (page['source_file_id'] != item.get('file', plan.file_id) or page['document_id'] != plan.document_id
                or page['ocr_status'] != 'done' or _hash(page['ocr_text'] or '') != item['hash']):
            return False
        if 'layout' in item:
            from .structured_chunks import layout_cuts
            if _hash(layout_cuts(conn, page['id'], item['hash'], page['ocr_text'])) != item['layout']:
                return False
    return not expected


def _check_run(conn, plan, *, force=False):
    # Only this private connection writes its staged chunk rows. SQLite changes
    # data_version on commits from *other* connections. Never compare epochs
    # across connections or rely on them for the final publication check.
    epoch = conn.execute('PRAGMA main.data_version').fetchone()[0]
    if not force and plan.checked_epoch == epoch:
        return True
    if not _sources_match(conn, plan):
        # Preserve independent active neighbours. The page triggers already
        # invalidate every active chunk touching a changed or deleted page.
        conn.execute("UPDATE text_chunk_sets SET state='stale' WHERE id=?", (plan.set_id,))
        conn.execute("UPDATE text_chunks SET state='stale' WHERE set_id=? AND state IN ('ready','pending')",
                     (plan.set_id,))
        return False
    plan.checked_epoch = epoch
    return True


def _prepare(conn, plan, job_id, *, library=None, control=None):
    with _write_transaction(conn, library, control):
        if not _check_run(conn, plan):
            raise ModelError('正文版本已改变，未提交过期文本块。')
        if plan.active:
            return
        if not plan.existing:
            conn.execute("""INSERT INTO text_chunk_sets
                (id,document_id,source_file_id,space_id,scope_json,recipe_json,source_manifest_json,job_id)
                VALUES(?,?,?,?,?,?,?,?)""", (plan.set_id, plan.document_id, plan.file_id, plan.space,
                _json([item['physical_page'] for item in plan.manifest]), _json(plan.recipe), _json(plan.manifest), job_id))
            if plan.version_id is not None:
                conn.execute('UPDATE text_chunk_sets SET version_id=? WHERE id=?', (plan.version_id, plan.set_id))
            conn.executemany("""INSERT INTO text_chunks(id,set_id,ordinal,text,text_hash) VALUES(?,?,?,?,?)""",
                ((item['id'], plan.set_id, n, item['text'], item['text_hash']) for n, item in enumerate(plan.chunks)))
            conn.executemany("""INSERT INTO chunk_spans(chunk_id,ordinal,page_id,page_start,page_end,chunk_start,chunk_end,page_text_hash)
                VALUES(?,?,?,?,?,?,?,?)""", ((item['id'], n, span['page_id'], span['page_start'], span['page_end'],
                span['chunk_start'], span['chunk_end'], span['page_text_hash']) for item in plan.chunks
                for n, span in enumerate(item['spans'])))
            if plan.reused:
                conn.executemany("""INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec)
                    SELECT ?,space_id,dim,vec FROM chunk_vectors WHERE chunk_id=? AND space_id=?""",
                    ((target, origin, plan.space) for target, origin in plan.reused.items()))
        # A missing or malformed vector must not be published simply because its
        # old text_chunks row was active. The replacement arrives atomically.
        conn.executemany("UPDATE text_chunks SET state='pending' WHERE id=? AND state!='pending'",
                         ((row['id'],) for row in plan.pending))
        conn.executemany("UPDATE text_chunks SET state='ready' WHERE id=? AND state NOT IN ('active','ready')",
                         ((key,) for key in plan.reused))


def _publish(conn, plan, *, library=None, control=None):
    set_id, space = plan.set_id, plan.space
    with _write_transaction(conn,library,control):
        if not _check_run(conn, plan, force=True):
            return False
        ready = conn.execute("""SELECT count(*) FROM text_chunks c
            JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=?
            WHERE c.set_id=? AND c.state IN ('ready','active') AND v.dim=? AND length(v.vec)=4*v.dim""",
            (space, set_id, plan.dimension)).fetchone()[0]
        if ready != len(plan.chunks) or not ready:
            return False
        # Start from just this set's pages, never all active chunks in the
        # space. CROSS JOIN fixes that traversal order even before ANALYZE.
        conn.execute('''UPDATE text_chunks SET state='superseded' WHERE id IN (
            SELECT DISTINCT old.id FROM (
                SELECT DISTINCT s.page_id FROM text_chunks c
                JOIN chunk_spans s ON s.chunk_id=c.id WHERE c.set_id=:target
            ) current_pages
            CROSS JOIN chunk_spans span ON span.page_id=current_pages.page_id
            CROSS JOIN text_chunks old ON old.id=span.chunk_id
            CROSS JOIN text_chunk_sets os ON os.id=old.set_id
            WHERE os.space_id=:space AND old.set_id!=:target AND old.state='active')''',
            {"space":space, "target":set_id})
        conn.execute("UPDATE text_chunks SET state='active' WHERE set_id=?", (set_id,))
        conn.execute("UPDATE text_chunk_sets SET state='active' WHERE id=?", (set_id,))
    return True


def _commit_vectors(conn,plan,batch,vectors,*,library=None,control=None):
    import numpy as np
    with _write_transaction(conn,library,control):
        if not _check_run(conn,plan):
            return None
        conn.executemany("""INSERT INTO chunk_vectors(chunk_id,space_id,dim,vec) VALUES(?,?,?,?)
            ON CONFLICT(chunk_id,space_id) DO UPDATE SET dim=excluded.dim,vec=excluded.vec,created_at=datetime('now')""",
            ((row['id'], plan.space, plan.dimension, np.asarray(vector,dtype='<f4').tobytes())
             for row,vector in zip(batch,vectors,strict=True)))
        conn.executemany("UPDATE text_chunks SET state='ready' WHERE id=?", ((row['id'],) for row in batch))
        return len(batch)


def _owners(conn, doc_ids, file_ids, version_uuid=None):
    from .edition_scope import available as has_editions
    query, params = 'SELECT id,document_id FROM files WHERE 1=1', []
    for key, values in [('document_id', doc_ids), ('id', file_ids)]:
        if values is not None:
            query += f" AND {key} IN (SELECT value FROM json_each(?))"
            params.append(_json(values))
    owners = [dict(r) for r in conn.execute(query+' ORDER BY document_id,id', params)]
    if has_editions(conn) and file_ids is None:
        logical = conn.execute("""SELECT v.id AS version_id,v.document_id FROM document_versions v
            WHERE v.is_adopted=1 AND (? IS NULL OR v.version_uuid=?)
            AND (? IS NULL OR v.document_id IN (SELECT value FROM json_each(?)))
            AND (? IS NOT NULL OR EXISTS(SELECT 1 FROM pages p WHERE p.version_id=v.id AND p.source_file_id IS NULL))""",
            (version_uuid,version_uuid,None if doc_ids is None else 1,_json(doc_ids or []),version_uuid)).fetchall()
        logical_docs = {r['document_id'] for r in logical}
        owners = ([] if version_uuid else [r for r in owners if r['document_id'] not in logical_docs])
        owners.extend(dict(r,id=None) for r in logical)
        if version_uuid and not logical:
            raise ModelError('向量目标已不再是已采用版本')
    return owners


def _source_rows(conn, owner, page_selection):
    from .edition_scope import available as has_editions
    fid = owner['id']
    if page_selection is not None and fid is not None and has_editions(conn):
        # A main-text edition can omit pages, or have new split pages. Do not
        # infer the physical scope from the ordinal in that edition.
        from .business_pipeline import ocr_page_locations
        locations = ocr_page_locations(conn, fid)
        rows = [dict(row, physical_page=number) for row, number in locations]
    else:
        versioned = has_editions(conn)
        table = 'adopted_pages' if versioned else 'pages'
        vid = owner.get('version_id')
        selector = 'version_id' if vid is not None else 'source_file_id'
        fields = ',version_id,head_revision_id' if versioned else ''
        rows = conn.execute(f"""SELECT id,document_id,source_file_id,page_no,ocr_status,ocr_text{fields}
            FROM {table} WHERE {selector}=? AND document_id=? ORDER BY page_no""",
            (vid if vid is not None else fid, owner['document_id'])).fetchall()
    if not rows:
        return rows, set(), 0, 0
    physical = [row['physical_page'] if 'physical_page' in row.keys() else n for n, row in enumerate(rows, 1)]
    if isinstance(page_selection, dict):
        wanted = set(page_selection.get(fid, []))
    elif page_selection is None:
        wanted = set(physical)
    else:
        wanted = set(page_range(page_selection, max(physical)))
        if not wanted.issubset(physical):
            raise ModelError('指定页码不在当前采用版的可核对原件范围中。')
    missing = empty = 0
    for number, row in zip(physical, rows):
        if number in wanted:
            if row['ocr_status'] != 'done':
                missing += 1
            elif not (row['ocr_text'] or '').strip():
                empty += 1
    return rows, wanted, missing, empty


def preview_counts(embedder):
    from .chunk_batches import batch_size
    return dict(source_files=0, eligible_pages=0, skipped_empty=0, unavailable_pages=0,
                total_chunks=0, reused_chunks=0, pending_chunks=0, pending_characters=0,
                estimated_batches=0, batch_size=batch_size(embedder))


def _count_run(counts, pages, chunks, pending):
    counts['eligible_pages'] += len(pages)
    counts['total_chunks'] += len(chunks)
    counts['reused_chunks'] += len(chunks) - len(pending)
    counts['pending_chunks'] += len(pending)
    counts['pending_characters'] += sum(len(row['text']) for row in pending)
    counts['estimated_batches'] += math.ceil(len(pending) / counts['batch_size'])


def preview_new_text(counts, embedder, texts):
    """Accumulate a fresh bulk source before it has page IDs or any vectors."""
    rows = [dict(id=n, source_file_id=1, page_no=n, ocr_text=text, ocr_status='done')
            for n, text in enumerate(texts, 1)]
    counts['source_files'] += 1
    counts['skipped_empty'] += sum(not row['ocr_text'].strip() for row in rows)
    recipe = embedder.business['text_chunking']
    for run in _runs(rows, range(1, len(rows) + 1)):
        if recipe.get('mode') == 'structured':
            from .structured_chunks import make_structured_chunks
            chunks = make_structured_chunks(run, embedder, preview=True)
        else:
            chunks = make_chunks(run, size=recipe['size'], overlap=recipe['overlap'], max_tokens=embedder.document_budget)
        _count_run(counts, run, chunks, chunks)


def preview_embedding(conn, embedder, *, doc_ids=None, file_ids=None, page_selection=None, control=None):
    """Compute the same runs as execution without accepting a job or calling a model."""
    if embedder.business['text_chunking'].get('segmenter'):
        embedder.segmentation_stats = dict.fromkeys(embedder.segmentation_stats, 0)
    counts = preview_counts(embedder)
    for owner in _owners(conn, doc_ids, file_ids):
        if control and not control():
            raise ProcessingCancelled('已停止向量化试算。')
        rows, wanted, missing, empty = _source_rows(conn, owner, page_selection)
        counts['source_files'] += 1
        counts['unavailable_pages'] += missing
        counts['skipped_empty'] += empty
        for run in _runs(rows, wanted):
            plan = _plan_run(conn, run, embedder, control=control, preview=True)
            _count_run(counts, run, plan.chunks, plan.pending)
    counts['pending_vector_bytes'] = counts['pending_chunks'] * embedder.dim * 4
    if embedder.business['text_chunking'].get('segmenter'):
        counts.update(embedder.segmentation_stats)
    return counts


def embed_missing(library, embedder, *, doc_ids=None, file_ids=None, version_uuid=None, page_selection=None, job_id=None,
                  progress=None, should_cancel=None, stop_on_service_failure=False, **_ignored):
    """Stage resumable chunk vectors, then atomically publish complete runs."""
    from .chunk_batches import BatchEncoder, stops_requests
    from .library_lock import version_scope_lock
    if embedder.business['text_chunking'].get('segmenter'):
        embedder.segmentation_stats = dict.fromkeys(embedder.segmentation_stats, 0)
    encoder = BatchEncoder(embedder)
    conn = connect(Path(library) / LIB_DB_NAME)
    embedded, failed, cancelled = 0, 0, False
    skipped_empty,unavailable_pages=0,0
    total_chunks = reused_chunks = requested_batches = unpublished = deferred_sources = 0
    errors={}
    scopes=ExitStack()
    try:
        if not available(conn): raise ModelError('资料库需要升级后才能保存文本块索引，请先升级。')
        owners = _owners(conn, doc_ids, file_ids, version_uuid)
        for number, owner in enumerate(owners, 1):
            fid, vid = owner['id'], owner.get('version_id')
            transport_unavailable = False
            service_failure = False
            def global_cancel(): return bool(should_cancel and should_cancel())
            def file_cancel(): return global_cancel() or bool(progress and hasattr(progress, 'file_stopped') and progress.file_stopped(fid))
            def request_cancel():
                if transport_unavailable or file_cancel(): return True
                return bool(progress and hasattr(progress, 'before_page') and not progress.before_page(fid))
            request_cancel.cancel_only = file_cancel
            embedder.set_cancel(request_cancel)
            if global_cancel(): cancelled = True; break
            scopes.close()
            def continue_source():return not request_cancel()
            def continue_commit():return not file_cancel()
            try:
                if vid is not None:
                    scopes.enter_context(version_scope_lock(library,vid,control=continue_source))
                else:
                    try:
                        scopes.enter_context(source_scope_lock(library,[fid],control=continue_source,timeout=0))
                    except LibraryBusyError:
                        waiting=progress.resource_wait() if progress and hasattr(progress,'resource_wait') else nullcontext()
                        with waiting:scopes.enter_context(source_scope_lock(library,[fid],control=continue_source))
            except ProcessingCancelled:
                if global_cancel():
                    cancelled=True
                    break
                continue
            counts={'total':0,'completed':0,'failed':0};file_error=None
            file_unpublished = 0
            def log_outcome(state, message):
                if job_id is None:return
                from . import repo
                action={'partial':'embed_failed','skipped':'embed_skipped','done':'embed'}[state]
                with library_lock(library,timeout=60),conn:
                    repo.log(conn,action,job_id=job_id,document_id=owner['document_id'],file_id=fid,
                             engine=embedder.name,detail=message[:500])
            def update_file(**changes):
                if progress and hasattr(progress,'row') and hasattr(progress,'context'):
                    record=progress.row(fid=fid)
                    if record:progress.context.file_update(record['id'],**({'phase':'embed','unit':'chunk'}|counts|changes))
            update_file(state='running',message='')
            rows, wanted, missing, empty = _source_rows(conn, owner, page_selection)
            if not rows:
                update_file(state='skipped',message='没有可向量化的正文文本块。')
                log_outcome('skipped','没有可向量化的正文文本块。')
                continue
            unavailable_pages+=missing;skipped_empty+=empty
            for run in _runs(rows, wanted):
                if file_cancel(): break
                try:
                    plan = _plan_run(conn, run, embedder, control=continue_commit)
                    _prepare(conn, plan, job_id, library=library, control=continue_commit)
                except ProcessingCancelled:
                    if global_cancel() or not file_cancel(): cancelled = True
                    break
                pending = plan.pending
                total = len(plan.chunks)
                reused = len(plan.reused)
                total_chunks += total
                reused_chunks += reused
                if progress and hasattr(progress, 'context'):
                    state = progress.context.snapshot()
                    progress.context.update(total=state.total + total, completed=state.completed + reused)
                counts['total'] += total
                counts['completed'] += reused
                update_file(message=f'本段共 {total} 块，复用 {reused} 块，待生成 {len(pending)} 块。')
                def report_progress():
                    if progress and hasattr(progress, 'embedding_progress'):
                        progress.embedding_progress(number, len(owners), embedded, reused_chunks, failed)
                report_progress()
                if plan.active:
                    continue
                run_failed = False
                def blocked():
                    return file_cancel() or transport_unavailable
                with encoder.responses(pending, stopped=blocked, checkpoint=continue_source) as responses:
                    for batch, vectors, error in responses:
                        if isinstance(error, ProcessingCancelled):
                            cancelled = global_cancel()
                            run_failed = True
                            if not file_cancel() and not transport_unavailable:
                                transport_unavailable = True
                                file_error = '服务请求已停止，本段索引未发布。'
                                file_unpublished += 1
                                unpublished += 1
                            continue
                        requested_batches += 1
                        if error is None:
                            # Store paid work even if cancellation arrived after
                            # the response. Do not publish a cancelled run.
                            inserted = _commit_vectors(conn, plan, batch, vectors, library=library)
                            if inserted is not None:
                                embedded += inserted
                                counts['completed'] += len(batch)
                                if progress and hasattr(progress, 'context'):
                                    state = progress.context.snapshot()
                                    progress.context.update(completed=state.completed + len(batch))
                                elif progress and hasattr(progress, 'page_done'):
                                    for _ in batch: progress.page_done()
                                update_file()
                                report_progress()
                                continue
                            transport_unavailable = True
                            error = ModelError('正文已改变，本次文本块未发布，请检查后重试。')
                        run_failed = True
                        failed += len(batch)
                        counts['failed'] += len(batch)
                        reason = str(error)[:400] or '向量服务未返回有效结果。'
                        file_error = reason
                        if reason in errors or len(errors) < 10:
                            errors[reason] = errors.get(reason, 0) + len(batch)
                        update_file(message=f"{counts['failed']} 个文本块向量化失败：{reason} 已成功结果保留，可继续此任务。")
                        if stops_requests(error):
                            transport_unavailable = service_failure = True
                if not file_cancel() and not run_failed:
                    update_file(phase='index', message='正在发布已完成文本块索引。')
                    try:
                        if not _publish(conn, plan, library=library, control=continue_commit):
                            file_error = '正文或向量已改变，本段索引未发布，请核对后重试。'
                            file_unpublished += 1
                            unpublished += 1
                            update_file(message=file_error)
                    except ProcessingCancelled:
                        if global_cancel(): cancelled = True
                if cancelled or transport_unavailable:
                    break
            if global_cancel():
                cancelled=True
                update_file(state='cancelled',message='已取消剩余文本块；已成功结果保留。')
            elif not file_cancel():
                state='partial' if counts['failed'] or file_unpublished or counts['completed']<counts['total'] or missing else 'done' if counts['total'] else 'skipped'
                changes={'state':state}
                if missing:changes['message']=f'{missing} 页正文未就绪，未发送向量服务；已成功向量保留。'+(f' 向量失败：{file_error}' if file_error else '')
                elif file_error:
                    changes['message']=f"文本块处理未完成，{file_error} 已成功结果保留，可继续此任务。"
                elif not counts['failed']:
                    changes['message']=f'正文文本块已全部向量化；{empty} 页空白正文无需向量化。' if empty else '正文文本块已全部向量化。' if counts['total'] else '没有可向量化的正文文本块。'
                update_file(**changes)
                detail=f"向量覆盖 {counts['completed']} / {counts['total']} 块。"
                if missing:detail+=f"{missing} 页正文未就绪。"
                if counts['failed'] or file_unpublished:detail+=file_error or '正文已改变，文本块未发布。'
                log_outcome(state,detail)
            if cancelled: break
            # A single CLI batch can contain thousands of originals. Do not
            # start a new retry budget for every one during a service outage.
            # Independent desktop documents retain their own control scope.
            if service_failure and stop_on_service_failure:
                deferred_sources = len(owners) - number
                break
        return {**(embedder.segmentation_stats if embedder.business['text_chunking'].get('segmenter') else {}),
                'embedded': embedded, 'embedded_chunks': embedded, 'failed_chunks': failed, 'failed_stages': int(failed > 0 or unavailable_pages>0 or unpublished>0),
                'total_chunks':total_chunks,'reused_chunks':reused_chunks,'requested_batches':requested_batches,
                'unpublished_runs':unpublished,'deferred_sources':deferred_sources,
                'embedding_errors':[{'message':message,'chunks':count} for message,count in errors.items()],
                'unavailable_pages':unavailable_pages,'model': embedder.name, 'dim': embedder.dim, 'cancelled': cancelled, 'skipped_empty': skipped_empty, 'truncated': 0}
    finally:
        try:
            encoder.close()
            scopes.close()
        finally:conn.close()


def coverage(conn, space):
    from .edition_scope import adopted
    pages = conn.execute(f"SELECT id,ocr_text FROM {adopted(conn,'pages')} WHERE ocr_status='done'").fetchall()
    spans = {}
    if available(conn) and space:
        for row in conn.execute('''SELECT s.page_id,s.page_start,s.page_end,s.page_text_hash FROM chunk_spans s
            JOIN text_chunks c ON c.id=s.chunk_id JOIN text_chunk_sets cs ON cs.id=c.set_id
            JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=cs.space_id
            WHERE cs.space_id=? AND c.state='active' ''', (space,)):
            spans.setdefault(row['page_id'], []).append(row)
    per_page, full, partial, empty = {}, 0, 0, 0
    for page in pages:
        raw = page['ocr_text'] or ''; left, right = len(raw)-len(raw.lstrip()),len(raw.rstrip())
        if right <= left: empty += 1; continue
        intervals = sorted((max(left,s['page_start']),min(right,s['page_end'])) for s in spans.get(page['id'],[]) if s['page_text_hash']==_hash(raw))
        covered, end = 0, left
        for a,b in intervals:
            if b > max(a,end): covered += b-max(a,end)
            end = max(end,b)
        ratio = min(1.0,covered/(right-left))
        per_page[page['id']] = ratio
        full += ratio == 1
        partial += 0 < ratio < 1
    return {'done_pages':len(per_page),'vectorized_pages':full,'partial_pages':partial,
            'uncovered_pages':len(per_page)-full-partial,'skipped_empty':empty,'page_coverage':per_page,'model':space}


def search(library, query, embedder, *, top_k=8, tag=None, doc_type=None, doc_ids=None, year=None,
           confirmed_only=False, fields=None):
    from .filters import resolve_doc_ids
    from .edition_scope import read_scope
    conn = connect(Path(library)/LIB_DB_NAME)
    try:
        read_scope(conn)
        allowed = resolve_doc_ids(conn, fields, doc_ids)
        if allowed == [] or not available(conn): return []
        where, parameters = ["v.space_id=?", "c.state='active'"], [embedder.name]
        for condition, values in [ ('cs.document_id', allowed) ]:
            if values is not None:
                where.append(f"{condition} IN (SELECT value FROM json_each(?))")
                parameters.append(json.dumps(list(values)))
        if tag:
            where.append('EXISTS(SELECT 1 FROM document_tags dt JOIN tags t ON t.id=dt.tag_id WHERE dt.document_id=d.id AND t.name=?)'); parameters.append(tag)
        if doc_type: where.append('d.doc_type=?'); parameters.append(doc_type)
        if year is not None or confirmed_only:
            year = year or (1, 9999)
            confidence = "pt.confidence='confirmed'" if confirmed_only else "pt.confidence IN ('pending','confirmed')"
            where.append(f'''EXISTS(SELECT 1 FROM chunk_spans s0 WHERE s0.chunk_id=c.id)
                AND NOT EXISTS(SELECT 1 FROM chunk_spans s JOIN pages p ON p.id=s.page_id WHERE s.chunk_id=c.id
                AND NOT EXISTS(SELECT 1 FROM page_times pt WHERE pt.document_id=p.document_id AND pt.scan_page_no=p.page_no
                AND pt.year_int<=? AND COALESCE(pt.year_end_int,pt.year_int)>=? AND {confidence}))''')
            parameters.extend([year[1],year[0]])
        sql = '''SELECT c.id,c.text,cs.document_id,d.title,v.dim,v.vec FROM chunk_vectors v
            JOIN text_chunks c ON c.id=v.chunk_id JOIN text_chunk_sets cs ON cs.id=c.set_id
            JOIN documents d ON d.id=cs.document_id WHERE ''' + ' AND '.join(where)
        cursor = conn.execute(sql,parameters)
        first = cursor.fetchone()
        if first is None: return []
        import numpy as np
        from .processing import cosine_scores
        q = embedder.embed_query(query)
        heap = []
        for row in _iter_rows(first,cursor):
            if row['dim']!=embedder.dim or len(row['vec'])!=embedder.dim*4: raise ModelError('索引维度或向量存储不一致。')
            score = float(cosine_scores(np.frombuffer(row['vec'], dtype='<f4')[None, :], q)[0])
            value = (score,row['id'],row['text'],row['document_id'],row['title'])
            if len(heap)<top_k:heapq.heappush(heap,value)
            elif value>heap[0]:heapq.heapreplace(heap,value)
        hits=[]
        for score,cid,text,did,title in sorted(heap,reverse=True):
            spans=[dict(row) for row in conn.execute('''SELECT s.*,p.page_no,p.source_file_id FROM chunk_spans s
                JOIN pages p ON p.id=s.page_id WHERE s.chunk_id=? ORDER BY s.ordinal''',(cid,))]
            # The trigger normally catches changes; recheck hashes before exposing a hit.
            if any(_hash(conn.execute('SELECT ocr_text FROM pages WHERE id=?',(s['page_id'],)).fetchone()[0])!=s['page_text_hash'] for s in spans):continue
            if spans:hits.append({'chunk_id':cid,'page_id':spans[0]['page_id'],'doc_id':did,'title':title,
                'page_no':spans[0]['page_no'],'page_nos':sorted({s['page_no'] for s in spans}),
                'ocr_text':text,'text':text,'spans':spans,'score':score})
        return hits
    finally:conn.close()


def _iter_rows(first,cursor):
    yield first
    yield from cursor
