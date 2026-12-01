"""Stage 3: clean_reviews.jsonl -> labeled_reviews.jsonl + themes.json + theme_spotcheck.md."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pulse.config import Settings
from pulse.llm import LLM
from pulse.models import CleanReview, LabeledReview, Taxonomy, ThemeSet
from pulse.runs import RunFolder
from pulse.theme.classify import classify
from pulse.theme.discover import discover
from pulse.theme.metrics import compute
from pulse.theme.quality import agreement, spotcheck_markdown
from pulse.theme.taxonomy import load_taxonomy, rediscovery_reason, save_taxonomy


class ThemeError(RuntimeError):
    pass


@dataclass
class ThemeResult:
    themes: ThemeSet
    taxonomy: Taxonomy
    labeled: list[LabeledReview]
    discovered_because: str | None = None
    log: list[str] = field(default_factory=list)


def _window(run: RunFolder, reviews: list[CleanReview]) -> tuple[datetime, datetime]:
    if run.exists("ingest_summary"):
        w = run.read_json("ingest_summary")["window"]
        return datetime.fromisoformat(w["start"]), datetime.fromisoformat(w["end"])
    dates = [r.date for r in reviews]
    return min(dates), max(dates)


def run_theme(
    settings: Settings,
    run: RunFolder,
    data_dir: Path,
    llm: LLM | None = None,
    *,
    rediscover: bool = False,
    check_agreement: bool = True,
    now: datetime | None = None,
) -> ThemeResult:
    if not run.exists("clean"):
        raise ThemeError(f"{run.path('clean')} not found — run `python -m pulse clean` first")
    reviews = run.read_jsonl("clean", CleanReview)
    if not reviews:
        raise ThemeError("no cleaned reviews to theme")
    cfg = settings.theming
    llm = llm or LLM(settings.llm)
    now = now or datetime.now(UTC)
    start, end = _window(run, reviews)
    warnings: list[str] = []
    log: list[str] = []

    previous = load_taxonomy(data_dir)
    taxonomy = previous
    reason = rediscovery_reason(
        previous, force=rediscover, max_age_weeks=cfg.rediscover_after_weeks, now=now
    )

    def _discover(why: str) -> Taxonomy:
        log.append(f"discovering themes: {why}")
        tax, info = discover(reviews, settings, llm, run_id=run.run_id, previous=previous, now=now)
        save_taxonomy(data_dir, tax)  # keep it even if labelling stops part-way
        log.append(f"  sent {info.reviews_sent} reviews (sampled={info.sampled}, "
                   f"boosted={info.boosted}), attempts={info.attempts}")
        warnings.extend(info.warnings)
        return tax

    if reason:
        taxonomy = _discover(reason)
    else:
        log.append(f"reusing taxonomy v{previous.version} from {previous.source_run}")
    assert taxonomy is not None

    cache_path = run.root / "labels_cache.jsonl"
    labeled, cinfo = classify(reviews, taxonomy, settings, llm, cache_path=cache_path)
    themes = compute(labeled, taxonomy, window_start=start, window_end=end,
                     trend_min_count=cfg.trend_min_count)

    # A reused taxonomy that no longer fits sends too much to "other": rebuild once.
    if not reason and themes.other_share > cfg.rediscover_other_share:
        reason = f"{themes.other_share:.0%} of reviews fell into 'other'"
        taxonomy = _discover(reason)
        labeled, cinfo = classify(reviews, taxonomy, settings, llm, cache_path=cache_path)
        themes = compute(labeled, taxonomy, window_start=start, window_end=end,
                         trend_min_count=cfg.trend_min_count)
    warnings.extend(cinfo.warnings)
    log.append(f"classified {len(labeled)} reviews: {cinfo.prelabeled} generic praise by rule, "
               f"the rest in {cinfo.batches} batches ({cinfo.reasked} re-asked)")
    if reason:
        save_taxonomy(data_dir, taxonomy)

    if themes.other_share > cfg.rediscover_other_share:
        warnings.append(f"'other' is {themes.other_share:.0%} (limit "
                        f"{cfg.rediscover_other_share:.0%}) — themes may not fit the reviews")

    if check_agreement:
        score, n = agreement(labeled, taxonomy, settings, llm)
        themes.agreement = score
        if score is not None:
            log.append(f"agreement check: {score:.0%} on {n} re-labelled reviews")
            if score < cfg.agreement_min:
                warnings.append(f"label agreement {score:.0%} is below {cfg.agreement_min:.0%} "
                                "— themes may be ambiguous")

    themes.usage = llm.usage.to_dict(settings.llm.model)
    themes.warnings = warnings
    run.write_jsonl("labeled", labeled)
    run.write_json("themes", themes)
    run.write_text("spotcheck", spotcheck_markdown(labeled, taxonomy, cfg.spotcheck_per_theme))
    return ThemeResult(themes=themes, taxonomy=taxonomy, labeled=labeled,
                       discovered_because=reason, log=log)
