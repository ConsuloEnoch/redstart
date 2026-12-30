"""Exact catalogue status for the current edition scope, independent of paging."""
from __future__ import annotations

from collections import Counter
import hashlib
from itertools import groupby
import json

from .db import NONBLANK_TEXT


class PageStatus:
    """Plan one read snapshot. Only flatten the standard adopted-versions view.

    In particular, an explicit edition selection or a caller with a plain
    connection must keep its own meaning of "pages". Optional indexes are
    never created by browsing.
    """

    def __init__(self, conn):
        self.conn = conn
        self.adopted = bool(conn.execute(
            "SELECT 1 FROM temp.sqlite_master WHERE type='table' AND name='sl_read_versions'"
        ).fetchone() and not conn.execute('SELECT 1 FROM temp.sl_read_versions LIMIT 1').fetchone())
        indexes = dict(conn.execute("""SELECT name,sql FROM main.sqlite_master
            WHERE type='index' AND tbl_name='pages' AND name IN ('idx_pages_meta','idx_pages_eligible')"""))
        self.meta = self.adopted and 'idx_pages_meta' in indexes
        self.eligible = self.adopted and NONBLANK_TEXT in indexes.get('idx_pages_eligible', '')

    def _source(self, *, index='', joins=''):
        if self.adopted:
            # Drive from the requested versions, never idx_pages_doc followed
            # by an overflow-table seek for every page's version/status.
            hint = ' INDEXED BY ' + index if index else ''
            return ('v.document_id', f'''main.document_versions v
                CROSS JOIN main.pages p{hint} ON p.version_id=v.id {joins}
                WHERE v.is_adopted=1 AND v.document_id IN (SELECT value FROM json_each(?))''')
        return ('p.document_id', f'pages p {joins} WHERE p.document_id IN (SELECT value FROM json_each(?))')

    def counts(self, ids, *, ocr=True):
        """Page count needs only UNIQUE(version_id,page_no), even on old libraries."""
        if not ids:
            return {}
        doc, source = self._source(index='idx_pages_meta' if ocr and self.meta else '')
        done = "COUNT(*) FILTER (WHERE p.ocr_status='done')" if ocr else '0'
        return {did: (n, recognized) for did, n, recognized in self.conn.execute(
            f'SELECT {doc},COUNT(*),{done} FROM {source} GROUP BY {doc}', (json.dumps(ids),))}

    def eligible_counts(self, ids):
        if not ids:
            return {}
        doc, source = self._source(index='idx_pages_eligible' if self.eligible else '')
        return dict(self.conn.execute(f"""SELECT {doc},COUNT(*) FROM {source}
            AND p.ocr_status='done' AND {NONBLANK_TEXT} GROUP BY {doc}""", (json.dumps(ids),)))

    def visible_counts(self, ids):
        """Avoid a second pass over overflow pages when both indexes are absent."""
        if self.meta or self.eligible:
            return self.counts(ids), self.eligible_counts(ids)
        doc, source = self._source()
        counts, eligible = {}, {}
        for did, pages, done, nonempty in self.conn.execute(f"""SELECT {doc},COUNT(*),
                COUNT(*) FILTER (WHERE p.ocr_status='done'),
                COUNT(*) FILTER (WHERE p.ocr_status='done' AND {NONBLANK_TEXT})
                FROM {source} GROUP BY {doc}""", (json.dumps(ids),)):
            counts[did] = pages, done
            eligible[did] = nonempty
        return counts, eligible

    def _empty_documents(self, ids, *, known_done=True):
        """Stop at the first nonblank or unfinished page without an index."""
        if not ids:
            return set()
        if known_done and self.eligible:
            return set(ids).difference(self.eligible_counts(ids))
        exclude = NONBLANK_TEXT if known_done else f"p.ocr_status IS NOT 'done' OR {NONBLANK_TEXT}"
        if self.adopted:
            sql = f"""SELECT v.document_id FROM main.document_versions v
                WHERE v.is_adopted=1 AND v.document_id IN (SELECT value FROM json_each(?))
                AND NOT EXISTS (SELECT 1 FROM main.pages p WHERE p.version_id=v.id AND ({exclude}))"""
            if not known_done:
                sql += ' AND EXISTS (SELECT 1 FROM main.pages p WHERE p.version_id=v.id)'
        else:
            sql = f"""SELECT d.value FROM json_each(?) d WHERE NOT EXISTS
                (SELECT 1 FROM pages p WHERE p.document_id=d.value AND ({exclude}))"""
            if not known_done:
                sql += ' AND EXISTS (SELECT 1 FROM pages p WHERE p.document_id=d.value)'
        return {row[0] for row in self.conn.execute(sql, (json.dumps(ids),))}

    def _legacy_counts(self, ids, space):
        doc, source = self._source(index='idx_pages_meta' if self.meta else '')
        return dict(self.conn.execute(f"""SELECT {doc},COUNT(*) FROM {source}
            AND p.ocr_status='done' AND EXISTS (SELECT 1 FROM page_vectors pv
                WHERE pv.page_id=p.id AND pv.model=? AND pv.dim>0 AND length(pv.vec)=pv.dim*4)
            GROUP BY {doc}""", (json.dumps(ids), space)))

    def _has_vectors(self, space):
        if not space:
            return False
        if space.startswith('space-v3:'):
            from .chunk_index import available
            return available(self.conn) and self.conn.execute(
                'SELECT 1 FROM main.text_chunk_sets WHERE space_id=? LIMIT 1', (space,)
            ).fetchone() is not None
        return self.conn.execute('SELECT 1 FROM page_vectors WHERE model=? LIMIT 1', (space,)).fetchone() is not None

    def chunk_ratios(self, ids, space, check_cancel):
        """Read the body once per page with an active span, not per chunk/set.

        The join starts from the bounded document set. A missing optional
        chunk-set index must not turn it into a full-space scan per document.
        """
        joins = """CROSS JOIN chunk_spans s ON s.page_id=p.id
            CROSS JOIN text_chunks c ON c.id=s.chunk_id
            CROSS JOIN text_chunk_sets cs ON cs.id=c.set_id
            CROSS JOIN chunk_vectors cv ON cv.chunk_id=c.id AND cv.space_id=cs.space_id"""
        doc, source = self._source(index='idx_pages_meta' if self.meta else '', joins=joins)
        rows = self.conn.execute(f"""SELECT {doc},p.id,s.page_start,s.page_end,s.page_text_hash FROM {source}
            AND c.state='active' AND +cs.space_id=? AND p.ocr_status='done' ORDER BY p.id""",
            (json.dumps(ids), space))
        for (did, page_id), spans in groupby(rows, lambda row: (row[0], row[1])):
            check_cancel()
            text = self.conn.execute('SELECT ocr_text FROM main.pages WHERE id=?', (page_id,)).fetchone()[0] or ''
            left, right = len(text) - len(text.lstrip()), len(text.rstrip())
            if right <= left:
                continue
            digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
            intervals = sorted((max(left, row[2]), min(right, row[3])) for row in spans if row[4] == digest)
            covered, end = 0, left
            for start, stop in intervals:
                covered += max(0, stop - max(start, end))
                end = max(end, stop)
            yield did, page_id, min(1.0, covered / (right - left))

    def vector_counts(self, ids, space, check_cancel):
        """Return full and partial counts, never infer coverage from a chunk ID."""
        if not ids or not self._has_vectors(space):
            return {}, {}
        if not space.startswith('space-v3:'):
            return self._legacy_counts(ids, space), {}
        full, partial = Counter(), Counter()
        for start in range(0, len(ids), 128):
            for did, _, ratio in self.chunk_ratios(ids[start:start + 128], space, check_cancel):
                full[did] += ratio == 1
                partial[did] += 0 < ratio < 1
        return full, partial

    def complete_vectors(self, ids, space, check_cancel):
        if not self.meta and not self._has_vectors(space):
            # No vector can count in this space. A single unfinished or
            # nonblank page rules the document out without a full status scan.
            return self._empty_documents(ids, known_done=False)
        counts = self.counts(ids)
        # Pending OCR and page-less records cannot be vector-complete. A book
        # with no valid vector can still be complete if all of its pages are blank.
        ready = [did for did, (pages, done) in counts.items() if pages and done == pages]
        full, _ = self.vector_counts(ready, space, check_cancel)
        with_vectors = [did for did in ready if full.get(did)]
        eligible = self.eligible_counts(with_vectors)
        complete = {did for did in with_vectors if full[did] == eligible.get(did, 0)}
        complete.update(self._empty_documents([did for did in ready if not full.get(did)]))
        return complete
