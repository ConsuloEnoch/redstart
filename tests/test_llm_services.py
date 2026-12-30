"""LLM service management and synthetic probes share the cloud safety boundary."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from src import cli, processing, service_test
from src.model_access import business, cloud_protocols, services
from src.model_access.concurrency import CloudSlots
from src.model_access.contracts import ModelError, ProcessingCancelled

SECRET = 'SYNTHETIC-LLM-PRIVATE-TOKEN'


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('SYNTHETIC_LLM_KEY', SECRET)
    monkeypatch.setattr(cloud_protocols, 'slots', CloudSlots())


def model(reference='llm-one', **changes):
    return dict(schema_version=3, id=reference, name=reference, type='llm', provider='custom',
                protocol='openai-compatible', model='synthetic-chat',
                base_url='https://synthetic.invalid/v1', key_env='SYNTHETIC_LLM_KEY') | changes


def completion(text='OK', reason='stop'):
    return {'choices': [{'finish_reason': reason, 'message': {'role': 'assistant', 'content': text}}]}


class Response:
    def __init__(self, payload, status=200, raw=None):
        self.body = raw if raw is not None else json.dumps(payload).encode()
        self.status_code = status; self.headers = {}; self.closed = False
    def __enter__(self):return self
    def __exit__(self, *_):self.closed = True
    def iter_content(self, _size):yield self.body


def install_response(monkeypatch, payload=None, *, status=200, raw=None, error=None, callback=None):
    calls=[]; replies=[]
    def send(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if callback:callback()
        if error:raise error
        response=Response(completion() if payload is None else payload, status, raw)
        replies.append(response)
        return response
    monkeypatch.setattr(cloud_protocols, 'send_request', send)
    return calls, replies


def saved_model(**changes):
    saved=services.save_service(model(**changes))
    return services.get_service(saved['id'])


def test_llm_catalogue_has_no_guessed_model_limits_and_no_official_model_presets():
    first=services.save_service(model())
    second=services.save_service(model('llm-two', model='another-chat', base_url='https://another.invalid/api'))
    assert {item['id'] for item in services.list_services()} == {first['id'], second['id']}
    assert first['capabilities']['max_input_tokens'] is None
    assert 'supported_dimensions' not in first['capabilities']
    llm_presets=[item for item in services.service_presets() if item['type']=='llm']
    assert len(llm_presets)==1 and llm_presets[0]['model']=='' and llm_presets[0]['base_url']==''
    with pytest.raises(ModelError, match='不匹配'):services.validate_service(model(protocol='mineru-api'))
    with pytest.raises(ModelError, match='不匹配'):services.validate_service(model(protocol='dashscope'))
    for role in ('parser','embedding'):
        config=business.default_ingestion_config();config[role].update(enabled=True,model_id=first['id'])
        with pytest.raises(ModelError, match='类型.*不匹配'):
            business.resolve_ingestion_config(config,needs_parser=role=='parser',needs_embedding=role=='embedding')


def test_llm_key_keep_replace_clear_conflict_and_archive(monkeypatch):
    keys=[]
    monkeypatch.setattr(processing, 'store_secret', lambda key: keys.append(key) or f'private-ref-{len(keys)}')
    first=services.save_service(model(key_env=''), SECRET)
    assert services.get_service(first['id'])['key_ref']=='private-ref-1'
    kept=services.save_service(first,'',expected_revision=first['file_revision'])
    assert kept['revision']==first['revision'] and services.get_service(first['id'])['key_ref']=='private-ref-1'
    replaced=services.save_service(kept,'SYNTHETIC-REPLACEMENT',expected_revision=kept['file_revision'])
    assert replaced['revision']!=kept['revision'] and services.get_service(first['id'])['key_ref']=='private-ref-2'
    with pytest.raises(ModelError, match='外部修改'):
        services.save_service(first,expected_revision=kept['file_revision'])
    cleared=services.save_service(replaced,clear_key=True,expected_revision=replaced['file_revision'])
    assert not cleared['credential_present'] and 'key_ref' not in services.get_service(first['id'])
    assert SECRET not in Path(cleared['source_path']).read_text('utf-8')
    assert SECRET not in json.dumps(first) and 'private-ref-1' not in json.dumps(first)
    services.archive_service(first['id'],expected_revision=cleared['file_revision'])
    assert services.list_services()==[] and services.get_service(first['id'],include_archived=True)['archived']


def test_probe_is_one_nonstreaming_text_request_with_no_library_or_output_persistence(tmp_path, monkeypatch):
    calls, replies=install_response(monkeypatch, completion('SYNTHETIC-PRIVATE-REPLY'))
    def forbidden(*_args, **_kwargs):raise AssertionError('An LLM probe cannot generate or read OCR fixtures')
    for name in ('init_library','connect','_recoverable_directory'):monkeypatch.setattr(service_test,name,forbidden)
    monkeypatch.setattr(cloud_protocols,'create_parser',forbidden)
    monkeypatch.setattr(cloud_protocols,'create_raw_embedder',forbidden)
    service=saved_model()
    result=service_test.test_service(service)
    assert result['success'] and result['synthetic_only'] and result['service_revision']==service['revision']
    assert len(calls)==1 and calls[0][0:2]==('POST','https://synthetic.invalid/v1/chat/completions')
    request=calls[0][2]
    assert request['headers']['Authorization']=='Bearer '+SECRET
    assert request['allow_redirects'] is False and request['timeout']==(10,120)
    assert set(request['json'])=={'model','messages','stream'} and request['json']['stream'] is False
    assert request['json']['messages']==[{'role':'user','content':'完全合成的模型连接测试，不含个人资料。请仅回复 OK。'}]
    assert all(reply.closed for reply in replies)
    assert not (tmp_path/'runtime/tmp/service-tests').exists()
    assert 'SYNTHETIC-PRIVATE-REPLY' not in json.dumps(result)
    assert SECRET not in json.dumps(result)
    file=Path(result['service']['source_path'])
    assert 'SYNTHETIC-PRIVATE-REPLY' not in file.read_text('utf-8')
    assert result['service']['test']['tested_revision']==service['revision']


@pytest.mark.parametrize('payload,match', [
    ({}, '缺少'), ({'choices': []}, '缺少'), ({'choices': [None]}, '缺少'),
    (completion(None), '非空'), (completion('  '), '非空'), (completion([]), '非空'),
    (completion('unfinished', 'length'), '截断'), (completion('refused', 'content_filter'), '正常结束'),
    (completion('partial', None), '正常结束'), (completion('', 'tool_calls'), '正常结束'),
])
def test_invalid_or_incomplete_completion_fails_without_recording_raw_output(monkeypatch, payload, match):
    calls, replies=install_response(monkeypatch,payload)
    service=saved_model()
    with pytest.raises(ModelError,match=match) as caught:service_test.test_service(service)
    result=caught.value.public_result
    assert not result['success'] and not result.get('inconclusive') and len(calls)==1
    assert all(reply.closed for reply in replies)
    assert 'unfinished' not in json.dumps(result) and 'refused' not in json.dumps(result)


@pytest.mark.parametrize('status',[400,401,403,404,429,500,502,503,504])
def test_http_failures_never_replay_generation_or_echo_response(monkeypatch,status):
    calls,_=install_response(monkeypatch, {'error': {'message': SECRET+' synthetic private response'}},status=status)
    service=saved_model()
    with pytest.raises(cloud_protocols.ProtocolHTTPError,match=f'HTTP {status}') as caught:service_test.test_service(service)
    result=caught.value.public_result
    assert len(calls)==1 and not result['success'] and not result.get('pending_recovery')
    assert bool(result.get('inconclusive'))==(status in {429,500,502,503,504})
    assert SECRET not in json.dumps(result) and 'synthetic private response' not in str(caught.value)


@pytest.mark.parametrize('error',[requests.ReadTimeout(SECRET),requests.ConnectionError(SECRET),requests.exceptions.SSLError(SECRET)])
def test_network_failure_is_inconclusive_and_manual_retest_is_a_new_request(monkeypatch,error):
    calls,_=install_response(monkeypatch,error=error)
    service=saved_model()
    for _ in range(2):
        with pytest.raises(cloud_protocols.ProtocolHTTPError) as caught:service_test.test_service(service)
        result=caught.value.public_result
        assert result['inconclusive'] and not result.get('pending_recovery') and SECRET not in json.dumps(result)
    assert len(calls)==2
    test=services.get_service(service['id'])['test']
    assert '新的请求' in test['message'] and '恢复' not in test['message']


def test_bad_json_does_not_echo_private_response(monkeypatch):
    calls,_=install_response(monkeypatch,raw=SECRET.encode())
    with pytest.raises(ModelError,match='JSON') as caught:service_test.test_service(saved_model())
    assert len(calls)==1 and SECRET not in json.dumps(caught.value.public_result)


def test_cancel_before_and_during_response_closes_client_without_success(monkeypatch):
    cancel=threading.Event();cancel.set()
    calls,_=install_response(monkeypatch)
    service=saved_model()
    with pytest.raises(ProcessingCancelled):service_test.test_service(service,cancel)
    assert calls==[]
    cancel.clear();calls,replies=install_response(monkeypatch,callback=cancel.set)
    with pytest.raises(ProcessingCancelled) as caught:service_test.test_service(service,cancel)
    assert len(calls)==1 and replies[0].closed and caught.value.public_result['cancelled']
    assert not services.get_service(service['id'])['test']['success']


def test_late_probe_does_not_update_a_new_connection_revision(monkeypatch):
    service=saved_model()
    def changed():
        value=services.public_service(services.get_service(service['id']))
        services.save_service(value | {'model':'new-synthetic-model'},expected_revision=value['file_revision'])
    install_response(monkeypatch,callback=changed)
    result=service_test.test_service(service)
    current=services.get_service(service['id'])
    assert result['configuration_changed'] and current['revision']!=service['revision']
    assert not current['test'].get('success')


def test_cli_service_commands_reuse_catalogue_without_switching_legacy_llm(tmp_path,monkeypatch,capsys):
    legacy=tmp_path/'library';legacy.mkdir()
    config=legacy/'config.toml';config.write_text('[llm]\nmodel="old-cli-model"\n',encoding='utf-8')
    original=config.read_bytes()
    file=tmp_path/'llm.toml';file.write_text('schema_version=3\nid="cli-llm"\nname="CLI LLM"\ntype="llm"\nprovider="custom"\nprotocol="openai-compatible"\nmodel="synthetic-chat"\nbase_url="https://synthetic.invalid/v1"\nkey_env="SYNTHETIC_LLM_KEY"\n',encoding='utf-8')
    cli.cmd_models(SimpleNamespace(action='service-import',source=str(file),json=True))
    assert json.loads(capsys.readouterr().out)['services'][0]['type']=='llm'
    cli.cmd_models(SimpleNamespace(action='services',json=True))
    assert json.loads(capsys.readouterr().out)['services'][0]['id']=='cli-llm'
    calls,_=install_response(monkeypatch)
    with pytest.raises(ModelError,match='allow-remote'):cli.cmd_models(SimpleNamespace(action='service-test',source='cli-llm',json=True,allow_remote=False))
    assert not calls
    cli.cmd_models(SimpleNamespace(action='service-test',source='cli-llm',json=True,allow_remote=True))
    assert json.loads(capsys.readouterr().out)['success'] and len(calls)==1
    assert config.read_bytes()==original
    cli.cmd_models(SimpleNamespace(action='service-archive',source='cli-llm',json=True))
    assert json.loads(capsys.readouterr().out)['archived']
