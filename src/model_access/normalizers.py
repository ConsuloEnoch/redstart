"""Normalize parser results and geometry independently of search text folding."""
from __future__ import annotations

import math
from .contracts import ModelError, ParseResult


def _mineru_prompt_echo(text: str) -> bool:
    """Flag known provider self-evaluation, never rewrite the supplied text.

    This is intentionally narrower than detecting English, code, or OCR-related
    words: real source documents can contain all of those. A complete short
    page must match a combination of the provider's instruction/evaluation
    phrases. Suspected pages remain available in the request record for review,
    but cannot be published as successful OCR or embedded as source text.
    """
    if not text or len(text) > 4000:
        return False
    compact = ' '.join(text.casefold().split())
    # Mixed source prose must not be discarded because one quoted sentence
    # mentions an OCR rule. The observed fault consists solely of English
    # provider commentary, with no CJK document text.
    if any('\u3400' <= char <= '\u9fff' for char in text):
        return False
    empty_instruction = (
        compact.startswith('the ocr result should be empty')
        and 'according to rule' in compact
        and 'no text or placeholder characters should be output' in compact
    )
    self_evaluation = (
        compact.startswith('the ground truth image displays')
        and 'underscore & line rules' in compact
        and 'provided ocr content' in compact
        and 'ocr has hallucinated' in compact
    )
    return empty_instruction or self_evaluation


def _number(value):
    if isinstance(value, bool):
        raise ModelError('解析结果坐标／置信度无效。')
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ModelError('解析结果坐标／置信度无效。') from None
    if not math.isfinite(value):
        raise ModelError('解析结果包含非有限坐标／置信度。')
    return value


def normalize_block(block: dict, page_size=None, *, engine=None) -> dict:
    if not isinstance(block, dict):
        raise ModelError('解析 blocks 必须是对象列表。')
    result = dict(block)
    if 'text' in result and not isinstance(result['text'], str):
        raise ModelError('解析 block 正文必须是字符串。')
    result.setdefault('type', 'text')
    if result.get('conf') is not None:
        result['conf'] = _number(result['conf'])
    system = result.get('coordinate_system', 'normalized')
    if system not in {'pixels', 'normalized'}:
        raise ModelError('解析 block 坐标系仅支持 pixels／normalized。')
    scale = [1.0, 1.0]
    if system == 'pixels' and page_size:
        scale = [_number(page_size[0]), _number(page_size[1])]
        if min(scale) <= 0:
            raise ModelError('解析页面尺寸必须大于零。')
    polygon = result.get('polygon')
    bbox = result.get('bbox')
    if system=='pixels' and not page_size and (polygon is not None or bbox is not None):
        raise ModelError('像素坐标须同时提供页面尺寸，才能归一化。')
    if polygon is not None:
        try:
            polygon = [[_number(p[0]) / scale[0], _number(p[1]) / scale[1]] for p in polygon]
            if len(polygon) < 3:
                raise ValueError()
        except (TypeError, IndexError, ValueError):
            raise ModelError('解析 polygon 必须有至少三个二维点。') from None
        result['polygon'] = polygon
        if bbox is None:
            bbox = [min(p[0] for p in polygon), min(p[1] for p in polygon),
                    max(p[0] for p in polygon), max(p[1] for p in polygon)]
            scale = [1.0, 1.0]
    if bbox is not None:
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise ModelError('解析 bbox 必须有四个坐标。')
        bbox = [_number(v) / scale[i % 2] for i, v in enumerate(bbox)]
        if bbox[2] < bbox[0] or bbox[3] < bbox[1]:
            raise ModelError('解析 bbox 边界顺序无效。')
        result['bbox'] = bbox
    if system == 'normalized' or page_size:
        for key in ('bbox', 'polygon'):
            if key in result:
                values = result[key] if key == 'bbox' else [v for p in result[key] for v in p]
                if any(v < -0.001 or v > 1.001 for v in values):
                    raise ModelError('归一化坐标超出页面边界。')
        result['coordinate_system'] = 'normalized'
        if 'bbox' in result:
            result['bbox'] = [min(1.0, max(0.0, v)) for v in result['bbox']]
        if 'polygon' in result:
            result['polygon'] = [[min(1.0, max(0.0, v)) for v in p] for p in result['polygon']]
    elif bbox is not None or polygon is not None:
        result['coordinate_system'] = 'pixels'
    if engine:
        result.setdefault('source', {'engine': engine})
    return result


def normalize_result(value, *, engine=None) -> ParseResult:
    if isinstance(value, ParseResult):
        data = value.to_dict()
    elif isinstance(value, dict):
        data = value
    else:
        data = {key: getattr(value, key, default) for key, default in
                [('text', None), ('conf', None), ('blocks', []), ('engine', None),
                 ('source', None), ('page_size', None), ('metadata', {}),
                 ('status','done'),('error',None)]}
    if not isinstance(data.get('text'), str):
        raise ModelError('解析结果缺少有效正文。')
    conf = None if data.get('conf') is None else _number(data['conf'])
    size = data.get('page_size')
    if size is not None:
        if not isinstance(size, (list, tuple)) or len(size) != 2:
            raise ModelError('解析页面尺寸必须是宽高数组。')
        size = [_number(item) for item in size]
        if min(size) <= 0:
            raise ModelError('解析页面尺寸必须大于零。')
    blocks = data.get('blocks') or []
    if not isinstance(blocks, list) or len(blocks) > 100000:
        raise ModelError('解析 blocks 列表无效或超限。')
    name = data.get('engine') or engine
    if name is not None and not isinstance(name,str):raise ModelError('解析引擎名称必须是字符串。')
    if data.get('source') is not None and not isinstance(data['source'],dict):raise ModelError('解析来源必须是对象。')
    if not isinstance(data.get('metadata') or {},dict):raise ModelError('解析 metadata 必须是对象。')
    status=data.get('status','done')
    if status not in {'done','error','cancelled'} or data.get('error') is not None and not isinstance(data['error'],str):
        raise ModelError('解析处理状态／错误格式无效。')
    metadata = dict(data.get('metadata') or {})
    error = data.get('error')
    if status == 'done' and metadata.get('provider') == 'mineru' and _mineru_prompt_echo(data['text']):
        status = 'error'
        error = 'MinerU 返回疑似 OCR 自评／提示词，已隔离该页；请核对原件后重试或人工校对。'
        metadata['quality_issue'] = {'code': 'provider_prompt_echo', 'action': 'quarantine'}
    return ParseResult(data['text'], conf,
                       [normalize_block(block, size, engine=name) for block in blocks],
                       name, data.get('source'), size, metadata,status,error)
