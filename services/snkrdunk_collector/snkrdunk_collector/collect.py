"""CLI entrypoints:

    python -m snkrdunk_collector.collect --mapping-id <id> [--validate-only]
    python -m snkrdunk_collector.collect --approved-mappings [--validate-only]

Runs, collects, and exits - no server, no scheduling (Railway Cron
configuration is a separate tranche step). Exactly one homepage request as a
source-wide-denial canary, and only if that is a genuine normal HTTP 200,
exactly one product request, one image fetch each for the official and
candidate artwork, and (best-effort, never gating) one sales-history
request - per mapping. No retries after 403/429/challenge/CAPTCHA or an
extraction/artwork/lineage validation failure. Writes at most one new
price_observations row per mapping per invocation, and only on full success
- see writer.py. Sold-history rows are never written as price_observations
(see sales_history.py's module docstring) - retained only as a standalone
RawSnapshot and in this run's own structured log/result output.

`--approved-mappings` (see snkrdunk_collector.batch) discovers every
eligible approved SNKRDUNK mapping from the database and processes them one
at a time, sequentially, stopping the whole batch immediately on a
source-wide denial signal (403/429/CAPTCHA/challenge) - mirrors
services/yuyutei_collector/yuyutei_collector/batch.py's contract.
"""

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from importlib.metadata import version as pkg_version
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

from snkrdunk_collector.owner_artwork import confirm as confirm_owner_artwork
from snkrdunk_collector.artwork import compare_artwork
from snkrdunk_collector.artwork_url import artwork_url
from snkrdunk_collector.browser import (
    DESKTOP_ACCEPT_LANGUAGE,
    DESKTOP_CHROME_UA,
    DESKTOP_VIEWPORT,
    HOMEPAGE_URL,
    PRICES_NOT_LOADED,
    TURN_TEARDOWN_TIMEOUT_S,
    WARM_SAFE_PRICE_STATUSES,
    DeadlineExceeded,
    deadline,
    fetch_bytes,
    goto_and_capture,
    log_event,
    log_text,
)
from snkrdunk_collector.config import settings
from snkrdunk_collector.db import SessionLocal
from snkrdunk_collector.run_lock import LockLost, assert_lock_owned
from snkrdunk_collector.extractor import extract_product
from snkrdunk_collector.models import CardPrint, Source, SourceCardMapping
from snkrdunk_collector.sales_history import find_sales_history_link, parse_sales_history_page
from snkrdunk_collector.writer import (
    PRICE_ONLY_FAIL_REASONS,
    validate_and_write_observation,
    write_evidence_snapshot,
)

PARSER_VERSION = "snkrdunk-collector-v2"

# The parser version bumps to v2 with the identity-evidence expansion:
# observed name/rarity/release/set and complete per-condition A-D prices are
# now retained, and release/set is verified rather than ignored. A record
# tagged v1 was produced by a parser that could not have checked those.


def _is_floor_unavailable(write_result) -> bool:
    """A verified print that simply has nothing listed right now.

    Page loaded normally, identity/artwork/release all verified, and the ONLY
    thing standing between it and a row is that every A-D chip is 出品待ち.
    That is a successful outcome with nothing to record - not a failure - so
    it must not colour the batch's exit code. Any other blocking reason
    (approval state, identity mismatch, denial) disqualifies it.
    """
    if not write_result.identity_verified or write_result.price_jpy is not None:
        return False
    blocking = [
        reason
        for reason in write_result.reasons
        if reason.split(":", 1)[0] not in PRICE_ONLY_FAIL_REASONS
    ]
    return not blocking


def _identity_classification(write_result) -> str:
    """The verification verdict for one mapping, derived only from what this
    run observed. Identity is judged independently of price availability -
    see writer.PRICE_ONLY_FAIL_REASONS."""
    if not write_result.identity_verified:
        return "IDENTITY_FAILED"
    if write_result.price_jpy is None:
        return "PASS_FLOOR_UNAVAILABLE"
    return "PASS"

# A page classified as one of these is a source-wide denial signal, not a
# per-mapping data problem - see browser.classify_page.
SOURCE_DENIAL_CLASSIFICATIONS = frozenset({"static_403", "static_429", "challenge_or_captcha"})

_NONZERO_EXIT_STAGES = frozenset({"mapping_load_failed", "operational_error"})


@dataclass
class MappingOutcome:
    mapping_id: int
    stage: str
    # `written` means a row was actually persisted. In a validate-only run it
    # is ALWAYS False - use `would_write` for "every write gate passed".
    # Conflating the two previously let batch_complete.mappings_written count
    # writes that never happened, which is exactly the number a zero-write
    # audit relies on.
    written: bool = False
    would_write: bool = False
    # A verified print with no current listing - a SUCCESSFUL no-write
    # outcome, never counted as a batch failure. See _is_floor_unavailable.
    floor_unavailable: bool = False
    source_denied: bool = False
    classification: str | None = None
    reasons: list[str] = field(default_factory=list)
    identity_verified: bool = False
    identity_reasons: list[str] = field(default_factory=list)
    identity_classification: str | None = None
    card_code_authority: str | None = None
    card_code_evidence: str | None = None
    card_code_evidence_type: str | None = None
    release_name_match_authority: str | None = None
    observation_id: int | None = None
    raw_snapshot_id: int | None = None
    card_id: int | None = None
    card_print_id: int | None = None
    source_card_mapping_id: int | None = None
    price_jpy: int | None = None
    condition_label: str | None = None
    observed_at: str | None = None
    artwork_match: bool | None = None
    raw_a_to_d: dict | None = None
    sold_history: dict | None = None


def _load_mapping(session, mapping_id: int) -> tuple[SourceCardMapping | None, Source | None, CardPrint | None, list[str]]:
    reasons: list[str] = []
    mapping = session.get(SourceCardMapping, mapping_id)
    if mapping is None:
        return None, None, None, [f"mapping_not_found:{mapping_id}"]
    source = session.get(Source, mapping.source_id)
    if source is None:
        reasons.append(f"source_not_found:{mapping.source_id}")
    if mapping.source_url is None:
        reasons.append("mapping_missing_source_url")
    card_print = None
    if mapping.card_print_id is not None:
        card_print = session.get(CardPrint, mapping.card_print_id)
        if card_print is None:
            reasons.append(f"card_print_not_found:{mapping.card_print_id}")
    return mapping, source, card_print, reasons


def failure_class_name(name) -> str:
    """An exception class name as it may appear in stored reasons; anything else is "other"."""
    return name if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) else "other"


def _capture_in_turn(turn, freshness, navigate, holder) -> bool:
    """Capture on a new page in the turn's warmed context.

    The attempt is bound to the turn meter for exactly the lifetime of its
    page, and settled before it is unbound, so no other attempt is charged for
    its traffic. Only an attempt that finds the turn cold captures (and pays
    for, and stores) the homepage. Returns True only for a clean capture -
    homepage (if captured) usable, product HTTP 200 and a normal page (or one whose
    condition prices had not loaded),
    attempt neither stopped nor denied, routes settled, page closed - so the
    turn may stay warm for the next attempt.
    """
    with deadline(settings.BROWSER_LAUNCH_TIMEOUT_S, "browser_launch"):
        context = turn.ensure()
        page = context.new_page()
    turn.meter.bind(freshness, page)
    try:
        warm_up = not turn.warm
        if warm_up:
            turn.warmups += 1
        homepage_ok = navigate(page, warm_up)
        clean = (
            homepage_ok
            and (
                holder["product_classification"] == "normal_page"
                # A 200 JSON price response the page had not rendered (or whose schema cannot
                # vouch for "nothing listed") leaves the warmed context usable; a missing or
                # failed one may be a soft block, so the next capture starts afresh.
                or (
                    holder["product_classification"] == PRICES_NOT_LOADED
                    and (holder["product_condition_prices"] or {}).get("status")
                    in WARM_SAFE_PRICE_STATUSES
                )
            )
            and holder["product_http_status"] == 200
            and not freshness.stopped
            and not freshness.denied
        )
        # As on the per-capture path, a stopped attempt raises here and is
        # fenced by the caller; the browser is then discarded.
        freshness.settle_browser(page)
    finally:
        turn.meter.unbind(freshness)
    if clean:
        try:
            with deadline(TURN_TEARDOWN_TIMEOUT_S, "browser_teardown"):
                page.close()
        except Exception:
            clean = False
    if clean:
        turn.warm = True
    return clean


def run_one_mapping_detailed(
    session, mapping_id: int, validate_only: bool = False, batch_run_id: str | None = None,
    *, freshness=None, turn=None,
) -> MappingOutcome:
    if turn is not None and (freshness is None or validate_only):
        raise ValueError("a reused turn browser requires a metered due attempt")
    if freshness is not None and validate_only:
        from app.services.source_recovery import _recovery_scope

        cursor = freshness.claim.resume_cursor or {}
        if (
            freshness.claim.kind != "validation"
            or freshness.claim.scope_key != _recovery_scope(cursor)
            or cursor.get("mapping_id") != mapping_id
        ):
            raise ValueError("metered validation requires an explicit recovery claim")
    mapping, source, card_print, load_reasons = _load_mapping(session, mapping_id)
    if load_reasons:
        log_event("mapping_load_failed", mapping_id=mapping_id, reasons=load_reasons, batch_run_id=batch_run_id)
        return MappingOutcome(mapping_id=mapping_id, stage="mapping_load_failed", reasons=load_reasons)

    def capture_page(page, url):
        # The product page's condition prices arrive after load (browser.PRICE_CHIPS_PATH).
        prices = {"condition_prices": True} if url == mapping.source_url else {}
        if freshness is None:
            return goto_and_capture(page, url, **prices)
        def persist(step):
            snapshot_id = freshness.snapshot(mapping.source_id, url, step, PARSER_VERSION)
            if url == mapping.source_url:
                freshness.raw_snapshot_id = snapshot_id
            chips = step.get("price_chips")
            if chips:
                # The size-chips body the page received, kept when the page showed no price
                # (browser.goto_and_capture); the product page stays the attempt's snapshot.
                freshness.snapshot(mapping.source_id, chips["url"],
                                   {"html": chips["body"], "http_status": 200}, PARSER_VERSION)
        if prices:
            prices["should_stop"] = lambda: bool(getattr(freshness, "stopped", None) or getattr(freshness, "denied", None))
        step = goto_and_capture(page, url, before_parse=persist, **prices)
        if step.get("classification") in SOURCE_DENIAL_CLASSIFICATIONS and not freshness.denied:
            freshness.deny()
        freshness.check()
        return step

    expected_card_code = mapping.source_card_id
    expected_treatment = card_print.treatment if card_print else None

    log_event(
        "collection_start",
        mapping_id=mapping.id,
        source=source.name if source else None,
        source_url=mapping.source_url,
        expected_card_code=expected_card_code,
        expected_treatment=expected_treatment,
        card_print_id=mapping.card_print_id,
        validate_only=validate_only,
        batch_run_id=batch_run_id,
    )

    holder: dict = {
        "product_classification": None,
        "product_classification_evidence": None,
        "product_condition_prices": None,
        "product_http_status": None,
        "product_html": None,
        "product_final_url": None,
        "extraction": None,
        "artwork_comparison": None,
        "sold_history": None,
        "sales_history_html": None,
        "sales_history_url": None,
        "sales_history_http_status": None,
        # Class name of a local exception the capture hit (turn stop guard), and the homepage's
        # exception class when the warm-up failed with one (failure class in the work's reasons).
        "local_error_class": None,
        "homepage_error_class": None,
    }

    def navigate(page, warm_up):
        """Homepage gate (when warming) and product capture on `page`."""
        if warm_up:
            # Stored as RAW, and the source-wide denial canary, on every
            # warm-up (per capture, or once per warmed turn).
            with deadline(settings.HOMEPAGE_NAV_TIMEOUT_S, "homepage_navigation"):
                homepage_step = capture_page(page, HOMEPAGE_URL)
            log_event(
                "homepage_result",
                mapping_id=mapping.id,
                http_status=homepage_step.get("http_status"),
                classification=homepage_step.get("classification"),
                error=log_text(homepage_step.get("error")),
                **({"text_normalized": homepage_step["text_normalized"]}
                   if homepage_step.get("text_normalized") else {}),
                batch_run_id=batch_run_id,
            )
            if "error" in homepage_step:
                holder["homepage_error_class"] = homepage_step.get("error_class")
                holder["local_error_class"] = homepage_step.get("error_class")

            homepage_ok = (
                "error" not in homepage_step
                and homepage_step.get("http_status") == 200
                and homepage_step.get("classification") == "normal_page"
            )
        else:
            # A turn whose context this homepage already warmed and gated.
            homepage_ok = True

        if not homepage_ok:
            holder["product_classification"] = homepage_step.get("classification", "navigation_error")
            log_event(
                "homepage_gate_failed",
                mapping_id=mapping.id,
                reason=holder["product_classification"],
                batch_run_id=batch_run_id,
            )
        else:
            with deadline(settings.PRODUCT_NAV_TIMEOUT_S, "product_navigation"):
                product_step = capture_page(page, mapping.source_url)
            log_event(
                "product_result",
                mapping_id=mapping.id,
                http_status=product_step.get("http_status"),
                classification=product_step.get("classification"),
                condition_prices=product_step.get("condition_prices"),
                error=log_text(product_step.get("error")),
                **({"text_normalized": product_step["text_normalized"]}
                   if product_step.get("text_normalized") else {}),
                batch_run_id=batch_run_id,
            )
            if "error" in product_step:
                holder["local_error_class"] = product_step.get("error_class")
            holder["product_classification"] = product_step.get("classification")
            holder["product_classification_evidence"] = product_step.get("classification_evidence")
            holder["product_condition_prices"] = product_step.get("condition_prices")
            holder["product_http_status"] = product_step.get("http_status")

            if product_step.get("classification") == "normal_page" and "error" not in product_step:
                html = product_step["html"]
                holder["product_html"] = html
                holder["product_final_url"] = product_step["final_url"]

                extraction = extract_product(
                    html, product_step["final_url"], expected_card_code, expected_treatment
                )
                holder["extraction"] = extraction
                # Every observed identity field is logged verbatim so
                # a verification record can be reconstructed from the
                # run's own evidence alone, without re-deriving
                # anything from database metadata. `conditions` is
                # the complete per-condition object (price_jpy +
                # raw_text), NOT list(keys) - reducing it to its keys
                # previously discarded every A-D price.
                extracted_fields = extraction["extracted"]
                log_event(
                    "extraction_result",
                    mapping_id=mapping.id,
                    extraction_status=extraction["extraction_status"],
                    fail_reasons=extraction["fail_reasons"],
                    observed_title=extracted_fields.get("title"),
                    observed_card_name=extracted_fields.get("card_name"),
                    observed_card_code=extracted_fields.get("card_code"),
                    observed_rarity=extracted_fields.get("rarity"),
                    observed_treatment=extracted_fields.get("treatment"),
                    observed_page_language=extracted_fields.get("page_language"),
                    observed_release_text=extracted_fields.get("release_text"),
                    observed_release_product_code=extracted_fields.get("release_product_code"),
                    observed_product_image_url=extracted_fields.get("product_image_url"),
                    raw_floor_jpy=extracted_fields.get("raw_floor_jpy"),
                    raw_floor_condition=extracted_fields.get("raw_floor_condition"),
                    conditions=extracted_fields.get("conditions") or {},
                    selector_version=extraction.get("selector_version"),
                    batch_run_id=batch_run_id,
                )

                candidate_image_url, artwork_error = artwork_url(
                    extraction["extracted"].get("product_image_url"),
                    product_step["final_url"],
                )
                official_image_url = card_print.image_url if card_print else None
                if candidate_image_url and official_image_url:
                    official_bytes = candidate_bytes = None
                    try:
                        with deadline(settings.IMAGE_FETCH_TIMEOUT_S, "image_fetch"):
                            image_fetch = freshness.request_bytes if freshness else fetch_bytes
                            official_bytes = image_fetch(page, official_image_url)
                            candidate_bytes = image_fetch(page, candidate_image_url)
                    except Exception:
                        if freshness:
                            freshness.check()  # budget/lease/source denial still fail closed
                    if official_bytes and candidate_bytes:
                        holder["artwork_comparison"] = compare_artwork(official_bytes, candidate_bytes)
                    else:
                        holder["artwork_comparison"] = {
                            "match": False,
                            "available": False,
                            "error": "image_fetch_failed",
                            "official_fetched": bool(official_bytes),
                            "candidate_fetched": bool(candidate_bytes),
                        }
                else:
                    holder["artwork_comparison"] = {
                        "match": False,
                        "available": False,
                        "error": artwork_error or "missing_official_image_url",
                    }
                # Owner 2026-11-04 (plan B): a refused comparison of two real images becomes a
                # match only for the exact mapping, print, listing and photo the owner confirmed.
                holder["artwork_comparison"] = confirm_owner_artwork(
                    holder["artwork_comparison"],
                    mapping_id=mapping.id,
                    card_print_id=mapping.card_print_id,
                    listing=mapping.canonical_source_listing_identity,
                    photo_url=extraction["extracted"].get("product_image_url"),
                )
                log_event(
                    "artwork_comparison_complete",
                    mapping_id=mapping.id,
                    match=holder["artwork_comparison"].get("match"),
                    owner_confirmed=holder["artwork_comparison"].get("owner_confirmed"),
                    hash_distances=holder["artwork_comparison"].get("hash_distances"),
                    aspect_ratio_relative_diff=holder["artwork_comparison"].get("aspect_ratio_relative_diff"),
                    batch_run_id=batch_run_id,
                )

                # Sold history: best-effort, evidence-only, never
                # gates the write (see sales_history.py).
                soup_for_link = BeautifulSoup(html, "html.parser")
                history_href, history_link_diag = find_sales_history_link(soup_for_link)
                # Sold history is not required by current-price work.
                if history_href and freshness is None:
                    history_url = urljoin(product_step["final_url"], history_href)
                    with deadline(settings.SALES_HISTORY_NAV_TIMEOUT_S, "sales_history_navigation"):
                        history_step = capture_page(page, history_url)
                    log_event(
                        "sales_history_result",
                        mapping_id=mapping.id,
                        http_status=history_step.get("http_status"),
                        classification=history_step.get("classification"),
                        **({"text_normalized": history_step["text_normalized"]}
                           if history_step.get("text_normalized") else {}),
                        batch_run_id=batch_run_id,
                    )
                    if history_step.get("classification") == "normal_page" and "error" not in history_step:
                        pid_match = re.search(r"/apparels/(\d+)", mapping.source_url)
                        product_id = pid_match.group(1) if pid_match else None
                        sold_history = parse_sales_history_page(history_step["html"], product_id)
                        sold_history["link_diagnostics"] = history_link_diag
                        sold_history["source_url"] = history_url
                        holder["sold_history"] = sold_history
                        holder["sales_history_html"] = history_step["html"]
                        holder["sales_history_url"] = history_url
                        holder["sales_history_http_status"] = history_step.get("http_status")
                        log_event(
                            "sold_history_extracted",
                            mapping_id=mapping.id,
                            availability_status=sold_history["availability_status"],
                            raw_sales_count=len(sold_history["raw_sales"]),
                            stable_identifier_available=sold_history["stable_identifier_available"],
                            batch_run_id=batch_run_id,
                        )
                else:
                    holder["sold_history"] = {
                        "availability_status": "not_exposed_on_current_product",
                        "raw_sales": [],
                        "stable_identifier_available": False,
                        "link_diagnostics": history_link_diag,
                    }
        return homepage_ok

    turn_ok = False
    local_error = None
    try:
        try:
            with deadline(settings.TOTAL_RUN_TIMEOUT_S, "total_run"):
                if turn is None:
                    with sync_playwright() as p:
                        log_event("playwright_ready", playwright_version=pkg_version("playwright"))
                        with deadline(settings.BROWSER_LAUNCH_TIMEOUT_S, "browser_launch"):
                            browser = p.chromium.launch(headless=True, timeout=settings.BROWSER_LAUNCH_TIMEOUT_S * 1000)
                            context = browser.new_context(
                                user_agent=DESKTOP_CHROME_UA,
                                viewport=DESKTOP_VIEWPORT,
                                locale="ja-JP",
                                extra_http_headers={"Accept-Language": DESKTOP_ACCEPT_LANGUAGE},
                                **({"service_workers": "block"} if freshness else {}),
                            )
                            if freshness:
                                freshness.install_browser(context)
                            page = context.new_page()

                        navigate(page, True)
                        if freshness:
                            freshness.settle_browser(page)
                        context.close()
                        browser.close()
                else:
                    turn_ok = _capture_in_turn(turn, freshness, navigate, holder)
        except DeadlineExceeded as exc:
            log_event("watchdog_triggered", mapping_id=mapping_id, label=str(exc), batch_run_id=batch_run_id)
            return MappingOutcome(mapping_id=mapping_id, stage="operational_error", reasons=[f"watchdog_triggered:{exc}"])
        except LockLost:
            # Must escape. This handler turns a failure into an outcome so the
            # BATCH can carry on to the next mapping - which is exactly the wrong
            # response to losing the lock, and its rollback() is what lets a dead
            # connection silently come back as a live unlocked one.
            raise
        except Exception as exc:  # never leave a half-written row
            session.rollback()
            local_error = type(exc).__name__
            log_event("collection_error", mapping_id=mapping_id, error=log_text(f"{type(exc).__name__}: {exc}"),
                      batch_run_id=batch_run_id)
            return MappingOutcome(mapping_id=mapping_id, stage="operational_error", reasons=[f"{type(exc).__name__}: {exc}"])
    finally:
        # Anything but a clean capture discards the warmed browser, so the
        # next attempt starts (and captures the homepage) like a fresh run.
        if turn is not None and not turn_ok:
            turn.discard("attempt_not_clean")
        if turn is not None:
            turn.note_attempt(local_error or holder["local_error_class"])

    classification = holder["product_classification"]
    source_denied = classification in SOURCE_DENIAL_CLASSIFICATIONS

    if holder["extraction"] is None:
        reasons = [f"no_extraction_attempted:classification={classification}"]
        if holder["homepage_error_class"]:
            # The exception class only, never its message (failure class in the health summary).
            reasons.append("homepage_error:" + failure_class_name(holder["homepage_error_class"]))
        if classification == PRICES_NOT_LOADED:
            # Which way the prices failed to load (condition_prices:<status>, and the stored
            # size-chips body's hash) reaches the work's last_failure, so health can tell a
            # slow render from a missing response and the body can be found.
            reasons += list(holder.get("product_classification_evidence") or [])
        log_event(
            "collection_no_write",
            mapping_id=mapping.id,
            reasons=reasons,
            source_denied=source_denied,
            batch_run_id=batch_run_id,
        )
        return MappingOutcome(
            mapping_id=mapping.id,
            stage="no_extraction_attempted",
            classification=classification,
            source_denied=source_denied,
            reasons=reasons,
        )

    if freshness and not validate_only:
        from snkrdunk_collector.due import write_capture
        freshness.begin_result()
        freshness.result = write_capture(session, mapping, holder, freshness)
        return MappingOutcome(mapping_id=mapping_id, stage=freshness.result.outcome,
                              written=bool(freshness.result.observation_ids))

    write_result = validate_and_write_observation(
        session=session,
        mapping=mapping,
        classification=classification,
        extraction=holder["extraction"],
        artwork_comparison=holder["artwork_comparison"],
        http_status=holder["product_http_status"],
        raw_html=holder["product_html"],
        source_url=holder["product_final_url"],
        parser_version=PARSER_VERSION,
        raw_snapshot_id=freshness.raw_snapshot_id if freshness else None,
    )

    if validate_only:
        session.rollback()
        if freshness:
            from app.services.freshness_integration import CaptureResult
            from datetime import timedelta

            conditions = (holder["extraction"].get("extracted") or {}).get(
                "conditions"
            ) or {}
            from snkrdunk_collector.extractor import raw_price_grades_unlisted

            no_listing = raw_price_grades_unlisted(
                conditions, (holder["extraction"].get("raw") or {}).get("condition_container") or {}
            )
            verified = write_result.identity_verified and (
                write_result.written or no_listing
            )
            from app.services.source_recovery import MISSING_ARTWORK_REASONS

            required_product = (
                holder["product_http_status"] == 200
                and holder["product_classification"] == "normal_page"
            )
            network_only = (
                not verified
                and no_listing
                and required_product
                and freshness.claim.resume_cursor.get("network_repair_of") is not None
                and set(write_result.reasons) <= MISSING_ARTWORK_REASONS
                and "artwork_not_confirmed_match:placeholder_image_url"
                in write_result.reasons
            )
            freshness.result = CaptureResult(
                "completed" if verified or network_only else "identity_refusal",
                raw_snapshot_id=freshness.raw_snapshot_id,
                failure=(
                    None
                    if verified
                    else ";".join(write_result.reasons) or "RAW outcome unconfirmed"
                ),
                resume_cursor={
                    **freshness.claim.resume_cursor,
                    "identity_verified": bool(write_result.identity_verified),
                    "required_product_verified": required_product,
                    "source_access_verified": network_only,
                    "identity_refusal_reasons": (
                        list(write_result.reasons) if network_only else []
                    ),
                    "raw_outcome": (
                        "quarantined"
                        if network_only
                        else (
                            "listed"
                            if write_result.written
                            else "no_listing" if no_listing else "unconfirmed"
                        )
                    ),
                },
                next_due_at=freshness.clock() + timedelta(days=36500),
            )
        log_event(
            "validation_result",
            mapping_id=mapping.id,
            would_write=write_result.written,
            reasons=write_result.reasons,
            identity_verified=write_result.identity_verified,
            identity_reasons=write_result.identity_reasons,
            identity_classification=_identity_classification(write_result),
            card_code_authority=write_result.card_code_authority,
            card_code_evidence=write_result.card_code_evidence,
            release_name_match_authority=write_result.release_name_match_authority,
            price_jpy=write_result.price_jpy,
            batch_run_id=batch_run_id,
        )
        return MappingOutcome(
            mapping_id=mapping.id,
            stage="validated_only",
            written=False,  # the session was just rolled back - nothing persisted
            would_write=write_result.written,
            floor_unavailable=_is_floor_unavailable(write_result),
            classification=classification,
            reasons=write_result.reasons,
            identity_verified=write_result.identity_verified,
            identity_reasons=write_result.identity_reasons,
            identity_classification=_identity_classification(write_result),
            card_code_authority=write_result.card_code_authority,
            card_code_evidence=write_result.card_code_evidence,
            card_code_evidence_type=write_result.card_code_evidence_type,
            release_name_match_authority=write_result.release_name_match_authority,
            price_jpy=write_result.price_jpy,
            condition_label=write_result.condition_label,
            artwork_match=(holder["artwork_comparison"] or {}).get("match"),
            raw_a_to_d=(holder["extraction"] or {}).get("extracted", {}).get("conditions"),
            sold_history=holder["sold_history"],
        )

    if not write_result.written:
        session.rollback()
        floor_unavailable = _is_floor_unavailable(write_result)
        log_event(
            "collection_no_write",
            mapping_id=mapping.id,
            reasons=write_result.reasons,
            identity_verified=write_result.identity_verified,
            identity_reasons=write_result.identity_reasons,
            identity_classification=_identity_classification(write_result),
            floor_unavailable=floor_unavailable,
            card_code_authority=write_result.card_code_authority,
            card_code_evidence_type=write_result.card_code_evidence_type,
            release_name_matched_via=write_result.release_name_match_authority,
            source_denied=False,
            batch_run_id=batch_run_id,
        )
        return MappingOutcome(
            mapping_id=mapping.id,
            stage="floor_unavailable" if floor_unavailable else "validation_failed",
            floor_unavailable=floor_unavailable,
            classification=classification,
            reasons=write_result.reasons,
            identity_verified=write_result.identity_verified,
            identity_reasons=write_result.identity_reasons,
            identity_classification=_identity_classification(write_result),
            card_code_authority=write_result.card_code_authority,
            card_code_evidence=write_result.card_code_evidence,
            card_code_evidence_type=write_result.card_code_evidence_type,
            release_name_match_authority=write_result.release_name_match_authority,
            price_jpy=write_result.price_jpy,
            condition_label=write_result.condition_label,
            artwork_match=(holder["artwork_comparison"] or {}).get("match"),
            raw_a_to_d=(holder["extraction"] or {}).get("extracted", {}).get("conditions"),
            sold_history=holder["sold_history"],
        )

    # Evidence retention for sold history (section 5): a standalone raw
    # snapshot, never a price_observations row - see writer.write_evidence_snapshot.
    if holder["sales_history_html"] is not None:
        write_evidence_snapshot(
            session=session,
            source_id=mapping.source_id,
            source_url=holder["sales_history_url"],
            http_status=holder["sales_history_http_status"],
            raw_html=holder["sales_history_html"],
            parser_version=PARSER_VERSION,
        )

    # MUTATION BOUNDARY (durable write). The rows were built under a verified
    # lock; this re-verifies at the moment they become permanent, so a lock
    # lost during the evidence-snapshot work above cannot be committed through.
    assert_lock_owned(session)
    session.commit()
    log_event(
        "collection_written",
        mapping_id=mapping.id,
        observation_id=write_result.observation_id,
        raw_snapshot_id=write_result.raw_snapshot_id,
        card_id=write_result.card_id,
        card_print_id=write_result.card_print_id,
        source_id=write_result.source_id,
        source_card_mapping_id=write_result.source_card_mapping_id,
        price_jpy=write_result.price_jpy,
        condition_label=write_result.condition_label,
        observed_at=write_result.observed_at,
        sold_history_status=(holder["sold_history"] or {}).get("availability_status"),
        sold_history_raw_sales_count=len((holder["sold_history"] or {}).get("raw_sales") or []),
        card_code_authority=write_result.card_code_authority,
        card_code_evidence_type=write_result.card_code_evidence_type,
        release_name_matched_via=write_result.release_name_match_authority,
        batch_run_id=batch_run_id,
    )
    return MappingOutcome(
        mapping_id=mapping.id,
        stage="written",
        written=True,
        would_write=True,
        identity_verified=write_result.identity_verified,
        identity_reasons=write_result.identity_reasons,
        identity_classification=_identity_classification(write_result),
        card_code_authority=write_result.card_code_authority,
        card_code_evidence=write_result.card_code_evidence,
        card_code_evidence_type=write_result.card_code_evidence_type,
        release_name_match_authority=write_result.release_name_match_authority,
        classification=classification,
        observation_id=write_result.observation_id,
        raw_snapshot_id=write_result.raw_snapshot_id,
        card_id=write_result.card_id,
        card_print_id=write_result.card_print_id,
        source_card_mapping_id=write_result.source_card_mapping_id,
        price_jpy=write_result.price_jpy,
        condition_label=write_result.condition_label,
        observed_at=write_result.observed_at,
        artwork_match=(holder["artwork_comparison"] or {}).get("match"),
        raw_a_to_d=(holder["extraction"] or {}).get("extracted", {}).get("conditions"),
        sold_history=holder["sold_history"],
    )


def run_one_mapping(mapping_id: int, validate_only: bool = False) -> int:
    session = SessionLocal()
    try:
        outcome = run_one_mapping_detailed(session, mapping_id, validate_only=validate_only)
        return 1 if outcome.stage in _NONZERO_EXIT_STAGES else 0
    finally:
        session.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--due-work", action="store_true", help="Opt in to preplanned shared due work; requires explicitly configured source admission.")
    group.add_argument("--mapping-id", type=int, help="Collect exactly one mapping by id.")
    group.add_argument(
        "--approved-mappings",
        action="store_true",
        help=(
            "Discover every approved, verified-print SNKRDUNK mapping from the "
            "database and process them sequentially in one bounded batch."
        ),
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Run the full navigation/classification/extraction/artwork/lineage check but never write to the database.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="--approved-mappings only: cap how many eligible mappings this run processes.",
    )
    parser.add_argument(
        "--mapping-ids",
        type=str,
        default=None,
        help=(
            "--approved-mappings only: comma-separated mapping ids to narrow the "
            "eligible set to. Ids outside the eligible set are silently excluded, "
            "never force-included (unless --allow-unapproved is also given)."
        ),
    )
    parser.add_argument(
        "--allow-unapproved",
        action="store_true",
        help=(
            "--approved-mappings only, and only together with --validate-only and "
            "--mapping-ids: bypass the review_status=approved/manual_verified=True/"
            "print-verification_status=verified eligibility gate so an explicit, "
            "caller-given list of not-yet-approved mapping ids can be identity/"
            "artwork re-verified in one bounded, sequential, safety-identical batch. "
            "Never widens what --mapping-ids targets beyond the ids given - it only "
            "relaxes which review states are eligible. Mechanically cannot write "
            "(validate_only is required), so it can never move an unapproved "
            "mapping into production on its own."
        ),
    )
    args = parser.parse_args()

    if args.due_work:
        if args.validate_only or args.mapping_ids or args.limit or args.allow_unapproved:
            parser.error("--due-work cannot be combined with legacy collection/validation filters")
        from snkrdunk_collector.due import run_due
        run_due()
        return


    if args.allow_unapproved and not (args.approved_mappings and args.validate_only and args.mapping_ids):
        parser.error("--allow-unapproved requires --approved-mappings, --validate-only, and --mapping-ids together.")

    if args.approved_mappings:
        from snkrdunk_collector.batch import run_batch  # local import avoids a top-level cycle

        mapping_ids = None
        if args.mapping_ids:
            try:
                mapping_ids = [int(x) for x in args.mapping_ids.split(",") if x.strip()]
            except ValueError:
                parser.error("--mapping-ids must be a comma-separated list of integers")

        result = run_batch(
            limit=args.limit,
            mapping_ids=mapping_ids,
            validate_only=args.validate_only,
            require_approved=not args.allow_unapproved,
        )
        sys.exit(result.exit_code)

    run_id_ts = datetime.now(timezone.utc).isoformat()
    log_event("run_start", run_at=run_id_ts, mapping_id=args.mapping_id, validate_only=args.validate_only)

    # A single-mapping REAL run writes exactly like a batch does, so it takes
    # the same single-run lock. Validate-only is unlocked: it persists
    # nothing, and an operator must be able to inspect one mapping while a
    # real run is in progress. See run_lock.
    from snkrdunk_collector.run_lock import (
        LOCK_LOST,
        SKIPPED_LOCKED,
        collection_lock,
        pinned_session,
    )

    # The work Session is built AFTER the lock, from the lock's own
    # connection, so this single-mapping run writes through the same backend
    # that holds the lock - identically to a batch. Constructing a Session
    # opens no connection, so deriving the engine costs nothing.
    probe = SessionLocal()
    try:
        lock_engine = probe.get_bind()
    finally:
        probe.close()

    try:
        with collection_lock(lock_engine, enabled=not args.validate_only) as lock:
            if not lock.acquired:
                log_event(
                    "run_skipped_locked",
                    mapping_id=args.mapping_id,
                    reason=lock.reason or SKIPPED_LOCKED,
                    detail=(
                        "another write-capable SNKRDUNK collection run holds the lock; "
                        "this mapping was not fetched, stamped or written"
                    ),
                )
                print(
                    "RESULT_JSON=" + json.dumps(
                        {"mapping_id": args.mapping_id, "stage": "skipped_locked",
                         "written": False, "reason": lock.reason or SKIPPED_LOCKED},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
                sys.exit(0)
            session = pinned_session(lock, SessionLocal)
            try:
                outcome = run_one_mapping_detailed(
                    session, args.mapping_id, validate_only=args.validate_only
                )
            finally:
                session.close()
    except LockLost as exc:
        # Same contract as the batch: stop, do not reacquire, say so plainly.
        # Nothing was stamped or written after ownership was lost - every
        # mutation boundary verifies before it mutates.
        log_event("run_lock_lost", mapping_id=args.mapping_id, reason=LOCK_LOST, detail=str(exc))
        print(
            "RESULT_JSON=" + json.dumps(
                {"mapping_id": args.mapping_id, "stage": "lock_lost",
                 "written": False, "reason": LOCK_LOST, "detail": str(exc)},
                ensure_ascii=False,
            ),
            flush=True,
        )
        sys.exit(1)

    log_event("run_complete", **asdict(outcome))
    print("RESULT_JSON=" + json.dumps(asdict(outcome), ensure_ascii=False), flush=True)
    sys.exit(1 if outcome.stage in _NONZERO_EXIT_STAGES else 0)


if __name__ == "__main__":
    main()
