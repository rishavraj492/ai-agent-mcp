"""Stage 2: raw_reviews.jsonl -> clean_reviews.jsonl + clean_summary.json.

Order: normalize (emojis out) -> drop empty / short (< 5 words) -> English only ->
dedupe by text -> PII scrub -> assign stable idx. `review_id` stops here.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from pulse.clean.dedupe import dedupe_by_text
from pulse.clean.filters import language_ok, long_enough
from pulse.clean.normalize import normalize
from pulse.clean.pii import find_pii, scrub
from pulse.config import Settings
from pulse.models import CleanReview, RawReview
from pulse.runs import RunFolder


class CleanError(RuntimeError):
    pass


@dataclass
class CleanResult:
    reviews: list[CleanReview]
    summary: dict[str, Any]


def clean_reviews(raw: list[RawReview], settings: Settings) -> tuple[list[CleanReview], dict]:
    cfg = settings.clean
    dropped: Counter = Counter()
    languages_dropped: Counter = Counter()
    survivors: list[tuple[RawReview, str, str | None, str]] = []

    for r in raw:
        text = normalize(r.text, remove_emojis=cfg.remove_emojis)
        title = normalize(r.title, remove_emojis=cfg.remove_emojis) or None
        if not text:
            dropped["empty"] += 1  # includes emoji-only reviews (EC-CLN-01)
            continue
        if not long_enough(text, cfg.min_words):
            dropped["too_short"] += 1  # EC-CLN-02
            continue
        ok, lang = language_ok(text, cfg.languages, cfg.min_language_confidence)
        if not ok:
            dropped["not_english"] += 1  # EC-CLN-04, EC-CLN-05
            languages_dropped[lang] += 1
            continue
        survivors.append((r, text, title, lang))

    duplicates = 0
    if cfg.dedupe_near_duplicates:
        survivors, duplicates = dedupe_by_text(survivors, lambda s: s[1])
        dropped["duplicate"] = duplicates

    pii_counts: Counter = Counter()
    out: list[CleanReview] = []
    for idx, (r, text, title, lang) in enumerate(survivors):
        text_clean, c1 = scrub(text)
        title_clean, c2 = scrub(title) if title else (None, Counter())
        pii_counts.update(c1)
        pii_counts.update(c2)
        out.append(
            CleanReview(
                idx=idx,
                source=r.source,
                rating=r.rating,
                title=title_clean,
                text_clean=text_clean,
                date=r.date,
                app_version=r.app_version,
                lang=lang,
                pii_redacted=bool(c1 or c2),
            )
        )

    warnings = []
    if raw and duplicates / len(raw) > cfg.bombing_warn_share:
        warnings.append(
            f"{duplicates} duplicate reviews ({duplicates / len(raw):.0%} of raw) — "
            "possible copy-paste campaign / review bombing"
        )

    summary = {
        "raw_reviews": len(raw),
        "clean_reviews": len(out),
        "dropped": dict(dropped),
        "dropped_languages": dict(languages_dropped.most_common(10)),
        "redacted_reviews": sum(1 for c in out if c.pii_redacted),
        "redactions_by_kind": dict(pii_counts),
        "per_source": dict(Counter(c.source for c in out)),
        "ratings": {str(k): v for k, v in sorted(Counter(c.rating for c in out).items())},
        "rules": {
            "min_words": cfg.min_words,
            "languages": cfg.languages,
            "emojis_removed": cfg.remove_emojis,
        },
        "warnings": warnings,
    }
    return out, summary


def run_clean(settings: Settings, run: RunFolder) -> CleanResult:
    if not run.exists("raw"):
        raise CleanError(f"{run.path('raw')} not found — run `python -m pulse ingest` first")
    raw = run.read_jsonl("raw", RawReview)
    reviews, summary = clean_reviews(raw, settings)

    # Safety net: nothing the scrubber knows about may remain (exit criterion).
    leftovers = sum(
        len(find_pii(r.text_clean)) + (len(find_pii(r.title)) if r.title else 0) for r in reviews
    )
    summary["pii_leftover_matches"] = leftovers
    if leftovers:
        raise CleanError(f"PII check failed after scrubbing: {leftovers} match(es) remain")

    run.write_jsonl("clean", reviews)
    run.write_json("clean_summary", summary)
    return CleanResult(reviews=reviews, summary=summary)
