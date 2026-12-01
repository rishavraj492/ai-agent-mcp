"""Web security pieces: config from env, signed session cookies, rate limits, origins.

Two modes:
- **local** (no PULSE_UI_PASSWORD): only requests from this machine are served, as
  with `python -m pulse web` on 127.0.0.1.
- **password** (PULSE_UI_PASSWORD set): every /api route needs a session cookie from
  POST /api/login. The cookie is HttpOnly, SameSite=Lax, Secure on non-local hosts,
  signed with HMAC-SHA256 (PULSE_SESSION_SECRET) and expires after 7 days.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from urllib.parse import urlparse

from fastapi import Request

log = logging.getLogger("pulse.web")

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SESSION_COOKIE = "pulse_session"
SESSION_DAYS = 7


@dataclass
class WebConfig:
    ui_password: str | None = None
    session_secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    admin_token: str | None = None
    allowed_origins: list[str] = field(default_factory=list)  # e.g. https://app.vercel.app
    serve_static: bool = True
    # Tests only: treat every client as local in local mode.
    trust_all_clients: bool = False

    @property
    def password_mode(self) -> bool:
        return bool(self.ui_password)

    @classmethod
    def from_env(cls) -> WebConfig:
        secret = os.getenv("PULSE_SESSION_SECRET", "").strip()
        password = os.getenv("PULSE_UI_PASSWORD", "").strip() or None
        if password and len(secret) < 32:
            log.warning("PULSE_SESSION_SECRET missing or short: using a random one, so "
                        "sessions reset when the server restarts")
        return cls(
            ui_password=password,
            session_secret=secret.encode() if len(secret) >= 32 else secrets.token_bytes(32),
            admin_token=os.getenv("PULSE_ADMIN_TOKEN", "").strip() or None,
            allowed_origins=[o.strip().rstrip("/") for o in
                             os.getenv("PULSE_ALLOWED_ORIGINS", "").split(",") if o.strip()],
            serve_static=os.getenv("SERVE_STATIC", "true").strip().lower() != "false",
        )


# ------------------------------------------------------------------- sessions
def _sign(secret: bytes, expires: int) -> str:
    return hmac.new(secret, f"pulse-session:{expires}".encode(), hashlib.sha256).hexdigest()


def make_session(secret: bytes, now: float | None = None) -> str:
    now = time.time() if now is None else now
    expires = int(now + SESSION_DAYS * 86400)
    return f"{expires}.{_sign(secret, expires)}"


def valid_session(secret: bytes, token: str | None, now: float | None = None) -> bool:
    if not token or "." not in token:
        return False
    expires_s, sig = token.split(".", 1)
    now = time.time() if now is None else now
    if not expires_s.isdigit() or int(expires_s) < now:
        return False
    return hmac.compare_digest(sig, _sign(secret, int(expires_s)))


def password_ok(expected: str, given: str) -> bool:
    return hmac.compare_digest(expected.encode(), (given or "").encode())


def bearer_ok(expected: str | None, header: str | None) -> bool:
    if not expected or not header or not header.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(expected.encode(), header[7:].strip().encode())


# ---------------------------------------------------------------- request info
def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def is_local_client(request: Request) -> bool:
    return (request.client.host if request.client else "") in LOCAL_HOSTS \
        and "x-forwarded-for" not in request.headers


def origin_allowed(request: Request, cfg: WebConfig) -> bool:
    """Write routes accept no Origin (curl, same-origin GET-like) or an allowed one."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    if urlparse(origin).hostname in LOCAL_HOSTS:
        return True
    return origin.rstrip("/") in cfg.allowed_origins


def cookie_secure(request: Request) -> bool:
    return (request.url.hostname or "") not in LOCAL_HOSTS


# ------------------------------------------------------------------ rate limit
class RateLimiter:
    """Sliding window per key, in memory (one Railway instance)."""

    def __init__(self, limit: int, seconds: float):
        self.limit, self.seconds = limit, seconds
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = now if now is not None else time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] >= self.seconds:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True
