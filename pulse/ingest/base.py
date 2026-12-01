"""Shared ingestion pieces: the review window, per-source stats, the record
builder that drops identifying fields, and retry helpers."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from pydantic import ValidationError
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from pulse.models import RawReview, Source

T = TypeVar("T")


class SourceError(RuntimeError):
    """A source could not be read."""


class SourceRequiresAuth(SourceError):
    """The source wants a login, cookie or CAPTCHA. We never work around that (EC-ING-15)."""


class RetryableError(SourceError):
    """A transient failure (network, 429, 5xx). `retry_after` is honored when set."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime  # "now" for this run

    @classmethod
    def last_weeks(cls, weeks: int, now: datetime | None = None) -> Window:
        now = (now or datetime.now(UTC)).astimezone(UTC)
        return cls(start=now - timedelta(weeks=weeks), end=now)

    def contains(self, when: datetime) -> bool:
        return when >= self.start


@dataclass
class SourceStats:
    source: str
    status: str = "ok"  # ok | skipped | failed | requires_auth
    detail: str | None = None
    fetched: int = 0
    kept: int = 0
    out_of_window: int = 0
    invalid_rating: int = 0
    invalid_record: int = 0
    future_dated_clamped: int = 0
    pages: int = 0
    truncated_at_max: bool = False
    oldest_kept: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def to_utc(value: datetime) -> datetime:
    """Naive datetimes are taken as UTC here; callers that receive *local* naive
    times (google-play-scraper) must convert before calling."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def build_review(
    stats: SourceStats,
    window: Window,
    *,
    source: Source,
    review_id: str,
    rating: Any,
    text: str | None,
    when: datetime,
    title: str | None = None,
    app_version: str | None = None,
) -> RawReview | None:
    """Create a RawReview from already-mapped fields, or return None (and count why).

    Only the fields named here are ever passed on, so user names, avatars,
    device info and developer replies never reach disk (EC-ING-12, -13, -17).
    """
    stats.fetched += 1
    try:
        rating_int = int(str(rating).strip())
    except (TypeError, ValueError):
        rating_int = 0
    if not 1 <= rating_int <= 5:
        stats.invalid_rating += 1  # EC-ING-10
        return None

    when = to_utc(when)
    if when > window.end:  # clock skew: clamp, keep (EC-ING-08)
        when = window.end
        stats.future_dated_clamped += 1
    if not window.contains(when):
        stats.out_of_window += 1
        return None

    try:
        review = RawReview(
            source=source,
            review_id=str(review_id),
            rating=rating_int,
            title=(title or "").strip() or None,
            text=(text or "").strip(),
            date=when,
            app_version=(str(app_version).strip() or None) if app_version else None,  # EC-ING-11
        )
    except ValidationError:
        stats.invalid_record += 1
        return None
    stats.kept += 1
    iso = review.date.isoformat()
    if stats.oldest_kept is None or iso < stats.oldest_kept:
        stats.oldest_kept = iso
    return review


def with_retries(
    fn: Callable[[], T],
    *,
    attempts: int,
    sleep: Callable[[float], None] = time.sleep,
    max_wait: float = 60.0,
) -> T:
    """Call fn, retrying RetryableError with exponential backoff + jitter.
    A server-provided Retry-After wins over the computed wait (EC-ING-14)."""
    backoff = wait_exponential_jitter(initial=1, max=max_wait)

    def _wait(state) -> float:
        exc = state.outcome.exception() if state.outcome else None
        if isinstance(exc, RetryableError) and exc.retry_after is not None:
            return min(exc.retry_after, max_wait)
        return backoff(state)

    retrying = Retrying(
        stop=stop_after_attempt(attempts),
        wait=_wait,
        retry=retry_if_exception(lambda e: isinstance(e, RetryableError)),
        sleep=sleep,
        reraise=True,
    )
    return retrying(fn)
