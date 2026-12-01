"""Stage 5-6: selection.json -> pulse.md + validation.json.

The model drafts the theme summaries and action ideas; code renders the page and runs
every gate. A failing draft is re-composed once with the failure reasons; a second
failure stops the run and keeps the draft as pulse_rejected.md (never delivered).
"""

from __future__ import annotations

import hashlib
import html
import random
from dataclasses import dataclass, field

from pulse.clean.pii import has_redaction
from pulse.compose.render import (
    ComposeOutput,
    PageContext,
    budget,
    empty_render,
    render,
    word_count,
)
from pulse.config import Settings
from pulse.llm import LLM
from pulse.models import LabeledReview, Selection, ThemeSet
from pulse.runs import RunFolder
from pulse.theme.common import load_prompt
from pulse.validate.checks import Check, failures, passed, run_checks, to_json

SYSTEM = "You write concise, factual product reports. Answer in the schema."


class ComposeError(RuntimeError):
    pass


def pulse_sha256(markdown: str) -> str:
    """Fingerprint of the validated pulse. Delivery refuses a pulse.md that no longer
    matches it, so nothing edited after validation is ever published (EC-PII-23)."""
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()


@dataclass
class ComposeResult:
    markdown: str
    checks: list[Check]
    attempts: int
    empty: bool = False
    feedback_history: list[list[str]] = field(default_factory=list)


def _evidence(labeled: list[LabeledReview], selection: Selection, per_theme: int) -> str:
    """A few real reviews per top theme so summaries describe what users actually say."""
    rng = random.Random(0)
    blocks = []
    for t in selection.top_themes:
        tone = "neg" if t.neg_share >= 0.5 else "pos"
        pool = [r for r in labeled if r.theme_id == t.id and r.sentiment == tone
                and not has_redaction(r.text_clean)]
        pool = rng.sample(pool, min(per_theme, len(pool)))
        trend = f", trend {t.trend}" if t.trend else ""
        lines = [f'<theme id="{t.id}" label="{html.escape(t.label)}" '
                 f'description="{html.escape(t.description)}"{trend}>']
        for r in pool:
            text = r.text_clean if len(r.text_clean) <= 300 else r.text_clean[:297] + "..."
            lines.append(f'  <review stars="{r.rating}">{html.escape(text)}</review>')
        lines.append("</theme>")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _sources(run: RunFolder) -> list[str]:
    if run.exists("ingest_summary"):
        per_source = run.read_json("ingest_summary").get("per_source") or {}
        return [s for s in ("play", "appstore", "csv") if per_source.get(s)]
    return ["play"]


def _no_reviews(run: RunFolder) -> bool:
    if run.exists("clean_summary"):
        return run.read_json("clean_summary").get("clean_reviews", 1) == 0
    return False


def compose_empty(settings: Settings, run: RunFolder) -> ComposeResult:
    window = None
    if run.exists("ingest_summary"):
        from datetime import datetime

        w = run.read_json("ingest_summary")["window"]
        window = (datetime.fromisoformat(w["start"]), datetime.fromisoformat(w["end"]))
    md = empty_render(run.run_id, window)
    checks = [Check("word_count", word_count(md) <= settings.pulse.max_words),
              Check("no_pii", not has_redaction(md))]
    run.write_text("pulse", md)
    run.write_json("validation", {**to_json(checks, 1), "empty_week": True,
                                  "pulse_sha256": pulse_sha256(md)})
    return ComposeResult(markdown=md, checks=checks, attempts=0, empty=True)


def run_compose(
    settings: Settings,
    run: RunFolder,
    llm: LLM | None = None,
    *,
    deliver_empty: bool | None = None,
) -> ComposeResult:
    pc = settings.pulse
    deliver_empty = pc.deliver_empty if deliver_empty is None else deliver_empty
    if _no_reviews(run):  # EC-CMP-11
        if deliver_empty:
            return compose_empty(settings, run)
        raise ComposeError("no reviews this period — nothing to compose "
                           "(use --deliver-empty to send a short 'no new reviews' note)")
    for stage in ("selection", "themes", "labeled"):
        if not run.exists(stage):
            raise ComposeError(f"{run.path(stage)} not found — run the earlier stages first")

    selection = run.read_json("selection", Selection)
    themes = run.read_json("themes", ThemeSet)
    labeled = run.read_jsonl("labeled", LabeledReview)
    ctx = PageContext(run_id=run.run_id, selection=selection, sources=_sources(run),
                      low_volume_threshold=pc.low_volume_threshold,
                      general_praise_share=themes.general_praise_share)
    summary_max, action_max = budget(ctx, pc.max_words, pc.actions, pc.summary_max_words,
                                     pc.action_max_words)
    llm = llm or LLM(settings.llm)
    quotes = "\n".join(f"- {q.text}" for q in selection.quotes) or "(none)"
    review_texts = [r.text_clean for r in labeled]

    feedback: list[str] = []
    history: list[list[str]] = []
    markdown, checks = "", []
    for attempt in range(1, pc.compose_attempts + 1):
        fb = ""
        if feedback:
            fb = ("## Your previous draft failed these checks; fix them\n"
                  + "\n".join(f"- {f}" for f in feedback))
        prompt = load_prompt(
            "compose.md",
            summary_max_words=str(summary_max),
            action_max_words=str(action_max),
            actions=str(pc.actions),
            themes=_evidence(labeled, selection, pc.evidence_per_theme),
            quotes=quotes,
            feedback=fb,
        )
        out = llm.structured(SYSTEM, prompt, ComposeOutput, effort=pc.compose_effort)
        markdown = render(ctx, out)
        checks = run_checks(markdown, out, selection, themes, review_texts, settings)
        validation = {**to_json(checks, attempt), "word_budget": {
            "summary_max_words": summary_max, "action_max_words": action_max},
            "pulse_sha256": pulse_sha256(markdown)}
        if passed(checks):
            run.write_text("pulse", markdown)
            run.write_json("validation", validation)
            return ComposeResult(markdown, checks, attempt, feedback_history=history)
        feedback = failures(checks)
        history.append(feedback)

    run.write_text("pulse_rejected", markdown)
    run.write_json("validation", validation)
    raise ComposeError("pulse failed validation after "
                       f"{pc.compose_attempts} attempt(s): " + "; ".join(feedback))
