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

A second daemon thread, the ticker, never touches the database. Every
TICK_SECONDS it runs the registered window closers (for example the
rate-limit summary) and the once-per-window summary logger line, so both
keep coming while a database write is slow or stuck.

Shutdown (stop/flush) is bounded by one deadline in total. Rows the writer
took but had not finished, and rows still queued, are counted per lane as
shutdown_dropped (also part of dropped) and reported in one integers-only
logger line, so enqueued == written + dropped + write_failed + depth.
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
TICK_SECONDS = 5.0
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
    shutdown_dropped: int = 0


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
        tick_seconds: float = TICK_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop_event = threading.Event()
        # One drainer at a time (writer thread, shutdown drainer or a test).
        self._drain_lock = threading.Lock()
        # Rows taken off a lane and not yet counted as written or failed.
        # Kept on the queue object so a shutdown can count them as dropped.
        self._in_flight: deque[tuple[str, LogEntry]] = deque()
        self._tick_seconds = tick_seconds
        self._ticker: threading.Thread | None = None
        # Callables run by the ticker with force=False and by stop() with
        # force=True: each closes its own window when it has ended.
        self._window_closers: list[Callable[[bool], Any]] = []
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

    def add_window_closer(self, closer: Callable[[bool], Any]) -> None:
        with self._lock:
            self._window_closers.append(closer)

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
                    "shutdown_dropped": self._lane_counters[lane].shutdown_dropped,
                    "depth": len(self._lanes[lane])
                    + sum(1 for (name, _) in self._in_flight if name == lane),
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

    def ensure_writer(self) -> None:
        """Starts the writer and ticker threads unless a test runs the queue
        synchronously. Safe to call often."""
        if not self.synchronous_for_tests:
            self._ensure_writer()

    def _ensure_writer(self) -> None:
        if not self._start_writer:
            return
        writer_alive = self._thread is not None and self._thread.is_alive()
        ticker_alive = self._ticker is not None and self._ticker.is_alive()
        if writer_alive and ticker_alive:
            return
        with self._lock:
            if self._stopping:
                return
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="app-log-writer", daemon=True
                )
                self._thread.start()
            if self._ticker is None or not self._ticker.is_alive():
                self._ticker = threading.Thread(
                    target=self._run_ticker, name="app-log-ticker", daemon=True
                )
                self._ticker.start()

    def _take_batch_locked(self) -> None:
        """Whole audit lane first, then up to GENERAL_BATCH general rows,
        moved to the in-flight list."""
        audit = self._lanes[LANE_AUDIT]
        while audit:
            self._in_flight.append((LANE_AUDIT, audit.popleft()))
        general = self._lanes[LANE_GENERAL]
        for _ in range(min(GENERAL_BATCH, len(general))):
            self._in_flight.append((LANE_GENERAL, general.popleft()))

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

    def _pending_locked(self) -> int:
        return len(self._in_flight) + sum(len(q) for q in self._lanes.values())

    def drain_once(self, deadline: float | None = None) -> int:
        """Writes one batch in the calling thread. Returns rows attempted
        (negative count of failures if any failed). With a deadline
        (time.monotonic() value) it stops between rows once the deadline
        passes and leaves the rest in flight. Used by the writer thread, the
        shutdown drainer and tests."""
        self._maybe_enqueue_summary()
        if deadline is None:
            acquired = self._drain_lock.acquire()
        else:
            acquired = self._drain_lock.acquire(timeout=max(0.0, deadline - time.monotonic()))
        if not acquired:
            return 0
        try:
            with self._lock:
                if not self._in_flight:
                    self._take_batch_locked()
            attempted = 0
            failures = 0
            is_writer = threading.current_thread() is self._thread
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                if is_writer and self._stopping:
                    # stop() takes over the rest under its deadline.
                    break
                with self._lock:
                    if not self._in_flight:
                        break
                    item = self._in_flight[0]
                lane, entry = item
                attempted += 1
                try:
                    self._write_one(entry)
                except Exception as exc:
                    failures += 1
                    with self._lock:
                        if self._in_flight and self._in_flight[0] is item:
                            self._in_flight.popleft()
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
                        # A shutdown that already counted this row as
                        # dropped has removed it; it is not counted twice.
                        if self._in_flight and self._in_flight[0] is item:
                            self._in_flight.popleft()
                            self._lane_counters[lane].written += 1
            return attempted if not failures else -failures
        finally:
            self._drain_lock.release()

    def _drain_until(self, deadline: float) -> None:
        while time.monotonic() < deadline:
            with self._lock:
                if self._pending_locked() == 0:
                    return
            self.drain_once(deadline=deadline)

    def _run(self) -> None:
        backoff = 0.0
        while True:
            self._wake.wait(timeout=SUMMARY_WINDOW_SECONDS)
            self._wake.clear()
            if self._stopping:
                return
            while True:
                result = self.drain_once()
                if self._stopping:
                    return
                if result == 0:
                    backoff = 0.0
                    break
                if result < 0:
                    backoff = min(WRITE_BACKOFF_MAX_SECONDS, max(0.5, backoff * 2))
                    if self._stop_event.wait(backoff):
                        return

    def _run_ticker(self) -> None:
        while not self._stop_event.wait(self._tick_seconds):
            self.tick()

    def tick(self, force: bool = False) -> None:
        """Closes ended windows and emits the summary logger line. Never
        touches the database, so a stuck write cannot hold it up."""
        with self._lock:
            closers = list(self._window_closers)
        for closer in closers:
            try:
                closer(force)
            except Exception:  # a broken closer must not stop the ticker
                logger.warning("app_log_queue: window closer failed", exc_info=True)
        self._maybe_enqueue_summary()

    def _sweep_at_shutdown(self) -> int:
        """Counts every row still queued or in flight as dropped at shutdown
        and logs one integers-only line. Returns the number of rows."""
        with self._lock:
            per_lane = {lane: 0 for lane in LANES}
            while self._in_flight:
                lane, _ = self._in_flight.popleft()
                per_lane[lane] += 1
            for lane in LANES:
                queue = self._lanes[lane]
                per_lane[lane] += len(queue)
                queue.clear()
            for lane in LANES:
                counters = self._lane_counters[lane]
                counters.dropped += per_lane[lane]
                counters.shutdown_dropped += per_lane[lane]
            totals = {
                lane: {
                    "shutdown_dropped": self._lane_counters[lane].shutdown_dropped,
                    "enqueued": self._lane_counters[lane].enqueued,
                    "written": self._lane_counters[lane].written,
                    "dropped": self._lane_counters[lane].dropped,
                    "write_failed": self._lane_counters[lane].write_failed,
                }
                for lane in LANES
            }
        left = sum(per_lane.values())
        line = {"shutdown_dropped_now": left, "lanes": totals}
        if left:
            logger.warning("app_log_queue_shutdown %s", json.dumps(line, sort_keys=True))
        else:
            logger.info("app_log_queue_shutdown %s", json.dumps(line, sort_keys=True))
        return left

    def flush(self, deadline_seconds: float = SHUTDOWN_FLUSH_SECONDS) -> int:
        """Drains both lanes under a deadline that bounds the whole call:
        the writes run in a helper thread and this thread waits at most
        deadline_seconds. What is left (queued or in flight) is counted as
        dropped and shutdown_dropped. Returns the number of rows left."""
        end = time.monotonic() + deadline_seconds
        drainer = threading.Thread(
            target=self._drain_until, args=(end,), name="app-log-flush", daemon=True
        )
        drainer.start()
        drainer.join(timeout=max(0.0, end - time.monotonic()))
        return self._sweep_at_shutdown()

    def stop(self, deadline_seconds: float = SHUTDOWN_FLUSH_SECONDS) -> int:
        """Closes open windows, stops the threads and flushes, all within
        deadline_seconds. Returns the number of rows counted as dropped."""
        end = time.monotonic() + deadline_seconds
        self.tick(force=True)
        self._stopping = True
        self._stop_event.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            # The writer returns between rows once it sees _stopping; a write
            # that is stuck keeps it here until the deadline.
            thread.join(timeout=max(0.0, end - time.monotonic()))
        return self.flush(max(0.0, end - time.monotonic()))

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
            self._in_flight.clear()
            self._lane_counters = {lane: _LaneCounters() for lane in LANES}
            self._type_counts = {name: 0 for name in COUNTED_EVENT_TYPES}
            self._sources = _SourceWindow()
            self._aggregated_suppressed = 0
            self._last_summary_window = -1
            self._summary_dirty = False
            self._stopping = False
            self._stop_event.clear()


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
# Every statement on the writer's connection ends after this long (set on
# each new connection, see log_engine), and TCP keepalives notice a dead
# peer, so one write cannot hold the writer forever.
LOG_STATEMENT_TIMEOUT_MS = 5000
LOG_KEEPALIVES_IDLE_SECONDS = 10
LOG_KEEPALIVES_INTERVAL_SECONDS = 5
LOG_KEEPALIVES_COUNT = 3


def log_connect_args(url: str) -> dict[str, Any]:
    if not url.startswith("postgresql"):
        return {}
    return {
        "connect_timeout": LOG_CONNECT_TIMEOUT_SECONDS,
        "keepalives": 1,
        "keepalives_idle": LOG_KEEPALIVES_IDLE_SECONDS,
        "keepalives_interval": LOG_KEEPALIVES_INTERVAL_SECONDS,
        "keepalives_count": LOG_KEEPALIVES_COUNT,
    }

_log_engine = None


def log_engine():
    global _log_engine
    if _log_engine is None:
        from sqlalchemy import create_engine

        from app.settings import settings

        url = settings.DATABASE_URL
        connect_args = log_connect_args(url)
        _log_engine = create_engine(
            url,
            future=True,
            pool_size=LOG_POOL_SIZE,
            max_overflow=LOG_MAX_OVERFLOW,
            pool_timeout=LOG_POOL_TIMEOUT_SECONDS,
            connect_args=connect_args,
        )
        if url.startswith("postgresql"):
            from sqlalchemy import event

            event.listen(_log_engine, "connect", _set_statement_timeout)
    return _log_engine


def _set_statement_timeout(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"SET statement_timeout = {int(LOG_STATEMENT_TIMEOUT_MS)}")
    finally:
        cursor.close()
    dbapi_connection.commit()


def _log_session_factory() -> Callable[[], Any]:
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=log_engine(), autoflush=False, autocommit=False, future=True)
