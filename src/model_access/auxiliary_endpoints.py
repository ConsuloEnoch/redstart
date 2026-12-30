"""Presets and single-request text probes for services outside ingestion/search."""
from __future__ import annotations

import re

from .contracts import ModelError


_PLATFORMS = {
    "siliconflow": ("硅基流动", "https://api.siliconflow.cn/v1"),
    "dashscope": ("阿里云百炼", "https://dashscope.aliyuncs.com/api/v1"),
    "ark": ("火山方舟", "https://ark.cn-beijing.volces.com/api/v3"),
    "cohere": ("Cohere", "https://api.cohere.com/v2"),
    "voyage": ("Voyage AI", "https://api.voyageai.com/v1"),
    "gemini": ("Google", "https://generativelanguage.googleapis.com/v1beta"),
}
_MULTIMODAL = {
    "siliconflow": ("Qwen/Qwen3-VL-Embedding-8B",),
    "dashscope": ("qwen3-vl-embedding",),
    "ark": ("doubao-embedding-vision-251215",),
    "cohere": ("embed-v5.0-pro", "embed-v5.0-fast", "embed-v4.0"),
    "voyage": ("voyage-multimodal-3.5",),
    "gemini": ("gemini-embedding-2",),
}
_RERANK = {
    "siliconflow": (
        "Qwen/Qwen3-Reranker-0.6B", "Qwen/Qwen3-Reranker-4B", "Qwen/Qwen3-Reranker-8B",
        "BAAI/bge-reranker-v2-m3", "Pro/BAAI/bge-reranker-v2-m3",
    ),
    "dashscope": ("qwen3-rerank",),
    "voyage": ("rerank-2.5", "rerank-2.5-lite"),
    "cohere": ("rerank-v4.0-fast", "rerank-v4.0-pro"),
}
AUXILIARY_ENDPOINTS: list[dict] = [
    {"type": role, "protocol": f"{platform}-{suffix}", "provider": _PLATFORMS[platform][0],
     "base_url": _PLATFORMS[platform][1], "model": model}
    for role, suffix, catalogue in (
        ("multimodal_embedding", "multimodal", _MULTIMODAL), ("rerank", "rerank", _RERANK)
    )
    for platform, models in catalogue.items()
    for model in models
]
_PROTOCOL_TYPES = {row["protocol"]: row["type"] for row in AUXILIARY_ENDPOINTS}
_TEXT = "水渠合成史料测试文本。"


def _probe_request(protocol: str, model: str) -> tuple[str, dict]:
    if _PROTOCOL_TYPES[protocol] == "rerank":
        inputs = {"query": "史料", "documents": [_TEXT]}
        if protocol == "dashscope-rerank":
            return "/services/rerank/text-rerank/text-rerank", {
                "model": model, "input": inputs, "parameters": {"top_n": 1},
            }
        limit = "top_k" if protocol == "voyage-rerank" else "top_n"
        return "/rerank", {"model": model, **inputs, limit: 1}

    text = {"type": "text", "text": _TEXT}
    if protocol == "siliconflow-multimodal":
        return "/embeddings", {"model": model, "input": {"text": _TEXT}}
    if protocol == "dashscope-multimodal":
        return "/services/embeddings/multimodal-embedding/multimodal-embedding", {
            "model": model, "input": {"contents": [{"text": _TEXT}]},
        }
    if protocol == "ark-multimodal":
        return "/embeddings/multimodal", {"model": model, "input": [text], "encoding_format": "float"}
    if protocol == "cohere-multimodal":
        return "/embed", {"model": model, "inputs": [{"content": [text]}],
                          "input_type": "search_document", "embedding_types": ["float"]}
    if protocol == "voyage-multimodal":
        return "/multimodalembeddings", {"model": model, "inputs": [{"content": [text]}]}
    # Gemini uses the model ID as one path segment. Do not permit URL syntax.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model):
        raise ModelError("请填写 Gemini 模型 ID，不含路径。")
    return f"/models/{model}:embedContent", {
        "model": f"models/{model}", "content": {"parts": [{"text": _TEXT}]},
    }


def _only(rows):
    if not isinstance(rows, list) or len(rows) != 1:
        raise ModelError("连接测试响应应包含一条结果。")
    return rows[0]


def _indexed_row(rows, *, optional_index=False):
    row = _only(rows)
    if not isinstance(row, dict):
        raise ModelError("连接测试响应结果格式无效。")
    index = row.get("index", 0 if optional_index else None)
    if type(index) is not int or index != 0:
        raise ModelError("连接测试响应索引无效。")
    return row


def _number(value):
    # Exclude booleans, non-finite values and numbers that overflow float32.
    return type(value) in (int, float) and -3.4028235e38 <= value <= 3.4028235e38


def _probe_result(protocol: str, response: dict) -> dict:
    if (response.get("error") is not None or response.get("code") not in (None, "", 0, "0")
            or response.get("status_code", 200) not in (200, "200")):
        raise ModelError("模型服务拒绝了测试请求，请检查凭据、型号和额度。")
    if protocol in ("dashscope-multimodal", "dashscope-rerank"):
        response = response.get("output")
        if not isinstance(response, dict):
            raise ModelError("百炼响应缺少有效的 output 对象。")
    if _PROTOCOL_TYPES[protocol] == "rerank":
        row = _indexed_row(response.get("data" if protocol == "voyage-rerank" else "results"))
        if not _number(row.get("relevance_score")):
            raise ModelError("重排响应缺少有效的相关性分数。")
        return {"results": 1}

    if protocol == "cohere-multimodal":
        embeddings = response.get("embeddings")
        vector = _only(embeddings.get("float") if isinstance(embeddings, dict) else None)
    elif protocol == "gemini-multimodal":
        embedding = response.get("embedding")
        vector = embedding.get("values") if isinstance(embedding, dict) else None
    elif protocol == "ark-multimodal":
        data = response.get("data")
        vector = data.get("embedding") if isinstance(data, dict) else None
    else:
        key = "embeddings" if protocol == "dashscope-multimodal" else "data"
        row = _indexed_row(response.get(key), optional_index=protocol == "voyage-multimodal")
        vector = row.get("embedding")
    if not isinstance(vector, list) or not 1 <= len(vector) <= 8192 or not all(map(_number, vector)):
        raise ModelError("多模态向量响应的维度或数值无效。")
    from ..processing import validate_vectors
    validate_vectors([vector], 1, len(vector))
    return {"actual_dim": len(vector)}


def test_auxiliary(service, http, *, control):
    """Probe only the text path. Never accept caller-provided content or return raw output."""
    from .cloud_protocols import _check

    _check(control)
    protocol = service["protocol"]
    if protocol not in _PROTOCOL_TYPES or _PROTOCOL_TYPES[protocol] != service["type"]:
        raise ModelError("模型平台与测试类型不匹配。")
    path, payload = _probe_request(protocol, service["model"])
    response = http.json("POST", service["base_url"].rstrip("/") + path, json=payload,
                         control=control, replayable=False, max_bytes=1024 * 1024)
    _check(control)
    return _probe_result(protocol, response)
