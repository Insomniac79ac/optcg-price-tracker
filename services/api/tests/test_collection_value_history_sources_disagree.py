"""Daily collection_value_points writer stays on stored values when sources disagree.

Live collection reads, watchlist reads and the 30-day preview hide prints whose
stored source price range exceeds 1.5x, while plan_points and run_stage keep
stored values so rerunning a previously recorded day or rolling back does not
raise CollectionValuePointConflict.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import delete, select, update

from app import market_index_daily_pipeline as pipeline
from app.accounts import valuation, value_history
from app.models import MarketIndexSnapshot
from app.models.market_index_snapshot_completion import MarketIndexSnapshotCompletion
from tests import _market_value_publication_helpers as mv_fixture
from tests._auth_helpers import TEST_USER_ID
from tests.accounts_helpers import archive, hold, receipt
from tests.test_collection_value_history import (
    _fresh_pipeline_world,
    cutoff,
    day,
    run,
    stored,
)

pytest_plugins = ["tests.test_accounts"]


def _set_range(db, pid: int, d: date, low: int | None, high: int | None) -> None:
    row = db.scalar(
        select(MarketIndexSnapshot).where(
            MarketIndexSnapshot.card_print_id == pid,
            MarketIndexSnapshot.snapshot_date == d,
        )
    )
    assert row is not None
    row.source_price_range_low_jpy = low
    row.source_price_range_high_jpy = high
    db.commit()


def _close_day_with_ranges(
    db,
    d: date,
    values: dict[int, int | None],
    ranges: dict[int, tuple[int, int]] | None = None,
) -> None:
    archive(db, d, values, receipted=False)
    for pid, (low, high) in (ranges or {}).items():
        _set_range(db, pid, d, low, high)
    receipt(db, d)
    db.execute(
        update(MarketIndexSnapshotCompletion)
        .where(MarketIndexSnapshotCompletion.snapshot_date == d)
        .values(completed_at=cutoff(d))
    )
    db.commit()


def _print_ids(prints, *codes: str) -> list[int]:
    return [prints[c].id for c in codes]


def test_rerun_recorded_day_with_disagreed_print_does_not_conflict(db_session, prints):
    """Case 1: rerunning a recorded day with a disagreed print raises no conflict."""
    a, b = _print_ids(prints, "OP01-001", "OP01-002")
    d0, d1 = day(0), day(1)
    _close_day_with_ranges(db_session, d0, {a: 1000, b: 3000})
    _close_day_with_ranges(db_session, d1, {a: 1100, b: 4000}, ranges={b: (2000, 6000)})
    hold(db_session, TEST_USER_ID, a, 2, cutoff(d0) - timedelta(hours=1))
    hold(db_session, TEST_USER_ID, b, 1, cutoff(d0) - timedelta(hours=1))

    r0 = run(db_session, d0)
    r1 = run(db_session, d1)
    assert r0.inserted == 1 and r1.inserted == 1

    before = stored(db_session)
    assert len(before) == 2
    assert before[1].value_jpy == 6200  # 2 * 1100 + 1 * 4000 (stored value)
    assert before[1].priced_cards == 3 and before[1].total_cards == 3

    rerun = run(db_session, d1)
    assert rerun.inserted == 0 and rerun.existing == 1
    after = stored(db_session)
    assert [
        tuple(getattr(p, f) for f in value_history.DRAFT_FIELDS) for p in after
    ] == [
        tuple(getattr(p, f) for f in value_history.DRAFT_FIELDS) for p in before
    ]

    # Existing conflict protection remains intact if a differing draft is written.
    filtered_values = valuation.load_day_values(db_session, d1, {a, b}, exclude_disagreed=True)
    prior_values = valuation.load_day_values(db_session, d0, {a, b}, exclude_disagreed=False)
    conflicting = value_history.build_point(
        user_id=TEST_USER_ID,
        day=d1,
        held={a: 2, b: 1},
        values=filtered_values,
        prior=({a: 2, b: 1}, prior_values),
        previous_point=(d0, 1),
    )
    with pytest.raises(value_history.CollectionValuePointConflict):
        value_history.write_points(db_session, [conflicting])


def test_rerun_with_disagreement_on_prior_day_only_does_not_conflict(db_session, prints):
    """Case 2: disagreement on the prior day only still reruns without conflict."""
    a, b = _print_ids(prints, "OP01-001", "OP01-002")
    d0, d1 = day(0), day(1)
    _close_day_with_ranges(db_session, d0, {a: 1000, b: 4000}, ranges={b: (2000, 6000)})
    _close_day_with_ranges(db_session, d1, {a: 1100, b: 4500}, ranges={b: (4000, 5000)})
    hold(db_session, TEST_USER_ID, a, 2, cutoff(d0) - timedelta(hours=1))
    hold(db_session, TEST_USER_ID, b, 1, cutoff(d0) - timedelta(hours=1))

    assert run(db_session, d0).inserted == 1
    assert run(db_session, d1).inserted == 1

    before = stored(db_session)
    assert before[1].step_publishable is True
    assert before[1].prior_comparable_jpy == 6000  # 2 * 1000 + 1 * 4000
    assert before[1].current_comparable_jpy == 6700  # 2 * 1100 + 1 * 4500

    rerun = run(db_session, d1)
    assert rerun.inserted == 0 and rerun.existing == 1
    after = stored(db_session)
    assert [
        tuple(getattr(p, f) for f in value_history.DRAFT_FIELDS) for p in after
    ] == [
        tuple(getattr(p, f) for f in value_history.DRAFT_FIELDS) for p in before
    ]


def test_pipeline_double_run_with_disagreed_snapshots_succeeds(db_session, monkeypatch):
    """Case 3: coordinator pipeline runs twice cleanly with disagreed snapshot rows."""
    engine = db_session.get_bind()
    db = _fresh_pipeline_world(engine, monkeypatch, collectors=True)
    try:
        # Mark held print 1 as disagreed on both D28 and D29 and refresh receipts.
        for d in (mv_fixture.D28, mv_fixture.D29):
            _set_range(db, 1, d, 1000, 5000)
            db.execute(
                delete(MarketIndexSnapshotCompletion).where(
                    MarketIndexSnapshotCompletion.snapshot_date == d
                )
            )
            db.commit()
            receipt(db, d)
            db.execute(
                update(MarketIndexSnapshotCompletion)
                .where(MarketIndexSnapshotCompletion.snapshot_date == d)
                .values(completed_at=mv_fixture.stamp(d))
            )
            db.commit()

        valuation.clear_receipt_cache()
        first = pipeline.run_pipeline()
        assert first.exit_code == 0
        assert first.collection_value.status == "succeeded"
        assert first.collection_value.inserted == 2

        valuation.clear_receipt_cache()
        second = pipeline.run_pipeline()
        assert second.exit_code == 0
        assert second.collection_value.status == "no_op"
        assert second.collection_value.inserted == 0
    finally:
        db.close()


def test_rollback_shape_matches_stored_value_methodology(db_session, prints):
    """Case 4: rows written under Option A match pre-change stored-value rows."""
    a, b = _print_ids(prints, "OP01-001", "OP01-002")
    d0, d1 = day(0), day(1)
    _close_day_with_ranges(db_session, d0, {a: 1000, b: 3000}, ranges={b: (1000, 5000)})
    _close_day_with_ranges(db_session, d1, {a: 1200, b: 4000}, ranges={b: (2000, 6000)})
    hold(db_session, TEST_USER_ID, a, 2, cutoff(d0) - timedelta(hours=1))
    hold(db_session, TEST_USER_ID, b, 1, cutoff(d0) - timedelta(hours=1))

    # Write d0 and d1 using Option A's plan_points / run_stage.
    assert run(db_session, d0).inserted == 1
    assert run(db_session, d1).inserted == 1

    # Independently construct drafts using raw stored values (pre-change shape).
    stored_d0 = valuation.load_day_values(db_session, d0, {a, b}, exclude_disagreed=False)
    stored_d1 = valuation.load_day_values(db_session, d1, {a, b}, exclude_disagreed=False)
    pre_change_d1 = value_history.build_point(
        user_id=TEST_USER_ID,
        day=d1,
        held={a: 2, b: 1},
        values=stored_d1,
        prior=({a: 2, b: 1}, stored_d0),
        previous_point=(d0, 1),
    )
    planned_d1 = value_history.plan_points(db_session, d1)
    assert len(planned_d1) == 1
    assert planned_d1[0] == pre_change_d1

    # Writing the pre-change draft over Option A's stored row raises no conflict.
    inserted, existing = value_history.write_points(db_session, [pre_change_d1])
    assert inserted == 0 and existing == 1


def test_reads_and_preview_hide_disagreed_print_while_stored_point_keeps_it(
    client, db_session, enabled, prints
):
    """Case 5: live reads and preview hide the disagreed print; stored point keeps it."""
    a, b = _print_ids(prints, "OP01-001", "OP01-002")
    d0, d1 = day(0), day(1)
    _close_day_with_ranges(db_session, d0, {a: 1000, b: 3000})
    _close_day_with_ranges(db_session, d1, {a: 1000, b: 4000}, ranges={b: (2000, 6000)})
    hold(db_session, TEST_USER_ID, a, 2, cutoff(d0) - timedelta(hours=1))
    hold(db_session, TEST_USER_ID, b, 1, cutoff(d0) - timedelta(hours=1))
    assert client.post("/me/watchlist", json={"card_print_id": b, "target_jpy": 3000}).status_code == 201

    assert run(db_session, d0).inserted == 1
    assert run(db_session, d1).inserted == 1

    # Live collection read hides disagreed print b.
    col = client.get("/me/collection").json()
    by_print = {e["card_print_id"]: e for e in col["entries"]}
    assert by_print[a]["value_jpy"] == 2000
    assert by_print[b]["value_status"] == "no_price"
    assert by_print[b]["value_jpy"] is None
    assert col["summary"]["value_jpy"] == 2000
    assert col["summary"]["priced_cards"] == 2

    # Watchlist hides disagreed print b.
    watch = {e["card_print_id"]: e for e in client.get("/me/watchlist").json()["entries"]}
    assert watch[b]["value_status"] == "no_price"
    assert watch[b]["value_jpy"] is None

    # Preview hides disagreed print b on d1.
    prev = value_history.preview(
        db_session,
        current_held={a: 2, b: 1},
        as_of=d1,
        dates=(d0, d1),
    )
    by_date = {p.date: p for p in prev.points}
    assert by_date[d0].value_jpy == 5000 and by_date[d0].priced_cards == 3
    assert by_date[d1].value_jpy == 2000 and by_date[d1].priced_cards == 2

    # Stored daily history keeps stored value while API preview hides disagreed print.
    hist = client.get("/me/collection/value?window=7d").json()
    rec_by_date = {p["date"]: p for p in hist["history"]["points"]}
    prev_by_date = {p["date"]: p for p in hist["preview"]["points"]}
    assert rec_by_date[d1.isoformat()]["value_jpy"] == 6000
    assert rec_by_date[d1.isoformat()]["priced_cards"] == 3
    assert prev_by_date[d1.isoformat()]["value_jpy"] == 2000
    assert prev_by_date[d1.isoformat()]["priced_cards"] == 2


def test_boundary_exactly_1_5x_stays_priced_on_reads_preview_and_writer(
    client, db_session, enabled, prints
):
    """Case 6: range of exactly 1.5x stays priced on reads, preview and daily writer."""
    a, b = _print_ids(prints, "OP01-001", "OP01-002")
    d0, d1 = day(0), day(1)
    _close_day_with_ranges(db_session, d0, {a: 1000, b: 4000}, ranges={b: (4000, 6000)})
    _close_day_with_ranges(db_session, d1, {a: 1000, b: 4000}, ranges={b: (4000, 6000)})
    hold(db_session, TEST_USER_ID, a, 2, cutoff(d0) - timedelta(hours=1))
    hold(db_session, TEST_USER_ID, b, 1, cutoff(d0) - timedelta(hours=1))

    assert run(db_session, d0).inserted == 1
    assert run(db_session, d1).inserted == 1

    col = client.get("/me/collection").json()
    assert col["summary"]["value_jpy"] == 6000 and col["summary"]["priced_cards"] == 3

    prev = value_history.preview(
        db_session,
        current_held={a: 2, b: 1},
        as_of=d1,
        dates=(d0, d1),
    )
    assert prev.points[-1].value_jpy == 6000 and prev.points[-1].priced_cards == 3

    pts = stored(db_session)
    assert pts[-1].value_jpy == 6000 and pts[-1].priced_cards == 3
