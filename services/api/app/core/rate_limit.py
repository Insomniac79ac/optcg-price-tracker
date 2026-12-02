"""In-memory per-IP request rate limiting - no external dependency (no
Redis, no third-party library). Acceptable for a single-server deployment,
where all requests land on the same process; state lives in a module-level
dict, so a multi-instance/distributed deployment would need to move this to
a reverse proxy or a shared store (Redis) instead - see 'Rate limiting' in
docs/deployment.md.

Requests are classified into one of four route groups (see classify_route)
based on path + method, each with its own limit/window read live from
Settings (so tests can monkeypatch settings.RATE_LIMIT_* and see the change
immediately, and so RATE_LIMIT_ENABLED=false can be toggled without a
restart). Within a group, requests are keyed by client address (or, for
/me, by the signed-in collector - see _rate_limit_key) using a fixed window
counter: cheap, bounded memory, and precise enough for basic abuse
hardening (as opposed to a sliding-log window, which would need unbounded
per-IP timestamp lists).

The client address comes from app.core.client_ip (the platform client-IP
header, validated; a shared strict key when it is missing or invalid outside
development). ClientKeyCounts below reports, per process, how requests were
keyed since process start, for GET /admin/rate-limit/status.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import jwt

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.client_ip import PLATFORM_HEADER, UNVERIFIED, UNVERIFIED_KEY, ClientAddress, resolve_client
from app.core.collector_token import verify_collector_token
from app.services.app_log_queue import log_queue
from app.services.app_logging import record_app_log
from app.settings import settings

# --- route classification ------------------------------------------------

# Endpoints requiring the admin token - /admin/* by prefix, plus
# /snkrdunk/candidates* which is admin-token-gated (see
# app.api.snkrdunk_candidates) despite not living under /admin in the URL.
# Both Cache-Control: no-store (app.core.security_headers) and the "admin"
# rate-limit group use this same boundary.
ADMIN_PATH_PREFIXES = ("/admin", "/snkrdunk")

# Exact paths that move data in bulk (CSV import/export, backup
# export/validate/restore, the db-backups listing) - stricter/lower limit
# than the general "admin" or "public_read" groups they'd otherwise fall
# into, since these are the most expensive/sensitive operations to abuse.
IMPORT_EXPORT_PATHS = frozenset(
    {
        "/admin/backup/export",
        "/admin/backup/validate",
        "/admin/backup/restore",
        "/admin/db-backups",
    }
)

# The signed-in collector's own data (app.accounts.router, prefix /me).
# Writes go to "collection_write", reads to "public_read"; the account export
# (JSON and per-section CSV) and account deletion go to the strictest
# "import_export" group. Every /me request is keyed by the collector it is
# for, not by IP: the website calls /me server-to-server, so every collector
# arrives from the same few platform egress addresses.
ME_PREFIX = "/me"

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Never rate limited - Docker/Compose healthchecks poll this frequently and
# it does no work worth protecting.
EXEMPT_PATHS = frozenset({"/health"})


def is_admin_path(path: str) -> bool:
    return path.startswith(ADMIN_PATH_PREFIXES)


def classify_route(path: str, method: str) -> str | None:
    """Maps a request to one of the four rate-limit groups, or None if it
    isn't rate limited at all (health check, or a non-/me write endpoint
    outside the groups the spec defines - deliberately left uncovered rather
    than guessing at a group for them)."""
    if path in EXEMPT_PATHS:
        return None
    if path in IMPORT_EXPORT_PATHS:
        return "import_export"
    if is_admin_path(path):
        return "admin"
    if is_me_path(path):
        if is_me_account_path(path, method):
            return "import_export"
        if method in WRITE_METHODS:
            return "collection_write"
    if method == "GET":
        return "public_read"
    return None


def is_me_path(path: str) -> bool:
    return path == ME_PREFIX or path.startswith(ME_PREFIX + "/")


def is_me_account_path(path: str, method: str) -> bool:
    """Account export (GET /me/export, /me/export/<section>.csv) and account
    deletion (DELETE /me): the most expensive and most sensitive /me calls."""
    if method == "DELETE" and path.rstrip("/") == ME_PREFIX:
        return True
    return method == "GET" and (path == "/me/export" or path.startswith("/me/export/"))


@dataclass(frozen=True)
class GroupConfig:
    group: str
    limit: int
    window_seconds: int


# window_seconds per group is fixed (matches the spec's "per 5 minutes" /
# "per 10 minutes" wording); only the limit itself is configurable via
# Settings, read live so tests/ops can change it without restarting.
_WINDOW_SECONDS = {
    "public_read": 300,
    "collection_write": 300,
    "admin": 300,
    "import_export": 600,
}


def _limit_for(group: str) -> int:
    return {
        "public_read": settings.RATE_LIMIT_PUBLIC_READ_PER_5M,
        "collection_write": settings.RATE_LIMIT_COLLECTION_WRITE_PER_5M,
        "admin": settings.RATE_LIMIT_ADMIN_PER_5M,
        "import_export": settings.RATE_LIMIT_IMPORT_EXPORT_PER_10M,
    }[group]


def group_config(group: str) -> GroupConfig:
    return GroupConfig(group=group, limit=_limit_for(group), window_seconds=_WINDOW_SECONDS[group])


ALL_GROUPS: tuple[str, ...] = ("public_read", "collection_write", "admin", "import_export")


# --- in-memory fixed-window counters -------------------------------------


# Upper bound on the keys each in-memory dict below holds, so many distinct
# keys cannot grow memory without limit.
MAX_TRACKED_KEYS = 10_000
PRUNE_FRACTION = 0.1


def _evict_oldest(mapping: dict) -> None:
    """Drop the oldest inserted keys until PRUNE_FRACTION of the cap is free."""
    target = int(MAX_TRACKED_KEYS * (1 - PRUNE_FRACTION))
    excess = len(mapping) - target
    if excess <= 0:
        return
    for key in [k for _, k in zip(range(excess), mapping)]:
        del mapping[key]


@dataclass
class _WindowState:
    window_index: int
    count: int


class RateLimiter:
    """Fixed-window counter per (group, client IP). A single asyncio event
    loop processes requests cooperatively, so plain dict access here needs
    no locking - see the module docstring for why this doesn't extend to
    multiple worker processes/instances."""

    def __init__(self) -> None:
        self._state: dict[str, dict[str, _WindowState]] = {g: {} for g in ALL_GROUPS}
        # Tracks the last window_index a 429 was logged for, per (group, ip)
        # - caps app_log_events writes to at most one per route group/IP/
        # window instead of one per rejected request (see record repeated_429).
        self._last_logged_window: dict[tuple[str, str], int] = {}

    def check(self, group: str, client_ip: str) -> "RateLimitResult":
        cfg = group_config(group)
        now = time.time()
        window_index = int(now // cfg.window_seconds)
        window_start = window_index * cfg.window_seconds
        reset_at = window_start + cfg.window_seconds

        bucket = self._state[group]
        state = bucket.get(client_ip)
        if state is None or state.window_index != window_index:
            if state is None and len(bucket) >= MAX_TRACKED_KEYS:
                self._prune_bucket(bucket, window_index)
            state = _WindowState(window_index=window_index, count=0)
            bucket[client_ip] = state

        state.count += 1
        allowed = state.count <= cfg.limit
        remaining = max(0, cfg.limit - state.count)

        return RateLimitResult(
            allowed=allowed,
            limit=cfg.limit,
            remaining=remaining,
            reset_at=reset_at,
            retry_after_seconds=max(1, math.ceil(reset_at - now)),
            window_index=window_index,
        )

    @staticmethod
    def _prune_bucket(bucket: dict[str, "_WindowState"], window_index: int) -> None:
        """At the key cap: drop entries from other windows; if that frees less than
        PRUNE_FRACTION of the cap, also drop the oldest inserted entries down to
        that headroom, so a full scan happens at most once per that many new keys."""
        for key in [k for k, s in bucket.items() if s.window_index != window_index]:
            del bucket[key]
        _evict_oldest(bucket)

    def should_log_429(self, group: str, client_ip: str, window_index: int) -> bool:
        key = (group, client_ip)
        if self._last_logged_window.get(key) == window_index:
            return False
        logged = self._last_logged_window
        if key not in logged and len(logged) >= MAX_TRACKED_KEYS:
            for stale in [k for k, w in logged.items() if w != window_index]:
                del logged[stale]
            _evict_oldest(logged)
        logged[key] = window_index
        return True

    def active_keys(self, group: str) -> int:
        """Number of distinct client IPs with a live (non-expired) counter
        in this group right now - prunes expired entries as a side effect,
        so this also bounds the dict's memory over time."""
        cfg = group_config(group)
        now = time.time()
        current_window = int(now // cfg.window_seconds)
        bucket = self._state[group]
        expired = [ip for ip, state in bucket.items() if state.window_index != current_window]
        for ip in expired:
            del bucket[ip]
        return len(bucket)

    def reset(self) -> None:
        """Test-only: clears all counters and 429-log dedupe state."""
        self._state = {g: {} for g in ALL_GROUPS}
        self._last_logged_window = {}


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_at: float
    retry_after_seconds: int
    window_index: int


_limiter = RateLimiter()


# The shared unverified key is logged at most once per this many seconds.
UNVERIFIED_LOG_WINDOW_SECONDS = 300


class ClientKeyCounts:
    """How requests were keyed since this process started: integers only,
    never an address or a digest of one. Per process (per replica, and per
    worker if more than one), like the limiter itself. Guarded by a lock
    because sync routes run in a thread pool."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reset_locked()

    def _reset_locked(self) -> None:
        self.started_at = datetime.now(timezone.utc)
        self.platform_header = 0
        self.unverified = 0
        self.mismatch = 0
        self._last_unverified_log_window: int | None = None

    def record(self, client: ClientAddress) -> bool:
        """Counts one classified request. Returns True when this is the first
        unverified request in the current log window (caller logs it)."""
        with self._lock:
            if client.source == PLATFORM_HEADER:
                self.platform_header += 1
                if client.mismatch:
                    self.mismatch += 1
            elif client.source == UNVERIFIED:
                self.unverified += 1
                window = int(time.time() // UNVERIFIED_LOG_WINDOW_SECONDS)
                if self._last_unverified_log_window != window:
                    self._last_unverified_log_window = window
                    return True
            return False

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "started_at": self.started_at.isoformat(),
                "platform_header_requests": self.platform_header,
                "unverified_requests": self.unverified,
                "mismatch_requests": self.mismatch,
            }

    def reset(self) -> None:
        with self._lock:
            self._reset_locked()


_counts = ClientKeyCounts()


def reset_rate_limits() -> None:
    """Test hook - see tests/conftest.py."""
    _limiter.reset()
    _counts.reset()


def rate_limit_status() -> dict:
    return {
        "enabled": settings.RATE_LIMIT_ENABLED,
        "windows": [
            {
                "group": group,
                "limit": group_config(group).limit,
                "window_seconds": group_config(group).window_seconds,
                "active_keys": _limiter.active_keys(group),
            }
            for group in ALL_GROUPS
        ],
        **_counts.snapshot(),
    }


def _collector_key(request: Request) -> str | None:
    """Rate-limit key for a /me request: a digest of the collector subject in a
    bearer token that passes the same verifier as
    app.auth.require_current_user (app.core.collector_token; the route also
    requires an email claim). None when it does not verify; such a
    request is keyed by IP and is refused with 401 by the route itself."""
    secret = settings.API_JWT_SECRET
    authorization = request.headers.get("authorization") or ""
    if not secret or not authorization.startswith("Bearer "):
        return None
    try:
        payload = verify_collector_token(authorization.removeprefix("Bearer ").strip(), secret)
    except jwt.InvalidTokenError:
        return None
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub:
        return None
    return "user:" + hashlib.sha256(sub.encode()).hexdigest()[:32]


def _rate_limit_key(request: Request, client: ClientAddress) -> str:
    if is_me_path(request.url.path):
        key = _collector_key(request)
        if key:
            return key
    # Prefixed so a client-supplied value can never name a collector's
    # "user:" bucket. Each process keeps its own counters - see 'Rate
    # limiting' in docs/deployment.md.
    return "ip:" + client.key


def _log_key(key: str) -> str:
    """The rate-limit key as written to logs: client addresses are hashed
    (same truncated-digest convention as app.api.admin_login), the shared
    unverified key and collector digests are written as they are."""
    if key.startswith("ip:") and key != "ip:" + UNVERIFIED_KEY:
        return "ip:" + hashlib.sha256(key[3:].encode("utf-8")).hexdigest()[:16]
    return key


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        group = classify_route(request.url.path, request.method)
        if group is None:
            return await call_next(request)

        # Counted even while the limiter is disabled, so the status page
        # still shows how requests would be keyed.
        client = resolve_client(request)
        first_unverified = _counts.record(client)

        if not settings.RATE_LIMIT_ENABLED:
            return await call_next(request)

        if first_unverified:
            record_app_log(
                "warning",
                "api",
                "rate_limit_unverified_client",
                f"Request keyed to ip:{UNVERIFIED_KEY} for group '{group}'.",
                context={"group": group},
            )

        key = _rate_limit_key(request, client)
        result = _limiter.check(group, key)

        if not result.allowed:
            log_queue.note_rate_limited(group, _log_key(key))
            if _limiter.should_log_429(group, key, result.window_index):
                record_app_log(
                    "warning",
                    "api",
                    "rate_limit",
                    f"Rate limit exceeded for group '{group}' from {_log_key(key)}.",
                    context={"group": group, "limit": result.limit},
                )
            response: Response = JSONResponse(
                status_code=429,
                content={
                    "detail": "Rate limit exceeded",
                    "retry_after_seconds": result.retry_after_seconds,
                },
            )
            response.headers["Retry-After"] = str(result.retry_after_seconds)
        else:
            response = await call_next(request)

        response.headers["X-RateLimit-Limit"] = str(result.limit)
        response.headers["X-RateLimit-Remaining"] = str(result.remaining)
        response.headers["X-RateLimit-Reset"] = str(int(result.reset_at))
        return response
