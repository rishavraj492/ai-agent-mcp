"""Stage 1: run every source, merge, dedupe, and write raw_reviews.jsonl + ingest_summary.json."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pulse.config import Settings
from pulse.ingest.appstore import PageFetcher as AppStoreFetcher
from pulse.ingest.appstore import fetch_appstore
from pulse.ingest.base import SourceError, SourceRequiresAuth, SourceStats, Window
from pulse.ingest.csv_import import read_csv
from pulse.ingest.play import PageFetcher as PlayFetcher
from pulse.ingest.play import fetch_play
from pulse.models import RawReview
from pulse.runs import RunFolder, run_id_for


class IngestError(RuntimeError):
    pass


@dataclass
class IngestResult:
    reviews: list[RawReview]
    summary: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def _run_source(name: str, fn: Callable[[], tuple[list[RawReview], SourceStats]]):
    try:
        return fn()
    except SourceRequiresAuth as e:
        return [], SourceStats(source=name, status="requires_auth", detail=str(e))
    except SourceError as e:
        return [], SourceStats(source=name, status="failed", detail=str(e))


def dedupe_latest(reviews: list[RawReview]) -> tuple[list[RawReview], int]:
    """One review per (source, review_id); an edited review keeps its latest version
    (EC-ING-09). Returns (reviews newest-first, number of duplicates removed)."""
    latest: dict[tuple[str, str], RawReview] = {}
    for r in reviews:
        key = (r.source, r.review_id)
        if key not in latest or r.date > latest[key].date:
            latest[key] = r
    out = sorted(latest.values(), key=lambda r: r.date, reverse=True)
    return out, len(reviews) - len(out)


def summarize(
    run_id: str,
    window: Window,
    reviews: list[RawReview],
    stats: list[SourceStats],
    duplicates: int,
    warnings: list[str],
) -> dict[str, Any]:
    per_week = Counter(run_id_for(r.date) for r in reviews)
    return {
        "run_id": run_id,
        "window": {"start": window.start.isoformat(), "end": window.end.isoformat()},
        "total_reviews": len(reviews),
        "duplicates_removed": duplicates,
        "per_source": dict(Counter(r.source for r in reviews)),
        "per_week": dict(sorted(per_week.items())),
        "ratings": {str(k): v for k, v in sorted(Counter(r.rating for r in reviews).items())},
        "oldest": reviews[-1].date.isoformat() if reviews else None,
        "newest": reviews[0].date.isoformat() if reviews else None,
        "sources": [s.to_dict() for s in stats],
        "warnings": warnings,
    }


def run_ingest(
    settings: Settings,
    run: RunFolder,
    *,
    from_csv: Path | str | None = None,
    now: datetime | None = None,
    play_fetcher: PlayFetcher | None = None,
    appstore_fetcher: AppStoreFetcher | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> IngestResult:
    window = Window.last_weeks(settings.window_weeks, now)
    results: list[tuple[list[RawReview], SourceStats]] = []

    if from_csv:
        results.append(_run_source("csv", lambda: read_csv(from_csv, window)))
    else:
        results.append(_run_source("play", lambda: fetch_play(
            settings, window, fetch_page=play_fetcher, sleep=sleep)))
        results.append(_run_source("appstore", lambda: fetch_appstore(
            settings, window, fetch_page=appstore_fetcher, sleep=sleep)))

    stats = [s for _, s in results]
    merged = [r for rs, _ in results for r in rs]
    reviews, duplicates = dedupe_latest(merged)
    if len(reviews) > settings.max_reviews:
        reviews = reviews[: settings.max_reviews]

    warnings: list[str] = []
    for s in stats:
        if s.status in ("failed", "requires_auth"):
            warnings.append(f"{s.source}: {s.status} — {s.detail}")
        if s.truncated_at_max:
            warnings.append(
                f"{s.source}: stopped at max_reviews={settings.max_reviews}; "
                f"oldest review kept is {s.oldest_kept}, so the window is only partly covered"
            )

    if not reviews:
        if any(s.status in ("failed", "requires_auth") for s in stats):
            raise IngestError(
                "No reviews ingested: every source failed. "
                + "; ".join(warnings)
                + ". Try again later, or import an export with --from-csv."
            )
        warnings.append("no reviews in the window")

    summary = summarize(run.run_id, window, reviews, stats, duplicates, warnings)
    run.ensure()
    run.write_jsonl("raw", reviews)
    run.write_json("ingest_summary", summary)
    return IngestResult(reviews=reviews, summary=summary, warnings=warnings)
