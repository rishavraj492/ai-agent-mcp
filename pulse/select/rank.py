"""Rank themes for the pulse: the most-discussed and most-painful rise to the top."""

from __future__ import annotations

from pulse.models import Theme


def trend_value(trend: str | None) -> int:
    """'+18%' -> 18, '-5%' -> -5, None -> 0."""
    if not trend:
        return 0
    try:
        return int(trend.strip().rstrip("%"))
    except ValueError:
        return 0


def score(theme: Theme) -> float:
    """share × (0.5 + neg_share): volume matters, negativity up to triples it."""
    return theme.share * (0.5 + theme.neg_share)


def rank_themes(themes: list[Theme], min_count: int = 1) -> list[Theme]:
    """All eligible themes, best first. Reserved buckets are never in `themes`
    (EC-THM-06). Ties break by trend, then count, then label, so the order is
    deterministic (EC-SEL-06)."""
    eligible = [t for t in themes if t.count >= min_count]
    return sorted(
        eligible,
        key=lambda t: (-round(score(t), 6), -trend_value(t.trend), -t.count, t.label),
    )
