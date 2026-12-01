"""The pulse page. Layout, numbers and quotes come from code; the model only supplies
one summary line per theme and the action ideas (EC-CMP-03, EC-CMP-07)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from pydantic import BaseModel

from pulse.models import Selection, Theme

SOURCE_NAMES = {"play": "Google Play", "appstore": "App Store", "csv": "CSV export"}
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>#|])")


class ThemeLine(BaseModel):
    theme_id: str
    summary: str


class ActionIdea(BaseModel):
    theme_id: str
    # Optional: some models drop it even under a strict schema. The page then shows the
    # detail alone rather than failing the whole report.
    title: str = ""
    detail: str


class ComposeOutput(BaseModel):
    theme_lines: list[ThemeLine]
    actions: list[ActionIdea]


@dataclass
class PageContext:
    run_id: str
    selection: Selection
    sources: list[str]
    low_volume_threshold: int
    general_praise_share: float = 0.0


def week_monday(run_id: str) -> date:
    year, week = run_id.split("-W")
    return date.fromisocalendar(int(year), int(week), 1)


def fmt_date(d: date | datetime, with_year: bool = True) -> str:
    return f"{d.day} {d:%b %Y}" if with_year else f"{d.day} {d:%b}"


def escape_md(text: str) -> str:
    """Quotes are shown verbatim; escape characters Markdown would interpret (EC-CMP-09)."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def word_count(markdown: str) -> int:
    """Words a reader sees: Markdown syntax removed, tokens with a letter or digit."""
    text = re.sub(r"[#>*_`|\\]", " ", markdown)
    return sum(1 for tok in text.split() if any(ch.isalnum() for ch in tok))


def _theme_stats(t: Theme) -> str:
    parts = [f"{t.share:.0%} of reviews"]
    if t.avg_rating is not None:
        parts.append(f"avg {t.avg_rating:.1f}★")
    if t.trend:
        parts.append(f"{t.trend} vs prior 2 weeks")
    return ", ".join(parts)


def render(ctx: PageContext, out: ComposeOutput) -> str:
    sel = ctx.selection
    labels = {t.id: t.label for t in sel.top_themes}
    summaries = {}
    for line in out.theme_lines:
        summaries.setdefault(line.theme_id, line.summary.strip())

    sources = " + ".join(SOURCE_NAMES.get(s, s) for s in ctx.sources) or "Google Play"
    window = ""
    if sel.window_start and sel.window_end:
        window = f" · {fmt_date(sel.window_start, False)} – {fmt_date(sel.window_end)}"
    lines = [
        f"# Groww Review Pulse — Week of {fmt_date(week_monday(ctx.run_id))}",
        "",
        f"*{sel.total_reviews:,} reviews{window} · {sources}*",
    ]
    if sel.total_reviews < ctx.low_volume_threshold:
        lines.append(f"\n⚠ Low volume: only {sel.total_reviews} reviews this period.")  # EC-CMP-10

    lines += ["", "## Top themes"]
    for k, t in enumerate(sel.top_themes, 1):
        summary = summaries.get(t.id, "")
        lines.append(f"{k}. **{t.label}** ({_theme_stats(t)}). {summary}".rstrip())

    lines += ["", "## What users said"]
    for q in sel.quotes:
        label = labels.get(q.theme_id) or q.theme_id.replace("_", " ").title()
        lines.append(f'> "{escape_md(q.text)}" — {q.rating}★, {label}')
        lines.append("")
    if lines[-1] == "":
        lines.pop()

    lines += ["", "## Action ideas"]
    for k, a in enumerate(out.actions, 1):
        label = labels.get(a.theme_id, a.theme_id)
        title = a.title.strip().rstrip(".")
        if title:
            lines.append(f"{k}. **{title}** ({label}): {a.detail.strip()}")
        else:
            lines.append(f"{k}. ({label}) {a.detail.strip()}")

    footer = []
    if sel.watchlist:
        footer.append(f"⚠ Watchlist: {sel.watchlist} reviews allege fraud, unauthorized "
                      "activity or lost money.")
    if ctx.general_praise_share:
        footer.append(f"{ctx.general_praise_share:.0%} of reviews were general praise.")
    if footer:
        lines += ["", " ".join(footer)]
    return "\n".join(lines) + "\n"


def empty_render(run_id: str, window: tuple[datetime, datetime] | None) -> str:
    """The short note for a week with no reviews (EC-CMP-11, only with --deliver-empty)."""
    span = f" between {fmt_date(window[0])} and {fmt_date(window[1])}" if window else ""
    return (f"# Groww Review Pulse — Week of {fmt_date(week_monday(run_id))}\n\n"
            f"No new reviews this period{span}.\n")


def budget(ctx: PageContext, max_words: int, n_actions: int, summary_max: int,
           action_max: int) -> tuple[int, int]:
    """Per-item word limits for the model, shrunk if the fixed page + quotes leave less room."""
    skeleton = ComposeOutput(
        theme_lines=[ThemeLine(theme_id=t.id, summary="") for t in ctx.selection.top_themes],
        actions=[ActionIdea(theme_id="", title="", detail="") for _ in range(n_actions)],
    )
    fixed = word_count(render(ctx, skeleton))
    room = max_words - fixed - 5  # small safety margin
    n_themes = len(ctx.selection.top_themes)
    want = n_themes * summary_max + n_actions * action_max
    if room >= want:
        return summary_max, action_max
    scale = max(room, 0) / want if want else 0
    return max(4, int(summary_max * scale)), max(6, int(action_max * scale))
