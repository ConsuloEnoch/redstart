"""OpenAI 兼容 API Provider（DeepSeek / GLM / Kimi 共用 /v1/chat/completions）。

选裸 requests 而非 openai SDK：本项目只需一个 POST endpoint，
SDK 的流式/工具调用/批量能力全用不上，却拖 pydantic v2 + httpx，
与 paddle 生态的 pydantic 版本约束有冲突风险。~80 行覆盖全部需求。
"""
from __future__ import annotations

import time

from ..log import get_logger
from .base import LLMError

_log = get_logger()


def _network_reason(exc: Exception) -> str:
    """Exception strings may contain request URLs, credentials or server prose."""
    from requests import exceptions
    if isinstance(exc, exceptions.SSLError):
        return "TLS 安全连接失败"
    if isinstance(exc, exceptions.ProxyError):
        return "代理连接失败"
    if isinstance(exc, (TimeoutError, exceptions.Timeout)):
        return "请求超时"
    if isinstance(exc, (ConnectionError, exceptions.ConnectionError)):
        return "连接中断"
    return "无法完成请求"


class OpenAICompatProvider:
    def __init__(self, *, base_url: str, api_key: str, model: str,
                 timeout: float = 60.0, max_retries: int = 2,
                 retry_delay: float = 1.0, session=None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.name = model
        if session is None:
            import requests
            session = requests.Session()
        self._session = session

    def chat(self, messages: list[dict], *, json_mode: bool = False,
             timeout: float | None = None) -> str:
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        timeout = timeout or self.timeout
        body: dict = {"model": self.model, "messages": messages,
                      "temperature": 0.2}
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        t0 = time.time()
        resp = self._post(url, headers, body, timeout)
        # 只有参数类错误允许尝试省略 response_format。认证及限流不能走兼容重发。
        if json_mode and resp.status_code in (400, 422):
            _log.warning("LLM 端点返回 %d（可能不支持 response_format），去参重发",
                         resp.status_code)
            # 构造新 dict 而非原地 pop：body 引用可能已被日志/测试层持有
            body = {k: v for k, v in body.items() if k != "response_format"}
            resp = self._post(url, headers, body, timeout)
        if resp.status_code != 200:
            reason = {
                400: "参数不被接受", 401: "认证失败", 403: "访问被拒绝",
                404: "接口或模型不存在", 422: "参数不被接受", 429: "请求受限",
            }.get(resp.status_code, "服务异常" if resp.status_code >= 500 else "调用失败")
            raise LLMError(f"LLM {reason}（HTTP {resp.status_code}）")

        try:
            data = resp.json()
        except (ValueError, RecursionError):
            raise LLMError("LLM 响应非 JSON 或嵌套过深。") from None
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("LLM 响应结构异常，未取得文本。") from None
        if not isinstance(text, str) or not text.strip() or data.get("error") is not None:
            raise LLMError("LLM 响应结构异常，未取得有效文本。")
        _log.info("LLM 已收到文本响应，耗时 %.1fs", time.time() - t0)
        return text

    def _post(self, url, headers, body, timeout):
        """POST + 429/5xx/网络错误指数退避重试；2xx/4xx 直接返回。

        4xx 不在本层重试（非瞬时错误）：response_format 兼容处理在外层，
        其余 4xx（认证/参数错误）重试无意义。
        """
        delay = self.retry_delay
        retries = max(0, self.max_retries)
        for attempt in range(retries + 1):
            try:
                resp = self._session.post(url, headers=headers, json=body,
                                          timeout=timeout)
            except Exception as exc:  # 网络错误 / 超时
                reason = _network_reason(exc)
                if attempt == retries:
                    raise LLMError(f"LLM 网络请求失败（{reason}，已重试 {retries} 次）") from None
            else:
                status = getattr(resp, "status_code", None)
                if type(status) is not int or not 100 <= status <= 599:
                    raise LLMError("LLM HTTP 状态码无效。")
                if attempt == retries or (status < 500 and status != 429):
                    return resp
                reason = f"HTTP {status}"
            _log.warning("LLM 请求失败（%s），%.1fs 后重试 %d/%d",
                         reason, delay, attempt + 1, retries)
            time.sleep(delay)
            delay *= 2
