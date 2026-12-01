"""Quality checks before selection: label agreement and a human spot-check file."""

from __future__ import annotations

import random
from collections import defaultdict

from pulse.config import Settings
from pulse.llm import LLM
from pulse.models import RESERVED_BUCKETS, LabeledReview, Taxonomy
from pulse.theme.classify import classify


def agreement(
    labeled: list[LabeledReview], taxonomy: Taxonomy, settings: Settings, llm: LLM, seed: int = 0
) -> tuple[float | None, int]:
    """Re-label a random share of reviews in fresh calls; return (agreement on theme_id, n)."""
    k = round(len(labeled) * settings.theming.agreement_sample)
    if k == 0:
        return None, 0
    sample = random.Random(seed).sample(labeled, k)
    # Fresh batches with a different mix of reviews than the first pass.
    relabeled, _ = classify([_as_clean(r) for r in sample], taxonomy, settings, llm)
    by_idx = {r.idx: r.theme_id for r in relabeled}
    same = sum(1 for r in sample if by_idx.get(r.idx) == r.theme_id)
    return round(same / k, 4), k


def _as_clean(r: LabeledReview):
    from pulse.models import CleanReview

    data = r.model_dump(include=set(CleanReview.model_fields))
    return CleanReview(**data)


def spotcheck_markdown(
    labeled: list[LabeledReview], taxonomy: Taxonomy, per_theme: int, seed: int = 0
) -> str:
    """Up to `per_theme` reviews per theme, spread across ratings, for a human to mark."""
    rng = random.Random(seed)
    labels = {t.id: t.label for t in taxonomy.themes}
    lines = [
        "# Theme spot-check",
        "",
        "Mark each row ✅ or ❌. Exit criterion: at least 80% correctly themed.",
        "",
        "| # | Theme | ★ | Sentiment | Review | Correct? |",
        "|---|---|---|---|---|---|",
    ]
    n = 0
    for theme_id in [*taxonomy.ids, *RESERVED_BUCKETS]:
        mine = [r for r in labeled if r.theme_id == theme_id]
        if not mine:
            continue
        by_rating: dict[int, list[LabeledReview]] = defaultdict(list)
        for r in mine:
            by_rating[r.rating].append(r)
        for group in by_rating.values():
            rng.shuffle(group)
        picked: list[LabeledReview] = []
        while len(picked) < per_theme and any(by_rating.values()):
            for rating in sorted(by_rating):
                if by_rating[rating] and len(picked) < per_theme:
                    picked.append(by_rating[rating].pop())
        limit = 2 if theme_id in RESERVED_BUCKETS else per_theme
        for r in picked[:limit]:
            n += 1
            text = r.text_clean.replace("|", "\\|")
            text = text if len(text) <= 220 else text[:217] + "..."
            label = labels.get(theme_id, f"_{theme_id}_")
            lines.append(f"| {n} | {label} | {r.rating} | {r.sentiment} | {text} | |")
    return "\n".join(lines) + "\n"
