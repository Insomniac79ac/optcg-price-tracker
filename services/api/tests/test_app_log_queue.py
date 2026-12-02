"""Application log rows go through a bounded background writer
(app.services.app_log_queue): producers never open a session or wait on IO,
lanes and dicts are capped, counters never drop."""

from __future__ import annotations

import ast
import asyncio
import json
import threading
import time
from pathlib import Path

import pytest

import app.services.app_logging as app_logging
from app.core.rate_limit import MAX_TRACKED_KEYS, RateLimiter
from app.services.app_logging import (
    LOG_MAX_OVERFLOW,
    LOG_POOL_SIZE,
    LOG_POOL_TIMEOUT_SECONDS,
    log_engine_options,
)
from app.services import app_log_queue as q
from app.services.app_log_queue import (
    AUDIT_AGGREGATED_MAX_DEPTH,
    AUDIT_CAPACITY,
    ENTRY_MAX_BYTES,
    GENERAL_CAPACITY,
    SOURCE_KEYS_PER_WINDOW,
    AppLogQueue,
    cap_entry,
)

APP = Path(__file__).resolve().parents[1] / "app"


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def row(event_type: str, **context) -> dict:
    return {"level": "info", "service": "api", "event_type": event_type, "message": "m",
            "context_json": context or None, "traceback": None, "related_run_id": None,
            "related_entity_type": None, "related_entity_id": None}


@pytest.fixture
def queue():
    clock = Clock()
    lq = AppLogQueue(clock=clock)
    lq.clock = clock
    written: list[dict] = []
    gate = threading.Event()
    gate.set()

    def writer(entry):
        gate.wait()
        written.append(entry)

    lq.writer = writer
    lq.written = written
    lq.gate = gate
    yield lq
    gate.set()
    lq.shutdown(timeout=0.5)


@pytest.fixture
def global_queue(monkeypatch):
    """The process queue as the running service uses it (no inline writes)."""
    q.log_queue.reset_for_tests()
    q.log_queue.inline = False
    written: list[dict] = []
    q.log_queue.writer = written.append
    yield q.log_queue, written
    q.log_queue.reset_for_tests()
    q.log_queue.inline = True


def fill(lq: AppLogQueue, event_type: str, n: int, **context) -> None:
    for _ in range(n):
        lq.submit(row(event_type, **context))


def test_record_app_log_and_log_exception_open_no_session(global_queue, monkeypatch, client):
    lq, written = global_queue

    def refuse():
        raise AssertionError("a producer opened a session")

    monkeypatch.setattr(app_logging, "LogSessionLocal", refuse)
    lq.writer = lambda entry: None
    lq._ensure_started = lambda: None  # keep rows queued so they can be counted
    app_logging.record_app_log("info", "api", "slow_request", "sync caller")
    app_logging.log_exception("api", "backup", "sync caller", ValueError("x"))

    async def from_async():
        app_logging.record_app_log("info", "api", "slow_request", "async caller")

    asyncio.run(from_async())
    snap = lq.snapshot()
    assert snap["lanes"]["general"]["depth"] == 2
    assert snap["lanes"]["audit"]["depth"] == 1
    # A middleware path (request timing logs a slow request) also only enqueues.
    from app.settings import settings
    monkeypatch.setattr(settings, "SLOW_REQUEST_MS", -1)
    monkeypatch.setattr(settings, "SLOW_REQUEST_LOGGING_ENABLED", True)
    client.get("/version")
    assert lq.snapshot()["lanes"]["general"]["depth"] >= 3


def _calls(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            names.add(func.id if isinstance(func, ast.Name) else getattr(func, "attr", ""))
    return names


def test_no_async_body_or_log_producer_opens_a_database_session():
    blocking = {"SessionLocal", "LogSessionLocal", "write_row", "Session", "connect", "execute", "commit"}
    found = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                hits = _calls(node) & {"SessionLocal", "LogSessionLocal", "write_row"}
                if hits:
                    found.append(f"{path.relative_to(APP)}:{node.lineno} {node.name} calls {sorted(hits)}")
    tree = ast.parse((APP / "services/app_logging.py").read_text())
    producers = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for name in ("record_app_log", "log_exception", "_entry", "sanitize_context"):
        hits = _calls(producers[name]) & blocking
        if hits:
            found.append(f"app_logging.{name} calls {sorted(hits)}")
    assert found == []


def test_the_event_loop_never_stalls_while_the_writer_is_blocked(queue):
    queue.gate.clear()  # every write blocks until the end of the test
    queue._ensure_started()
    worst = 0.0

    async def main():
        nonlocal worst
        stop = asyncio.Event()

        async def ticker():
            nonlocal worst
            while not stop.is_set():
                start = time.monotonic()
                await asyncio.sleep(0.01)
                worst = max(worst, time.monotonic() - start - 0.01)

        async def flood():
            for i in range(11_000):
                queue.submit(row("backup" if i % 11 == 0 else "slow_request"))
                if i % 200 == 0:
                    await asyncio.sleep(0)
            stop.set()

        await asyncio.gather(ticker(), flood())

    asyncio.run(main())
    assert worst < 0.25
    snap = queue.snapshot()
    assert snap["lanes"]["general"]["dropped"] > 0


def test_a_full_general_lane_never_touches_audit_capacity(queue):
    queue.gate.clear()
    queue.inline = False
    queue._ensure_started = lambda: None
    fill(queue, "slow_request", GENERAL_CAPACITY + 40)
    fill(queue, "backup", 10)
    queue.submit(row("admin_login_failure", ip_hash="a"))
    snap = queue.snapshot()
    assert snap["lanes"]["general"]["dropped"] == 40
    assert snap["lanes"]["audit"]["depth"] == 11
    queue.gate.set()
    queue.drain()
    audit_written = [r for r in queue.written if r["event_type"] != "slow_request"]
    assert len(audit_written) == 11


def test_sign_in_rows_leave_the_reserved_audit_slots_free(queue):
    queue._ensure_started = lambda: None
    for i in range(AUDIT_AGGREGATED_MAX_DEPTH):
        queue.submit(row("admin_login_failure", ip_hash=f"s{i}"))
    assert queue.submit(row("admin_login_failure", ip_hash="one-more")) is False
    assert queue.submit(row("restore")) is True
    assert queue.submit(row("log_queue_summary")) is True
    snap = queue.snapshot()
    assert snap["lanes"]["audit"]["dropped"] == 1
    assert snap["lanes"]["audit"]["depth"] == AUDIT_AGGREGATED_MAX_DEPTH + 2


def test_sign_in_rows_are_aggregated_per_source_and_window(queue):
    queue._ensure_started = lambda: None
    fill(queue, "admin_login_failure", 1000, ip_hash="same")
    assert queue.snapshot()["lanes"]["audit"]["depth"] == 1
    assert queue.snapshot()["event_types"]["admin_login_failure"] == 1000
    for i in range(299):
        queue.submit(row("admin_login_failure", ip_hash=f"k{i}"))
    # 1 + 299 = 300 distinct sources; the 256 cap folds the rest into "other".
    assert len(queue._sources) == SOURCE_KEYS_PER_WINDOW + 1
    assert queue._sources[("admin_login_failure", "other")] == 300 - SOURCE_KEYS_PER_WINDOW
    queue.clock.now += 61
    queue.tick()
    summaries = [r for r in queue._lanes["audit"] if r["event_type"] == "admin_login_window_summary"]
    assert len(summaries) == 1
    assert summaries[0]["context_json"]["events"] == 1299


def test_rate_limit_summary_per_group_with_exact_counters(queue):
    queue._ensure_started = lambda: None
    for i in range(10_000):
        queue.note_rate_limited("public_read", f"ip:{i % 5000}")
    snap = queue.snapshot()["rate_limit_blocked"]["public_read"]
    assert snap == {"blocked_requests": 10_000, "distinct_keys": 1000, "distinct_keys_at_cap": 1}
    queue.clock.now += 61
    queue.tick()
    rows = [r for r in queue._lanes["audit"] if r["event_type"] == "rate_limit_summary"]
    assert len(rows) == 1
    ctx = rows[0]["context_json"]
    assert ctx["blocked_requests"] == 10_000
    assert ctx["distinct_keys"] == "1000+"
    assert len(ctx["top_keys"]) == 3 and all(len(k["key_hash"]) == 16 for k in ctx["top_keys"])
    assert "ip:" not in json.dumps(ctx)


def test_counters_never_drop_and_unknown_event_types_are_other(queue):
    queue._ensure_started = lambda: None
    fill(queue, "slow_request", GENERAL_CAPACITY + 7)
    fill(queue, "made_up_event", 3)
    for i in range(50):
        queue.submit(row(f"made_up_{i}"))
    snap = queue.snapshot()
    general = snap["lanes"]["general"]
    assert general["enqueued"] + general["dropped"] == GENERAL_CAPACITY + 7 + 3 + 50
    assert snap["event_types"]["slow_request"] == GENERAL_CAPACITY + 7
    assert snap["event_types"]["other"] == 53
    assert set(snap["event_types"]) <= q.KNOWN_EVENT_TYPES | {"other", "file_job"}


def test_rate_limiter_dicts_stay_bounded():
    limiter = RateLimiter()
    for i in range(50_000):
        result = limiter.check("public_read", f"ip:{i}")
        limiter.should_log_429("public_read", f"ip:{i}", result.window_index)
    assert len(limiter._state["public_read"]) <= MAX_TRACKED_KEYS
    assert len(limiter._last_logged_window) <= MAX_TRACKED_KEYS


def test_entries_are_capped_and_secrets_stay_redacted():
    huge = {"blob": "x" * 1_000_000, "api_key": "should-not-appear"}
    many = {f"k{i}": i for i in range(100_000)}
    for context in (huge, many):
        entry = app_logging._entry("info", "api", "slow_request", "y" * 5000, context=context,
                                   traceback="t" * 20_000, related_run_id=None,
                                   related_entity_type=None, related_entity_id=None)
        assert len(json.dumps(entry, default=str, ensure_ascii=False).encode()) <= ENTRY_MAX_BYTES
        assert len(entry["message"]) <= 520
        assert "should-not-appear" not in json.dumps(entry)
    assert cap_entry(row("slow_request", a=1)) == row("slow_request", a=1)


def test_a_failing_write_is_counted_not_requeued_and_the_next_row_is_tried(queue, monkeypatch):
    queue._ensure_started = lambda: None
    monkeypatch.setattr(q.time, "sleep", lambda s: None)
    calls = []

    def writer(entry):
        calls.append(entry["message"])
        if entry["message"] == "bad":
            raise RuntimeError("db down")

    queue.writer = writer
    queue.submit({**row("slow_request"), "message": "bad"})
    queue.submit({**row("slow_request"), "message": "good"})
    queue.drain()
    assert calls == ["bad", "good"]
    snap = queue.snapshot()["lanes"]["general"]
    assert snap["write_failed"] == 1 and snap["depth"] == 0


def test_the_log_engine_is_one_connection_with_a_short_wait():
    options = log_engine_options("postgresql+psycopg://u:p@db.invalid:5432/x")
    assert (options["pool_size"], options["max_overflow"]) == (LOG_POOL_SIZE, LOG_MAX_OVERFLOW) == (1, 0)
    assert options["pool_timeout"] == LOG_POOL_TIMEOUT_SECONDS == 1
    assert 0 < options["connect_args"]["connect_timeout"] <= 10
    source = (APP / "services/app_logging.py").read_text()
    # Same URL source as the request engine (app.db).
    assert "url = url or settings.DATABASE_URL" in source
    assert "settings.DATABASE_URL" in (APP / "db.py").read_text()


def test_shutdown_flushes_within_the_deadline_and_counts_the_rest(queue):
    queue._ensure_started = lambda: None
    fill(queue, "slow_request", 5)
    assert queue.shutdown(timeout=1.0) == 0
    assert len(queue.written) == 5
    queue.gate.clear()
    fill(queue, "slow_request", 3)
    blocker = threading.Thread(target=queue.drain, daemon=True)
    blocker.start()  # first write blocks; the other two stay queued
    time.sleep(0.05)
    start = time.monotonic()
    left = queue.shutdown(timeout=0.2)
    assert time.monotonic() - start < 1.0
    # One row is held by the stuck write, one by the flush helper; the third is counted.
    assert left == 1
    assert queue.snapshot()["lanes"]["general"]["dropped"] == 1
    queue.gate.set()


def test_status_route_is_integers_only_and_needs_the_admin_token(client):
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).get("/admin/rate-limit/log-queue").status_code == 401
    app_logging.record_app_log("warning", "api", "rate_limit", "Rate limit exceeded from ip:abc.",
                               context={"group": "public_read"})
    response = client.get("/admin/rate-limit/log-queue")
    assert response.status_code == 200

    def leaves(value):
        if isinstance(value, dict):
            for v in value.values():
                yield from leaves(v)
        else:
            yield value

    body = response.json()
    assert all(isinstance(v, int) and not isinstance(v, bool) for v in leaves(body))
    assert "abc" not in response.text and "exceeded" not in response.text


def test_import_time_rows_use_the_log_engine_or_the_queue(global_queue, monkeypatch):
    lq, written = global_queue
    direct = []
    monkeypatch.setattr(app_logging, "write_row", direct.append)
    lq._ensure_started = lambda: None
    app_logging.record_startup_log("critical", "api", "startup", "no loop")
    assert [r["message"] for r in direct] == ["no loop"]

    async def with_loop():
        app_logging.record_startup_log("critical", "api", "startup", "loop")

    asyncio.run(with_loop())
    assert len(direct) == 1
    assert lq.snapshot()["lanes"]["general"]["depth"] == 1
    main_source = (APP / "main.py").read_text()
    assert "record_app_log(" not in main_source


def test_single_sign_in_events_still_produce_their_rows(db_session):
    from app.models import AppLogEvent

    for event_type, level in (("admin_login_failure", "warning"), ("admin_login_throttled", "warning"),
                              ("admin_login_success", "info")):
        app_logging.record_app_log(level, "api", event_type, "m",
                                   context={"email_hash": "e", "ip_hash": "i"})
    rows = db_session.query(AppLogEvent).order_by(AppLogEvent.id).all()
    assert [(r.event_type, r.level) for r in rows] == [
        ("admin_login_failure", "warning"), ("admin_login_throttled", "warning"), ("admin_login_success", "info")]
    assert all(set(r.context_json) == {"email_hash", "ip_hash"} for r in rows)


def test_a_process_that_logs_and_exits_still_writes_its_rows(tmp_path):
    import subprocess
    import sys

    out = tmp_path / "rows.txt"
    code = (
        "from app.services.app_log_queue import log_queue\n"
        "from app.services.app_logging import record_app_log\n"
        f"log_queue.writer = lambda e: open({str(out)!r}, 'a').write(e['message'] + '\\n')\n"
        "for i in range(3):\n"
        "    record_app_log('info', 'api', 'slow_request', f'row {i}')\n"
    )
    subprocess.run([sys.executable, "-c", code], cwd=APP.parent, check=True, timeout=60)
    assert out.read_text().splitlines() == ["row 0", "row 1", "row 2"]
