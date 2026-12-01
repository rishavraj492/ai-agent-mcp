# Groww Weekly Review Pulse — AI agent + MCP

Turns public Google Play reviews of **Groww** into a one-page weekly pulse — top themes, real user quotes, three action ideas — and delivers it to **Google Docs** and a **Gmail draft** through an **MCP server**, never sending email on its own.

| | |
|---|---|
| **Prototype** | **https://ai-agent-mcp-jade.vercel.app** (team password required) |
| **GitHub** | https://github.com/rishavraj492/ai-agent-mcp |
| **MCP server** | https://github.com/rishavraj492/mcp-server (deployed at `mcp-server-mu-vert.vercel.app`) |
| **Stack** | Python 3.12 · FastAPI · Groq (`openai/gpt-oss-120b`) or Claude · MCP Python SDK · static page on Vercel · API + weekly job on Railway |

Docs: [problemStatement.md](docs/problemStatement.md) · [architecture.md](docs/architecture.md) · [implementation-plan.md](docs/implementation-plan.md) · [edge-cases.md](docs/edge-cases.md) · [deployment-plan.md](docs/deployment-plan.md)

---

## How it works

```
Google Play (public) ─► ingest ─► clean ─► theme ─► select ─► compose ─► validate ─► deliver (MCP)
   8,864 reviews       10 weeks   1,796     ≤5 themes  top 3 +   ≤250 words  9 gates   Doc append +
                       no user    English,  + labels   3 verbatim                     Gmail draft
                       fields     PII-free             quotes
```

| Stage | What it guarantees |
|---|---|
| **Ingest** | Public, logged-out Play listing only; reviewer names/avatars/replies are never read |
| **Clean** | English only, ≥ 5 words, emojis removed, near-duplicates removed, PII scrubbed (emails, phones, PAN, Aadhaar, UPI, account/ticket ids, names) |
| **Theme** | Stable taxonomy of **≤ 5 themes** (saved and reused weekly); every review labelled; metrics computed in code |
| **Select** | Top 3 by `share × (0.5 + negative share)`; one quote per theme, an exact slice of a review |
| **Compose** | Model writes only summaries and actions; numbers and quotes are filled in by code |
| **Validate** | 9 gates (≤ 250 words, structure, theme cap, verbatim quotes, quote budget, numbers match data, no PII, actions grounded, actions concrete) |
| **Deliver** | Only `google_docs_append_text` + `gmail_create_draft`; send tools blocked; recipients allow-listed; no duplicates |

## This week's pulse (2026-W49, from the live run)

> **App Reliability & Performance** (12% of reviews, avg 2.0★, −37% vs prior 2 weeks) · **Charges & Hidden Fees** (8%, 2.4★) · **Trading Functionality & Execution** (6%, 2.1★)
>
> *"There are better trading apps available in the market with lower charges."* — 1★
>
> Actions: deploy a hotfix for login crashes · add a transparent brokerage list on the order screen · sync order status instantly after submission
>
> 234 words · all 9 validation gates passed on attempt 1 · full page: [`pulse.md` format](docs/architecture.md#45-compose-pulsecompose)

---

## The four checks

The problem statement sets four hard constraints. Each maps to questions in the bank below; all pass on the 2026-W49 run.

| # | Check (problem statement) | Questions | Result |
|---|---|---|---|
| **C1** | **Public reviews only** — no scraping behind logins, no reviewer identifiers | Q01–Q03 | **Pass** — 8,864 public Play reviews, 10 weeks, only `rating/title/text/date/version` stored |
| **C2** | **Themes** — at most 5, the pulse highlights the top 3 | Q05–Q10 | **Pass** — 5 themes; top 3 by the ranking rule; buckets never ranked |
| **C3** | **Length** — scannable, ≤ 250 words | Q12–Q15 | **Pass** — 234 words; quotes 88/90 words; 3 themes / 3 quotes / 3 actions |
| **C4** | **Privacy** — no PII anywhere; quotes anonymous and verbatim | Q11, Q16–Q18 | **Pass** — 0 PII matches in 1,796 reviews and in the pulse; 3/3 quotes word for word |

---

## Question bank (20 offline + 4 live)

Re-run against any week (review text is never printed):

```powershell
.venv\Scripts\python scripts\run_checks.py --week 2026-W49 --live https://ai-agent-mcp-jade.vercel.app
```

### Results (2026-W49, run 2026-12-01)

| ID | Check | Question | Observed | Result |
| --- | --- | --- | --- | --- |
| Q01 | C1 Public data | Do reviews cover the last 8–12 weeks? | 8,864 raw reviews across 10 ISO weeks (2026-W39–W48); min 768/week | **Pass** |
| Q02 | C1 Public data | Are reviewer identifiers absent from stored data? | stored fields: app_version, date, rating, review_id, source, text, title | **Pass** |
| Q03 | C1 Public data | Are sources public stores only (no logged-in scraping)? | sources: play 8,864 | **Pass** |
| Q04 | Cleaning | Are cleaned reviews English, ≥ 5 words and emoji-free? | 1,796 cleaned; < 5 words 0, emoji 0, non-English 0 | **Pass** |
| Q05 | C2 Themes | Are there at most 5 themes? | App Reliability & Performance 12.4% · Charges & Hidden Fees 8.3% · Trading Functionality & Execution 6.3% · Customer Support Responsiveness 5.6% · Withdrawal & Money Movement 5.3% | **Pass** |
| Q06 | C2 Themes | Do themes + general praise + other cover 100%? | 100.0% (general praise 49.2%, other 12.9%) | **Pass** |
| Q07 | C2 Themes | Is "other" at most 15%? | 12.9% | **Pass** |
| Q08 | C2 Themes | Is the top 3 the ranking `share × (0.5 + neg share)`? | reliability, charges, trading | **Pass** |
| Q09 | C2 Themes | Are "general praise" and "other" kept out of the top 3? | neither appears | **Pass** |
| Q10 | C2 Themes | Is every cleaned review labelled exactly once? | 1,796 / 1,796; 0 unclassified | **Pass** |
| Q11 | C4 Privacy & fidelity | Are all 3 quotes verbatim slices of real reviews? | 3/3 word for word | **Pass** |
| Q12 | C3 Length | Quotes from 3 different reviews, ≤ 40 words each, ≤ 90 total? | 38 + 12 + 38 = 88 words | **Pass** |
| Q13 | C3 Length | Is the pulse at most 250 words? | 234 words | **Pass** |
| Q14 | C3 Length | Does the pulse have 3 themes, 3 quotes and 3 actions? | 3 / 3 / 3 | **Pass** |
| Q15 | C3 Length | Did every validation gate pass (numbers from data, grounding)? | 9/9 gates on attempt 1 | **Pass** |
| Q16 | C4 Privacy & fidelity | Any personal data in cleaned reviews? | 0 matches in 1,796 reviews | **Pass** |
| Q17 | C4 Privacy & fidelity | Is the pulse free of personal data and redactions? | 0 PII matches; no redaction tokens | **Pass** |
| Q18 | C4 Privacy & fidelity | Is `pulse.md` unchanged since it was validated? | SHA-256 matches `validation.json` | **Pass** |
| Q19 | Delivery | Can the agent ever call a send-email tool? | `gmail_send_email` and any `*send*` tool refused; `gmail_create_draft` allowed | **Pass** |
| Q20 | Delivery | Is a draft to a non-allowed address refused before any MCP call? | refused in preflight; no connection made | **Pass** |
| L1 | Deploy | Is the backend up behind the Vercel page? | `/healthz` → 200 | **Pass** |
| L2 | Deploy | Is the API closed without login? | `/api/runs` → 401 | **Pass** |
| L3 | Deploy | Are requests from other sites refused? | login from another origin → 403 | **Pass** |
| L4 | Deploy | Is the run trigger closed without the admin token? | `/api/admin/run` → 401 | **Pass** |

**24/24 passed.**

### Automated suite

| Check | Command | Result |
|---|---|---|
| Unit + contract tests | `.venv\Scripts\python -m pytest` | **339 passed** (no network, no live model, no Google account) |
| Lint | `.venv\Scripts\ruff check .` | clean |
| MCP server tests | `npm test` in `mcp-server` | **126 passed** (incl. the new `gmail_create_draft`) |
| Secrets | scan of every committed file against `.env` values + key patterns | none found; `.env` and `data/` git-ignored |

---

## Failure log — before vs after

> There was no separate Milestone 1 baseline for this project, so this is the **development failure log**: every failure found while building and running it against real data, the measured *before*, and the verified *after*.

| ID | Where | Before (failure) | After (fix) | Status |
|---|---|---|---|---|
| F01 | Ingest | 5,000-review cap reached back only to 21 Oct — **~6 of 10 weeks** | Cap 12,000 → **8,864 reviews, all 10 weeks** | Fixed |
| F02 | Ingest | Play timestamps are naive *local* time; stored as UTC (off by +5:30) | Converted to UTC at the boundary; tested | Fixed |
| F03 | Clean (PII) | First live scrub redacted 14 reviews, **~⅓ wrongly** ("2working", "300strike", title-case sentences as names) | 9 redactions, **all real** ticket ids / handles | Fixed |
| F04 | Clean | "> 8 words" kept **1,125** reviews (82% dropped; praise under-represented) | ≥ 5 words → **1,796** reviews | Fixed |
| F05 | Clean | Language detector called **~half** of short English reviews non-English ("groww app is very good" → Afrikaans) | Hinglish-marker + English-vocabulary checks before the detector; dropped: 226 Hinglish, 60 non-Latin script, 20 other languages | Fixed |
| F06 | Select | Stock-tip filter wrongly excluded **48** real review spans ("buy and sell was so quick") | **0** false exclusions | Fixed |
| F07 | Theme | Fraud keywords only in `settings.yaml`, not in code defaults | Same keywords as defaults; boosted reviews always reach discovery | Fixed |
| F08 | Theme (Groq) | Run **hung 4+ hours**: an uncapped `retry-after` wait on a daily limit | Waits capped at 120 s; daily limit fails fast with a clear message | Fixed |
| F09 | Theme (Groq) | One `"Failed to generate JSON"` in batch 2 failed the whole run; **24 batches** ran and were thrown away | Retry ×3, split failing batches, cancel on fatal errors, per-batch label cache → **51/51 batches, 0 unclassified** | Fixed |
| F10 | Theme (Groq) | `gpt-oss-20b` daily token limit (200k) exhausted | Labelling on `gpt-oss-120b`, batches of 25 | Fixed |
| F11 | Compose | Model omitted action titles **3 attempts in a row** → run failed | Titles optional + exact JSON example → **passed on attempt 1** | Fixed |
| F12 | Deliver | After changing the Doc ID, this week's section was skipped as "already delivered" | Appended to the new Doc; tested | Fixed |
| F13 | Web | A session made with time `0` was treated as "now" (`now or time()`) | Explicit `None` check; tested | Fixed |
| F14 | MCP | Server could only **send** email (no draft tool) | Added `gmail_create_draft`; agent blocks every send tool | Fixed |
| F15 | MCP | 6-character token silently ignored (server minimum 32) → **503** | 48-character token → tools listed | Fixed |
| F16 | Deploy | Vercel built the repo root as a FastAPI app → **404** everywhere | Root `vercel.json` + `.vercelignore` serve only the static page | Fixed |
| F17 | Deploy | Railway **502**: uvicorn on `::` was IPv6-only on Railway's VM hosts | Listen on `0.0.0.0` → `/healthz` 200 | Fixed |
| F18 | Deploy | Live site showed **no data** (empty Railway volume) | `python -m pulse publish` uploads the cleaned, scrubbed week (never raw reviews) | Fixed |

**Summary:** 18 failures found, **18 fixed**; the run they were measured on passes **24/24** checks.

### Known gaps (not yet verified)

- **Google Docs/Gmail delivery live:** the MCP server needs one re-authorization for the new `gmail.compose` scope (`npm run auth -- --reset`, then update `GOOGLE_REFRESH_TOKEN` / `GOOGLE_GRANTED_SCOPES` on Vercel). Until then the Doc/draft buttons report a Google permission error. Delivery is covered by 26 contract tests against an in-process MCP server.
- **Label consistency check** (re-label 5% and compare) was skipped on this run to save the Groq free-tier quota; the human spot-check file (`theme_spotcheck.md`) is generated but not yet reviewed.
- **Action titles:** the Groq model still leaves them out, so the page shows the action text alone.
- **App Store:** not included (no app ID configured).

---

## Run it

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
copy .env.example .env      # GROQ_API_KEY, MCP_SERVER_URL, MCP_AUTH_TOKEN, PULSE_DOC_ID, PULSE_EMAIL_TO, ...

.venv\Scripts\python -m pulse run            # ingest → clean → theme → select → compose
.venv\Scripts\python -m pulse check-mcp      # list the MCP server's tools (no writes)
.venv\Scripts\python -m pulse deliver        # append to the Doc + create the Gmail draft
.venv\Scripts\python -m pulse web            # local UI on http://127.0.0.1:8765
.venv\Scripts\python -m pulse publish        # upload this week's results to the hosted server
```

Deployment (Vercel page + Railway API, variables, cron): [docs/deployment-plan.md](docs/deployment-plan.md).
