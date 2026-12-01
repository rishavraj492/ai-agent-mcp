"""Web UI + API: browse reviews and themes, open the Google Doc, create the Gmail draft.

Local (`python -m pulse web`, no password): served on 127.0.0.1 to this machine only.
Hosted (Railway, behind the Vercel page): `uvicorn pulse.web.app:create_app --factory`,
with PULSE_UI_PASSWORD login, allowed origins, rate limits and an admin trigger for the
weekly run. See docs/deployment-plan.md and pulse/web/security.py.

The only actions that write anywhere are "Add to Google Doc" and "Create Gmail draft";
they use the same delivery code and safety checks as the CLI. Logs carry statuses and
counts only, never review text.
"""

from __future__ import annotations

import os
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from pulse.config import Env, McpConfig, Settings, load_env, load_mcp_config, load_settings
from pulse.deliver.mcp_client import Connector
from pulse.models import CleanReview, LabeledReview, ThemeSet
from pulse.runs import RunFolder, run_id_for
from pulse.web.importer import ImportBody, ImportError_, write_import
from pulse.web.jobs import JobManager
from pulse.web.security import (
    SESSION_COOKIE,
    SESSION_DAYS,
    RateLimiter,
    WebConfig,
    bearer_ok,
    client_ip,
    cookie_secure,
    is_local_client,
    make_session,
    origin_allowed,
    password_ok,
    valid_session,
)

STATIC = Path(__file__).parent / "static"
RUN_ID_RE = r"^\d{4}-W\d{2}$"


# Paths under /api that don't need a session (they have their own checks).
OPEN_API = {"/api/login", "/api/logout", "/api/session"}


class DeliverRequest(BaseModel):
    steps: list[str]          # "doc" and/or "draft"
    force: bool = False


class LoginRequest(BaseModel):
    password: str


class RunRequest(BaseModel):
    from_stage: str = "ingest"
    to_stage: str = "compose"
    skip_agreement: bool = False


def create_app(
    settings: Settings | None = None,
    env: Env | None = None,
    mcp_cfg: McpConfig | None = None,
    connector: Connector | None = None,
    web: WebConfig | None = None,
    pipeline: Callable[..., Any] | None = None,
) -> FastAPI:
    env = env or load_env()
    settings = settings or load_settings(env=env)
    web = web or WebConfig.from_env()
    data_dir = Path(env.data_dir)
    app = FastAPI(title="Groww review pulse", docs_url=None, redoc_url=None, openapi_url=None)
    jobs = JobManager()
    login_limit = RateLimiter(10, 15 * 60)     # attempts per IP per 15 min
    deliver_limit = RateLimiter(10, 60 * 60)   # Doc/draft actions per hour

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        needs_session = (path.startswith("/api/") and path not in OPEN_API
                         and not path.startswith("/api/admin/"))
        if needs_session:
            if web.password_mode:
                if not valid_session(web.session_secret, request.cookies.get(SESSION_COOKIE)):
                    return JSONResponse({"detail": "Log in to continue."}, status_code=401)
            elif not (web.trust_all_clients or is_local_client(request)):
                return JSONResponse(
                    {"detail": "Set PULSE_UI_PASSWORD to use this server remotely."},
                    status_code=401)
        if request.method == "POST" and not origin_allowed(request, web):
            return JSONResponse({"detail": "Requests from other sites are not allowed."},
                                status_code=403)
        return await call_next(request)

    def run_folder(run_id: str) -> RunFolder:
        run = RunFolder(data_dir, run_id)
        if not run.root.is_dir():
            raise HTTPException(404, f"No run {run_id}. Run the pipeline for that week first.")
        return run

    def doc_url() -> str | None:
        doc_id = settings.delivery.doc_id
        return f"https://docs.google.com/document/d/{doc_id}/edit" if doc_id else None

    # ------------------------------------------------------------- health + auth
    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        """Liveness plus a storage diagnosis (no secrets, no review content): whether the
        data folder is its own mounted volume (it survives redeploys) and how many weeks
        it holds."""
        runs_dir = data_dir / "runs"
        weeks = sum(1 for p in runs_dir.iterdir() if p.is_dir()) if runs_dir.is_dir() else 0
        return {"ok": True, "data_volume_mounted": os.path.ismount(data_dir), "weeks": weeks}

    @app.get("/api/session")
    def session(request: Request) -> dict[str, Any]:
        if not web.password_mode:
            return {"logged_in": web.trust_all_clients or is_local_client(request),
                    "password_required": False}
        return {"logged_in": valid_session(web.session_secret,
                                           request.cookies.get(SESSION_COOKIE)),
                "password_required": True}

    @app.post("/api/login")
    def login(body: LoginRequest, request: Request) -> JSONResponse:
        if not web.password_mode:
            return JSONResponse({"ok": True})
        if not login_limit.allow(client_ip(request)):
            return JSONResponse({"detail": "Too many attempts. Try again in 15 minutes."},
                                status_code=429)
        if not password_ok(web.ui_password or "", body.password):
            return JSONResponse({"detail": "Wrong password."}, status_code=401)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(SESSION_COOKIE, make_session(web.session_secret),
                        max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=cookie_secure(request), path="/")
        return resp

    @app.post("/api/logout")
    def logout() -> JSONResponse:
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    # ------------------------------------------------- weekly run (admin trigger)
    def start_run(req: RunRequest) -> JSONResponse:
        from pulse.pipeline import STAGES, run_pipeline

        if req.from_stage not in STAGES or req.to_stage not in STAGES:
            raise HTTPException(400, f"Stages are {STAGES}.")
        run_id = run_id_for()
        work = pipeline or run_pipeline

        def job(on_stage):
            return work(settings, env, run_id=run_id, from_stage=req.from_stage,
                        to_stage=req.to_stage, check_agreement=not req.skip_agreement,
                        on_stage=on_stage)

        if not jobs.start(run_id, job):
            return JSONResponse({"started": False, "detail": "A run is already in progress.",
                                 **jobs.snapshot()}, status_code=409)
        return JSONResponse({"started": True, **jobs.snapshot()}, status_code=202)

    @app.post("/api/admin/run")
    def admin_run(request: Request, body: RunRequest | None = None) -> JSONResponse:
        if not bearer_ok(web.admin_token, request.headers.get("authorization")):
            return JSONResponse({"detail": "Missing or wrong admin token."}, status_code=401)
        return start_run(body or RunRequest())

    @app.post("/api/admin/import/{run_id}")
    def admin_import(request: Request, body: ImportBody,
                     run_id: str = PathParam(..., pattern=RUN_ID_RE)) -> JSONResponse:
        """Upload a week's cleaned results from a local run (`python -m pulse publish`)."""
        if not bearer_ok(web.admin_token, request.headers.get("authorization")):
            return JSONResponse({"detail": "Missing or wrong admin token."}, status_code=401)
        try:
            result = write_import(data_dir, run_id, body)
        except ImportError_ as e:
            return JSONResponse({"detail": str(e)}, status_code=400)
        return JSONResponse({"ok": True, **result})

    @app.get("/api/admin/run")
    def admin_status(request: Request) -> JSONResponse:
        if not bearer_ok(web.admin_token, request.headers.get("authorization")):
            return JSONResponse({"detail": "Missing or wrong admin token."}, status_code=401)
        return JSONResponse(jobs.snapshot())

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        return jobs.snapshot()

    @app.get("/api/runs")
    def runs() -> dict[str, Any]:
        root = data_dir / "runs"
        ids = sorted((p.name for p in root.iterdir() if p.is_dir()), reverse=True) \
            if root.is_dir() else []
        return {"runs": ids}

    @app.get("/api/runs/{run_id}")
    def overview(run_id: str = PathParam(..., pattern=RUN_ID_RE)) -> dict[str, Any]:
        run = run_folder(run_id)
        out: dict[str, Any] = {"run_id": run_id, "doc_url": doc_url(),
                               "recipient_ready": _recipient_ready(settings, env)}
        if run.exists("ingest_summary"):
            s = run.read_json("ingest_summary")
            out["window"] = s.get("window")
            out["raw_reviews"] = s.get("total_reviews")
        if run.exists("clean_summary"):
            out["clean_reviews"] = run.read_json("clean_summary").get("clean_reviews")
        if run.exists("themes"):
            themes = run.read_json("themes", ThemeSet)
            out["themes"] = _theme_rows(themes, run)
        if run.exists("selection"):
            out["selection"] = run.read_json("selection")
        if run.exists("pulse"):
            v = run.read_json("validation") if run.exists("validation") else {}
            out["pulse"] = {"markdown": run.read_text("pulse"), "passed": bool(v.get("passed"))}
        if run.exists("delivery"):
            out["delivery"] = run.read_json("delivery")
        out["stage"] = ("delivered" if "delivery" in out else "composed" if "pulse" in out
                        else "themed" if "themes" in out else "cleaned"
                        if "clean_reviews" in out else "ingested")
        return out

    @app.get("/api/runs/{run_id}/reviews")
    def reviews(
        run_id: str = PathParam(..., pattern=RUN_ID_RE),
        theme: str | None = None,
        rating: int | None = Query(None, ge=1, le=5),
        q: str | None = Query(None, max_length=100),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        run = run_folder(run_id)
        if run.exists("labeled"):
            rows: list[Any] = run.read_jsonl("labeled", LabeledReview)
        elif run.exists("clean"):
            rows = run.read_jsonl("clean", CleanReview)
        else:
            return {"total": 0, "items": [], "labeled": False}
        labeled = run.exists("labeled")
        if theme and labeled:
            rows = [r for r in rows if r.theme_id == theme]
        if rating:
            rows = [r for r in rows if r.rating == rating]
        if q:
            needle = q.lower()
            rows = [r for r in rows if needle in r.text_clean.lower()]
        rows.sort(key=lambda r: r.date, reverse=True)
        page = rows[offset: offset + limit]
        return {
            "total": len(rows),
            "labeled": labeled,
            "items": [{
                "text": r.text_clean,
                "rating": r.rating,
                "date": r.date.date().isoformat(),
                "theme_id": getattr(r, "theme_id", None),
                "sentiment": getattr(r, "sentiment", None),
                "risk": getattr(r, "risk_flag", False),
            } for r in page],
        }

    @app.post("/api/runs/{run_id}/deliver")
    async def deliver(
        body: DeliverRequest, request: Request, run_id: str = PathParam(..., pattern=RUN_ID_RE)
    ) -> JSONResponse:
        steps = frozenset(s for s in body.steps if s in ("doc", "draft"))
        if not steps:
            raise HTTPException(400, "Choose at least one of: doc, draft.")
        if not deliver_limit.allow("deliver"):
            return JSONResponse({"ok": False, "error": "Too many Doc/draft actions this hour. "
                                 "Try again later."}, status_code=429)
        run = run_folder(run_id)
        from pulse.deliver.deliver import DeliveryError, deliver_async
        from pulse.deliver.mcp_client import McpError

        try:
            result = await deliver_async(
                settings, env, run, mcp_cfg or load_mcp_config(), data_dir=data_dir,
                connector=connector, force=body.force, steps=steps)
        except (DeliveryError, McpError, ValueError) as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=409)
        return JSONResponse({
            "ok": result.ok,
            "doc": vars(result.doc), "draft": vars(result.draft),
            "doc_url": result.doc_url or doc_url(),
        })

    # ------------------------------------------------------------------ static
    if web.serve_static:
        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(STATIC / "index.html")

        @app.get("/static/{name}")
        def static(name: str) -> FileResponse:
            return _static_file(name)

        @app.get("/{name}")
        def static_root(name: str) -> FileResponse:
            return _static_file(name)

    return app


def _recipient_ready(settings: Settings, env: Env) -> bool:
    to = (env.pulse_email_to or "").strip().lower()
    return bool(to) and to in {a.lower() for a in settings.delivery.allowed_recipients}


def _static_file(name: str) -> FileResponse:
    """Only the page's own assets: no directories, no other file types."""
    path = (STATIC / name).resolve()
    allowed = path.suffix in (".html", ".css", ".js", ".svg")
    if path.parent != STATIC.resolve() or not allowed or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


def _theme_rows(themes: ThemeSet, run: RunFolder) -> list[dict[str, Any]]:
    """Themes plus the two non-theme buckets, each with its sentiment split."""
    split: dict[str, Counter] = defaultdict(Counter)
    if run.exists("labeled"):
        for r in run.read_jsonl("labeled", LabeledReview):
            split[r.theme_id][r.sentiment] += 1
    rows = [{
        "id": t.id, "label": t.label, "description": t.description, "count": t.count,
        "share": t.share, "avg_rating": t.avg_rating, "neg_share": t.neg_share,
        "trend": t.trend, "risk_count": t.risk_count, "bucket": False,
        "sentiment": dict(split.get(t.id, {})),
    } for t in themes.themes]
    for bucket_id, label, count, share in (
        ("general_praise", "General praise", themes.general_praise_count,
         themes.general_praise_share),
        ("other", "Other", themes.other_count, themes.other_share),
    ):
        rows.append({"id": bucket_id, "label": label, "count": count, "share": share,
                     "bucket": True, "sentiment": dict(split.get(bucket_id, {}))})
    return rows
