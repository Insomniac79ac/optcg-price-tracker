"""Day cache for the Market movers and most valuable rankings."""

from datetime import date

import pytest
from sqlalchemy import update

from app.models.market_value_point import MarketValuePoint
from app.services import cache as cache_module
from app.services import market_value_rankings as service
from app.settings import settings
from tests._market_value_ranking_helpers import AS_OF, seed_rankings

BASE = "/analytics/market-value"


@pytest.fixture(autouse=True)
def _cache_memory_backend(monkeypatch):
    """conftest turns caching off; this file re-enables it on the memory
    backend (no Redis needed) to exercise the real cache behaviour."""
    monkeypatch.setattr(settings, "CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "CACHE_BACKEND", "memory")
    cache_module.reset_state_for_tests()
    yield
    cache_module.reset_state_for_tests()


@pytest.fixture
def seeded(db_session, client):
    seed_rankings(db_session)
    client.headers.clear()
    return db_session


@pytest.fixture
def computed(monkeypatch):
    """Counts real computations by route."""
    calls = {"movers": 0, "most-valuable": 0}
    movers = service._compute_market_value_movers
    valuable = service._compute_market_value_most_valuable

    def count_movers(*args, **kwargs):
        calls["movers"] += 1
        return movers(*args, **kwargs)

    def count_valuable(*args, **kwargs):
        calls["most-valuable"] += 1
        return valuable(*args, **kwargs)

    monkeypatch.setattr(service, "_compute_market_value_movers", count_movers)
    monkeypatch.setattr(service, "_compute_market_value_most_valuable", count_valuable)
    return calls


@pytest.mark.parametrize("route", ["movers", "most-valuable"])
@pytest.mark.parametrize("release_id", [None, 1])
def test_second_read_is_served_from_cache_and_identical(
    seeded, client, computed, route, release_id
):
    params = {} if release_id is None else {"release_product_id": release_id}
    first = client.get(f"{BASE}/{route}", params=params)
    second = client.get(f"{BASE}/{route}", params=params)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert computed[route] == 1


def test_key_covers_scope_order_and_page(seeded, client, computed):
    for order in ("gainers", "losers", "impact"):
        client.get(f"{BASE}/movers", params={"order": order})
    client.get(f"{BASE}/movers", params={"release_product_id": 1})
    client.get(f"{BASE}/movers", params={"limit": 3})
    assert computed["movers"] == 5
    client.get(f"{BASE}/most-valuable")
    client.get(f"{BASE}/most-valuable", params={"offset": 10})
    client.get(f"{BASE}/most-valuable", params={"release_product_id": 1})
    assert computed["most-valuable"] == 3
    gainers = client.get(f"{BASE}/movers", params={"order": "gainers"}).json()
    losers = client.get(f"{BASE}/movers", params={"order": "losers"}).json()
    assert gainers["order"] == "gainers" and losers["order"] == "losers"
    assert gainers["movers"] != losers["movers"]
    assert computed["movers"] == 5


def test_key_carries_as_of_so_a_new_day_is_a_new_entry():
    day1 = service._ranking_cache_key("movers", None, AS_OF, "gainers", 5)
    day2 = service._ranking_cache_key("movers", None, date(2026, 9, 27), "gainers", 5)
    assert day1 != day2
    assert AS_OF.isoformat() in day1
    assert service._ranking_cache_key(
        "movers", 1, AS_OF, "gainers", 5
    ) != service._ranking_cache_key("movers", None, AS_OF, "gainers", 5)


@pytest.mark.parametrize("route", ["movers", "most-valuable"])
def test_new_persisted_date_is_a_different_cache_entry(
    seeded, client, computed, monkeypatch, route
):
    assert client.get(f"{BASE}/{route}").status_code == 200
    assert client.get(f"{BASE}/{route}").status_code == 200
    assert computed[route] == 1
    keys = []
    real_get_or_set = service.get_or_set_cache

    def spy(key, ttl, factory):
        keys.append(key)
        return real_get_or_set(key, ttl, factory)

    monkeypatch.setattr(service, "get_or_set_cache", spy)
    client.get(f"{BASE}/{route}")
    # Pretend the pipeline published a later date: the next request resolves a
    # different latest date, so it must not reuse the entry above.
    real_scope = service._selected_scope

    def next_day(db, release_product_id):
        latest, identity = real_scope(db, release_product_id)
        db.expunge(latest)
        latest.point_date = date(2026, 9, 27)
        return latest, identity

    monkeypatch.setattr(service, "_selected_scope", next_day)
    monkeypatch.setattr(
        service,
        "_compute_market_value_movers",
        lambda *a, **k: (_ for _ in ()).throw(LookupError("recompute")),
    )
    monkeypatch.setattr(
        service,
        "_compute_market_value_most_valuable",
        lambda *a, **k: (_ for _ in ()).throw(LookupError("recompute")),
    )
    with pytest.raises(LookupError, match="recompute"):
        client.get(f"{BASE}/{route}")
    assert len(keys) == 2 and keys[0] != keys[1]
    assert AS_OF.isoformat() in keys[0] and "2026-09-27" in keys[1]


def test_ttl_comes_from_the_module_constant(seeded, client, monkeypatch):
    monkeypatch.setattr(service, "RANKINGS_CACHE_TTL_SECONDS", 1234)
    ttls = []
    real = cache_module.set_cache

    def spy(key, value, ttl_seconds):
        ttls.append(ttl_seconds)
        real(key, value, ttl_seconds)

    monkeypatch.setattr(cache_module, "set_cache", spy)
    assert client.get(f"{BASE}/movers").status_code == 200
    assert ttls == [1234]


@pytest.mark.parametrize("route", ["movers", "most-valuable"])
def test_errors_are_not_cached(seeded, client, route):
    good = client.get(f"{BASE}/{route}").json()
    cache_module.reset_state_for_tests()
    original = seeded.execute(
        MarketValuePoint.__table__.select().with_only_columns(
            MarketValuePoint.__table__.c.membership_revision
        )
    ).scalars().first()
    seeded.execute(update(MarketValuePoint).values(membership_revision="unfrozen"))
    seeded.commit()
    assert client.get(f"{BASE}/{route}").status_code == 503
    seeded.execute(update(MarketValuePoint).values(membership_revision=original))
    seeded.commit()
    again = client.get(f"{BASE}/{route}")
    assert again.status_code == 200 and again.json() == good


def test_unknown_release_is_404_and_stores_nothing(seeded, client):
    assert client.get(f"{BASE}/movers", params={"release_product_id": 99999}).status_code == 404
    assert cache_module.cache_stats()["keys"] == 0


def test_cache_backend_failure_still_returns_the_live_answer(
    seeded, client, monkeypatch
):
    monkeypatch.setattr(settings, "CACHE_BACKEND", "none")
    cache_module.reset_state_for_tests()
    first = client.get(f"{BASE}/most-valuable")
    second = client.get(f"{BASE}/most-valuable")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
