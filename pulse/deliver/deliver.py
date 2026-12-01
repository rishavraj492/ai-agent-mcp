"""Stage 7: publish the validated pulse to Google Docs and create a Gmail draft, via MCP.

Order of safety checks — all before any MCP call:
1. pulse.md passed validation and has not changed since (SHA-256 match) (EC-PII-23)
2. the recipient is set and on delivery.allowed_recipients (EC-GML-02, EC-GML-03)
3. a Doc ID is configured and well-formed
4. the plain-text version still has no PII
Then, connected: every mapped tool exists and none is a send tool (EC-GML-01, EC-DOC-02).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pulse.clean.pii import find_pii, has_redaction
from pulse.compose.render import fmt_date, week_monday
from pulse.config import Env, McpConfig, Settings
from pulse.deliver.mcp_client import Connector, McpGateway, ToolOutcome
from pulse.deliver.state import DeliveryState, StepState, WeekState, load_state, save_state
from pulse.runs import RunFolder

DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_UNESCAPE = re.compile(r"\\([\\`*_\[\]<>#|])")
SEPARATOR = "─" * 32
REAUTH_HINT = ("Google rejected the MCP server's saved authorization. Re-authorize the server "
               "(`npm run auth -- --reset` in the mcp-server folder; for Vercel, re-upload "
               "GOOGLE_REFRESH_TOKEN and GOOGLE_GRANTED_SCOPES), then run deliver again.")


class DeliveryError(RuntimeError):
    pass


@dataclass
class StepReport:
    name: str           # "doc" | "draft"
    status: str         # done | skipped | failed | unknown
    detail: str = ""


@dataclass
class DeliveryResult:
    doc: StepReport
    draft: StepReport
    doc_url: str | None
    draft_id: str | None
    calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(s.status in ("done", "skipped") for s in (self.doc, self.draft))


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def to_plain_text(markdown: str) -> str:
    """Docs and the draft are plain text: drop Markdown markers, keep every word and
    every quote exactly (quotes were escaped for Markdown; unescaping restores them)."""
    out = []
    for line in markdown.splitlines():
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"^>\s?", "", line)
        line = line.replace("**", "")
        if line.startswith("*") and line.endswith("*") and len(line) > 1:
            line = line[1:-1]
        out.append(_UNESCAPE.sub(r"\1", line))
    return "\n".join(out).strip() + "\n"


def subject_for(settings: Settings, run_id: str) -> str:
    return f"{settings.delivery.subject_prefix} — Week of {fmt_date(week_monday(run_id))}"


def preflight(settings: Settings, env: Env, run: RunFolder) -> tuple[str, str, str]:
    """All checks that need no MCP call. Returns (markdown, plain text, recipient)."""
    if not run.exists("pulse") or not run.exists("validation"):
        raise DeliveryError("no validated pulse — run `python -m pulse compose` first")
    markdown = run.read_text("pulse")
    validation = run.read_json("validation")
    if not validation.get("passed"):
        raise DeliveryError("pulse.md did not pass validation; it will not be delivered")
    if validation.get("pulse_sha256") != sha256(markdown):
        raise DeliveryError("pulse.md changed after it was validated; re-run compose")

    to = (env.pulse_email_to or "").strip()
    allowed = {a.strip().lower() for a in settings.delivery.allowed_recipients}
    if not to:
        raise DeliveryError("PULSE_EMAIL_TO is not set (your own address or alias)")
    if to.lower() not in allowed:
        raise DeliveryError(f"{to} is not in delivery.allowed_recipients — the draft can only "
                            "be addressed to an allowed address")

    doc_id = settings.delivery.doc_id
    if not doc_id or not DOC_ID_RE.match(doc_id):
        raise DeliveryError("delivery.doc_id / PULSE_DOC_ID is missing or not a Doc ID (use the "
                            "part of the Doc's URL between /d/ and /edit)")

    text = to_plain_text(markdown)
    if find_pii(text) or has_redaction(text):
        raise DeliveryError("the plain-text pulse contains personal data; not delivering")
    return markdown, text, to


def _report(name: str, outcome: ToolOutcome) -> StepReport:
    if outcome.ok:
        return StepReport(name, "done")
    if outcome.uncertain:
        where = "the Doc" if name == "doc" else "Gmail Drafts"
        return StepReport(name, "unknown", f"OUTCOME_UNKNOWN: check {where} before re-running "
                                           "with --force (it was not retried)")
    detail = f"{outcome.code}: {outcome.message}"
    if outcome.code in ("AUTH_REVOKED", "AUTH_REQUIRED"):
        detail += f" — {REAUTH_HINT}"
    return StepReport(name, "failed", detail)


def _skip_reason(
    prev: StepState | None, same_pulse: bool, same_doc: bool, force: bool
) -> str | None:
    if force or prev is None:
        return None
    if prev.status == "unknown":
        return ("the previous attempt's outcome is unknown — check it, then re-run with --force "
                "if it is missing")
    if not same_doc:
        return None  # a different Doc than last time: it needs this week's section
    if prev.status == "done" and same_pulse:
        return "already delivered this week"
    if prev.status == "done":
        return ("already delivered an earlier version this week — re-run with --force to add "
                "the updated one")
    return None  # failed earlier: safe to try again


async def deliver_async(
    settings: Settings,
    env: Env,
    run: RunFolder,
    mcp_cfg: McpConfig,
    *,
    data_dir: Path,
    connector: Connector | None = None,
    force: bool = False,
    steps: frozenset[str] = frozenset({"doc", "draft"}),
) -> DeliveryResult:
    markdown, text, to = preflight(settings, env, run)
    doc_id = settings.delivery.doc_id
    assert doc_id is not None
    pulse_hash = sha256(markdown)
    state: DeliveryState = load_state(data_dir)
    week = state.weeks.get(run.run_id)
    same_pulse = bool(week and week.pulse_sha256 == pulse_hash)
    if week is None or not same_pulse:
        prev_doc, prev_draft = (week.doc, week.draft) if week else (None, None)
        week = WeekState(pulse_sha256=pulse_hash, doc=prev_doc, draft=prev_draft)
    state.weeks[run.run_id] = week

    gateway = McpGateway(mcp_cfg, settings.delivery.denied_tools, connector)
    doc_report = StepReport("doc", "skipped")
    draft_report = StepReport("draft", "skipped")
    async with gateway.session():
        # ---- Google Doc: append this week's section (EC-DOC-*)
        same_doc = bool(week.doc and week.doc.doc_id == doc_id)
        skip = _skip_reason(week.doc, same_pulse, same_doc, force)
        if "doc" not in steps:
            doc_report = StepReport("doc", "skipped", "not requested")
        elif skip:
            doc_report = StepReport("doc", "skipped", skip)
        else:
            updated = bool(week.doc and week.doc.status == "done")
            heading = "(Updated) " if updated else ""
            section = f"\n{SEPARATOR}\n{heading}{text}"
            outcome = await gateway.call("docs.append", {"documentId": doc_id, "text": section})
            doc_report = _report("doc", outcome)
            if outcome.ok:
                state.doc_url = outcome.data.get("url") or state.doc_url or \
                    f"https://docs.google.com/document/d/{doc_id}/edit"
            week.doc = StepState(status=doc_report.status, code=outcome.code, doc_id=doc_id)
            save_state(data_dir, state)

        # ---- Gmail draft (never sent) (EC-GML-*)
        skip = _skip_reason(week.draft, same_pulse, True, force)
        if "draft" not in steps:
            draft_report = StepReport("draft", "skipped", "not requested")
        elif skip:
            draft_report = StepReport("draft", "skipped", skip)
        else:
            doc_ok = (week.doc is not None and week.doc.status == "done"
                      and week.doc.doc_id == doc_id)
            if doc_ok and state.doc_url:
                footer = f"Full pulse (all weeks): {state.doc_url}"
            elif doc_report.status in ("failed", "unknown"):
                footer = "Doc update failed — see the run log (delivery.json)."  # EC-GML-04
            else:
                footer = "This week's pulse has not been added to the Google Doc yet."
            body = f"{text}\n{footer}\n"
            assert body.startswith(text)  # content lock: body = validated pulse + one line
            outcome = await gateway.call("gmail.create_draft", {
                "to": [to], "subject": subject_for(settings, run.run_id), "body": body})
            draft_report = _report("draft", outcome)
            week.draft = StepState(status=draft_report.status, code=outcome.code,
                                   draft_id=outcome.data.get("draftId"))
            save_state(data_dir, state)

    result = DeliveryResult(doc=doc_report, draft=draft_report, doc_url=state.doc_url,
                            draft_id=week.draft.draft_id if week.draft else None,
                            calls=gateway.calls)
    run.write_json("delivery", {
        "run_id": run.run_id,
        "doc": vars(doc_report), "draft": vars(draft_report),
        "doc_url": result.doc_url, "draft_id": result.draft_id,
        "calls": gateway.calls,  # tool names and status codes only, never content
    })
    return result


async def check_mcp_async(mcp_cfg: McpConfig, settings: Settings,
                          connector: Connector | None = None) -> list[str]:
    """Connect, list tools and validate the mapping; no writes (EC-DOC-01, EC-DOC-02)."""
    gateway = McpGateway(mcp_cfg, settings.delivery.denied_tools, connector)
    async with gateway.session():
        return gateway.available_tools
