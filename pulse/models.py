"""Data models passed between pipeline stages (architecture §6).

Every model forbids unknown fields, so reviewer identifiers such as `userName`,
`userImage` or `author` cannot slip into a stage file (EC-ING-12, EC-ING-17).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Source = Literal["play", "appstore", "csv"]
Sentiment = Literal["neg", "neu", "pos"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _to_utc(value: datetime) -> datetime:
    # Naive datetimes are treated as UTC (EC-ING-07).
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class RawReview(_Strict):
    """One review as fetched. `review_id` is for dedupe only and never leaves the clean stage."""

    source: Source
    review_id: str
    rating: int = Field(ge=1, le=5)
    title: str | None = None
    text: str
    date: datetime
    app_version: str | None = None

    @field_validator("date")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return _to_utc(v)


class CleanReview(_Strict):
    """Normalized, filtered, PII-scrubbed review. `idx` is its stable position in the run."""

    idx: int = Field(ge=0)
    source: Source
    rating: int = Field(ge=1, le=5)
    title: str | None = None
    text_clean: str
    date: datetime
    app_version: str | None = None
    lang: str = "en"
    pii_redacted: bool = False

    @field_validator("date")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return _to_utc(v)


GENERAL_PRAISE = "general_praise"
OTHER = "other"
RESERVED_BUCKETS = (GENERAL_PRAISE, OTHER)


class LabeledReview(CleanReview):
    theme_id: str  # a taxonomy theme id, or "general_praise" / "other"
    sentiment: Sentiment
    secondary_theme_id: str | None = None
    risk_flag: bool = False
    unclassified: bool = False


class TaxonomyTheme(_Strict):
    id: str
    label: str
    description: str = ""
    includes: list[str] = Field(default_factory=list)
    excludes: list[str] = Field(default_factory=list)


class Taxonomy(_Strict):
    """The saved theme list, reused week to week so labels and trends stay comparable."""

    version: int = Field(1, ge=1)
    created_at: datetime
    source_run: str
    themes: list[TaxonomyTheme] = Field(min_length=1, max_length=5)

    @field_validator("themes")
    @classmethod
    def _valid_ids(cls, themes: list[TaxonomyTheme]) -> list[TaxonomyTheme]:
        ids = [t.id for t in themes]
        if len(ids) != len(set(ids)):
            raise ValueError("theme ids must be unique")
        if set(ids) & set(RESERVED_BUCKETS):
            raise ValueError(f"theme ids may not use reserved names {RESERVED_BUCKETS}")
        return themes

    @property
    def ids(self) -> list[str]:
        return [t.id for t in self.themes]


class Theme(_Strict):
    id: str
    label: str
    description: str = ""
    count: int = Field(0, ge=0)
    share: float = Field(0.0, ge=0, le=1)
    avg_rating: float | None = Field(None, ge=1, le=5)
    neg_share: float = Field(0.0, ge=0, le=1)
    also_mentioned: int = Field(0, ge=0)  # reviews where this was the secondary topic
    risk_count: int = Field(0, ge=0)
    trend: str | None = None  # e.g. "+18%", "-5%"; None when too few reviews


class ThemeSet(_Strict):
    window_start: datetime
    window_end: datetime
    total_reviews: int = Field(ge=0)
    themes: list[Theme] = Field(max_length=5)  # hard cap: at most 5 themes
    general_praise_count: int = Field(0, ge=0)
    general_praise_share: float = Field(0.0, ge=0, le=1)
    other_count: int = Field(0, ge=0)
    other_share: float = Field(0.0, ge=0, le=1)
    watchlist: int = Field(0, ge=0)  # reviews flagged for fraud / money-lost claims
    taxonomy_version: int | None = None
    agreement: float | None = None
    usage: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)

    @field_validator("themes")
    @classmethod
    def _unique_ids(cls, themes: list[Theme]) -> list[Theme]:
        ids = [t.id for t in themes]
        if len(ids) != len(set(ids)):
            raise ValueError("theme ids must be unique")
        return themes


class Quote(_Strict):
    """A verbatim snippet: always a slice of some review's `text_clean`."""

    text: str
    theme_id: str
    rating: int = Field(ge=1, le=5)
    week: str  # ISO week the review was posted, e.g. "2026-W47"


class Selection(_Strict):
    top_themes: list[Theme] = Field(min_length=1, max_length=3)
    quotes: list[Quote] = Field(max_length=3)
    watchlist: int = Field(0, ge=0)  # fraud / money-lost claims across all themes (EC-DOM-05)
    total_reviews: int = Field(0, ge=0)
    window_start: datetime | None = None
    window_end: datetime | None = None
    notes: list[str] = Field(default_factory=list)  # e.g. "quote taken from next-ranked theme"


class Pulse(_Strict):
    run_id: str
    markdown: str
    word_count: int = Field(ge=0)
    doc_url: str | None = None
    draft_id: str | None = None
