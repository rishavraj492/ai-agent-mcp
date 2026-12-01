"""Pick one verbatim quote per top theme (implementation-plan Phase 4)."""

from __future__ import annotations

import html
from dataclasses import dataclass, field

from pydantic import BaseModel

from pulse.config import Settings
from pulse.llm import LLM
from pulse.models import LabeledReview, Theme
from pulse.select.candidates import (
    Candidate,
    candidates_for_theme,
    exclusion_reason,
    shortlist,
    snap_to_words,
    spans_for,
)
from pulse.theme.common import load_prompt

SYSTEM = "You pick verbatim user quotes for a product report. Answer in the schema."


class QuotePick(BaseModel):
    theme_id: str
    candidate: str  # e.g. "c3"
    excerpt: str | None = None


class QuotePicks(BaseModel):
    picks: list[QuotePick]


@dataclass
class Choice:
    theme: Theme            # the theme whose slot this quote fills
    source_theme: Theme     # the theme the quote's review belongs to (differs on fallback)
    candidate: Candidate


@dataclass
class QuoteInfo:
    shortlists: dict[str, list[Candidate]] = field(default_factory=dict)
    excluded: dict[str, dict[str, int]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _is_llm_failure(e: Exception) -> bool:
    from pulse.llm import LLMError

    if isinstance(e, LLMError):
        return True
    try:
        import anthropic
    except ImportError:
        return False
    return isinstance(e, anthropic.AnthropicError)


def _is_negative(theme: Theme) -> bool:
    return theme.neg_share >= 0.5


def build_shortlists(
    labeled: list[LabeledReview], themes: list[Theme], settings: Settings
) -> QuoteInfo:
    sel, pc = settings.selection, settings.pulse
    info = QuoteInfo()
    for t in themes:
        kwargs = dict(negative_theme=_is_negative(t), min_words=sel.min_quote_words,
                      max_words=pc.max_quote_words, max_sentences=sel.max_sentences_per_excerpt)
        cands, excluded = candidates_for_theme(labeled, t.id, **kwargs)
        if not cands:  # no review with the theme's tone: accept any tone
            cands, excluded = candidates_for_theme(labeled, t.id, match_sentiment=False, **kwargs)
        info.shortlists[t.id] = shortlist(cands, sel.shortlist_size)
        info.excluded[t.id] = excluded
    return info


def _prompt(themes: list[Theme], info: QuoteInfo, min_words: int) -> str:
    blocks = []
    for t in themes:
        lines = [f'<theme id="{t.id}" label="{html.escape(t.label)}">']
        for k, c in enumerate(info.shortlists[t.id], 1):
            lines.append(f'  <c id="c{k}" stars="{c.review.rating}">{html.escape(c.text)}</c>')
        lines.append("</theme>")
        blocks.append("\n".join(lines))
    return load_prompt("pick_quotes.md", min_words=str(min_words), themes="\n\n".join(blocks))


def _apply_excerpt(c: Candidate, excerpt: str | None, min_words: int) -> Candidate:
    """Use the model's excerpt only if it is an exact part of the candidate. Offsets come
    from the source text, so the quote stays verbatim by construction."""
    if not excerpt:
        return c
    pos = c.text.find(excerpt.strip())
    if pos < 0:
        return c
    start = c.start + pos
    s, e = snap_to_words(c.review.text_clean, start, start + len(excerpt.strip()))
    s, e = max(s, c.start), min(e, c.end)
    trimmed = Candidate(c.review, s, e)
    if trimmed.words < min_words or exclusion_reason(trimmed.text):
        return c
    return trimmed


def llm_preferences(
    themes: list[Theme], info: QuoteInfo, settings: Settings, llm: LLM
) -> dict[str, Candidate]:
    """The model's pick per theme (only for themes that have candidates)."""
    asked = [t for t in themes if info.shortlists.get(t.id)]
    if not asked:
        return {}
    picks = llm.structured(SYSTEM, _prompt(asked, info, settings.selection.min_quote_words),
                           QuotePicks, effort=settings.selection.effort)
    out: dict[str, Candidate] = {}
    for p in picks.picks:
        sl = info.shortlists.get(p.theme_id) or []
        try:
            k = int(p.candidate.lstrip("cC")) - 1
        except ValueError:
            continue
        if 0 <= k < len(sl) and p.theme_id not in out:
            out[p.theme_id] = _apply_excerpt(sl[k], p.excerpt, settings.selection.min_quote_words)
    return out


def choose_quotes(
    ranked: list[Theme],
    labeled: list[LabeledReview],
    settings: Settings,
    llm: LLM | None,
) -> tuple[list[Choice], QuoteInfo]:
    """One quote per top theme, each from a different review (EC-SEL-04). A top theme with
    nothing quotable borrows a quote from the next-ranked theme, with a note (EC-SEL-03)."""
    n = settings.pulse.top_themes
    top, reserve = ranked[:n], ranked[n:]
    info = build_shortlists(labeled, ranked, settings)
    prefs: dict[str, Candidate] = {}
    if llm and settings.selection.use_llm:
        try:
            prefs = llm_preferences(ranked[: n + 2], info, settings, llm)
        except Exception as e:  # noqa: BLE001 - any API/auth failure: fall back to rules
            if not _is_llm_failure(e):
                raise
            info.notes.append(f"Model pick unavailable ({type(e).__name__}); quotes chosen "
                              "by rules only.")

    used: set[int] = set()

    def first_unused(theme: Theme) -> Candidate | None:
        pref = prefs.get(theme.id)
        if pref and pref.review.idx not in used:
            return pref
        return next((c for c in info.shortlists.get(theme.id, [])
                     if c.review.idx not in used), None)

    choices: list[Choice] = []
    spare = list(reserve)
    for t in top:
        c = first_unused(t)
        source = t
        while c is None and spare:
            source = spare.pop(0)
            c = first_unused(source)
            if c is not None:
                info.notes.append(f"No quotable review for '{t.label}'; quote taken from "
                                  f"next-ranked theme '{source.label}'.")
        if c is None:
            info.notes.append(f"No quotable review for '{t.label}'.")
            continue
        used.add(c.review.idx)
        choices.append(Choice(theme=t, source_theme=source, candidate=c))

    enforce_budget(choices, info, settings)
    return choices, info


def enforce_budget(choices: list[Choice], info: QuoteInfo, settings: Settings) -> None:
    """Keep all quotes within max_total_quote_words (EC-CMP-02): shorten the longest quote
    to a shorter verbatim span of the same review, or swap in a shorter candidate."""
    pc, sel = settings.pulse, settings.selection
    for _ in range(10):
        total = sum(ch.candidate.words for ch in choices)
        if total <= pc.max_total_quote_words:
            return
        longest = max(choices, key=lambda ch: ch.candidate.words)
        room = pc.max_total_quote_words - (total - longest.candidate.words)
        r = longest.candidate.review
        spans = spans_for(r, sel.min_quote_words, room, sel.max_sentences_per_excerpt)
        shorter = [
            (s, e) for s, e in spans
            if s >= longest.candidate.start and e <= longest.candidate.end
            and not exclusion_reason(r.text_clean[s:e])
        ]
        if shorter:
            s, e = max(shorter, key=lambda se: se[1] - se[0])
            longest.candidate = Candidate(r, s, e)
            continue
        used = {ch.candidate.review.idx for ch in choices}
        alt = [c for c in info.shortlists.get(longest.source_theme.id, [])
               if c.words <= room and c.review.idx not in used]
        if alt:
            longest.candidate = alt[0]
            continue
        info.notes.append(f"Quotes total {total} words; could not get under "
                          f"{pc.max_total_quote_words}.")
        return
