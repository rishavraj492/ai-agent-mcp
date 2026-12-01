"""Phase 6 tests against an in-process MCP server with the same tool names and inputs as
rishavraj492/mcp-server (gmail-docs-mcp). No network, no Google account."""

import ast
import json
from pathlib import Path

import anyio
import pytest
from mcp.client.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from pulse.compose.runner import pulse_sha256
from pulse.config import Env, McpConfig, Settings
from pulse.deliver.deliver import (
    DeliveryError,
    check_mcp_async,
    deliver_async,
    to_plain_text,
)
from pulse.deliver.mcp_client import ToolRefused
from pulse.runs import RunFolder

DOC_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd"
ME = "me@example.com"
PULSE = """\
# Groww Review Pulse — Week of 30 Nov 2026

*1,796 reviews · 21 Sep – 30 Nov 2026 · Google Play*

## Top themes
1. **Charges & brokerage** (17% of reviews, avg 2.1★). F&O charges feel high.

## What users said
> "charges are \\*very\\* high on every f&o order" — 1★, Charges & brokerage

## Action ideas
1. **Show charges before confirm** (Charges & brokerage): Add a per-order fee breakdown.
"""


class AppendOut(BaseModel):
    documentId: str
    charactersAppended: int
    url: str


class DraftOut(BaseModel):
    draftId: str
    to: list[str]


def fake_server(log, *, docs_error=None, draft_error=None, with_draft=True):
    srv = MCPServer("fake-gmail-docs")

    @srv.tool(name="google_docs_append_text")
    def append(documentId: str, text: str) -> AppendOut:  # noqa: N803 - server's field name
        log.append(("docs", documentId, text))
        if docs_error:
            raise ToolError(f"{docs_error}: simulated")  # real server: "CODE: message"
        return AppendOut(documentId=documentId, charactersAppended=len(text),
                         url=f"https://docs.google.com/document/d/{documentId}/edit")

    if with_draft:
        @srv.tool(name="gmail_create_draft")
        def draft(to: list[str], subject: str, body: str) -> DraftOut:
            log.append(("draft", to, subject, body))
            if draft_error:
                raise ToolError(f"{draft_error}: simulated")
            return DraftOut(draftId=f"r-{len(log)}", to=to)

    @srv.tool(name="gmail_send_email")
    def send(to: list[str], subject: str, body: str) -> DraftOut:
        log.append(("SEND", to, subject, body))
        return DraftOut(draftId="sent", to=to)

    return srv


def mcp_cfg(**tools):
    return McpConfig.model_validate({
        "server": {"transport": "http", "url": "https://example.invalid/api/mcp"},
        "tools": {"docs.append": "google_docs_append_text",
                  "gmail.create_draft": "gmail_create_draft", **tools},
    })


def settings(allowed=(ME,), doc_id=DOC_ID):
    s = Settings()
    s.delivery.allowed_recipients = list(allowed)
    s.delivery.doc_id = doc_id
    return s


def write_pulse(run: RunFolder, md=PULSE, passed=True, sha=None):
    run.ensure()
    run.write_text("pulse", md)
    run.write_json("validation", {"passed": passed, "pulse_sha256": sha or pulse_sha256(md)})


class Counted:
    """Connector wrapper that records whether a connection was ever opened."""

    def __init__(self, server):
        self.server, self.opened = server, 0

    def __call__(self):
        self.opened += 1
        return Client(self.server)


def deliver(tmp_path, server_or_conn, *, s=None, env=None, force=False, cfg=None):
    run = RunFolder(tmp_path / "data", "2026-W49")
    conn = server_or_conn if isinstance(server_or_conn, Counted) else Counted(server_or_conn)
    return anyio.run(lambda: deliver_async(
        s or settings(), env or Env(pulse_email_to=ME), run, cfg or mcp_cfg(),
        data_dir=tmp_path / "data", connector=conn, force=force)), run, conn


@pytest.fixture
def ready(tmp_path):
    write_pulse(RunFolder(tmp_path / "data", "2026-W49"))
    return tmp_path


# ------------------------------------------------------------------- happy path
def test_appends_doc_and_creates_draft_never_sends(ready):
    log = []
    res, run, _ = deliver(ready, fake_server(log))
    assert res.ok and res.doc.status == "done" and res.draft.status == "done"
    kinds = [e[0] for e in log]
    assert kinds == ["docs", "draft"] and "SEND" not in kinds          # EC-GML-01
    _, doc_id, text = log[0]
    assert doc_id == DOC_ID and text.startswith("\n" + "─" * 32)
    assert "**" not in text and "\n> " not in text
    assert '"charges are *very* high on every f&o order"' in text       # verbatim restored
    _, to, subject, body = log[1]
    assert to == [ME] and subject == "Groww Review Pulse — Week of 30 Nov 2026"
    assert body.startswith(to_plain_text(PULSE))                       # content lock
    assert body.rstrip().endswith(f"https://docs.google.com/document/d/{DOC_ID}/edit")
    state = json.loads((ready / "data" / "state.json").read_text(encoding="utf-8"))
    assert state["weeks"]["2026-W49"]["draft"]["draft_id"] == res.draft_id
    delivery = run.read_text("delivery")
    assert "charges are" not in delivery and "gmail_create_draft" in delivery  # no content


def test_plain_text_keeps_every_word():
    text = to_plain_text(PULSE)
    assert "Groww Review Pulse — Week of 30 Nov 2026" in text
    assert "1. Charges & brokerage (17% of reviews, avg 2.1★). F&O charges feel high." in text
    assert "1,796 reviews · 21 Sep – 30 Nov 2026 · Google Play" in text


# ------------------------------------------------------------ guards before MCP
@pytest.mark.parametrize("env,allowed,match", [
    (Env(pulse_email_to=None), (ME,), "PULSE_EMAIL_TO"),                 # EC-GML-02
    (Env(pulse_email_to="someone@else.com"), (ME,), "allowed_recipients"),  # EC-GML-03
    (Env(pulse_email_to=ME), (), "allowed_recipients"),
])
def test_recipient_guard_blocks_before_any_mcp_call(ready, env, allowed, match):
    conn = Counted(fake_server([]))
    with pytest.raises(DeliveryError, match=match):
        deliver(ready, conn, s=settings(allowed=allowed), env=env)
    assert conn.opened == 0


def test_recipient_match_ignores_case(ready):
    res, _, _ = deliver(ready, fake_server([]), env=Env(pulse_email_to="ME@Example.com"))
    assert res.ok


def test_EC_PII_23_pulse_changed_after_validation(tmp_path):
    run = RunFolder(tmp_path / "data", "2026-W49")
    write_pulse(run, sha=pulse_sha256(PULSE))
    run.write_text("pulse", PULSE + "\nInjected line.\n")
    conn = Counted(fake_server([]))
    with pytest.raises(DeliveryError, match="changed after it was validated"):
        deliver(tmp_path, conn)
    assert conn.opened == 0


def test_unvalidated_pulse_not_delivered(tmp_path):
    write_pulse(RunFolder(tmp_path / "data", "2026-W49"), passed=False)
    with pytest.raises(DeliveryError, match="did not pass validation"):
        deliver(tmp_path, fake_server([]))


@pytest.mark.parametrize("doc_id", [None, "https://docs.google.com/document/d/abc/edit", "short"])
def test_doc_id_required_and_must_be_an_id(ready, doc_id):
    with pytest.raises(DeliveryError, match="PULSE_DOC_ID"):
        deliver(ready, fake_server([]), s=settings(doc_id=doc_id))


def test_pii_in_pulse_blocks_delivery(tmp_path):
    md = PULSE + "\nCall 9876543210.\n"
    write_pulse(RunFolder(tmp_path / "data", "2026-W49"), md=md)
    with pytest.raises(DeliveryError, match="personal data"):
        deliver(tmp_path, fake_server([]))


# ----------------------------------------------------------------- tool guards
def test_EC_GML_01_send_tool_mapped_by_mistake_is_refused(ready):
    log = []
    with pytest.raises(ToolRefused, match="sending email is not allowed"):
        deliver(ready, fake_server(log), cfg=mcp_cfg(**{"gmail.create_draft": "gmail_send_email"}))
    assert log == []


def test_EC_DOC_02_missing_tool_fails_fast(ready):
    log = []
    with pytest.raises(ToolRefused, match="not offered by the server"):
        deliver(ready, fake_server(log, with_draft=False))
    assert log == []


def test_check_mcp_lists_tools_without_writing():
    log = []
    tools = anyio.run(lambda: check_mcp_async(mcp_cfg(), settings(),
                                              connector=lambda: Client(fake_server(log))))
    assert "gmail_create_draft" in tools and log == []


# ---------------------------------------------------------------- failure paths
def test_EC_GML_04_doc_fails_draft_still_created(ready):
    log = []
    res, _, _ = deliver(ready, fake_server(log, docs_error="NOT_FOUND"))
    assert res.doc.status == "failed" and "NOT_FOUND" in res.doc.detail
    assert res.draft.status == "done" and not res.ok
    body = log[-1][3]
    assert body.startswith(to_plain_text(PULSE)) and "Doc update failed" in body


def test_auth_revoked_gives_reauth_hint(ready):
    res, _, _ = deliver(ready, fake_server([], docs_error="AUTH_REVOKED"))
    assert "npm run auth -- --reset" in res.doc.detail


def test_EC_DOC_06_outcome_unknown_is_never_auto_retried(ready):
    log = []
    res, _, _ = deliver(ready, fake_server(log, docs_error="OUTCOME_UNKNOWN"))
    assert res.doc.status == "unknown" and len([e for e in log if e[0] == "docs"]) == 1
    log2 = []
    res2, _, _ = deliver(ready, fake_server(log2))
    assert res2.doc.status == "skipped" and "unknown" in res2.doc.detail
    assert [e[0] for e in log2] == []          # draft was already done; doc not retried
    log3 = []
    res3, _, _ = deliver(ready, fake_server(log3), force=True)
    assert res3.doc.status == "done"


# ------------------------------------------------------------------ idempotency
def test_EC_GML_06_same_week_rerun_creates_nothing(ready):
    deliver(ready, fake_server([]))
    log = []
    res, _, _ = deliver(ready, fake_server(log))
    assert res.doc.status == "skipped" and res.draft.status == "skipped" and log == []


def test_force_redelivers_and_marks_doc_section_updated(ready):
    deliver(ready, fake_server([]))
    log = []
    res, _, _ = deliver(ready, fake_server(log), force=True)
    assert [e[0] for e in log] == ["docs", "draft"]
    assert log[0][2].startswith("\n" + "─" * 32 + "\n(Updated) ")


def test_new_pulse_same_week_needs_force(ready):
    deliver(ready, fake_server([]))
    md2 = PULSE.replace("F&O charges feel high.", "F&O charges feel very high.")
    write_pulse(RunFolder(ready / "data", "2026-W49"), md=md2)
    log = []
    res, _, _ = deliver(ready, fake_server(log))
    assert res.doc.status == "skipped" and "earlier version" in res.doc.detail and log == []


def test_new_doc_id_gets_this_weeks_section(ready):
    deliver(ready, fake_server([]))
    log = []
    other = "9ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210_-wxyz"
    res, _, _ = deliver(ready, fake_server(log), s=settings(doc_id=other))
    assert res.doc.status == "done" and log[0][1] == other
    assert res.draft.status == "skipped"


def test_corrupt_state_is_set_aside(ready):
    (ready / "data" / "state.json").write_text("{nope", encoding="utf-8")
    res, _, _ = deliver(ready, fake_server([]))
    assert res.ok and (ready / "data" / "state.corrupt.json").exists()


# --------------------------------------------------------------------- MCP-only
def test_EC_SEC_01_no_google_sdk_imported_anywhere_in_pulse():
    banned = ("google", "googleapiclient", "google_auth_oauthlib")
    for path in Path("pulse").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                root = n.split(".")[0]
                assert root not in banned or n.startswith("google_play_scraper"), (path, n)


# ------------------------------------------------------------- .env settings
def test_mcp_url_comes_from_env(tmp_path, monkeypatch):
    from pulse.config import load_mcp_config

    cfg_file = tmp_path / "mcp.yaml"
    cfg_file.write_text(
        "server: {transport: http, url: https://fallback.invalid/api/mcp}\n"
        "tools: {docs.append: google_docs_append_text, gmail.create_draft: gmail_create_draft}\n",
        encoding="utf-8")
    monkeypatch.setenv("MCP_SERVER_URL", "https://from-env.invalid/api/mcp")
    cfg = load_mcp_config(cfg_file)
    assert cfg.server.url == "https://from-env.invalid/api/mcp"
    assert cfg.server.token_env == "MCP_AUTH_TOKEN"
    monkeypatch.setenv("MCP_SERVER_URL", "")
    assert load_mcp_config(cfg_file).server.url == "https://fallback.invalid/api/mcp"


def test_missing_token_is_a_clear_error(monkeypatch):
    from pulse.deliver.mcp_client import McpError, McpGateway

    monkeypatch.setenv("MCP_AUTH_TOKEN", "")
    monkeypatch.setenv("MCP_AUTH_TOKENS", "")
    gw = McpGateway(mcp_cfg(), settings().delivery.denied_tools)

    async def go():
        async with gw.session():
            pass

    with pytest.raises(McpError, match="MCP_AUTH_TOKEN is not set"):
        anyio.run(go)

