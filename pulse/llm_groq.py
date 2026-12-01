"""Groq provider for the LLM wrapper (OpenAI-compatible chat completions over httpx).

- Structured output with `response_format: json_schema` (strict), built from the
  pydantic model; the result is still validated with pydantic.
- A token-per-minute throttle keeps requests under the account's rate limit, and
  429s are retried after the server's `retry-after`.
- `effort` maps to Groq's `reasoning_effort` for the gpt-oss models.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from collections import deque
from typing import Any

import httpx

from pulse.config import LLMConfig

log = logging.getLogger("pulse.llm")
MAX_WAIT_SECONDS = 120  # longer retry-after = daily quota: fail clearly instead of hanging

EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}


class GroqHTTPError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"Groq HTTP {status}: {message}")
        self.status = status


def strict_schema(schema: dict) -> dict:
    """pydantic JSON schema -> strict json_schema: refs inlined, every property required,
    no additional properties, no defaults/titles."""
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            node = {k: walk(v) for k, v in node.items() if k not in ("default", "title")}
            if node.get("type") == "object" or "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            return node
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


class Throttle:
    """Sliding 60-second window on estimated tokens (shared by all threads)."""

    def __init__(self, tokens_per_minute: int | None):
        self.limit = int(tokens_per_minute * 0.9) if tokens_per_minute else None
        self.window: deque[tuple[float, int]] = deque()
        self.lock = threading.Lock()

    def wait(self, tokens: int, sleep=time.sleep, now=time.monotonic) -> None:
        if not self.limit:
            return
        tokens = min(tokens, self.limit)
        while True:
            with self.lock:
                t = now()
                while self.window and t - self.window[0][0] >= 60:
                    self.window.popleft()
                used = sum(n for _, n in self.window)
                if used + tokens <= self.limit:
                    self.window.append((t, tokens))
                    return
                delay = 60 - (t - self.window[0][0]) + 0.1
            sleep(max(delay, 0.5))


def estimate_tokens(text: str) -> int:
    return len(text) // 4 + 1


class GroqClient:
    def __init__(self, cfg: LLMConfig, http: httpx.Client | None = None,
                 sleep=time.sleep):
        self.cfg = cfg
        key = os.getenv(cfg.api_key_env, "").strip()
        if not key and http is None:
            raise GroqHTTPError(401, f"{cfg.api_key_env} is not set in .env")
        self.http = http or httpx.Client(
            base_url=cfg.groq_base_url, timeout=cfg.request_timeout_seconds,
            headers={"Authorization": f"Bearer {key}"},
        )
        self.throttle = Throttle(cfg.tokens_per_minute)
        self.sleep = sleep

    def complete_json(self, *, model: str, system: str, messages: list[dict], schema: dict,
                      name: str, effort: str, max_tokens: int) -> tuple[str, dict, str]:
        """Returns (content, usage, finish_reason)."""
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, *messages],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": name[:64], "schema": strict_schema(schema), "strict": True}},
            "max_completion_tokens": max_tokens,
        }
        if model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = EFFORT.get(effort, "medium")
        # Input plus half the output allowance; a 429 + retry-after covers the rest.
        est = estimate_tokens(system + json.dumps(messages)) + max_tokens // 2
        for attempt in range(6):
            started = time.monotonic()
            self.throttle.wait(est, sleep=self.sleep)
            waited = time.monotonic() - started
            try:
                r = self.http.post("/chat/completions", json=body)
            except httpx.HTTPError as e:
                log.warning("groq %s: %s (attempt %d)", model, type(e).__name__, attempt + 1)
                if attempt == 5:
                    raise GroqHTTPError(0, f"{type(e).__name__}") from e
                self.sleep(2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                retry_after = _seconds(r.headers.get("retry-after"))
                message = _error_message(r)
                if retry_after is not None and retry_after > MAX_WAIT_SECONDS:
                    # A daily quota, not a per-minute one: waiting would stall for hours.
                    raise GroqHTTPError(r.status_code, (
                        f"Groq limit reached for {model}; it asks to wait "
                        f"{retry_after / 60:.0f} min. {message}").strip())
                delay = retry_after if retry_after is not None else min(2 ** attempt, 30)
                log.warning("groq %s: HTTP %d, retrying in %.0fs (attempt %d) %s",
                            model, r.status_code, delay, attempt + 1, message[:120])
                self.sleep(delay)
                continue
            if r.status_code == 400 and _error_code(r) == "json_validate_failed":
                # Length only (never content): a long, unterminated reply means it was cut
                # off; a short one means the model broke the schema.
                generated = _failed_generation(r)
                log.warning("groq %s: output didn't fit the schema (%d chars, %s)%s", model,
                            len(generated),
                            "looks cut off" if generated and not generated.rstrip().endswith("}")
                            else "complete but invalid",
                            ", retrying" if attempt < 3 else "")
                if attempt < 3:
                    continue
            if r.status_code != 200:
                raise GroqHTTPError(r.status_code, _error_message(r))
            j = r.json()
            usage = j.get("usage") or {}
            log.info("groq %s: ok, %s in / %s out tokens%s", model,
                     usage.get("prompt_tokens"), usage.get("completion_tokens"),
                     f" (throttled {waited:.0f}s)" if waited >= 1 else "")
            choice = j["choices"][0]
            return choice["message"].get("content") or "", usage, \
                choice.get("finish_reason") or ""
        raise GroqHTTPError(429, "rate limited after retries")


def _seconds(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _error_message(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", {}).get("message", ""))
    except ValueError:
        return r.text[:200]


def _error_code(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", {}).get("code", ""))
    except ValueError:
        return ""


def _failed_generation(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", {}).get("failed_generation") or "")
    except ValueError:
        return ""
