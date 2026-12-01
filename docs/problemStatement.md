# Problem Statement — Groww Weekly Review Pulse

> Source: [`problemStatement.txt`](problemStatement.txt). This file is the canonical project context.

## 1. Overview

Build an agent that turns raw app-store feedback for **Groww** (Stocks, Mutual Funds, IPO) into a **weekly pulse** the team can scan in minutes:

- **What users care about** → top themes
- **What they actually said** → verbatim, anonymized quotes
- **What to do next** → concrete action ideas

The pulse is delivered through familiar surfaces — **Google Docs** (written pulse) and **Gmail** (a draft email to self) — using **MCP servers**, not hand-written Google API / OAuth code.

| Item | Value |
|---|---|
| Product | Groww — Stocks, Mutual Fund, IPO |
| Play Store listing | <https://play.google.com/store/apps/details?id=com.nextbillion.groww&hl=en_IN> |
| Package ID | `com.nextbillion.groww` |
| Sources | Google Play Store (primary), Apple App Store (if available) |
| Review window | Last **8–12 weeks** |
| Cadence | Weekly |

## 2. End-to-End Flow

```
Public reviews ──► Ingest & clean ──► Cluster (≤5 themes) ──► One-page pulse
                                                                   │
                                     Google Docs (via MCP) ◄───────┤
                                     Gmail draft (via MCP) ◄───────┘
```

1. **Pull** recent App Store and Play Store reviews (within the constraints below).
2. **Cluster** them into a small set of themes.
3. **Distill** a one-page weekly note.
4. **Publish** the note to Google Docs so stakeholders can read it.
5. **Draft** an email to yourself (or an alias) in Gmail that contains or links to the pulse.

## 3. Functional Requirements

### 3.1 Review ingestion
- Import reviews from roughly the **last 8–12 weeks**.
- Capture available fields: **rating, title, text, date** (whatever the export provides).

### 3.2 Theming
- Group reviews into **at most 5 themes**.
- Pick themes that fit the product. Examples: onboarding, KYC, payments, statements, withdrawals.

### 3.3 Weekly one-page note
Must include:
- **Top 3 themes** — a subset of the clustered themes, by what people discuss most.
- **3 user quotes** — verbatim review snippets; **no invented wording**.
- **3 action ideas** — concrete next steps grounded in the themes.

### 3.4 Delivery
- Create or update the pulse in **Google Docs** via MCP.
- Create a **Gmail draft** to self or an alias, containing the note or a clear link to it, via MCP.

## 4. Integration Requirements — MCP-First

- Use **MCP (Model Context Protocol) servers** for Google Docs and Gmail.
- Do **not** build a bespoke OAuth client + REST client as the primary integration path.
- Rely on MCP tools (e.g. create/update doc, create draft) so auth and HTTP plumbing aren't duplicated.
- Any MCP server or connector the environment provides is acceptable; the requirement is MCP-first.

## 5. Key Constraints

| Area | Constraint |
|---|---|
| **Reviews** | Public review exports only. No scraping behind store logins; no ToS-violating automation. |
| **Themes** | Maximum **5** themes; the pulse highlights the top **3**. |
| **Length** | Scannable, **≤ 250 words** where applicable. |
| **Privacy** | **No PII** in any artifact: no usernames, emails, device IDs or other identifying reviewer data. Quotes must be anonymous / stripped as needed. |

## 6. Audience

| Audience | Why it helps |
|---|---|
| Product / Growth | Prioritize fixes and improvements from real signals |
| Support | Align messaging with what users are actually saying |
| Leadership | One-page health check without drowning in raw reviews |

## 7. Definition of Done

- [ ] Reviews from the last 8–12 weeks imported (rating, title, text, date)
- [ ] Reviews clustered into ≤ 5 themes
- [ ] One-page pulse (≤ 250 words) with top 3 themes, 3 verbatim quotes, 3 action ideas
- [ ] No PII anywhere in the pulse, doc or email
- [ ] Pulse published to Google Docs via MCP
- [ ] Gmail draft to self/alias created via MCP, containing or linking to the pulse
