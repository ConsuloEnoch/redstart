"""Page through the currently adopted OCR text without opening any originals."""
from __future__ import annotations

import json
from pathlib import Path

from ..library_inspection import readonly_database, validate_schema
from .quality import LABELS, missing_notes, warnings


def _inspect(text, payload, stale):
    blocks = []
    invalid = False
    if payload and not stale:
        try:
            data = json.loads(payload)
            blocks = data.get('blocks') or []
            if not isinstance(blocks, list) or not all(
                isinstance(b, dict) and isinstance(b.get('text', ''), str)
                and isinstance(b.get('type', ''), str) for b in blocks
            ):
                raise ValueError()
        except (AttributeError, ValueError, RecursionError, TypeError):
            blocks = []
            invalid = True
    reasons = warnings(text, blocks)
    if invalid:
        reasons.append('invalid_layout')
    if missing_notes(text, blocks):
        reasons.append('layout_note')
    return reasons


def audit(library, *, doc_id=None, after=0, limit=1000):
    """Bound work by pages inspected, not by the number of matches."""
    from ..ingest import IMAGE_EXTS, PDF_EXTS
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError('每次核对页数应为 1–10000。')
    if type(after) is not int or not 0 <= after < 2**63:
        raise ValueError('续查位置无效。')
    if doc_id is not None and (type(doc_id) is not int or not 1 <= doc_id < 2**63):
        raise ValueError('文献编号无效。')
    report = dict(scanned=0, flagged=0, pending=0, corrected=0, next_after=None, rows=[])
    with readonly_database(Path(library).resolve()) as conn:
        if validate_schema(conn) < 17:
            raise ValueError('OCR 核对需要结构 17 或以上的资料库。')
        if doc_id is not None and not conn.execute('SELECT 1 FROM documents WHERE id=?', (doc_id,)).fetchone():
            raise ValueError('未找到文献。')
        scope = 'AND p.document_id=?' if doc_id is not None else ''
        sources = json.dumps(sorted(IMAGE_EXTS | PDF_EXTS))
        args = (sources, after, doc_id, limit+1) if doc_id is not None else (sources, after, limit+1)
        rows = conn.execute(f"""
            SELECT p.id, p.document_id, p.page_no, p.ocr_status, p.review_status,
                   p.ocr_text, CASE WHEN NOT q.stale THEN q.result_json END, q.stale
            FROM pages p JOIN document_versions v ON v.id=p.version_id AND v.document_id=p.document_id
            JOIN files f ON f.id=p.source_file_id AND f.document_id=p.document_id
            LEFT JOIN page_parse_results q ON q.page_id=p.id
            WHERE v.is_adopted=1 AND f.role!='attachment'
              AND f.file_ext IN (SELECT value FROM json_each(?)) AND p.id>? {scope}
            ORDER BY p.id LIMIT ?""", args)
        last = after
        for row in rows:
            if report['scanned'] == limit:
                report['next_after'] = last
                break
            report['scanned'] += 1
            last, doc, number, state, review, text, payload, stale = row
            if state != 'done':
                report['pending'] += 1
                continue
            if review == 'corrected':
                report['corrected'] += 1
            reasons = _inspect(text or '', payload, stale)
            if reasons:
                report['flagged'] += 1
                report['rows'].append(dict(doc_id=doc, page_no=number, page_id=last,
                                           corrected=review == 'corrected', reasons=reasons))
    report['labels'] = LABELS
    return report
