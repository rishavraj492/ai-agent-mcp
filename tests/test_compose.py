"""Phase 5 tests: rendering, every validation gate, re-compose, empty week (no network)."""

from datetime import UTC, datetime, timedelta

import pytest

from pulse.compose.render import (
    ActionIdea,
    ComposeOutput,
    PageContext,
    ThemeLine,
    budget,
    escape_md,
    render,
    word_count,
)
from pulse.compose.runner import ComposeError, run_compose
from pulse.config import Settings
from pulse.llm import Usage
from pulse.models import LabeledReview, Quote, Selection, Theme, ThemeSet
from pulse.runs import RunFolder
from pulse.validate.checks import passed, run_checks

START = datetime(2026, 9, 21, 12, tzinfo=UTC)
END = datetime(2026, 11, 30, 12, tzinfo=UTC)

REVIEWS = [
    "brokerage charges are too high compared to other brokers for f&o trades",
    "withdrawal pending for 5 days and support is not replying at all",
    "app crashes every morning at 9:15 when the market opens",
    "good app but the charges on every f&o order are just too much",
]


def themes_fixture():
    return [
        Theme(id="charges", label="Charges & brokerage", count=300, share=0.17,
              avg_rating=2.1, neg_share=0.82, trend="+12%"),
        Theme(id="money", label="Money movement", count=220, share=0.12, avg_rating=1.6,
              neg_share=0.9),
        Theme(id="reliability", label="App reliability", count=250, share=0.14,
              avg_rating=2.0, neg_share=0.85),
    ]


def selection_fixture(quotes=None, total=1796, watchlist=12):
    return Selection(
        top_themes=themes_fixture(),
        quotes=quotes if quotes is not None else [
            Quote(text=REVIEWS[0], theme_id="charges", rating=1, week="2026-W47"),
            Quote(text=REVIEWS[1], theme_id="money", rating=1, week="2026-W48"),
            Quote(text=REVIEWS[2], theme_id="reliability", rating=2, week="2026-W46"),
        ],
        watchlist=watchlist, total_reviews=total, window_start=START, window_end=END,
    )


def themeset_fixture():
    return ThemeSet(window_start=START, window_end=END, total_reviews=1796,
                    themes=themes_fixture(), general_praise_count=700,
                    general_praise_share=0.39, other_count=100, other_share=0.06, watchlist=12)


def good_output(**over):
    out = ComposeOutput(
        theme_lines=[
            ThemeLine(theme_id="charges", summary="F&O traders say per-order charges feel "
                      "high and unclear."),
            ThemeLine(theme_id="money", summary="Withdrawals and deposits stay pending for "
                      "days with no update."),
            ThemeLine(theme_id="reliability", summary="Crashes and freezes hit right at "
                      "market open."),
        ],
        actions=[
            ActionIdea(theme_id="charges", title="Show charges before order confirm",
                       detail="Add a per-order brokerage and fee breakdown on the order screen."),
            ActionIdea(theme_id="money", title="Withdrawal status tracker",
                       detail="Show expected credit date and live status for every "
                       "withdrawal."),
            ActionIdea(theme_id="reliability", title="Market-open load test",
                       detail="Run 9:15 peak load tests before each release and alert on "
                       "crash spikes."),
        ],
    )
    for k, v in over.items():
        setattr(out, k, v)
    return out


def ctx(sel=None, sources=("play",), threshold=50):
    return PageContext(run_id="2026-W49", selection=sel or selection_fixture(),
                       sources=list(sources), low_volume_threshold=threshold,
                       general_praise_share=0.39)


def checks_for(out, sel=None, themes=None, texts=REVIEWS):
    sel = sel or selection_fixture()
    md = render(ctx(sel), out)
    return md, run_checks(md, out, sel, themes or themeset_fixture(), list(texts), Settings())


def by_name(checks):
    return {c.name: c for c in checks}


# ------------------------------------------------------------------------ render
GOLDEN = """\
# Groww Review Pulse — Week of 30 Nov 2026

*1,796 reviews · 21 Sep – 30 Nov 2026 · Google Play*

## Top themes
1. **Charges & brokerage** (17% of reviews, avg 2.1★, +12% vs prior 2 weeks). F&O traders say per-order charges feel high and unclear.
2. **Money movement** (12% of reviews, avg 1.6★). Withdrawals and deposits stay pending for days with no update.
3. **App reliability** (14% of reviews, avg 2.0★). Crashes and freezes hit right at market open.

## What users said
> "brokerage charges are too high compared to other brokers for f&o trades" — 1★, Charges & brokerage

> "withdrawal pending for 5 days and support is not replying at all" — 1★, Money movement

> "app crashes every morning at 9:15 when the market opens" — 2★, App reliability

## Action ideas
1. **Show charges before order confirm** (Charges & brokerage): Add a per-order brokerage and fee breakdown on the order screen.
2. **Withdrawal status tracker** (Money movement): Show expected credit date and live status for every withdrawal.
3. **Market-open load test** (App reliability): Run 9:15 peak load tests before each release and alert on crash spikes.

⚠ Watchlist: 12 reviews allege fraud, unauthorized activity or lost money. 39% of reviews were general praise.
"""  # noqa: E501


def test_golden_render():
    md = render(ctx(), good_output())
    assert md == GOLDEN
    assert word_count(md) <= 250


def test_good_output_passes_all_gates():
    md, checks = checks_for(good_output())
    assert passed(checks), [c for c in checks if not c.ok]
    assert all(c.ok for c in checks)


def test_EC_CMP_10_low_volume_banner():
    md = render(ctx(selection_fixture(total=30)), good_output())
    assert "⚠ Low volume: only 30 reviews" in md


def test_sources_listed():
    assert "Google Play + App Store" in render(ctx(sources=("play", "appstore")), good_output())


def test_EC_CMP_09_markdown_in_quote_escaped_and_still_verbatim():
    text = "charges are *very* high_ish on every f&o order now"
    sel = selection_fixture(quotes=[Quote(text=text, theme_id="charges", rating=1,
                                          week="2026-W48")])
    md, checks = checks_for(good_output(), sel=sel, texts=[text])
    assert escape_md(text) in md and by_name(checks)["quote_fidelity"].ok


def test_word_count_ignores_markdown():
    assert word_count("## **Bold** > *it* | ok") == 3


# -------------------------------------------------------------------- the gates
def test_EC_CMP_01_word_count_gate():
    long = " ".join(["word"] * 60)
    out = good_output(theme_lines=[ThemeLine(theme_id=t, summary=long)
                                   for t in ("charges", "money", "reliability")])
    _, checks = checks_for(out)
    assert not by_name(checks)["word_count"].ok and not passed(checks)


def test_EC_CMP_04_structure_gate():
    out = good_output()
    out.actions = out.actions[:2]
    _, checks = checks_for(out)
    assert "2 actions" in by_name(checks)["structure"].detail

    out = good_output()
    out.theme_lines = out.theme_lines[:2]
    _, checks = checks_for(out)
    assert "no summary for themes ['reliability']" in by_name(checks)["structure"].detail


def test_theme_cap_gate():
    big = ThemeSet.model_construct(**themeset_fixture().model_dump())
    big.themes = themes_fixture() * 2
    _, checks = checks_for(good_output(), themes=big)
    assert not by_name(checks)["theme_cap"].ok


def test_EC_CMP_03_quote_not_verbatim_fails():
    _, checks = checks_for(good_output(), texts=["something else entirely"])
    assert not by_name(checks)["quote_fidelity"].ok


def test_EC_CMP_03_model_text_with_quoted_passage_fails():
    out = good_output()
    out.theme_lines[0].summary = 'Users say "charges are way too high" every day.'
    _, checks = checks_for(out)
    assert "quoted passages" in by_name(checks)["quote_fidelity"].detail


def test_quote_budget_gate():
    long = " ".join(["slow"] * 45)
    sel = selection_fixture(quotes=[Quote(text=long, theme_id="charges", rating=1,
                                          week="2026-W48")])
    _, checks = checks_for(good_output(), sel=sel, texts=[long])
    assert not by_name(checks)["quote_budget"].ok


@pytest.mark.parametrize("summary,ok", [
    ("About 45% of users are angry about charges.", False),   # invented share
    ("Over 900 reviews mention hidden charges.", False),       # invented count
    ("Rated 4.5 stars by traders despite charges.", False),    # invented rating
    ("17% of reviews raise charges, mostly F&O traders.", True),  # matches share
    ("Withdrawals stuck for 5 days with no update.", True),    # user-reported duration
])
def test_EC_CMP_07_numbers_gate(summary, ok):
    out = good_output()
    out.theme_lines[0].summary = summary
    _, checks = checks_for(out)
    assert by_name(checks)["numbers_match_data"].ok is ok


def test_EC_PII_21_pii_in_model_text_fails():
    out = good_output()
    out.actions[0].detail = "Call the user back on 9876543210 today."
    _, checks = checks_for(out)
    assert not by_name(checks)["no_pii"].ok


def test_action_must_be_tied_to_top_theme():
    out = good_output()
    out.actions[2].theme_id = "ipo"
    _, checks = checks_for(out)
    assert not by_name(checks)["actions_grounded"].ok


def test_EC_CMP_06_vague_action_is_soft_warning():
    out = good_output()
    out.actions[0].detail = "Improve the app for traders."
    _, checks = checks_for(out)
    assert not by_name(checks)["actions_concrete"].ok and passed(checks)


# ---------------------------------------------------------------------- budget
def test_budget_shrinks_when_quotes_are_long():
    q = " ".join(["word"] * 30)
    sel = selection_fixture(quotes=[Quote(text=q, theme_id=t, rating=1, week="2026-W48")
                                    for t in ("charges", "money", "reliability")])
    full = budget(ctx(), 250, 3, 14, 22)
    tight = budget(ctx(sel), 250, 3, 14, 22)
    assert full == (14, 22) and tight[0] < 14 and tight[1] < 22


# ---------------------------------------------------------------------- runner
class ComposeLLM:
    def __init__(self, outputs):
        self.outputs, self.prompts = list(outputs), []
        self.usage = Usage()

    def structured(self, system, prompt, schema, **kw):
        self.prompts.append(prompt)
        return self.outputs.pop(0)


def write_run(tmp_path, clean_count=4):
    run = RunFolder(tmp_path, "2026-W49").ensure()
    run.write_json("selection", selection_fixture())
    run.write_json("themes", themeset_fixture())
    run.write_json("clean_summary", {"clean_reviews": clean_count})
    run.write_json("ingest_summary", {"per_source": {"play": 4},
                                      "window": {"start": START.isoformat(),
                                                 "end": END.isoformat()}})
    run.write_jsonl("labeled", [
        LabeledReview(idx=i, source="play", rating=1, text_clean=t, date=END - timedelta(days=2),
                      theme_id=tid, sentiment="neg")
        for i, (t, tid) in enumerate(zip(REVIEWS, ["charges", "money", "reliability", "charges"],
                                         strict=True))
    ])
    return run


def test_run_compose_writes_pulse_and_validation(tmp_path):
    run = write_run(tmp_path)
    llm = ComposeLLM([good_output()])
    res = run_compose(Settings(), run, llm)
    assert res.attempts == 1 and run.read_text("pulse") == res.markdown
    v = run.read_json("validation")
    assert v["passed"] and all(c["ok"] for c in v["checks"])
    prompt = llm.prompts[0]
    assert '<theme id="charges"' in prompt and "<review stars=" in prompt
    assert "previous draft failed" not in prompt


def test_overlong_draft_recomposed_then_accepted(tmp_path):
    run = write_run(tmp_path)
    long = good_output(theme_lines=[ThemeLine(theme_id=t, summary=" ".join(["word"] * 60))
                                    for t in ("charges", "money", "reliability")])
    llm = ComposeLLM([long, good_output()])
    res = run_compose(Settings(), run, llm)
    assert res.attempts == 2 and "word_count" in res.feedback_history[0][0]
    assert "previous draft failed" in llm.prompts[1] and "word_count" in llm.prompts[1]


def test_overlong_twice_rejected_and_not_written(tmp_path):
    run = write_run(tmp_path)
    long = good_output(theme_lines=[ThemeLine(theme_id=t, summary=" ".join(["word"] * 60))
                                    for t in ("charges", "money", "reliability")])
    with pytest.raises(ComposeError, match="word_count"):
        run_compose(Settings(), run, ComposeLLM([long, long]))
    assert not run.exists("pulse") and run.exists("pulse_rejected")
    assert run.read_json("validation")["passed"] is False


def test_EC_CMP_11_empty_week(tmp_path):
    run = RunFolder(tmp_path, "2026-W49").ensure()
    run.write_json("clean_summary", {"clean_reviews": 0})
    with pytest.raises(ComposeError, match="--deliver-empty"):
        run_compose(Settings(), run, ComposeLLM([]))
    res = run_compose(Settings(), run, ComposeLLM([]), deliver_empty=True)
    assert res.empty and "No new reviews this period" in run.read_text("pulse")


def test_missing_selection_is_clear_error(tmp_path):
    with pytest.raises(ComposeError, match="earlier stages"):
        run_compose(Settings(), RunFolder(tmp_path, "x").ensure(), ComposeLLM([]))


def test_action_without_title_still_renders_and_passes():
    out = good_output()
    out.actions[1].title = ""
    md, checks = checks_for(out)
    assert "2. (Money movement) Show expected credit date" in md
    assert passed(checks)
