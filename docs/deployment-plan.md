# Deployment Plan — Groww Review Pulse

> Frontend on **Vercel**, backend (API + weekly pipeline) on **Railway**, Google Docs/Gmail through the existing **MCP server on Vercel** (`rishavraj492/mcp-server`).
> Companion to [`architecture.md`](architecture.md) and [`implementation-plan.md`](implementation-plan.md).

---

## 1. Target architecture

```
 Browser ──HTTPS──► Vercel: pulse-web (static page)
                        │  /api/*  rewritten (proxied) to Railway — same origin, no CORS
                        ▼
                    Railway: pulse-api (FastAPI, uvicorn)
                        │   ├─ reads/writes /data (Railway Volume): runs/, taxonomy.json, state.json
                        │   ├─ runs the weekly pipeline in a background job
                        │   │     ingest → clean → theme → select → compose  (Groq)
                        │   └─ delivery → MCP server (Bearer MCP_AUTH_TOKEN)
                        ▼
                    Vercel: mcp-server (gmail-docs-mcp) ──► Google Docs (append) + Gmail (draft)

 Railway cron (Monday 09:00 IST) ──POST /api/admin/run (Bearer PULSE_ADMIN_TOKEN)──► pulse-api
```

| Piece | Platform | What it is |
|---|---|---|
| `pulse-web` | Vercel (static) | `pulse/web/static/*`; `vercel.json` rewrites `/api/*` to Railway |
| `pulse-api` | Railway service | `uvicorn pulse.web.app:create_app --factory` + a Volume at `/data` |
| `pulse-cron` | Railway cron service | one `curl` that triggers the weekly run on `pulse-api` |
| `mcp-server` | Vercel (already deployed) | `gmail_create_draft`, `google_docs_append_text` (+ `gmail_send_email`, never used) |

**Why a rewrite instead of calling Railway directly from the browser:** the page and the API share one origin (the Vercel domain), so there is no CORS to configure, the login cookie is first-party, and the Railway URL never appears in the page.

**Why the cron calls the API instead of running the pipeline itself:** a Railway Volume attaches to **one** service. Keeping all data on `pulse-api`'s volume means the pipeline must run inside `pulse-api`; the cron service only sends the trigger.

---

## 2. Code changes for hosting (Phase D0) — ✅ built

All of these are implemented and tested (`tests/test_web.py`, `tests/test_pipeline.py`):

| # | Change | Where | Why |
|---|---|---|---|
| 1 | **Login.** A single shared password (`PULSE_UI_PASSWORD`) → `POST /api/login` sets an **HttpOnly, Secure, SameSite=Lax** signed session cookie (`PULSE_SESSION_SECRET`); every `/api/*` route except `/api/login` and `/healthz` requires it. Login page in the frontend. | `pulse/web/app.py`, `static/` | Without it, anyone with the URL can read reviews and create drafts |
| 2 | **Allowed origins from config.** Replace the hard-coded localhost check with `PULSE_ALLOWED_ORIGINS` (the Vercel domain); keep rejecting everything else on write routes. | `pulse/web/app.py` (`_same_origin_only`) | The browser's Origin will be `https://<app>.vercel.app` |
| 3 | **Production entry point.** `create_app()` already works as a factory; add `/healthz`, read `PULSE_DATA_DIR`, and stop serving static files when `SERVE_STATIC=false` (Vercel serves them). | `pulse/web/app.py` | Railway health checks; one source for the page |
| 4 | **Pipeline orchestrator (Phase 7).** Implement `python -m pulse run` (ingest → clean → theme → select → compose; delivery stays a button/explicit call), with the lock file, config snapshot and `run_log.json` from the plan. | `pulse/pipeline.py`, `cli.py` | `run` is still a stub; the cron needs one entry point |
| 5 | **Admin trigger.** `POST /api/admin/run` (Bearer `PULSE_ADMIN_TOKEN`, constant-time compare) starts the orchestrator in a background thread; `GET /api/admin/run` returns the job status. Refuse a second run while one is active (the lock file). | `pulse/web/app.py` | Railway cron → pipeline on the service that owns the volume |
| 6 | **Rate-limit the write routes** (e.g. 10 deliveries / hour) and log only statuses — never review text. | `pulse/web/app.py` | Draft/Doc actions call Google through MCP |
| 7 | **Ship config.** `Dockerfile` + `.dockerignore` (runs from the source tree, which `config/`, `prompts/` and the page files need), `railway.json` (Dockerfile builder, `/healthz`), `.python-version` (3.12), `pulse/web/static/vercel.json` (rewrites + security headers). | repo root | Reproducible builds |
| 8 | **Tests** for login/session, origin check, admin token, rate limit, healthz. | `tests/test_web.py` | Same bar as the rest of the project |

**How it behaves:**
- **Local** (`python -m pulse web`, no `PULSE_UI_PASSWORD`): only requests from this computer are answered; no login.
- **Hosted** (`PULSE_UI_PASSWORD` set): `/healthz` and the login are open; every other `/api` route needs the session cookie; `POST` requests must come from `PULSE_ALLOWED_ORIGINS` (or localhost). Login: 10 tries / 15 min per IP. Doc/draft actions: 10 / hour.
- **Admin trigger:** `POST /api/admin/run` with `Authorization: Bearer $PULSE_ADMIN_TOKEN` starts the run (202), refuses a second one (409); `GET /api/admin/run` returns `{running, stage, status, error, …}`. The page shows "This week's run is in progress (theme)…" while it runs.
- **CLI:** `python -m pulse run [--from-stage X] [--to-stage Y] [--skip-agreement] [--rediscover] [--from-csv FILE]`.

> The delivery safety rules stay exactly as built: draft only (send tool blocked), allowed recipients only, validated + unchanged pulse only, no PII.

---

## 3. Environment variables

**Railway — `pulse-api`** (Variables tab; mark secrets as sealed):

| Variable | Value | Secret |
|---|---|---|
| `PULSE_DATA_DIR` | `/data` (the volume mount path) | no |
| `GROQ_API_KEY` | Groq key | **yes** |
| `MCP_SERVER_URL` | `https://mcp-server-mu-vert.vercel.app/api/mcp` | no |
| `MCP_AUTH_TOKEN` | same value as one of the MCP server's `MCP_AUTH_TOKENS` | **yes** |
| `PULSE_DOC_ID` | Google Doc ID | no |
| `PULSE_EMAIL_TO` | your address | no (but personal) |
| `PULSE_ALLOWED_RECIPIENTS` | your address | no (but personal) |
| `PULSE_UI_PASSWORD` | long random passphrase | **yes** |
| `PULSE_SESSION_SECRET` | 48+ random chars | **yes** |
| `PULSE_ADMIN_TOKEN` | 48+ random chars (cron → API) | **yes** |
| `PULSE_ALLOWED_ORIGINS` | `https://<your-app>.vercel.app` | no |
| `SERVE_STATIC` | `false` | no |

**Railway — `pulse-cron`:** `PULSE_API_URL` = the API's *private* address, `http://ai-agent-mcp.railway.internal:${{ai-agent-mcp.PORT}}` (Railway reference variable; private networking is plain `http`), and `PULSE_ADMIN_TOKEN` (same value as on the API service).

> **Two addresses, two jobs:** `ai-agent-mcp.railway.internal` is the **private** network name — only other Railway services in the project can reach it (the cron uses it). Vercel needs the **public** domain (`*.up.railway.app`), created under the API service's **Settings → Networking → Generate Domain**. The Dockerfile listens on `::` so both work.

**Vercel — `pulse-web`:** none at runtime. The Railway URL goes into `vercel.json`'s rewrite.

**Vercel — `mcp-server`** (already exists): `MCP_AUTH_TOKENS`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`, `GOOGLE_GRANTED_SCOPES` (must include `gmail.compose` after `npm run auth -- --reset`).

Generate secrets locally, e.g. `python -c "import secrets; print(secrets.token_urlsafe(36))"`. Never put them in `vercel.json`, `settings.yaml`, the page, or git.

---

## 4. Step by step

### D1 — Backend on Railway
1. Railway → **New Project → Deploy from GitHub repo** (push this project to GitHub first; `.env` and `data/` are git-ignored).
2. Service settings: nothing to type — `railway.json` selects the **Dockerfile** builder and the `/healthz` health check; the Dockerfile's command is `uvicorn pulse.web.app:create_app --factory --host 0.0.0.0 --port $PORT --proxy-headers`.
3. **Add a Volume** mounted at `/data`; set `PULSE_DATA_DIR=/data`.
4. Add the variables from §3. Deploy.
5. **Settings → Networking → Public Networking → Generate Domain** (target port = the port the service listens on, shown in the deploy logs; Railway's default `PORT` is `8080`). Copy the `https://<name>.up.railway.app` domain — it goes into `vercel.json`.
6. Seed data once (pick one):
   - run the pipeline through the admin trigger (D3), **or**
   - copy the local `data/` folder in with `railway run` / `railway ssh` (keeps the existing `taxonomy.json`, so themes stay stable).
7. Check: `GET https://<railway-domain>/healthz` → `200`; `GET /api/runs` without the cookie → `401`.

### D2 — Frontend on Vercel
1. Point the Vercel project's **Root Directory** at `pulse/web/static` (the page, `app.js`, `style.css` and `vercel.json` are all there; asset paths are relative).
2. Edit `pulse/web/static/vercel.json`: replace both `REPLACE-WITH-RAILWAY-DOMAIN` with your Railway domain. It already contains:
   ```json
   {
     "rewrites": [
       { "source": "/api/:path*", "destination": "https://<railway-domain>/api/:path*" },
       { "source": "/healthz", "destination": "https://<railway-domain>/healthz" }
     ],
     "headers": [
       { "source": "/(.*)", "headers": [
         { "key": "X-Frame-Options", "value": "DENY" },
         { "key": "Referrer-Policy", "value": "no-referrer" },
         { "key": "Content-Security-Policy", "value": "default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; connect-src 'self'; frame-ancestors 'none'" }
       ] }
     ]
   }
   ```
3. Vercel → **New Project → import the repo**, framework **Other**, no build command, output = that folder. Deploy.
4. Put the Vercel domain into Railway's `PULSE_ALLOWED_ORIGINS`; redeploy `pulse-api`.
5. Check: open the Vercel URL → login → themes and reviews load; **Open Google Doc** opens the Doc.

### D3 — Weekly schedule (Railway cron)
1. Railway → **New Service → Empty service** (`pulse-cron`), image `curlimages/curl` (or the same repo with a different start command).
2. **Cron schedule:** `30 3 * * 1` (Railway cron is UTC → Monday 09:00 IST).
3. Start command:
   ```sh
   curl -fsS -X POST "$PULSE_API_URL/api/admin/run" -H "Authorization: Bearer $PULSE_ADMIN_TOKEN"
   ```
4. The run takes ~25–35 min on the Groq free tier (8k tokens/min); the API runs it in the background and the page shows "running" until `themes.json` / `pulse.md` appear.
5. Delivery stays a **human click** (Add to Doc / Create Gmail draft) — the cron never writes to Google. *(Optional later: add `--deliver` to the scheduled run once you trust it; it still only creates a draft.)*

### D4 — MCP server (already on Vercel)
1. `npm run auth -- --reset` in the `MCP server` folder (adds `gmail.compose`).
2. Update `GOOGLE_REFRESH_TOKEN` + `GOOGLE_GRANTED_SCOPES` on Vercel → redeploy.
3. From Railway: `railway run python -m pulse check-mcp` → lists `gmail_create_draft` and `google_docs_append_text`.

### D5 — End-to-end check
- [ ] Vercel URL asks for the password; wrong password → refused; right one → page loads
- [ ] `/api/*` without the cookie → `401`; a POST from another origin → `403`
- [ ] Admin trigger with a wrong token → `401`; with the right token → run starts, a second trigger → "already running"
- [ ] After the run: ≤ 5 themes, pulse passes all checks, page shows them
- [ ] **Add this week to the Doc** → new section at the end of the Doc
- [ ] **Create Gmail draft** → draft in Gmail Drafts addressed to you; **nothing sent**
- [ ] Same-week second click → "already delivered this week"
- [ ] Railway logs show statuses and counts only — no review text, no tokens

---

## 5. Risks and how they're handled

| Risk | Mitigation |
|---|---|
| Google Play blocks requests from Railway's datacenter IPs | `--from-csv` with a Play Console export (upload to the volume); keep the last good week visible |
| Groq free-tier limits (8k TPM, daily caps) stretch or stop the run | Throttle + capped waits already built; the run fails with a clear "limit reached" message instead of hanging; re-trigger later or move to a paid tier |
| Volume lost / service recreated | Enable Railway volume backups; the pulses themselves are also in the Google Doc. Losing `taxonomy.json` only means themes are re-discovered; losing `state.json` means the same-week duplicate guard resets |
| Public URL exposes reviews | Password login + HttpOnly cookie; reviews are already PII-scrubbed; no review text in logs |
| Someone spams draft creation | Login required, rate limit, allowed-recipient check, same-week duplicate guard |
| Google refresh token expires (Testing mode: 7 days) | Publish the Google OAuth app (can stay unverified for personal use) or re-auth weekly; deliver shows the re-auth steps on `AUTH_REVOKED` |
| Secrets leak | Only in Railway/Vercel variables; never in the page, `vercel.json` or git; tokens ≥ 32 chars; rotate via `MCP_AUTH_TOKENS` (comma list) |

---

## 6. Cost (indicative)

| Item | Plan |
|---|---|
| Vercel (page + MCP server) | Hobby (free) |
| Railway (`pulse-api` + volume + cron) | Hobby, usage-based — a small always-on service plus a 1 GB volume |
| Groq | Free tier works (slow); paid tier ≈ cents per weekly run |
| Google APIs | Free at this volume |

---

## 7. Order of work

1. **Finish the local pipeline** (in progress): theming → `select` → `compose`, then re-authorize Google and click **Create Gmail draft** locally once.
2. **D0 code changes** (login, origins, healthz, `pulse run`, admin trigger, rate limit, config files, tests).
3. **D1 → D2 → D3 → D4 → D5** in order.
