"""LLM wrapper tests with a fake client (no network, no API key)."""

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from pulse.config import LLMConfig
from pulse.llm import LLM, LLMError, LLMRefusalError, TokenBudgetExceeded


class Out(BaseModel):
    label: str
    count: int


def _resp(text="", parsed=None, stop="end_turn", inp=10, out=5):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        parsed_output=parsed,
        stop_reason=stop,
        stop_details=SimpleNamespace(category="cyber") if stop == "refusal" else None,
        usage=SimpleNamespace(input_tokens=inp, output_tokens=out),
    )


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _next(self, kwargs):
        self.calls.append(kwargs)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def parse(self, **kwargs):
        return self._next(kwargs)

    def create(self, **kwargs):
        return self._next(kwargs)


def _llm(responses, **cfg):
    msgs = FakeMessages(responses)
    client = SimpleNamespace(messages=msgs, beta=SimpleNamespace(messages=msgs))
    return LLM(LLMConfig(**cfg), client=client), msgs


def test_structured_returns_parsed_output():
    llm, msgs = _llm([_resp(parsed=Out(label="kyc", count=3))])
    assert llm.structured("sys", "go", Out) == Out(label="kyc", count=3)
    call = msgs.calls[0]
    assert call["output_format"] is Out
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"] == {"effort": "medium"}
    assert "temperature" not in call  # rejected by current models
    assert call["fallbacks"] == "default"


def test_structured_falls_back_to_text_json():
    llm, _ = _llm([_resp(text='{"label": "upi", "count": 2}')])
    assert llm.structured("s", "p", Out).label == "upi"


def test_structured_retries_with_feedback_then_succeeds():
    llm, msgs = _llm([_resp(text='{"label": "x"}'), _resp(parsed=Out(label="x", count=1))])
    assert llm.structured("s", "p", Out).count == 1
    retry_msgs = msgs.calls[1]["messages"]
    assert retry_msgs[-1]["role"] == "user"
    assert "did not match the required schema" in retry_msgs[-1]["content"]


def test_structured_gives_up_after_retries():
    llm, msgs = _llm([_resp(text="not json")] * 3, max_retries=2)
    with pytest.raises(LLMError):
        llm.structured("s", "p", Out)
    assert len(msgs.calls) == 3


def test_refusal_raises():
    llm, _ = _llm([_resp(stop="refusal")])
    with pytest.raises(LLMRefusalError):
        llm.structured("s", "p", Out)


def test_max_tokens_stop_raises():
    llm, _ = _llm([_resp(stop="max_tokens")])
    with pytest.raises(LLMError):
        llm.text("s", "p")


def test_EC_ORC_08_token_budget_enforced():
    llm, _ = _llm([_resp(text="a", inp=900, out=200), _resp(text="b")], max_tokens_per_run=1000)
    llm.text("s", "p")
    assert llm.usage.total == 1100
    with pytest.raises(TokenBudgetExceeded):
        llm.text("s", "p")


def test_fallback_disabled_uses_plain_endpoint():
    plain = FakeMessages([_resp(text="hi")])
    beta = FakeMessages([])
    client = SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta))
    llm = LLM(LLMConfig(refusal_fallback=False), client=client)
    assert llm.text("s", "p") == "hi"
    assert "fallbacks" not in plain.calls[0] and "betas" not in plain.calls[0]
