"""Provider brands, protocol routing and the shared service catalogue; synthetic only."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import tomlkit

from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import processing
from src.db import init_library
from src.model_access import cloud_protocols, services
from src.model_access.contracts import ModelError


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('PADDLE_PDX_CACHE_HOME', str(tmp_path / 'paddle-cache'))
    monkeypatch.setenv('FASTEMBED_CACHE_PATH', str(tmp_path / 'embed-cache'))
    # Do not invoke Windows DPAPI or read a real credential vault.
    monkeypatch.setattr(processing, '_protect', lambda value, decode=False: value[::-1])


def model(**changes):
    return dict(schema_version=3, id='synthetic', name='Synthetic', type='embedding',
                provider='OpenAI', model='synthetic', base_url='https://synthetic.invalid/v1') | changes


@pytest.mark.parametrize('provider', ['OpenAI', 'openai', '阿里云百炼', 'My research API'])
def test_free_provider_defaults_to_openai_protocol(provider):
    saved = services.validate_service(model(provider=provider))
    assert saved['provider'] == provider and saved['protocol'] == 'openai-compatible'
    assert services.service_capabilities(saved)['supported_dimensions'] == []


@pytest.mark.parametrize('provider', [None, '', '  ', 123, [], 'x' * 101, 'brand\0name'])
def test_provider_must_be_nonempty_bounded_string(provider):
    with pytest.raises(ModelError, match='服务商'):
        services.validate_service(model(provider=provider))


@pytest.mark.parametrize('protocol', ['', 'unknown', False, [], {}])
def test_explicit_protocol_is_independent_but_must_be_supported(protocol):
    with pytest.raises(ModelError, match='协议'):
        services.validate_service(model(protocol=protocol))


@pytest.mark.parametrize('provider,protocol,kind,actual,limit', [
    ('OpenAI', 'paddleocr-api', 'ocr', 'PP-StructureV3', 1000),
    ('OpenAI', 'mineru-api', 'ocr', 'pipeline', 200),
    ('阿里云百炼', 'dashscope', 'embedding', 'text-embedding-v4', 1),
    # An old provider token cannot override an explicitly selected protocol.
    ('qwen', 'openai-compatible', 'embedding', 'synthetic', 1),
    ('paddleocr', 'dashscope', 'embedding', 'text-embedding-v4', 1),
])
def test_capabilities_and_runtime_route_follow_protocol(provider, protocol, kind, actual, limit):
    value = services.validate_service(model(provider=provider, protocol=protocol, type=kind, model=actual))
    cap = services.service_capabilities(value)
    assert cloud_protocols._protocol(value) == protocol
    assert cap['max_pages_per_request'] == limit
    if protocol == 'dashscope':assert cap['supported_dimensions'] == [2048, 1536, 1024, 768, 512, 256, 128, 64]
    if protocol == 'paddleocr-api':assert cap['supports_table'] and cap['supports_formula']
    if protocol == 'mineru-api':assert cap['supported_ocr_modes'] == ['auto', 'force']


@pytest.mark.parametrize('provider,kind,actual,protocol,revision', [
    ('paddleocr', 'ocr', 'PaddleOCR-VL-1.6', 'paddleocr-api', 'e5161491836c9323c1dbe1929c0b334e424678ba975a5a7c885727216bcec287'),
    ('mineru', 'ocr', 'vlm', 'mineru-api', '45021f02507cda6793d6e567696c7b391d24f43d4a3d3185689cc100792e3b77'),
    ('qwen', 'embedding', 'text-embedding-v4', 'dashscope', '8bdef126bf826d6199454e562b23eea0172ae4f640f4ce6796a3c159942487a9'),
    ('custom', 'embedding', 'synthetic', 'openai-compatible', '03ba8b18803a4ccee02499370e8e03dbfe9b22ebaa1d63021455e2bcee1e9a88'),
])
def test_legacy_inference_and_explicit_file_keep_revision_and_bytes(tmp_path, provider, kind, actual, protocol, revision):
    raw = model(id='legacy-' + provider, name='Legacy', provider=provider, type=kind, model=actual)
    inferred = services.validate_service(raw)
    assert inferred['protocol'] == protocol
    assert services._revision(inferred) == revision
    assert cloud_protocols._protocol(raw) == protocol
    services.list_services()
    file = services.services_dir() / (provider + '.toml')
    file.write_text('# Preserved hand-written service\n' + tomlkit.dumps(raw | {'protocol': protocol}), encoding='utf-8')
    before = file.read_bytes()
    loaded = services.get_service(raw['id'])
    assert loaded['id'] == raw['id'] and loaded['revision'] == revision
    assert services.public_service(loaded)['revision'] == revision
    assert file.read_bytes() == before
    assert not file.with_suffix('.toml.bak').exists()  # Reading is not migration.


def test_native_defaults_and_constraints_use_protocol_not_brand():
    paddle = services.validate_service(model(provider='My vendor', protocol='paddleocr-api', type='ocr', base_url=''))
    mineru = services.validate_service(model(provider='My vendor', protocol='mineru-api', type='ocr', base_url=''))
    qwen = services.validate_service(model(provider='Alibaba Cloud', protocol='dashscope', model='text-embedding-v4',
                                          workspace_id='synthetic-workspace', base_url=''))
    assert paddle['base_url'] == 'https://paddleocr.aistudio-app.com'
    assert mineru['base_url'] == 'https://mineru.net/api/v4'
    assert qwen['base_url'] == 'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/api/v1'
    for protocol, kind in [('paddleocr-api', 'embedding'), ('mineru-api', 'embedding'), ('dashscope', 'ocr')]:
        with pytest.raises(ModelError, match='协议与模型类型'):
            services.validate_service(model(protocol=protocol, type=kind))
    with pytest.raises(ModelError, match='能力表'):
        services.validate_service(model(protocol='dashscope', model='unknown-native-model'))
    with pytest.raises(ModelError, match='Region'):
        services.validate_service(model(protocol='dashscope', model='text-embedding-v4', region='invalid-region'))
    with pytest.raises(ModelError, match='新加坡'):
        services.validate_service(model(protocol='dashscope', model='qwen3.7-text-embedding-flash', region='ap-southeast-1'))


def test_toml_capability_limit_compatibility_cannot_forge_native_caps_or_dimensions():
    generic = services.validate_service(model(capabilities={'max_input_tokens': 4096, 'supported_dimensions': [123]}))
    assert generic['capabilities'] == {'max_input_tokens': 4096}
    assert services.service_capabilities(generic)['supported_dimensions'] == []
    native = services.validate_service(model(provider='Anything', protocol='dashscope', model='text-embedding-v4',
        capabilities={'max_input_tokens': 128000, 'supported_dimensions': [123]}))
    cap = services.service_capabilities(native)
    assert cap['max_input_tokens'] == 8192 and 123 not in cap['supported_dimensions']
    with pytest.raises(ModelError, match='max_input_tokens'):
        services.validate_service(model(capabilities={'max_input_tokens': 1}))


def test_brand_rename_keeps_tested_dimension_revision_and_updates_only_file_metadata():
    saved = services.save_service(model())
    tested = services.record_test_result(saved['id'], {'success': True, 'actual_dim': 3}, expected_revision=saved['revision'])
    changed = services.save_service(tested | {'provider': 'A renamed service brand'}, expected_revision=tested['file_revision'])
    assert changed['provider'] == 'A renamed service brand'
    assert changed['revision'] == saved['revision'] and changed['file_revision'] != tested['file_revision']
    assert changed['capabilities']['supported_dimensions'] == [3]
    assert changed['test']['tested_revision'] == changed['revision']


def test_runtime_embedding_payload_is_selected_by_protocol_with_any_brand(monkeypatch):
    native = services.validate_service(model(provider='Not a routing key', protocol='dashscope', model='text-embedding-v4'))
    raw = cloud_protocols.create_raw_embedder(native, 64)
    calls = []
    def native_response(method, url, **kwargs):
        calls.append((method, url, kwargs['json']))
        return {'output': {'embeddings': [{'text_index': 0, 'embedding': [1.0] * 64}]}}
    monkeypatch.setattr(raw.http, 'json', native_response)
    assert raw.raw(['Synthetic text'], query=True).shape == (1, 64)
    assert calls[0][1].endswith('/services/embeddings/text-embedding/text-embedding')
    assert calls[0][2]['parameters']['text_type'] == 'query'
    custom = cloud_protocols.create_raw_embedder(services.validate_service(model(provider='qwen', protocol='openai-compatible')), None)
    def generic_response(method, url, **kwargs):
        calls.append((method, url, kwargs['json']))
        return {'data': [{'index': 0, 'embedding': [1, 2, 3]}]}
    monkeypatch.setattr(custom.http, 'json', generic_response)
    assert custom.raw(['Synthetic text']).shape == (1, 3)
    assert calls[-1][1].endswith('/embeddings') and 'parameters' not in calls[-1][2]


@pytest.mark.parametrize('alias,canonical,kind,actual', [
    ('openai', 'openai-compatible', 'embedding', 'synthetic'),
    ('paddle-jobs', 'paddleocr-api', 'ocr', 'PP-StructureV3'),
    ('mineru-batch', 'mineru-api', 'ocr', 'pipeline'),
])
def test_runtime_only_legacy_protocol_aliases_still_derive_capabilities(alias, canonical, kind, actual):
    value = model(protocol=alias, type=kind, model=actual)
    assert cloud_protocols._protocol(value) == canonical
    cap = cloud_protocols._service_caps(value)
    assert cap['max_pages_per_request'] == (1000 if canonical == 'paddleocr-api' else 200 if canonical == 'mineru-api' else 1)
    # Alias compatibility is for frozen/runtime objects, not newly saved files.
    with pytest.raises(ModelError, match='协议'):
        services.validate_service(value)


def test_global_services_and_fake_protected_key_survive_two_libraries_and_restart(tmp_path, capsys):
    first = tmp_path / 'library-one';second = tmp_path / 'library-two'
    for root in (first, second):
        conn, _ = init_library(root);conn.close()
    desktop = DesktopService(TaskManager())
    saved = desktop.model_service_save(model(), 'SYNTHETIC-KEY-FOR-TEST')
    expected_path = Path(saved['source_path'])
    assert expected_path.parent == services.services_dir()
    for root in (first, second):
        desktop.open(str(root))
        public = desktop.model_services()['services']
        assert len(public) == 1 and public[0]['id'] == saved['id'] and public[0]['key_set']
        assert processing.secret(services.get_service(saved['id'])) == 'SYNTHETIC-KEY-FOR-TEST'
        assert not (root / 'models').exists()
    # A fresh backend instance with empty in-memory file metadata reads the same vault.
    services._ORIGINS.clear()
    restarted = DesktopService(TaskManager())
    assert restarted.snapshot()['mode'] == 'none'
    assert restarted.model_services()['services'][0]['key_set']
    current = restarted.model_services()['services'][0]
    restarted.model_service_save(current | {'name': 'Edited after restart'}, '', expected_revision=current['file_revision'])
    assert processing.secret(services.get_service(saved['id'])) == 'SYNTHETIC-KEY-FOR-TEST'
    assert Path(services.public_service(services.get_service(saved['id']))['source_path']) == expected_path
    listed = subprocess.run([sys.executable, '-m', 'src.cli', 'models', 'services', '--json'],
        cwd=Path(__file__).resolve().parents[1], env=os.environ.copy(), capture_output=True, text=True, check=True)
    assert json.loads(listed.stdout)['services'][0]['id'] == saved['id']
    assert 'SYNTHETIC-KEY-FOR-TEST' not in listed.stdout and 'key_ref' not in listed.stdout
    assert 'SYNTHETIC-KEY-FOR-TEST' not in expected_path.read_text('utf-8')


def test_paused_local_legacy_cannot_become_callable_by_changing_brand_and_protocol(tmp_path):
    from src.model_access.profiles import save_profile
    saved = save_profile({'id': 'local-preserved', 'name': 'Local preserved', 'vision': {
        'adapter': 'ppocr', 'model': 'ppocr', 'python': str(tmp_path / 'python.exe'), 'cache_dir': str(tmp_path / 'cache')}})
    private = services.get_service(services.legacy_service_id(saved['id'], 'vision'))
    public = services.public_service(private)
    changed = services.save_service({key: value for key, value in public.items() if key != 'legacy'} |
        {'provider': 'OpenAI', 'protocol': 'openai-compatible', 'enabled': True, 'base_url': 'https://synthetic.invalid/v1'})
    assert changed['paused'] and changed['read_only'] and not changed['enabled']


@pytest.mark.parametrize('next_success', [False, True])
def test_cancelled_test_persists_distinctly_and_next_terminal_result_clears_marker(next_success):
    saved = services.save_service(model())
    cancelled = services.record_test_result(saved['id'], {'success': False}, cancelled=True,
                                             expected_revision=saved['revision'])
    assert cancelled['test']['cancelled'] is True and cancelled['test']['success'] is False
    assert '已取消' in cancelled['test']['message'] and '失败' not in cancelled['test']['message']
    services._ORIGINS.clear()
    reloaded = services.public_service(services.get_service(saved['id']))
    assert reloaded['test']['cancelled'] is True and reloaded['revision'] == saved['revision']
    updated = services.record_test_result(saved['id'], {'success': next_success}, expected_revision=saved['revision'])
    assert 'cancelled' not in updated['test'] and updated['test']['success'] is next_success


def test_cancelled_test_marker_is_strict_and_not_inferred_from_untrusted_metadata():
    saved = services.save_service(model())
    with pytest.raises(ModelError, match='取消标记'):
        services.record_test_result(saved['id'], {}, cancelled='yes')
    with pytest.raises(ModelError, match='取消标记'):
        services.validate_service(model(test={'cancelled': 'yes'}))
    result = services.record_test_result(saved['id'], {'success': False, 'cancelled': True})
    assert 'cancelled' not in result['test']
