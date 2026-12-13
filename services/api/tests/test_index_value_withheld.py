"""The API withholds the Market Index figure when the sources disagree.

Owner decision 13 Dec 2026: index_value_jpy (and a disagreeing day's series
value_jpy) is null in the API when the eligible sources are more than 1.5x
apart. These tests pin what a reader of the API sees, that an agreeing print is
unchanged, that every on-read use treats a withheld figure as missing, and that
the archive the Card Pirate Index is computed from still holds the value.
"""

from datetime import date, datetime, timezone

from app.schemas import (
    MarketIndexOut,
    PrintMarketIndexOut,
    PrintSeriesPointOut,
    SourcePriceRangeOut,
    shown_index_value,
)
from app.services.card_pirate_index_replay import load_snapshot_days
from app.services.price_basis import parse_price_basis, usable_basis_value
from tests.test_print_analytics import snapshot
from tests.test_print_series import world  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)
DISAGREE = SourcePriceRangeOut(low_jpy=12800, high_jpy=19999)
AGREE = SourcePriceRangeOut(low_jpy=2200, high_jpy=2480)


def _fields(price_range, value):
    return dict(
        index_version=3,
        source_semantics_version=2,
        source_price_range=price_range,
        index_value_jpy=value,
        calculation_method="median",
        source_count=2,
        coverage_status="full",
        confidence="high",
        source_values=[],
        auxiliary_values=[],
        freshest_observation_at=NOW,
        stalest_eligible_source_at=NOW,
        stale_sources=[],
        calculated_at=NOW,
    )


def _print_index(price_range, value):
    return PrintMarketIndexOut(card_print_id=5686, **_fields(price_range, value))


def test_print_index_is_null_in_the_response_when_sources_disagree():
    index = _print_index(DISAGREE, 16400)
    assert index.model_dump(mode="json")["index_value_jpy"] is None
    assert index.model_dump()["index_value_jpy"] is None
    assert '"index_value_jpy":null' in index.model_dump_json()
    # The attribute is what the snapshot writer reads; it is unchanged.
    assert index.index_value_jpy == 16400


def test_print_index_is_kept_when_sources_agree():
    index = _print_index(AGREE, 2340)
    payload = index.model_dump(mode="json")
    assert payload["sources_disagree"] is False
    assert payload["index_value_jpy"] == 2340


def test_single_source_print_keeps_its_figure():
    index = _print_index(None, 2480)
    assert index.model_dump(mode="json")["index_value_jpy"] == 2480


def test_card_index_follows_the_same_rule():
    disagreeing = MarketIndexOut(card_id=1, **_fields(DISAGREE, 16400))
    agreeing = MarketIndexOut(card_id=2, **_fields(AGREE, 2340))
    assert disagreeing.model_dump(mode="json")["sources_disagree"] is True
    assert disagreeing.model_dump(mode="json")["index_value_jpy"] is None
    assert agreeing.model_dump(mode="json")["sources_disagree"] is False
    assert agreeing.model_dump(mode="json")["index_value_jpy"] == 2340


def test_series_point_value_is_null_on_a_disagreeing_day():
    t, d = NOW, date(2026, 12, 13)
    disagreeing = PrintSeriesPointOut(
        t=t, day=d, value_jpy=16400, source_price_range_low_jpy=12800, source_price_range_high_jpy=19999
    )
    agreeing = PrintSeriesPointOut(
        t=t, day=d, value_jpy=2340, source_price_range_low_jpy=2200, source_price_range_high_jpy=2480
    )
    source_point = PrintSeriesPointOut(t=t, day=d, value_jpy=19999)
    assert disagreeing.model_dump(mode="json")["value_jpy"] is None
    assert disagreeing.value_jpy == 16400
    assert agreeing.model_dump(mode="json")["value_jpy"] == 2340
    # A source point carries no range, so it is never withheld.
    assert source_point.model_dump(mode="json")["value_jpy"] == 19999


def test_on_read_uses_treat_a_withheld_figure_as_missing():
    disagreeing = _print_index(DISAGREE, 16400)
    agreeing = _print_index(AGREE, 2340)
    assert shown_index_value(disagreeing) is None
    assert shown_index_value(agreeing) == 2340
    basis = parse_price_basis("market_index")
    assert usable_basis_value(disagreeing, basis) is None
    assert usable_basis_value(agreeing, basis) == 2340


def test_no_seven_day_change_from_a_withheld_figure(db_session, world, monkeypatch):
    import app.services.market_index_change as change

    seen = []

    def spy(**kwargs):
        seen.append(kwargs["current_value"])
        return "spy_refusal"

    monkeypatch.setattr(change, "comparability_refusal", spy)
    pid = world["base"].id
    baseline = snapshot(db_session, pid, 7, 16000)
    assert change._change_for(baseline, _print_index(DISAGREE, 16400)) is None
    change._change_for(baseline, _print_index(AGREE, 2340))
    # The comparison sees no current value for the withheld print.
    assert seen == [None, 2340]


def test_archive_still_feeds_the_card_pirate_index(db_session, world):
    """Membership is unchanged: the daily writer, replay and composition read
    the archived value, which this change never nulls."""
    pid = world["base"].id
    row = snapshot(db_session, pid, 1, 16400)
    row.source_price_range_low_jpy = 12800
    row.source_price_range_high_jpy = 19999
    db_session.commit()
    days = load_snapshot_days(db_session, card_print_ids=[pid])
    values = [obs.index_value_jpy for d in days for obs in d.observations if obs.card_print_id == pid]
    assert values == [16400]
