"""Bounded background writer for app_log_events rows.

record_app_log/log_exception (app.services.app_logging) never write to the
database in the caller's thread. They sanitize, count and enqueue; one
daemon thread owns its own one-connection engine and writes the rows. So no
caller, on the event loop or in a worker thread, ever waits on a database
connection to log something.

Two lanes, both bounded and thread-safe:

- audit lane (AUDIT_CAPACITY): admin sign-in events, admin actions, the
  per-window rate-limit summaries and the queue summaries. Rows that are
  aggregated per source (AGGREGATED_EVENT_TYPES) enqueue only while the lane
  is below AUDIT_AGGREGATED_LIMIT, so the last AUDIT_RESERVED slots stay
  free for admin actions, successes and summaries.
- general lane (GENERAL_CAPACITY): everything else. Filling it never touches
  audit capacity.

A full lane drops the row and counts it. Counters are plain integers kept
under a lock that is held only for the increment, never across IO, and are
never dropped or reset by queue pressure. snapshot() exposes integers only.
"""

from __future__ import annotations

import atexit
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)

AUDIT_CAPACITY = 256
AUDIT_RESERVED = 64
AUDIT_AGGREGATED_LIMIT = AUDIT_CAPACITY - AUDIT_RESERVED  # 192
GENERAL_CAPACITY = 500
GENERAL_BATCH = 50
WRITE_BACKOFF_MAX_SECONDS = 5.0
SHUTDOWN_FLUSH_SECONDS = 2.0
SUMMARY_WINDOW_SECONDS = 60
MAX_SOURCES_PER_WINDOW = 256
OTHER = "other"

LANE_AUDIT = "audit"
LANE_GENERAL = "general"
LANES = (LANE_AUDIT, LANE_GENERAL)

# Sign-in events written once per (event_type, ip_hash) per window; later
# ones in the window only raise a counter.
AGGREGATED_EVENT_TYPES = frozenset({"admin_login_failure", "admin_login_throttled"})

# Audit rows that are never aggregated.
AUDIT_EVENT_TYPES = frozenset(
    {
        "admin_login_success",
        "admin_login_redis_error",
        "backup",
        "restore",
        "card_catalog_import",
        "card_image_import",
        "import_validation",
        "card_identity_merge",
        "snkrdunk_matching",
        "source_mapping_confidence",
        "source_mapping_compatibility_card",
        "yuyutei_candidates",
        "cache_clear",
        "file_job_created",
        "file_job_started",
        "file_job_success",
        "file_job_failed",
        "file_job_cancelled",
        "file_job_cleanup_completed",
        "rate_limit_summary",
        "log_queue_summary",
    }
)

GENERAL_EVENT_TYPES = frozenset(
    {
        "slow_request",
        "response_size_warning",
        "rate_limit",
        "rate_limit_unverified_client",
        "cache",
        "lock_acquired",
        "lock_released",
        "lock_force_released",
        "lock_expired_cleanup",
        "lock_acquire_failed",
        "env_validation",
        "system_check",
        "startup",
    }
)

# Fixed set of counted event types; anything else is counted as OTHER, so
# the counter dict has a fixed size whatever callers pass.
COUNTED_EVENT_TYPES = tuple(
    sorted(AGGREGATED_EVENT_TYPES | AUDIT_EVENT_TYPES | GENERAL_EVENT_TYPES)
) + (OTHER,)


def lane_for(event_type: str) -> str:
    if event_type in AGGREGATED_EVENT_TYPES or event_type in AUDIT_EVENT_TYPES:
        return LANE_AUDIT
    return LANE_GENERAL


def counted_type(event_type: str) -> str:
    return event_type if event_type in COUNTED_EVENT_TYPES else OTHER


@dataclass
class LogEntry:
    level: str
    service: str
    event_type: str
    message: str
    context_json: Any = None
    traceback: str | None = None
    related_run_id: int | None = None
    related_entity_type: str | None = None
    related_entity_id: int | None = None

    def row_kwargs(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "service": self.service,
            "event_type": self.event_type,
            "message": self.message,
            "context_json": self.context_json,
            "traceback": self.traceback,
            "related_run_id": self.related_run_id,
            "related_entity_type": self.related_entity_type,
            "related_entity_id": self.related_entity_id,
        }


@dataclass
class _LaneCounters:
    enqueued: int = 0
    dropped: int = 0
    written: int = 0
    write_failed: int = 0


@dataclass
class _SourceWindow:
    window_index: int = -1
    # (event_type, source) -> count in this window
    counts: dict[tuple[str, str], int] = field(default_factory=dict)


class AppLogQueue:
    """Two bounded lanes, counters and one writer thread."""

    def __init__(
        self,
        session_factory: Callable[[], Any] | None = None,
        *,
        clock: Callable[[], float] = time.time,
        start_writer: bool = True,
    ) -> None:
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._lanes: dict[str, deque[LogEntry]] = {
            LANE_AUDIT: deque(),
            LANE_GENERAL: deque(),
        }
        self._capacity = {LANE_AUDIT: AUDIT_CAPACITY, LANE_GENERAL: GENERAL_CAPACITY}
        self._lane_counters = {lane: _LaneCounters() for lane in LANES}
        self._type_counts = {name: 0 for name in COUNTED_EVENT_TYPES}
        self._sources = _SourceWindow()
        self._aggregated_suppressed = 0
        self._session_factory = session_factory
        self._clock = clock
        self._start_writer = start_writer
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._last_summary_window = -1
        self._summary_dirty = False
        # Optional extra counters (fixed-name integers) from other modules,
        # e.g. rate-limit and 401 counters, merged into snapshot() and the
        # summary row.
        self._extra_snapshots: list[Callable[[], dict[str, Any]]] = []
        # Test suites that assert on app_log_events right after a call set
        # this; production never does. With it set, enqueue() writes in the
        # caller's thread instead of waking the writer thread.
        self.synchronous_for_tests = False

    # -- configuration ----------------------------------------------------

    def set_session_factory(self, session_factory: Callable[[], Any] | None) -> None:
        self._session_factory = session_factory

    def add_snapshot_source(self, source: Callable[[], dict[str, Any]]) -> None:
        with self._lock:
            self._extra_snapshots.append(source)

    # -- producer side (never blocks on IO) ---------------------------------

    def enqueue(self, entry: LogEntry, *, source: str | None = None) -> bool:
        """Adds one entry. Returns False when it was dropped or folded into
        a per-source counter. Holds the lock only for list and integer ops."""
        lane = lane_for(entry.event_type)
        name = counted_type(entry.event_type)
        with self._lock:
            self._type_counts[name] += 1
            if entry.event_type in AGGREGATED_EVENT_TYPES:
                if not self._first_in_window_locked(entry.event_type, source):
                    self._aggregated_suppressed += 1
                    self._summary_dirty = True
                    return False
                limit = AUDIT_AGGREGATED_LIMIT
            else:
                limit = self._capacity[lane]
            queue = self._lanes[lane]
            counters = self._lane_counters[lane]
            if len(queue) >= limit:
                counters.dropped += 1
                self._summary_dirty = True
                return False
            queue.append(entry)
            counters.enqueued += 1
        if self.synchronous_for_tests:
            self.drain_once()
            return True
        self._ensure_writer()
        self._wake.set()
        return True

    def _first_in_window_locked(self, event_type: str, source: str | None) -> bool:
        window_index = int(self._clock() // SUMMARY_WINDOW_SECONDS)
        window = self._sources
        if window.window_index != window_index:
            window.window_index = window_index
            window.counts = {}
        key_source = source if source else OTHER
        if (event_type, key_source) not in window.counts:
            distinct = {s for (_, s) in window.counts}
            if key_source not in distinct and len(distinct) >= MAX_SOURCES_PER_WINDOW:
                key_source = OTHER
        key = (event_type, key_source)
        seen = window.counts.get(key, 0)
        window.counts[key] = seen + 1
        return seen == 0

    # -- counters -----------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Integers only: no message text, no keys, no context."""
        with self._lock:
            lanes = {
                lane: {
                    "enqueued": self._lane_counters[lane].enqueued,
                    "dropped": self._lane_counters[lane].dropped,
                    "written": self._lane_counters[lane].written,
                    "write_failed": self._lane_counters[lane].write_failed,
                    "depth": len(self._lanes[lane]),
                    "capacity": self._capacity[lane],
                }
                for lane in LANES
            }
            event_types = dict(self._type_counts)
            suppressed = self._aggregated_suppressed
            extras = list(self._extra_snapshots)
        out: dict[str, Any] = {
            "lanes": lanes,
            "event_types": event_types,
            "aggregated": suppressed,
        }
        for source in extras:
            try:
                out.update(source())
            except Exception:  # a broken counter source must not break logging
                logger.warning("app_log_queue: snapshot source failed", exc_info=True)
        return out

    # -- writer side --------------------------------------------------------

    def _ensure_writer(self) -> None:
        if not self._start_writer:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            if self._stopping or (self._thread is not None and self._thread.is_alive()):
                return
            self._thread = threading.Thread(
                target=self._run, name="app-log-writer", daemon=True
            )
            self._thread.start()

    def _take_batch(self) -> list[tuple[str, LogEntry]]:
        """Whole audit lane first, then up to GENERAL_BATCH general rows."""
        with self._lock:
            batch: list[tuple[str, LogEntry]] = []
            audit = self._lanes[LANE_AUDIT]
            while audit:
                batch.append((LANE_AUDIT, audit.popleft()))
            general = self._lanes[LANE_GENERAL]
            for _ in range(min(GENERAL_BATCH, len(general))):
                batch.append((LANE_GENERAL, general.popleft()))
            return batch

    def _write_one(self, entry: LogEntry) -> None:
        from app.models import AppLogEvent

        factory = self._session_factory
        if factory is None:
            raise RuntimeError("app log writer has no session factory")
        db = factory()
        try:
            db.add(AppLogEvent(**entry.row_kwargs()))
            db.commit()
        finally:
            db.close()

    def drain_once(self) -> int:
        """Writes one batch in the calling thread. Returns rows attempted.
        Used by the writer thread, the shutdown flush and tests."""
        self._maybe_enqueue_summary()
        batch = self._take_batch()
        failures = 0
        for lane, entry in batch:
            try:
                self._write_one(entry)
            except Exception as exc:
                failures += 1
                with self._lock:
                    self._lane_counters[lane].write_failed += 1
                    self._summary_dirty = True
                logger.warning(
                    "app_log_queue: write failed (lane=%s event_type=%s error=%s); row dropped.",
                    lane,
                    counted_type(entry.event_type),
                    type(exc).__name__,
                )
            else:
                with self._lock:
                    self._lane_counters[lane].written += 1
        return len(batch) if not failures else -failures

    def _run(self) -> None:
        backoff = 0.0
        while True:
            self._wake.wait(timeout=SUMMARY_WINDOW_SECONDS)
            self._wake.clear()
            if self._stopping:
                return
            while True:
                result = self.drain_once()
                if result == 0:
                    backoff = 0.0
                    break
                if result < 0:
                    backoff = min(WRITE_BACKOFF_MAX_SECONDS, max(0.5, backoff * 2))
                    time.sleep(backoff)
                    if self._stopping:
                        return

    def flush(self, deadline_seconds: float = SHUTDOWN_FLUSH_SECONDS) -> int:
        """Drains both lanes in the calling thread under a deadline; what is
        left when the deadline passes is counted as dropped. Returns the
        number of rows left over."""
        end = time.monotonic() + deadline_seconds
        while time.monotonic() < end:
            with self._lock:
                pending = sum(len(q) for q in self._lanes.values())
            if pending == 0:
                return 0
            self.drain_once()
        with self._lock:
            left = 0
            for lane in LANES:
                queue = self._lanes[lane]
                self._lane_counters[lane].dropped += len(queue)
                left += len(queue)
                queue.clear()
        return left

    def stop(self, deadline_seconds: float = SHUTDOWN_FLUSH_SECONDS) -> int:
        self._stopping = True
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=deadline_seconds)
        left = self.flush(deadline_seconds)
        return left

    # -- summaries ----------------------------------------------------------

    def _maybe_enqueue_summary(self) -> None:
        """Once per window, when any drop or write failure happened, one
        integers-only log_queue_summary row (audit lane) and one JSON line
        through the Python logger (survives a database outage)."""
        window_index = int(self._clock() // SUMMARY_WINDOW_SECONDS)
        with self._lock:
            if not self._summary_dirty or window_index == self._last_summary_window:
                return
            self._last_summary_window = window_index
            self._summary_dirty = False
        snap = self.snapshot()
        summary = {
            "lanes": snap["lanes"],
            "aggregated": snap["aggregated"],
        }
        for key in ("rate_limit", "auth_rejections"):
            if key in snap:
                summary[key] = snap[key]
        logger.warning("app_log_queue_summary %s", json.dumps(summary, sort_keys=True))
        entry = LogEntry(
            level="warning",
            service="api",
            event_type="log_queue_summary",
            message="Application log queue counters.",
            context_json=summary,
        )
        with self._lock:
            queue = self._lanes[LANE_AUDIT]
            counters = self._lane_counters[LANE_AUDIT]
            self._type_counts["log_queue_summary"] += 1
            if len(queue) >= AUDIT_CAPACITY:
                counters.dropped += 1
                return
            queue.append(entry)
            counters.enqueued += 1

    def reset_for_tests(self) -> None:
        with self._lock:
            for queue in self._lanes.values():
                queue.clear()
            self._lane_counters = {lane: _LaneCounters() for lane in LANES}
            self._type_counts = {name: 0 for name in COUNTED_EVENT_TYPES}
            self._sources = _SourceWindow()
            self._aggregated_suppressed = 0
            self._last_summary_window = -1
            self._summary_dirty = False
            self._stopping = False


_default_queue: AppLogQueue | None = None
_default_lock = threading.Lock()


def get_queue() -> AppLogQueue:
    global _default_queue
    if _default_queue is None:
        with _default_lock:
            if _default_queue is None:
                _default_queue = AppLogQueue(session_factory=_log_session_factory())
                atexit.register(_default_queue.stop)
    return _default_queue


# The writer's own engine: same URL as the request engine (app.db), one
# connection, no overflow and a short wait, so logging never takes a
# connection from the request pool. Kept here, not in app.db, so the
# collectors' runtime inputs (they import app.db) do not change.
LOG_POOL_SIZE = 1
LOG_MAX_OVERFLOW = 0
LOG_POOL_TIMEOUT_SECONDS = 1
LOG_CONNECT_TIMEOUT_SECONDS = 5

_log_engine = None


def log_engine():
    global _log_engine
    if _log_engine is None:
        from sqlalchemy import create_engine

        from app.settings import settings

        url = settings.DATABASE_URL
        connect_args = {"connect_timeout": LOG_CONNECT_TIMEOUT_SECONDS} if url.startswith("postgresql") else {}
        _log_engine = create_engine(
            url,
            future=True,
            pool_size=LOG_POOL_SIZE,
            max_overflow=LOG_MAX_OVERFLOW,
            pool_timeout=LOG_POOL_TIMEOUT_SECONDS,
            connect_args=connect_args,
        )
    return _log_engine


def _log_session_factory() -> Callable[[], Any]:
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=log_engine(), autoflush=False, autocommit=False, future=True)
