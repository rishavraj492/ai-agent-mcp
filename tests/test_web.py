"""Web UI API tests (FastAPI TestClient; delivery goes to an in-process fake MCP server)."""

import json
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from mcp.client.client import Client

from pulse.compose.runner import pulse_sha256
from pulse.config import Env, Settings
from pulse.models import CleanReview, LabeledReview, Theme, ThemeSet
from pulse.runs import RunFolder
from pulse.web.app import create_app
from pulse.web.security import WebConfig
from tests.test_deliver import DOC_ID, ME, PULSE, fake_server, mcp_cfg

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def seed(data_dir, *, themed=True, composed=True):
    run = RunFolder(data_dir, "2026-W49").ensure()
    run.write_json("ingest_summary", {"total_reviews": 10, "window": {
        "start": (NOW - timedelta(weeks=10)).isoformat(), "end": NOW.isoformat()}})
    run.write_json("clean_summary", {"clean_reviews": 3})
    base = [("withdrawal stuck for five days now", 1, "money", "neg"),
            ("charges are too high on every order", 2, "charges", "neg"),
            ("very good app for beginners", 5, "general_praise", "pos")]
    run.write_jsonl("clean", [CleanReview(idx=i, source="play", rating=r, text_clean=t,
                                          date=NOW - timedelta(days=i)) for i, (t, r, _, _) in
                              enumerate(base)])
    if themed:
        run.write_jsonl("labeled", [LabeledReview(idx=i, source="play", rating=r, text_clean=t,
                                                  date=NOW - timedelta(days=i), theme_id=th,
                                                  sentiment=se)
                                    for i, (t, r, th, se) in enumerate(base)])
        run.write_json("themes", ThemeSet(
            window_start=NOW - timedelta(weeks=10), window_end=NOW, total_reviews=3,
            themes=[Theme(id="money", label="Money movement", count=1, share=0.33,
                          neg_share=1.0, avg_rating=1.0),
                    Theme(id="charges", label="Charges", count=1, share=0.33, neg_share=1.0,
                          avg_rating=2.0)],
            general_praise_count=1, general_praise_share=0.33))
    if composed:
        run.write_text("pulse", PULSE)
        run.write_json("validation", {"passed": True, "pulse_sha256": pulse_sha256(PULSE)})
    return run


def client(tmp_path, log=None, recipient=ME, web=None, pipeline=None):
    s = Settings()
    s.delivery.doc_id = DOC_ID
    s.delivery.allowed_recipients = [ME]
    env = Env(pulse_email_to=recipient, data_dir=tmp_path / "data")
    srv = fake_server(log if log is not None else [])
    app = create_app(settings=s, env=env, mcp_cfg=mcp_cfg(), connector=lambda: Client(srv),
                     web=web or WebConfig(trust_all_clients=True), pipeline=pipeline)
    # https so the Secure session cookie is sent back, as in production
    return TestClient(app, base_url="https://testserver")


def test_index_and_static_served(tmp_path):
    c = client(tmp_path)
    assert "Groww review pulse" in c.get("/").text
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/static/..%2Fapp.py").status_code == 404


def test_overview_shows_themes_with_buckets_and_sentiment(tmp_path):
    seed(tmp_path / "data")
    d = client(tmp_path).get("/api/runs/2026-W49").json()
    assert d["stage"] == "composed" and d["clean_reviews"] == 3
    ids = [t["id"] for t in d["themes"]]
    assert ids == ["money", "charges", "general_praise", "other"]
    assert d["themes"][0]["sentiment"] == {"neg": 1}
    assert d["doc_url"].endswith(f"/d/{DOC_ID}/edit") and d["recipient_ready"]
    assert d["pulse"]["passed"] is True


def test_runs_list_and_bad_run_id(tmp_path):
    seed(tmp_path / "data")
    c = client(tmp_path)
    assert c.get("/api/runs").json() == {"runs": ["2026-W49"]}
    assert c.get("/api/runs/2026-W01").status_code == 404
    assert c.get("/api/runs/..%2F..").status_code in (404, 422)


def test_reviews_filters(tmp_path):
    seed(tmp_path / "data")
    c = client(tmp_path)
    assert c.get("/api/runs/2026-W49/reviews").json()["total"] == 3
    r = c.get("/api/runs/2026-W49/reviews", params={"theme": "money"}).json()
    assert r["total"] == 1 and r["items"][0]["sentiment"] == "neg"
    assert c.get("/api/runs/2026-W49/reviews", params={"rating": 5}).json()["total"] == 1
    assert c.get("/api/runs/2026-W49/reviews", params={"q": "CHARGES"}).json()["total"] == 1


def test_reviews_before_theming_use_clean_reviews(tmp_path):
    seed(tmp_path / "data", themed=False, composed=False)
    r = client(tmp_path).get("/api/runs/2026-W49/reviews").json()
    assert r["total"] == 3 and r["labeled"] is False and r["items"][0]["theme_id"] is None


def test_create_draft_only(tmp_path):
    seed(tmp_path / "data")
    log = []
    r = client(tmp_path, log).post("/api/runs/2026-W49/deliver", json={"steps": ["draft"]})
    body = r.json()
    assert r.status_code == 200 and body["draft"]["status"] == "done"
    assert body["doc"]["status"] == "skipped"
    assert [e[0] for e in log] == ["draft"]                    # no doc append, never SEND
    assert "not been added to the Google Doc yet" in log[0][3]


def test_add_to_doc_only(tmp_path):
    seed(tmp_path / "data")
    log = []
    body = client(tmp_path, log).post("/api/runs/2026-W49/deliver",
                                      json={"steps": ["doc"]}).json()
    assert body["doc"]["status"] == "done" and [e[0] for e in log] == ["docs"]


def test_deliver_refused_from_other_sites(tmp_path):
    seed(tmp_path / "data")
    log = []
    r = client(tmp_path, log).post("/api/runs/2026-W49/deliver", json={"steps": ["draft"]},
                                   headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and log == []


def test_deliver_errors_are_reported_not_raised(tmp_path):
    seed(tmp_path / "data", composed=False)
    r = client(tmp_path).post("/api/runs/2026-W49/deliver", json={"steps": ["draft"]})
    assert r.status_code == 409 and "compose" in r.json()["error"]


def test_deliver_needs_a_step(tmp_path):
    seed(tmp_path / "data")
    r = client(tmp_path).post("/api/runs/2026-W49/deliver", json={"steps": ["send"]})
    assert r.status_code == 400


# ------------------------------------------------------------- hosted mode
PW = "correct horse battery staple"
ADMIN = "a" * 48


def hosted(tmp_path, log=None, pipeline=None, **kw):
    web = WebConfig(ui_password=PW, session_secret=b"s" * 32, admin_token=ADMIN,
                    allowed_origins=["https://pulse.vercel.app"], **kw)
    return client(tmp_path, log=log, web=web, pipeline=pipeline)


def test_healthz_is_open(tmp_path):
    h = hosted(tmp_path).get("/healthz").json()
    assert h["ok"] is True and h["weeks"] == 0 and "data_volume_mounted" in h


def test_api_requires_login(tmp_path):
    seed(tmp_path / "data")
    c = hosted(tmp_path)
    assert c.get("/api/runs").status_code == 401
    assert c.get("/api/session").json() == {"logged_in": False, "password_required": True}
    assert c.post("/api/login", json={"password": "nope"}).status_code == 401
    r = c.post("/api/login", json={"password": PW})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert c.get("/api/runs").json() == {"runs": ["2026-W49"]}
    c.post("/api/logout")
    assert c.get("/api/runs").status_code == 401


def test_forged_or_expired_session_rejected(tmp_path):
    from pulse.web.security import make_session

    c = hosted(tmp_path)
    c.cookies.set("pulse_session", make_session(b"x" * 32))           # wrong key
    assert c.get("/api/runs").status_code == 401
    c.cookies.clear()
    c.cookies.set("pulse_session", make_session(b"s" * 32, now=0))     # long expired
    assert c.get("/api/runs").status_code == 401
    c.cookies.clear()
    c.cookies.set("pulse_session", make_session(b"s" * 32))            # valid
    assert c.get("/api/runs").status_code == 200


def test_login_is_rate_limited(tmp_path):
    c = hosted(tmp_path)
    codes = [c.post("/api/login", json={"password": "x"}).status_code for _ in range(11)]
    assert codes[-1] == 429


def test_allowed_origin_vs_other_site(tmp_path):
    c = hosted(tmp_path)
    ok = c.post("/api/login", json={"password": PW},
                headers={"Origin": "https://pulse.vercel.app"})
    bad = c.post("/api/login", json={"password": PW}, headers={"Origin": "https://evil.example"})
    assert ok.status_code == 200 and bad.status_code == 403


def test_local_mode_refuses_remote_clients(tmp_path):
    c = client(tmp_path, web=WebConfig())          # no password, real client check
    r = c.get("/api/runs")
    assert r.status_code == 401 and "PULSE_UI_PASSWORD" in r.json()["detail"]


def test_static_assets_and_serve_static_off(tmp_path):
    c = hosted(tmp_path)
    assert c.get("/app.js").status_code == 200 and c.get("/style.css").status_code == 200
    assert c.get("/vercel.json").status_code == 404           # only html/css/js/svg
    assert c.get("/app.py").status_code == 404
    off = hosted(tmp_path, serve_static=False)
    assert off.get("/").status_code == 404 and off.get("/healthz").status_code == 200


def test_deliver_rate_limited(tmp_path):
    seed(tmp_path / "data")
    c = hosted(tmp_path)
    c.post("/api/login", json={"password": PW})
    codes = [c.post("/api/runs/2026-W49/deliver", json={"steps": ["draft"]}).status_code
             for _ in range(11)]
    assert codes[-1] == 429


# ------------------------------------------------------------- admin trigger
def test_admin_run_needs_token_and_runs_in_background(tmp_path):
    import threading

    started, release = threading.Event(), threading.Event()
    calls = []

    def fake_pipeline(settings, env, **kw):
        calls.append(kw)
        kw["on_stage"]("theme", "running")
        started.set()
        release.wait(5)
        from types import SimpleNamespace
        return SimpleNamespace(status="ok", stages=[])

    c = hosted(tmp_path, pipeline=fake_pipeline)
    assert c.post("/api/admin/run").status_code == 401
    assert c.post("/api/admin/run", headers={"Authorization": "Bearer wrong"}).status_code == 401
    auth = {"Authorization": f"Bearer {ADMIN}"}
    r = c.post("/api/admin/run", headers=auth, json={"skip_agreement": True})
    assert r.status_code == 202 and r.json()["started"]
    assert started.wait(5)
    assert c.post("/api/admin/run", headers=auth).status_code == 409   # one at a time
    assert c.get("/api/admin/run", headers=auth).json()["stage"] == "theme"
    release.set()
    for _ in range(50):
        if not c.get("/api/admin/run", headers=auth).json()["running"]:
            break
        threading.Event().wait(0.05)
    final = c.get("/api/admin/run", headers=auth).json()
    assert final["status"] == "ok" and final["running"] is False
    assert calls[0]["check_agreement"] is False and calls[0]["from_stage"] == "ingest"


def test_admin_disabled_without_token(tmp_path):
    web = WebConfig(trust_all_clients=True)          # no admin token configured
    c = client(tmp_path, web=web)
    assert c.post("/api/admin/run", headers={"Authorization": "Bearer "}).status_code == 401


def test_status_needs_session(tmp_path):
    c = hosted(tmp_path)
    assert c.get("/api/status").status_code == 401
    c.post("/api/login", json={"password": PW})
    assert c.get("/api/status").json()["status"] == "idle"


# --------------------------------------------------------------- import / publish
def import_body(tmp_path):
    from pulse.web.importer import collect

    seed(tmp_path / "src")
    (tmp_path / "src" / "taxonomy.json").write_text(
        '{"version":1,"created_at":"2026-11-30T00:00:00Z","source_run":"2026-W49",'
        '"themes":[{"id":"money","label":"Money movement"}]}', encoding="utf-8")
    return collect(tmp_path / "src", "2026-W49")


def test_import_requires_admin_token(tmp_path):
    c = hosted(tmp_path)
    body = import_body(tmp_path).model_dump()
    assert c.post("/api/admin/import/2026-W49", json=body).status_code == 401


def test_import_writes_run_and_taxonomy_then_page_has_data(tmp_path):
    c = hosted(tmp_path)
    body = import_body(tmp_path)
    r = c.post("/api/admin/import/2026-W49", json=body.model_dump(),
               headers={"Authorization": f"Bearer {ADMIN}"})
    assert r.status_code == 200 and "pulse.md" in r.json()["files"] and r.json()["taxonomy"]
    assert (tmp_path / "data" / "taxonomy.json").is_file()
    c.post("/api/login", json={"password": PW})
    d = c.get("/api/runs/2026-W49").json()
    assert d["stage"] == "composed" and d["pulse"]["passed"] is True


def test_import_refuses_raw_reviews_and_pii(tmp_path):
    from pulse.web.importer import ImportBody

    c = hosted(tmp_path)
    auth = {"Authorization": f"Bearer {ADMIN}"}
    raw = ImportBody(files={"raw_reviews.jsonl": "{}"}).model_dump()
    r = c.post("/api/admin/import/2026-W49", json=raw, headers=auth)
    assert r.status_code == 400 and "raw reviews" in r.json()["detail"]
    line = CleanReview(idx=0, source="play", rating=1, text_clean="call me on 9876543210 now",
                       date=NOW).model_dump_json()
    pii = ImportBody(files={"clean_reviews.jsonl": line}).model_dump()
    r = c.post("/api/admin/import/2026-W49", json=pii, headers=auth)
    assert r.status_code == 400 and "personal data" in r.json()["detail"]
    assert not (tmp_path / "data" / "runs" / "2026-W49").exists()


def test_publish_client_sends_bearer_and_files(tmp_path):
    import httpx

    from pulse.web.importer import publish

    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["path"] = request.url.path
        seen["files"] = sorted(json.loads(request.content)["files"])
        return httpx.Response(200, json={"ok": True, "files": seen["files"], "taxonomy": True})

    body = import_body(tmp_path)
    out = publish("https://api.example", "tok" * 12, "2026-W49", body,
                  http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert seen["auth"] == "Bearer " + "tok" * 12 and seen["path"] == "/api/admin/import/2026-W49"
    assert "raw_reviews.jsonl" not in seen["files"] and out["ok"]
