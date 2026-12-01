"""Google Play reviews via the public, logged-out listing (google-play-scraper).

Only these fields are read from each review: reviewId, score, content, at,
reviewCreatedVersion / appVersion. userName, userImage and replyContent are
never touched (EC-ING-12, EC-ING-13).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pulse.config import Settings
from pulse.ingest.base import (
    RetryableError,
    SourceError,
    SourceStats,
    Window,
    build_review,
    with_retries,
)
from pulse.models import RawReview

# (continuation token or None) -> (page of review dicts, next token or None)
PageFetcher = Callable[[Any], tuple[list[dict], Any]]


def default_page_fetcher(settings: Settings) -> PageFetcher:
    from google_play_scraper import Sort, reviews

    def fetch(token: Any) -> tuple[list[dict], Any]:
        try:
            page, next_token = reviews(
                settings.app.play_package,
                lang=settings.app.lang,
                country=settings.app.country,
                sort=Sort.NEWEST,
                count=settings.ingest.page_size,
                continuation_token=token,
            )
        except Exception as e:  # network errors, HTTP errors from the library
            raise RetryableError(f"play fetch failed: {e}") from e
        if next_token is None or getattr(next_token, "token", None) is None:
            next_token = None
        return page, next_token

    return fetch


def _local_naive_to_aware(value: datetime) -> datetime:
    # google-play-scraper builds `at` with datetime.fromtimestamp(): naive *local* time.
    return value.astimezone() if value.tzinfo is None else value


def fetch_play(
    settings: Settings,
    window: Window,
    *,
    fetch_page: PageFetcher | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[RawReview], SourceStats]:
    stats = SourceStats(source="play")
    fetch_page = fetch_page or default_page_fetcher(settings)
    out: list[RawReview] = []
    token: Any = None

    while True:
        if stats.pages:
            sleep(settings.ingest.page_delay_seconds)
        page, token = with_retries(
            lambda t=token: fetch_page(t), attempts=settings.ingest.max_attempts, sleep=sleep
        )
        stats.pages += 1

        kept_this_page = 0
        for item in page:
            when = item.get("at")
            if not isinstance(when, datetime):
                stats.fetched += 1
                stats.invalid_record += 1
                continue
            review = build_review(
                stats,
                window,
                source="play",
                review_id=item.get("reviewId") or "",
                rating=item.get("score"),
                text=item.get("content"),
                when=_local_naive_to_aware(when),
                app_version=item.get("reviewCreatedVersion") or item.get("appVersion"),
            )
            if review:
                out.append(review)
                kept_this_page += 1
                if len(out) >= settings.max_reviews:
                    stats.truncated_at_max = True  # EC-ING-05
                    return out, stats

        if not page or token is None:
            break
        # Pages are newest-first but not perfectly ordered (EC-ING-06): stop only after a
        # whole page had nothing inside the window.
        if kept_this_page == 0:
            break

    if stats.fetched == 0:
        # The library swallows network errors and returns an empty page, so "nothing at all"
        # is treated as a failure, not as "no reviews" (EC-ING-01).
        raise SourceError("Play Store returned no reviews (network error, block or format change)")
    return out, stats
