"""M1 archived figure: the archived Market Index headline, the chart's Market
Index line and its summary leave out days whose sources disagree by more than
1.5x.

A disagreeing day's archived index is a middle value that no source reported.
These tests use the same archived rows as test_print_analytics and set only the
stored source range, so nothing here computes or changes an index value.
"""

from app.schemas import PrintAnalyticsHeadlineOut, PrintSeriesPointOut, bounds_sources_disagree
from app.services.print_analytics import (
    CHANGE_UNAVAILABLE_SOURCES_DISAGREE,
)
from tests.test_print_analytics import fetch, series_by_key, snapshot
from tests.test_print_series import world  # noqa: F401  (fixture)


def ranged(db_session, print_id, days_ago, value, low, high):
    row = snapshot(db_session, print_id, days_ago, value)
    row.source_price_range_low_jpy = low
    row.source_price_range_high_jpy = high
    db_session.commit()
    return row


def market_index_points(payload):
    index = series_by_key(payload)["market_index"]
    return [
        PrintSeriesPointOut(**point).model_dump(mode="json")
        for seg in index["segments"]
        for point in seg["points"]
    ]


def test_bounds_rule_matches_the_live_rule():
    assert bounds_sources_disagree(12800, 19999) is True
    assert bounds_sources_disagree(1000, 1500) is False  # exactly 1.5x agrees
    assert bounds_sources_disagree(1000, 1501) is True
    assert bounds_sources_disagree(None, None) is False
    assert bounds_sources_disagree(1000, None) is False


def test_newest_day_disagrees_withholds_every_headline_figure(db_session, world):
    pid = world["base"].id
    ranged(db_session, pid, 5, 1000, 1000, 1100)
    ranged(db_session, pid, 1, 16400, 12800, 19999)

    payload = fetch(db_session, pid)
    headline = payload["headline"]

    assert headline["sources_disagree"] is True
    for key in (
        "current_value_jpy",
        "current_as_of",
        "starting_value_jpy",
        "low_value_jpy",
        "high_value_jpy",
        "change",
    ):
        assert headline[key] is None, key
    assert headline["change_unavailable_reason"] == CHANGE_UNAVAILABLE_SOURCES_DISAGREE
    assert headline["observed_days"] == 2
    # No Market Index summary row either: an older day must not stand in as
    # the current figure.
    assert all(row["series_key"] != "market_index" for row in payload["series_stats"])
    assert "16400" not in str(headline) and "16400" not in str(payload["series_stats"])


def test_older_disagreeing_days_are_left_out_of_an_agreeing_headline(db_session, world):
    pid = world["base"].id
    ranged(db_session, pid, 6, 1000, 1000, 1100)
    ranged(db_session, pid, 4, 99999, 1000, 200000)  # disagreeing midpoint
    ranged(db_session, pid, 2, 1200, 1100, 1300)

    payload = fetch(db_session, pid)
    headline = payload["headline"]

    assert headline["sources_disagree"] is False
    assert headline["current_value_jpy"] == 1200
    assert headline["starting_value_jpy"] == 1000
    assert headline["high_value_jpy"] == 1200  # not 99999
    assert headline["observed_days"] == 2

    points = market_index_points(payload)
    assert [p["sources_disagree"] for p in points] == [False, True, False]
    stats = [r for r in payload["series_stats"] if r["series_key"] == "market_index"][0]
    assert stats["high_value_jpy"] == 1200
    assert stats["observed_days"] == 2


def test_exactly_one_and_a_half_times_is_published(db_session, world):
    pid = world["base"].id
    ranged(db_session, pid, 3, 1000, 1000, 1500)
    ranged(db_session, pid, 1, 1250, 1000, 1500)

    headline = fetch(db_session, pid)["headline"]
    assert headline["sources_disagree"] is False
    assert headline["current_value_jpy"] == 1250


def test_rows_without_a_stored_range_are_unchanged(db_session, world):
    pid = world["base"].id
    snapshot(db_session, pid, 3, 1000)
    snapshot(db_session, pid, 1, 1100)

    payload = fetch(db_session, pid)
    assert payload["headline"]["sources_disagree"] is False
    assert payload["headline"]["current_value_jpy"] == 1100
    assert all(p["sources_disagree"] is False for p in market_index_points(payload))


def test_response_models_publish_the_flag(db_session, world):
    pid = world["base"].id
    ranged(db_session, pid, 1, 16400, 12800, 19999)
    payload = fetch(db_session, pid)

    headline = PrintAnalyticsHeadlineOut(**payload["headline"]).model_dump(mode="json")
    assert headline["sources_disagree"] is True
    point = market_index_points(payload)[0]
    assert point["sources_disagree"] is True
    assert point["value_jpy"] == 16400  # the stored value is untouched
