"""Synchronous OCR endpoints. Each request contains exactly one rendered page."""
from __future__ import annotations

import base64

from .contracts import ModelError


OCR_ENDPOINTS = {
    "glm-ocr": {
        "provider": "智谱开放平台",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ("glm-ocr",),
    },
    "deepseek-ocr": {
        "provider": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        # These are purpose values. The endpoint rejects a model field.
        "models": ("text_recognition", "rich_layout_recognition"),
    },
    "mistral-ocr": {
        "provider": "Mistral AI",
        "base_url": "https://api.mistral.ai/v1",
        "models": ("mistral-ocr-latest", "mistral-ocr-4-1", "mistral-ocr-2512"),
    },
    "textin-ocr": {
        "provider": "TextIn",
        "base_url": "https://api.textin.com/ai/service/v1",
        "models": ("xParse",),
    },
}


def _request(protocol: str, model: str, image: str) -> tuple[str, dict]:
    header, _, encoded = image.partition(",")
    if header not in ("data:image/png;base64", "data:image/jpeg;base64") or not encoded:
        raise ModelError("单页 OCR 需要 PNG 或 JPEG 图片数据。")
    if protocol == "glm-ocr":
        # https://github.com/zai-org/GLM-OCR/blob/main/glmocr/maas_client.py
        return "/layout_parsing", {"json": {"model": model, "file": image}}
    if protocol == "mistral-ocr":
        # https://docs.mistral.ai/api/endpoint/ocr
        document = {"type": "image_url", "image_url": image}
        return "/ocr", {"json": {"model": model, "document": document}}
    if protocol not in {"deepseek-ocr", "textin-ocr"} or model not in OCR_ENDPOINTS[protocol]["models"]:
        raise ModelError("不支持的单页 OCR 协议或识别用途。")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ModelError("单页 OCR 图片编码无效。") from None
    if protocol == "textin-ocr":
        # https://docs.textin.com/xparse/parse-quickstart
        return "/pdf_to_markdown", {"data": raw, "headers": {"Content-Type": "application/octet-stream"}}
    # https://api-docs.deepseek.com/zh-cn/guides/ocr/
    extension = "png" if header == "data:image/png;base64" else "jpeg"
    return "/tools/ocr", {
        "data": {"purpose": model},
        "files": {"file": (f"page.{extension}", raw, f"image/{extension}")},
    }


def _page_text(protocol: str, model: str, data: dict) -> str:
    if protocol == "glm-ocr":
        info = data.get("data_info", {})
        if not isinstance(info, dict) or info.get("num_pages", 1) != 1:
            raise ModelError("智谱 OCR 返回的页数与单页请求不符。")
        text = data.get("md_results")
    elif protocol == "textin-ocr":
        result = data.get("result")
        if not isinstance(result, dict) or result.get("success_count", 1) != 1:
            raise ModelError("TextIn 未成功解析所选页面。")
        # Page details are optional. Never accept a failed page as complete.
        for pages in (result.get("pages"), data.get("metrics")):
            if pages is None or pages == []:
                continue
            if (not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict)
                    or pages[0].get("status", "success") != "success"):
                raise ModelError("TextIn 页面数量或处理状态异常。")
        text = result.get("markdown")
    else:
        pages = data.get("pages")
        if not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict):
            raise ModelError("单页 OCR 响应必须包含且只包含一页。")
        page = pages[0]
        if protocol == "deepseek-ocr":
            if (data.get("purpose", model) != model or data.get("page_count", 1) != 1
                    or page.get("index", 0) != 0):
                raise ModelError("DeepSeek OCR 返回的用途或页码与请求不符。")
            if page.get("finish_reason") != "stop":
                raise ModelError("DeepSeek OCR 转录未正常结束，可能被截断。")
            text = page.get("text")
        else:
            text = page.get("markdown")
    if not isinstance(text, str) or not text.strip():
        raise ModelError("单页 OCR 未返回有效正文。")
    return text


def recognize_page(service, http, image: str, *, control, source, before_send) -> str:
    """Send once. The shared transport owns authentication and cancellation."""
    protocol = service["protocol"]
    model = service["model"]
    path, body = _request(protocol, model, image)
    data = http.json("POST", service["base_url"].rstrip("/") + path,
                     creation=True, replayable=False, retry_limit=0, phase="vision",
                     control=control, source=source, before_send=before_send, **body)
    # In particular, DeepSeek may send HTTP 200 before recognition has finished.
    success_codes = (200,) if protocol == "textin-ocr" else (None, 0, "0", "")
    if data.get("error") is not None or data.get("code") not in success_codes:
        from .cloud_protocols import NativeAPIError
        error = NativeAPIError(data, service, summary="单页 OCR 服务返回错误。")
        if protocol == "textin-ocr":
            # https://docs.textin.com/api-reference/endpoint/parse
            if error.code in {"40101", "40102", "40103", "40003", "40007", "40008"}:
                error.definite = error.service_blocked = True
            elif error.code in {"40004", "40301", "40302", "40303", "40304", "40305", "40306"}:
                error.definite = True
            if error.code == "40306":
                from .concurrency import slots
                slots.feedback(service, congested=True)
        raise error
    return _page_text(protocol, model, data)
