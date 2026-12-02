"""Bounded background writer for app_log_events rows.

record_app_log (app.services.app_logging) never opens a database session. It
sanitizes, caps, counts and enqueues; one daemon thread owns its own small
engine and writes the rows. Producers never wait on IO: the lock below is held
only for in-memory work, every queue and every dict has a hard cap, and a slow
or failing database only fills the bounded lanes and raises counters.

Two lanes:
- audit (AUDIT_CAPACITY): admin actions, admin sign-in events, the per-window
  rate-limit summaries and the queue summaries. Sign-in failure and throttled
  rows are accepted only while the lane is below AUDIT_AGGREGATED_MAX_DEPTH, so
  the last slots stay free for rows that are never aggregated.
- general (GENERAL_CAPACITY): operational rows (slow requests, response size,
  locks, cache, ...) and the per-key rate-limit rows. Filling it never touches
  audit capacity.

Counters (per lane: enqueued, dropped, write_failed, depth; per event type:
count) are integers from a fixed set and are never dropped. They are served by
the admin-token gated GET /admin/rate-limit/log-queue.
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)

AUDIT_CAPACITY = 256
AUDIT_AGGREGATED_MAX_DEPTH = 192
GENERAL_CAPACITY = 500
GENERAL_BATCH = 50
WINDOW_SECONDS = 60
SOURCE_KEYS_PER_WINDOW = 256
RATE_LIMIT_DISTINCT_KEYS_MAX = 1000
WRITE_BACKOFF_MAX_SECONDS = 5.0
SHUTDOWN_FLUSH_SECONDS = 2.0
ENTRY_MAX_BYTES = 8 * 1024
MESSAGE_MAX_CHARS = 500
OTHER = "other"

# Rows aggregated per (event_type, source) per window; they also respect
# AUDIT_AGGREGATED_MAX_DEPTH.
AGGREGATED_EVENT_TYPES = frozenset({"admin_login_failure", "admin_login_throttled"})
# Rows that go to the audit lane and are never aggregated.
AUDIT_EVENT_TYPES = frozenset({
    "admin_login_success", "admin_login_redis_error",
    "restore", "backup", "card_catalog_import", "card_image_import", "import_validation",
    "card_identity_merge", "snkrdunk_matching", "source_mapping_confidence",
    "source_mapping_compatibility_card", "yuyutei_candidates", "cache_clear",
    "rate_limit_summary", "log_queue_summary", "admin_login_window_summary",
})
AUDIT_EVENT_PREFIXES = ("file_job_",)
# Fixed set of event type names the per-event counters know; anything else is "other".
KNOWN_EVENT_TYPES = frozenset(AGGREGATED_EVENT_TYPES | AUDIT_EVENT_TYPES | {
    "rate_limit", "rate_limit_unverified_client", "slow_request", "response_size_warning",
    "startup", "env_validation", "system_check", "file_job",
})
LANES = ("audit", "general")


def lane_for(event_type: str) -> str:
    if event_type in AGGREGATED_EVENT_TYPES or event_type in AUDIT_EVENT_TYPES:
        return "audit"
    if event_type.startswith(AUDIT_EVENT_PREFIXES):
        return "audit"
    return "general"


def counter_name(event_type: str) -> str:
    if event_type in KNOWN_EVENT_TYPES:
        return event_type
    if event_type.startswith(AUDIT_EVENT_PREFIXES):
        return "file_job"
    return OTHER


def _serialized_size(entry: dict[str, Any]) -> int:
    return len(json.dumps(entry, default=str, ensure_ascii=False).encode("utf-8"))


def cap_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """At most ENTRY_MAX_BYTES serialized: the message is cut to MESSAGE_MAX_CHARS,
    then context keys are dropped from the end and the context is marked."""
    message = entry.get("message") or ""
    if len(message) > MESSAGE_MAX_CHARS:
        entry["message"] = message[:MESSAGE_MAX_CHARS] + "...[truncated]"
    if _serialized_size(entry) <= ENTRY_MAX_BYTES:
        return entry
    context = entry.get("context_json")
    if isinstance(context, dict):
        keys = list(context)
        kept = dict(context)
        while keys and _serialized_size({**entry, "context_json": kept}) > ENTRY_MAX_BYTES:
            kept.pop(keys.pop())
        kept["[truncated]"] = True
        entry["context_json"] = kept
    elif context is not None:
        entry["context_json"] = {"[truncated]": True}
    if _serialized_size(entry) > ENTRY_MAX_BYTES:
        # Only the traceback can still be large here; keep the row, cut the traceback.
        budget = max(0, ENTRY_MAX_BYTES - _serialized_size({**entry, "traceback": ""}) - 32)
        tb = entry.get("traceback") or ""
        entry["traceback"] = tb[:budget] + "\n...[truncated]" if tb else tb
        if _serialized_size(entry) > ENTRY_MAX_BYTES:
            entry["context_json"] = {"[truncated]": True}
    return entry


@dataclass
class _LaneCounters:
    enqueued: int = 0
    dropped: int = 0
    write_failed: int = 0


@dataclass
class _GroupBlocks:
    blocked_requests: int = 0
    keys: dict[str, int] = field(default_factory=dict)
    keys_at_cap: bool = False


def key_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


class AppLogQueue:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._lanes: dict[str, deque] = {lane: deque() for lane in LANES}
        self._capacity = {"audit": AUDIT_CAPACITY, "general": GENERAL_CAPACITY}
        self._counters = {lane: _LaneCounters() for lane in LANES}
        self._event_counts: dict[str, int] = {}
        self._window = self._window_index()
        self._sources: dict[tuple[str, str], int] = {}
        self._rate_blocks: dict[str, _GroupBlocks] = {}
        self._summary_window = self._window
        self._last_summary_totals = (0, 0)
        self._pending_lines: list[str] = []
        self._thread: threading.Thread | None = None
        self._stop = False
        self.writer: Callable[[dict[str, Any]], None] | None = None
        # Tests that check row contents set this: each enqueue is drained in
        # the caller's thread. Never set in the running service.
        self.inline = False

    # --- producer side (never blocks on IO) --------------------------------

    def _window_index(self) -> int:
        return int(self._clock() // WINDOW_SECONDS)

    def _count_event(self, event_type: str) -> None:
        name = counter_name(event_type)
        self._event_counts[name] = self._event_counts.get(name, 0) + 1

    def _put_locked(self, lane: str, entry: dict[str, Any], *, aggregated: bool = False) -> bool:
        queue = self._lanes[lane]
        limit = AUDIT_AGGREGATED_MAX_DEPTH if aggregated else self._capacity[lane]
        if len(queue) >= limit:
            self._counters[lane].dropped += 1
            return False
        queue.append(entry)
        self._counters[lane].enqueued += 1
        return True

    def submit(self, entry: dict[str, Any]) -> bool:
        """Enqueue one sanitized row. Returns False when it was dropped or folded
        into a per-source counter. Never raises, never waits on IO."""
        event_type = str(entry.get("event_type") or "")
        lane = lane_for(event_type)
        with self._lock:
            self._roll_window_locked()
            self._count_event(event_type)
            if event_type in AGGREGATED_EVENT_TYPES:
                context = entry.get("context_json") or {}
                source = context.get("ip_hash") if isinstance(context, dict) else None
                key = (event_type, str(source) if source is not None else OTHER)
                if key not in self._sources and len(self._sources) >= SOURCE_KEYS_PER_WINDOW:
                    key = (event_type, OTHER)
                seen = self._sources.get(key, 0)
                self._sources[key] = seen + 1
                accepted = False if seen else self._put_locked(lane, entry, aggregated=True)
            else:
                accepted = self._put_locked(lane, entry)
        self._flush_lines()
        self._after_submit()
        return accepted

    def note_rate_limited(self, group: str, key: str) -> None:
        """One blocked request. Counted per group, never dropped; the per-window
        summary row carries the totals and the top 3 key hashes."""
        with self._lock:
            self._roll_window_locked()
            blocks = self._rate_blocks.setdefault(group, _GroupBlocks())
            blocks.blocked_requests += 1
            hashed = key_hash(key)
            if hashed in blocks.keys:
                blocks.keys[hashed] += 1
            elif len(blocks.keys) < RATE_LIMIT_DISTINCT_KEYS_MAX:
                blocks.keys[hashed] = 1
            else:
                blocks.keys_at_cap = True
        self._flush_lines()

    def _after_submit(self) -> None:
        if self.inline:
            self.drain()
            return
        self._ensure_started()
        self._wake.set()

    # --- windows and summaries ---------------------------------------------

    def _roll_window_locked(self) -> None:
        window = self._window_index()
        if window == self._window:
            return
        self._emit_window_summaries_locked()
        self._window = window

    def _emit_window_summaries_locked(self) -> None:
        suppressed: dict[str, list[int]] = {}
        for (event_type, source), count in self._sources.items():
            row = suppressed.setdefault(event_type, [0, 0, 0])
            row[0] += count
            row[1] += 1
            row[2] += count if source == OTHER else 0
        for event_type, (events, sources, other) in sorted(suppressed.items()):
            if events <= sources:
                continue  # every source wrote its one row; nothing was folded
            self._count_event("admin_login_window_summary")
            self._put_locked("audit", {
                "level": "warning", "service": "api", "event_type": "admin_login_window_summary",
                "message": f"{event_type}: {events} events from {sources} sources in one window.",
                "context_json": {"event_type": event_type, "events": events, "sources": sources,
                                 "events_from_other": other, "window_seconds": WINDOW_SECONDS},
            })
        self._sources = {}
        for group, blocks in sorted(self._rate_blocks.items()):
            if not blocks.blocked_requests:
                continue
            top = sorted(blocks.keys.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            distinct: int | str = (f"{RATE_LIMIT_DISTINCT_KEYS_MAX}+" if blocks.keys_at_cap
                                   else len(blocks.keys))
            self._count_event("rate_limit_summary")
            self._put_locked("audit", {
                "level": "warning", "service": "api", "event_type": "rate_limit_summary",
                "message": f"Rate limit: {blocks.blocked_requests} blocked requests in group '{group}' in one window.",
                "context_json": {"group": group, "blocked_requests": blocks.blocked_requests,
                                 "distinct_keys": distinct,
                                 "top_keys": [{"key_hash": k, "count": c} for k, c in top],
                                 "window_seconds": WINDOW_SECONDS},
            })
        self._rate_blocks = {}
        self._queue_summary_locked()

    def _queue_summary_locked(self) -> None:
        dropped = sum(c.dropped for c in self._counters.values())
        failed = sum(c.write_failed for c in self._counters.values())
        if (dropped, failed) == self._last_summary_totals:
            return
        self._last_summary_totals = (dropped, failed)
        numbers = self._snapshot_locked()
        # Second sink that survives a database outage; written after the lock is released.
        self._pending_lines.append(json.dumps({"event": "log_queue_summary", **numbers}, sort_keys=True))
        self._count_event("log_queue_summary")
        self._put_locked("audit", {
            "level": "warning", "service": "api", "event_type": "log_queue_summary",
            "message": "Application log queue counters.",
            "context_json": numbers,
        })

    def tick(self) -> None:
        with self._lock:
            self._roll_window_locked()
        self._flush_lines()

    def _flush_lines(self) -> None:
        if not self._pending_lines:
            return
        with self._lock:
            lines, self._pending_lines = self._pending_lines, []
        for line in lines:
            logger.warning("app_log_queue %s", line)

    # --- counters ------------------------------------------------------------

    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "lanes": {
                lane: {
                    "enqueued": self._counters[lane].enqueued,
                    "dropped": self._counters[lane].dropped,
                    "write_failed": self._counters[lane].write_failed,
                    "depth": len(self._lanes[lane]),
                    "capacity": self._capacity[lane],
                }
                for lane in LANES
            },
            "event_types": dict(sorted(self._event_counts.items())),
            "rate_limit_blocked": {
                group: {
                    "blocked_requests": blocks.blocked_requests,
                    "distinct_keys": len(blocks.keys),
                    "distinct_keys_at_cap": int(blocks.keys_at_cap),
                }
                for group, blocks in sorted(self._rate_blocks.items())
            },
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    # --- writer side -------------------------------------------------------

    def _next_locked(self, general_budget: int) -> tuple[str, dict[str, Any]] | None:
        if self._lanes["audit"]:
            return "audit", self._lanes["audit"].popleft()
        if general_budget > 0 and self._lanes["general"]:
            return "general", self._lanes["general"].popleft()
        return None

    def drain(self, deadline: float | None = None) -> int:
        """Write queued rows: the whole audit lane first, then up to GENERAL_BATCH
        general rows, repeated until both are empty or the deadline passes. A row
        whose write fails is counted and dropped, never re-queued."""
        written = 0
        failures = 0
        while True:
            budget = GENERAL_BATCH
            progressed = False
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    return written
                with self._lock:
                    item = self._next_locked(budget)
                if item is None:
                    break
                lane, entry = item
                if lane == "general":
                    budget -= 1
                progressed = True
                try:
                    (self.writer or _default_writer)(entry)
                    written += 1
                except Exception:  # noqa: BLE001 - logging must never raise
                    failures += 1
                    with self._lock:
                        self._counters[lane].write_failed += 1
                    logger.warning("app_log_queue: write failed for event_type=%s",
                                   counter_name(str(entry.get("event_type") or "")))
                    if not self.inline and not self._stop:
                        time.sleep(min(WRITE_BACKOFF_MAX_SECONDS, 0.5 * failures))
            if not progressed:
                return written

    def _run(self) -> None:
        while not self._stop:
            self._wake.wait(timeout=1.0)
            self._wake.clear()
            try:
                self.tick()
                self.drain()
            except Exception:  # noqa: BLE001 - the writer thread must survive
                logger.warning("app_log_queue: writer loop error", exc_info=True)

    def _ensure_started(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(target=self._run, name="app-log-writer", daemon=True)
            self._thread.start()

    def shutdown(self, timeout: float = SHUTDOWN_FLUSH_SECONDS) -> int:
        """Flush both lanes within `timeout`; whatever is left is counted as dropped."""
        self._stop = True
        self._wake.set()
        deadline = time.monotonic() + timeout
        thread = self._thread
        if thread is None or not thread.is_alive():
            # No writer thread: flush from a helper thread so a stuck write
            # cannot hold the caller past the deadline.
            thread = threading.Thread(target=self.drain, kwargs={"deadline": deadline},
                                      name="app-log-flush", daemon=True)
            thread.start()
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
        with self._lock:
            left = 0
            for lane in LANES:
                remaining = len(self._lanes[lane])
                self._counters[lane].dropped += remaining
                self._lanes[lane].clear()
                left += remaining
        return left

    def reset_for_tests(self) -> None:
        self.shutdown(timeout=0.5)
        self.__init__(self._clock)


def _default_writer(entry: dict[str, Any]) -> None:
    from app.services import app_logging

    app_logging.write_row(entry)


def running_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


log_queue = AppLogQueue()
# Command-line jobs that log and exit (market index snapshot, image mirror, ...)
# flush their queued rows before the interpreter stops the daemon writer.
atexit.register(log_queue.shutdown)
