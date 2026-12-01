"""Theming must survive a bad batch, stop cleanly on quota errors, and resume from cache."""

import json

import httpx
import pytest

from pulse.llm import LLM, LLMError, TokenBudgetExceeded
from pulse.llm_groq import GroqClient
from pulse.theme.classify import classify
from tests.test_llm_groq import Outer, cfg, reply
from tests.test_theme import CORPUS, FakeLLM, settings, taxonomy


class FlakyLLM(FakeLLM):
    """Fails any call whose batch contains one of `bad_ids` (like Groq's JSON failure)."""

    def __init__(self, bad_ids=(), fatal=False):
        super().__init__()
        self.bad_ids, self.fatal = set(bad_ids), fatal

    def structured(self, system, prompt, schema, **kw):
        import re

        ids = {int(x) for x in re.findall(r'<r id="(\d+)"', prompt)}
        if ids & self.bad_ids:
            if self.fatal:
                raise TokenBudgetExceeded("token cap reached")
            raise LLMError("Groq HTTP 400: Failed to generate JSON")
        return super().structured(system, prompt, schema, **kw)


def test_bad_batch_is_split_and_only_the_bad_review_is_lost():
    labeled, info = classify(CORPUS, taxonomy(), settings(classify_batch_size=10),
                             FlakyLLM(bad_ids={5}))
    by = {r.idx: r for r in labeled}
    assert by[5].unclassified and by[5].theme_id == "other"
    assert by[0].theme_id == "charges" and not by[0].unclassified   # rest of the batch is fine
    assert info.split_batches >= 1 and info.unclassified == 1


def test_fatal_error_stops_and_cancels_remaining_batches():
    llm = FlakyLLM(bad_ids={0}, fatal=True)
    with pytest.raises(TokenBudgetExceeded):
        classify(CORPUS, taxonomy(), settings(classify_batch_size=2, max_parallel=1), llm)
    assert len(llm.prompts) < 4          # later batches never ran


def test_labels_are_cached_and_reused_after_a_crash(tmp_path):
    cache = tmp_path / "labels_cache.jsonl"
    with pytest.raises(TokenBudgetExceeded):
        classify(CORPUS, taxonomy(), settings(classify_batch_size=3, max_parallel=1),
                 FlakyLLM(bad_ids={9}, fatal=True), cache_path=cache)
    saved = [json.loads(line)["label"]["id"] for line in cache.read_text().splitlines()]
    assert saved and 9 not in saved
    llm = FakeLLM()
    labeled, info = classify(CORPUS, taxonomy(), settings(classify_batch_size=3), llm,
                             cache_path=cache)
    assert info.cached == len(saved)
    asked = set(llm.asked)
    assert not asked & set(saved) and 9 in asked    # only the unfinished reviews were sent
    assert len(labeled) == len(CORPUS)


def test_cache_ignored_for_a_different_taxonomy(tmp_path):
    cache = tmp_path / "labels_cache.jsonl"
    classify(CORPUS, taxonomy(version=1), settings(), FakeLLM(), cache_path=cache)
    _, info = classify(CORPUS, taxonomy(version=2), settings(), FakeLLM(), cache_path=cache)
    assert info.cached == 0


def test_groq_json_validate_failed_is_retried():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(400, json={"error": {
                "message": "Failed to generate JSON", "code": "json_validate_failed"}})
        return reply('{"items": []}')

    llm = LLM(cfg())
    llm._groq = GroqClient(llm.cfg, http=httpx.Client(
        base_url="https://groq.invalid/openai/v1", transport=httpx.MockTransport(handler)),
        sleep=lambda s: None)
    assert llm.structured("s", "p", Outer).items == [] and len(calls) == 3
