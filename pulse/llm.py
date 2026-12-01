"""Thin LLM wrapper: Anthropic SDK (default) or Groq (`llm.provider: groq`).

- `structured()` returns a validated pydantic object using structured outputs
  (`messages.parse(output_format=Model)`), re-asking with the validation error
  when the output doesn't fit the schema.
- Token usage is tracked across the run so a per-run cap can be enforced (EC-ORC-08).
- Refusals are detected via `stop_reason`, and the server-side fallback is
  enabled by default (configurable via `llm.refusal_fallback`).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from pulse.config import LLMConfig

M = TypeVar("M", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"

# USD per million tokens (input, output), for the cost estimate in run logs.
PRICES = {
    # Groq paid-tier list prices; the free tier costs $0.
    "openai/gpt-oss-120b": (0.15, 0.60),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}


class LLMError(RuntimeError):
    """The model could not produce a usable answer."""


class LLMRefusalError(LLMError):
    pass


class TokenBudgetExceeded(LLMError):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    calls: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def cost_usd(self, model: str) -> float | None:
        price = PRICES.get(model)
        if price is None:
            return None
        # Cache reads are billed at a tenth of the input price.
        billed_in = self.input_tokens + self.cache_read_tokens * 0.1
        return round((billed_in * price[0] + self.output_tokens * price[1]) / 1_000_000, 4)

    def to_dict(self, model: str) -> dict:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "output_tokens": self.output_tokens,
            "est_cost_usd": self.cost_usd(model),
        }


class LLM:
    def __init__(self, cfg: LLMConfig, client: Any | None = None):
        self.cfg = cfg
        self._client = client
        self.usage = Usage()
        self._lock = threading.Lock()  # calls may run in parallel threads
        self._groq: Any = None

    @property
    def groq(self) -> Any:
        if self._groq is None:
            from pulse.llm_groq import GroqClient

            self._groq = GroqClient(self.cfg)
        return self._groq

    @property
    def client(self) -> Any:
        if self._client is None:
            import anthropic  # imported lazily so tests and offline stages don't need it

            self._client = anthropic.Anthropic()
        return self._client

    # ---------------------------------------------------------------- helpers
    def _check_budget(self) -> None:
        with self._lock:
            total = self.usage.total
        if total >= self.cfg.max_tokens_per_run:
            raise TokenBudgetExceeded(
                f"token cap reached: {total} >= {self.cfg.max_tokens_per_run}"
            )

    def _record(self, response: Any) -> None:
        u = getattr(response, "usage", None)
        with self._lock:
            self.usage.calls += 1
            if u is not None:
                self.usage.input_tokens += getattr(u, "input_tokens", 0) or 0
                self.usage.output_tokens += getattr(u, "output_tokens", 0) or 0
                cache_read = getattr(u, "cache_read_input_tokens", 0)
                self.usage.cache_read_tokens += cache_read if isinstance(cache_read, int) else 0

    def _request_kwargs(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int | None,
        effort: str | None = None,
        cache_system: bool = False,
        model: str | None = None,
    ) -> dict:
        system_param: Any = system
        if cache_system:
            # A fixed system prompt reused across many calls (e.g. classification batches).
            system_param = [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ]
        kwargs: dict[str, Any] = {
            "model": model or self.cfg.model,
            "max_tokens": max_tokens or self.cfg.max_tokens,
            "system": system_param,
            "messages": messages,
            "output_config": {"effort": effort or self.cfg.effort},
        }
        if self.cfg.refusal_fallback:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    def _messages_api(self) -> Any:
        # The fallback parameter lives on the beta endpoint.
        return self.client.beta.messages if self.cfg.refusal_fallback else self.client.messages

    @staticmethod
    def _check_stop(response: Any) -> None:
        reason = getattr(response, "stop_reason", None)
        if reason == "refusal":
            details = getattr(response, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise LLMRefusalError(f"model declined the request (category={category})")
        if reason == "max_tokens":
            raise LLMError("output hit max_tokens before finishing")

    # ------------------------------------------------------------------- API
    def text(self, system: str, prompt: str, max_tokens: int | None = None) -> str:
        """Plain-text completion."""
        self._check_budget()
        messages = [{"role": "user", "content": prompt}]
        response = self._messages_api().create(**self._request_kwargs(system, messages, max_tokens))
        self._record(response)
        self._check_stop(response)
        return "".join(b.text for b in response.content if getattr(b, "type", None) == "text")

    def structured(
        self,
        system: str,
        prompt: str,
        schema: type[M],
        max_tokens: int | None = None,
        effort: str | None = None,
        cache_system: bool = False,
        model: str | None = None,
    ) -> M:
        """Return a `schema` instance. On invalid output, re-ask up to `max_retries` times
        with the validation error included."""
        if self.cfg.provider == "groq":
            return self._structured_groq(system, prompt, schema, max_tokens, effort, model)
        messages: list[dict] = [{"role": "user", "content": prompt}]
        last_error = "no attempt made"
        for _ in range(self.cfg.max_retries + 1):
            self._check_budget()
            kwargs = self._request_kwargs(system, messages, max_tokens, effort, cache_system,
                                          model)
            try:
                response = self._messages_api().parse(output_format=schema, **kwargs)
            except ValidationError as e:  # SDK validated the JSON against the model and failed
                last_error = str(e)
                messages = _with_feedback(messages, None, last_error)
                continue
            self._record(response)
            self._check_stop(response)
            parsed = getattr(response, "parsed_output", None)
            if isinstance(parsed, schema):
                return parsed
            raw = "".join(
                b.text for b in response.content if getattr(b, "type", None) == "text"
            )
            try:
                return schema.model_validate_json(raw)
            except ValidationError as e:
                last_error = str(e)
                messages = _with_feedback(messages, raw, last_error)
        raise LLMError(f"output failed schema validation after retries: {last_error}")

    def _structured_groq(self, system: str, prompt: str, schema: type[M],
                         max_tokens: int | None, effort: str | None,
                         model: str | None) -> M:
        from pulse.llm_groq import GroqHTTPError

        messages: list[dict] = [{"role": "user", "content": prompt}]
        last_error = "no attempt made"
        for _ in range(self.cfg.max_retries + 1):
            self._check_budget()
            try:
                raw, usage, finish = self.groq.complete_json(
                    model=model or self.cfg.model, system=system, messages=messages,
                    schema=schema.model_json_schema(), name=schema.__name__,
                    effort=effort or self.cfg.effort,
                    max_tokens=max_tokens or self.cfg.max_tokens)
            except GroqHTTPError as e:
                raise LLMError(str(e)) from e
            with self._lock:
                self.usage.calls += 1
                self.usage.input_tokens += usage.get("prompt_tokens", 0) or 0
                self.usage.output_tokens += usage.get("completion_tokens", 0) or 0
            if finish == "length":
                last_error = "output hit max tokens before finishing"
                continue
            try:
                return schema.model_validate_json(raw)
            except ValidationError as e:
                last_error = str(e)
                messages = _with_feedback(messages, raw, last_error)
        raise LLMError(f"output failed schema validation after retries: {last_error}")


def _with_feedback(messages: list[dict], previous: str | None, error: str) -> list[dict]:
    """Append the failed answer (if any) and a correction request."""
    out = list(messages)
    if previous:
        out.append({"role": "assistant", "content": previous})
    out.append(
        {
            "role": "user",
            "content": (
                "Your previous answer did not match the required schema. "
                f"Validation errors:\n{error}\n\nReturn a corrected answer that matches the schema."
            ),
        }
    )
    return out
