"""Groq provider tests with a mocked HTTP transport (no network, no quota used)."""

import json
from typing import Literal

import httpx
import pytest
from pydantic import BaseModel

from pulse.config import Env, LLMConfig, Settings, load_settings
from pulse.llm import LLM, LLMError
from pulse.llm_groq import GroqClient, Throttle, strict_schema


class Inner(BaseModel):
    id: int
    sentiment: Literal["pos", "neg"]
    note: str | None = None


class Outer(BaseModel):
    items: list[Inner]


def cfg(**kw):
    base = dict(provider="groq", model="openai/gpt-oss-120b", effort="low", max_tokens=500)
    base.update(kw)
    return LLMConfig(**base)


def reply(content, status=200, finish="stop", headers=None):
    body = {"choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
    return httpx.Response(status, json=body, headers=headers or {})


def mock_llm(handler, **kw):
    llm = LLM(cfg(**kw))
    http = httpx.Client(base_url="https://groq.invalid/openai/v1",
                        transport=httpx.MockTransport(handler))
    llm._groq = GroqClient(llm.cfg, http=http, sleep=lambda s: None)
    return llm


def test_strict_schema_inlines_refs_and_requires_everything():
    s = strict_schema(Outer.model_json_schema())
    item = s["properties"]["items"]["items"]
    assert "$defs" not in s and "$ref" not in json.dumps(s)
    assert item["required"] == ["id", "sentiment", "note"]
    assert item["additionalProperties"] is False and s["additionalProperties"] is False
    assert "default" not in json.dumps(s)


def test_structured_request_shape_and_result():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return reply('{"items": [{"id": 1, "sentiment": "neg", "note": null}]}')

    llm = mock_llm(handler)
    out = llm.structured("sys", "label this", Outer, model="openai/gpt-oss-20b")
    assert out.items[0].sentiment == "neg"
    assert seen["model"] == "openai/gpt-oss-20b"
    assert seen["response_format"]["type"] == "json_schema"
    assert seen["response_format"]["json_schema"]["strict"] is True
    assert seen["reasoning_effort"] == "low"
    assert seen["messages"][0] == {"role": "system", "content": "sys"}
    assert llm.usage.calls == 1 and llm.usage.input_tokens == 100


def test_429_is_retried_after_retry_after():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": {"message": "slow down"}},
                                  headers={"retry-after": "2"})
        return reply('{"items": []}')

    assert mock_llm(handler).structured("s", "p", Outer).items == []
    assert len(calls) == 2


def test_invalid_json_is_reasked_with_feedback():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return reply('{"items": [{"id": "x"}]}' if len(bodies) == 1 else '{"items": []}')

    mock_llm(handler).structured("s", "p", Outer)
    assert "did not match the required schema" in bodies[1]["messages"][-1]["content"]


def test_http_error_becomes_llm_error():
    llm = mock_llm(lambda r: httpx.Response(400, json={"error": {"message": "bad schema"}}))
    with pytest.raises(LLMError, match="bad schema"):
        llm.structured("s", "p", Outer)


def test_missing_key_is_clear(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "")
    with pytest.raises(LLMError, match="GROQ_API_KEY is not set"):
        LLM(cfg()).structured("s", "p", Outer)


def test_throttle_waits_when_window_is_full():
    clock = [0.0]
    slept = []
    t = Throttle(1000)  # 900 usable per minute

    def sleep(s):
        slept.append(s)
        clock[0] += s

    t.wait(600, sleep=sleep, now=lambda: clock[0])
    t.wait(600, sleep=sleep, now=lambda: clock[0])
    assert slept and clock[0] >= 60


def test_allowed_recipients_from_env(write_settings):
    s = load_settings(write_settings({}), env=Env(allowed_recipients=["Me@Example.com"]))
    assert s.delivery.allowed_recipients == ["Me@Example.com"]
    assert Settings().delivery.allowed_recipients == []


def test_daily_limit_fails_fast_instead_of_hanging():
    slept = []
    llm = LLM(cfg())
    http = httpx.Client(base_url="https://groq.invalid/openai/v1", transport=httpx.MockTransport(
        lambda r: httpx.Response(429, json={"error": {"message": "tokens per day exceeded"}},
                                 headers={"retry-after": "5400"})))
    llm._groq = GroqClient(llm.cfg, http=http, sleep=slept.append)
    with pytest.raises(LLMError, match="wait 90 min"):
        llm.structured("s", "p", Outer)
    assert slept == []
