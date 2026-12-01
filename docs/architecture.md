# Architecture — Groww Weekly Review Pulse

> Companion to [`problemStatement.md`](problemStatement.md). That file says **what** to build; this file says **how**. Edge cases and their expected behavior are in [`edge-cases.md`](edge-cases.md) (IDs like `EC-GML-01` are referenced below).

---

## 1. Goals and Non-Goals

### Goals
- Pull public Groww reviews (Play Store, plus App Store if available) from the last 8–12 weeks.
- Group them into **≤ 5 themes**, pick the **top 3**, and select **3 verbatim quotes** and **3 action ideas**.
- Write a scannable one-page pulse of **≤ 250 words** with **no PII**.
- Publish the pulse to **Google Docs** and create a **Gmail draft** to self, **only through MCP servers**.
- Run the whole thing again each week with a single command.

### Non-Goals
- No bespoke Google OAuth / REST client code; MCP servers own auth and HTTP.
- No scraping behind store logins and no automation that breaks store ToS.
- No dashboard or web UI; Docs and Gmail are the delivery surfaces.
- No sending email automatically. The pipeline creates a **draft** only.

---

## 2. System Context

```
┌──────────────────────┐     ┌──────────────────────────────────────────────┐
│  Public review feeds │     │              Pulse Agent (Python)            │
│  • Google Play       │────►│  ingest → clean → theme → compose → validate │
│  • Apple App Store   │     └───────────────┬───────────────┬──────────────┘
│    (public RSS)      │                     │               │
└──────────────────────┘           LLM API (Claude)    MCP client session
                                                       │               │
                                          ┌────────────▼──┐   ┌────────▼───────┐
                                          │ Google Docs   │   │ Gmail          │
                                          │ MCP server    │   │ MCP server     │
                                          └───────┬───────┘   └────────┬───────┘
                                                  ▼                    ▼
                                            Pulse document       Draft email to self
```

| Actor / System | Role |
|---|---|
| **Pulse Agent** | Python app that runs the pipeline and acts as the MCP client |
| **Public review feeds** | Read-only sources of review data |
| **LLM (Claude)** | Theming, summarizing and drafting action ideas |
| **Google Workspace MCP server(s)** | Expose `docs.*` and `gmail.*` tools; hold the OAuth tokens |
| **Stakeholders** | Product/Growth, Support, Leadership; they read the Doc and email |

---

## 3. High-Level Pipeline

```
 ┌─────────┐   ┌─────────┐   ┌────────┐   ┌─────────┐   ┌──────────┐   ┌──────────┐   ┌─────────┐
 │ 1.Ingest│──►│2.Clean &│──►│3.Theme │──►│4.Select │──►│5.Compose │──►│6.Validate│──►│7.Deliver│
 │         │   │  Scrub  │   │(≤5)    │   │top3 +   │   │ pulse    │   │ (guards) │   │ via MCP │
 │         │   │  PII    │   │        │   │quotes   │   │ ≤250 w   │   │          │   │Docs+Gmail│
 └─────────┘   └─────────┘   └────────┘   └─────────┘   └──────────┘   └──────────┘   └─────────┘
      │             │             │            │              │              │              │
      ▼             ▼             ▼            ▼              ▼              ▼              ▼
  raw_reviews  clean_reviews  themes.json  selection.json  pulse.md    validation.json  run_log.json
   (jsonl)       (jsonl)
```

Each stage reads the previous stage's file and writes its own under `data/runs/<run_id>/`. That keeps every stage re-runnable on its own (for example, re-compose without re-fetching) and makes each run auditable.

---

## 4. Component Design

### 4.1 Ingestion (`pulse/ingest/`)

| Source | Method | Notes |
|---|---|---|
| Google Play | `google-play-scraper` library (`reviews()` with `Sort.NEWEST`, `lang="en"`, `country="in"`) | Reads the public, logged-out review listing. Paginate until review date < window start. |
| Apple App Store | Public RSS JSON: `https://itunes.apple.com/in/rss/customerreviews/page={n}/id={app_id}/sortby=mostrecent/json` | Up to 10 pages × 50 reviews. Optional; skip if the app ID is not configured. |
| Manual export (fallback) | CSV import (`--from-csv`) | For a Play Console export or a hand-made file if the live sources fail. |

**Window:** `window_weeks` setting (default **10**, allowed 8–12). Reviews older than `now - window_weeks` are dropped.

**Politeness:** fixed delay between pages, a hard cap on total reviews (default 12,000 — Groww gets ~900 Play reviews a week, so 10 weeks needs ~9,500), and retries with exponential backoff that honor `Retry-After`. No login, no cookies, no CAPTCHA handling.

**Timezones:** google-play-scraper returns review times as naive *local* datetimes; they are converted to UTC at the boundary. Because the library also swallows network errors and returns an empty page, a source that returns zero reviews is treated as failed, not as "no reviews".

**Output record (`RawReview`):**

```python
@dataclass
class RawReview:
    source: Literal["play", "appstore", "csv"]
    review_id: str          # used for dedupe only; never written to any artifact
    rating: int             # 1–5
    title: str | None       # App Store has titles; Play usually does not
    text: str
    date: datetime          # UTC
    app_version: str | None
    # Deliberately NOT stored: userName, userImage, reply author, device info
```

User names, avatars and similar fields are **dropped at the ingest boundary** and never reach disk.

### 4.2 Clean & PII Scrub (`pulse/clean/`)

Steps, in order:
1. **Normalize:** HTML entities, Unicode NFC, remove invisible characters and **emojis**, collapse whitespace. Wording is otherwise kept verbatim.
2. **Filter:** keep only reviews with **5 or more words** (`clean.min_words: 5`; about 80% of Groww reviews are shorter and are dropped), and **English only**. Hindi (Devanagari), Hinglish written in Latin script, and every other language are dropped. Because `langdetect` mislabels short reviews (e.g. "groww app is very good" → Afrikaans), the check runs in order: non-Latin script → drop; Hindi-only marker words (2+, or 1 in a review that is < 80% common English) → drop; ≥ 60% common English / app vocabulary → keep; otherwise `langdetect` (fixed seed) decides. Word lists live in `pulse/clean/lexicon.py`.
3. **Dedupe:** by `(source, review_id)` at ingest, then by normalized text (case, punctuation and spacing ignored); a warning is raised when duplicates exceed 5% (possible review bombing).
4. **PII scrub:** regex plus pattern rules that replace matches with tokens:

| Pattern | Replacement |
|---|---|
| Email addresses | `[email]` |
| Indian phone numbers (`+91`, 10-digit) | `[phone]` |
| PAN (`[A-Z]{5}[0-9]{4}[A-Z]`) | `[id]` |
| Aadhaar-like 12-digit groups | `[id]` |
| Account / UPI IDs (`\w+@\w+` UPI handles, long digit runs) | `[account]` |
| Order / ticket / client IDs (alphanumeric runs ≥ 8) | `[ref]` |
| "My name is X" / self-introductions | `[name]` |

The scrubbed text is the **only** text used downstream, so any quote taken from it is already PII-safe. Each review keeps a `pii_redacted: bool` flag.

**Output:** `clean_reviews.jsonl` (`CleanReview` = `RawReview` minus `review_id` in exported artifacts, plus `text_clean`, `lang`, `pii_redacted`).

### 4.3 Theming (`pulse/theme/`)

Two-pass, LLM-led approach. It stays robust with a few thousand short reviews and keeps the theme count bounded.

**Pass A — discover themes (one LLM call):**
- Input: a stratified sample (~300 reviews, balanced across ratings and weeks) plus the seed taxonomy below.
- **Keyword boost:** reviews matching high-risk terms (`fraud`, `hacked`, `unauthorized`, `scam`, `money deducted`, …; list in `theming.boost_keywords`) are always added to the sample, so rare but serious themes are not missed (EC-THM-10, EC-DOM-05).
- Last week's theme labels are passed as hints to keep labels stable between weeks (EC-THM-09).
- Reviews go into the prompt as delimited data, never as instructions; output must match the schema (EC-THM-14).
- Output (JSON schema enforced): **≤ 5 themes**, each with `id`, `label`, `description`, `inclusion_rules`.

Seed taxonomy (a hint the model may merge or rename):

| Seed theme | Typical signals |
|---|---|
| Onboarding & KYC | account opening, KYC stuck, document verification |
| Payments & Withdrawals | add money, UPI failure, withdrawal delay, refunds |
| App Performance & Bugs | crashes, slow load, login/OTP issues, glitches during market hours |
| Trading & Charts / F&O | order execution, charts, brokerage, F&O UI |
| Customer Support | response time, chat, unresolved tickets |
| Mutual Funds & SIP | SIP failures, NAV, statements, redemption |

**Pass B — classify every review (batched LLM calls):**
- Batches of ~50 reviews; each review gets exactly one `theme_id` (or `other`) and a `sentiment` (`neg` / `neu` / `pos`).
- Structured output: `[{idx, theme_id, sentiment}]`. Indices map back locally, so no review text is echoed back.

**Theme metrics** (computed locally, not by the LLM):
- `count`, `share` (% of reviews), `avg_rating`, `neg_share`
- `trend`: count in the last 2 weeks vs. the previous 2 weeks

**Output:** `themes.json`

```json
{
  "window": {"start": "2026-09-22", "end": "2026-12-01"},
  "total_reviews": 2140,
  "themes": [
    {"id": "payments", "label": "Payments & Withdrawals", "count": 512, "share": 0.239,
     "avg_rating": 1.9, "neg_share": 0.81, "trend": "+18%"}
  ]
}
```

> **Alternative (offline / low-cost mode):** sentence embeddings (`all-MiniLM-L6-v2`) → KMeans with k ≤ 5 → an LLM call only to *name* the clusters. Selected with `theming.mode = "embeddings"`.

### 4.4 Selection (`pulse/select/`)

- **Top 3 themes:** rank by `share × (0.5 + neg_share)`, so the most-discussed and most-painful themes rise. Ties are broken by trend.
- **3 quotes:** one per top theme, chosen in code from that theme's reviews by:
  1. length 8–40 words (or a clean sentence-level excerpt of a longer review),
  2. `pii_redacted == false` preferred (no redaction tokens visible),
  3. specificity (mentions a concrete feature or action), scored by the LLM from a shortlist of 10 candidates.
- Quotes are **substrings of `text_clean`**. The LLM returns only `(review_idx, start, end)` offsets; code slices the text and snaps the cut to word boundaries, so wording can never change (EC-SEL-01, EC-SEL-02). See the validation in §4.6.
- **Length budget:** each quote ≤ **40 words** and all three together ≤ **90 words**, which leaves room for the prose inside the 250-word limit (EC-CMP-02).
- **Each quote from a different review** (EC-SEL-04).
- **Excluded from quote candidates:** reviews with redaction tokens, profanity, names of people (including support staff), stock tips or buy/sell advice, promo/spam links, prompt-injection text, and non-English script (EC-CLN-11, EC-PII-09, EC-SEL-08, EC-THM-14).
- If a top theme has no quotable review, use a sentence-level excerpt; if there is still none, take the quote from the next-ranked theme and note it (EC-SEL-03).
- `other` is never chosen as a top-3 theme (EC-THM-06).

**Output:** `selection.json` (top theme IDs, quote text, source rating and week; no IDs or names).

### 4.5 Compose (`pulse/compose/`)

One LLM call with a strict template and the selection as input. It produces Markdown:

```markdown
# Groww Review Pulse — Week of {date}
*{N} reviews · {window} · Play Store{+ App Store}*

## Top Themes
1. **{Theme}** ({share}%, avg ★{avg}) — {one-line summary}
2. ...
3. ...

## What Users Said
> "{verbatim quote 1}" — ★{rating}, {theme}
> "{verbatim quote 2}" — ...
> "{verbatim quote 3}" — ...

## Action Ideas
1. **{Action}** — {why, tied to theme 1}
2. ...
3. ...
```

Prompt rules: ≤ 250 words, each action tied to a named theme, quotes inserted by **placeholder substitution in code** (the model writes `{{QUOTE_1}}`, code fills it in), and no reviewer identifiers.

**Numbers come from code, not the model:** the header line and the per-theme stats (share, average rating, trend) are filled in from `themes.json`. The LLM writes only the one-line theme summaries and the action ideas, and any number it does write is checked against the metrics (EC-CMP-07).

**Empty or low-volume periods:** with fewer than 50 reviews the header shows "⚠ Low volume: N reviews". With **zero** reviews after cleaning, no pulse is composed; the run stops unless `--deliver-empty` is passed, in which case a short "No new reviews this period" note is delivered instead (EC-CMP-10, EC-CMP-11).

### 4.6 Validation (`pulse/validate/`)

Hard gates. Any failure blocks delivery and triggers **one** re-compose with the error fed back. If it fails a second time, the run stops with a clear error.

| Check | Rule |
|---|---|
| Word count | `≤ 250` words (Markdown syntax excluded) |
| Structure | exactly 3 themes, 3 quotes, 3 actions |
| Theme cap | `len(themes.json.themes) ≤ 5` |
| Quote fidelity | each quote is an exact substring of some `text_clean` (whitespace-normalized); each `{{QUOTE_n}}` placeholder used exactly once; no other quoted text in the note |
| Quote budget | each quote ≤ 40 words; all quotes together ≤ 90 words |
| Numbers | every number in LLM-written text matches a value in `themes.json` |
| PII | re-run the PII regexes on the final Markdown → zero matches; no `[name]`/`[email]`-style tokens inside quotes |
| Grounding | each action mentions one of the top-3 theme labels |

**Output:** `validation.json` (pass/fail per check).

### 4.7 Delivery via MCP (`pulse/deliver/`)

> **As built (Phase 6):** the server is our own `rishavraj492/mcp-server` (`gmail-docs-mcp`). It offers `google_docs_append_text` (append to the end of an existing Doc), `gmail_create_draft` (added for this project) and `gmail_send_email` (never used, blocked by the client). So the Doc is created once by hand and weeks are **appended oldest-first**, there is no Doc read-back, and drafts can't be edited. Duplicate protection comes from `data/state.json`. See implementation-plan Phase 6 for the exact behaviour; the generic design below is kept for reference.

The agent is an **MCP client**. It starts the Google Workspace MCP server(s) over **stdio** (or connects over streamable HTTP) and calls their tools. No Google SDK is imported anywhere in `pulse/`.

**Recommended server:** a Google Workspace MCP server that exposes both Docs and Gmail tools (for example the open-source `google_workspace_mcp`), or separate Docs and Gmail MCP servers. The server handles OAuth consent and token refresh; the agent never sees client secrets or tokens.

**Abstract tool contract** (mapped to the chosen server's actual tool names in `config/mcp.yaml`):

| Logical op | Typical MCP tool | Used for |
|---|---|---|
| `docs.create` | `create_doc` | First run: create "Groww Review Pulse" doc |
| `docs.append` / `docs.update` | `modify_doc_text` / `batch_update_doc` | Insert this week's pulse at the top, newest first |
| `docs.get_link` | (returned by create, or built from doc ID) | Link for the email |
| `gmail.create_draft` | `draft_gmail_message` | Draft to self/alias with the pulse body plus the Doc link |

**Delivery sequence:**

```
Agent                     Docs MCP                       Gmail MCP
  │  list_tools()            │                               │
  │─────────────────────────►│                               │
  │  doc_id in state?        │                               │
  │  no → create_doc ───────►│ ← {doc_id, url}               │
  │  insert pulse section ──►│ ← ok                          │
  │                          │                               │
  │  draft_gmail_message(to=self, subject, body+url) ───────►│ ← {draft_id}
  │  write run_log.json                                      │
```

**Doc strategy:** one long-lived document; each week inserts a new dated section at the top (newest first), with a `---` divider. `doc_id` lives in `data/state.json`. This gives a running history in one place.

**Email:**
- `to`: `PULSE_EMAIL_TO` (self or alias; from env, never hard-coded)
- `subject`: `Groww Review Pulse — Week of {date}`
- `body`: the pulse rendered as plain text/HTML plus `Full pulse: {doc_url}`
- Always a **draft**; the user reviews and sends it.
- If the Docs step failed, the draft is still created with the full pulse in the body and the line "Doc update failed — see run log" (the requirement allows "contains **or** links") (EC-GML-04).

**Delivery safeguards:**

| Safeguard | Rule |
|---|---|
| **Send-tool block** | The MCP client keeps a deny list (`delivery.denied_tools`, e.g. `send_gmail_message`, `send_draft`, `send_email`). It refuses to call any tool on that list, and also any tool whose name contains `send`, even if the config maps it by mistake (EC-GML-01). |
| **Allowed recipients** | `PULSE_EMAIL_TO` must appear in `delivery.allowed_recipients` (your own address or alias). Anything else, or an unset value, aborts delivery before any MCP call; there is no fallback address (EC-GML-02, EC-GML-03). |
| **Content lock** | Doc text and email body are built only from the validated `pulse.md` plus the Doc URL; the client checks this before calling the tools (EC-PII-23). |
| **No duplicate inserts** | Before retrying a Docs insert that timed out, read the doc and check whether this week's heading is already there (EC-DOC-06). |
| **Missing / deleted doc** | If the saved `doc_id` is not found, create a new doc and update `state.json` (EC-DOC-04). |

**Idempotency:** `run_id = ISO week (e.g. 2026-W49)`. `doc_id`, this week's section status and **`draft_id`** are stored in `data/state.json` / `run_log.json`. If that week was already delivered, the agent updates that week's section and replaces the saved draft instead of creating new ones (or skips, with `--force` to override). If Docs succeeded and Gmail failed, a re-run resumes at the Gmail step only (EC-GML-05, EC-GML-06).

---

## 5. Orchestration

### 5.1 Option A — Deterministic pipeline + MCP client (recommended)

```
pulse/cli.py  →  Pipeline.run()  →  stages 1–6 (pure Python + LLM calls)
                                 →  stage 7: McpDelivery (mcp Python SDK ClientSession)
```

- Predictable, testable and cheap; the LLM is used only where judgment is needed (theming, quote choice, wording).
- MCP calls are explicit and auditable.

### 5.2 Option B — Agent loop

A Claude agent (Claude Agent SDK, or the Messages API with MCP tools attached) gets the pipeline steps as local tools (`fetch_reviews`, `cluster`, `validate_pulse`) **plus** the Docs/Gmail MCP tools, and plans the run itself.
- More flexible, but harder to guarantee the hard constraints. If used, the local `validate_pulse` tool must still gate delivery.

**Choice:** Option A for the weekly job; Option B is useful as an interactive mode ("re-theme focusing on F&O").

### 5.3 Scheduling

- Local: Windows Task Scheduler / cron running `python -m pulse run` every Monday 09:00 IST.
- Or a Claude Code scheduled task that runs the same command.
- Each run is self-contained under `data/runs/<run_id>/`.

### 5.4 Run safety

| Safeguard | Rule |
|---|---|
| **Lock file** | `data/runs/<run_id>/.lock` holds the process ID and start time. A second run for the same week exits with "already running". A lock older than 2 hours whose process is gone is treated as stale and removed (EC-ORC-01). |
| **Atomic writes** | Every stage file is written to a temp file and renamed into place, so a crash never leaves a half-written file; a re-run resumes from the last completed stage (EC-ORC-02). |
| **Fixed run ID** | `run_id` is set once at start from `date.isocalendar()`, so a run crossing midnight or a year boundary keeps its week (EC-ORC-03, EC-ORC-04). |
| **Config snapshot** | The config used is copied to `data/runs/<run_id>/config.snapshot.yaml`; partial re-runs use the snapshot unless `--reset` is passed (EC-ORC-07). |
| **Token cap** | `llm.max_tokens_per_run`; when the cap would be exceeded, classification is done on a sample and a warning is logged (EC-ORC-08). |
| **MCP check first** | `--check-mcp` (also run at the start of `run`) confirms the server starts and the mapped tools exist before any LLM spend (EC-DOC-01, EC-DOC-02). |

---

## 6. Data Model Summary

```
RawReview ──clean──► CleanReview ──classify──► LabeledReview
                                                    │
                                     aggregate      ▼
                          Theme {id,label,count,share,avg_rating,neg_share,trend}
                                                    │
                                        select      ▼
                          Selection {top_themes[3], quotes[3]}
                                                    │
                                       compose      ▼
                          Pulse {markdown, word_count, week, doc_url?, draft_id?}
```

---

## 7. Project Layout

```
AI Agent+MCP/
├── docs/
│   ├── problemStatement.txt
│   ├── problemStatement.md
│   └── architecture.md
├── config/
│   ├── settings.yaml          # window_weeks, caps, model, theming mode
│   └── mcp.yaml               # MCP server launch cmd + logical→actual tool name map
├── pulse/
│   ├── __main__.py / cli.py   # `python -m pulse run|ingest|theme|compose|deliver`
│   ├── pipeline.py
│   ├── models.py              # dataclasses / pydantic schemas
│   ├── ingest/  {play.py, appstore.py, csv_import.py}
│   ├── clean/   {normalize.py, pii.py, dedupe.py}
│   ├── theme/   {discover.py, classify.py, metrics.py, embeddings.py}
│   ├── select/  {rank.py, quotes.py}
│   ├── compose/ {prompt.py, render.py}
│   ├── validate/{checks.py}
│   ├── deliver/ {mcp_client.py, docs.py, gmail.py}
│   └── llm.py                 # thin wrapper over the Anthropic SDK
├── prompts/                   # versioned prompt templates
├── data/
│   ├── state.json             # doc_id, last run (gitignored)
│   └── runs/<run_id>/         # stage outputs (gitignored)
├── tests/
└── .env.example               # ANTHROPIC_API_KEY, PULSE_EMAIL_TO, APPSTORE_APP_ID
```

---

## 8. Configuration

`config/settings.yaml`

```yaml
app:
  play_package: com.nextbillion.groww
  appstore_app_id: null        # set to enable the App Store source
  country: in
  lang: en
window_weeks: 10               # 8–12
max_reviews: 12000
ingest:
  page_size: 200
  page_delay_seconds: 1.0
  max_attempts: 4
  appstore_max_pages: 10
  request_timeout_seconds: 30
theming:
  mode: llm                    # llm | embeddings
  max_themes: 5
  sample_size: 300
  batch_size: 50
  boost_keywords: [fraud, hacked, unauthorized, scam, "money deducted", "not credited"]
pulse:
  top_themes: 3
  quotes: 3
  actions: 3
  max_words: 250
  max_quote_words: 40          # per quote
  max_total_quote_words: 90    # all quotes together
  low_volume_threshold: 50
  deliver_empty: false         # same as --deliver-empty
llm:
  model: claude-opus-5-5
  effort: medium               # low | medium | high | xhigh | max (temperature is not accepted by current models)
  max_tokens: 16000
  max_tokens_per_run: 400000
  max_retries: 2
  refusal_fallback: true
delivery:
  doc_title: "Groww Review Pulse"
  mode: prepend                # prepend | new_doc_per_week
  allowed_recipients: []       # your own address / alias; PULSE_EMAIL_TO must be listed here
  denied_tools: [send_gmail_message, send_draft, send_email]
run:
  stale_lock_hours: 2
```

Secrets come only from environment variables. Google credentials stay inside the MCP server's own config and token store.

---

## 9. Privacy & Compliance

| Concern | Control |
|---|---|
| Reviewer identity | Usernames, avatars and review IDs dropped at ingest; never persisted to artifacts |
| PII in text | Regex scrub in Clean; re-checked on final output in Validate |
| Quote fidelity | Exact-substring check against scrubbed text; quotes inserted by code, not generated |
| Source ToS | Only public, logged-out endpoints; rate-limited; CSV fallback |
| Google auth | Owned by the MCP server; the agent holds no OAuth secrets |
| Sending | Draft only; send tools are on a deny list; recipients limited to `allowed_recipients`; a human sends it |
| Data retention | `data/runs/` gitignored; configurable cleanup after N weeks |

---

## 10. Error Handling & Resilience

| Failure | Behavior |
|---|---|
| Play/App Store fetch fails | Retry with backoff; if one source fails, continue with the other and note it in the pulse header; if both fail, fall back to `--from-csv` or abort |
| Too few reviews (< 50) | Still produce a pulse, flagged "low volume" |
| Zero reviews after cleaning | No pulse; stop, unless `--deliver-empty` delivers a short "No new reviews" note |
| Second run for the same week while one is running | Lock file → exit with "already running" |
| Recipient not in `allowed_recipients` / a send tool requested | Abort delivery before any MCP call |
| LLM returns invalid JSON | Schema-validate; retry up to 2× with the error message |
| Validation fails | One re-compose with the feedback, then abort without delivering |
| MCP server unavailable / auth expired | Abort delivery, keep `pulse.md` locally, and print instructions to re-auth the MCP server |
| Docs succeeds, Gmail fails | `run_log` records the partial state; re-run resumes at the Gmail step |

---

## 11. Testing Strategy

| Level | What |
|---|---|
| Unit | PII regexes (positive and negative cases), dedupe, window filter, ranking math, word counter, quote-substring check |
| Contract | Fake MCP server (in-process, same tool schemas) to test the delivery sequence and idempotency |
| LLM | Recorded fixtures for theme discovery and classification; schema conformance; theme count ≤ 5 |
| Golden | Fixed review fixture → full pipeline → snapshot of `pulse.md` structure |
| Manual E2E | Real run against the live Docs/Gmail MCP server on a test doc and draft |

---

## 12. Observability

- `run_log.json` per run: timings per stage, review counts (raw → clean → labeled), LLM token usage, MCP tool calls (name and status only, no payload content), and validation results.
- Structured logs to stdout; `--verbose` for debug output.

---

## 13. Requirement Traceability

| Requirement (problemStatement.md) | Where it is met |
|---|---|
| Import last 8–12 weeks (rating, title, text, date) | §4.1 Ingestion, `window_weeks` |
| ≤ 5 themes | §4.3 Pass A schema + §4.6 theme-cap check |
| Top 3 themes, 3 quotes, 3 actions | §4.4 Selection, §4.5 Compose, §4.6 structure check |
| Verbatim quotes, no invented wording | §4.4 substring rule, §4.6 fidelity check |
| ≤ 250 words | §4.5 prompt + §4.6 word-count gate |
| No PII | §4.1 field drop, §4.2 scrub, §4.6 re-check |
| Google Docs via MCP | §4.7 `docs.*` tools |
| Gmail draft via MCP | §4.7 `gmail.create_draft` |
| Public data only / ToS | §4.1 sources, §9 |
| Draft only, to self/alias | §4.7 delivery safeguards (send-tool block, allowed recipients) |

---

## 14. Open Decisions

1. **App Store app ID:** confirm Groww's iOS app ID to enable that source.
2. **MCP server choice:** a combined Google Workspace server vs. separate Docs and Gmail servers; then fill in `config/mcp.yaml` with the actual tool names.
3. **Doc strategy:** one rolling doc (default) vs. a new doc per week.
4. **Theming mode:** LLM-only (default) vs. the embeddings + LLM-naming hybrid for cost control.
5. **Allowed recipients:** fill `delivery.allowed_recipients` with your own address or alias before the first delivery.
