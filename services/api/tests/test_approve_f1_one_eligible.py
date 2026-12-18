"""approve-f1-batch accepts the reason exactly_one_eligible_print_in_resolved_release (owner
2026-12-10) and keeps every guard: the batch re-resolves the proposal, needs a known listing kind
equal to the print's kind, one pending recommended alternative, an unmapped print and one claim per
print, and only the Yuyu-Tei batch takes the reason."""

import sys
from pathlib import Path

from sqlalchemy import select

from app.models import ReleaseProduct, SourceCardMapping
from app.services.source_mapping_proposals import analyse_source_mapping_proposals, persist_proposals

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from ops import f1_approve  # noqa: E402

from tests.test_source_mapping_proposals import (  # noqa: E402
    _base, _family, _print, _release, _run, _snk, _snk_family, _snk_plan, _yuyu,
)

REASON = "exactly_one_eligible_print_in_resolved_release"
WHEN = __import__("datetime").datetime(2026, 12, 10, 12, 0, tzinfo=__import__("datetime").timezone.utc)


def _persist(db):
    db.commit()
    persist_proposals(db, analyse_source_mapping_proposals(db, build_report=False).plans)
    db.commit()


def _single_print(db, code="EB05-001", release_code="EB-05", rarity="SR"):
    release = db.scalar(select(ReleaseProduct).where(ReleaseProduct.official_code == release_code)) \
        or _release(db, release_code)
    family = _family(db, code)
    sole = _print(db, family, release)
    sole.official_rarity = rarity
    return release, family, sole


def test_the_one_print_reason_is_accepted_and_approved_through_the_admin_path(db_session):
    _base(db_session)
    _, family, sole = _single_print(db_session)
    candidate = _yuyu(db_session, _run(db_session, "eb05"), "eb05", 11, family.card_code,
                      name_jp="ナミ", detected_rarity="SR")
    _persist(db_session)

    eligible, excluded = f1_approve.select_batch(db_session, "yuyutei")
    assert excluded == {}
    assert [(e["source_candidate_id"], e["card_print_id"]) for e in eligible] == [(candidate.id, sole.id)]
    detail = eligible[0]["detail"]
    assert detail["rule"] == "one_eligible_print"
    assert detail["listing_kind"] == detail["print_kind"] == "plain"

    _, sha, doc = f1_approve.pinned_list(eligible, 10)
    assert doc["runbook"] == "approve-f1-batch" and REASON in doc["reasons"] and len(sha) == 64
    approved, stopped = f1_approve.approve(db_session, doc["entries"], run_label="test:approve-f1-batch",
                                           now=lambda: WHEN)
    assert stopped is None and len(approved) == 1
    mapped = db_session.scalars(select(SourceCardMapping)).all()
    assert [(m.card_print_id, m.review_status, m.is_active) for m in mapped] == [(sole.id, "approved", True)]
    # Approved proposals leave the batch.
    assert f1_approve.select_batch(db_session, "yuyutei") == ([], {})


def test_the_reason_alone_is_not_enough_a_listing_kind_that_differs_or_is_unknown_is_refused(db_session):
    _base(db_session)
    _, parallel_family, _ = _single_print(db_session, "EB05-002")
    _, unknown_family, _ = _single_print(db_session, "EB05-003")
    run = _run(db_session, "eb05")
    # A parallel listing for a card whose only catalogue print is the plain one: the print may be missing.
    parallel = _yuyu(db_session, run, "eb05", 21, parallel_family.card_code,
                     name_jp="ゾロ(パラレル)", detected_rarity="P-SR")
    # A rarity token with no known kind.
    unknown = _yuyu(db_session, run, "eb05", 22, unknown_family.card_code, name_jp="サンジ", detected_rarity="SP")
    _persist(db_session)

    from tests.test_source_mapping_proposals import _plan_for
    for candidate in (parallel, unknown):
        plan = _plan_for(db_session, candidate)
        assert plan.resolution_status == "exact" and REASON in plan.resolution_reasons
    eligible, excluded = f1_approve.select_batch(db_session, "yuyutei")
    assert eligible == []
    assert excluded == {"one_eligible_print_listing_kind_not_print_kind": 2}
    assert db_session.scalars(select(SourceCardMapping)).all() == []


def test_a_proposal_gone_stale_because_a_second_print_arrived_is_left_out(db_session):
    _base(db_session)
    release, family, _ = _single_print(db_session)
    _yuyu(db_session, _run(db_session, "eb05"), "eb05", 31, family.card_code, name_jp="ルフィ", detected_rarity="SR")
    _persist(db_session)
    assert len(f1_approve.select_batch(db_session, "yuyutei")[0]) == 1

    _print(db_session, family, release, "p1")  # the release now has two eligible prints
    db_session.commit()
    eligible, excluded = f1_approve.select_batch(db_session, "yuyutei")
    assert eligible == [] and sum(excluded.values()) == 1


def test_a_print_already_mapped_or_claimed_twice_is_never_selected(db_session):
    yuyu, _ = _base(db_session)
    _, mapped_family, mapped_print = _single_print(db_session, "EB05-004")
    _, twice_family, twice_print = _single_print(db_session, "EB05-005")
    run = _run(db_session, "eb05")
    _yuyu(db_session, run, "eb05", 41, mapped_family.card_code, name_jp="ウソップ", detected_rarity="SR")
    _yuyu(db_session, run, "eb05", 42, twice_family.card_code, name_jp="ロビン", detected_rarity="SR")
    _yuyu(db_session, run, "eb05", 43, twice_family.card_code, name_jp="ロビン", detected_rarity="SR")
    db_session.add(SourceCardMapping(
        source_id=yuyu.id, source_card_id=mapped_family.card_code,
        source_url="https://yuyu-tei.jp/sell/opc/card/promo-op10/999", card_print_id=mapped_print.id,
        review_status="approved", is_active=True))
    _persist(db_session)

    eligible, excluded = f1_approve.select_batch(db_session, "yuyutei")
    assert eligible == []
    assert excluded["print_source_already_mapped"] == 1
    assert excluded["print_claimed_by_two_proposals"] == 2
    assert twice_print.id not in {e["card_print_id"] for e in eligible}


def test_a_group_naming_the_reason_with_another_rule_or_none_is_not_approvable():
    one, f1, review = f1_approve.ONE_ELIGIBLE_REASON, f1_approve.F1_REASON, f1_approve.REVIEW_REASON
    assert f1_approve.approvable_rule([one]) == "one_eligible_print"
    assert f1_approve.approvable_rule(["multiple_eligible_sibling_prints_in_resolved_release", one]) == "one_eligible_print"
    for reasons in ([one, f1], [one, review], [one, f1, review], [], None,
                    ["multiple_eligible_sibling_prints_in_resolved_release"]):
        assert f1_approve.approvable_rule(reasons) is None, reasons
    assert f1_approve.approvable_rule([one], "snkrdunk") is None


def test_only_the_yuyutei_batch_takes_the_reason(db_session):
    _base(db_session)
    _, family, _ = _snk_family(db_session, "OP01-016", variants=("base",))
    candidate = _snk(db_session, 1, family.card_code, f"Nami R [{family.card_code}] (Booster Pack)", "R")
    _persist(db_session)
    assert REASON in _snk_plan(db_session, candidate).resolution_reasons
    assert f1_approve.select_batch(db_session, "snkrdunk") == ([], {})
    assert f1_approve.select_batch(db_session, "yuyutei") == ([], {})
