"""Online text embedding presets and retrieval-specific HTTP payloads."""
from __future__ import annotations

from .contracts import ModelError


SPECIAL_EMBEDDING_PROTOCOLS = frozenset({"cohere-embed", "voyage-embed", "jina-embed"})


def embedding_prefixes(service):
    """Match old space IDs, allowing a new explicit (even empty) override."""
    legacy = (service.get("legacy") or {}).get("parameters") or {}
    return {key: service.get(key, legacy.get(key, "")) for key in ("query_prefix", "document_prefix")}


def _presets(provider, base_url, models, *, protocol="openai-compatible"):
    return [
        dict(protocol=protocol, provider=provider, base_url=base_url, model=model,
             max_input_tokens=tokens, max_batch=batch)
        for model, tokens, batch in models
    ]


# Batch limits are application budgets, not vendor throughput guarantees. Use
# the indexer's usual 16 rows unless the API or its total token budget is lower.
EMBEDDING_ENDPOINTS: list[dict] = [
    *_presets("硅基流动", "https://api.siliconflow.cn/v1", [
        ("Qwen/Qwen3-Embedding-0.6B", 32768, 16),
        ("Qwen/Qwen3-Embedding-4B", 32768, 16),
        ("Qwen/Qwen3-Embedding-8B", 32768, 16),
        ("BAAI/bge-m3", 8192, 16),
        ("Pro/BAAI/bge-m3", 8192, 16),
    ]),
    *_presets("阿里云百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1", [
        ("text-embedding-v4", 8192, 10),
    ]),
    *_presets("智谱开放平台", "https://open.bigmodel.cn/api/paas/v4", [
        ("embedding-3", 3072, 16),
    ]),
    # Existing Ark deployments only. Its text endpoint recommends <=4 rows.
    *_presets("火山方舟", "https://ark.cn-beijing.volces.com/api/v3", [
        ("doubao-embedding-text-240715", 4096, 4),
        ("doubao-embedding-large-text-250515", 4096, 4),
    ]),
    # https://docs.voyageai.com/reference/embeddings-api
    # Aggregate token ceilings: 1M, 320K, 120K. Budget for full-sized rows.
    *_presets("Voyage AI", "https://api.voyageai.com/v1", [
        ("voyage-4-lite", 32000, 16),
        ("voyage-4", 32000, 10),
        ("voyage-4-large", 32000, 3),
    ], protocol="voyage-embed"),
    *_presets("Cohere", "https://api.cohere.com/v2", [
        ("embed-v5.0-fast", 128000, 16),
        ("embed-v5.0-pro", 128000, 16),
        ("embed-v4.0", 128000, 16),
    ], protocol="cohere-embed"),
    *_presets("OpenAI", "https://api.openai.com/v1", [
        ("text-embedding-3-small", 8192, 16),
        ("text-embedding-3-large", 8192, 16),
    ]),
    *_presets("Jina AI", "https://api.jina.ai/v1", [
        ("jina-embeddings-v5-text-nano", 8192, 16),
        ("jina-embeddings-v4", 32768, 16),
    ], protocol="jina-embed"),
]


def _indexed_vectors(rows, count):
    if (not isinstance(rows, list) or len(rows) != count
            or any(not isinstance(row, dict) or type(row.get("index")) is not int for row in rows)
            or sorted(row["index"] for row in rows) != list(range(count))):
        raise ModelError("向量响应数量或索引无效。")
    return [row.get("embedding") for row in sorted(rows, key=lambda row: row["index"])]


def embed_texts(service, http, texts, *, query, control) -> list[list[float]]:
    """Send one batch. CloudHTTP owns auth, cancellation and bounded retries.

    CloudEmbedding checks input budgets before calling us and validates the
    returned dense vectors against the tested dimension before indexing.
    """
    protocol = service["protocol"]
    payload = {"model": service["model"]}
    if protocol == "cohere-embed":
        path = "/embed"
        payload.update(texts=list(texts), input_type="search_query" if query else "search_document",
                       embedding_types=["float"], truncate="NONE")
    elif protocol == "voyage-embed":
        path = "/embeddings"
        payload.update(input=list(texts), input_type="query" if query else "document",
                       output_dtype="float", truncation=False)
    elif protocol == "jina-embed":
        path = "/embeddings"
        payload.update(input=list(texts), task="retrieval.query" if query else "retrieval.passage",
                       truncate=False)
    else:
        raise ModelError("不支持的向量接口。")

    url = service["base_url"].rstrip("/") + path
    result = http.json("POST", url, json=payload, control=control, replayable=True)
    if not isinstance(result, dict) or result.get("error"):
        raise ModelError("向量服务未返回有效结果。")
    if protocol == "cohere-embed":
        # Cohere v2 returns typed arrays in input order, without row indices.
        embeddings = result.get("embeddings")
        values = embeddings.get("float") if isinstance(embeddings, dict) else None
    else:
        values = _indexed_vectors(result.get("data"), len(texts))
    if (not isinstance(values, list) or len(values) != len(texts)
            or any(not isinstance(row, list) or not row for row in values)
            or any(type(x) not in (int, float) for row in values for x in row)):
        raise ModelError("向量响应须为与输入一一对应的数值数组。")
    return values
