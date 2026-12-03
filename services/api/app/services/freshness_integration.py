"""The shared opt-in collector/discovery boundary; no worker-specific scheduler.

Install opcg-collection-services from services/api in collector images. The caller
supplies its session (SNKRDUNK pins it to the singleton lock connection). Every
network grant commits before I/O; result fencing, domain writes, checkpoint writes
and completion share one transaction. Importing this module enables nothing.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
from urllib.parse import urljoin, urlsplit
import time

from sqlalchemy import select

from app.models import (
    FreshnessAttempt,
    FreshnessPriceState,
    FreshnessWork,
    RawSnapshot,
    SourceDispatchBudget,
    Source,
    SourceCardMapping,
)
from app.services.freshness_policy import FreshnessPolicy, utc_now
from app.services.freshness_queue import (
    PriceCategory,
    admit_request,
    claim_due,
    complete_claim,
    lock_for_result,
    pause_source,
    plan_refresh,
)

CATEGORIES = {
    "yuyutei": {"raw": PriceCategory("sell")},
    "snkrdunk": {
        "raw": PriceCategory("floor"),
        "psa10": PriceCategory("psa10_asking", "PSA10"),
    },
}

MAX_BROWSER_ASSET_REDIRECTS = 8
BROWSER_ADMISSION_VERSION = 3
VALIDATION_ADMISSION_VERSION = 1
CLAIM_CAP_RETRY_COUNT = 6
CLAIM_CAP_RETRY_SECONDS = 5

# Observed advertising hosts, never the source's application/API or artwork.
ADVERTISING_HOSTS = frozenset(
    {
        "www.googletagmanager.com",
        "googleads.g.doubleclick.net",
        "www.googleadservices.com",
        "connect.facebook.net",
        "www.facebook.com",
        "static.ads-twitter.com",
        "analytics.twitter.com",
        "t.co",
        "dynamic.criteo.com",
        "gum.criteo.com",
        "sslwidget.criteo.com",
        "www.rentracks.jp",
    }
)


def browser_request_role(request, main_navigation):
    """Conservative roles: unknown API requests remain evidence-critical.

    Scripts/styles and embedded frames are optional browser presentation. A
    failed one cannot establish a successful product check; the collector still
    requires its retained document and exact identity/price evidence.
    """
    if main_navigation:
        return "required_document", True
    if request.resource_type in {"script", "stylesheet", "document"}:
        return "optional_presentation", False
    return "required_application", True


def request_host_class(url):
    host = urlsplit(url).hostname
    if host in {"yuyu-tei.jp", "www.yuyu-tei.jp", "snkrdunk.com", "www.snkrdunk.com"}:
        return "source_application"
    if host in {"card.yuyu-tei.jp", "cdn.yuyu-tei.jp"}:
        return "source_asset"
    return "external"


def unnecessary_browser_resource(request):
    """Exclude presentation/account widgets, never price or identity evidence.

    Collectors parse HTML, including image URLs; artwork bytes are fetched by
    request_bytes under their own admission/denial checks. Browser-rendered
    images, fonts and media do not participate in either collector's evidence.
    SNKRDUNK's logged-out profile endpoint normally returns 403. The Bibian
    shopping widget is external to both sources and also refuses this session.
    Google conversion measurement is advertising telemetry, not source evidence.
    """
    if request.is_navigation_request():
        return False  # physical page routing and redirect guards stay intact
    if request.resource_type in {"image", "font", "media"}:
        return True
    parsed = urlsplit(request.url)
    return (
        parsed.hostname in ADVERTISING_HOSTS
        or (
            parsed.hostname == "www.google.com"
            and parsed.path == "/measurement/conversion"
        )
        or parsed.hostname == "bbc.bibian.co.jp"
        or (
            parsed.hostname == "snkrdunk.com"
            and parsed.path == "/v1/accounts/me"
            and request.method == "GET"
        )
    )


class AdmissionStopped(RuntimeError):
    pass


@dataclass
class CaptureResult:
    outcome: str
    raw_snapshot_id: int | None = None
    observation_ids: dict[str, int] = field(default_factory=dict)
    no_listing_categories: set[str] = field(default_factory=set)
    category_outcomes: dict[str, str] = field(default_factory=dict)
    failure: str | None = None
    resume_cursor: dict | None = None
    next_due_at: datetime | None = None


def plan_product(session, mapping_id, source_name, *, high_interest, request_bound):
    """One product, one mapping, all categories; explicit conservative cost bound."""
    actual_source = session.scalar(
        select(Source.name)
        .join(SourceCardMapping, SourceCardMapping.source_id == Source.id)
        .where(SourceCardMapping.id == mapping_id)
    )
    if actual_source != source_name:
        raise ValueError("mapping does not belong to the requested source")
    return plan_refresh(
        session,
        mapping_id,
        CATEGORIES[source_name],
        high_interest=high_interest,
        estimated_request_cost=request_bound,
    )


class Attempt:
    def __init__(
        self, session, claim, *, ownership_check=lambda session: None, clock=utc_now
    ):
        self.session, self.claim = session, claim
        self.ownership_check, self.clock = ownership_check, clock
        self.ordinal = 0
        self.charged_cost = 0
        self.stopped = None
        self.denied = False
        self.raw_snapshot_id = None
        self.result = None
        self.browser_closing = False
        self.active_routes = 0
        self.health = {"http_403": 0, "http_429": 0, "optional_resource": 0}
        # 403/429 on a non-critical request from the source's own hosts. Ordinary
        # captures tolerate these; a source probe treats any as a denial.
        self.source_optional_denials = 0

    def check(self):
        if self.stopped:
            raise AdmissionStopped(self.stopped)
        self.ownership_check(self.session)

    def admit(self, *, cost=1):
        self.check()
        try:
            granted = admit_request(
                self.session,
                self.claim.claim_token,
                ordinal=self.ordinal + 1,
                cost=cost,
                clock=self.clock,
            )
            if not granted:
                raise AdmissionStopped("request ordinal already consumed")
            self.ownership_check(self.session)
            self.session.commit()
            self.ordinal += 1
            self.charged_cost += cost
        except Exception as exc:
            self.session.rollback()
            self.stopped = str(exc)
            raise AdmissionStopped(self.stopped) from exc

    def record_http(self, status):
        if status in {403, 429}:
            self.health[f"http_{status}"] += 1

    def deny(self):
        self.denied = True
        try:
            self.ownership_check(self.session)
            pause_source(self.session, self.claim.claim_token, clock=self.clock)
            self.session.commit()
        finally:
            self.stopped = "source_denial"

    def install_browser(self, context):
        """Meter ALL browser traffic, including subresources and redirects.

        fetch never follows redirects implicitly. Asset GET/HEAD redirects are
        followed explicitly with a grant for each hop. Main-frame redirects
        remain refused so a fulfilled response cannot hide a changed physical
        product URL. Service
        workers must be blocked when the context is created. APIRequestContext is separate; use
        request_bytes for artwork. Even third-party resources are charged to the
        source, conservatively. WebSockets are blocked (not a collection input).
        """

        context.route("**/*", self.route_request)
        context.route_web_socket("**/*", lambda socket: socket.close())

    def route_request(self, route):
        self.active_routes += 1
        try:
            self._route_request_inner(route)
        finally:
            self.active_routes -= 1

    def _route_request_inner(self, route):
        response = None
        request = route.request
        if self.browser_closing or unnecessary_browser_resource(request):
            try:
                route.abort()
            except Exception:
                pass  # context may already be closing; nothing was sent
            return  # no network dispatch, so no budget grant is consumed
        # Iframes (advertising, embedded widgets) also report navigation.
        # Only the main frame carries the physical product URL identity.
        main_navigation = request.is_navigation_request() and (
            request.frame == request.frame.page.main_frame
        )
        role, critical = browser_request_role(request, main_navigation)
        url = request.url

        def diagnostic(event, **fields):
            print(
                json.dumps(
                    {
                        "event": event,
                        "work_id": self.claim.work_id,
                        "request_host_class": request_host_class(url),
                        "request_role": role,
                        "evidence_critical": critical,
                        "resource_type": request.resource_type,
                        "main_navigation": bool(main_navigation),
                        "http_status": response.status if response else None,
                        **fields,
                    }
                ),
                flush=True,
            )

        try:
            self.admit()
            response = route.fetch(max_redirects=0, max_retries=0, timeout=30000)
            redirects = 0
            headers = dict(route.request.headers)
            while 300 <= response.status < 400:
                if (
                    main_navigation
                    or route.request.method not in {"GET", "HEAD"}
                    or redirects >= MAX_BROWSER_ASSET_REDIRECTS
                ):
                    raise AdmissionStopped("unsupported browser redirect")
                location = response.headers.get("location")
                target = urljoin(url, location or "")
                parsed = urlsplit(target)
                if (
                    not location
                    or parsed.scheme not in {"http", "https"}
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                ):
                    raise AdmissionStopped("invalid asset redirect location")
                if (urlsplit(url).scheme, urlsplit(url).netloc) != (
                    parsed.scheme,
                    parsed.netloc,
                ):
                    headers = {
                        k: v
                        for k, v in headers.items()
                        if k.lower()
                        not in {"cookie", "authorization", "proxy-authorization"}
                    }
                self.admit()
                response = route.fetch(
                    url=target,
                    headers=headers,
                    max_redirects=0,
                    max_retries=0,
                    timeout=30000,
                )
                url = target
                redirects += 1
            if response.status in {403, 429}:
                diagnostic("browser_response_denied", outcome_category="denial")
                if critical:
                    self.record_http(response.status)
                    self.deny()
                else:
                    self.health["optional_resource"] += 1
                    if request_host_class(url) != "external":
                        self.source_optional_denials += 1
            route.fulfill(response=response)
        except Exception as exc:
            # A failed optional asset is a normal browser failure. It must
            # not poison later product navigation. Admission refusal,
            # denial and document failures still fence this attempt.
            # admit()/deny() already set self.stopped for budget, lease,
            # ownership and source-health refusals. A locally refused
            # optional redirect (POST, invalid location, or hop limit)
            # must abort that resource without poisoning the product.
            if not self.stopped and not critical:
                self.health["optional_resource"] += 1
            if self.stopped or critical:
                self.stopped = self.stopped or str(exc)
            diagnostic(
                "browser_request_stopped",
                reason_category=type(exc).__name__,
                attempt_stopped=bool(self.stopped),
            )
            try:
                route.abort()
            except Exception:
                pass  # teardown cannot revive a refused request

    def settle_browser(self, page, *, monotonic=time.monotonic):
        """Fence new traffic and settle granted routes before disposing context.

        Keep interception installed: removing routes while waiting would allow
        new requests to escape admission. Playwright's sync wait pumps pending
        callbacks without closing their API response context.
        """
        self.browser_closing = True
        end = monotonic() + 31  # route.fetch itself has a 30-second timeout
        while self.active_routes:
            if monotonic() >= end:
                self.stopped = self.stopped or "browser_route_settle_timeout"
                raise AdmissionStopped(self.stopped)
            page.wait_for_timeout(10)
        self.check()  # a late required denial/failure still fences publication

    def http_get(self, client, url):
        """Inject into discovery/validation transports without owning checkpoints.

        Redirects are returned as evidence, never followed invisibly. The caller
        may validate the location and call again (another grant and its pacing).
        HTTP clients must use a transport with retries disabled.
        """
        self.admit()
        response = client.get(url, follow_redirects=False)
        self.record_http(response.status_code)
        if response.status_code in {403, 429}:
            self.deny()
        return response

    def request_bytes(self, page, url):
        self.admit()
        response = page.context.request.get(
            url, max_redirects=0, max_retries=0, timeout=20000
        )
        self.record_http(response.status)
        if response.status in {403, 429}:
            print(
                json.dumps(
                    {
                        "event": "evidence_request_denied",
                        "work_id": self.claim.work_id,
                        "request_role": "required_artwork",
                        "request_host_class": request_host_class(url),
                        "evidence_critical": True,
                        "http_status": response.status,
                        "outcome_category": "denial",
                    }
                ),
                flush=True,
            )
            self.deny()
        self.check()
        if not response.ok:
            self.health["optional_resource"] += 1
        return response.body() if response.ok else None

    def snapshot(self, source_id, url, step, parser_version):
        """Persist evidence before parsing. Never use this for saved-file replay."""
        self.ownership_check(self.session)
        row = RawSnapshot(
            source_id=source_id,
            source_url=url,
            fetched_at=self.clock(),
            http_status=step.get("http_status") or 0,
            raw_content=step["html"],
            content_hash=hashlib.sha256(step["html"].encode()).hexdigest(),
            parser_version=parser_version,
        )
        self.session.add(row)
        from app.services.raw_dictionary_storage import encode_new_snapshot

        encode_new_snapshot(self.session, row)
        self.session.flush()
        snapshot_id = row.id
        self.ownership_check(self.session)
        self.session.commit()
        return snapshot_id

    def begin_result(self):
        self.check()
        if not lock_for_result(self.session, self.claim.claim_token, clock=self.clock):
            raise AdmissionStopped("result already completed; skip writer")

    def finish(self, result):
        """Caller has fenced BEFORE domain/checkpoint writes. Roll back on refusal."""
        try:
            self.ownership_check(self.session)
            if not lock_for_result(
                self.session, self.claim.claim_token, clock=self.clock
            ):
                self.session.rollback()
                return False
            complete_claim(
                self.session,
                self.claim.claim_token,
                outcome=result.outcome,
                actual_request_cost=self.charged_cost,
                raw_snapshot_id=result.raw_snapshot_id,
                observation_ids=result.observation_ids,
                no_listing_categories=result.no_listing_categories,
                category_outcomes=result.category_outcomes,
                failure=result.failure,
                resume_cursor=result.resume_cursor,
                next_due_at=result.next_due_at,
                clock=self.clock,
            )
            self.ownership_check(self.session)
            self.session.commit()
            return True
        except Exception:
            self.session.rollback()
            raise



class TurnMeter:
    """One context-level route for a due-work turn that reuses its browser.

    A turn keeps one warmed context across attempts, but every request is still
    metered by exactly one Attempt: the one bound with the page it opened.
    Unbound traffic, and traffic from any other page (including a closed
    page from an earlier attempt), is aborted before dispatch and never
    charged. Callers settle the bound attempt on its page before unbinding,
    so no granted route of one attempt is still active when the next binds.
    """

    def __init__(self):
        self.attempt = None
        self.page = None

    def install(self, context):
        context.route("**/*", self.route_request)
        context.route_web_socket("**/*", lambda socket: socket.close())

    def bind(self, attempt, page):
        if self.attempt is not None:
            raise RuntimeError("turn meter is already bound to an attempt")
        self.attempt, self.page = attempt, page

    def unbind(self, attempt):
        if self.attempt is attempt:
            self.attempt = self.page = None

    def route_request(self, route):
        attempt, page = self.attempt, self.page
        try:
            owned = attempt is not None and route.request.frame.page is page
        except Exception:
            owned = False  # no attributable page (worker, detached frame)
        if not owned:
            try:
                route.abort()
            except Exception:
                pass  # context may be closing; nothing was sent
            return  # no network dispatch, so no budget grant is consumed
        attempt.route_request(route)


def price_facts(session, work_id, *, clock=utc_now):
    """Detached API-reader contract. This does not change any public endpoint."""
    work = session.get(FreshnessWork, work_id)
    policy = FreshnessPolicy(
        headroom=timedelta(seconds=work.execution_headroom_seconds)
    )
    latest = session.scalar(
        select(FreshnessAttempt)
        .where(
            FreshnessAttempt.work_id == work_id, FreshnessAttempt.outcome.is_not(None)
        )
        .order_by(FreshnessAttempt.id.desc())
        .limit(1)
    )
    outcomes = (latest.category_outcomes or {}) if latest else {}
    facts = []
    for state in session.scalars(
        select(FreshnessPriceState).where(FreshnessPriceState.work_id == work_id)
    ):
        capture = state.last_valid_price_observed_at
        facts.append(
            dict(
                category=state.price_category,
                policy_version=work.policy_version,
                availability=state.availability,
                attempted_at=work.last_attempted_at,
                checked_at=state.last_successfully_checked_at,
                captured_at=capture,
                observation_id=state.last_observation_id,
                next_due_at=state.next_due_at,
                retry_not_before_at=state.retry_not_before_at,
                consecutive_failures=state.consecutive_failures or 0,
                expires_at=(
                    policy.expiry(capture, high_interest=work.high_interest)
                    if capture
                    else None
                ),
                freshness=policy.verdict(
                    capture, high_interest=work.high_interest, clock=clock
                ),
                category_outcome=outcomes.get(
                    state.price_category, latest.outcome if latest else "unknown"
                ),
                last_outcome=work.last_outcome,
            )
        )
    return facts


def _drain(
    session,
    source_id,
    owner,
    runner,
    *,
    runtime_seconds,
    mapping_seconds,
    chunk_size=70,
    shard_index=None,
    delay_seconds=1,
    ownership_check=lambda session: None,
    clock=utc_now,
    monotonic=time.monotonic,
    sleep=time.sleep,
    max_work=None,
    discovery_runner=None,
    telemetry=None,
    stop_check=None,
):
    """Serial bounded chunks. Claim just-in-time so unstarted tails stay pending.

    chunk_size bounds each inner chunk, not the catalogue. No calendar sleep;
    immediately select the next due chunk within the existing runtime budget.
    `stop_check` (optional) is read before each claim; a truthy return is a fixed
    reason string that ends the turn as `stopped_reason`, leaving the tail pending.
    """
    if (
        not 1 <= chunk_size <= 100
        or runtime_seconds <= 0
        or mapping_seconds <= 0
        or delay_seconds < 0
    ):
        raise ValueError(
            "positive bounded runtime/chunk and nonnegative pacing required"
        )
    if (
        session.scalar(
            select(SourceDispatchBudget).where(
                SourceDispatchBudget.source_id == source_id
            )
        )
        is None
    ):
        session.rollback()
        if telemetry is not None:
            telemetry["stopped_reason"] = "admission_unconfigured"
        return []  # unconfigured admission is closed, never unlimited
    if max_work is not None and (type(max_work) is not int or max_work < 1):
        raise ValueError("positive execution work bound required")
    deadline = monotonic() + runtime_seconds
    results = []
    while monotonic() + mapping_seconds <= deadline:
        for _ in range(chunk_size):
            if max_work is not None and len(results) >= max_work:
                if telemetry is not None:
                    telemetry["stopped_reason"] = "work_bound"
                return results
            if monotonic() + mapping_seconds > deadline:
                if telemetry is not None:
                    telemetry["stopped_reason"] = "runtime_bound"
                return results
            stop = stop_check() if stop_check is not None else None
            if stop:
                if telemetry is not None:
                    telemetry["stopped_reason"] = stop
                return results
            # A full shared claim cap can clear while this scheduled consumer
            # still has runtime. Retry only that explicit refusal for <=30s;
            # release the admission transaction before every five-second wait.
            # Other refusals retain their immediate stop and every retry uses
            # the original locking, fairness, reservation and ownership guards.
            for retry in range(CLAIM_CAP_RETRY_COUNT + 1):
                ownership_check(session)
                admission_status = {}
                claims = claim_due(
                    session,
                    source_id,
                    owner,
                    limit=1,
                    lease=timedelta(seconds=mapping_seconds + 60),
                    clock=clock,
                    yuyutei_shard_index=shard_index,
                    supported_kinds={"refresh"}
                    | ({"discovery"} if discovery_runner else set()),
                    admission_status=admission_status,
                )
                session.commit()
                if claims:
                    break
                capped = admission_status.get("reason") == "yuyu_active_claim_cap"
                if (
                    shard_index is None
                    or not capped
                    or retry == CLAIM_CAP_RETRY_COUNT
                    or monotonic() + CLAIM_CAP_RETRY_SECONDS + mapping_seconds
                    > deadline
                ):
                    if capped and telemetry is not None:
                        telemetry["stopped_reason"] = "active_claim_wait_bound"
                    return results
                sleep(CLAIM_CAP_RETRY_SECONDS)
            attempt = Attempt(
                session, claims[0], ownership_check=ownership_check, clock=clock
            )
            try:
                if discovery_runner and claims[0].kind == "discovery":
                    outcome = discovery_runner(session, claims[0], freshness=attempt)
                else:
                    outcome = runner(
                        session, claims[0].source_card_mapping_id, freshness=attempt
                    )
                if attempt.result is None:
                    session.rollback()
                    attempt.result = CaptureResult(
                        (
                            "source_denial"
                            if attempt.denied or outcome.source_denied
                            else (
                                "identity_refusal"
                                if outcome.stage
                                in {"validation_failed", "mapping_load_failed"}
                                else "transient_failure"
                            )
                        ),
                        failure=";".join(
                            filter(None, [attempt.stopped, *outcome.reasons])
                        ),
                    )
                if (
                    telemetry is not None
                    and getattr(outcome, "classification", None)
                    == "challenge_or_captcha"
                ):
                    telemetry["challenge"] += 1
                if attempt.result.raw_snapshot_id is None:
                    attempt.result.raw_snapshot_id = attempt.raw_snapshot_id
                attempt.finish(attempt.result)
            except AdmissionStopped as exc:
                session.rollback()
                attempt.result = CaptureResult(
                    "source_denial" if attempt.denied else "transient_failure",
                    failure=str(exc),
                    raw_snapshot_id=attempt.raw_snapshot_id,
                )
                attempt.finish(attempt.result)
            except Exception:
                session.rollback()
                # Ownership/lease failures propagate; the expired reservation is
                # recovered conservatively. Never reacquire a singleton here.
                raise
            if telemetry is not None:
                for field, count in attempt.health.items():
                    telemetry[field] += count
            results.append(price_facts(session, claims[0].work_id, clock=clock))
            session.commit()
            if attempt.result.outcome == "source_denial":
                if telemetry is not None:
                    telemetry["stopped_reason"] = (
                        "source_denial"
                        if attempt.result.outcome == "source_denial"
                        else "admission_stopped"
                    )
                return results
            sleep(delay_seconds)
    if telemetry is not None:
        telemetry["stopped_reason"] = "runtime_bound"
    return results


def drain(session, source_id, owner, runner, **kwargs):
    """Retain execution identity automatically on the natural due-work path."""
    from app.services.operational_health_runtime import execution

    with execution(
        session,
        source_id,
        owner,
        shard=kwargs.get("shard_index"),
        max_work=kwargs.get("max_work"),
        runtime_seconds=kwargs.get("runtime_seconds"),
        singleton=(
            "held"
            if session.info.get("snkrdunk_collection_lock_pid") is not None
            else "not_required" if kwargs.get("shard_index") is not None else "unknown"
        ),
    ) as telemetry:
        return _drain(
            session,
            source_id,
            telemetry["owner"] if telemetry else owner,
            runner,
            telemetry=telemetry,
            **kwargs,
        )
