"""Public connection templates. Never store account data or a library selection here."""
from .auxiliary_endpoints import AUXILIARY_ENDPOINTS
from .baidu_cloud_ocr import BAIDU_MODELS
from .embedding_endpoints import EMBEDDING_ENDPOINTS, SPECIAL_EMBEDDING_PROTOCOLS
from .llama_parse import LLAMA_TIERS
from .ocr_endpoints import OCR_ENDPOINTS

ASYNC_PAGE_OCR = {
    "baidu-cloud-ocr": {
        "provider": "百度智能云",
        "base_url": "https://aip.baidubce.com/rest/2.0/brain/online/v2",
        "models": BAIDU_MODELS,
        "hint": "需要百度智能云 AI 开放能力的 API Key。星河社区密钥请选 PaddleOCR 官方。",
    },
    "llamaparse": {
        "provider": "LlamaCloud",
        "base_url": "https://api.cloud.llamaindex.ai/api/v2",
        "models": LLAMA_TIERS,
        "hint": "模型名称对应 LlamaParse 解析档位，不同档位分别计费。",
    },
}


def _compatible(kind, provider, base_url, models, hint=""):
    for model in models:
        yield dict(type=kind, protocol="openai-compatible", provider=provider,
                   base_url=base_url, model=model, hint=hint)


def connection_templates():
    for protocol, spec in (OCR_ENDPOINTS | ASYNC_PAGE_OCR).items():
        for model in spec["models"]:
            yield dict(type="ocr", protocol=protocol, provider=spec["provider"],
                       base_url=spec["base_url"], model=model, hint=spec.get("hint", ""))
    yield from _compatible("ocr", "硅基流动", "https://api.siliconflow.cn/v1",
                           ("PaddlePaddle/PaddleOCR-VL-1.5", "deepseek-ai/DeepSeek-OCR"))
    yield from _compatible("ocr", "阿里云百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1",
                           ("qwen-vl-ocr",))
    yield from _compatible("ocr", "Novita AI", "https://api.novita.ai/openai/v1",
                           ("paddlepaddle/paddleocr-vl",))
    yield from _compatible("ocr", "DeepInfra", "https://api.deepinfra.com/v1/openai",
                           ("PaddleOCR-VL",), "请按服务商控制台填写实际部署的 PaddleOCR-VL 模型 ID。")
    yield from _compatible("ocr", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
                           ("gemini-flash-latest", "gemini-2.5-flash"),
                           "逐页发送图片。旧型号可能已停用，请核对账户可用的 Flash 型号。")
    for row in EMBEDDING_ENDPOINTS:
        yield {**row, "type": "embedding"}
    yield from AUXILIARY_ENDPOINTS
    # Open weights have no public endpoint of their own. A user-supplied
    # compatible service is required, never implicitly connect to localhost.
    yield from _compatible("embedding", "自建兼容服务", "", (
        "Qwen/Qwen3-Embedding-0.6B", "Qwen/Qwen3-Embedding-4B", "Qwen/Qwen3-Embedding-8B",
        "BAAI/bge-m3", "microsoft/harrier-oss-v1-270m", "microsoft/harrier-oss-v1-0.6b",
        "microsoft/harrier-oss-v1-27b", "google/embeddinggemma-2", "MongoDB/voyage-4-nano",
    ), "请填写已部署的 OpenAI 兼容服务地址，并核对实际模型 ID。程序不会下载权重或启动模型。")


EXTRA_PROTOCOL_TYPES = {
    **{protocol: "ocr" for protocol in OCR_ENDPOINTS | ASYNC_PAGE_OCR},
    **{protocol: "embedding" for protocol in SPECIAL_EMBEDDING_PROTOCOLS},
    **{row["protocol"]: row["type"] for row in AUXILIARY_ENDPOINTS},
}


def embedding_limits(service):
    for row in EMBEDDING_ENDPOINTS:
        if (row["protocol"] == service.get("protocol") and row["model"] == service.get("model")
                and (row["protocol"] != "openai-compatible"
                     or row["base_url"].rstrip("/") == service.get("base_url", "").rstrip("/"))):
            return row["max_input_tokens"], min(64, row["max_batch"])
    return 512, 16
