"""LLM 接口定义（可插拔，对齐 src/ocr/base.py 的 OCREngine Protocol 风格）。"""
from __future__ import annotations

from typing import Protocol


class LLMError(RuntimeError):
    """LLM 调用失败（网络/认证/响应结构异常）或配置缺失。"""


class LLMProvider(Protocol):
    name: str  # 模型标识，如 "deepseek-chat"

    def chat(self, messages: list[dict], *, json_mode: bool = False,
             timeout: float = 60.0) -> str:
        """单轮对话，返回助手消息文本。

        json_mode: 请求结构化 JSON 输出——实现方尽力而为（部分兼容端点
        不支持 response_format 时会去参重发），解析容错由调用方负责。
        """
        ...
