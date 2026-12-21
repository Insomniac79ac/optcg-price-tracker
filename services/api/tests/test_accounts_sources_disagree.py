"""Portfolio and watchlist read a print whose sources disagree as unpriced."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import MarketIndexSnapshot
from tests.accounts_helpers import archive, at, hold, receipt

pytest_plugins = ["tests.test_accounts"]


def set_range(db, pid, day, low, high):
    row = db.scalar(
        select(MarketIndexSnapshot).where(
            MarketIndexSnapshot.card_print_id == pid,
            MarketIndexSnapshot.snapshot_date == day,
        )
    )
    row.source_price_range_low_jpy = low
    row.source_price_range_high_jpy = high
    db.commit()


def ids(prints, *codes):
    return [prints[c].id for c in codes]


def test_disagreed_holding_is_unpriced_and_left_out_of_the_total(client, db_session, enabled, prints):
    rng = (2000, 6000)
    from tests.test_accounts import D

    a, b = ids(prints, "OP01-001", "OP01-002")
    archive(db_session, D, {a: 1250, b: 4000}, receipted=False)
    set_range(db_session, b, D, *rng)
    receipt(db_session, D)
    hold(db_session, 1, a, 2, at(D))
    hold(db_session, 1, b, 1, at(D))

    body = client.get("/me/collection").json()
    by_print = {e["card_print_id"]: e for e in body["entries"]}
    assert by_print[a]["value_jpy"] == 2500
    assert by_print[b]["value_status"] == "no_price"
    assert by_print[b]["value_jpy"] is None and by_print[b]["value_per_card_jpy"] is None
    assert body["summary"]["value_jpy"] == 2500
    assert body["summary"]["priced_cards"] == 2


def test_range_that_agrees_keeps_the_holding_priced(client, db_session, enabled, prints):
    rng = (4000, 6000)  # exactly 1.5x agrees
    from tests.test_accounts import D

    a, b = ids(prints, "OP01-001", "OP01-002")
    archive(db_session, D, {a: 1250, b: 4000}, receipted=False)
    set_range(db_session, b, D, *rng)
    receipt(db_session, D)
    hold(db_session, 1, a, 2, at(D))
    hold(db_session, 1, b, 1, at(D))

    body = client.get("/me/collection").json()
    by_print = {e["card_print_id"]: e for e in body["entries"]}
    assert by_print[b]["value_status"] == "priced" and by_print[b]["value_jpy"] == 4000
    assert body["summary"]["value_jpy"] == 6500


def test_watchlist_reads_a_disagreed_print_as_unpriced(client, db_session, enabled, prints):
    from tests.test_accounts import D

    a, b = ids(prints, "OP01-001", "OP01-002")
    archive(db_session, D, {a: 2200, b: 3000}, receipted=False)
    set_range(db_session, b, D, 1000, 5000)
    receipt(db_session, D)
    assert client.post("/me/watchlist", json={"card_print_id": a, "target_jpy": 1000}).status_code == 201
    assert client.post("/me/watchlist", json={"card_print_id": b, "target_jpy": 1000}).status_code == 201
    rows = {e["card_print_id"]: e for e in client.get("/me/watchlist").json()["entries"]}
    assert rows[a]["value_jpy"] == 2200 and rows[a]["target_gap_jpy"] == 1200
    assert rows[b]["value_status"] == "no_price"
    assert rows[b]["value_jpy"] is None and rows[b]["target_gap_jpy"] is None
