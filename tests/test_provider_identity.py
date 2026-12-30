"""Provider branding does not change a parser's wire/cache semantics."""
from src.model_access.parser_jobs import digest_json, service_semantics


def test_parser_branding_preserves_legacy_semantic_hash():
    service={'id':'saved','provider':'qwen','protocol':'dashscope','model':'text-embedding-v4',
             'base_url':'https://synthetic.invalid/api/v1','workspace_id':'sample','region':'cn-beijing'}
    original={key:service.get(key) for key in ('id','provider','protocol','model','base_url','workspace_id','region')}
    original['legacy_parameters']={}
    assert service_semantics(service)==digest_json(original)
    assert service_semantics(service|{'provider':'阿里云百炼'})==service_semantics(service)


def test_parser_protocol_and_endpoint_still_change_semantics():
    service={'id':'saved','provider':'OpenAI','protocol':'openai-compatible','model':'synthetic',
             'base_url':'https://synthetic.invalid/v1'}
    assert service_semantics(service|{'provider':'另一家服务商'})==service_semantics(service)
    assert service_semantics(service|{'protocol':'paddleocr-api'})!=service_semantics(service)
    assert service_semantics(service|{'base_url':'https://second.invalid/v1'})!=service_semantics(service)
