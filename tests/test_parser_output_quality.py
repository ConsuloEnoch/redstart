"""Synthetic provider-output fixtures; never use private library contents."""
import io
import json
import zipfile

import pytest

from src.model_access.contracts import ParseResult
from src.model_access.normalizers import normalize_result
from src.model_access.cloud_protocols import mineru_results


EMPTY_INSTRUCTION = (
    'The OCR result should be empty according to Rule 9. '
    'No text or placeholder characters should be output.'
)
EVALUATION = (
    'The Ground Truth image displays a line. UNDERSCORE & LINE RULES apply. '
    'The provided OCR content is not source text: the OCR has hallucinated.'
)


@pytest.mark.parametrize('text', [EMPTY_INSTRUCTION, EVALUATION])
def test_known_mineru_prompt_echo_is_quarantined_without_destroying_raw_output(text):
    value = ParseResult(text, blocks=[{'type': 'text', 'text': text}],
                        engine='MinerU:vlm', metadata={'provider': 'mineru'})
    result = normalize_result(value)
    assert result.status == 'error'
    assert '提示词' in result.error
    assert result.text == text
    assert result.blocks[0]['text'] == text
    assert result.metadata['quality_issue'] == {'code': 'provider_prompt_echo', 'action': 'quarantine'}
    assert value.status == 'done'
    assert value.metadata == {'provider': 'mineru'}
    assert normalize_result(result).to_dict() == result.to_dict()


@pytest.mark.parametrize('text', [
    'An OCR system reads printed text. Rule 9 is discussed in this chapter.',
    'The OCR result should be empty if the scanned page contains no writing.',
    'The Ground Truth image displays the first line of the source document.',
    'The OCR has hallucinated is an example sentence used in this manual.',
    '<script>const OCR = "example source code";</script>',
    'OCR 评估文献：' + EVALUATION,
    'An author writes: ' + EMPTY_INSTRUCTION,
    '',
])
def test_real_source_text_and_code_are_not_blanket_filtered(text):
    result = normalize_result(ParseResult(text, metadata={'provider': 'mineru'}))
    assert result.status == 'done'
    assert result.text == text
    assert not result.error


def test_echo_detection_is_provider_scoped_and_does_not_change_explicit_failure():
    result = normalize_result(ParseResult(EMPTY_INSTRUCTION, metadata={'provider': 'paddleocr'}))
    assert result.status == 'done'
    failed = normalize_result(ParseResult(EMPTY_INSTRUCTION, status='error', error='original failure', metadata={'provider': 'mineru'}))
    assert failed.error == 'original failure'


def test_mineru_fragment_keeps_good_neighbor_and_exact_original_page_mapping():
    payload = {'pdf_info': [
        {'page_idx': 0, 'para_blocks': [{'type': 'text', 'text': 'Synthetic historical source paragraph.'}]},
        {'page_idx': 1, 'para_blocks': [{'type': 'text', 'text': EVALUATION}]},
        {'page_idx': 2, 'para_blocks': []},
    ]}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('synthetic_middle.json', json.dumps(payload))
    results = mineru_results(stream.getvalue(), [7, 8, 9], [[200, 300]] * 3, 'MinerU:vlm')
    assert results['7']['status'] == 'done'
    assert results['7']['source']['page_no'] == 7
    assert results['8']['status'] == 'error'
    assert results['8']['text'] == EVALUATION
    assert results['8']['source']['page_no'] == 8
    assert results['9']['status'] == 'done'
    assert results['9']['text'] == ''
