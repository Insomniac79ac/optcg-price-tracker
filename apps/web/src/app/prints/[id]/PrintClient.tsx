"use client";

import Link from "next/link";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

import { CurrentPriceFreshness } from "@/components/ui/CurrentPriceFreshness";
import { AppHeader } from "@/components/AppHeader";
import {
  RarityTermBadge,
  SpecialPrintBadge,
  UnknownRarityBadge,
} from "@/components/RarityBadge";
import { ErrorState, LoadingState } from "@/components/StateBlocks";
import { CardImageFrame } from "@/components/ui/CardImageFrame";
import { CatalogueLegend } from "@/components/ui/CatalogueLegend";
import { CollectorEmptyState } from "@/components/ui/CollectorEmptyState";
import { MarketIndexValue } from "@/components/ui/MarketIndexValue";
import { PrintAnalyticsSection, PrintMarketIndexHeadline } from "@/components/ui/PrintAnalyticsSection";
import { PrintCollectorActions } from "@/components/ui/PrintCollectorActions";
import { PrintWindowPerformance } from "@/components/ui/PrintWindowPerformance";
import {
  PrintPriceSeriesRows,
  type PriceHistoryStatus,
} from "@/components/ui/PrintPriceHistory";
import { InfoTip } from "@/components/ui/InfoTip";
import { SourceConstraintNote } from "@/components/ui/SourceConstraintNote";
import { SourceContributionNote } from "@/components/ui/SourceContributionNote";
import { ApiError } from "@/lib/api";
import { formatJpy } from "@/lib/format";
import { brand } from "@/lib/brand";
import { resolveCardImageUrl } from "@/lib/cardImage";
import styles from "@/components/ui/PrintDetail.module.css";
import { buildPriceHistoryView, type PriceHistoryView } from "@/lib/printPriceHistory";
import {
  fetchPrintAnalytics,
  pressedAnalyticsWindow,
  type PrintAnalytics,
} from "@/lib/printAnalytics";
import {
  describeUnavailableSource,
  isUnavailableSourceValue,
  unavailableSourceValues,
} from "@/lib/sourceAvailability";
import {
  contributionQualifier,
  displayedSourceValues,
  rangeIncludesReferenceOnly,
  REFERENCE_ONLY_RANGE_CAPTION,
} from "@/lib/sourceContribution";
import {
  fetchPrint,
  fetchPrintPrices,
  sourceDisplayName,
  type PrintDetail,
  type PrintSibling,
  type PrintMarketIndex,
  type PrintMarketIndexSourceValue,
  type PrintUiModel,
  missingEnglishNameTitle, toPrintUiModel,
} from "@/lib/prints";
import { describeSourceEvidence } from "@/lib/sourceEvidence";
import { useCollectorShelf, type CollectorShelf } from "@/lib/collectorShelf";
import { getTerm, specialPrintTerm, versionPrintingLabel, type Term } from "@/lib/terminology";
import { releaseLabelEnglish } from "@/lib/releaseNames";

/** The evidence type behind one source value: what kind of number this is,
 * and one sentence saying what it is not.
 *
 * A retail asking price, a dealer's buy quote, a median of completed sales and
 * the cheapest live listing are four different claims about a card, and this
 * page says which one it is showing rather than flattening them all into
 * "price". The wording lives in @/lib/sourceEvidence so it is written once
 * and matches whatever the API's `reference_type` says; an unrecognised type
 * falls through to the API's own string with no explanation rather than being
 * guessed at.
 *
 * NEUTRAL. Under Market Index v3 an eligible current listing counts toward the
 * index exactly like an eligible sold median, so this line is muted supporting
 * text in the panel's ordinary colour - no amber, no chip, nothing that reads
 * as a caveat. It answers "what am I looking at", not "what is wrong with
 * this". The genuinely excluding states - a platform-minimum listing, a stale
 * observation - keep their own louder vocabulary in SourceConstraintNote
 * directly beneath, and this line neither duplicates nor softens them.
 *
 * The explanation is a keyboard- and tap-operable disclosure rather than a
 * hover tooltip: most collectors read this page on a phone, where hover does
 * not exist. See InfoTip. */
function EvidenceTypeLine({ value }: { value: PrintMarketIndexSourceValue }) {
  const copy = describeSourceEvidence(value.reference_type);
  const label = copy?.label ?? value.reference_type;

  return (
    <p className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-text-secondary">
      <span>
        {label}
        {value.sample_size !== null && ` · ${value.sample_size} sales`}
      </span>
      {copy && <InfoTip label={`About ${copy.label}`} text={copy.explanation} />}
    </p>
  );
}

/** Where the artwork on this page came from, when the API said.
 *
 * A collector inspecting a print should be able to see whether they are
 * looking at a verified image of this exact printing or the canonical card
 * list's watermarked scan. Both facts come straight from `display_image`. */
function imageProvenance(print: PrintUiModel): string | null {
  if (!print.imageSource) return null;
  // Every source name now resolves through the one shared mapping, including
  // "bandai" - the API's identifier for the official ONE PIECE Card List.
  const source = sourceDisplayName(print.imageSource);
  return print.imageExactPrintVerified
    ? `${source} image · verified card version`
    : `${source} image`;
}

/** The collector-facing print detail page.
 *
 * The card is the hero and everything else supports it: a large, uncropped
 * presentation on the left, then identity, then the money, then the print's
 * own metadata. Nothing on this page is a dashboard widget, because a
 * collector opening a card is inspecting an object, not monitoring a
 * position.
 *
 * Every value rendered here comes from this print's own `GET /prints/{id}`
 * payload, plus `GET /prints/{id}/prices` for the price-history section - both
 * scoped server-side to this `card_print_id`. The sections that exist are the
 * ones the API can actually fill. Sibling printings are the API's own
 * `siblings` list, never inferred from the catalogue.
 *
 * History is fetched separately and deliberately non-blocking: it is
 * supporting evidence, so the card, its identity and its Market Index render
 * as soon as the print itself arrives, and a history request that fails simply
 * leaves that one section out rather than erroring the page.
 */
export default function PrintDetailPage({
  initialDetail = null,
  signedOutSignInHref = null,
}: {
  initialDetail?: PrintDetail | null;
  /** Server-built sign-in href for a signed-out first render. Null for a collector. */
  signedOutSignInHref?: string | null;
}) {
  const params = useParams<{ id: string }>();
  const printId = params?.id;

  const [print, setPrint] = useState<PrintUiModel | null>(initialDetail ? toPrintUiModel(initialDetail) : null);
  // Signed-in collectors only; a visitor makes no request (src/lib/collectorShelf.ts).
  const shelf = useCollectorShelf();
  const [detail, setDetail] = useState<PrintDetail | null>(initialDetail);
  const [history, setHistory] = useState<PriceHistoryView | null>(null);
  const [historyStatus, setHistoryStatus] = useState<PriceHistoryStatus>("loading");
  // The analytics window the client is ASKING FOR, and `null` is a real value
  // meaning "the server decides". The first request therefore names no window
  // at all, which is the only way `default_window` can be the server's answer
  // rather than something this page believes about it - and it keeps the case
  // where the two differ visible instead of papering over it.
  //
  // Changing it RE-ASKS the server rather than slicing a payload already in
  // hand: the headline, the availability map and the series all belong to the
  // window that produced them, and a locally narrowed copy would disagree with
  // every one of them.
  const [analyticsWindow, setAnalyticsWindow] = useState<string | null>(null);
  // The last `/analytics` answer, TAGGED with the print and window it answered
  // for. `loading` is then derived rather than tracked: a flag set beside the
  // request is a second copy of "which request is outstanding" that drifts
  // from the payload the moment two window changes overlap, and the tag makes
  // a stale answer for the previous window unusable by construction. `data:
  // null` records a request that failed, so a failure resolves rather than
  // spinning forever.
  const [analyticsResult, setAnalyticsResult] = useState<{
    printId: string;
    window: string | null;
    data: PrintAnalytics | null;
  } | null>(null);
  // Scoped to the PRINT, not the window. A window change keeps the previous
  // window's chart and headline on screen (dimmed) rather than swapping them
  // for a placeholder and back on every press. A PRINT change must still clear
  // them, or the previous card's figures would be what is left on screen while
  // this one loads.
  const analyticsForPrint =
    analyticsResult !== null && analyticsResult.printId === printId
      ? analyticsResult.data
      : null;
  const analyticsReady =
    analyticsResult !== null &&
    analyticsResult.printId === printId &&
    analyticsResult.window === analyticsWindow;
  // The pressed token is the SERVER's echo of what it answered, never the
  // local request state - which is null on the opening view and would leave
  // the control with nothing pressed.
  const pressedAnalytics = analyticsForPrint
    ? pressedAnalyticsWindow(analyticsForPrint)
    : (analyticsWindow ?? "");
  const [status, setStatus] = useState<"loading" | "error" | "not_found" | "ready">(initialDetail ? "ready" : "loading");

  useEffect(() => {
    if (!printId) return;
    let cancelled = false;
    // Reset on exact-print navigation before its asynchronous reads resolve.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (!initialDetail || String(initialDetail.card_print_id) !== printId) setStatus("loading");
    // Cleared on every id change so a previous print's history can never be
    // shown beneath a newly-loaded print while its own request is in flight.
    setHistory(null);
    setHistoryStatus("loading");
    fetchPrint(printId)
      .then((result) => {
        if (cancelled) return;
        setDetail(result);
        setPrint(toPrintUiModel(result));
        setStatus("ready");
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        // A print id that does not exist is a different fact from "the
        // catalogue is unreachable", and a collector who followed a stale
        // link deserves to be told which one happened rather than being
        // offered a Retry that can never succeed.
        setStatus(err instanceof ApiError && err.status === 404 ? "not_found" : "error");
      });
    fetchPrintPrices(printId)
      .then((result) => {
        if (cancelled) return;
        // The view model is built against the response's OWN card_print_id, so
        // the section can only ever describe the print the API answered for.
        const view = buildPriceHistoryView(result, result.card_print_id);
        setHistory(view);
        // A print no source has ever priced has no section to show, and the
        // placeholder must not sit there forever waiting for one.
        setHistoryStatus(view.series.length > 0 ? "ready" : "unavailable");
      })
      .catch(() => {
        // Supporting evidence: a history that cannot be loaded is a section
        // this page does without, not a page-level failure.
        if (cancelled) return;
        setHistory(null);
        setHistoryStatus("unavailable");
      });
    return () => {
      cancelled = true;
    };
  }, [printId, initialDetail]);

  // Separate from the effect above so a window change re-requests the analytics
  // alone - the print and its live source values did not change, and refetching
  // them would blank the identity band to redraw a chart.
  useEffect(() => {
    if (!printId) return;
    let cancelled = false;
    // `?? undefined` is what turns the opening view into a request with NO
    // window parameter. It is the difference between asking the server which
    // window to open on and telling it.
    fetchPrintAnalytics(printId, analyticsWindow ?? undefined)
      .then((result) => {
        if (cancelled) return;
        setAnalyticsResult({ printId, window: analyticsWindow, data: result });
      })
      .catch(() => {
        // Historical analytics that cannot be loaded costs the page its
        // analytics band, never its identity and never its live prices.
        if (cancelled) return;
        setAnalyticsResult({ printId, window: analyticsWindow, data: null });
      });
    return () => {
      cancelled = true;
    };
  }, [printId, analyticsWindow]);

  return (
    <div className="min-h-screen">
      <AppHeader />
      <main className={styles.page}>
        {/* The catalogue is the only place this page came from and the only
            place it links back to. */}
        <Link
          href="/cards"
          className={styles.breadcrumb}
        >
          <span aria-hidden="true">←</span> Card Prices
        </Link>

        {status === "loading" && (
          <div className="mt-4">
            <LoadingState>Loading this card…</LoadingState>
          </div>
        )}
        {status === "not_found" && (
          <div className="mt-4">
            <CollectorEmptyState
              title="This version could not be found."
              action={
                <Link
                  href="/cards"
                  className="text-xs font-medium text-accent-teal hover:text-accent-teal-hover"
                >
                  Browse the catalogue →
                </Link>
              }
            >
              The link may be out of date, or this version hasn’t been catalogued yet.
            </CollectorEmptyState>
          </div>
        )}
        {status === "error" && (
          <div className="mt-4">
            <ErrorState tone="collector">
              This card couldn’t be loaded right now.
            </ErrorState>
          </div>
        )}

        {status === "ready" && print && detail && (
          <article className={styles.layout}>
            <div className={styles.artwork}><CardStage print={print} /></div>
            <div className={styles.identity}>
              <Identity print={print} />
              <PrintCollectorActions
                cardPrintId={print.cardPrintId}
                versionLabel={[`${print.displayName} (${print.cardCode})`, print.printingType?.label, print.releaseCode && `Found in ${print.releaseCode}`].filter(Boolean).join(" · ")}
                shelf={shelf}
                signedOutSignInHref={signedOutSignInHref}
              />
            </div>
            <LiveMarket print={print} history={history} historyStatus={historyStatus} />
            <PrintMarketIndexHeadline analytics={analyticsForPrint} />
            <OtherVersions detail={detail} shelf={shelf} />
            <PrintAnalyticsSection
              analytics={analyticsForPrint}
              identity={{
                cardCode: print.cardCode,
                displayName: print.displayName,
                printingLabel: print.printingType?.label ?? null,
                releaseCode: print.releaseCode,
              }}
              pressed={pressedAnalytics}
              loading={!analyticsReady}
              onWindowChange={setAnalyticsWindow}
            />
            <div className={styles.performance}>
              <PrintWindowPerformance analytics={analyticsForPrint} loading={!analyticsReady} />
            </div>
            <AboutThisPrint print={print} detail={detail} />
          </article>
        )}
      </main>
    </div>
  );
}

/** Real exact-print artwork, in an Atlas surround. CardImageFrame retains
 * its resolver, verified geometry and uncropped presentation. */
function CardStage({ print }: { print: PrintUiModel }) {
  const provenance = imageProvenance(print);

  return (
    <div>
      <div className={styles.stage}>
        <div className={styles.card}>
          <CardImageFrame
            imageUrl={print.imageUrl}
            alt={`${print.displayName} (${print.cardCode})`}
            cardCode={print.cardCode}
            rarity={print.rarity}
            setCode={print.releaseCode}
            size="full"
            padded
            geometry={print.imageGeometry}
          />
        </div>
      </div>
      {provenance && (
        <p className={styles.provenance}>
          {provenance}
        </p>
      )}
      <p className={styles.provenance}>{brand.imageCredit}</p>
    </div>
  );
}

/** Name, then the print's own identifiers.
 *
 * The treatment is always rendered, in the API's own word, including
 * "normal" - two printings of one card are two separate collectible objects
 * here, and this page is where a collector confirms which one they are
 * looking at. Nothing is renamed to "base" or inferred; a plain printing just
 * gets a quiet chip instead of the gold one a distinct treatment earns. An
 * unclassified printing (treatment null) gets no chip at all rather than a
 * made-up word - the rest of its identity renders unchanged.
 */
function Identity({ print }: { print: PrintUiModel }) {
  const noEnglish = missingEnglishNameTitle(print);
  return (
    <header>
      {(!noEnglish || print.printingType || (print.specialPrint && print.rarityTerm)) && (
        <div className={styles.codes}>
          {!noEnglish && <span className="mono">{print.cardCode}</span>}
          {!noEnglish && print.rarityTerm && <RarityTermBadge term={print.rarityTerm} />}
          {print.specialPrint && (!noEnglish || print.rarityTerm) && <SpecialPrintBadge term={print.specialPrint} />}
          {!noEnglish && print.unknownRarityToken && <UnknownRarityBadge token={print.unknownRarityToken} />}
          {print.printingType && (
            <span className={styles.treatment} title={`${print.printingType.label} — ${print.printingType.definition}`}>
              {print.printingType.label}
            </span>
          )}
        </div>
      )}
      <h1>{noEnglish ? noEnglish.title : print.displayName}</h1>
      {noEnglish && print.nameJp && <p className={styles.japaneseName} lang="ja">{print.nameJp}</p>}
      <CompactPrice print={print} />
      <div className={styles.secondaryIdentity}>
        {!noEnglish && print.nameJp && print.nameJp !== print.displayName && <span lang="ja">{print.nameJp}</span>}
        {print.releaseCode && <span>Found in <span className="mono">{print.releaseCode}</span></span>}
      </div>
    </header>
  );
}

/** The current price, or why there is none, directly under the name on narrow
 * screens. Same backend fields and rules as "Current prices" below: nothing is
 * computed here, and disagreeing sources show no figure. */
function CompactPrice({ print }: { print: PrintUiModel }) {
  // Same breakpoint as the single-column layout in PrintDetail.module.css.
  const narrow = useMediaQuery("(max-width: 1023px)");
  if (!narrow) return null;
  return (
    <div className={styles.compactPrice} data-testid="compact-price">
      <span className={styles.compactPriceLabel}>Current Market Value</span>
      {print.marketIndex.sources_disagree === true ? (
        <div>
          <div className="text-sm font-semibold text-text-primary">Sources disagree</div>
          <p className="mt-0.5 text-[11px] leading-snug text-text-secondary">No single price shown. See each source price below.</p>
        </div>
      ) : (
        <MarketIndexValue index={print.marketIndex} size="md" tone="gold" showCoverage />
      )}
    </div>
  );
}

/** What this print costs RIGHT NOW, on each platform and as one index.
 *
 * THE LIVE HALF OF A DELIBERATE PAIR. Everything here is resolved at request
 * time from `GET /prints/{id}` and `GET /prints/{id}/prices`. The analytics
 * band above it is the ARCHIVED half - the newest value Atlas wrote down,
 * stamped with the day it belongs to - and the two are different numbers that
 * may legitimately differ, because the archive is written once daily and a
 * source that moves this morning appears here first. That is why the index
 * below is on a row that names itself rather than standing as a bare figure:
 * an unlabelled second "Market Index" on this page would read as a
 * contradiction of the one above.
 *
 * NOTHING HERE IS RECOMPUTED. The index, the per-source values, the range and
 * the change windows all arrive decided by the backend; this section chooses
 * where they sit and what they are called, and derives no price of its own.
 *
 * Coverage is stated by the source panels directly below - one panel per
 * source that actually reported, named and priced - rather than by a chip, so
 * a one-source index can never read as a two-source consensus and the page
 * keeps to the collector palette instead of the operational green/amber one.
 * `MarketIndexValue` still renders its own stale warning, and a null index
 * still says "Index unavailable" rather than ¥0.
 */
function LiveMarket({
  print,
  history,
  historyStatus,
}: {
  print: PrintUiModel;
  history: PriceHistoryView | null;
  historyStatus: PriceHistoryStatus;
}) {
  return (
    <section className={styles.current} data-testid="live-market">
      <h2 className="text-base font-semibold leading-snug text-text-primary">
        Current prices
      </h2>

      {/* THE LIVE INDEX, AND IT SAYS SO. This number is resolved at request
          time; the gold figure in the analytics band above is the newest value
          Atlas ARCHIVED, stamped with the day it belongs to. They agree most
          days and are not required to - the archive is written once daily, so
          a source that moves this morning shows up here first. Labelling both
          is what keeps that from reading as a contradiction, and it is why
          neither may appear as a bare "Market Index" figure. */}
      <div className="mt-3 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-border-muted/60 pb-3">
        <span className="text-[12px] text-text-secondary">Current Market Value</span>
        <div className="text-right">
          {print.marketIndex.sources_disagree === true ? (
            <WithheldHeadline />
          ) : (
            <MarketIndexValue
              index={print.marketIndex}
              size="lg"
              tone="gold"
              showCoverage={true}
            />
          )}
        </div>
      </div>
      <SourceContributionQualifier index={print.marketIndex} />
      {/* When the LIVE values above were last observed. It belongs here and
          only here: it describes the live index, and the archived headline in
          the analytics band carries its own `As of <day>` provenance instead.
          Putting a freshness line on that one would misread a once-daily
          archive as a stale reading. */}
      {print.latestObservationAt && (
        <p className="mt-2 text-[11px] text-text-faint">
          Latest price observation {print.latestObservationAt.slice(0, 10)} (UTC)
        </p>
      )}

      <p className="mt-3 text-sm text-text-secondary">Card Pirate Market Value estimates this exact version’s worth from tracked Japanese market data. Actual buying and selling prices may differ. Source asking prices, buy quotes and completed sales are shown separately below where reported.</p>
      <SourcePanels sources={print.marketIndex.source_values} />
      {print.marketIndex.auxiliary_values.some((value) => value.value_jpy !== null) && <section className="mt-5" aria-label="Other source prices"><h3 className="text-sm font-semibold">Other source prices</h3><p className="mt-1 text-xs text-text-secondary">For reference only. These prices are not used in Market Value.</p><SourcePanels sources={print.marketIndex.auxiliary_values} /></section>}

      <SourcePriceRange
        range={print.marketIndex.source_price_range}
        includesReferenceOnly={rangeIncludesReferenceOnly(print.marketIndex.source_values)}
      />

      {/* Per-source readings and the backend's own change windows. Unchanged
          from where they used to sit under the chart - they describe the LIVE
          source values above them, not the archived index, so this is the
          section they belong in. */}
      {historyStatus === "ready" && <PrintPriceSeriesRows view={history} />}
    </section>
  );
}

/** The headline when the sources behind it disagree (M1a, owner t1311u).
 *
 * The backend sets `sources_disagree` when the cheapest and dearest admissible
 * source values are more than 1.5x apart. The index is then a middle value
 * that no source reported, so no figure is shown here at all: the source
 * panels and the "Source range" line below carry every real price, low to
 * high. Nothing is computed in the browser, and `confidence` is not read (see
 * src/lib/marketIndexConfidence.test.ts). */
function WithheldHeadline() {
  return (
    <div data-testid="headline-withheld">
      <div className="text-sm font-semibold text-text-primary">Sources disagree</div>
      <p className="mt-1 text-[11px] leading-snug text-text-secondary">
        No single price shown. See each source price and the source range below.
      </p>
    </div>
  );
}

/** "1 of 2 source prices used" - the one line that reconciles a ¥120 index
 * sitting beside a visible ¥2,500 source price.
 *
 * Since Market Index v2 an admissible fallback source stands aside from the
 * aggregate whenever a non-fallback value is present, so the panels below can
 * legitimately show more prices than the index was computed from. Without
 * this line the page states two numbers and denies the reader any way to see
 * that both are correct.
 *
 * The numerator is the index's own `source_count` - the count it published
 * for itself - not a tally this page reconstructs from the source rows. See
 * @/lib/sourceContribution for why: a second implementation of the
 * contributor rule, running in a browser, is free to disagree with the number
 * it sits beneath.
 *
 * A count, not a judgement: no percentage, no spread, no warning, no claim
 * about which price is right. It renders only when the two counts actually
 * differ, so the ordinary two-contributor print gains nothing to read, and it
 * is 11px metadata beneath the gold figure, which stays the only number on
 * this page with weight. */
function SourceContributionQualifier({ index }: { index: PrintMarketIndex }) {
  const qualifier = contributionQualifier(index);
  if (!qualifier) return null;

  return (
    <p className="mt-1.5 text-[11px] leading-snug text-text-secondary">{qualifier}</p>
  );
}

/** How far apart the sources behind the index above actually were.
 *
 * The index alone cannot say: with two sources it is their midpoint, and a
 * midpoint reads identically whether the sources agreed within 5% or disagreed
 * by tenfold. One quiet line answers that at the moment of doubt, in the same
 * 11px metadata scale as the "Updated ..." caption beneath it, so the gold
 * index value stays the only figure on this page with weight.
 *
 * Every decision here belongs to the backend. Which values were eligible,
 * which is low and which is high, and whether a range exists at all arrive
 * decided in `source_price_range`; this component renders two numbers and
 * never computes a minimum, a threshold, or a spread. Absent, null, or a
 * single eligible source (the backend sends null below two) renders nothing
 * at all rather than a self-referential "X to X".
 *
 * Equal endpoints print once: two sources landing on the same yen figure is a
 * real, measured agreement, and "¥1,500 - ¥1,500" would only look broken. */
function SourcePriceRange({
  range,
  includesReferenceOnly,
}: {
  range: PrintMarketIndex["source_price_range"];
  /** Whether an endpoint of this span is a price that did not feed the index.
   * Decided by the caller from `contributes_to_index`; this component still
   * computes nothing. */
  includesReferenceOnly: boolean;
}) {
  if (!range) return null;

  const { low_jpy, high_jpy } = range;
  return (
    <>
      <p className="mt-1.5 text-[11px] leading-snug text-text-secondary">
        Source range{" "}
        <span className="mono tabular">
          {low_jpy === high_jpy
            ? formatJpy(low_jpy)
            : `${formatJpy(low_jpy)} – ${formatJpy(high_jpy)}`}
        </span>
      </p>
      {/* The range is built from every ADMISSIBLE value, before the v2
          contributor filter, so its endpoints can include a price the index
          did not use. Saying so is what keeps "Source range ¥120 - ¥2,500"
          beside a ¥120 index from reading as a contradiction. */}
      {includesReferenceOnly && (
        <p className="mt-0.5 text-[11px] leading-snug text-text-faint">
          {REFERENCE_ONLY_RANGE_CAPTION}
        </p>
      )}
    </>
  );
}

/** What one source that reported no price says, in place of the price.
 *
 * TWO DIFFERENT CLAIMS, WRITTEN DIFFERENTLY. "Price unavailable" is the honest
 * default when we do not know why a number is missing. When the backend does
 * know - `insufficient_sold_and_no_floor`, SNKRDUNK's own verdict that it read
 * the product and found nothing on offer - the panel says "No current listing"
 * instead, because that is a fact about the marketplace rather than a fact
 * about our data, and a collector reads the two very differently. The choice is
 * made in @/lib/sourceAvailability from the published reason; nothing here
 * inspects the source's name or infers a state from a null.
 *
 * THE DISCLOSURE EXISTS TO STOP A MISREADING. "No current listing" beside a
 * card that another shop prices could be taken as a verdict on the card's
 * worth. It is not one - a card can be scarce, expensive and simply not
 * individually listed today - so the sentence saying so is one tap or one
 * Enter away, in the same keyboard- and touch-operable disclosure the evidence
 * labels above use. See InfoTip.
 *
 * Still no number, no evidence label, no constraint note and no contribution
 * note: there is no price here for any of them to describe. */
function UnavailablePriceLine({ value }: { value: PrintMarketIndexSourceValue }) {
  const copy = describeUnavailableSource(value);

  return (
    /* Sentence case in the secondary colour at body scale, not the 20px
       tabular mono a price gets: the panel must read as a statement about this
       source, never scan as a figure. */
    <p className="mt-2 flex flex-wrap items-center gap-1.5 text-sm text-text-secondary">
      <span>{copy.label}</span>
      {copy.explanation && (
        <InfoTip label={`About ${copy.label}`} text={copy.explanation} />
      )}
    </p>
  );
}

/** The real per-source values behind the index, each labelled with what it
 * actually is - and, beside them, the sources that reported nothing.
 *
 * The panels *are* the coverage statement, which is why a source with no price
 * gets one too: it is named, and its panel says "Price unavailable" instead of
 * a figure. Never ¥0, never a dash, never an empty panel - each of those is a
 * price-shaped mark standing where a price belongs, and the honest claim here
 * is a sentence saying there is no price to show. Without it, a print priced by
 * one shop and not the other looked exactly like a print only one shop had ever
 * been asked about.
 *
 * An unavailable panel appears only when another source on this print did
 * report a number, so a print no source priced still shows no "Market sources"
 * section at all and "Index unavailable" above stands as the single statement -
 * see @/lib/sourceAvailability. Priced panels come first, in the API's order.
 *
 * An unavailable panel carries the source name and that one sentence, and
 * nothing else: the evidence type, the observation date, the constraint note
 * and the contribution note all describe a NUMBER, and there is no number here
 * for them to be about. Nothing is derived: the price, its reference type, when
 * it was observed and its sample size (when the value is a median of sales) all
 * ride on the same `source_values` entry.
 */
function SourcePanels({ sources }: { sources: PrintMarketIndexSourceValue[] }) {
  const rows = [...displayedSourceValues(sources), ...unavailableSourceValues(sources)];
  if (rows.length === 0) return null;

  return (
    // No heading of its own any more: these panels sit inside "Current prices"
    // directly, beneath the live index they are the sources for, and a second
    // heading between the two would split one statement into two sections.
    <div className="mt-3">
      <div className={styles.sources}>
        {rows.map((row) => (
          <div
            key={`${row.source}-${row.reference_type}`}
            className={styles.sourceRow} data-source-row=""
          >
            <div className="flex items-center gap-2 text-xs font-medium text-text-secondary">
              <span>{sourceDisplayName(row.source)}</span>
              {row.stale && (
                <span className="rounded bg-signal-warning/15 px-1 py-px text-[9px] normal-case tracking-normal text-signal-warning">
                  stale
                </span>
              )}
            </div>
            {isUnavailableSourceValue(row) ? (
              <div><UnavailablePriceLine value={row} /><CurrentPriceFreshness data={{ observedAt: row.observed_at, freshness: row.stale ? "stale" : "unknown" }} /></div>
            ) : (
              <>
                <div className={`${styles.sourcePrice} tabular`}>
                  {formatJpy(row.value_jpy)}
                </div>
                <EvidenceTypeLine value={row} />
                <CurrentPriceFreshness data={{ observedAt: row.observed_at, freshness: row.stale ? "stale" : "unknown" }} />
                <SourceConstraintNote value={row} />
                <SourceContributionNote value={row} />
              </>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

/** Exact-print identity only: no sibling prices or follow-up requests. */
/** The grid holds at most two rows (4 columns below 1280px, 5 from there);
 * the phone swipe row holds the same 8. Past that, "Show all" leads to the
 * card's all-versions page, which marks the version the reader came from. */
const VERSIONS_SHOWN = 8;
const VERSIONS_SHOWN_WIDE = 10;

function OtherVersions({ detail, shelf }: { detail: PrintDetail; shelf: CollectorShelf }) {
  const siblings = detail.siblings.filter((sibling) => sibling.card_print_id !== detail.card_print_id);
  if (siblings.length === 0) return null;
  const total = siblings.length + 1;
  return (
    <section className={styles.siblings} aria-labelledby="other-versions-heading">
      <h2 id="other-versions-heading">Other versions</h2>
      <ul className={styles.printingStrip} aria-label="Card versions" tabIndex={0}>
        <li className={styles.currentPrinting}>
          <VersionCard version={detail} current owned={shelf.held.get(detail.card_print_id)?.quantity ?? null} />
        </li>
        {siblings.map((sibling) => (
          <li key={sibling.card_print_id}>
            <Link href={`/prints/${sibling.card_print_id}`} className={styles.printingLink}>
              <VersionCard version={sibling} owned={shelf.held.get(sibling.card_print_id)?.quantity ?? null} />
            </Link>
          </li>
        ))}
      </ul>
      {total > VERSIONS_SHOWN && detail.card_code && (
        <Link
          href={`/cards/code/${encodeURIComponent(detail.card_code)}?from=${detail.card_print_id}`}
          className={`${styles.showAllVersions} ${total <= VERSIONS_SHOWN_WIDE ? styles.showAllNarrowOnly : ""}`}
          data-testid="show-all-versions"
        >
          Show all {total} versions <span aria-hidden="true">→</span>
        </Link>
      )}
    </section>
  );
}

function VersionCard({ version, current = false, owned = null }: { version: PrintSibling; current?: boolean; owned?: number | null }) {
  const name = version.name_en || version.name_jp || version.card_code || "Card version";
  // Special category and printing type are independent facts. Ordinary
  // rarity stays in the detail metadata; raw treatment tokens add no label.
  const descriptors = [specialPrintTerm(version.rarity)?.label, versionPrintingLabel(version.official_asset_variant)]
    .filter(Boolean).join(" · ");
  const release = version.release_product_id != null
    ? releaseLabelEnglish(version.release_code, version.release_name)
    : null;
  return (
    <>
      <CardImageFrame imageUrl={resolveCardImageUrl(version.display_image?.url || version.image_url)}
        alt={`${name} (${version.card_code ?? ""})`} cardCode={version.card_code}
        size="full" padded geometry={version.display_image?.url ? version.display_image.geometry : null} />
      <span className={styles.versionName}>{name}</span>
      <span className={`${styles.versionCode} mono`}>{version.card_code}</span>
      {descriptors && <span className={styles.versionDescriptor}>{descriptors}</span>}
      <span className={styles.versionRelease}>{release ? `Found in ${release}` : "Release not recorded"}</span>
      {(current || owned) && (
        <span className={styles.versionBadges}>
          {current && <span className={styles.currentBadge}>Current</span>}
          {owned ? <span className={styles.ownedBadge} data-testid="owned-badge">In your collection ×{owned}</span> : null}
        </span>
      )}
    </>
  );
}

/** Compact Atlas metadata: only fields supplied for this print. */
function AboutThisPrint({ print, detail }: { print: PrintUiModel; detail: PrintDetail }) {
  // Six separate facts, deliberately not collapsed into one another, in the
  // order a collector reads them: which card this is, where the card came
  // from, where THIS printing turned up, how scarce the card is, whether the
  // printing is a special category, and which printing it is.
  //
  // "Set" and "Found in" are different products for a reprint, and only one of
  // them is the card's origin - so "Set" appears only when the API genuinely
  // has an `original_set_code`, and never borrows the release product to fill
  // the row. "Rarity" appears only when an ordinary rarity is actually
  // established for the card (see rarityFacts in lib/prints.ts): a Treasure
  // Rare whose card-level rarity the catalogue never settled gets no Rarity
  // row at all rather than a guess. Nothing here is dashed or defaulted - an
  // absent value is an absent row.
  const rows: { term: string; value: string; hint?: string }[] = [
    { term: "Card code", value: print.cardCode },
    ...termRow("Set", print.originalSetCode, getTerm("identity.set")),
    ...termRow("Found in", detail.release_product_id != null
      ? releaseLabelEnglish(detail.release_code, detail.release_name)
      : print.releaseCode, getTerm("identity.found_in")),
    ...termRow(
      "Rarity",
      print.rarityTerm?.label ?? null,
      print.rarityTerm,
      // Said out loud rather than left implicit: on an SP Card this rarity is
      // the card's, read from its own set, not a token printed on this
      // printing's catalogue entry - which is the whole reason it can sit
      // beside "SP Card" without the two contradicting each other.
      print.rarityIsCardLevel ? "The card's rarity, from its own set." : undefined,
    ),
    ...termRow("Variant", print.specialPrint?.label ?? null, print.specialPrint),
    ...termRow("Version", print.printingType?.label ?? null, print.printingType),
    // The fail-safe: a rarity token this build cannot classify is still
    // published evidence, so it is shown verbatim under a heading that claims
    // nothing about what it means.
    ...termRow("Published rarity", print.unknownRarityToken, null),
    ...(print.cardType ? [{ term: "Card type", value: print.cardType }] : []),
    ...(detail.colors && detail.colors.length > 0
      ? [{ term: detail.colors.length > 1 ? "Colours" : "Colour", value: detail.colors.join(" · ") }]
      : []),
    ...(print.language
      ? [{ term: "Language", value: print.language.toLowerCase() === "jp" ? "Japanese" : print.language.toUpperCase() }]
      : []),
  ];

  return (
    <section className={styles.metadata}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold leading-snug text-text-primary">
          About this card
        </h2>
        {/* The same key as the catalogue, on the page where a collector is
            most likely to be asking what "SP Card" is next to "Super Rare".
            The row hints below are a mouse-only enhancement; this is the
            route that works on a phone and from the keyboard. */}
        <CatalogueLegend />
      </div>
      <dl className={styles.metadataRows}>
        {rows.map((row) => (
          <div
            key={row.term}
            title={row.hint}
            className="flex items-baseline justify-between gap-4 border-b border-border-muted/60 pb-2.5"
          >
            <dt className="text-xs text-text-muted">{row.term}</dt>
            <dd className="text-sm text-text-secondary">{row.value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** One "About this print" row, or none at all when the value is absent.
 *
 * Every row on this page is omitted rather than dashed when it has no value,
 * and doing that inline for six rows buried the rule in ternaries. The `hint`
 * is the term's own definition plus, where the term records one, the raw token
 * Bandai published - which is the one place a collector can still see
 * "SPカード" and understand where "SP Card" came from.
 */
function termRow(
  label: string,
  value: string | null,
  term: Term | null,
  note?: string,
): { term: string; value: string; hint?: string }[] {
  if (!value) return [];
  if (!term) return [{ term: label, value }];
  // The raw token is quoted only for a special print, which is the one case
  // where it is a different vocabulary rather than the label abbreviated:
  // "SPカード" explains where "SP Card" came from. Beside "Super Rare",
  // 'published as "SR"' would be noise - and on an SP print it would be wrong,
  // because that rarity came from the card, not from this catalogue entry.
  const raw = term.category === "special_print" ? term.sourceLabel : undefined;
  // ...and only where the token is not simply the label already on screen:
  // 'published as "TR"' beside a TR badge says nothing, whereas "SPカード"
  // is the one place a collector learns where "SP Card" came from.
  const worthSaying = raw && raw !== term.label && raw !== term.shortLabel;
  const provenance = worthSaying ? ` Published as "${raw}".` : "";
  return [{ term: label, value, hint: `${term.definition}${provenance}${note ? ` ${note}` : ""}` }];
}
