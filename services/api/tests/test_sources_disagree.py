"""M1a: the print market index says when its sources disagree by more than 1.5x.

Pure schema tests: no database, no network. The flag is derived from
source_price_range alone; index_value_jpy and confidence are never read or
changed by it.
"""

from datetime import datetime, timezone

import pytest

from app.schemas import PrintMarketIndexOut, SourcePriceRangeOut, range_sources_disagree

NOW = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)


def _index(price_range, *, index_value_jpy=16400, source_count=2):
    return PrintMarketIndexOut(
        card_print_id=5686,
        index_version=3,
        source_semantics_version=1,
        source_price_range=price_range,
        index_value_jpy=index_value_jpy,
        calculation_method="median",
        source_count=source_count,
        coverage_status="full" if source_count >= 2 else "limited",
        confidence="high" if source_count >= 2 else "medium",
        source_values=[],
        auxiliary_values=[],
        freshest_observation_at=NOW,
        stalest_eligible_source_at=NOW,
        stale_sources=[],
        calculated_at=NOW,
    )


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        (12800, 19999, True),  # the 5686 shape: midpoint 16,400 that no source reported
        (1000, 1500, False),  # exactly 1.5x agrees
        (1000, 1501, True),  # just over 1.5x disagrees
        (220, 220, False),  # equal endpoints
        (2, 3, False),  # exactly 1.5x at small yen values, no float rounding
        (0, 1, True),  # a zero low against a positive high
    ],
)
def test_range_rule(low, high, expected):
    assert range_sources_disagree(SourcePriceRangeOut(low_jpy=low, high_jpy=high)) is expected


def test_no_range_is_never_a_disagreement():
    assert range_sources_disagree(None) is False
    index = _index(None, index_value_jpy=220, source_count=1)
    assert index.sources_disagree is False
    assert index.model_dump(mode="json")["sources_disagree"] is False


def test_three_or_more_sources_use_the_full_range():
    # Three sources whose cheapest and dearest are over 1.5x apart: the range
    # (low to high of every admissible value) decides, whatever the middle one says.
    index = _index(SourcePriceRangeOut(low_jpy=1000, high_jpy=1600), index_value_jpy=1200, source_count=3)
    assert index.sources_disagree is True


def test_flag_is_serialised_and_the_figure_is_withheld():
    index = _index(SourcePriceRangeOut(low_jpy=12800, high_jpy=19999))
    payload = index.model_dump(mode="json")
    assert payload["sources_disagree"] is True
    # Withheld in the response; the computed value stays on the model.
    assert payload["index_value_jpy"] is None
    assert index.index_value_jpy == 16400
    assert payload["confidence"] == "high"
    assert payload["source_price_range"] == {"low_jpy": 12800, "high_jpy": 19999}


def test_flag_is_in_the_response_schema():
    schema = PrintMarketIndexOut.model_json_schema(mode="serialization")
    assert schema["properties"]["sources_disagree"]["type"] == "boolean"
    assert "sources_disagree" in schema.get("required", [])
