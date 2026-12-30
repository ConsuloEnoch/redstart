"""测试用 MockLLM：按序弹出预录响应，记录每次调用供断言（对齐 src/ocr/mock.py 理念）。

响应耗尽抛 LLMError——让测试暴露"编排轮次超预期"的 bug
（如 ai-search 多调了一轮 LLM 却没有测试响应喂给它）。
"""
from __future__ import annotations

from .base import LLMError


class MockLLM:
    name = "mock-llm"

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def chat(self, messages: list[dict], *, json_mode: bool = False,
             timeout: float = 60.0) -> str:
        self.calls.append({"messages": [dict(m) for m in messages],
                           "json_mode": json_mode})
        if not self._responses:
            raise LLMError(f"MockLLM 响应已耗尽（已调用 {len(self.calls)} 次）")
        return self._responses.pop(0)
