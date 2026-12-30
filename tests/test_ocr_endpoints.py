"""One-page OCR wire contracts using synthetic inputs and no network."""
import base64
from contextlib import closing
import io
import json
from unittest.mock import Mock

import pymupdf
import pytest
import requests

from src.db import LIB_DB_NAME, connect, init_library
from src.model_access import cloud_protocols, services
from src.model_access.cloud_protocols import NativeAPIError, ProtocolHTTPError
from src.model_access.contracts import ModelError, ProcessingCancelled
from src.model_access.ocr_endpoints import OCR_ENDPOINTS, recognize_page


RAW = b"synthetic page"
IMAGE = "data:image/png;base64," + base64.b64encode(RAW).decode("ascii")
BASE = "https://synthetic.invalid/api/"
TEXT = "  民國十八年\n附記\n"


def service(protocol, model=None):
    return {"type": "ocr", "protocol": protocol, "base_url": BASE,
            "model": model or OCR_ENDPOINTS[protocol]["models"][0]}


def recognize(http, target, image=IMAGE):
    return recognize_page(target, http, image, control=None, source="local",
                          before_send=None)


@pytest.mark.parametrize("protocol,model,path,payload,reply", [
    ("glm-ocr", "glm-ocr", "layout_parsing", {"model": "glm-ocr", "file": IMAGE},
     {"md_results": TEXT, "data_info": {"num_pages": 1}}),
    *[("mistral-ocr", model, "ocr",
       {"model": model, "document": {"type": "image_url", "image_url": IMAGE}},
       {"pages": [{"index": 0, "markdown": TEXT}]})
      for model in ("mistral-ocr-latest", "mistral-ocr-4-1", "mistral-ocr-2512", "custom-alias")],
])
def test_image_document_and_markdown(protocol, model, path, payload, reply):
    http = Mock()
    http.json.return_value = reply
    control, before_send = Mock(), Mock()
    result = recognize_page(service(protocol, model), http, IMAGE, control=control,
                            source="local", before_send=before_send)
    assert result == TEXT
    http.json.assert_called_once_with(
        "POST", BASE + path, json=payload, creation=True, replayable=False,
        retry_limit=0, phase="vision", control=control, source="local", before_send=before_send)


@pytest.mark.parametrize("purpose", ["text_recognition", "rich_layout_recognition"])
@pytest.mark.parametrize("ext", ["png", "jpeg"])
def test_deepseek_multipart_uses_purpose_and_anonymous_filename(purpose, ext):
    http = Mock()
    text = "<｜ref｜>標題<｜/ref｜><｜box｜>[[0, 1, 2, 3]]<｜/box｜>\n" + TEXT
    http.json.return_value = {"purpose": purpose, "page_count": 1,
                              "pages": [{"index": 0, "text": text, "finish_reason": "stop"}]}
    result = recognize(http, service("deepseek-ocr", purpose), IMAGE.replace("png", ext))
    assert result == text
    http.json.assert_called_once_with(
        "POST", BASE + "tools/ocr", creation=True, replayable=False, retry_limit=0,
        control=None, source="local", before_send=None, phase="vision",
        data={"purpose": purpose}, files={"file": (f"page.{ext}", RAW, f"image/{ext}")})


def test_textin_binary_post_and_markdown():
    http = Mock()
    http.json.return_value = {
        "code": 200, "result": {"markdown": TEXT, "success_count": 1,
                                "pages": [{"page_id": 1, "status": "success"}]},
        "metrics": [{"status": "success"}],
    }
    assert recognize(http, service("textin-ocr")) == TEXT
    http.json.assert_called_once_with(
        "POST", BASE + "pdf_to_markdown", creation=True, replayable=False,
        retry_limit=0, phase="vision", control=None, source="local", before_send=None,
        data=RAW, headers={"Content-Type": "application/octet-stream"})


@pytest.mark.parametrize("code,blocked", [(40102, True), (40003, True), (40304, False)])
def test_textin_http_200_rejection(code, blocked):
    http = Mock()
    http.json.return_value = {"code": code, "result": {"markdown": TEXT}}
    with pytest.raises(NativeAPIError) as caught:
        recognize(http, service("textin-ocr"))
    assert caught.value.definite and caught.value.service_blocked is blocked
    assert caught.value.code == str(code)
    assert http.json.call_count == 1


def test_textin_rate_limit_slows_future_requests_without_resubmission(monkeypatch):
    from src.model_access.concurrency import slots
    feedback = Mock()
    monkeypatch.setattr(slots, "feedback", feedback)
    target = service("textin-ocr")
    http = Mock()
    http.json.return_value = {"code": 40306}
    with pytest.raises(NativeAPIError) as caught:
        recognize(http, target)
    assert caught.value.definite and not caught.value.service_blocked
    feedback.assert_called_once_with(target, congested=True)
    assert http.json.call_count == 1


@pytest.mark.parametrize("app_id,secret", [("", "synthetic-only"), ("synthetic-app", "")])
def test_textin_requires_both_authentication_fields_before_submit(monkeypatch, app_id, secret):
    monkeypatch.setenv("OCR_TEST_TOKEN", secret)
    target = service("textin-ocr") | {"workspace_id": app_id, "key_env": "OCR_TEST_TOKEN"}
    send = Mock()
    monkeypatch.setattr(cloud_protocols, "send_request", send)
    with closing(cloud_protocols.CloudHTTP(target)) as http:
        with pytest.raises(ModelError, match="App ID"):
            recognize(http, target)
    send.assert_not_called()


@pytest.mark.parametrize("protocol,reply", [
    ("glm-ocr", {"md_results": "  "}),
    ("glm-ocr", {"md_results": ["wrong type"]}),
    ("glm-ocr", {"md_results": TEXT, "data_info": {"num_pages": 2}}),
    ("deepseek-ocr", {"pages": [{"finish_reason": "length", "text": TEXT}]}),
    ("deepseek-ocr", {"pages": [{"text": TEXT}]}),
    ("deepseek-ocr", {"pages": [{"finish_reason": "stop", "index": 1, "text": TEXT}]}),
    ("deepseek-ocr", {"pages": [{"finish_reason": "stop", "text": TEXT}], "page_count": 2}),
    ("deepseek-ocr", {"pages": [{"finish_reason": "stop", "text": TEXT}], "purpose": "other"}),
    ("mistral-ocr", {"pages": []}),
    ("mistral-ocr", {"pages": [{"markdown": TEXT}, {"markdown": TEXT}]}),
    ("mistral-ocr", {"pages": [{"markdown": None}]}),
    ("textin-ocr", {"result": {"markdown": TEXT}}),
    ("textin-ocr", {"code": 50207, "result": {"markdown": TEXT}}),
    ("textin-ocr", {"code": 200, "result": {"markdown": TEXT, "success_count": 0}}),
    ("textin-ocr", {"code": 200, "result": {"markdown": TEXT, "pages": [{"status": "failed"}]}}),
    ("textin-ocr", {"code": 200, "result": {"markdown": TEXT}, "metrics": [{"status": "failed"}]}),
    ("textin-ocr", {"code": 200, "result": {"markdown": " "}}),
])
def test_bad_or_incomplete_results_never_become_page_text(protocol, reply):
    http = Mock()
    http.json.return_value = reply
    with pytest.raises(ModelError) as caught:
        recognize(http, service(protocol))
    assert TEXT not in str(caught.value)
    assert http.json.call_count == 1


@pytest.mark.parametrize("protocol", OCR_ENDPOINTS)
def test_http_200_provider_error_takes_priority_and_does_not_echo_data(protocol):
    http = Mock()
    http.json.return_value = {
        "error": {"code": "gateway_timeout_error", "message": "synthetic-private-message"},
        "md_results": TEXT, "pages": [{"markdown": TEXT, "finish_reason": "stop", "text": TEXT}],
    }
    with pytest.raises(NativeAPIError) as caught:
        recognize(http, service(protocol))
    assert caught.value.code == "gateway_timeout_error"
    assert "synthetic-private-message" not in str(caught.value)
    assert http.json.call_count == 1


@pytest.mark.parametrize("error", [ProcessingCancelled("stop"), ProtocolHTTPError(503, uncertain=True)])
def test_transport_errors_propagate_without_retry(error):
    http = Mock()
    http.json.side_effect = error
    with pytest.raises(type(error)) as caught:
        recognize(http, service("glm-ocr"))
    assert caught.value is error
    assert http.json.call_count == 1


@pytest.mark.parametrize("target,image", [
    (service("deepseek-ocr", "unknown-purpose"), IMAGE),
    (service("deepseek-ocr"), "data:image/png;base64,:"),
    (service("glm-ocr"), "https://synthetic.invalid/page.png"),
    (service("mistral-ocr"), "data:application/pdf;base64,AAAA"),
    (service("textin-ocr", "wrong-model"), IMAGE),
])
def test_invalid_input_is_rejected_before_sending(target, image):
    http = Mock()
    with pytest.raises(ModelError):
        recognize(http, target, image)
    http.json.assert_not_called()


@pytest.mark.parametrize("protocol,path,reply", [
    ("glm-ocr", "layout_parsing", {"md_results": TEXT}),
    ("deepseek-ocr", "tools/ocr", {
        "purpose": "text_recognition", "page_count": 1,
        "pages": [{"index": 0, "finish_reason": "stop", "text": TEXT}]}),
    ("mistral-ocr", "ocr", {"pages": [{"index": 0, "markdown": TEXT}]}),
    ("textin-ocr", "pdf_to_markdown", {"code": 200, "result": {"markdown": TEXT}}),
])
@pytest.mark.parametrize("lost", [False, True], ids=["success", "lost-response"])
def test_single_page_request_and_recovery(tmp_path, monkeypatch, protocol, path, reply, lost):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("OCR_TEST_TOKEN", "synthetic-only")
    monkeypatch.setattr(cloud_protocols, "temp_dir", lambda: tmp_path)
    root = tmp_path / "library"
    db, _ = init_library(root)
    db.close()
    source = tmp_path / "two-pages.pdf"
    with pymupdf.open() as pdf:
        for title in ("not selected", "selected"):
            pdf.new_page(width=100, height=80).insert_text((10, 30), title)
        pdf.save(source)
    target = services.validate_service(service(protocol) | {
        "id": protocol, "name": "Synthetic", "provider": OCR_ENDPOINTS[protocol]["provider"],
        "key_env": "OCR_TEST_TOKEN",
        **({"workspace_id": "synthetic-app"} if protocol == "textin-ocr" else {}),
    })
    calls = []

    def fake_send(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if lost:
            raise requests.ConnectionError("synthetic lost response")
        response = requests.Response()
        response.status_code = 200
        response.raw = io.BytesIO(b"\n\n" + json.dumps(reply).encode())
        return response

    monkeypatch.setattr(cloud_protocols, "send_request", fake_send)
    for resumed in (False, True):
        with closing(cloud_protocols.create_parser(target, {}, root)) as parser:
            assert parser.max_pages == 1
            parser.configure_file(source, [2])
            if lost:
                expected = cloud_protocols.RequestInProgress if resumed else ProtocolHTTPError
                with pytest.raises(expected) as caught:
                    parser.ocr_file_page(source, 2)
                assert caught.value.pending_recovery
            else:
                result = parser.ocr_file_page(source, 2)
                assert result.text == TEXT
                assert result.source["page_no"] == 2
        assert len(calls) == 1
    method, url, request = calls[0]
    assert (method, url) == ("POST", BASE + path)
    headers = requests.structures.CaseInsensitiveDict(request["headers"])
    if protocol == "textin-ocr":
        assert "Authorization" not in headers
        assert headers["x-ti-app-id"] == "synthetic-app"
        assert headers["x-ti-secret-code"] == "synthetic-only"
        assert headers["Content-Type"] == "application/octet-stream"
        assert request["data"].startswith(b"\x89PNG")
    else:
        assert headers["Authorization"] == "Bearer synthetic-only"
    with closing(connect(root / LIB_DB_NAME)) as conn:
        row, = conn.execute("SELECT * FROM parse_requests")
        assert json.loads(row["source_pages_json"]) == [2]
        assert row["state"] == ("unknown" if lost else "done")
        assert "synthetic-only" not in str(tuple(row))
