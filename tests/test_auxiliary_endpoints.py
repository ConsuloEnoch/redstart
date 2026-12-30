"""Exercise the text-only model probes without credentials, network or a library."""
import json
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from src import service_test
from src.model_access import auxiliary_endpoints as aux, cloud_protocols, services
from src.model_access.concurrency import CloudSlots
from src.model_access.contracts import ModelError, ProcessingCancelled


_SERVICES = {row["protocol"]: row for row in aux.AUXILIARY_ENDPOINTS}
_VECTOR = [0.2, -0.8]
_ROW = {"embedding": _VECTOR, "index": 0}
_SCORE = {"index": 0, "relevance_score": 0, "document": "private server output"}
_TEXT = "水渠合成史料测试文本。"
_PART = {"type": "text", "text": _TEXT}
_RANK = {"query": "史料", "documents": [_TEXT]}
_PROBES = {
    "siliconflow-multimodal": ("/embeddings", {"input": {"text": _TEXT}}, {"data": [_ROW]}),
    "dashscope-multimodal": (
        "/services/embeddings/multimodal-embedding/multimodal-embedding",
        {"input": {"contents": [{"text": _TEXT}]}}, {"output": {"embeddings": [_ROW]}},
    ),
    "ark-multimodal": (
        "/embeddings/multimodal", {"input": [_PART], "encoding_format": "float"}, {"data": _ROW},
    ),
    "cohere-multimodal": (
        "/embed", {"inputs": [{"content": [_PART]}], "input_type": "search_document",
                   "embedding_types": ["float"]}, {"embeddings": {"float": [_VECTOR]}},
    ),
    "voyage-multimodal": (
        "/multimodalembeddings", {"inputs": [{"content": [_PART]}]}, {"data": [{"embedding": _VECTOR}]},
    ),
    "gemini-multimodal": (
        "/models/gemini-embedding-2:embedContent", {"content": {"parts": [{"text": _TEXT}]}},
        {"embedding": {"values": _VECTOR}},
    ),
    "siliconflow-rerank": ("/rerank", {**_RANK, "top_n": 1}, {"results": [_SCORE]}),
    "dashscope-rerank": (
        "/services/rerank/text-rerank/text-rerank", {"input": _RANK, "parameters": {"top_n": 1}},
        {"output": {"results": [_SCORE]}},
    ),
    "voyage-rerank": ("/rerank", {**_RANK, "top_k": 1}, {"data": [_SCORE]}),
    "cohere-rerank": ("/rerank", {**_RANK, "top_n": 1}, {"results": [_SCORE]}),
}


def test_presets_are_unique_and_every_protocol_has_coverage():
    assert len({(r["protocol"], r["model"]) for r in aux.AUXILIARY_ENDPOINTS}) == 18
    assert len(aux.AUXILIARY_ENDPOINTS) == 18
    assert _SERVICES.keys() == _PROBES.keys()
    for row in aux.AUXILIARY_ENDPOINTS:
        assert row["base_url"].startswith("https://") and row["provider"]
        assert row["type"] == ("rerank" if row["protocol"].endswith("-rerank") else "multimodal_embedding")


@pytest.mark.parametrize("service", aux.AUXILIARY_ENDPOINTS, ids=lambda row: row["model"])
def test_one_synthetic_post_and_redacted_response(service):
    path, body, reply = _PROBES[service["protocol"]]
    http = Mock()
    http.json.return_value = reply
    model = service["model"]
    if service["protocol"] == "gemini-multimodal":
        model = "models/" + model
    control = Mock(return_value=True)
    configured = service | {"base_url": "https://synthetic.invalid/custom/", "name": "never transmitted"}
    result = aux.test_auxiliary(configured, http, control=control)
    assert result == ({"results": 1} if service["type"] == "rerank" else {"actual_dim": 2})
    http.json.assert_called_once_with(
        "POST", "https://synthetic.invalid/custom" + path, json={"model": model, **body},
        control=control, replayable=False, max_bytes=1024 * 1024,
    )


@pytest.mark.parametrize(("protocol", "reply"), [
    ("cohere-rerank", {"results": []}),
    ("siliconflow-rerank", {"results": [_SCORE, _SCORE]}),
    ("siliconflow-rerank", {"results": [_SCORE | {"index": False}]}),
    ("voyage-rerank", {"data": [_SCORE | {"relevance_score": float("nan")}]}),
    ("dashscope-rerank", {"output": {"results": [_SCORE | {"relevance_score": "private"}]}}),
    ("dashscope-rerank", {"output": None}),
    ("cohere-multimodal", {"embeddings": {"float": [[0, 0]]}}),
    ("cohere-multimodal", {"embeddings": [1, 2]}),
    ("gemini-multimodal", {"embedding": {"values": [True, 1]}}),
    ("ark-multimodal", {"data": {"embedding": "private"}}),
    ("voyage-multimodal", {"data": [{"embedding": [float("inf")]}]}),
    ("siliconflow-multimodal", {"data": [_ROW | {"index": 1}]}),
    ("dashscope-multimodal", {"output": {"embeddings": [_ROW]}, "code": "private"}),
    ("cohere-rerank", {"results": [_SCORE], "error": {"message": "private"}}),
])
def test_response_validation_hides_provider_content(protocol, reply):
    http = Mock()
    http.json.return_value = reply
    with pytest.raises(ModelError) as error:
        aux.test_auxiliary(_SERVICES[protocol], http, control=None)
    assert "private" not in str(error.value)
    http.json.assert_called_once()


def test_mismatched_protocol_invalid_path_and_cancellation():
    http = Mock()
    service = _SERVICES["gemini-multimodal"]
    for changes in ({"type": "embedding"}, {"protocol": "unknown"}, {"model": "../other?key=x"}):
        with pytest.raises(ModelError):
            aux.test_auxiliary(service | changes, http, control=None)
    with pytest.raises(ProcessingCancelled):
        aux.test_auxiliary(service, http, control=lambda: False)
    http.json.assert_not_called()
    with pytest.raises(ProcessingCancelled):
        aux.test_auxiliary(service, http, control=Mock(side_effect=[True, False]))
    http.json.assert_called_once()


@pytest.fixture
def transport(monkeypatch, tmp_path):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("SK_AUX_SYNTHETIC_KEY", "synthetic-key")
    monkeypatch.setattr(cloud_protocols, "slots", CloudSlots())
    send = Mock()
    monkeypatch.setattr(cloud_protocols, "send_request", send)
    return send


def _service(protocol):
    return _SERVICES[protocol] | {"base_url": "https://synthetic.invalid/v1", "key_env": "SK_AUX_SYNTHETIC_KEY",
                                  "name": "Synthetic probe", "id": "synthetic-probe"}


def _reply(payload, status=200):
    response = Mock(status_code=status, headers={})
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.iter_content.return_value = [json.dumps(payload).encode()]
    return response


@pytest.mark.parametrize("protocol", ["gemini-multimodal", "cohere-rerank"])
def test_credential_headers_and_no_replay_on_unavailable(transport, protocol):
    service = _service(protocol)
    send = transport
    send.return_value = _reply({"error": "synthetic-key"}, 503)
    with closing(cloud_protocols.CloudHTTP(service)) as http, pytest.raises(cloud_protocols.ProtocolHTTPError) as error:
        aux.test_auxiliary(service, http, control=None)
    assert error.value.status == 503 and "synthetic-key" not in str(error.value)
    send.assert_called_once()
    assert "synthetic-key" not in send.call_args.args[1]
    assert send.call_args.kwargs["allow_redirects"] is False
    assert send.call_args.kwargs["headers"] == (
        {"x-goog-api-key": "synthetic-key"} if protocol == "gemini-multimodal"
        else {"Authorization": "Bearer synthetic-key"}
    )


@pytest.mark.parametrize("protocol", _PROBES)
def test_service_probe_records_only_synthetic_status(transport, monkeypatch, protocol):
    forbidden = Mock(side_effect=AssertionError("Probe reached a business service"))
    for name in ("init_library", "connect", "_recoverable_directory"):
        monkeypatch.setattr(service_test, name, forbidden)
    for name in ("create_parser", "create_raw_embedder"):
        monkeypatch.setattr(cloud_protocols, name, forbidden)
    saved = services.save_service(_service(protocol))
    service = services.get_service(saved["id"])
    transport.return_value = _reply(_PROBES[protocol][2] | {"message": "private server output"})
    result = service_test.test_service(service)
    transport.assert_called_once()
    forbidden.assert_not_called()
    assert result["success"] and result["synthetic_only"]
    recorded = services.get_service(saved["id"])["test"]
    assert recorded["success"] and recorded["tested_revision"] == service["revision"]
    if saved["type"] == "multimodal_embedding":
        assert result["actual_dim"] == recorded["actual_dim"] == 2
    else:
        assert result["results"] == 1 and "actual_dim" not in recorded
    persisted = Path(saved["source_path"]).read_text("utf-8")
    for value in ("private server output", "synthetic-key", "relevance_score", _TEXT):
        assert value not in persisted and value not in json.dumps(result, ensure_ascii=False)

    transport.return_value = _reply({"error": "private server output"})
    with pytest.raises(ModelError) as failure:
        service_test.test_service(services.get_service(saved["id"]))
    failed = services.get_service(saved["id"])["test"]
    assert not failed["success"] and "actual_dim" not in failed
    assert failed["tested_revision"] == service["revision"]
    assert "private server output" not in json.dumps(failure.value.public_result)
    assert transport.call_count == 2
