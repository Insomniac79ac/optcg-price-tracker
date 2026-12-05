"""Application log queue: callers never wait on the database, lanes are
isolated and bounded, counters never drop."""

from __future__ import annotations

import ast
import asyncio
import json
import threading
import time
from pathlib import Path

import pytest

from app.models import AppLogEvent
from app.services import app_log_queue as alq
from app.services.app_log_queue import (
    AUDIT_AGGREGATED_LIMIT,
    AUDIT_CAPACITY,
    GENERAL_CAPACITY,
    AppLogQueue,
    LogEntry,
    get_queue,
)
from app.services.app_logging import (
    MAX_CONTEXT_SERIALIZED_BYTES,
    REDACTED_VALUE,
    log_exception,
    record_app_log,
)
from sqlalchemy.orm import sessionmaker

APP_DIR = Path(__file__).resolve().parents[1] / "app"


@pytest.fixture
def factory(db_session):
    return sessionmaker(bind=db_session.get_bind(), autoflush=False, autocommit=False)


def entry(event_type: str, **context) -> LogEntry:
    return LogEntry(level="info", service="api", event_type=event_type, message="m", context_json=context or None)


class BlockingFactory:
    """A session factory whose sessions block in commit until released."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.calls = 0

    def __call__(self):
        factory = self

        class _Session:
            def add(self, _row):
                pass

            def commit(self):
                factory.calls += 1
                factory.release.wait(timeout=30)

            def close(self):
                pass

        return _Session()


@pytest.fixture
def background_queue():
    """The shared queue in its production mode (writer thread), for tests
    that check the caller never writes."""
    queue = get_queue()
    queue.synchronous_for_tests = False
    yield queue
    queue.stop(0.5)
    queue.reset_for_tests()
    queue.synchronous_for_tests = True


def test_record_app_log_opens_no_session(background_queue, monkeypatch):
    import app.db as db_module

    def refuse(*_a, **_k):
        raise AssertionError("record_app_log opened a session")

    monkeypatch.setattr(db_module, "SessionLocal", refuse)
    monkeypatch.setattr(alq, "log_engine", refuse)
    blocker = BlockingFactory()
    background_queue.set_session_factory(blocker)

    started = time.perf_counter()
    record_app_log("warning", "api", "slow_request", "x", context={"path": "/p"})
    log_exception("api", "backup", "y", RuntimeError("boom"))

    async def from_loop():
        record_app_log("warning", "api", "slow_request", "z")

    asyncio.run(from_loop())
    assert time.perf_counter() - started < 0.5
    snap = background_queue.snapshot()
    assert snap["lanes"]["general"]["enqueued"] == 2
    assert snap["lanes"]["audit"]["enqueued"] == 1
    blocker.release.set()


def test_no_async_body_writes_to_the_database():
    """No async def body under app/ opens SessionLocal or commits; the log
    path goes through the queue only."""
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            for inner in ast.walk(node):
                if isinstance(inner, ast.Name) and inner.id in {"SessionLocal", "LogSessionLocal"}:
                    offenders.append(f"{path.name}:{inner.lineno}")
    assert offenders == []
    source = (APP_DIR / "services" / "app_logging.py").read_text(encoding="utf-8")
    assert "SessionLocal" not in source


def test_loop_never_stalls_while_the_writer_is_blocked(background_queue):
    blocker = BlockingFactory()
    background_queue.set_session_factory(blocker)
    worst = 0.0

    async def main():
        nonlocal worst
        stop = asyncio.Event()

        async def ticker():
            nonlocal worst
            while not stop.is_set():
                t0 = time.perf_counter()
                await asyncio.sleep(0.01)
                worst = max(worst, time.perf_counter() - t0)

        async def flood():
            for i in range(10_000):
                record_app_log("warning", "api", "slow_request", "slow")
                if i % 500 == 0:
                    await asyncio.sleep(0)
            for i in range(1_000):
                record_app_log("info", "api", "card_catalog_import", "admin action")
                if i % 100 == 0:
                    await asyncio.sleep(0)

        task = asyncio.create_task(ticker())
        await flood()
        stop.set()
        await task

    asyncio.run(main())
    blocker.release.set()
    assert worst < 0.25


def test_lane_isolation_and_writes_resume(db_session, factory):
    queue = AppLogQueue(session_factory=factory, start_writer=False)
    for _ in range(GENERAL_CAPACITY + 7):
        queue.enqueue(entry("slow_request"))
    assert queue.enqueue(entry("restore"))
    assert queue.enqueue(entry("admin_login_success"))
    assert queue.enqueue(entry("admin_login_failure"), source="ip-a")
    snap = queue.snapshot()
    assert snap["lanes"]["general"]["dropped"] == 7
    assert snap["lanes"]["audit"]["dropped"] == 0
    assert snap["lanes"]["audit"]["depth"] == 3
    # The writer resumes: audit rows first, all of them written.
    queue.drain_once()
    types = [r.event_type for r in db_session.query(AppLogEvent).all()]
    assert {"restore", "admin_login_success", "admin_login_failure"} <= set(types)


def test_reserved_audit_slots(factory):
    queue = AppLogQueue(session_factory=factory, start_writer=False)
    for i in range(AUDIT_AGGREGATED_LIMIT):
        assert queue.enqueue(entry("admin_login_failure"), source=f"ip-{i}")
    assert not queue.enqueue(entry("admin_login_failure"), source="ip-new")
    assert queue.enqueue(entry("card_identity_merge"))
    assert queue.enqueue(entry("log_queue_summary"))
    snap = queue.snapshot()
    assert snap["lanes"]["audit"]["dropped"] == 1
    assert snap["lanes"]["audit"]["depth"] == AUDIT_AGGREGATED_LIMIT + 2
    for _ in range(AUDIT_CAPACITY):
        queue.enqueue(entry("restore"))
    assert queue.snapshot()["lanes"]["audit"]["depth"] == AUDIT_CAPACITY


def test_per_source_aggregation(db_session, factory):
    queue = AppLogQueue(session_factory=factory, clock=lambda: 1000.0, start_writer=False)
    written = sum(queue.enqueue(entry("admin_login_failure"), source="one") for _ in range(1_000))
    assert written == 1
    assert queue.snapshot()["event_types"]["admin_login_failure"] == 1_000
    queue2 = AppLogQueue(session_factory=factory, clock=lambda: 1000.0, start_writer=False)
    accepted = 0
    for i in range(300):
        accepted += queue2.enqueue(entry("admin_login_throttled"), source=f"s{i}")
        queue2.drain_once()
    # 256 distinct sources, then one shared "other" key for the remaining 44.
    assert accepted == 257
    assert queue2.snapshot()["aggregated"] == 43


def test_rate_limit_summary_rows(db_session):
    from app.core import rate_limit as rl

    counts = rl.BlockedRequestCounts(clock=lambda: 60.0)
    for i in range(10_000):
        counts.record("public_read", f"ip:{i % 5_000}")
    summaries = counts.flush_window()
    assert len(summaries) == 1
    assert summaries[0]["distinct_sources"] == "1000+"
    assert summaries[0]["blocked_requests"] == 10_000
    assert len(summaries[0]["top_sources"]) == 3
    assert counts.snapshot()["rate_limit"]["public_read"]["blocked_requests"] == 10_000
    rows = db_session.query(AppLogEvent).filter_by(event_type="rate_limit_summary").all()
    assert len(rows) == 1
    assert rows[0].context_json["distinct_sources"] == "1000+"
    assert REDACTED_VALUE not in json.dumps(rows[0].context_json)


def test_counters_never_drop_and_unknown_types_are_other(factory):
    queue = AppLogQueue(session_factory=factory, start_writer=False)
    for _ in range(GENERAL_CAPACITY + 50):
        queue.enqueue(entry("made_up_event"))
    snap = queue.snapshot()
    general = snap["lanes"]["general"]
    assert general["enqueued"] + general["dropped"] == GENERAL_CAPACITY + 50
    assert snap["event_types"]["other"] == GENERAL_CAPACITY + 50
    assert "made_up_event" not in snap["event_types"]
    assert len(snap["event_types"]) == len(alq.COUNTED_EVENT_TYPES)


def test_limiter_maps_stay_bounded():
    from app.core.rate_limit import MAX_TRACKED_KEYS, RateLimiter

    limiter = RateLimiter()
    for i in range(50_000):
        result = limiter.check("public_read", f"ip:{i}")
        limiter.should_log_429("public_read", f"ip:{i}", result.window_index)
    assert len(limiter._state["public_read"]) <= MAX_TRACKED_KEYS + 1
    assert len(limiter._last_logged_window) <= MAX_TRACKED_KEYS


def test_size_caps(monkeypatch):
    queue = get_queue()
    monkeypatch.setattr(queue, "_ensure_writer", lambda: None)
    queue.synchronous_for_tests = False
    try:
        record_app_log("info", "api", "slow_request", "x" * 5000, context={"blob": "y" * 1_000_000})
        record_app_log("info", "api", "slow_request", "m", context={f"k{i}": i for i in range(100_000)})
        record_app_log("info", "api", "slow_request", "m", context={"api_token": "secret", "n": 1})
        entries = list(queue._lanes["general"])
    finally:
        queue.reset_for_tests()
        queue.synchronous_for_tests = True
    assert len(entries[0].message) <= 520
    for item in entries:
        assert len(json.dumps(item.context_json).encode()) <= MAX_CONTEXT_SERIALIZED_BYTES
    assert entries[2].context_json["api_token"] == REDACTED_VALUE


def test_writer_failure_counts_and_continues(db_session, factory):
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db down")
        return factory()

    queue = AppLogQueue(session_factory=flaky, start_writer=False)
    queue.enqueue(entry("restore"))
    queue.enqueue(entry("backup"))
    queue.drain_once()
    snap = queue.snapshot()
    assert snap["lanes"]["audit"]["write_failed"] == 1
    assert snap["lanes"]["audit"]["written"] == 1
    assert snap["lanes"]["audit"]["depth"] == 0


def test_log_engine_is_separate_and_small():
    from app import db

    engine = alq.log_engine()
    assert engine is not db.engine
    assert engine.pool.size() == 1
    assert engine.pool._max_overflow == 0
    assert engine.pool._timeout == 1
    assert engine.url.render_as_string(hide_password=False) == db.engine.url.render_as_string(hide_password=False)


class SlowFactory:
    """A session factory whose commit takes `seconds`, then succeeds."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.calls = 0

    def __call__(self):
        factory = self

        class _Session:
            def add(self, _row):
                pass

            def commit(self):
                factory.calls += 1
                time.sleep(factory.seconds)

            def close(self):
                pass

        return _Session()


def _balanced(lane: dict) -> bool:
    return lane["enqueued"] == lane["written"] + lane["dropped"] + lane["write_failed"] + lane["depth"]


def _wait_for(predicate, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_shutdown_flush_has_a_deadline():
    blocker = BlockingFactory()
    queue = AppLogQueue(session_factory=blocker, start_writer=False)
    for _ in range(5):
        queue.enqueue(entry("slow_request"))
    t0 = time.perf_counter()
    try:
        left = queue.flush(0.2)
        elapsed = time.perf_counter() - t0
        general = queue.snapshot()["lanes"]["general"]
    finally:
        blocker.release.set()
    # The first write never finished inside the deadline; all five rows are
    # counted as dropped at shutdown, and the call kept to its deadline.
    assert elapsed < 0.7
    assert left == 5
    assert general["shutdown_dropped"] == 5
    assert general["dropped"] == 5
    assert general["written"] == 0
    assert general["depth"] == 0
    assert _balanced(general)
    # The stuck write finishing later does not count the row a second time.
    assert _wait_for(lambda: blocker.calls == 1, 1.0)
    time.sleep(0.1)
    after = queue.snapshot()["lanes"]["general"]
    assert after["written"] == 0
    assert after["shutdown_dropped"] == 5
    assert _balanced(after)


def test_stop_keeps_deadline_and_counts_rows_the_writer_took(caplog):
    slow = SlowFactory(1.0)
    queue = AppLogQueue(session_factory=slow, start_writer=True, tick_seconds=60)
    queue.synchronous_for_tests = False
    for _ in range(10):
        queue.enqueue(entry("slow_request"))
    assert _wait_for(lambda: slow.calls >= 1, 2.0)
    caplog.set_level("INFO", logger="app.services.app_log_queue")
    t0 = time.perf_counter()
    left = queue.stop(2.0)
    elapsed = time.perf_counter() - t0
    general = queue.snapshot()["lanes"]["general"]
    assert elapsed < 2.5
    assert general["enqueued"] == 10
    assert general["depth"] == 0
    assert general["written"] >= 1
    assert general["shutdown_dropped"] == left
    assert general["written"] + general["shutdown_dropped"] == 10
    assert _balanced(general)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("app_log_queue_shutdown ")]
    assert len(lines) == 1
    payload = json.loads(lines[0].split(" ", 1)[1])
    assert payload["shutdown_dropped_now"] == left
    assert payload["lanes"]["general"]["shutdown_dropped"] == left
    assert all(isinstance(v, int) for lane in payload["lanes"].values() for v in lane.values())


def test_rate_limit_window_closes_without_a_later_block(db_session):
    from app.core import rate_limit as rl

    now = [61.0]
    counts = rl.BlockedRequestCounts(clock=lambda: now[0])
    for i in range(100):
        counts.record("public_read", f"ip:{i % 7}")
    assert counts.close_window(False) == []
    assert db_session.query(AppLogEvent).filter_by(event_type="rate_limit_summary").count() == 0
    now[0] = 61.0 + 29 * 60
    summaries = counts.close_window(False)
    assert len(summaries) == 1
    rows = db_session.query(AppLogEvent).filter_by(event_type="rate_limit_summary").all()
    assert len(rows) == 1
    assert rows[0].context_json["window_start"] == 60
    assert rows[0].context_json["blocked_requests"] == 100
    assert rows[0].context_json["distinct_sources"] == 7
    # Closing again writes nothing more.
    assert counts.close_window(False) == []
    assert db_session.query(AppLogEvent).filter_by(event_type="rate_limit_summary").count() == 1


def test_ticker_and_stop_close_the_rate_limit_window(monkeypatch):
    from app.core import rate_limit as rl

    emitted: list[dict] = []
    monkeypatch.setattr(rl, "_emit_rate_limit_summaries", lambda summaries: emitted.extend(summaries))
    now = [120.0]
    counts = rl.BlockedRequestCounts(clock=lambda: now[0])
    queue = AppLogQueue(session_factory=None, start_writer=True, tick_seconds=0.05)
    queue.synchronous_for_tests = False
    queue.add_window_closer(counts.close_window)
    try:
        counts.record("admin", "k1")
        queue.ensure_writer()
        time.sleep(0.2)
        assert emitted == []
        now[0] = 185.0
        assert _wait_for(lambda: len(emitted) == 1, 2.0)
        assert emitted[0]["window_start"] == 120
        assert emitted[0]["blocked_requests"] == 1
        # A block in the current window is written at stop, not lost.
        counts.record("admin", "k2")
        queue.stop(0.5)
        assert len(emitted) == 2
        assert emitted[1]["window_start"] == 180
    finally:
        queue.stop(0.1)


def test_summary_logger_line_while_a_write_is_stuck(caplog):
    blocker = BlockingFactory()
    queue = AppLogQueue(session_factory=blocker, start_writer=True, tick_seconds=0.05)
    queue.synchronous_for_tests = False
    caplog.set_level("WARNING", logger="app.services.app_log_queue")
    try:
        queue.enqueue(entry("slow_request"))
        assert _wait_for(lambda: blocker.calls == 1, 2.0)
        for _ in range(GENERAL_CAPACITY + 100):
            queue.enqueue(entry("slow_request"))

        def summary_lines():
            return [r.getMessage() for r in caplog.records if r.getMessage().startswith("app_log_queue_summary ")]

        assert _wait_for(lambda: len(summary_lines()) >= 1, 2.0)
        assert blocker.calls == 1
        payload = json.loads(summary_lines()[0].split(" ", 1)[1])
        assert payload["lanes"]["general"]["dropped"] == 100
        assert all(isinstance(v, int) for v in payload["lanes"]["general"].values())
    finally:
        blocker.release.set()
        queue.stop(0.5)


def test_log_engine_bounds_each_write():
    args = alq.log_connect_args("postgresql+psycopg://u:p@h:5432/d")
    assert args["connect_timeout"] == alq.LOG_CONNECT_TIMEOUT_SECONDS
    assert args["keepalives"] == 1
    assert args["keepalives_idle"] == 10
    assert args["keepalives_interval"] == 5
    assert args["keepalives_count"] == 3
    assert alq.log_connect_args("sqlite:///:memory:") == {}

    executed: list[str] = []

    class _Cursor:
        def execute(self, sql):
            executed.append(sql)

        def close(self):
            pass

    class _Conn:
        committed = False

        def cursor(self):
            return _Cursor()

        def commit(self):
            _Conn.committed = True

    alq._set_statement_timeout(_Conn(), None)
    assert executed == ["SET statement_timeout = 5000"]
    assert _Conn.committed


def test_summary_row_on_drops(db_session, factory):
    queue = AppLogQueue(session_factory=factory, clock=lambda: 120.0, start_writer=False)
    for _ in range(GENERAL_CAPACITY + 1):
        queue.enqueue(entry("slow_request"))
    queue.drain_once()
    rows = db_session.query(AppLogEvent).filter_by(event_type="log_queue_summary").all()
    assert len(rows) == 1
    context = rows[0].context_json
    assert context["lanes"]["general"]["dropped"] == 1
    assert all(isinstance(v, int) for v in context["lanes"]["general"].values())

