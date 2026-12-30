"""LLM 接入层：Provider 工厂。

混合策略（用户确认）：向量/RAG 本地，代检索/生成走云端可切换。
v0.3 只实现 OpenAI 兼容云端 Provider；"ollama" 预留 v0.4+。
"""
from __future__ import annotations

from ..config import llm_settings
from .base import LLMError, LLMProvider  # noqa: F401 — LLMError 供上层捕获


def get_provider(library) -> LLMProvider:
    """按 config [llm].provider 实例化 Provider。"""
    s = llm_settings(library)
    provider = s.get("provider", "openai")
    if provider == "openai":
        if not s.get("api_key"):
            raise LLMError(
                "未配置 API key：设置环境变量 SK_LLM_API_KEY，"
                "或在 <库>/config.toml 的 [llm].api_key 填写")
        from .openai_compat import OpenAICompatProvider
        return OpenAICompatProvider(
            base_url=s["base_url"], api_key=s["api_key"], model=s["model"],
            timeout=float(s.get("timeout", 60)))
    if provider == "ollama":
        raise LLMError('Ollama 本地 provider 预留 v0.4+，当前请用 provider = "openai"')
    raise LLMError("未知 LLM provider，请使用 openai。")
