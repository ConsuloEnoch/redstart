"""LLM 层测试：MockLLM 契约 + OpenAICompatProvider 协议（假 session，零网络）+ 工厂。"""
from __future__ import annotations

import json

import pytest

from src.llm import get_provider
from src.llm.base import LLMError
from src.llm.mock import MockLLM
from src.llm.openai_compat import OpenAICompatProvider


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload  # None = 模拟非 JSON body（json() 抛 ValueError）
        self.text = text or (json.dumps(payload, ensure_ascii=False)
                             if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _ok_payload(content="hello"):
    return {"choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def _provider(session, **kw):
    return OpenAICompatProvider(
        base_url="https://api.example.com/v1", api_key="sk-test",
        model="test-chat", max_retries=2, retry_delay=0.01,
        session=session, **kw)


# ---------- MockLLM ----------

def test_mock_llm_sequence_and_exhaustion():
    m = MockLLM(["a", "b"])
    assert m.chat([{"role": "user", "content": "q"}]) == "a"
    assert m.chat([{"role": "user", "content": "q"}]) == "b"
    assert len(m.calls) == 2
    assert m.calls[0]["json_mode"] is False
    with pytest.raises(LLMError, match="耗尽"):
        m.chat([])


def test_mock_llm_records_calls():
    m = MockLLM(["x"])
    m.chat([{"role": "system", "content": "s"},
            {"role": "user", "content": "u"}], json_mode=True)
    assert m.calls[0]["messages"][0]["role"] == "system"
    assert m.calls[0]["json_mode"] is True


# ---------- OpenAICompatProvider 协议层 ----------

def test_provider_request_body_and_headers():
    calls = []

    class S:
        def post(self, url, headers=None, json=None, timeout=None):
            calls.append({"url": url, "headers": headers, "json": json})
            return FakeResponse(payload=_ok_payload())

    p = _provider(S())
    assert p.chat([{"role": "user", "content": "hi"}], json_mode=True) == "hello"
    body = calls[0]["json"]
    assert calls[0]["url"] == "https://api.example.com/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-test"
    assert body["model"] == "test-chat"
    assert body["temperature"] == 0.2
    assert body["response_format"] == {"type": "json_object"}


def test_provider_no_response_format_without_json_mode():
    calls = []

    class S:
        def post(self, url, headers=None, json=None, timeout=None):
            calls.append(json)
            return FakeResponse(payload=_ok_payload())

    _provider(S()).chat([{"role": "user", "content": "q"}])
    assert "response_format" not in calls[0]


def test_provider_4xx_drops_response_format_and_resends():
    calls = []

    class S:
        def post(self, url, headers=None, json=None, timeout=None):
            calls.append(json)
            if len(calls) == 1:
                return FakeResponse(status_code=400,
                                    text="response_format not supported")
            return FakeResponse(payload=_ok_payload("ok2"))

    p = _provider(S())
    assert p.chat([{"role": "user", "content": "q"}], json_mode=True) == "ok2"
    assert "response_format" in calls[0]
    assert "response_format" not in calls[1]


def test_provider_4xx_without_json_mode_fails_immediately():
    posts = []

    class S:
        def post(self, url, headers=None, json=None, timeout=None):
            posts.append(1)
            return FakeResponse(status_code=401, text="bad key")

    p = _provider(S())
    with pytest.raises(LLMError, match="401"):
        p.chat([{"role": "user", "content": "q"}])
    assert len(posts) == 1  # 4xx 非瞬时错误，不重试


def test_provider_retries_on_429_then_succeeds():
    responses = [FakeResponse(status_code=429, text="rate limited"),
                 FakeResponse(payload=_ok_payload("after-retry"))]

    class S:
        def post(self, *a, **k):
            return responses.pop(0)

    p = _provider(S())
    assert p.chat([{"role": "user", "content": "q"}]) == "after-retry"


def test_provider_gives_up_after_max_retries_5xx():
    n = {"posts": 0}

    class S:
        def post(self, *a, **k):
            n["posts"] += 1
            return FakeResponse(status_code=500, text="boom")

    p = _provider(S())
    with pytest.raises(LLMError, match="500"):
        p.chat([{"role": "user", "content": "q"}])
    assert n["posts"] == 3  # 首次 + 重试 2 次


def test_provider_network_error_raises_llmerror():
    class S:
        def post(self, *a, **k):
            raise ConnectionError("net down")

    p = _provider(S())
    with pytest.raises(LLMError, match="连接中断") as failure:
        p.chat([{"role": "user", "content": "q"}])
    assert "net down" not in str(failure.value)


def test_provider_bad_response_structure():
    class S:
        def post(self, *a, **k):
            return FakeResponse(payload={"no_choices": True})

    p = _provider(S())
    with pytest.raises(LLMError, match="响应结构异常"):
        p.chat([{"role": "user", "content": "q"}])


def test_provider_non_json_body():
    class S:
        def post(self, *a, **k):
            return FakeResponse(text="<html>gateway error</html>")

    p = _provider(S())
    with pytest.raises(LLMError, match="非 JSON"):
        p.chat([{"role": "user", "content": "q"}])


@pytest.mark.parametrize("case,reason", [
    (FakeResponse(401, text="SENSITIVE"), "HTTP 401"),
    (FakeResponse(500, text="SENSITIVE"), "HTTP 500"),
    (FakeResponse(text="SENSITIVE"), "非 JSON"),
    (FakeResponse(payload=["SENSITIVE"]), "响应结构异常"),
    (FakeResponse(payload={"error": "SENSITIVE"}), "响应结构异常"),
    (FakeResponse(payload=_ok_payload({"provider": "SENSITIVE"})), "响应结构异常"),
    (FakeResponse(payload={"choices": [], "usage": "SENSITIVE"}), "响应结构异常"),
    (ConnectionError("https://private.invalid/secret?token=SENSITIVE"), "连接中断"),
    (TimeoutError("SENSITIVE"), "请求超时"),
])
def test_safe_failure_text_and_logs(case, reason, caplog):
    import traceback

    class Session:
        def post(self, *args, **kwargs):
            if isinstance(case, Exception):
                raise case
            return case

    caplog.set_level("INFO", logger="sk")
    with pytest.raises(LLMError, match=reason) as failure:
        _provider(Session()).chat([{"role": "user", "content": "mock input"}])
    visible = "".join(traceback.format_exception(failure.value)) + caplog.text
    assert all(fragment not in visible for fragment in ("SENSITIVE", "sk-test", "private.invalid"))


def test_malformed_json_exception_and_invalid_usage_must_not_leak(caplog):
    class Session:
        def post(self, *args, **kwargs):
            return responses.pop(0)

    class Broken:
        status_code = 200

        def json(self):
            raise ValueError("private document")

    responses = [Broken(), FakeResponse(payload={
        **_ok_payload("valid"), "usage": {"prompt_tokens": "private document"}})]
    provider = _provider(Session())
    caplog.set_level("INFO", logger="sk")
    with pytest.raises(LLMError, match="非 JSON") as failure:
        provider.chat([])
    assert provider.chat([]) == "valid"
    assert "private document" not in str(failure.value) + caplog.text


def test_cli_json_error_contains_only_safe_http_summary(tmp_path, monkeypatch, capsys):
    import sys
    from src import cli

    class Session:
        calls = 0

        def post(self, *args, **kwargs):
            self.calls += 1
            return FakeResponse(401, text="Bearer sk-private-body")

    session = Session()
    monkeypatch.setattr(cli, "_provider_or_exit", lambda _: _provider(session))
    monkeypatch.setattr(sys, "argv", ["sk", "-v", "ai-search", str(tmp_path), "mock query",
                                      "--json", "--year", "1948", "--doc", "1"])
    with pytest.raises(SystemExit) as denied:
        cli.main()
    assert denied.value.code == 2 and session.calls == 0
    assert "--allow-remote" in json.loads(capsys.readouterr().out)["error"]
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--allow-remote"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1 and session.calls == 1
    result = capsys.readouterr()
    assert "401" in json.loads(result.out)["error"]
    assert "sk-private-body" not in result.out + result.err


# ---------- 工厂 ----------

def test_get_provider_requires_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("SK_LLM_API_KEY", raising=False)
    with pytest.raises(LLMError, match="API key"):
        get_provider(tmp_path)


def test_get_provider_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_LLM_API_KEY", "sk-x")
    (tmp_path / "config.toml").write_text(
        '[llm]\nprovider = "gpt4all"\n', encoding="utf-8")
    with pytest.raises(LLMError, match="未知"):
        get_provider(tmp_path)


def test_get_provider_builds_openai_compat(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_LLM_API_KEY", "sk-x")
    (tmp_path / "config.toml").write_text(
        '[llm]\nmodel = "glm-4-flash"\n'
        'base_url = "https://open.bigmodel.cn/api/paas/v4"\n', encoding="utf-8")
    p = get_provider(tmp_path)
    assert isinstance(p, OpenAICompatProvider)
    assert p.name == "glm-4-flash"
    assert p.base_url == "https://open.bigmodel.cn/api/paas/v4"
