"""Typed configuration: config/settings.yaml + environment variables."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, model_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS_PATH = PROJECT_ROOT / "config" / "settings.yaml"
DEFAULT_MCP_PATH = PROJECT_ROOT / "config" / "mcp.yaml"


class _Strict(BaseModel):
    # Unknown keys are errors, so typos in settings.yaml fail loudly.
    model_config = ConfigDict(extra="forbid")


class AppConfig(_Strict):
    play_package: str = "com.nextbillion.groww"
    appstore_app_id: str | None = None
    country: str = "in"
    lang: str = "en"


class IngestConfig(_Strict):
    page_size: int = Field(200, ge=10, le=200)        # Play Store reviews per request
    page_delay_seconds: float = Field(1.0, ge=0)      # politeness delay between pages
    max_attempts: int = Field(4, ge=1, le=10)         # per page, with exponential backoff
    appstore_max_pages: int = Field(10, ge=1, le=10)  # public RSS serves at most 10 pages
    request_timeout_seconds: float = Field(30, gt=0)


class CleanConfig(_Strict):
    min_words: int = Field(5, ge=1)              # keep reviews with 5 or more words
    languages: list[str] = Field(default_factory=lambda: ["en"])  # everything else is dropped
    min_language_confidence: float = Field(0.5, ge=0, le=1)
    remove_emojis: bool = True
    dedupe_near_duplicates: bool = True
    bombing_warn_share: float = Field(0.05, gt=0, le=1)  # warn if duplicates exceed this share


class ThemingConfig(_Strict):
    max_themes: int = Field(5, ge=1, le=5)
    review_max_chars: int | None = None   # trim review text in prompts (small-context models)
    prelabel_generic_praise: bool = True  # "nice app"-style reviews labelled by rule, no LLM
    # Discovery sends every non-generic review; above this many it samples instead.
    discovery_max_reviews: int = Field(1500, ge=50)
    sample_size: int = Field(600, ge=50)
    generic_praise_max_words: int = Field(10, ge=1)
    boost_keywords: list[str] = Field(
        default_factory=lambda: [
            "fraud", "hacked", "unauthorized", "scam", "money deducted", "not credited",
        ]
    )
    classify_batch_size: int = Field(100, ge=5, le=300)
    max_parallel: int = Field(4, ge=1, le=16)
    discover_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    classify_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    rediscover_other_share: float = Field(0.15, gt=0, le=1)
    rediscover_after_weeks: int = Field(4, ge=1)
    trend_min_count: int = Field(10, ge=1)
    agreement_sample: float = Field(0.10, ge=0, le=1)
    agreement_min: float = Field(0.85, ge=0, le=1)
    spotcheck_per_theme: int = Field(6, ge=1)


class PulseConfig(_Strict):
    top_themes: int = Field(3, ge=1, le=5)
    quotes: int = Field(3, ge=1)
    actions: int = Field(3, ge=1)
    max_words: int = Field(250, ge=50, le=250)
    max_quote_words: int = Field(40, ge=5)
    max_total_quote_words: int = Field(90, ge=5)
    low_volume_threshold: int = Field(50, ge=0)
    deliver_empty: bool = False
    compose_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    summary_max_words: int = Field(14, ge=4)    # one line per top theme
    action_max_words: int = Field(22, ge=6)     # title + detail per action
    evidence_per_theme: int = Field(8, ge=1)    # sample reviews shown to the model per theme
    compose_attempts: int = Field(2, ge=1, le=3)  # first try + one re-compose with feedback

    @model_validator(mode="after")
    def _quote_budget_fits(self) -> PulseConfig:
        if self.max_total_quote_words >= self.max_words:
            raise ValueError("max_total_quote_words must leave room for prose within max_words")
        return self


class SelectionConfig(_Strict):
    min_theme_count: int = Field(3, ge=1)      # a theme needs this many reviews to rank
    min_quote_words: int = Field(8, ge=3)
    shortlist_size: int = Field(10, ge=1, le=30)
    max_sentences_per_excerpt: int = Field(3, ge=1)
    use_llm: bool = True                         # False: pick the top heuristic candidate
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"


class LLMConfig(_Strict):
    provider: Literal["anthropic", "groq"] = "anthropic"
    model: str = "claude-opus-5-5"
    classify_model: str | None = None   # optional cheaper model for high-volume labelling
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = Field(16000, ge=256)
    max_tokens_per_run: int = Field(400_000, ge=1000)
    max_retries: int = Field(2, ge=0, le=5)
    refusal_fallback: bool = True
    # Groq (OpenAI-compatible) settings; ignored for anthropic.
    api_key_env: str = "GROQ_API_KEY"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    tokens_per_minute: int | None = None   # throttle to the account's TPM limit
    request_timeout_seconds: float = Field(120, gt=0)


class DeliveryConfig(_Strict):
    # The MCP server can only APPEND to an existing Doc, so create one Doc once and put its
    # ID here (the part of the URL between /d/ and /edit), or set PULSE_DOC_ID in .env.
    doc_id: str | None = None
    subject_prefix: str = "Groww Review Pulse"
    allowed_recipients: list[str] = Field(default_factory=list)
    denied_tools: list[str] = Field(
        default_factory=lambda: [
            "gmail_send_email", "send_gmail_message", "send_draft", "send_email",
        ]
    )


class McpServerConfig(_Strict):
    transport: Literal["http", "stdio"] = "http"
    url: str | None = None
    url_env: str = "MCP_SERVER_URL"      # if set in .env, overrides `url`
    token_env: str = "MCP_AUTH_TOKEN"    # bearer token, read only from the environment
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(60, gt=0)

    @model_validator(mode="after")
    def _transport_fields(self) -> McpServerConfig:
        if self.transport == "http" and not self.url:
            raise ValueError(f"set {self.url_env} in .env (or server.url in config/mcp.yaml) "
                             "for transport: http")
        if self.transport == "stdio" and not self.command:
            raise ValueError("server.command is required for transport: stdio")
        return self


class McpConfig(_Strict):
    server: McpServerConfig
    tools: dict[str, str]  # logical operation -> server tool name

    @model_validator(mode="after")
    def _required_ops(self) -> McpConfig:
        missing = [op for op in ("docs.append", "gmail.create_draft") if not self.tools.get(op)]
        if missing:
            raise ValueError(f"config/mcp.yaml tools is missing: {missing}")
        return self


class RunConfig(_Strict):
    stale_lock_hours: float = Field(2, gt=0)


class Settings(_Strict):
    app: AppConfig = Field(default_factory=AppConfig)
    window_weeks: int = Field(10, ge=8, le=12)
    max_reviews: int = Field(5000, ge=1)
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    clean: CleanConfig = Field(default_factory=CleanConfig)
    theming: ThemingConfig = Field(default_factory=ThemingConfig)
    selection: SelectionConfig = Field(default_factory=SelectionConfig)
    pulse: PulseConfig = Field(default_factory=PulseConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    run: RunConfig = Field(default_factory=RunConfig)


class Env(BaseModel):
    """Values that come only from the environment (never from settings.yaml)."""

    anthropic_api_key: str | None = None
    pulse_email_to: str | None = None
    appstore_app_id: str | None = None
    doc_id: str | None = None
    allowed_recipients: list[str] = []
    data_dir: Path = PROJECT_ROOT / "data"


def load_env() -> Env:
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    return Env(
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
        pulse_email_to=os.getenv("PULSE_EMAIL_TO") or None,
        appstore_app_id=os.getenv("APPSTORE_APP_ID") or None,
        doc_id=os.getenv("PULSE_DOC_ID") or None,
        allowed_recipients=[a.strip() for a in os.getenv("PULSE_ALLOWED_RECIPIENTS", "").split(",")
                            if a.strip()],
        data_dir=Path(os.getenv("PULSE_DATA_DIR") or PROJECT_ROOT / "data"),
    )


def load_settings(path: Path | str | None = None, env: Env | None = None) -> Settings:
    """Load and validate settings.yaml. Raises pydantic.ValidationError on bad values."""
    path = Path(path) if path else DEFAULT_SETTINGS_PATH
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = Settings.model_validate(raw)
    env = env or load_env()
    if env.appstore_app_id and not settings.app.appstore_app_id:
        settings.app.appstore_app_id = env.appstore_app_id
    if env.doc_id and not settings.delivery.doc_id:
        settings.delivery.doc_id = env.doc_id
    # Allowed draft recipients can live in .env so no address is committed to the repo.
    for addr in env.allowed_recipients:
        if addr.lower() not in {a.lower() for a in settings.delivery.allowed_recipients}:
            settings.delivery.allowed_recipients.append(addr)
    return settings


def load_mcp_config(path: Path | str | None = None) -> McpConfig:
    """config/mcp.yaml, with the server URL taken from .env when set (MCP_SERVER_URL)."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    path = Path(path) if path else DEFAULT_MCP_PATH
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    server = raw.setdefault("server", {})
    url_env = server.get("url_env") or McpServerConfig.model_fields["url_env"].default
    if os.getenv(url_env):
        server["url"] = os.environ[url_env].strip()
    return McpConfig.model_validate(raw)
