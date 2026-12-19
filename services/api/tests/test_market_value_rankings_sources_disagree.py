"""Market Value movers and most valuable leave out prints whose sources disagree."""

import pytest
from sqlalchemy import select

from app.models import MarketIndexSnapshot
from app.services import market_value_rankings as service
from tests._market_value_ranking_helpers import AS_OF, PRIOR, seed_rankings


@pytest.fixture
def ranked_db(db_session):
    seed_rankings(db_session)
    return db_session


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


def mover_ids(db, order="impact", **kw):
    return [m.card_print_id for m in service.get_market_value_movers(db, order=order, **kw).movers]


def test_baseline_lists_without_ranges(ranked_db):
    assert mover_ids(ranked_db) == [1, 2, 3, 4, 5]
    top = service.get_market_value_most_valuable(ranked_db, limit=5)
    assert top.total_eligible == 300 and top.items[0].card_print_id == 1


def test_most_valuable_leaves_out_a_disagreed_print(ranked_db):
    set_range(ranked_db, 1, AS_OF, 60000, 160000)  # over 1.5x
    out = service.get_market_value_most_valuable(ranked_db, limit=5)
    assert out.total_eligible == 299
    assert 1 not in [i.card_print_id for i in out.items]
    assert out.items[0].value_jpy < 110000 and out.items[0].card_print_id != 1


@pytest.mark.parametrize("low,high", [(1000, 1500), (1000, 1000)])
def test_most_valuable_keeps_a_range_that_agrees(ranked_db, low, high):
    set_range(ranked_db, 1, AS_OF, low, high)  # exactly 1.5x agrees
    out = service.get_market_value_most_valuable(ranked_db, limit=5)
    assert out.total_eligible == 300 and out.items[0].card_print_id == 1


def test_most_valuable_reads_only_the_as_of_day(ranked_db):
    set_range(ranked_db, 1, PRIOR, 60000, 160000)
    out = service.get_market_value_most_valuable(ranked_db, limit=5)
    assert out.total_eligible == 300 and out.items[0].card_print_id == 1


@pytest.mark.parametrize("day", [PRIOR, AS_OF])
def test_movers_leave_out_a_print_that_disagrees_on_either_day(ranked_db, day):
    set_range(ranked_db, 2, day, 300, 900)
    for order in ("gainers", "losers", "impact"):
        ids = mover_ids(ranked_db, order)
        assert 2 not in ids
    out = service.get_market_value_movers(ranked_db, order="impact")
    assert [m.card_print_id for m in out.movers] == [1, 3, 4, 5]
    assert [m.rank for m in out.movers] == [1, 2, 3, 4]
    assert out.total_ranked == 4 and out.returned == 4


def test_movers_panel_is_unchanged_by_a_disagreed_print(ranked_db):
    before = service.get_market_value_movers(ranked_db, order="impact").panel
    set_range(ranked_db, 2, AS_OF, 300, 900)
    after = service.get_market_value_movers(ranked_db, order="impact").panel
    assert after == before


def test_cache_key_carries_the_shown_version():
    key = service._ranking_cache_key("movers", None, AS_OF, "gainers", 5)
    assert f":{service.RANKINGS_SHOWN_VERSION}:" in key
