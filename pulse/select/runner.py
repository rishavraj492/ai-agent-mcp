"""Stage 4: themes.json + labeled_reviews.jsonl -> selection.json (+ quote_candidates.md)."""

from __future__ import annotations

from dataclasses import dataclass

from pulse.config import Settings
from pulse.llm import LLM
from pulse.models import LabeledReview, Quote, Selection, ThemeSet
from pulse.runs import RunFolder, run_id_for
from pulse.select.candidates import exclusion_reason
from pulse.select.quotes import Choice, QuoteInfo, choose_quotes
from pulse.select.rank import rank_themes, score


class SelectError(RuntimeError):
    pass


@dataclass
class SelectResult:
    selection: Selection
    choices: list[Choice]
    info: QuoteInfo


def verify_quotes(choices: list[Choice], settings: Settings) -> list[str]:
    """Hard checks on the final quotes; any problem is a bug, not a soft warning."""
    errs = []
    seen = set()
    for ch in choices:
        c = ch.candidate
        if c.text not in c.review.text_clean:  # verbatim by construction (EC-SEL-01)
            errs.append(f"quote for {ch.theme.id} is not a substring of its review")
        if c.words > settings.pulse.max_quote_words:
            errs.append(f"quote for {ch.theme.id} has {c.words} words")
        if exclusion_reason(c.text):
            errs.append(f"quote for {ch.theme.id} fails exclusion rules")
        if c.review.idx in seen:
            errs.append("two quotes come from the same review")
        seen.add(c.review.idx)
    return errs


def candidates_markdown(info: QuoteInfo, themes: dict[str, str]) -> str:
    lines = ["# Quote candidates", "",
             "The shortlist each theme's quote was chosen from (verbatim spans of cleaned "
             "reviews).", ""]
    for tid, cands in info.shortlists.items():
        lines.append(f"## {themes.get(tid, tid)}")
        excluded = info.excluded.get(tid) or {}
        if excluded:
            lines.append("Excluded spans: " + ", ".join(f"{k} {v}" for k, v in excluded.items()))
        lines.append("")
        for k, c in enumerate(cands, 1):
            lines.append(f"{k}. ({c.review.rating}★, {c.words} words) {c.text}")
        lines.append("")
    return "\n".join(lines)


def run_select(settings: Settings, run: RunFolder, llm: LLM | None = None) -> SelectResult:
    for stage in ("themes", "labeled"):
        if not run.exists(stage):
            raise SelectError(f"{run.path(stage)} not found — run `python -m pulse theme` first")
    themeset = run.read_json("themes", ThemeSet)
    labeled = run.read_jsonl("labeled", LabeledReview)
    ranked = rank_themes(themeset.themes, settings.selection.min_theme_count)
    if not ranked:
        raise SelectError("no theme has enough reviews to report")
    if llm is None and settings.selection.use_llm:
        llm = LLM(settings.llm)

    choices, info = choose_quotes(ranked, labeled, settings, llm)
    errs = verify_quotes(choices, settings)
    if errs:
        raise SelectError("quote checks failed: " + "; ".join(errs))

    n = settings.pulse.top_themes
    notes = list(info.notes)
    if len(ranked) < n:
        notes.append(f"Only {len(ranked)} theme(s) had at least "
                     f"{settings.selection.min_theme_count} reviews.")
    selection = Selection(
        top_themes=ranked[:n],
        quotes=[
            Quote(
                text=ch.candidate.text,
                theme_id=ch.source_theme.id,
                rating=ch.candidate.review.rating,
                week=run_id_for(ch.candidate.review.date),
            )
            for ch in choices
        ],
        watchlist=themeset.watchlist,
        total_reviews=themeset.total_reviews,
        window_start=themeset.window_start,
        window_end=themeset.window_end,
        notes=notes,
    )
    run.write_json("selection", selection)
    labels = {t.id: f"{t.label} (score {score(t):.3f})" for t in ranked}
    run.write_text("quote_candidates", candidates_markdown(info, labels))
    return SelectResult(selection=selection, choices=choices, info=info)
