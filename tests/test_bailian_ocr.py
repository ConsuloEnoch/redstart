"""Exercise the model catalogue, selected-page OCR and route-only task recovery."""
import base64
from contextlib import closing
import json
import ssl

import pymupdf
import pytest
import requests

from gui.electron_sidecar import SidecarProtocol
from src.db import LIB_DB_NAME, connect
from src.model_access import bailian_direct as direct, business, cloud_protocols as cloud, services
from src.model_access.contracts import ModelError
from src.model_access.parser_jobs import service_semantics
from test_cloud_protocols import library, pdf, zip_result
from test_document_imports import setup, submit, plan, finish
from test_electron_sidecar import _request


OCR = dict(id="ba-ocr", name="Synthetic", type="ocr", provider="阿里云百炼",
           protocol="dashscope-ocr", model="qwen3.5-ocr", workspace_id="synthetic",
           key_env="NATIVE_TOKEN")
ROOT = "https://synthetic.cn-beijing.maas.aliyuncs.com/api/v1"
ENDPOINT = ROOT + "/services/aigc/multimodal-generation/generation"
MINERU = dict(id="mn", name="Synthetic", type="ocr", provider="MinerU", protocol="mineru-api",
              model="vlm", key_env="NATIVE_TOKEN")


@pytest.fixture(autouse=True)
def no_network(monkeypatch, tmp_path):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("NATIVE_TOKEN", "synthetic-native-token")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", lambda *_a, **_kw: pytest.fail("unexpected HTTP"))
    monkeypatch.setattr(direct, "_physical_interface", lambda: pytest.fail("unexpected route lookup"))


def response(payload):
    result = requests.Response()
    result.status_code = 200
    result._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    result._content_consumed = True
    return result


def transcript(parts, finish_reason="stop"):
    return {"output": {"finish_reason": None, "choices": [
        {"finish_reason": finish_reason, "message": {"role": "assistant", "content": parts}}]}}


def test_presets_and_business_recipe():
    assert {(p["region"], p["model"]) for p in services.service_presets()
            if p["protocol"] == "dashscope-ocr"} == {
        ("cn-beijing", "qwen3.5-ocr"), ("cn-beijing", "qwen-vl-ocr"), ("ap-southeast-1", "qwen-vl-ocr")}
    original = services.save_service(OCR)
    assert original["base_url"] == ROOT
    assert services.service_protocol({"provider": "qwen-ocr"}) == "openai-compatible"
    assert services.endpoint_advisory(OCR | {"base_url": ROOT.replace("api/v1", "compatible-mode/v1")})
    config = business.default_ingestion_config()
    config["parser"]["model_id"] = original["id"]
    frozen = business.resolve_ingestion_config(config)
    assert frozen["effective"]["parser"]["request_chunking"]["pages_per_chunk"] == 1
    assert frozen["services"]["parser"]["capabilities"]["supports_page_range"]
    config["parser"]["request_chunking"] = {"mode": "custom", "pages_per_chunk": 2}
    with pytest.raises(ModelError, match="分片"):
        business.resolve_ingestion_config(config)
    assert services.validate_service(OCR | {"model": "qwen-vl-ocr", "region": "ap-southeast-1"})[
        "base_url"] == ROOT.replace("cn-beijing", "ap-southeast-1")


@pytest.mark.parametrize("changes", [
    {"model": "text-embedding-v4"}, {"region": "ap-southeast-1"}, {"type": "embedding"},
    {"type": "llm"}, {"mineru_direct": True}, {"region": "wrong"}, {"protocol": "dashscope"},
    {"base_url": "https://proxy.invalid", "bailian_direct": True},
])
def test_ocr_rejects_unsupported_combinations(changes):
    with pytest.raises(ModelError):
        services.validate_service(OCR | changes)


@pytest.mark.parametrize("direct_flag", [True, False])
def test_service_test_and_import_only_selected_pages(tmp_path, monkeypatch, direct_flag):
    app, tasks = setup(tmp_path, monkeypatch)
    calls = []

    def send(adapter, request, **kwargs):
        assert isinstance(adapter, direct.DirectAdapter) == direct_flag
        assert request.method == "POST" and request.url == ENDPOINT
        assert request.headers["Authorization"] == "Bearer synthetic-native-token"
        payload = json.loads(request.body)
        assert payload["model"] == "qwen3.5-ocr"
        assert payload["parameters"] == {"ocr_options": {"task": "text_recognition"}}
        message, = payload["input"]["messages"]
        assert message["role"] == "user"
        image, = message["content"]
        prefix, body = image["image"].split(",", 1)
        assert prefix == "data:image/png;base64" and len(body) < 10_000_000
        assert base64.b64decode(body, validate=True).startswith(b"\x89PNG")
        calls.append(body)
        return response(transcript([{"text": "合成正文", "ocr_result": {"processed_text": "处理后"}},
                                    {"text": "第二行"}]))

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    model = services.save_service(OCR | {"bailian_direct": direct_flag})
    app.model_service_test(model["id"])
    result = finish(tasks)
    assert result.state == "done", result.error
    assert services.get_service(model["id"])["test"]["success"]
    assert len(calls) == 1 and "合成正文" not in json.dumps(result.result, ensure_ascii=False)
    preview = plan(app, tasks, [pdf(tmp_path / "three.pdf", 3)])
    config = business.default_ingestion_config()
    config["parser"].update(model_id=model["id"], page_range="1,3")
    receipt = submit(app, preview, [{"id": preview["units"][0]["id"], "title": "Synthetic"}],
                     "profile", {"ingestion": config, "remote_confirmed": True})
    finish(tasks)
    assert tasks.get(receipt["tasks"][0]["task_id"]).state == "done"
    assert len(set(calls)) == len(calls) == 3
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        rows = conn.execute("SELECT page_no,ocr_text FROM pages WHERE ocr_status='done' ORDER BY page_no")
        assert [tuple(r) for r in rows] == [(1, "合成正文\n第二行"), (3, "合成正文\n第二行")]
        assert conn.execute("SELECT count(*) FROM parse_requests WHERE state='done'").fetchone()[0] == 2


def test_image_input_preserves_page_cache(library, tmp_path, monkeypatch):
    path = tmp_path / "scan.png"
    pix = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 3600, 2500), False)
    pix.clear_with(237)
    pix.save(str(path))
    calls = []

    def send(adapter, request, **kwargs):
        assert request.url == ENDPOINT
        data = json.loads(request.body)["input"]["messages"][0]["content"][0]["image"]
        sent = pymupdf.Pixmap(base64.b64decode(data.split(",", 1)[1]))
        assert sent.width * sent.height <= 8_388_608
        calls.append(request.method)
        return response(transcript([{"ocr_result": {"processed_text": "合成扫描件"}}]))

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    model = services.validate_service(OCR | {"model": "qwen-vl-ocr"})
    for flag in (False, True):
        with closing(cloud.create_parser(model | {"bailian_direct": flag}, {}, library)) as parser:
            assert parser.ocr_image(path).text == "合成扫描件"
    assert calls == ["POST"]


@pytest.mark.parametrize("payload", [
    {}, {"output": None}, transcript([]), transcript([{"text": "  "}]),
    transcript([{"text": "private"}], "length"), transcript([{"text": "private"}], "content_filter"),
    transcript([{"text": "private"}], None), transcript([{"text": "private"}, None]),
    {"code": "InvalidApiKey", "message": "private", "status_code": 401},
])
def test_bad_native_output_never_yields_partial_text(payload):
    with pytest.raises(ModelError) as exc:
        cloud._bailian_page_text(payload, OCR)
    assert "private" not in str(exc.value)


def test_mineru_sidecar_check_is_distinct_and_needs_no_key(monkeypatch):
    seen = []
    monkeypatch.setattr(direct, "_probe", lambda host: seen.append(host) or {"ok": True})
    monkeypatch.setattr("src.processing.secret", lambda *_: pytest.fail("unexpected credentials"))
    with closing(SidecarProtocol()) as protocol:
        assert "services.check-mineru-direct" in protocol.handle(_request("host.hello"))["result"]["capabilities"]
        result = protocol.handle(_request("services.check-mineru-direct", base_url="https://mineru.net/api/v4"))
        assert result["ok"] and result["result"]["ok"]
        assert seen == ["mineru.net", "mineru.oss-cn-shanghai.aliyuncs.com"]


def test_mineru_saved_route_change_and_current_retry_reuse_the_pending_batch(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    calls = []
    upload = "https://mineru.oss-cn-shanghai.aliyuncs.com/api-upload/synthetic?Signature=example"

    def send(adapter, request, **kwargs):
        routed = isinstance(adapter, direct.DirectAdapter)
        calls.append((routed, request.method))
        if request.method == "POST":
            return response({"data": {"batch_id": "old", "file_urls": [upload]}})
        if request.method == "PUT":
            assert request.url == upload and "Authorization" not in request.headers
            if not routed:
                raise requests.exceptions.SSLError(ssl.SSLEOFError("synthetic"))
            return response(b"")
        if request.url.endswith("/batch/old"):
            state = "done" if (True, "PUT") in calls else "waiting-file"
            return response({"data": {"extract_result": [{"state": state, "full_zip_url":
                "https://cdn-mineru.openxlab.org.cn/pdf/synthetic.zip"}]}})
        return response(zip_result(["result"]))

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    original = services.save_service(MINERU)
    config = business.default_ingestion_config()
    config["parser"]["model_id"] = original["id"]
    preview = plan(app, tasks, [pdf(tmp_path / "test.pdf", 1)])
    options = {"ingestion": config, "remote_confirmed": True}
    receipt = submit(app, preview, [{"id": preview["units"][0]["id"], "title": "Synthetic"}], "profile", options)
    finish(tasks)
    first = tasks.get(receipt["tasks"][0]["task_id"])
    assert first.state == "partial" and calls == [(False, "POST"), (False, "PUT")]
    new = services.save_service(MINERU | {"mineru_direct": True})
    assert new["revision"] != original["revision"]
    assert service_semantics(original) == service_semantics(new)
    assert services.get_service(new["id"])["mineru_direct"]
    # A credential change is not a transport-only change.
    services.save_service(MINERU | {"mineru_direct": True, "key_env": "SYNTHETIC_OTHER"})
    with pytest.raises(ModelError, match="未决远端请求"):
        app.retry_import(app.generation, first.job_id, options | {"mode": "current"})
    services.save_service(MINERU | {"mineru_direct": True})
    retried = app.retry_import(app.generation, first.job_id, options | {"mode": "current"})
    finish(tasks)
    assert tasks.get(retried["task_id"]).state == "done"
    assert calls[2:] == [(True, "GET"), (True, "PUT"), (True, "GET"), (True, "GET")]
    assert services.save_service(MINERU | {"mineru_direct": False})["revision"] == original["revision"]
    assert "mineru_direct" not in services.get_service(original["id"])
