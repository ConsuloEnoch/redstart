"""Offline checks for the text-only endpoint catalog and wire contracts."""
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from src.model_access.contracts import ModelError, ProcessingCancelled
from src.model_access.embedding_endpoints import (
    EMBEDDING_ENDPOINTS, SPECIAL_EMBEDDING_PROTOCOLS, embed_texts,
)


def test_text_catalog_is_complete_and_bounded():
    expected = {
        "api.siliconflow.cn": {"Qwen/Qwen3-Embedding-0.6B", "Qwen/Qwen3-Embedding-4B",
                               "Qwen/Qwen3-Embedding-8B", "BAAI/bge-m3", "Pro/BAAI/bge-m3"},
        "dashscope.aliyuncs.com": {"text-embedding-v4"},
        "open.bigmodel.cn": {"embedding-3"},
        "ark.cn-beijing.volces.com": {"doubao-embedding-text-240715", "doubao-embedding-large-text-250515"},
        "api.voyageai.com": {"voyage-4", "voyage-4-lite", "voyage-4-large"},
        "api.cohere.com": {"embed-v4.0", "embed-v5.0-fast", "embed-v5.0-pro"},
        "api.openai.com": {"text-embedding-3-small", "text-embedding-3-large"},
        "api.jina.ai": {"jina-embeddings-v4", "jina-embeddings-v5-text-nano"},
    }
    assert len(EMBEDDING_ENDPOINTS) == sum(map(len, expected.values()))
    actual = {}
    for entry in EMBEDDING_ENDPOINTS:
        url = urlsplit(entry["base_url"])
        assert url.scheme == "https" and not (url.username or url.password or url.query or url.fragment)
        assert not url.path.endswith(("/embed", "/embeddings"))
        assert entry["protocol"] in SPECIAL_EMBEDDING_PROTOCOLS | {"openai-compatible"}
        assert 32 <= entry["max_input_tokens"] <= 128000
        assert 1 <= entry["max_batch"] <= 64
        actual.setdefault(url.hostname, set()).add(entry["model"])
    assert actual == expected
    budgets = {item["model"]: item for item in EMBEDDING_ENDPOINTS}
    assert budgets["embedding-3"]["max_input_tokens"] == 3072
    assert budgets["text-embedding-v4"]["max_batch"] <= 10
    for model, limit in [("voyage-4-lite", 1_000_000), ("voyage-4", 320_000), ("voyage-4-large", 120_000)]:
        assert budgets[model]["max_batch"] * budgets[model]["max_input_tokens"] <= limit


@pytest.mark.parametrize("query", [True, False])
@pytest.mark.parametrize("service", [
    pytest.param(item, id=item["model"]) for item in EMBEDDING_ENDPOINTS
    if item["protocol"] in SPECIAL_EMBEDDING_PROTOCOLS
])
def test_special_payloads_preserve_order_and_roles(service, query):
    http, control = Mock(), Mock()
    texts = ["合成查询"] if query else ["甲", "乙"]
    vectors = [[0.1, 0.2], [0.2, 0.1]][:len(texts)]
    payload = {"model": service["model"]}
    if service["provider"] == "Cohere":
        route = "/embed"
        payload.update(texts=texts, embedding_types=["float"], truncate="NONE",
                       input_type="search_query" if query else "search_document")
        http.json.return_value = {"embeddings": {"float": vectors}}
    else:
        route = "/embeddings"
        if service["provider"] == "Voyage AI":
            payload.update(input=texts, output_dtype="float", truncation=False,
                           input_type="query" if query else "document")
        else:
            payload.update(input=texts, task="retrieval.query" if query else "retrieval.passage", truncate=False)
        http.json.return_value = {"data": [{"embedding": vectors[i], "index": i}
                                           for i in reversed(range(len(vectors)))]}
    assert embed_texts(service, http, texts, query=query, control=control) == vectors
    http.json.assert_called_once_with("POST", service["base_url"] + route, json=payload,
                                     control=control, replayable=True)


@pytest.mark.parametrize("protocol,result", [
    ("cohere-embed", {"embeddings": {"int8": [[1], [2]]}}),
    ("cohere-embed", {"embeddings": {"float": [[1]]}}),
    ("cohere-embed", {"embeddings": {"float": [[1], [True]]}}),
    ("jina-embed", {"data": [{"index": 0, "embedding": [1]}, {"index": 0, "embedding": [2]}]}),
    ("jina-embed", {"data": [{"index": 0, "embedding": [1]}, {"index": True, "embedding": [2]}]}),
    ("voyage-embed", {"data": [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": []}]}),
    ("voyage-embed", {"error": "sensitive response"}),
])
def test_malformed_responses_do_not_leak_or_replay(protocol, result):
    service = next(item for item in EMBEDDING_ENDPOINTS if item["protocol"] == protocol)
    http = Mock()
    http.json.return_value = result
    with pytest.raises(ModelError) as exc:
        embed_texts(service, http, ["甲", "乙"], query=False, control=None)
    assert "sensitive" not in str(exc.value)
    http.json.assert_called_once()


def test_no_protocol_fallback_and_no_replay_on_cancel():
    http = Mock()
    with pytest.raises(ModelError):
        embed_texts({"protocol": "unknown", "model": "unknown"}, http, ["甲"], query=True, control=None)
    http.json.assert_not_called()
    http.json.side_effect = ProcessingCancelled("cancel")
    service = next(item for item in EMBEDDING_ENDPOINTS if item["protocol"] == "cohere-embed")
    with pytest.raises(ProcessingCancelled):
        embed_texts(service, http, ["甲"], query=True, control=None)
    http.json.assert_called_once()


@pytest.mark.parametrize("model", ["embed-v5.0-fast", "voyage-4-large", "jina-embeddings-v5-text-nano"])
def test_measured_dimension_frozen_batch_and_index_space(model, tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    from src import service_test
    from src.chunk_index import space_id
    from src.model_access import business, cloud_protocols, services

    preset = next(item for item in services.service_presets()
                  if item["type"] == "embedding" and item["model"] == model)
    wire = preset["protocol"]
    root = "https://synthetic.invalid/v2" if wire == "cohere-embed" else "https://synthetic.invalid/v1"
    saved = services.save_service(preset | {"id": "synthetic", "base_url": root})
    assert saved["capabilities"]["supported_dimensions"] == []
    recipe = {"embedding": {"model_id": saved["id"], "enabled": True}}
    with pytest.raises(ModelError, match="维度"):
        business.resolve_ingestion_config(recipe, needs_parser=False)

    calls = []

    def synthetic_http(self, method, url, *, json, **kwargs):
        assert method == "POST" and json["model"] == model
        assert url == root + ("/embed" if wire == "cohere-embed" else "/embeddings")
        calls.append(json)
        texts = json["texts"] if wire == "cohere-embed" else json["input"]
        vectors = [[3., 4., 0.], [0., 2., 0.]][:len(texts)]
        if wire == "cohere-embed":
            return {"embeddings": {"float": vectors}}
        return {"data": [{"embedding": vec, "index": i}
                         for i, vec in reversed(list(enumerate(vectors)))]}

    monkeypatch.setattr(cloud_protocols.CloudHTTP, "json", synthetic_http)
    result = service_test.test_service(services.get_service(saved["id"]))
    assert result["success"] and result["actual_dim"] == 3
    assert result["service"]["capabilities"]["supported_dimensions"] == [3]
    snapshot = business.resolve_ingestion_config(recipe, needs_parser=False)
    service = snapshot["services"]["embedding"]
    settings = snapshot["effective"]["embedding"]
    assert settings["dimension"] == 3
    assert settings["max_batch"] == preset["capabilities"]["max_batch"] > 2
    with pytest.raises(ModelError, match="维度"):
        business.resolve_ingestion_config({"embedding": recipe["embedding"] | {"dimension": 2}},
                                          needs_parser=False)
    chunking = settings["text_chunking"]
    space = space_id(service, 3, chunking)
    assert space == space_id(service | {"name": "新名称"}, 3, chunking)
    assert space != space_id(service | {"protocol": "openai-compatible"}, 3, chunking)
    assert space != space_id(service | {"base_url": root + "/other"}, 3, chunking)
    assert space != space_id(service, 2, chunking)

    # Resume a historical batch with tighter caps than the current preset.
    frozen = service["capabilities"] | {"max_batch": 2, "max_input_tokens": 64}
    engine = cloud_protocols.create_raw_embedder(service, 3, frozen_capabilities=frozen)
    try:
        with pytest.raises(ModelError, match="批量"):
            engine.raw(["甲", "乙", "丙"])
        with pytest.raises(ModelError, match="输入"):
            engine.raw(["甲" * 17])
        assert len(calls) == 1
        vectors = engine.raw(["甲", "乙"])
        assert vectors[0].tolist() == pytest.approx([0.6, 0.8, 0])
        assert vectors[1].tolist() == pytest.approx([0, 1, 0])
        query = engine.raw(["合成问题"], query=True)
        assert query.shape == (1, 3) and engine.actual_dimension == 3
        assert len(calls) == 3
        assert calls[-1].get("input_type", calls[-1].get("task")) == {
            "cohere-embed": "search_query", "voyage-embed": "query", "jina-embed": "retrieval.query",
        }[wire]
    finally:
        engine.close()
    changed = services.save_service(saved | {"base_url": root + "/other"})
    assert changed["capabilities"]["supported_dimensions"] == []
