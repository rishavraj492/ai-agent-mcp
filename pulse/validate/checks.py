"""Hard gates on the composed pulse (architecture §4.6). A failing gate blocks delivery."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from pulse.clean.pii import find_pii, has_redaction
from pulse.compose.render import ComposeOutput, escape_md, word_count
from pulse.config import Settings
from pulse.models import Selection, ThemeSet

# Data claims the model must not invent (EC-CMP-07).
PCT_CLAIM = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)", re.IGNORECASE)
COUNT_CLAIM = re.compile(
    r"(\d[\d,]*)\s+(?:reviews?|users?|customers?|complaints?|ratings?|people)\b", re.IGNORECASE
)
STAR_CLAIM = re.compile(r"(\d(?:\.\d)?)\s*(?:★|stars?\b)", re.IGNORECASE)
# Quoted passages of 3+ words in model text = an invented or repeated quote (EC-CMP-03).
QUOTED = re.compile(r"[\"“”]([^\"“”]+)[\"“”]")
VAGUE = re.compile(
    r"(?i)\b(?:improve the app|enhance (?:the )?user experience|look into (?:the )?issues?"
    r"|work on (?:the )?issues?|make (?:it|the app) better)\b"
)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    hard: bool = True  # soft checks warn but never block


def _model_text(out: ComposeOutput) -> str:
    parts = [t.summary for t in out.theme_lines]
    parts += [f"{a.title} {a.detail}" for a in out.actions]
    return "\n".join(parts)


def _allowed_numbers(themes: ThemeSet, sel: Selection) -> tuple[set, set, set]:
    pcts: set[float] = set()
    counts: set[int] = {themes.total_reviews, themes.watchlist, sel.watchlist,
                        themes.general_praise_count, themes.other_count}
    stars: set[float] = {1, 2, 3, 4, 5}
    for t in themes.themes:
        for share in (t.share, t.neg_share):
            pcts |= {round(share * 100), round(share * 100, 1)}
        counts |= {t.count, t.risk_count, t.also_mentioned}
        if t.avg_rating is not None:
            stars.add(round(t.avg_rating, 1))
        if t.trend:
            pcts.add(abs(int(t.trend.strip("+-%"))))
    for share in (themes.general_praise_share, themes.other_share):
        pcts.add(round(share * 100))
    return pcts, counts, stars


def check_numbers(out: ComposeOutput, themes: ThemeSet, sel: Selection) -> Check:
    text = _model_text(out)
    pcts, counts, stars = _allowed_numbers(themes, sel)
    bad = []
    for m in PCT_CLAIM.finditer(text):
        v = float(m.group(1))
        if not any(abs(v - p) <= 1 for p in pcts):
            bad.append(m.group(0))
    for m in COUNT_CLAIM.finditer(text):
        if int(m.group(1).replace(",", "")) not in counts:
            bad.append(m.group(0))
    for m in STAR_CLAIM.finditer(text):
        if round(float(m.group(1)), 1) not in stars:
            bad.append(m.group(0))
    return Check("numbers_match_data", not bad,
                 f"numbers not in themes.json: {bad}" if bad else "")


def run_checks(
    markdown: str,
    out: ComposeOutput,
    selection: Selection,
    themes: ThemeSet,
    review_texts: list[str],
    settings: Settings,
) -> list[Check]:
    pc = settings.pulse
    checks: list[Check] = []
    words = word_count(markdown)
    checks.append(Check("word_count", words <= pc.max_words, f"{words} / {pc.max_words} words"))

    # Structure: one line per top theme, one quote per theme (as available), N actions.
    top_ids = [t.id for t in selection.top_themes]
    line_ids = [t.theme_id for t in out.theme_lines]
    missing = [i for i in top_ids if i not in line_ids]
    n_themes, n_quotes = len(selection.top_themes), len(selection.quotes)
    want_themes = min(pc.top_themes, len(themes.themes))
    errs = []
    if n_themes != want_themes:
        errs.append(f"{n_themes} themes (expected {want_themes})")
    if n_quotes != min(pc.quotes, n_themes):
        errs.append(f"{n_quotes} quotes (expected {min(pc.quotes, n_themes)})")
    if len(out.actions) != pc.actions:
        errs.append(f"{len(out.actions)} actions (expected {pc.actions})")
    if missing:
        errs.append(f"no summary for themes {missing}")
    if any(not t.summary.strip() for t in out.theme_lines):
        errs.append("empty theme summary")
    checks.append(Check("structure", not errs, "; ".join(errs)))

    checks.append(Check("theme_cap", len(themes.themes) <= 5,
                        f"{len(themes.themes)} themes in themes.json"))

    # Quotes: verbatim from a review, shown exactly once, nothing else quoted.
    errs = []
    for q in selection.quotes:
        if not any(q.text in t for t in review_texts):
            errs.append(f"not verbatim: {q.text[:40]!r}")
        shown = markdown.count(f'"{escape_md(q.text)}"')
        if shown != 1:
            errs.append(f"shown {shown} times: {q.text[:40]!r}")
    extra = [m.group(1) for m in QUOTED.finditer(_model_text(out)) if len(m.group(1).split()) >= 3]
    if extra:
        errs.append(f"model text contains quoted passages: {extra}")
    checks.append(Check("quote_fidelity", not errs, "; ".join(errs)))

    lens = [len(q.text.split()) for q in selection.quotes]
    over = [n for n in lens if n > pc.max_quote_words]
    ok = not over and sum(lens) <= pc.max_total_quote_words
    checks.append(Check("quote_budget", ok,
                        f"quotes {lens} words (max {pc.max_quote_words} each, "
                        f"{pc.max_total_quote_words} total)"))

    checks.append(check_numbers(out, themes, selection))

    pii = find_pii(markdown)
    redacted = has_redaction(markdown)
    checks.append(Check("no_pii", not pii and not redacted,
                        f"{len(pii)} PII match(es) ({', '.join(sorted({p.kind for p in pii}))})"
                        + ("; redaction token present" if redacted else "") if pii or redacted
                        else ""))

    bad = [a.title for a in out.actions if a.theme_id not in top_ids]
    checks.append(Check("actions_grounded", not bad,
                        f"actions not tied to a top theme: {bad}" if bad else ""))

    vague = [a.title for a in out.actions if VAGUE.search(f"{a.title} {a.detail}")]
    checks.append(Check("actions_concrete", not vague,
                        f"vague actions: {vague}" if vague else "", hard=False))
    return checks


def passed(checks: list[Check]) -> bool:
    return all(c.ok for c in checks if c.hard)


def failures(checks: list[Check]) -> list[str]:
    return [f"{c.name}: {c.detail}" for c in checks if c.hard and not c.ok]


def to_json(checks: list[Check], attempt: int) -> dict:
    return {"passed": passed(checks), "attempt": attempt,
            "checks": [asdict(c) for c in checks]}
