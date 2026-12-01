"""Apple App Store reviews via the public customer-reviews RSS feed (JSON).

Reads title, content, im:rating, updated, im:version and id. `author` is never read.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime

import httpx

from pulse.config import Settings
from pulse.ingest.base import (
    RetryableError,
    SourceError,
    SourceRequiresAuth,
    SourceStats,
    Window,
    build_review,
    with_retries,
)
from pulse.models import RawReview

FEED_URL = (
    "https://itunes.apple.com/{country}/rss/customerreviews/"
    "page={page}/id={app_id}/sortby=mostrecent/json"
)

# page number -> parsed JSON body
PageFetcher = Callable[[int], dict]


def default_page_fetcher(settings: Settings, client: httpx.Client | None = None) -> PageFetcher:
    client = client or httpx.Client(
        timeout=settings.ingest.request_timeout_seconds,
        follow_redirects=True,
        headers={"User-Agent": "review-pulse/0.1", "Accept": "application/json"},
    )
    app_id = settings.app.appstore_app_id

    def fetch(page: int) -> dict:
        url = FEED_URL.format(country=settings.app.country, page=page, app_id=app_id)
        try:
            resp = client.get(url)
        except httpx.HTTPError as e:
            raise RetryableError(f"appstore request failed: {e}") from e
        return parse_response(resp)

    return fetch


def parse_response(resp: httpx.Response) -> dict:
    host = resp.url.host or ""
    if resp.status_code in (401, 403) or not host.endswith(("apple.com", "itunes.com")):
        # Redirected to a sign-in / consent / CAPTCHA page: do not work around it (EC-ING-15).
        raise SourceRequiresAuth(f"appstore feed requires auth (status {resp.status_code}, {host})")
    if resp.status_code == 429 or resp.status_code >= 500:
        retry_after = resp.headers.get("Retry-After")
        raise RetryableError(
            f"appstore HTTP {resp.status_code}",
            retry_after=float(retry_after) if retry_after and retry_after.isdigit() else None,
        )
    if resp.status_code == 404:
        return {}  # past the last page
    if resp.status_code != 200:
        raise SourceError(f"appstore HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError as e:
        raise SourceError("appstore returned non-JSON content") from e


def _label(entry: dict, key: str) -> str | None:
    value = entry.get(key)
    if isinstance(value, dict):
        return value.get("label")
    return None


def _entries(body: dict) -> list[dict]:
    entries = (body.get("feed") or {}).get("entry")
    if entries is None:
        return []
    if isinstance(entries, dict):  # a single review comes back as an object (EC-ING-04)
        return [entries]
    return list(entries)


def fetch_appstore(
    settings: Settings,
    window: Window,
    *,
    fetch_page: PageFetcher | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[RawReview], SourceStats]:
    stats = SourceStats(source="appstore")
    if not settings.app.appstore_app_id:
        stats.status = "skipped"
        stats.detail = "no app id configured"  # EC-ING-02
        return [], stats

    fetch_page = fetch_page or default_page_fetcher(settings)
    out: list[RawReview] = []
    for page_no in range(1, settings.ingest.appstore_max_pages + 1):
        if stats.pages:
            sleep(settings.ingest.page_delay_seconds)
        body = with_retries(
            lambda p=page_no: fetch_page(p), attempts=settings.ingest.max_attempts, sleep=sleep
        )
        stats.pages += 1
        entries = [e for e in _entries(body) if _label(e, "im:rating") is not None]
        if not entries:
            break  # EC-ING-03

        kept_this_page = 0
        for e in entries:
            updated = _label(e, "updated")
            try:
                when = datetime.fromisoformat(updated) if updated else None
            except ValueError:
                when = None
            if when is None:
                stats.fetched += 1
                stats.invalid_record += 1
                continue
            review = build_review(
                stats,
                window,
                source="appstore",
                review_id=_label(e, "id") or "",
                rating=_label(e, "im:rating"),
                title=_label(e, "title"),
                text=_label(e, "content"),
                when=when,
                app_version=_label(e, "im:version"),
            )
            if review:
                out.append(review)
                kept_this_page += 1
                if len(out) >= settings.max_reviews:
                    stats.truncated_at_max = True
                    return out, stats
        if kept_this_page == 0:
            break
    return out, stats
