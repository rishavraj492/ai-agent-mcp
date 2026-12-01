"""Pass B: label every review against the taxonomy (implementation-plan Phase 3, step 5)."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from pulse.config import Settings
from pulse.llm import LLM, LLMError, TokenBudgetExceeded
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
    cached: int = 0
    split_batches: int = 0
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


def _is_fatal(e: LLMError) -> bool:
    """Quota/budget/config errors: splitting the batch won't help, so stop the run."""
    text = str(e)
    return isinstance(e, TokenBudgetExceeded) or "limit reached" in text or "is not set" in text


def _label_batch(
    llm: LLM, system: str, batch: list[CleanReview], opts: CallOpts
) -> tuple[dict[int, ReviewLabel], int, int]:
    """Returns (labels, reviews re-asked, batch splits). Runs in a worker thread.

    A batch the model can't answer (e.g. Groq's "Failed to generate JSON") is split in
    half and retried; a single review that still fails is left unlabelled (-> other)
    instead of failing the whole run."""
    try:
        labels = _call(llm, system, batch, opts)
    except LLMError as e:
        if _is_fatal(e):
            raise
        if len(batch) == 1:
            log.warning("could not label one review (%s); it goes to 'other'", type(e).__name__)
            return {}, 0, 0
        mid = len(batch) // 2
        log.warning("batch of %d failed (%s); retrying as two halves", len(batch), str(e)[:80])
        a, ra, sa = _label_batch(llm, system, batch[:mid], opts)
        b, rb, sb = _label_batch(llm, system, batch[mid:], opts)
        return {**a, **b}, ra + rb, sa + sb + 1
    missing = [r for r in batch if r.idx not in labels]
    if missing:  # re-ask once, for the missing reviews only (EC-THM-04)
        try:
            labels.update(_call(llm, system, missing, opts))
        except LLMError as e:
            if _is_fatal(e):
                raise
            log.warning("re-ask failed for %d review(s); they go to 'other'", len(missing))
    return labels, len(missing), 0


class LabelCache:
    """Labels saved per batch, so a run that stops part-way resumes without paying again
    for the batches it already finished. Keyed by the taxonomy, so a new theme list
    never reuses old labels."""

    def __init__(self, path: Path | None, taxonomy: Taxonomy):
        self.path = path
        ids = ",".join(taxonomy.ids)
        self.key = f"{taxonomy.version}:{taxonomy.created_at.isoformat()}:{ids}"

    def load(self) -> dict[int, ReviewLabel]:
        if not self.path or not self.path.is_file():
            return {}
        out: dict[int, ReviewLabel] = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                if row.get("tax") == self.key:
                    lab = ReviewLabel.model_validate(row["label"])
                    out[lab.id] = lab
            except (ValueError, KeyError):
                continue  # e.g. a half-written last line after a crash
        return out

    def add(self, labels: dict[int, ReviewLabel]) -> None:
        if not self.path or not labels:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            for lab in labels.values():
                f.write(json.dumps({"tax": self.key, "label": lab.model_dump()}) + "\n")


def classify(
    reviews: list[CleanReview],
    taxonomy: Taxonomy,
    settings: Settings,
    llm: LLM,
    cache_path: Path | None = None,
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
    cache = LabelCache(cache_path, taxonomy)
    wanted = {r.idx for r in to_label}
    cached = {i: lab for i, lab in cache.load().items() if i in wanted}
    if cached:
        info.cached = len(cached)
        results.update(cached)
        to_label = [r for r in to_label if r.idx not in cached]
        log.info("reusing %d labels saved by an earlier, unfinished run", len(cached))
    batches = _batches(to_label, cfg.classify_batch_size)
    info.batches = len(batches)
    opts = CallOpts(effort=cfg.classify_effort, model=settings.llm.classify_model,
                    max_chars=cfg.review_max_chars)

    with ThreadPoolExecutor(max_workers=cfg.max_parallel) as pool:
        futures = [pool.submit(_label_batch, llm, system, b, opts) for b in batches]
        try:
            for i, f in enumerate(futures, 1):
                labels, reasked, splits = f.result()
                results.update(labels)
                cache.add(labels)
                info.reasked += reasked
                info.split_batches += splits
                log.info("labelled batch %d/%d", i, len(futures))
        except BaseException:
            for f in futures:  # don't keep spending quota on a run that has failed
                f.cancel()
            raise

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
    if info.split_batches:
        info.warnings.append(f"{info.split_batches} batch(es) had to be split and retried")
    return out, info
