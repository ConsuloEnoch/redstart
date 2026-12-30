"""Derive page-local evidence intervals from the adopted source, never generated text."""
from __future__ import annotations

import json
import re

from .model_access.contracts import ModelError, ProcessingCancelled
from .search_sections import source_blocks

STRATEGY = 'source-blocks-layout-utf8-v1'
_SENTENCE_END = re.compile(r"""[。！？!?…]+[”’」』】）》"']*|[.](?=[ \t\r\n])|\r?\n""")


def sentence_end(text, start, end):
    """Prefer the last sentence ending in the final quarter of a full window."""
    if end >= len(text):
        return end
    match_end = None
    for boundary in _SENTENCE_END.finditer(text, start + 3 * (end - start) // 4, end):
        match_end = boundary.end()
    return match_end or end


def layout_cuts(conn, page_id, digest, text):
    """Trust only fresh OCR blocks uniquely anchored to this exact source text."""
    row = conn.execute("""
        SELECT CASE WHEN json_valid(result_json) THEN json_extract(result_json,'$.blocks') END
        FROM page_parse_results
        WHERE page_id=? AND stale=0 AND source_text_sha256=?
    """, (page_id, digest)).fetchone()
    if not row or not row[0]:
        return []
    try:
        blocks = json.loads(row[0])
    except (ValueError, TypeError, RecursionError):
        return []
    if not isinstance(blocks, list):
        return []
    starts = []
    previous = 0
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get('text'), str):
            continue
        kind = block.get('type')
        box = block.get('bbox')
        if kind not in ('title', 'heading', 'paragraph', 'section_title', 'paragraph_title'):
            if (kind != 'text' or not isinstance(box, list) or len(box) != 4
                    or block.get('coordinate_system') != 'normalized'
                    or not all(type(x) in (int, float) and 0 <= x <= 1 for x in box)
                    or box[2] <= box[0] or box[3] <= box[1]):
                continue
        value = block['text'].strip()
        if not value:
            continue
        start = text.find(value)
        if start < 0 or text.find(value, start+1) >= 0:
            continue
        if start < previous:
            return []  # Conflicting reading order or nested boxes.
        starts.append(start)
        previous = start + len(value)
    return starts


def _suggest_cuts(text, engine, control):
    """Bound every request. A transport split alone is never an evidence cut."""
    from .vector_ai import MAX_SEGMENT_CHARS, suggest_boundaries
    service = engine.segment_service
    if service is None:
        raise ModelError('未授权辅助分段。')

    def gate():
        return not engine._cancel() if engine._cancel else (control is None or control())

    budget = (service.get('capabilities') or {}).get('max_input_tokens')
    cuts = []
    start = 0
    while start < len(text):
        if not gate():
            raise ProcessingCancelled('辅助分段已取消。')
        end = min(len(text), start + MAX_SEGMENT_CHARS)
        if budget and len(text[start:end].encode('utf-8')) + 384 > budget:
            low, high = start + 1, end - 1
            while low <= high:
                mid = (low + high) // 2
                if len(text[start:mid].encode('utf-8')) + 384 <= budget:
                    low = mid + 1
                else:
                    high = mid - 1
            end = high
            if end <= start:
                raise ModelError('辅助分段输入预算不足。')
        end = sentence_end(text, start, end)
        part = text[start:end]
        if part.strip():
            proposed = suggest_boundaries(service, part, control=gate)
            if (not isinstance(proposed, list)
                    or any(type(x) is not int or not 0 < x < len(part) for x in proposed)
                    or proposed != sorted(set(proposed))):
                raise ModelError('辅助分段结果没有可核对的码点范围。')
            cuts.extend(start + x for x in proposed)
        start = end
    return cuts


def _page_cuts(text, layout, engine, control, preview):
    def check():
        if control and not control():
            raise ProcessingCancelled('已停止准备分段。')

    cuts = set(layout)
    try:
        cuts.update(item['from'] for item in source_blocks(text, check))
    except ProcessingCancelled:
        raise
    except ValueError:
        # Extremely fragmented Markdown may exceed the paragraph parser's
        # limit. Keep explicit paragraph breaks and the bounded window fallback.
        cuts.update(m.end() for m in re.finditer(r'(?:\r?\n[ \t]*){2,}', text))
    # Plain transcripts often separate complete notices by a single newline.
    cuts.update(m.end() for m in re.finditer(r'(?<=[。！？!?])[\t \u3000]*\r?\n', text))
    if engine.business['text_chunking'].get('segmenter'):
        stats = engine.segmentation_stats
        stats['segmentation_pages'] += 1
        stats['segmentation_characters'] += len(text)
        if not preview:
            check()
            try:
                cuts.update(_suggest_cuts(text, engine, control))
            except ProcessingCancelled:
                raise
            except ModelError:
                stats['segmentation_fallbacks'] += 1
            check()
    left = len(text) - len(text.lstrip())
    right = len(text.rstrip())
    return [left, *sorted(cut for cut in cuts if left < cut < right), right]


def make_structured_chunks(rows, engine, *, layouts=None, control=None, preview=False):
    """Preserve Unicode offsets and the original page hash across all cuts."""
    from .chunk_index import _hash, make_chunks
    recipe = engine.business['text_chunking']
    result = []
    for page in rows:
        text = page['ocr_text']
        digest = _hash(text)
        cuts = _page_cuts(text, (layouts or {}).get(page['id'], ()), engine, control, preview)
        start = cuts[0]
        for end in cuts[1:]:
            if not text[start:end].strip():
                continue
            # Interior whitespace belongs to the preceding source interval:
            # stripping every paragraph would create gaps in vector coverage.
            parts = make_chunks([{'id': page['id'], 'ocr_text': text[start:end]}],
                                size=recipe['size'], overlap=recipe['overlap'],
                                max_tokens=engine.document_budget, control=control,
                                structured=True)
            for chunk in parts:
                span = chunk['spans'][0]
                span['page_start'] += start
                span['page_end'] += start
                span['page_text_hash'] = digest
                result.append(chunk)
            start = end
    return result
