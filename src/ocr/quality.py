"""Local OCR checks. Keep provider text, distinguish layout evidence from warnings."""
from __future__ import annotations

import re
import unicodedata


LABELS = {
    'repeated_paragraph': '同一块内有连续重复长段',
    'year': '年份可能误识',
    'box': '方框或替代字符需核图',
    'layout_note': '版面注释可能未进入正文',
    'empty': '空正文，请核对是否空白页或图版',
    'invalid_layout': '版面记录无法读取',
}

_YEAR = re.compile(
    r'(?:一[八九]|二[〇零○])[零〇○一二三四五六七八九]'
    r'(?:[。Oo]|[零〇○一二三四五六七八九][0-9一二三四五六七八九])年'
)
_SOURCE = re.compile(r'^(?:根据|据|摘自|原载|选自|引自|载于|翻印自|刊于|收入)')
_IMPRINT = re.compile(r'(?:刊印|排印|翻印|编印|影印|抄印|印发)[。.]?$')


def _key(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text) if c.isalnum())


def _repeated(text):
    # Do not count repeated words, common headings, or adjacent table rows.
    if len(text) < 80:
        return False
    previous = ''
    for line in text.splitlines():
        if not line.strip():
            continue
        current = _key(line) if len(line) >= 40 else ''
        if len(current) >= 40 and current == previous:
            return True
        previous = current
    return False


def warnings(text, blocks=()):
    """Page-level hints only. Real repetitions and editorial symbols must survive."""
    result = []
    if not text.strip():
        result.append('empty')
    if _YEAR.search(text):
        result.append('year')
    if '☐' in text or '\ufffd' in text:
        result.append('box')
    if blocks:
        repeated = any(_repeated(b.get('text', '')) for b in blocks
                       if b.get('type') in ('text', 'footnote', 'abstract'))
    else:
        repeated = '<table' not in text.lower() and _repeated(text)
    if repeated:
        result.append('repeated_paragraph')
    return result


def missing_notes(text, blocks):
    """Return only distinct, bounded footnotes and unambiguous imprint lines.

    The original Markdown always remains an exact prefix. Never synthesize a
    sentence, guess a page number, or splice a partial block into running text.
    """
    candidates = []
    for index, block in enumerate(blocks):
        kind = block.get('type')
        if kind not in ('footnote', 'vision_footnote', 'footer'):
            continue
        value = block.get('text', '').strip()
        if not value or len(value) > 4096 or '<' in value or 'http' in value.lower():
            continue
        if kind == 'footer' and not (_SOURCE.match(value) and _IMPRINT.search(value)):
            continue
        key = _key(value)
        if len(key) >= 6 and any(c.isalpha() for c in key):
            candidates.append((index, value, key))
        if len(candidates) >= 128:
            break
    if not candidates:
        return []
    body = _key(re.sub(r'<[^<>]{1,512}>', '', text))
    added = []
    room = 32_768
    for index, value, key in candidates:
        if len(value) > room or key in body:
            continue
        # Ignore a changed footnote marker or a partially present long note.
        if (len(key) >= 8 and key[0].isnumeric() and key[1:] in body) or (
                len(key) >= 24 and (key[:16] in body or key[-16:] in body)):
            continue
        added.append((index, value))
        room -= len(value)
        body += '\0' + key
    return added


def enrich_paddle(result):
    """Apply once at response ingestion, never when reading old pages or caches."""
    notes = missing_notes(result.text, result.blocks)
    if notes:
        result.metadata['original_length'] = len(result.text)
        result.metadata['appended_note_blocks'] = [index for index, _ in notes]
        result.text = '\n\n'.join(filter(None, [result.text, *(value for _, value in notes)]))
    flags = warnings(result.text, result.blocks)
    if flags:
        result.metadata['review_reasons'] = flags
    return result
