"""Pass B: label every review against the taxonomy (implementation-plan Phase 3, step 5)."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel

from pulse.config import Settings
from pulse.llm import LLM
from pulse.models import (
    GENERAL_PRAISE,
    OTHER,
    RESERVED_BUCKETS,
    CleanReview,
    LabeledReview,
    Taxonomy,
)
from pulse.theme.common import format_reviews, format_taxonomy, is_generic_praise, load_prompt

log = logging.getLogger("pulse.theme")


class ReviewLabel(BaseModel):
    id: int
    theme_id: str
    sentiment: Literal["pos", "neu", "neg"]
    secondary_theme_id: str | None = None
    risk_flag: bool = False


class LabelBatch(BaseModel):
    labels: list[ReviewLabel]


@dataclass
class ClassifyInfo:
    batches: int = 0
    prelabeled: int = 0
    reasked: int = 0
    unknown_theme: int = 0
    unclassified: int = 0
    warnings: list[str] = field(default_factory=list)


def _batches(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


@dataclass
class CallOpts:
    effort: str
    model: str | None = None
    max_chars: int | None = None


def _call(
    llm: LLM, system: str, batch: list[CleanReview], opts: CallOpts
) -> dict[int, ReviewLabel]:
    reviews = format_reviews(batch, opts.max_chars)
    prompt = f"Label these {len(batch)} reviews.\n\n<reviews>\n{reviews}\n</reviews>"
    out = llm.structured(system, prompt, LabelBatch, effort=opts.effort, cache_system=True,
                         model=opts.model)
    wanted = {r.idx for r in batch}
    labels: dict[int, ReviewLabel] = {}
    for lab in out.labels:
        if lab.id in wanted and lab.id not in labels:  # duplicates: keep first (EC-THM-04)
            labels[lab.id] = lab
    return labels


def _label_batch(
    llm: LLM, system: str, batch: list[CleanReview], opts: CallOpts
) -> tuple[dict[int, ReviewLabel], int]:
    """Returns (labels, number of reviews re-asked). Runs in a worker thread."""
    labels = _call(llm, system, batch, opts)
    missing = [r for r in batch if r.idx not in labels]
    if missing:  # re-ask once, for the missing reviews only (EC-THM-04)
        labels.update(_call(llm, system, missing, opts))
    return labels, len(missing)


def classify(
    reviews: list[CleanReview],
    taxonomy: Taxonomy,
    settings: Settings,
    llm: LLM,
) -> tuple[list[LabeledReview], ClassifyInfo]:
    cfg = settings.theming
    info = ClassifyInfo()
    system = load_prompt("classify.md", taxonomy=format_taxonomy(taxonomy))
    results: dict[int, ReviewLabel] = {}
    to_label = reviews
    if cfg.prelabel_generic_praise:
        # Short, topic-free 4-5 star praise needs no model call.
        for r in reviews:
            if is_generic_praise(r, cfg.generic_praise_max_words):
                results[r.idx] = ReviewLabel(id=r.idx, theme_id=GENERAL_PRAISE, sentiment="pos")
        info.prelabeled = len(results)
        to_label = [r for r in reviews if r.idx not in results]
    batches = _batches(to_label, cfg.classify_batch_size)
    info.batches = len(batches)
    opts = CallOpts(effort=cfg.classify_effort, model=settings.llm.classify_model,
                    max_chars=cfg.review_max_chars)

    with ThreadPoolExecutor(max_workers=cfg.max_parallel) as pool:
        futures = [pool.submit(_label_batch, llm, system, b, opts) for b in batches]
        for i, f in enumerate(futures, 1):
            labels, reasked = f.result()
            results.update(labels)
            info.reasked += reasked
            log.info("labelled batch %d/%d", i, len(futures))

    valid = set(taxonomy.ids) | set(RESERVED_BUCKETS)
    out: list[LabeledReview] = []
    for r in reviews:
        lab = results.get(r.idx)
        if lab is None:
            info.unclassified += 1
            out.append(LabeledReview(**r.model_dump(), theme_id=OTHER, sentiment="neu",
                                     unclassified=True))
            continue
        theme_id = lab.theme_id
        if theme_id not in valid:  # unknown theme -> other (EC-THM-05)
            info.unknown_theme += 1
            theme_id = OTHER
        secondary = lab.secondary_theme_id
        if secondary not in taxonomy.ids or secondary == theme_id:
            secondary = None
        out.append(
            LabeledReview(
                **r.model_dump(),
                theme_id=theme_id,
                sentiment=lab.sentiment,
                secondary_theme_id=secondary,
                risk_flag=lab.risk_flag,
            )
        )
    if info.unknown_theme:
        info.warnings.append(f"{info.unknown_theme} label(s) used an unknown theme -> other")
    if info.unclassified:
        info.warnings.append(f"{info.unclassified} review(s) could not be labelled -> other")
    return out, info
