"""Pass A: propose at most 5 themes from the reviews (implementation-plan Phase 3, step 2)."""

from __future__ import annotations

import logging
import random
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from pulse.config import Settings
from pulse.llm import LLM
from pulse.models import RESERVED_BUCKETS, CleanReview, Taxonomy, TaxonomyTheme
from pulse.runs import run_id_for
from pulse.theme.common import (
    SEED_TAXONOMY,
    format_reviews,
    is_generic_praise,
    load_prompt,
    slugify,
)

SYSTEM = "You are a careful product analyst. Follow the task exactly and answer in the schema."


class DiscoveredTheme(BaseModel):
    id: str
    label: str
    description: str
    includes: list[str]
    excludes: list[str]
    example_ids: list[int]
    estimated_share: float = Field(description="Rough share of the reviews, 0 to 1")


class DiscoveryOutput(BaseModel):
    themes: list[DiscoveredTheme]


class DiscoveryError(RuntimeError):
    pass


@dataclass
class DiscoveryInfo:
    reviews_sent: int = 0
    sampled: bool = False
    boosted: int = 0
    attempts: int = 0
    merged: int = 0
    warnings: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ input selection
def boosted_reviews(reviews: list[CleanReview], keywords: list[str]) -> list[CleanReview]:
    if not keywords:
        return []
    pattern = re.compile("|".join(re.escape(k) for k in keywords), re.IGNORECASE)
    return [r for r in reviews if pattern.search(r.text_clean)]


def stratified_sample(reviews: list[CleanReview], size: int, seed: int = 0) -> list[CleanReview]:
    """Round-robin over (rating, ISO week) groups so every rating and week is represented."""
    groups: dict[tuple[int, str], list[CleanReview]] = defaultdict(list)
    for r in reviews:
        groups[(r.rating, run_id_for(r.date))].append(r)
    rng = random.Random(seed)
    for g in groups.values():
        rng.shuffle(g)
    keys = sorted(groups)
    out: list[CleanReview] = []
    while len(out) < size and any(groups[k] for k in keys):
        for k in keys:
            if groups[k] and len(out) < size:
                out.append(groups[k].pop())
    return out


def select_for_discovery(
    reviews: list[CleanReview], settings: Settings
) -> tuple[list[CleanReview], DiscoveryInfo]:
    cfg = settings.theming
    info = DiscoveryInfo()
    specific = [r for r in reviews if not is_generic_praise(r, cfg.generic_praise_max_words)]
    boosted = boosted_reviews(reviews, cfg.boost_keywords)
    info.boosted = len(boosted)
    if len(specific) > cfg.discovery_max_reviews:
        info.sampled = True
        chosen = stratified_sample(specific, cfg.sample_size)
    else:
        chosen = list(specific)
    # Boosted reviews always reach discovery (EC-THM-10), even generic-looking ones.
    seen = {r.idx for r in chosen}
    chosen += [r for r in boosted if r.idx not in seen]
    chosen.sort(key=lambda r: r.idx)
    info.reviews_sent = len(chosen)
    return chosen, info


# ------------------------------------------------------------------ validation / repair
def _normalize_ids(themes: list[DiscoveredTheme]) -> None:
    used: set[str] = set()
    for t in themes:
        base = slugify(t.id or t.label)
        if base in RESERVED_BUCKETS:
            base = f"{base}_theme"
        slug, n = base, 2
        while slug in used:
            slug, n = f"{base}_{n}", n + 1
        t.id = slug
        used.add(slug)


def problems(output: DiscoveryOutput, sent_ids: set[int], max_themes: int) -> list[str]:
    errs = []
    if not output.themes:
        errs.append("No themes were returned.")
    if len(output.themes) > max_themes:
        errs.append(f"You returned {len(output.themes)} themes; the maximum is {max_themes}.")
    for t in output.themes:
        if t.id in RESERVED_BUCKETS or slugify(t.label) in RESERVED_BUCKETS:
            errs.append(f"'{t.id}' is a reserved bucket, not a theme.")
        bad = [i for i in t.example_ids if i not in sent_ids]
        if bad:
            errs.append(f"Theme '{t.id}' cites example ids not in the data: {bad}.")
    return errs


def merge_smallest(themes: list[DiscoveredTheme], max_themes: int) -> tuple[list, int]:
    """Merge the two smallest themes until at most max_themes remain (EC-THM-01)."""
    themes = sorted(themes, key=lambda t: t.estimated_share, reverse=True)
    merged = 0
    while len(themes) > max_themes:
        b, a = themes.pop(), themes.pop()
        themes.append(
            DiscoveredTheme(
                id=f"{a.id}_{b.id}",
                label=f"{a.label} & {b.label}",
                description=f"{a.description} Also: {b.description}",
                includes=a.includes + b.includes,
                excludes=[e for e in a.excludes + b.excludes],
                example_ids=(a.example_ids + b.example_ids)[:2],
                estimated_share=a.estimated_share + b.estimated_share,
            )
        )
        themes.sort(key=lambda t: t.estimated_share, reverse=True)
        merged += 1
    return themes, merged


# ------------------------------------------------------------------ main
def discover(
    reviews: list[CleanReview],
    settings: Settings,
    llm: LLM,
    *,
    run_id: str,
    previous: Taxonomy | None = None,
    now: datetime | None = None,
) -> tuple[Taxonomy, DiscoveryInfo]:
    cfg = settings.theming
    chosen, info = select_for_discovery(reviews, settings)
    if not chosen:
        raise DiscoveryError("no reviews to discover themes from")
    sent_ids = {r.idx for r in chosen}
    previous_labels = ""
    if previous:
        labels = ", ".join(f"{t.label} (`{t.id}`)" for t in previous.themes)
        previous_labels = (
            f"Last time the themes were: {labels}. Keep the same ids and labels where they "
            "still fit, so week-to-week trends stay comparable (EC-THM-09)."
        )
    base_prompt = load_prompt(
        "discover_themes.md",
        max_themes=str(cfg.max_themes),
        seed_taxonomy=SEED_TAXONOMY,
        previous_labels=previous_labels,
        reviews=format_reviews(chosen, cfg.review_max_chars),
    )

    output: DiscoveryOutput | None = None
    errs: list[str] = []
    for attempt in range(2):
        info.attempts = attempt + 1
        prompt = base_prompt
        if errs:
            prompt += "\n\n## Fix these problems from your previous answer\n" + "\n".join(
                f"- {e}" for e in errs
            )
        logging.getLogger("pulse.theme").info(
            "discovering themes from %d reviews (attempt %d)", len(chosen), attempt + 1)
        output = llm.structured(SYSTEM, prompt, DiscoveryOutput, effort=cfg.discover_effort)
        errs = problems(output, sent_ids, cfg.max_themes)
        if not errs:
            break
    assert output is not None
    if not output.themes:
        raise DiscoveryError("the model returned no themes")

    themes = [t for t in output.themes if t.id not in RESERVED_BUCKETS]
    for t in themes:  # last-resort repair: drop example ids that don't exist
        if any(i not in sent_ids for i in t.example_ids):
            info.warnings.append(f"theme '{t.id}': dropped example ids not in the data")
            t.example_ids = [i for i in t.example_ids if i in sent_ids]
    themes, info.merged = merge_smallest(themes, cfg.max_themes)
    if info.merged:
        info.warnings.append(f"merged {info.merged} pair(s) of small themes to stay within "
                             f"{cfg.max_themes}")
    _normalize_ids(themes)

    taxonomy = Taxonomy(
        version=(previous.version + 1) if previous else 1,
        created_at=now or datetime.now(UTC),
        source_run=run_id,
        themes=[
            TaxonomyTheme(id=t.id, label=t.label.strip(), description=t.description.strip(),
                          includes=t.includes, excludes=t.excludes)
            for t in themes
        ],
    )
    return taxonomy, info
