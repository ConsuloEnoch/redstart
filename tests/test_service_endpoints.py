"""Known Alibaba protocol/path conflicts stay editable and never reach HTTP."""
import copy
import json
from pathlib import Path

import pytest

from src import processing, service_test
from src.model_access import cloud_protocols, services
from src.model_access.contracts import ModelError


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('PADDLE_PDX_CACHE_HOME', str(tmp_path / 'paddle-cache'))
    monkeypatch.setenv('FASTEMBED_CACHE_PATH', str(tmp_path / 'embed-cache'))
    monkeypatch.setattr(cloud_protocols.requests, 'request', lambda *a, **kw: pytest.fail('No real HTTP calls'))


def model(**changes):
    return dict(schema_version=3, id='endpoint-synthetic', name='Synthetic', type='embedding',
        provider='阿里云百炼', protocol='dashscope', model='text-embedding-v4',
        base_url='https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1') | changes


@pytest.mark.parametrize('host', [
    'synthetic-workspace.cn-beijing.maas.aliyuncs.com',
    'synthetic-workspace.ap-southeast-1.maas.aliyuncs.com',
    'maas.aliyuncs.com', 'dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com', 'dashscope-us.aliyuncs.com',
])
@pytest.mark.parametrize('path', ['/compatible-mode/v1', '/compatible-mode/v1/', '/compatible-mode/v1/embeddings'])
def test_native_protocol_official_compatible_path_advisory_is_safe_and_actionable(host, path):
    value = model(base_url='https://' + host + path, workspace_id='private-workspace-marker', key_ref='private-token-marker')
    before = copy.deepcopy(value)
    issue = services.endpoint_advisory(value)
    assert issue['code'] == 'dashscope-compatible-endpoint' and issue['suggested_path'] == '/api/v1'
    assert '百炼原生' in issue['message'] and '/compatible-mode/v1' in issue['message']
    assert '不会自动' in issue['message']
    assert host not in json.dumps(issue) and 'private-' not in json.dumps(issue)
    assert value == before


@pytest.mark.parametrize('host', [
    'synthetic-proxy.invalid', 'dashscope-proxy.example',
    'synthetic-workspace.maas.aliyuncs.com.proxy.invalid',
    'dashscope.aliyuncs.com.proxy.invalid', 'mydashscope.aliyuncs.com',
    'dashscope.custom.aliyuncs.com',
])
def test_custom_proxy_is_not_classified_from_provider_or_similar_hostname(host):
    value = model(base_url='https://' + host + '/compatible-mode/v1')
    assert services.endpoint_advisory(value) is None
    raw = cloud_protocols.create_raw_embedder(value, 64)
    assert raw.protocol == 'dashscope' and raw.service['base_url'] == value['base_url']


@pytest.mark.parametrize('protocol,path,expected', [
    ('dashscope', '/api/v1', None),
    ('dashscope', '/api/v1/services/embeddings/text-embedding/text-embedding', None),
    ('openai-compatible', '/compatible-mode/v1', None),
    ('openai-compatible', '/api/v1', 'openai-native-endpoint'),
    ('openai-compatible', '/api/v1/services/embeddings/text-embedding/text-embedding', 'openai-native-endpoint'),
    ('dashscope', '/compatible-mode/v10', None),
])
def test_advisory_follows_explicit_protocol_and_known_path_boundaries(protocol, path, expected):
    value = model(provider='OpenAI', protocol=protocol,
                  base_url='https://dashscope.aliyuncs.com' + path)
    issue = services.endpoint_advisory(value)
    assert (issue['code'] if issue else None) == expected


def test_wrong_old_endpoint_remains_listed_editable_and_not_rewritten(tmp_path):
    value = services.validate_service(model())
    revision = services._revision(value)
    saved = services.save_service(value)
    file = Path(saved['source_path'])
    before = file.read_bytes()
    private = services.get_service(value['id'])
    public = services.list_services()[0]
    assert public['endpoint_advisory']['code'] == 'dashscope-compatible-endpoint'
    assert not public['read_only'] and not public['paused'] and not services.service_errors()
    assert private['base_url'] == value['base_url'] and private['revision'] == revision
    assert file.read_bytes() == before
    edited = services.save_service(public | {'name': 'Edited while warning remains'}, expected_revision=public['file_revision'])
    assert edited['base_url'] == value['base_url'] and edited['revision'] == revision
    assert 'endpoint_advisory' not in file.read_text('utf-8')
    fixed = services.save_service(edited | {'base_url': value['base_url'].replace('/compatible-mode/v1', '/api/v1')}, expected_revision=edited['file_revision'])
    assert fixed['endpoint_advisory'] is None and fixed['revision'] != revision


def test_import_keeps_bad_endpoint_comment_and_original_config(tmp_path):
    file = tmp_path / 'wrong-endpoint.toml'
    import tomlkit
    file.write_text('# Preserve this old user configuration\n' + tomlkit.dumps(model()), encoding='utf-8')
    before = file.read_bytes()
    saved = services.import_service(file)['services'][0]
    assert saved['endpoint_advisory'] and saved['base_url'] == model()['base_url']
    assert file.read_bytes() == before
    assert '# Preserve this old user configuration' in Path(saved['source_path']).read_text('utf-8')


def test_embedding_and_parser_block_before_http_credentials_or_request_store(tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_protocols, 'CloudHTTP', lambda *a, **kw: pytest.fail('Must reject before HTTP construction'))
    monkeypatch.setattr(processing, 'secret', lambda *a, **kw: pytest.fail('Must not read credentials'))
    with pytest.raises(ModelError, match='百炼原生.*OpenAI 兼容路径') as exc:
        cloud_protocols.create_raw_embedder(model(), 64)
    assert 'synthetic-workspace' not in str(exc.value) and 'https://' not in str(exc.value)
    root = tmp_path / 'no-parser-library'
    with pytest.raises(ModelError, match='OpenAI 兼容平台不能使用百炼原生路径'):
        cloud_protocols.create_parser(model(type='ocr', protocol='openai-compatible',
            base_url='https://dashscope.aliyuncs.com/api/v1'), {}, root)
    assert not root.exists()


def test_real_test_entry_reports_friendly_error_and_preserves_service(tmp_path):
    saved = services.save_service(model())
    private = services.get_service(saved['id'])
    private['capabilities'] = services.service_capabilities(private)
    with pytest.raises(ModelError, match='Base URL 不匹配') as exc:
        service_test.test_service(private)
    assert not exc.value.public_result['success']
    assert exc.value.public_result['service']['endpoint_advisory']
    assert 'synthetic-workspace' not in exc.value.public_result['error']
    assert len(services.list_services()) == 1 and not services.service_errors()


@pytest.mark.parametrize('address', [
    'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/api/v1',
    'https://dashscope.aliyuncs.com/api/v1',
    'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com',
    'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/api/v1/services/embeddings/text-embedding/text-embedding',
])
def test_native_embedding_builder_uses_exact_documented_path_without_fallback(address, monkeypatch):
    raw = cloud_protocols.create_raw_embedder(model(base_url=address), 64)
    captured = []
    def synthetic_json(method, url, **kwargs):
        captured.append((method, url, kwargs['json']))
        return {'output': {'embeddings': [{'text_index': 0, 'embedding': [1.0] * 64}]}}
    monkeypatch.setattr(raw.http, 'json', synthetic_json)
    assert raw.raw(['Synthetic text'], query=False).shape == (1, 64)
    from urllib.parse import urlparse
    assert urlparse(captured[0][1]).path == '/api/v1/services/embeddings/text-embedding/text-embedding'
    assert captured[0][2]['parameters']['dimension'] == 64
    assert captured[0][2]['input'] == {'texts': ['Synthetic text']}
    assert raw.service['base_url'] == address
