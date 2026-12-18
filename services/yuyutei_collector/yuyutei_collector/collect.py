"""CLI entrypoints:

    python -m yuyutei_collector.collect --mapping-id <id>
    python -m yuyutei_collector.collect --approved-mappings

Runs, collects, and exits - no server, no scheduling (Railway Cron calls
this directly once configured). Exactly one homepage request, and only if
that is a genuine normal HTTP 200, exactly one product request per mapping.
No retries after 403/429/challenge/CAPTCHA or an extraction validation
failure. Writes at most one new price_observations row per mapping per
invocation, and only on full success - see writer.py.

`--approved-mappings` (see yuyutei_collector.batch) discovers every eligible
approved Yuyu-Tei mapping from the database and processes them one at a
time, sequentially, stopping the whole batch immediately on a source-wide
denial signal (403/429/CAPTCHA/challenge) - see that module's docstring for
the full batch-safety contract.

    python -m yuyutei_collector.collect --approved-mappings \
        --shard-index 0 --shard-count 9

selects only the eligible mappings where `id % 9 == 0`, so nine such runs
sweep the population exactly once between them. Sharding narrows WHICH
eligible mappings a run takes; it changes nothing about pacing, retries,
denial handling or what gets written.
"""

import argparse
from datetime import timedelta
import sys
from dataclasses import dataclass, field
from importlib.metadata import version as pkg_version

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from app.services.freshness_integration import CaptureResult
from yuyutei_collector.browser import (
    DeadlineExceeded,
    HOMEPAGE_URL,
    classify_capture,
    deadline,
    goto_and_capture_raw,
    homepage_session_ok,
    log_event,
    log_text,
    warm_up_homepage,
)
from yuyutei_collector.config import settings
from yuyutei_collector.db import SessionLocal
from yuyutei_collector.extractor import EXPECTED_TREATMENT, extract_with_agreement
from yuyutei_collector.models import CardPrint, Source, SourceCardMapping
from yuyutei_collector.telemetry import (
    RawSnapshotPersistenceError,
    persist_response_snapshot,
)
from yuyutei_collector.writer import validate_and_write_observation

PARSER_VERSION = "yuyutei-collector-v3"

# A page classified as one of these is a source-wide denial signal, not a
# per-mapping data problem - see extractor.classify_page. Both an HTTP 403
# and an HTTP 429/CAPTCHA/challenge page collapse into these two
# classifications; there is no finer-grained distinction available from a
# single page fetch. Anything else (navigation_error, other_status_NNN) is
# treated as a mapping-level/operational issue, not a source-wide denial -
# it does not, on its own, establish that Yuyu-Tei is blocking this client.
SOURCE_DENIAL_CLASSIFICATIONS = frozenset({"static_403", "challenge_or_captcha"})


@dataclass
class MappingOutcome:
    """Structured result of one run_one_mapping_detailed call - richer than
    the plain int exit code run_one_mapping() returns, so batch orchestration
    (see yuyutei_collector.batch) can distinguish a written observation from
    a mapping-level validation failure from a source-wide denial without
    re-parsing log lines."""

    mapping_id: int
    stage: str
    written: bool = False
    source_denied: bool = False
    classification: str | None = None
    # Where the attempt stopped, when it stopped badly. Purely descriptive and
    # never a gate: nothing in this module or batch.py branches on it. It
    # exists because `stage` alone cannot say WHERE a
    # "no_extraction_attempted" stopped - a homepage gate failure and a
    # product gate failure both produce that stage, and both can carry
    # classification=None when the navigation itself errored. That is exactly
    # the distinction mapping 413 (homepage timeout) needed and did not have.
    failure_stage: str | None = None
    # True only when the failure was the browser plumbing itself (a launch
    # that never completed, or a Playwright call that escaped the guarded
    # navigation helpers - see run_one_mapping_detailed's PlaywrightError
    # handler). It is NOT set for a mapping whose page merely timed out or
    # failed to parse: those leave a perfectly usable browser behind. Batch
    # orchestration uses it to tell "this URL is bad" apart from "this
    # container can no longer drive a browser".
    browser_unusable: bool = False
    reasons: list[str] = field(default_factory=list)
    observation_id: int | None = None
    raw_snapshot_id: int | None = None
    card_id: int | None = None
    card_print_id: int | None = None
    source_card_mapping_id: int | None = None
    price_jpy: int | None = None
    stock_status: str | None = None
    observed_at: str | None = None


# Stages that map to a nonzero single-mapping CLI exit code - see
# run_one_mapping(). Every other stage (no_extraction_attempted,
# validated_only, validation_failed, written) is a clean, no-crash outcome
# from the single-mapping CLI's point of view, even when no observation was
# written.
_NONZERO_EXIT_STAGES = frozenset({"mapping_load_failed", "operational_error"})

# deadline() labels -> the attempt phase they belong to. "total_run" is
# deliberately absent: a run that blew its overall budget did so somewhere
# unknown, and naming a phase would be a guess.
_DEADLINE_LABEL_STAGES = {
    "browser_launch": "browser_launch",
    "homepage_navigation": "homepage",
    "product_navigation": "product",
}


def _release_browser_objects(page, context, browser, *, mapping_id, batch_run_id) -> None:
    """Close this mapping's Playwright objects - always, and quietly.

    WHY THIS EXISTS. Until A12 the two close() calls sat inline on the
    homepage-gate and post-extraction paths, so every exception route skipped
    them: the three deadline() watchdogs, and any Playwright error outside the
    guarded navigation helpers. `sync_playwright().__exit__` then ran
    `p.stop()` with a browser still alive and, in the browser_launch case, a
    launch still in flight - which is where A11's
    "Future exception was never retrieved / TargetClosedError" pairs came
    from: driver futures resolving against objects nobody was left holding.

    Three rules, and each one is load-bearing:

    1. **Innermost first.** page, then context, then browser. Closing the
       browser out from under a page with an in-flight navigation is what
       leaves the Chromium process resolving a URL nobody will read.
    2. **Each handle is independent.** A raise closing the page must not cost
       us the context and browser closes - that is how one leaked page became
       a leaked browser process in A11.
    3. **Teardown is bounded and terminal.** It runs inside a finally, often
       while an exception is already propagating, so it may not hang and it
       may not raise. Failures are logged and consumed; the caller's original
       outcome is what survives.
    """
    for label, handle in (("page", page), ("context", context), ("browser", browser)):
        if handle is None:
            continue
        try:
            with deadline(settings.BROWSER_TEARDOWN_TIMEOUT_S, "browser_teardown"):
                handle.close()
        except Exception as exc:
            # Consumed on purpose. A teardown failure is worth seeing and is
            # never worth propagating: the mapping's real outcome has already
            # been decided by the time we get here.
            log_event(
                "browser_teardown_error",
                mapping_id=mapping_id,
                handle=label,
                error=log_text(f"{type(exc).__name__}: {exc}"),
                batch_run_id=batch_run_id,
            )



def _capture_in_turn(turn, freshness, navigate, result_holder) -> bool:
    """Capture on a new page in the turn's warmed context.

    The attempt is bound to the turn meter for exactly the lifetime of its
    page, and settled before it is unbound, so no other attempt can be
    charged for its traffic. Only an attempt that finds the turn cold warms
    the homepage (and pays for it). Returns True only when the capture was
    clean - homepage (if warmed) usable, product HTTP 200 and normal, attempt
    neither stopped nor denied, routes settled, page closed - so the turn may
    stay warm for the next attempt.
    """
    from app.services.freshness_integration import AdmissionStopped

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
            and result_holder["classification"] == "normal_product"
            and result_holder["http_status"] == 200
            and not freshness.stopped
            and not freshness.denied
        )
        try:
            freshness.settle_browser(page)
        except AdmissionStopped:
            # The stop is recorded on the attempt; the write path fences it
            # exactly as before. The browser is discarded.
            clean = False
    finally:
        turn.meter.unbind(freshness)
    if clean:
        try:
            with deadline(settings.BROWSER_TEARDOWN_TIMEOUT_S, "browser_teardown"):
                page.close()
        except Exception:
            clean = False
    if clean:
        turn.warm = True
    return clean


def _load_mapping(session, mapping_id: int) -> tuple[SourceCardMapping | None, Source | None, list[str]]:
    reasons: list[str] = []
    mapping = session.get(SourceCardMapping, mapping_id)
    if mapping is None:
        return None, None, [f"mapping_not_found:{mapping_id}"]
    source = session.get(Source, mapping.source_id)
    if source is None:
        reasons.append(f"source_not_found:{mapping.source_id}")
    if mapping.source_url is None:
        reasons.append("mapping_missing_source_url")
    return mapping, source, reasons


def run_one_mapping_detailed(
    session,
    mapping_id: int,
    validate_only: bool = False,
    batch_run_id: str | None = None,
    freshness=None,
    turn=None,
    probe: bool = False,
) -> MappingOutcome:
    """Does the actual navigation/extraction/write work for one mapping and
    returns a structured MappingOutcome. Takes an already-open `session`
    (rather than opening/closing its own, as run_one_mapping did) so batch
    mode can reuse one session across mappings without each mapping's
    rollback/commit touching a different connection."""
    if freshness is not None and validate_only:
        raise ValueError("due collection cannot use legacy validate-only")
    if probe and freshness is None:
        raise ValueError("a source probe requires its metered validation attempt")
    if turn is not None and freshness is None:
        raise ValueError("a reused turn browser requires a metered due attempt")
    mapping, source, load_reasons = _load_mapping(session, mapping_id)
    if load_reasons:
        log_event(
            "mapping_load_failed", mapping_id=mapping_id, reasons=load_reasons, batch_run_id=batch_run_id
        )
        return MappingOutcome(
            mapping_id=mapping_id,
            stage="mapping_load_failed",
            failure_stage="load",
            reasons=load_reasons,
        )

    expected_card_code = mapping.source_card_id
    # Three states, and they are not the same thing:
    #   print.treatment = "parallel"/"normal" -> the page must match it
    #   print.treatment = NULL                -> Atlas has not classified this
    #                                            print; no expectation at all
    #   no CardPrint context                  -> legacy EXPECTED_TREATMENT
    # Only the last one falls back, and only because there is no exact print
    # to take an expectation from.
    expected_treatment = EXPECTED_TREATMENT
    if mapping.card_print_id is not None:
        card_print = session.get(CardPrint, mapping.card_print_id)
        if card_print is not None:
            expected_treatment = card_print.treatment

    # Every Yuyu-Tei product page displays its own card code somewhere in
    # the visible text (see extractor._find_card_code_element) - using the
    # mapping's own source_card_id as the "expected content present" marker
    # is generic across every card, unlike a hardcoded name/word.
    product_expected_markers = [expected_card_code]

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

    result_holder: dict = {
        "extraction": None,
        "classification": None,
        "http_status": None,
        "html": None,
        "raw_snapshot_id": None,
        "observed_classification": None,
        "failure_stage": None,
    }

    def navigate(page, warm_up):
        """Homepage gate (when warming) and product capture on `page`."""
        # Same call discovery makes, so the two cannot drift apart -
        # see browser.warm_up_homepage, which is this block moved
        # verbatim (same constants, same helper, same deadline label
        # and timeout).
        if warm_up:
            homepage_step = warm_up_homepage(page)
            log_event(
                "homepage_result",
                mapping_id=mapping.id,
                http_status=homepage_step.get("http_status"),
                classification=homepage_step.get("classification"),
                error=log_text(homepage_step.get("error")),
                error_class=homepage_step.get("error_class"),
                **({"text_normalized": homepage_step["text_normalized"]}
                   if homepage_step.get("text_normalized") else {}),
                batch_run_id=batch_run_id,
            )

            homepage_ok = homepage_session_ok(homepage_step)
        else:
            # A turn whose context the homepage already warmed: the session
            # it established lives in that same context.
            homepage_ok = True

        if not homepage_ok:
            # A denied/error homepage is the terminal response for
            # this attempt. Preserve a real body when one was
            # obtained; navigation failures contain no ``html`` and
            # correctly leave the lineage NULL.
            if not validate_only and "html" in homepage_step:
                result_holder["failure_stage"] = "write"
                persisted = persist_response_snapshot(
                    bind=session.get_bind(),
                    source_id=mapping.source_id,
                    source_url=homepage_step.get("final_url") or HOMEPAGE_URL,
                    http_status=homepage_step.get("http_status"),
                    raw_content=homepage_step["html"],
                    parser_version=PARSER_VERSION,
                    batch_run_id=batch_run_id,
                    source_card_mapping_id=mapping.id,
                )
                result_holder["raw_snapshot_id"] = persisted.raw_snapshot_id
            result_holder["observed_classification"] = homepage_step.get("classification")
            result_holder["failure_stage"] = "homepage"
            log_event(
                "homepage_gate_failed",
                mapping_id=mapping.id,
                reason=homepage_step.get("classification", "navigation_error"),
                batch_run_id=batch_run_id,
            )
        else:
            with deadline(settings.PRODUCT_NAV_TIMEOUT_S, "product_navigation"):
                product_step = goto_and_capture_raw(page, mapping.source_url)

            # This is the raw-before-parse boundary. A captured body
            # is committed and linked to the attempt before even
            # page classification is allowed to inspect it.
            if "html" in product_step and not validate_only:
                result_holder["failure_stage"] = "write"
                persisted = persist_response_snapshot(
                    bind=session.get_bind(),
                    source_id=mapping.source_id,
                    source_url=mapping.source_url,
                    http_status=product_step.get("http_status"),
                    raw_content=product_step["html"],
                    parser_version=PARSER_VERSION,
                    batch_run_id=batch_run_id,
                    source_card_mapping_id=mapping.id,
                )
                result_holder["raw_snapshot_id"] = persisted.raw_snapshot_id

            product_step = classify_capture(product_step, product_expected_markers)
            log_event(
                "product_result",
                mapping_id=mapping.id,
                http_status=product_step.get("http_status"),
                classification=product_step.get("classification"),
                error=log_text(product_step.get("error")),
                error_class=product_step.get("error_class"),
                **({"text_normalized": product_step["text_normalized"]}
                   if product_step.get("text_normalized") else {}),
                batch_run_id=batch_run_id,
            )

            result_holder["classification"] = product_step.get("classification")
            result_holder["http_status"] = product_step.get("http_status")
            result_holder["observed_classification"] = product_step.get("classification")
            # Provisional: consulted only if the run ends without an
            # extraction. Once extraction is attempted the stage is
            # decided by the outcome instead (validation / written).
            result_holder["failure_stage"] = "product"

            if product_step.get("classification") == "normal_product" and "error" not in product_step:
                html = product_step["html"]
                result_holder["html"] = html
                result_holder["failure_stage"] = "extraction"
                extraction = extract_with_agreement(
                    html, mapping.source_url, expected_card_code, expected_treatment
                )
                result_holder["extraction"] = extraction
                log_event(
                    "extraction_result",
                    mapping_id=mapping.id,
                    extraction_status=extraction["extraction_status"],
                    fail_reasons=extraction["fail_reasons"],
                    sell_price_jpy=(extraction.get("extracted") or {}).get("sell_price_jpy"),
                    stock_status=(extraction.get("extracted") or {}).get("stock_status"),
                    promotion_state=(extraction.get("extracted") or {}).get("promotion_state"),
                    batch_run_id=batch_run_id,
                )
                # An indeterminate promotion verdict is a markup
                # signal worth seeing, and it is invisible in
                # extraction_status by design - it can never fail an
                # extraction. Logged on its own so a Yuyu-Tei markup
                # change shows up as a run of these lines rather than
                # as silence, and only when the two markers actually
                # disagreed: "none" and "sale" are both determined
                # answers and say nothing worth a second line.
                promotion = (
                    ((extraction.get("raw") or {}).get("dom") or {}).get("promotion") or {}
                )
                if promotion.get("reason") == "no_product_container":
                    # Already reported by extraction_fail_diagnostics
                    # below - the container is missing for the price
                    # too, so this would only duplicate it.
                    pass
                elif promotion.get("promotion_state") is None:
                    log_event(
                        "promotion_state_indeterminate",
                        mapping_id=mapping.id,
                        reason=promotion.get("reason"),
                        sale_badge=promotion.get("sale_badge"),
                        struck_price_element=promotion.get("struck_price_element"),
                        # Restated so one line shows that the price
                        # survived the disagreement, which is the
                        # whole point of not gating on it.
                        sell_price_jpy=(extraction.get("extracted") or {}).get("sell_price_jpy"),
                        batch_run_id=batch_run_id,
                    )
                if extraction["extraction_status"] != "extracted":
                    # Diagnostic-only detail (never used to accept a
                    # value) - the raw stock/price element text so a
                    # fail-closed disagreement can be root-caused
                    # without re-fetching the page.
                    dom = (extraction.get("raw") or {}).get("dom") or {}
                    jsonld = (extraction.get("raw") or {}).get("jsonld") or {}
                    log_event(
                        "extraction_fail_diagnostics",
                        mapping_id=mapping.id,
                        dom_stock_element=dom.get("stock_element"),
                        dom_price_candidates=dom.get("price_candidates"),
                        jsonld_availability=jsonld.get("offers_availability"),
                        jsonld_price=jsonld.get("offers_price"),
                        batch_run_id=batch_run_id,
                    )

        return homepage_ok

    turn_ok = False
    try:
        try:
            with deadline(settings.TOTAL_RUN_TIMEOUT_S, "total_run"):
                if turn is None:
                    with sync_playwright() as p:
                        log_event("playwright_ready", playwright_version=pkg_version("playwright"))
                        # Bound before the launch so the finally below can close
                        # whatever actually came into existence - a launch that dies
                        # part-way leaves some of these set and the rest None.
                        browser = None
                        context = None
                        page = None
                        try:
                            with deadline(settings.BROWSER_LAUNCH_TIMEOUT_S, "browser_launch"):
                                browser = p.chromium.launch(
                                    headless=True, timeout=settings.BROWSER_LAUNCH_TIMEOUT_S * 1000
                                )
                                context = browser.new_context(**({"service_workers": "block"} if freshness else {}))
                                if freshness:
                                    freshness.install_browser(context)
                                page = context.new_page()

                            navigate(page, True)

                        finally:
                            # The one guaranteed step. Reached by every route out
                            # of the block above: clean completion, the homepage
                            # gate, any of the three deadline watchdogs, and any
                            # Playwright error - so `sync_playwright().__exit__`
                            # below can never again run `p.stop()` against a live
                            # browser or an in-flight launch.
                            _release_browser_objects(
                                page,
                                context,
                                browser,
                                mapping_id=mapping_id,
                                batch_run_id=batch_run_id,
                            )
                else:
                    turn_ok = _capture_in_turn(
                        turn, freshness, navigate, result_holder
                    )
        except DeadlineExceeded as exc:
            log_event("watchdog_triggered", mapping_id=mapping_id, label=str(exc), batch_run_id=batch_run_id)
            return MappingOutcome(
                mapping_id=mapping_id,
                stage="operational_error",
                failure_stage=_DEADLINE_LABEL_STAGES.get(str(exc)),
                # A launch that never returned says nothing about this mapping and
                # everything about the container: the next mapping will ask the
                # same runtime for the same thing. Only this one label qualifies -
                # a homepage or product watchdog leaves the browser fine.
                browser_unusable=str(exc) == "browser_launch",
                reasons=[log_text(f"watchdog_triggered:{exc}")],
                raw_snapshot_id=result_holder["raw_snapshot_id"],
            )
        except RawSnapshotPersistenceError as exc:
            session.rollback()
            reason = log_text(f"raw_snapshot_persistence_failed:{exc}")
            log_event(
                "collection_raw_snapshot_failed",
                mapping_id=mapping_id,
                reason=reason,
                batch_run_id=batch_run_id,
            )
            return MappingOutcome(
                mapping_id=mapping_id,
                stage="operational_error",
                failure_stage="write",
                reasons=[reason],
            )
        except PlaywrightError as exc:
            # Reached only by a Playwright call OUTSIDE the guarded navigation
            # helpers: goto_and_capture_raw already absorbs every navigation error
            # (including page.title/page.content) into an {"error": ...} result,
            # and teardown is consumed by _release_browser_objects. What is left -
            # launch, new_context, new_page, and the TargetClosedError A11 raised
            # once its browser had gone - is by elimination the plumbing itself.
            session.rollback()
            log_event(
                "collection_error",
                mapping_id=mapping_id,
                error=log_text(f"{type(exc).__name__}: {exc}"),
                batch_run_id=batch_run_id,
            )
            return MappingOutcome(
                mapping_id=mapping_id,
                stage="operational_error",
                failure_stage=result_holder["failure_stage"],
                browser_unusable=True,
                reasons=[log_text(f"{type(exc).__name__}: {exc}")],
                raw_snapshot_id=result_holder["raw_snapshot_id"],
            )
        except Exception as exc:  # operational error - never leave a half-written row
            session.rollback()
            log_event(
                "collection_error",
                mapping_id=mapping_id,
                error=log_text(f"{type(exc).__name__}: {exc}"),
                batch_run_id=batch_run_id,
            )
            reason = (
                log_text(f"parser_failure:{type(exc).__name__}: {exc}")
                if result_holder["failure_stage"] == "extraction"
                else log_text(f"{type(exc).__name__}: {exc}")
            )
            return MappingOutcome(
                mapping_id=mapping_id,
                stage="operational_error",
                failure_stage=result_holder["failure_stage"],
                reasons=[reason],
                raw_snapshot_id=result_holder["raw_snapshot_id"],
            )
    finally:
        # Anything but a clean capture discards the warmed browser, so the
        # next attempt starts exactly as a fresh per-capture run does.
        if turn is not None and not turn_ok:
            turn.discard("attempt_not_clean")

    observed_classification = result_holder["observed_classification"]
    source_denied = observed_classification in SOURCE_DENIAL_CLASSIFICATIONS
    if freshness is not None and source_denied and not freshness.denied:
        # A challenge page (even HTTP 200) is recorded as a denial now, as
        # discovery does: it pauses the source and marks recovery work durably,
        # not only when (and if) the attempt settles.
        try:
            freshness.deny()
        except Exception as exc:  # noqa: BLE001 - the attempt still settles as source_denial
            session.rollback()
            log_event("source_denial_record_failed", mapping_id=mapping_id,
                      error=type(exc).__name__, batch_run_id=batch_run_id)

    if result_holder["extraction"] is None:
        reasons = [f"no_extraction_attempted:classification={observed_classification}"]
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
            failure_stage=result_holder["failure_stage"],
            classification=observed_classification,
            source_denied=source_denied,
            reasons=reasons,
            raw_snapshot_id=result_holder["raw_snapshot_id"],
        )

    result_holder["failure_stage"] = "validation"
    if freshness and probe:
        # Source probe (yuyutei_collector.recovery): the page was fetched and
        # its raw snapshot persisted under the metered attempt; validate the
        # identity exactly as a capture would, but write no price.
        freshness.begin_result()
        probe_check = validate_and_write_observation(
            session=session,
            mapping=mapping,
            classification=result_holder["classification"],
            extraction=result_holder["extraction"],
            raw_snapshot_id=result_holder["raw_snapshot_id"],
            write_observation=False,
        )
        session.rollback()
        verified = bool(probe_check.written)
        price_only = bool(probe_check.reasons) and all(
            reason.startswith("price_") for reason in probe_check.reasons)
        freshness.result = CaptureResult(
            "completed" if verified else ("transient_failure" if price_only else "identity_refusal"),
            raw_snapshot_id=result_holder["raw_snapshot_id"],
            failure=None if verified else ";".join(probe_check.reasons),
            resume_cursor={
                **(freshness.claim.resume_cursor or {}),
                "identity_verified": verified,
                "product_page_verified": result_holder["classification"] == "normal_product",
            } if verified else None,
            # A validation scope is one-shot; it is never due again.
            next_due_at=freshness.clock() + timedelta(days=36500) if verified else None,
        )
        return MappingOutcome(mapping_id=mapping_id, stage=freshness.result.outcome, written=False)
    if freshness:
        from yuyutei_collector.due import write_capture
        freshness.begin_result()
        freshness.result = write_capture(session, mapping, result_holder)
        return MappingOutcome(mapping_id=mapping_id, stage=freshness.result.outcome,
                              written=bool(freshness.result.observation_ids))
    try:
        write_result = validate_and_write_observation(
            session=session,
            mapping=mapping,
            classification=result_holder["classification"],
            extraction=result_holder["extraction"],
            raw_snapshot_id=result_holder["raw_snapshot_id"],
            write_observation=not validate_only,
        )
    except Exception as exc:
        session.rollback()
        reason = log_text(f"writer_failure:{type(exc).__name__}: {exc}")
        log_event(
            "collection_error",
            mapping_id=mapping_id,
            error=reason,
            batch_run_id=batch_run_id,
        )
        return MappingOutcome(
            mapping_id=mapping_id,
            stage="operational_error",
            failure_stage="write",
            reasons=[reason],
            raw_snapshot_id=result_holder["raw_snapshot_id"],
        )

    # The writer's validate-only branch performs no inserts. Roll back anyway
    # so this mode remains a categorical no-write boundary even if a future
    # validation helper starts staging state in the caller session.
    if validate_only:
        session.rollback()
        log_event(
            "validation_result",
            mapping_id=mapping.id,
            would_write=write_result.written,
            reasons=write_result.reasons,
            price_jpy=write_result.price_jpy,
            stock_status=write_result.stock_status,
            batch_run_id=batch_run_id,
        )
        return MappingOutcome(
            mapping_id=mapping.id,
            stage="validated_only",
            written=write_result.written,
            classification=observed_classification,
            reasons=write_result.reasons,
            price_jpy=write_result.price_jpy,
            stock_status=write_result.stock_status,
            raw_snapshot_id=None,
        )

    if not write_result.written:
        session.rollback()
        log_event(
            "collection_no_write",
            mapping_id=mapping.id,
            reasons=write_result.reasons,
            source_denied=False,
            batch_run_id=batch_run_id,
        )
        return MappingOutcome(
            mapping_id=mapping.id,
            stage="validation_failed",
            failure_stage="validation",
            classification=observed_classification,
            reasons=write_result.reasons,
            raw_snapshot_id=result_holder["raw_snapshot_id"],
        )

    try:
        session.commit()
    except Exception as exc:
        session.rollback()
        reason = log_text(f"writer_failure:{type(exc).__name__}: {exc}")
        log_event(
            "collection_error",
            mapping_id=mapping_id,
            error=reason,
            batch_run_id=batch_run_id,
        )
        return MappingOutcome(
            mapping_id=mapping_id,
            stage="operational_error",
            failure_stage="write",
            reasons=[reason],
            raw_snapshot_id=result_holder["raw_snapshot_id"],
        )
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
        stock_status=write_result.stock_status,
        promotion_state=write_result.promotion_state,
        observed_at=write_result.observed_at,
        batch_run_id=batch_run_id,
    )
    return MappingOutcome(
        mapping_id=mapping.id,
        stage="written",
        written=True,
        classification=observed_classification,
        observation_id=write_result.observation_id,
        raw_snapshot_id=write_result.raw_snapshot_id,
        card_id=write_result.card_id,
        card_print_id=write_result.card_print_id,
        source_card_mapping_id=write_result.source_card_mapping_id,
        price_jpy=write_result.price_jpy,
        stock_status=write_result.stock_status,
        observed_at=write_result.observed_at,
    )


def run_one_mapping(mapping_id: int, validate_only: bool = False) -> int:
    """Single-mapping CLI entrypoint - opens its own session, runs
    run_one_mapping_detailed, and translates the result to the exact same
    process exit codes this function has always returned: 0 for every clean
    outcome (including "no observation written"), 1 only for a mapping-load
    failure or an unexpected/operational error. Unchanged behavior; see
    MappingOutcome for the richer result batch mode consumes instead."""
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
            "Discover every approved, verified-print Yuyu-Tei mapping from the "
            "database and process them sequentially in one bounded batch."
        ),
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Run the full navigation/classification/extraction/lineage check but never write to the database.",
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
            "eligible set to (e.g. for a one-off batch over a just-approved group). "
            "Ids outside the eligible set are silently excluded, never force-included."
        ),
    )
    parser.add_argument(
        "--shard-index",
        type=int,
        default=None,
        help=(
            "--approved-mappings only: zero-based shard K of --shard-count N. "
            "Selects the eligible mappings where id %% N == K."
        ),
    )
    parser.add_argument(
        "--shard-count",
        type=int,
        default=None,
        help=(
            "--approved-mappings only: total number of shards N (>= 2). N is a fixed "
            "deployment constant - changing it re-assigns every mapping to a different "
            "shard, so a sweep spanning a change of N would double-collect some "
            "mappings and miss others."
        ),
    )
    args = parser.parse_args()

    if args.due_work:
        if args.validate_only or args.mapping_ids or args.limit:
            parser.error("--due-work cannot be combined with legacy collection/validation filters")
        if args.shard_count != 9 or args.shard_index is None or not 0 <= args.shard_index < 9:
            parser.error("--due-work requires --shard-count 9 and --shard-index 0..8")
        from yuyutei_collector.due import run_due
        run_due(shard_index=args.shard_index)
        return


    if args.approved_mappings:
        from yuyutei_collector.batch import run_batch, validate_shard  # local import avoids a top-level cycle

        mapping_ids = None
        if args.mapping_ids:
            try:
                mapping_ids = [int(x) for x in args.mapping_ids.split(",") if x.strip()]
            except ValueError:
                parser.error("--mapping-ids must be a comma-separated list of integers")

        # Refused rather than intersected. Both narrow the eligible set, so
        # combining them would silently collect the intersection - a set the
        # operator named neither of, and one that makes the shard's membership
        # depend on an id list instead of on `id % N`. The partition invariant
        # (every eligible mapping in exactly one shard) would no longer hold.
        if (args.shard_index is not None or args.shard_count is not None) and mapping_ids is not None:
            parser.error(
                "--mapping-ids cannot be combined with --shard-index/--shard-count: "
                "both narrow the eligible set, so the shard's membership would be ambiguous."
            )

        # Same rule the selector enforces, surfaced here as a clean CLI error
        # instead of a traceback.
        try:
            validate_shard(args.shard_index, args.shard_count)
        except ValueError as exc:
            parser.error(str(exc))

        result = run_batch(
            limit=args.limit,
            mapping_ids=mapping_ids,
            validate_only=args.validate_only,
            shard_index=args.shard_index,
            shard_count=args.shard_count,
        )
        sys.exit(result.exit_code)

    # Never silently ignored: a shard request on the single-mapping path means
    # the operator expected a subset selection that this path does not have.
    if args.shard_index is not None or args.shard_count is not None:
        parser.error("--shard-index/--shard-count apply to --approved-mappings only.")

    sys.exit(run_one_mapping(args.mapping_id, validate_only=args.validate_only))


if __name__ == "__main__":
    main()
