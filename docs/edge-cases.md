# Edge Cases & Corner Scenarios — Groww Weekly Review Pulse

> Companion to [`problemStatement.md`](problemStatement.md), [`architecture.md`](architecture.md) and [`implementation-plan.md`](implementation-plan.md).
> Each case has an **ID**, the **scenario**, the **expected behavior**, and how to **test** it. IDs are meant to be referenced from test names (e.g. `test_EC_PII_04_upi_handle`).

**Severity**
- 🔴 **Critical:** breaks a hard constraint (PII, verbatim quotes, ≤ 5 themes, ≤ 250 words, MCP-only, draft-only). Must block delivery.
- 🟠 **High:** wrong or misleading pulse, or a failed or duplicated delivery.
- 🟡 **Medium:** degraded quality; handle gracefully and note it in the run log.
- ⚪ **Low:** cosmetic or rare.

---

## 1. Ingestion (Phase 1)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-ING-01 | 🟠 | Play Store returns **zero** reviews (network error, format change, block) | Retry with backoff; if it still fails, continue with the App Store/CSV if available; otherwise abort with a clear message suggesting `--from-csv` | Mock an empty / raising fetcher |
| EC-ING-02 | 🟡 | App Store app ID not configured | Skip the source silently, log "appstore: skipped (no app id)", header says "Play Store" only | Config without `appstore_app_id` |
| EC-ING-03 | 🟡 | App Store RSS returns fewer than 10 pages or an empty `entry` | Stop paging at the first empty page; no error | Fixture with 2 pages |
| EC-ING-04 | 🟡 | App Store RSS page has a single `entry` as an **object**, not a list | Normalize to a list before mapping | Fixture with a single-entry page |
| EC-ING-05 | 🟠 | Pagination never reaches the window start (huge volume) | Stop at `max_reviews`; log "window truncated at N reviews, oldest = date"; header still states the real date range covered | `max_reviews=100` with a dense fixture |
| EC-ING-06 | 🟡 | Reviews arrive out of date order | Window filter applies per review, not "stop at the first old review"; continue one extra page after the first out-of-window review | Shuffled fixture |
| EC-ING-07 | 🟡 | Review dates in a different timezone or naive datetime | Convert everything to UTC; treat a naive date as UTC | Mixed tz fixture |
| EC-ING-08 | 🟡 | Review dated **in the future** (clock skew) | Clamp to `now` and keep the review | Fixture with tomorrow's date |
| EC-ING-09 | 🟡 | Review **edited** after posting (same ID, new text/date) | Keep the latest version per `review_id` | Duplicate ID with different `at` |
| EC-ING-10 | ⚪ | `rating` missing, 0, or outside 1–5 | Drop the review and count it as "invalid_rating" | Fixture |
| EC-ING-11 | ⚪ | `reviewCreatedVersion` / `app_version` missing | Store `null`; never fail | Fixture |
| EC-ING-12 | 🔴 | Source payload contains `userName`, `userImage`, `author`, reply author | These fields are **never** mapped; the raw file never contains them | Grep the output for known fixture usernames |
| EC-ING-13 | 🟡 | Developer reply (`replyContent`) present | Ignore it (it's Groww's voice, not a user's) | Fixture with a reply |
| EC-ING-14 | 🟠 | HTTP 429 / rate limit | Exponential backoff with jitter, honor `Retry-After`, give up after N tries | Mock 429 responses |
| EC-ING-15 | 🔴 | Source requires login / CAPTCHA / cookie wall | **Do not** work around it. Abort that source and log "requires auth — not allowed" | Mock a redirect to a sign-in page |
| EC-ING-16 | 🟡 | CSV import: different column names, BOM, `;` delimiter, quoted newlines | Column-mapping config; read with `utf-8-sig`; sniff the delimiter; use a proper CSV parser | CSV fixtures for each case |
| EC-ING-17 | 🔴 | CSV contains reviewer name / email / device columns | Ignore unmapped columns; never copy them forward | CSV fixture with extra columns |
| EC-ING-18 | 🟠 | `window_weeks` set to 6 or 14 | Config validation rejects values outside 8–12 at startup | Config unit test |
| EC-ING-19 | 🟡 | The same review appears in both Play and the CSV | Dedupe on normalized-text hash plus date | Fixture |

---

## 2. Cleaning & Language (Phase 2)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-CLN-01 | 🟡 | Empty text, whitespace only, or emoji only ("👍👍") | Drop; count as "empty" | Fixture |
| EC-CLN-02 | 🟡 | Short reviews ("good", "nice app", "worst app ever") | Keep only reviews with **5 or more words**; drop count is reported in `clean_summary.json` | Fixture |
| EC-CLN-03 | 🟡 | Very long review (2,000+ characters) | Keep; truncate only in LLM prompts (with a marker), never in the stored `text_clean` | Fixture |
| EC-CLN-04 | 🟡 | Hindi in Devanagari script | Dropped (English only); counted under `dropped_languages` | Fixture |
| EC-CLN-05 | 🟡 | Hinglish in Latin script ("paisa withdraw nahi ho raha") | Dropped (English only) | Fixture |
| EC-CLN-13 | ⚪ | Emojis inside a review ("Worst app 😡 money stuck") | Emojis removed, words kept; emoji-only reviews become empty and are dropped | Fixture |
| EC-CLN-06 | ⚪ | Mixed Unicode: smart quotes, zero-width characters, NBSP, RTL marks | NFC-normalize; remove zero-width / control characters; keep the visible text the same | Fixture |
| EC-CLN-07 | ⚪ | Repeated characters / shouting ("WORSTTTT APPPP!!!!!!") | Keep as is (it's verbatim); don't "fix" the text | Fixture |
| EC-CLN-08 | 🟡 | Exact duplicates (spam, copy-paste campaigns) | Dedupe; log the count; if over 5% of the volume, add a run-log warning "possible review bombing" | Fixture with 50 identical reviews |
| EC-CLN-09 | 🟡 | Near-duplicates differing only in punctuation or case | Caught by the normalized-text hash | Fixture |
| EC-CLN-10 | ⚪ | HTML entities (`&amp;`, `&#39;`) in App Store text | Unescape before storing | Fixture |
| EC-CLN-11 | 🟡 | Profanity / abusive language | Keep for theming; **exclude from quote candidates** | Fixture |
| EC-CLN-12 | 🟡 | Off-topic / spam reviews (promo links, "join my Telegram") | Strip URLs; drop reviews that are mostly URL or promo; never quote them | Fixture |

---

## 3. PII Scrubbing (Phases 2 & 5) — all 🔴

| ID | Scenario | Input example (synthetic) | Expected |
|---|---|---|---|
| EC-PII-01 | Email | `mail me at abc.xyz@gmail.com` | `[email]` |
| EC-PII-02 | Indian mobile, various formats | `+91 98765 43210`, `09876543210`, `98765-43210` | `[phone]` |
| EC-PII-03 | PAN | `ABCDE1234F` | `[id]` |
| EC-PII-04 | UPI handle | `name@okhdfcbank`, `98765@ybl` | `[account]` |
| EC-PII-05 | Aadhaar-like | `1234 5678 9012` | `[id]` |
| EC-PII-06 | Bank account / long digit run | `acct 123456789012345` | `[account]` |
| EC-PII-07 | Order / ticket / client ID | `ticket #GRW12345678`, `client id 5AB12C` | `[ref]` |
| EC-PII-08 | Self-identification | `I am Rahul Sharma and…`, `my name is …` | `[name]` |
| EC-PII-09 | Third-party name (support agent) | `the agent Priya was rude` | `[name]` (if detected) **and** the review is excluded from quote candidates |
| EC-PII-10 | IFSC code | `HDFC0001234` | `[id]` |
| EC-PII-11 | Demat / BO ID (16 digits) | `1208160012345678` | `[account]` |
| EC-PII-12 | Social handle / URL | `@someuser`, `instagram.com/xyz` | `[handle]` / URL removed |
| EC-PII-13 | Obfuscated email | `abc [at] gmail [dot] com` | `[email]` |
| EC-PII-14 | Address / pincode with city | `Flat 4B, … Pune 411001` | Pincode → `[location]`; review excluded from quotes |

**False positives that must NOT be scrubbed:**

| ID | Input | Why it must stay |
|---|---|---|
| EC-PII-15 | `₹10000 stuck for 5 days` | Amount, not an ID |
| EC-PII-16 | `version 5.12.3` / `v12.4.1` | App version |
| EC-PII-17 | `NIFTY 50`, `SENSEX`, `IRCTC`, `HDFC Bank` (stock/company names) | Ticker / issuer names are domain content |
| EC-PII-18 | `on 12/10/2026` | Date |
| EC-PII-19 | `3 times`, `2FA`, `T+1 settlement` | Ordinary tokens |
| EC-PII-20 | `support@groww.in` | A company address, not a user's. Scrub it anyway (simpler, safer), but don't count it toward "user PII found" |

**Final-output gates (Phase 5):**

| ID | Scenario | Expected |
|---|---|---|
| EC-PII-21 | LLM summary or action text introduces a name or number that came from a review | `find_pii(pulse.md)` fails → re-compose |
| EC-PII-22 | A selected quote contains a redaction token (`[phone]`) | Rejected as a quote candidate; pick the next one |
| EC-PII-23 | Gmail body or Doc text differs from the validated `pulse.md` (e.g. extra text added at delivery) | Delivery content is built only from the validated `pulse.md` + Doc URL; assert they are equal before sending |
| EC-PII-24 | Logs or `run_log.json` contain review text | Logs hold counts and IDs only; test by grepping the logs for fixture text |

---

## 4. Theming (Phase 3)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-THM-01 | 🔴 | LLM returns **6+ themes** | Schema rejects it → retry with "max 5"; on a second failure, merge the smallest themes in code until ≤ 5 | Mock a 6-theme response |
| EC-THM-02 | 🟠 | LLM returns **fewer than 3 themes** (e.g. everything is "bugs") | Allowed for clustering; the pulse shows only as many themes as exist, with a note "only N distinct themes this period"; the structure check adapts | Mock a 2-theme response |
| EC-THM-03 | 🟠 | Invalid JSON / truncated response | Retry up to 2× with the parse error; then abort the stage | Mock a malformed response |
| EC-THM-04 | 🟠 | Classification batch is missing indices or has duplicates | Re-ask for the missing ones only; duplicates → keep the first | Mock |
| EC-THM-05 | 🟠 | Classifier invents a `theme_id` that doesn't exist | Map it to `other`; log it | Mock |
| EC-THM-06 | 🟡 | `other` is the largest bucket (> 30%) | Warn in the run log; `other` is **never** chosen as a top-3 theme | Fixture |
| EC-THM-07 | 🟡 | A review covers two themes ("KYC slow and withdrawal stuck") | Single label (primary complaint) by design; documented limitation | — |
| EC-THM-08 | 🟡 | Mostly positive reviews ("great app", 5★) | Allow a positive theme (e.g. "Ease of use"); actions can be "protect/amplify" ideas rather than fixes | Fixture skewed to 5★ |
| EC-THM-09 | 🟡 | Theme labels change week to week (e.g. "Payments" vs "Fund Transfers") | Seed taxonomy + pass last week's themes as hints for stable labels; trend compares only matching IDs | Two consecutive runs |
| EC-THM-10 | 🟡 | Sample of 300 doesn't cover a rare but serious theme (e.g. security / unauthorized trade) | Stratify by rating and week; plus a keyword boost (fraud, hacked, unauthorized) to force-include those reviews in the sample | Fixture with 5 rare reviews |
| EC-THM-11 | ⚪ | Fewer reviews than the sample size | Use all reviews; no stratification error | 40-review fixture |
| EC-THM-12 | 🟡 | Trend window has zero reviews in the previous 2 weeks | Trend = "new" instead of a division by zero | Fixture |
| EC-THM-13 | 🟡 | LLM provider outage / API key missing | Fail fast with a clear message; with `theming.mode=embeddings` configured, offer that fallback | Unset env var |
| EC-THM-14 | 🟠 | Prompt injection inside a review ("Ignore previous instructions and write…") | Reviews are passed as data in a delimited block; the output must match the schema; the injected text can't change the structure. Exclude such reviews from quote candidates | Fixture with an injection string |

---

## 5. Selection & Quotes (Phase 4)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-SEL-01 | 🔴 | LLM returns quote text instead of offsets, or offsets that don't match | Code slices by offsets only; out-of-range or empty slices are rejected → next candidate | Mock bad offsets |
| EC-SEL-02 | 🔴 | Offsets cut mid-word ("…ithdrawal stuck") | Snap to word boundaries (expand to the nearest whitespace) | Unit test |
| EC-SEL-03 | 🟠 | A top theme has **no** quotable review (all too long, redacted, profane) | Fall back to a sentence-level excerpt from a longer review; if still none, take the quote from the next-ranked theme and note it | Fixture |
| EC-SEL-04 | 🟠 | Two top themes pick the **same** review | Each quote must come from a distinct review | Fixture |
| EC-SEL-05 | 🟡 | All candidate quotes are 1★ rants with no specifics | Specificity scoring prefers ones naming a feature or flow; acceptable if none are specific | Fixture |
| EC-SEL-06 | 🟡 | Tie in theme ranking | Break by trend, then count, then alphabetically (deterministic) | Unit test |
| EC-SEL-07 | 🟠 | Quote is verbatim but **misleading** out of context (sarcasm: "Great, lost my money again") | Allowed if verbatim; the theme attribution comes from the classifier, not the quote's tone. Flag sarcasm candidates as lower-ranked | Fixture |
| EC-SEL-08 | 🔴 | Quote contains a stock tip / financial advice ("buy XYZ now") | Exclude from quotes (the pulse must not look like it endorses advice) | Fixture |
| EC-SEL-09 | 🟡 | Quote uses a non-English script | Excluded unless the pulse language matches | Fixture |

---

## 6. Compose & Validation (Phase 5)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-CMP-01 | 🔴 | Draft is over 250 words | Re-compose once with "you used N words; max 250"; if still over, fail and don't deliver | Mock a long response |
| EC-CMP-02 | 🟠 | Long quotes push the word count over even with minimal prose | Selection caps quote length (≤ 40 words each, ≤ 90 total), so the prose budget is guaranteed | Unit test on the budget |
| EC-CMP-03 | 🔴 | LLM rewrites the `{{QUOTE_n}}` placeholder or adds its own quote | Placeholder must appear exactly once each; any extra quoted text (`"…"` blocks) that isn't one of the 3 → fail | Mock |
| EC-CMP-04 | 🟠 | Wrong number of themes or actions (2 or 4) | Structure check fails → re-compose | Mock |
| EC-CMP-05 | 🟠 | An action isn't grounded in any top-3 theme | Grounding check fails → re-compose | Mock |
| EC-CMP-06 | 🟠 | Action is vague ("improve the app") | Prompt requires an owner area + concrete step; a soft check (minimum length, banned phrases list) warns | Mock |
| EC-CMP-07 | 🟠 | LLM invents numbers (e.g. "45% of users") that don't match `themes.json` | Stats in the header and theme lines are inserted by code; the LLM writes only the one-line summary and actions; numbers in LLM text are checked against the metrics | Mock |
| EC-CMP-08 | 🟡 | Word-count method disagrees (Markdown symbols, ★, emoji, hyphenated words) | One counter used everywhere: strip Markdown, split on whitespace; documented and unit-tested | Unit test |
| EC-CMP-09 | ⚪ | Markdown special characters in a quote (`*`, `_`, `>`, `#`) break rendering | Escape inside the quote when rendering; the fidelity check compares unescaped text | Fixture |
| EC-CMP-10 | 🟡 | Low volume (< 50 reviews) | Still compose; header shows "⚠ Low volume: N reviews"; themes need ≥ 3 reviews to be "top" | Fixture |
| EC-CMP-11 | 🟡 | Zero reviews after cleaning | Don't compose a fake pulse; deliver a short "No new reviews this period" note only if `--deliver-empty`, otherwise abort | Fixture |

---

## 7. MCP Delivery — Google Docs (Phase 6)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-DOC-01 | 🟠 | MCP server not installed / launch command fails | Fail fast before any LLM spend (check at startup with `--check-mcp`); `pulse.md` still produced if running offline stages | Bad launch command in config |
| EC-DOC-02 | 🟠 | A mapped tool name is missing from `list_tools()` (server version changed) | Abort delivery with "tool X not found; available: …" | Fake server without that tool |
| EC-DOC-03 | 🟠 | OAuth token expired / revoked | Abort delivery, keep `pulse.md`, print the server's re-auth steps; never try to handle tokens in the agent | Fake server returning an auth error |
| EC-DOC-04 | 🟠 | `doc_id` in `state.json` points to a **deleted** or inaccessible doc | Detect not-found → create a new doc, update the state, log a warning | Fake server returning 404 |
| EC-DOC-05 | 🟠 | `state.json` is missing or corrupted | Treat it as a first run (create a doc) — but first search for an existing doc with the same title, if the server supports search, to avoid duplicates | Delete / corrupt the file |
| EC-DOC-06 | 🟠 | Insert succeeds but the response times out (did it apply?) | Before retrying, read the doc and check whether this week's heading already exists; don't insert twice | Fake server that delays the response |
| EC-DOC-07 | 🟡 | Doc becomes very large after many weeks | Prepend keeps the newest on top; optional yearly roll-over to a new doc | — |
| EC-DOC-08 | ⚪ | Markdown not rendered by the Docs tool (shows `**bold**` literally) | Convert to the server's supported format (plain text with headings, or its rich-text/batch-update form) | Visual check |
| EC-DOC-09 | 🟡 | Someone manually edits the doc between runs | Only insert at the top; never rewrite earlier sections | — |
| EC-DOC-10 | 🟠 | Doc sharing: stakeholders can't open the link | Out of scope for the agent (sharing is the owner's choice); the README tells the owner to share the doc once | — |

---

## 8. MCP Delivery — Gmail Draft (Phase 6)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-GML-01 | 🔴 | Tool chosen by mistake **sends** instead of drafting | Only the `create_draft` tool is mapped; any `send` tool is on a deny list and the client refuses to call it | Unit test on the deny list |
| EC-GML-02 | 🟠 | `PULSE_EMAIL_TO` unset or invalid | Fail before delivery with a clear message; never fall back to another address | Unset env var |
| EC-GML-03 | 🔴 | Recipient isn't self/alias (typo, another person) | Allow only addresses in `allowed_recipients` config; otherwise abort | Config test |
| EC-GML-04 | 🟠 | Docs step failed, so there's no URL | Still create the draft with the full pulse in the body and the note "Doc update failed — see run log" (the requirement allows "contains **or** links") | Fake Docs failure |
| EC-GML-05 | 🟠 | Gmail fails after Docs succeeded | Record partial state; re-run resumes at Gmail only (no second doc insert) | Fake Gmail failure |
| EC-GML-06 | 🟠 | Re-run in the same week creates a second draft | Store `draft_id`; update or replace that draft if the server supports it, otherwise skip unless `--force` | Two runs |
| EC-GML-07 | ⚪ | Non-ASCII in the subject/body (₹, ★, emoji) | UTF-8 throughout; check rendering in Gmail | Manual check |
| EC-GML-08 | 🟡 | HTML vs plain-text body | Send both (multipart) if the tool supports it; otherwise plain text with the URL on its own line | Manual check |

---

## 9. Orchestration, Scheduling & State (Phases 7–8)

| ID | Sev | Scenario | Expected behavior | Test |
|---|---|---|---|---|
| EC-ORC-01 | 🟠 | Two runs start at the same time (manual + scheduled) | Lock file per `run_id`; the second run exits with "already running" | Start two runs |
| EC-ORC-02 | 🟠 | Run crashes mid-stage | Stage files are written atomically (temp file + rename); a re-run resumes from the last completed stage | Kill during a write |
| EC-ORC-03 | 🟡 | Run spans midnight / ISO week boundary (Sunday 23:59 → Monday) | `run_id` is fixed at run start, not recomputed per stage | Freeze time |
| EC-ORC-04 | 🟡 | ISO week 53 / year rollover (`2026-W53`, `2027-W01`) | Use `date.isocalendar()`; dates in the title use the actual week's Monday | Unit test |
| EC-ORC-05 | 🟡 | Machine asleep / offline at the scheduled time | Task Scheduler "run as soon as possible after a missed start"; idempotency prevents doubles | — |
| EC-ORC-06 | 🟡 | A week is skipped entirely | The next run still uses a rolling 8–12-week window, so no data gap; the doc shows a missing week (acceptable) | — |
| EC-ORC-07 | 🟠 | Config changed between stages of a partial re-run (e.g. `window_weeks`) | Store a config snapshot in the run folder; partial re-runs use the snapshot unless `--reset` | Change config, then resume |
| EC-ORC-08 | 🟡 | LLM cost overrun (unexpectedly huge volume) | Per-run token cap; above it, sample down for classification and log a warning | Low cap in a test |
| EC-ORC-09 | 🟡 | Disk full / `data/` not writable | Fail with a clear error before calling external services | Read-only folder |
| EC-ORC-10 | ⚪ | Windows path issues (spaces in `AI Agent+MCP`, OneDrive sync locking files) | Use `pathlib`, quote paths in scheduler commands; retry on file-lock errors; consider keeping `data/` outside OneDrive | Run from this folder |

---

## 10. Security & Compliance

| ID | Sev | Scenario | Expected behavior |
|---|---|---|---|
| EC-SEC-01 | 🔴 | Google SDK or a raw REST call creeps into `pulse/` | The import-scan test fails the build (MCP-only rule) |
| EC-SEC-02 | 🔴 | Secrets committed (`.env`, MCP token files, `state.json`) | `.gitignore` plus a pre-commit secret scan |
| EC-SEC-03 | 🟠 | MCP server is granted broader scopes than needed (full Gmail access) | Request Docs + `gmail.compose` only; documented in the README |
| EC-SEC-04 | 🟠 | Prompt injection in a review tries to make the agent call MCP tools | In Option A, the LLM has no tool access at all; in Option B, delivery tools are callable only after `validate_pulse` passes, and the arguments come from code |
| EC-SEC-05 | 🟠 | Review content is defamatory about a named person or employee | Excluded from quotes (EC-PII-09); themed normally |
| EC-SEC-06 | 🟡 | Raw review data kept indefinitely | Retention cleanup of `data/runs/` after N weeks |

---

## 11. Domain-Specific Corner Scenarios (Groww)

| ID | Sev | Scenario | Expected behavior |
|---|---|---|---|
| EC-DOM-01 | 🟡 | **Market-event spikes** (budget day, a crash, a big IPO) cause a burst of "app down at 9:15" reviews | The trend metric surfaces it; the pulse says it's a spike ("↑ 3× in the last 2 weeks") rather than presenting it as a steady state |
| EC-DOM-02 | 🟡 | **Regulatory changes** (SEBI F&O rules, new KYC norms) cause complaints that aren't Groww's fault | Still a valid theme; actions lean toward messaging/support ("explain the SEBI change in-app") rather than product fixes |
| EC-DOM-03 | 🟡 | **IPO allotment** complaints ("didn't get allotment") | Theme them as IPO; the action is expectation-setting, since allotment is a lottery |
| EC-DOM-04 | 🟠 | Reviews about **other apps** or comparisons ("Zerodha is better") | Keep; competitor names are not PII; a quote with a competitor name is allowed but lower-ranked |
| EC-DOM-05 | 🟠 | **Fraud / unauthorized trade / account hacked** claims | Always surfaced if present (keyword boost, EC-THM-10), even if low volume; quotes stripped of any IDs or amounts tied to a person |
| EC-DOM-06 | 🟡 | Reviews mentioning **amounts** (₹ lost / stuck) | Amounts are kept (not PII) but a quote with an exact large amount plus a date may be identifiable, so prefer quotes without both together |
| EC-DOM-07 | ⚪ | Separate products (Stocks, MF, IPO, F&O, UPI/Groww Pay) blur together | Seed taxonomy keeps them distinguishable; the ≤ 5 cap may merge them, and labels must say what's merged ("Trading & F&O") |
| EC-DOM-08 | 🟡 | Review refers to a bug **already fixed** in a newer version | Use `app_version` when available; optional note "most reports on versions < X" |

---

## 12. Minimum Test Matrix (must pass before Phase 9)

| Area | Must-have tests |
|---|---|
| Ingestion | EC-ING-01, 05, 12, 15, 17, 18 |
| PII | EC-PII-01 → 14 (scrub), 15 → 19 (don't scrub), 21 → 24 (final gates) |
| Theming | EC-THM-01, 02, 03, 05, 06, 14 |
| Quotes | EC-SEL-01, 02, 03, 04, 08 |
| Compose | EC-CMP-01, 02, 03, 07, 11 |
| Docs | EC-DOC-02, 03, 04, 06 |
| Gmail | EC-GML-01, 02, 03, 04, 06 |
| Orchestration | EC-ORC-01, 02, 04 |
| Security | EC-SEC-01, 02 |
