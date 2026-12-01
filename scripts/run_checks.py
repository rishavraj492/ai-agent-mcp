"""Run the question bank against a real week's outputs and print a Markdown report.

    python scripts/run_checks.py                 # this week, local data/
    python scripts/run_checks.py --week 2026-W49 --live https://ai-agent-mcp-jade.vercel.app

Every answer is recomputed from the files (and, with --live, from the deployed site);
nothing is copied from earlier logs. Review text is never printed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pulse.clean.normalize import EMOJI_RE  # noqa: E402
from pulse.clean.pii import find_pii, has_redaction  # noqa: E402
from pulse.compose.render import word_count  # noqa: E402
from pulse.config import Env, load_settings  # noqa: E402
from pulse.deliver.deliver import DeliveryError, preflight  # noqa: E402
from pulse.deliver.mcp_client import is_denied  # noqa: E402
from pulse.models import (  # noqa: E402
    RESERVED_BUCKETS,
    CleanReview,
    LabeledReview,
    RawReview,
    Selection,
    Taxonomy,
    ThemeSet,
)
from pulse.runs import RunFolder, run_id_for  # noqa: E402
from pulse.select.rank import rank_themes  # noqa: E402

RAW_FIELDS = set(RawReview.model_fields)
rows: list[tuple[str, str, str, str, bool]] = []  # id, group, question, observed, ok


def check(qid: str, group: str, question: str, ok: bool, observed: str) -> None:
    rows.append((qid, group, question, observed, bool(ok)))


def offline(data: Path, week: str) -> None:
    run = RunFolder(data, week)
    raw_lines = run.read_text("raw").splitlines()
    raw_keys = set().union(*(json.loads(line).keys() for line in raw_lines if line.strip()))
    ingest = run.read_json("ingest_summary")
    clean = run.read_jsonl("clean", CleanReview)
    labeled = run.read_jsonl("labeled", LabeledReview)
    themes = run.read_json("themes", ThemeSet)
    tax = Taxonomy.model_validate_json((data / "taxonomy.json").read_text(encoding="utf-8"))
    sel = run.read_json("selection", Selection)
    pulse = run.read_text("pulse")
    validation = run.read_json("validation")
    settings = load_settings(env=Env())

    # ---- C1 public reviews only, no reviewer identifiers
    weeks = sorted(ingest["per_week"])
    check("Q01", "C1 Public data", "Do reviews cover the last 8–12 weeks?",
          8 <= len(weeks) <= 12,
          f"{len(raw_lines):,} raw reviews across {len(weeks)} ISO weeks "
          f"({weeks[0]}–{weeks[-1]}); min {min(ingest['per_week'].values())}/week")
    check("Q02", "C1 Public data", "Are reviewer identifiers absent from stored data?",
          raw_keys <= RAW_FIELDS and not raw_keys & {"userName", "userImage", "author"},
          f"stored fields: {', '.join(sorted(raw_keys))}")
    check("Q03", "C1 Public data", "Are sources public stores only (no logged-in scraping)?",
          set(ingest["per_source"]) <= {"play", "appstore", "csv"},
          f"sources: {ingest['per_source']}")

    # ---- cleaning
    short = sum(1 for r in clean if len(r.text_clean.split()) < settings.clean.min_words)
    emoji = sum(1 for r in clean if EMOJI_RE.search(r.text_clean))
    non_en = sum(1 for r in clean if r.lang != "en")
    check("Q04", "Cleaning", "Are cleaned reviews English, ≥5 words and emoji-free?",
          short == emoji == non_en == 0,
          f"{len(clean):,} cleaned reviews; <5 words: {short}, with emoji: {emoji}, "
          f"non-English: {non_en}")

    # ---- C2 themes
    n_themes = len(themes.themes)
    check("Q05", "C2 Themes", "Are there at most 5 themes?",
          n_themes <= 5 and len(tax.themes) <= 5,
          f"{n_themes} themes: " + "; ".join(f"{t.label} {t.share:.1%}" for t in themes.themes))
    total = sum(t.share for t in themes.themes) + themes.general_praise_share + themes.other_share
    check("Q06", "C2 Themes", "Do themes + general praise + other cover 100% of reviews?",
          abs(total - 1) < 0.01,
          f"{total:.1%} (general praise {themes.general_praise_share:.1%}, "
          f"other {themes.other_share:.1%})")
    check("Q07", "C2 Themes", "Is 'other' at most 15%?", themes.other_share <= 0.15,
          f"other = {themes.other_share:.1%}")
    expected_top = [t.id for t in rank_themes(themes.themes,
                                              settings.selection.min_theme_count)[:3]]
    got_top = [t.id for t in sel.top_themes]
    check("Q08", "C2 Themes", "Is the top 3 the ranking share × (0.5 + negative share)?",
          got_top == expected_top, f"top 3: {', '.join(got_top)}")
    check("Q09", "C2 Themes", "Are 'general praise' and 'other' kept out of the top 3?",
          not set(got_top) & set(RESERVED_BUCKETS), "neither appears in the top 3")
    labelled_all = len(labeled) == len(clean) and {r.idx for r in labeled} == {r.idx
                                                                             for r in clean}
    check("Q10", "C2 Themes", "Is every cleaned review labelled exactly once?", labelled_all,
          f"{len(labeled):,} labelled of {len(clean):,}; unclassified "
          f"{sum(r.unclassified for r in labeled)}")

    # ---- quotes
    texts = [r.text_clean for r in clean]
    verbatim = [any(q.text in t for t in texts) for q in sel.quotes]
    sources = [next(i for i, t in enumerate(texts) if q.text in t) for q in sel.quotes]
    lens = [len(q.text.split()) for q in sel.quotes]
    check("Q11", "C4 Privacy & fidelity", "Are all 3 quotes verbatim slices of real reviews?",
          len(sel.quotes) == 3 and all(verbatim), f"{sum(verbatim)}/3 found word for word")
    check("Q12", "C3 Length", "Are quotes from 3 different reviews, ≤40 words each, ≤90 total?",
          len(set(sources)) == 3 and max(lens) <= 40 and sum(lens) <= 90,
          f"quote lengths {lens} = {sum(lens)} words")

    # ---- C3 length + structure
    words = word_count(pulse)
    check("Q13", "C3 Length", "Is the pulse at most 250 words?", words <= 250,
          f"{words} words")
    n_theme_lines = len(re.findall(r"(?m)^\d+\. \*\*", pulse.split("## What users said")[0]))
    n_quotes = len(re.findall(r'(?m)^> "', pulse))
    n_actions = len(re.findall(r"(?m)^\d+\. ", pulse.split("## Action ideas")[1]))
    check("Q14", "C3 Length", "Does the pulse have 3 themes, 3 quotes and 3 actions?",
          (n_theme_lines, n_quotes, n_actions) == (3, 3, 3),
          f"{n_theme_lines} themes, {n_quotes} quotes, {n_actions} actions")
    v = {c["name"]: c["ok"] for c in validation["checks"]}
    check("Q15", "C3 Length", "Did every validation gate pass (numbers from data, grounding)?",
          validation["passed"] and all(v.values()),
          f"{sum(v.values())}/{len(v)} gates passed on attempt {validation['attempt']}")

    # ---- C4 privacy
    pii_clean = sum(len(find_pii(r.text_clean)) for r in clean)
    pii_pulse = find_pii(pulse)
    check("Q16", "C4 Privacy & fidelity", "Is there any personal data in cleaned reviews?",
          pii_clean == 0, f"{pii_clean} matches in {len(clean):,} reviews")
    check("Q17", "C4 Privacy & fidelity", "Is the pulse free of personal data and redactions?",
          not pii_pulse and not has_redaction(pulse),
          f"{len(pii_pulse)} PII matches; redaction tokens: {has_redaction(pulse)}")
    sha_ok = validation.get("pulse_sha256") == hashlib.sha256(pulse.encode()).hexdigest()
    check("Q18", "C4 Privacy & fidelity", "Is pulse.md unchanged since it was validated?",
          sha_ok, "SHA-256 matches validation.json" if sha_ok else "SHA-256 mismatch")

    # ---- delivery safety
    denied = settings.delivery.denied_tools
    check("Q19", "Delivery", "Can the agent ever call a send-email tool?",
          is_denied("gmail_send_email", denied) and is_denied("send_anything", denied)
          and not is_denied("gmail_create_draft", denied),
          "gmail_send_email and any *send* tool refused; gmail_create_draft allowed")
    s2 = load_settings(env=Env())
    s2.delivery.allowed_recipients = ["owner@example.com"]
    s2.delivery.doc_id = "1" * 30
    try:
        preflight(s2, Env(pulse_email_to="someone@else.example"), run)
        blocked = False
    except DeliveryError:
        blocked = True
    check("Q20", "Delivery", "Is a draft to a non-allowed address refused before any MCP call?",
          blocked, "refused by preflight (no connection made)")


def live(base: str) -> None:
    import httpx

    base = base.rstrip("/")
    with httpx.Client(timeout=30) as c:
        h = c.get(f"{base}/healthz")
        check("L1", "Deploy", "Is the backend up behind the Vercel page?",
              h.status_code == 200, f"/healthz → HTTP {h.status_code}")
        r = c.get(f"{base}/api/runs")
        check("L2", "Deploy", "Is the API closed without login?", r.status_code == 401,
              f"/api/runs → HTTP {r.status_code}")
        o = c.post(f"{base}/api/login", json={"password": "x"},
                   headers={"Origin": "https://evil.example"})
        check("L3", "Deploy", "Are requests from other sites refused?", o.status_code == 403,
              f"login from another origin → HTTP {o.status_code}")
        a = c.post(f"{base}/api/admin/run")
        check("L4", "Deploy", "Is the run trigger closed without the admin token?",
              a.status_code == 401, f"/api/admin/run → HTTP {a.status_code}")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--week", default=run_id_for())
    p.add_argument("--data", default="data")
    p.add_argument("--live", help="deployed page URL, e.g. https://ai-agent-mcp-jade.vercel.app")
    args = p.parse_args()
    offline(Path(args.data), args.week)
    if args.live:
        live(args.live)
    print(f"| ID | Check | Question | Observed ({args.week}) | Result |")
    print("| --- | --- | --- | --- | --- |")
    for qid, group, q, obs, ok in rows:
        print(f"| {qid} | {group} | {q} | {obs} | {'**Pass**' if ok else '**Fail**'} |")
    passed = sum(ok for *_, ok in rows)
    print(f"\n**{passed}/{len(rows)} passed.**")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
