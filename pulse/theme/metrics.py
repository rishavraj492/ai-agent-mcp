"""Per-theme metrics, computed in code, never by the model (implementation-plan Phase 3, step 6)."""

from __future__ import annotations

from datetime import datetime, timedelta

from pulse.models import GENERAL_PRAISE, OTHER, LabeledReview, Taxonomy, Theme, ThemeSet


def trend(
    reviews: list[LabeledReview], theme_id: str, end: datetime, min_count: int
) -> str | None:
    """Last 14 days vs the 14 days before. None unless both periods have min_count reviews
    (small counts are noise, EC-THM-12)."""
    recent_start = end - timedelta(days=14)
    prev_start = end - timedelta(days=28)
    recent = sum(1 for r in reviews if r.theme_id == theme_id and r.date > recent_start)
    prev = sum(
        1 for r in reviews if r.theme_id == theme_id and prev_start < r.date <= recent_start
    )
    if recent < min_count or prev < min_count:
        return None
    pct = round((recent - prev) / prev * 100)
    return f"{pct:+d}%"


def compute(
    labeled: list[LabeledReview],
    taxonomy: Taxonomy,
    *,
    window_start: datetime,
    window_end: datetime,
    trend_min_count: int,
) -> ThemeSet:
    total = len(labeled)

    def share(n: int) -> float:
        return round(n / total, 4) if total else 0.0

    themes = []
    for t in taxonomy.themes:
        mine = [r for r in labeled if r.theme_id == t.id]
        n = len(mine)
        themes.append(
            Theme(
                id=t.id,
                label=t.label,
                description=t.description,
                count=n,
                share=share(n),
                avg_rating=round(sum(r.rating for r in mine) / n, 2) if n else None,
                neg_share=round(sum(r.sentiment == "neg" for r in mine) / n, 4) if n else 0.0,
                also_mentioned=sum(1 for r in labeled if r.secondary_theme_id == t.id),
                risk_count=sum(r.risk_flag for r in mine),
                trend=trend(labeled, t.id, window_end, trend_min_count),
            )
        )
    themes.sort(key=lambda t: t.count, reverse=True)
    gp = sum(r.theme_id == GENERAL_PRAISE for r in labeled)
    other = sum(r.theme_id == OTHER for r in labeled)
    return ThemeSet(
        window_start=window_start,
        window_end=window_end,
        total_reviews=total,
        themes=themes,
        general_praise_count=gp,
        general_praise_share=share(gp),
        other_count=other,
        other_share=share(other),
        watchlist=sum(r.risk_flag for r in labeled),
        taxonomy_version=taxonomy.version,
    )
