"""The catalogue import's apply transaction against real PostgreSQL.

An apply plans, counts, writes and counts again in ONE transaction at
REPEATABLE READ, so the untouched-table guard compares two counts from one
snapshot: commits by other sessions (collectors writing prices, the daily
market-index snapshot, mapping writers) are invisible to both counts, while
the import's own writes still move them. Exact count equality is kept.

Plan tests 1 to 6 and review tests 7 to 14 (see private review) are numbered
in each test's docstring. Every concurrent write here is made from a second
connection that commits inside the apply's real window: after the pre count
and before the post count.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import import_frozen_bandai_to_canonical_staging as runner
from app.services import canonical_import_apply as A
from tests.test_canonical_import_apply_postgres import (  # noqa: F401 - fixtures
    HEAD,
    SNAPSHOT_ID,
    _alembic,
    _entries_by_id,
    _fingerprint,
    _new_database,
    _plan,
    _seed_existing_print,
)

APP_ROOT = Path(__file__).resolve().parents[1] / "app"

PRICE_ROW = (
    "INSERT INTO price_observations (source_id, price_type, price_jpy) "
    "VALUES ((SELECT min(id) FROM sources), 'sell', 100)"
)
MAPPING_ROW = (
    "INSERT INTO source_card_mappings (source_id, source_card_id) "
    "VALUES ((SELECT min(id) FROM sources), 'concurrent-writer')"
)
SNAPSHOT_ROW = (
    "INSERT INTO market_index_snapshots (card_print_id, calculated_at, snapshot_date, "
    "calculation_method, source_count, coverage_status, confidence, index_version, "
    "source_semantics_version, provenance) VALUES ((SELECT min(id) FROM card_prints), "
    "now(), current_date, 'concurrent-writer', 0, 'none', 'low', 1, 1, '{}'::jsonb)"
)
GUARDED_ROWS = {
    "price_observations": PRICE_ROW,
    "source_card_mappings": MAPPING_ROW,
    "market_index_snapshots": SNAPSHOT_ROW,
}
RELEASE_PRODUCT_ROW = (
    "INSERT INTO release_products (source_catalogue, display_name, first_seen_name, "
    "source_series_id, source_url) VALUES ('writer', 'w', 'w', '999999', "
    "'https://example.invalid/concurrent-writer')"
)
CATALOGUE = ("release_products", "canonical_cards", "card_prints")


@pytest.fixture
def db():
    database = _new_database("opcg_test_import_repeatable_read")
    _alembic(database.url, "upgrade", HEAD)
    _seed_existing_print(database)
    try:
        yield database
    finally:
        database.close()


def _commit_elsewhere(db, sql: str) -> None:
    """A second session's write, committed before this returns."""
    with db.engine.begin() as conn:
        conn.execute(text(sql))


def _applier(session, *, pinning=None):
    return A.CanonicalImportApplier(
        session,
        _plan(session),  # the planner's first query starts the snapshot
        pinning=pinning
        or A.ApplyPinning(snapshot_identity=SNAPSHOT_ID, expected_db_revision=HEAD),
        environment="test",
        entries=_entries_by_id(),
    )


def _in_window(applier, step: str, action):
    """Runs `action(applier)` inside the apply's window, before `step`.

    Every step hooked here runs after the pre count and before the post count.
    """
    original = getattr(applier, step)

    def hooked(*args, **kwargs):
        action(applier)
        return original(*args, **kwargs)

    setattr(applier, step, hooked)


def _run(db, *, engine=None, before=None, step="_backfill_existing_metadata", pinning=None):
    with Session(engine or db.engine) as session:
        applier = _applier(session, pinning=pinning)
        if before is not None:
            _in_window(applier, step, before)
        return applier.run(apply=True)


def _failed(db, **kwargs) -> A.ApplyReport:
    with pytest.raises(A.ApplyRunFailed) as excinfo:
        _run(db, **kwargs)
    return excinfo.value.report


def _catalogue(db) -> dict:
    fingerprint = _fingerprint(db)
    return {table: fingerprint[table] for table in CATALOGUE}


# --- plan tests 1 to 3, review test 9: the guard, other sessions vs own writes


def test_1_a_price_committed_by_another_session_during_the_apply_does_not_trip_it(db):
    """1. A collector commits a price_observations row inside the window; the
    apply commits and reports pre = post for that table."""
    before = _fingerprint(db)["counts"]

    report = _run(db, before=lambda _a: _commit_elsewhere(db, PRICE_ROW))

    assert report.applied is True
    assert report.card_prints_created > 0
    assert report.pre_counts["price_observations"] == before["price_observations"]
    # post_counts is read after commit, in a new snapshot that sees the row
    assert _fingerprint(db)["counts"]["price_observations"] == before["price_observations"] + 1


@pytest.mark.parametrize("table", ["source_card_mappings", "market_index_snapshots"])
def test_2_the_other_guarded_tables_committed_by_another_session_do_not_trip_it(db, table):
    """2. The same for source_card_mappings and market_index_snapshots."""
    before = _fingerprint(db)["counts"]

    report = _run(db, before=lambda _a: _commit_elsewhere(db, GUARDED_ROWS[table]))

    assert report.applied is True
    assert _fingerprint(db)["counts"][table] == before[table] + 1


def test_3_a_price_written_by_the_import_itself_still_trips_the_guard(db):
    """3. The import's own session inserts one price_observations row."""
    before = _fingerprint(db)

    report = _failed(db, before=lambda a: a._session.execute(text(PRICE_ROW)))

    assert report.rollback_reason == "untouched_table_changed"
    assert "price_observations" in report.rollback_detail
    assert report.applied is False
    assert _fingerprint(db) == before


@pytest.mark.parametrize("table", sorted(GUARDED_ROWS))
def test_9_an_own_write_to_each_guarded_table_trips_the_guard(db, table):
    """9. Test 3 for all three guarded tables, one own write each."""
    assert set(GUARDED_ROWS) == set(A.UNTOUCHED_TABLES)
    before = _fingerprint(db)

    report = _failed(db, before=lambda a: a._session.execute(text(GUARDED_ROWS[table])))

    assert report.rollback_reason == "untouched_table_changed"
    assert table in report.rollback_detail
    assert _fingerprint(db) == before


def test_10_an_own_insert_masked_by_another_sessions_delete_still_trips_the_guard(db):
    """10. Own insert plus another session's committed delete in the window:
    the counts would cancel out under per-statement snapshots; here they do not."""
    _commit_elsewhere(db, PRICE_ROW)
    before_catalogue = _catalogue(db)
    before_prices = _fingerprint(db)["counts"]["price_observations"]

    def own_insert_and_foreign_delete(applier):
        applier._session.execute(text(PRICE_ROW))
        _commit_elsewhere(
            db, "DELETE FROM price_observations WHERE id = (SELECT min(id) FROM price_observations)"
        )

    report = _failed(db, before=own_insert_and_foreign_delete)

    assert report.rollback_reason == "untouched_table_changed"
    assert f"from {before_prices} to {before_prices + 1}" in report.rollback_detail
    assert _catalogue(db) == before_catalogue
    # the other session's delete stands; the import's insert was rolled back
    assert _fingerprint(db)["counts"]["price_observations"] == before_prices - 1


# --- plan test 4, review tests 7, 8 and 11: the level and the one snapshot


def test_4_an_apply_not_at_repeatable_read_aborts_before_any_write(db):
    """4. A READ COMMITTED apply session is refused and writes nothing."""
    before = _fingerprint(db)
    read_committed = create_engine(db.url)
    try:
        report = _failed(db, engine=read_committed)
    finally:
        read_committed.dispose()

    assert report.rollback_reason == A.ABORT_ISOLATION_LEVEL
    assert report.rollback_context == {"transaction_isolation": "read committed"}
    assert report.applied is False
    assert report.card_prints_created == 0
    assert _fingerprint(db) == before


def test_7_the_level_is_checked_in_the_apply_transaction_before_any_count(db):
    """7. The check runs in the same transaction, before the lock and the pre
    count: no count(*) and no write ran before it, and pre_counts is empty."""
    read_committed = create_engine(db.url)
    statements: list[str] = []
    try:
        with Session(read_committed) as session:
            applier = _applier(session)

            @event.listens_for(read_committed, "before_cursor_execute")
            def _capture(_conn, _cursor, statement, *_rest):
                statements.append(statement)

            with pytest.raises(A.ApplyRunFailed) as excinfo:
                applier.run(apply=True)
    finally:
        read_committed.dispose()

    report = excinfo.value.report
    assert report.rollback_reason == A.ABORT_ISOLATION_LEVEL
    assert report.pre_counts == {}
    assert "transaction_isolation" in statements[0]
    # the only statements after it are the post-rollback receipt counts
    for statement in statements[1:]:
        assert statement.startswith("SELECT count(*) FROM ")
    assert not any("advisory" in s or s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                   for s in statements)


def test_8_the_real_factory_gives_repeatable_read_and_keeps_the_dry_run_read_only(db):
    """8. _session_factory: apply engines run at REPEATABLE READ with the
    importer timeouts; dry run engines stay read-only at the server default."""
    apply_engine = runner._session_factory(db.url, read_only=False)
    dry_engine = runner._session_factory(db.url, read_only=True)
    try:
        with Session(apply_engine) as session:
            assert session.execute(text("SHOW transaction_isolation")).scalar_one() == "repeatable read"
            assert session.execute(text("SHOW statement_timeout")).scalar_one() == "5min"
            assert session.execute(text("SHOW lock_timeout")).scalar_one() == "30s"
            assert session.execute(text("SHOW transaction_read_only")).scalar_one() == "off"
        with Session(dry_engine) as session:
            assert session.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
            assert session.execute(text("SHOW transaction_isolation")).scalar_one() == "read committed"
            assert session.execute(text("SHOW statement_timeout")).scalar_one() == "5min"
    finally:
        apply_engine.dispose()
        dry_engine.dispose()


def test_8_the_level_is_set_on_the_engine_and_never_per_transaction():
    """8. SET TRANSACTION is refused once the planner has queried, so the
    import never uses it; the engine carries the level."""
    for name in (
        "services/canonical_import_apply.py",
        "import_frozen_bandai_to_canonical_staging.py",
        "apply_canonical_print_import.py",
    ):
        source = (APP_ROOT / name).read_text(encoding="utf-8").upper()
        assert "SET TRANSACTION" not in source, name
    assert A.APPLY_ISOLATION_LEVEL == "REPEATABLE READ"


def test_11_pre_and_post_counts_are_read_in_one_snapshot(db):
    """11. The snapshot read at the pre count equals the one at the post count."""
    seen: list[str | None] = []
    with Session(db.engine) as session:
        applier = _applier(session)
        original = applier._snapshot_marker

        def recording():
            seen.append(original())
            return seen[-1]

        applier._snapshot_marker = recording
        _in_window(applier, "_backfill_existing_metadata", lambda _a: _commit_elsewhere(db, PRICE_ROW))
        report = applier.run(apply=True)

    assert report.applied is True
    assert len(seen) == 2 and seen[0] is not None
    assert seen[0] == seen[1]


def test_11_a_commit_between_the_pre_and_post_count_aborts(db):
    """11. A forced commit in the window starts a new snapshot; the run aborts."""

    def forced_commit(applier):
        applier._session.commit()
        _commit_elsewhere(db, PRICE_ROW)

    report = _failed(db, before=forced_commit)

    assert report.rollback_reason == A.ABORT_SNAPSHOT_CHANGED
    assert report.applied is False
    context = report.rollback_context
    assert context["snapshot_at_pre"] != context["snapshot_at_post"]


# --- plan test 5, review test 12, and the named database receipts


def _seeded_print_id(db) -> int:
    with db.engine.connect() as conn:
        return conn.execute(text("SELECT min(id) FROM card_prints")).scalar_one()


def test_5_12_a_concurrent_update_to_a_row_the_apply_updates_gives_a_receipt(db):
    """5 and 12. Another session updates the print the apply backfills: the
    apply rolls back with serialization_failure, writes nothing, does not retry."""
    print_id = _seeded_print_id(db)
    before_counts = _fingerprint(db)["counts"]
    executions: list[int] = []

    with Session(db.engine) as session:
        applier = _applier(session)
        original_execute = applier._execute

        def counted(*args, **kwargs):
            executions.append(1)
            return original_execute(*args, **kwargs)

        applier._execute = counted
        _in_window(
            applier,
            "_backfill_existing_metadata",
            lambda _a: _commit_elsewhere(
                db, f"UPDATE card_prints SET official_name = official_name WHERE id = {print_id}"
            ),
        )
        with pytest.raises(A.ApplyRunFailed) as excinfo:
            applier.run(apply=True)

    report = excinfo.value.report
    assert report.rollback_reason == "serialization_failure"
    assert report.rollback_context == {"sqlstate": "40001"}
    assert report.applied is False
    assert executions == [1]
    assert report.post_counts == before_counts
    assert _fingerprint(db)["counts"] == before_counts


def test_receipt_a_conflicting_row_committed_during_the_apply_gives_a_unique_violation_receipt(db):
    """A canonical card another session commits after the snapshot, with a code
    the apply is about to create: unique_violation, nothing written."""
    before_counts = _fingerprint(db)["counts"]

    report = _failed(
        db,
        step="_create_canonical_cards",
        before=lambda _a: _commit_elsewhere(
            db,
            "INSERT INTO canonical_cards (card_code, name_jp, original_set_code, rarity, "
            "card_type) VALUES ('OP01-001', 'x', 'OP-01', 'L', 'Leader')",
        ),
    )

    assert report.rollback_reason == "unique_violation"
    assert report.rollback_context == {"sqlstate": "23505"}
    assert report.applied is False
    after = _fingerprint(db)["counts"]
    assert after["canonical_cards"] == before_counts["canonical_cards"] + 1  # only the other session's
    assert after["card_prints"] == before_counts["card_prints"]


class _DriverError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("driver message that may quote row values")
        self.sqlstate = sqlstate


@pytest.mark.parametrize("sqlstate", sorted(A.DATABASE_ERROR_REASONS))
def test_receipt_each_named_sqlstate_gives_its_own_receipt_and_no_retry(db, sqlstate):
    """40001, 23505 and 40P01 (and the two importer timeouts) each roll back
    with their own rollback_reason; the driver's message is not echoed."""
    before = _fingerprint(db)
    calls: list[int] = []

    def raise_it(_applier):
        calls.append(1)
        raise OperationalError("UPDATE card_prints ...", {}, _DriverError(sqlstate))

    report = _failed(db, before=raise_it)

    assert report.rollback_reason == A.DATABASE_ERROR_REASONS[sqlstate]
    assert report.rollback_context == {"sqlstate": sqlstate}
    assert "row values" not in report.rollback_detail
    assert calls == [1]
    assert _fingerprint(db) == before


def test_receipt_the_three_named_sqlstates_have_distinct_reasons():
    reasons = {A.DATABASE_ERROR_REASONS[code] for code in ("40001", "23505", "40P01")}
    assert reasons == {"serialization_failure", "unique_violation", "deadlock"}
    assert len(set(A.DATABASE_ERROR_REASONS.values())) == len(A.DATABASE_ERROR_REASONS)


def test_receipt_an_unnamed_database_error_still_propagates(db):
    before = _fingerprint(db)

    def raise_it(_applier):
        raise OperationalError("SELECT 1", {}, _DriverError("08006"))

    with pytest.raises(OperationalError):
        _run(db, before=raise_it)
    assert _fingerprint(db) == before


# --- review test 13: the lock is taken before the snapshot


def test_13_a_second_run_is_refused_at_the_lock_before_it_plans(db):
    """13. Lock first: while one apply holds the import lock, a second apply is
    refused before its transaction runs a single statement, so it can never
    plan on a snapshot older than the first run's commit."""
    first_engine = runner._session_factory(db.url, read_only=False)
    second_engine = runner._session_factory(db.url, read_only=False)
    second_statements: list[str] = []

    @event.listens_for(second_engine, "before_cursor_execute")
    def _capture(_conn, _cursor, statement, *_rest):
        second_statements.append(statement)

    before = _fingerprint(db)
    try:
        with A.import_session(first_engine, apply=True) as first:
            first_report = _applier(first).run(apply=True)
            assert first_report.applied is True
            # the first run has committed but still holds the session lock
            with pytest.raises(A.ApplyAborted) as excinfo:
                with A.import_session(second_engine, apply=True):
                    raise AssertionError("the second run must not get a session")
        assert excinfo.value.reason == A.ABORT_RUN_IN_PROGRESS
        assert second_statements == ["SELECT pg_try_advisory_lock(%(key)s::INTEGER)"] or (
            len(second_statements) == 1 and "pg_try_advisory_lock" in second_statements[0]
        )

        # once the first run has released it, a new run starts on a fresh
        # snapshot that sees the first run's commit, and finds nothing to do
        after_first = _fingerprint(db)
        assert after_first != before
        with A.import_session(second_engine, apply=True) as second:
            second_report = _applier(second).run(apply=True)
        assert second_report.applied is True
        assert second_report.card_prints_created == 0
        assert _fingerprint(db) == after_first
    finally:
        first_engine.dispose()
        second_engine.dispose()


def test_13_a_refused_run_gets_a_receipt():
    exc = A.ApplyAborted(A.ABORT_RUN_IN_PROGRESS, "held")
    report = A.refusal_report(
        exc, snapshot_identity=SNAPSHOT_ID, source_catalogue="bandai_jp", environment="staging"
    )
    receipt = report.to_dict()
    assert receipt["applied"] is False
    assert receipt["rollback_reason"] == A.ABORT_RUN_IN_PROGRESS
    assert receipt["pre_counts"] == {}


# --- review test 14: counted tables the guard does not cover


def test_14_a_commit_to_a_counted_unguarded_table_neither_trips_nor_goes_stale(db):
    """14. Another session inserts a release_products row inside the window:
    no trip, and expected pre counts still match the snapshot."""
    expected = _fingerprint(db)["counts"]

    report = _run(
        db,
        before=lambda _a: _commit_elsewhere(db, RELEASE_PRODUCT_ROW),
        pinning=A.ApplyPinning(
            snapshot_identity=SNAPSHOT_ID, expected_db_revision=HEAD, expected_pre_counts=expected
        ),
    )

    assert report.applied is True
    assert report.pre_counts == expected


def test_14_a_change_before_the_snapshot_is_still_stale_pre_apply_counts(db):
    expected = _fingerprint(db)["counts"]
    _commit_elsewhere(db, RELEASE_PRODUCT_ROW)
    before = _fingerprint(db)

    report = _failed(
        db,
        pinning=A.ApplyPinning(
            snapshot_identity=SNAPSHOT_ID, expected_db_revision=HEAD, expected_pre_counts=expected
        ),
    )

    assert report.rollback_reason == "stale_pre_apply_counts"
    assert _fingerprint(db) == before


# --- plan test 6: the dry run


def test_6_the_dry_run_is_unchanged_read_only_and_checks_no_level(db):
    """6. A dry run plans on a read-only session at the server's default
    level, runs no isolation check, and writes nothing."""
    engine = runner._session_factory(db.url, read_only=True)
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    before = _fingerprint(db)
    try:
        with A.import_session(engine, apply=False) as session:
            report = _applier(session).run(apply=False)
            with pytest.raises(Exception, match="read-only"):
                session.execute(text(PRICE_ROW))
    finally:
        engine.dispose()

    assert report.applied is False
    assert report.post_counts == report.pre_counts
    assert not any("transaction_isolation" in s or "advisory" in s for s in statements)
    assert _fingerprint(db) == before
