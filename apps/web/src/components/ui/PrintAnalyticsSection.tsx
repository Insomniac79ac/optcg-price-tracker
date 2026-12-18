"use client";

import { useState } from "react";
import styles from "./PrintDetail.module.css";

import { PrintSeriesChartPanel } from "@/components/ui/PrintPriceHistory";
import { WindowTokenControl } from "@/components/ui/WindowTokenControl";
import { formatDate, formatJpy } from "@/lib/format";
import { resolveExportFonts } from "@/lib/chartExport";
import {
  buildPrintChartExport,
  downloadPrintChartExport,
  type PrintExportIdentity,
} from "@/lib/printChartExport";
import {
  changeUnavailableCopy,
  coverageQualifier,
  formatSignedJpy,
  formatSignedPct,
  windowLabel,
  windowShortfall,
  type PrintAnalytics,
  type PrintAnalyticsChange,
  type PrintAnalyticsHeadline,
} from "@/lib/printAnalytics";

/** One exact print's historical analytics band: the archived Market Index
 * headline, the multi-series chart, and the timeframe control.
 *
 * EVERY FIGURE HERE IS ARCHIVED, AND EVERY FIGURE HERE IS THE SERVER'S. The
 * headline is read field-by-field off `analytics.headline`; nothing in this
 * file derives a current value, a starting value, a high, a low, a change or a
 * day count from the chart's points. That is not a style preference: the
 * points on the plot are a *window* of archived days, and a maximum taken
 * across them in a browser would disagree with the server the moment a day
 * carried a null value, spanned a methodology break, or fell outside the
 * window the server actually measured.
 *
 * IT IS ARCHIVED, NOT LIVE, AND THE PAGE SAYS SO. `current_value_jpy` is the
 * newest value Atlas WROTE DOWN, stamped with `current_as_of`, and it is the
 * number the chart, the starting value, the high, the low, the change and the
 * observed-day count all reconcile against. The live index - resolved at
 * request time on `GET /prints/{id}` - is a different number that can
 * legitimately differ, and it renders in the live-market section below under
 * its own label. Neither is allowed to stand on this page unqualified.
 *
 * `As of <date>` IS PROVENANCE, NOT FRESHNESS. It says which archived day
 * this figure is, in the same way a chart point has a date. It is deliberately
 * not "updated N hours ago", not a staleness badge and not a warning: the
 * archive is written once a day by design, so its age is the design rather
 * than a fault to flag.
 */
export function PrintAnalyticsSection({
  analytics,
  identity,
  pressed,
  loading,
  onWindowChange,
}: {
  /** The most recent successful response, or null before the first lands.
   * Kept on screen while the next window is in flight - see `loading`. */
  analytics: PrintAnalytics | null;
  /** The card's own identity, for the export's title block. It comes from
   * `GET /prints/{id}` rather than from the analytics response, because that
   * endpoint deliberately carries no identity fields - print identity has one
   * home and this is not it. */
  identity: PrintExportIdentity;
  /** The token the control shows as pressed: the server's own echo. */
  pressed: string;
  loading: boolean;
  onWindowChange: (window: string) => void;
}) {
  return (
    <section className={styles.history} data-testid="print-analytics">
      <h2>Price history</h2>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <WindowTokenControl
          window={pressed}
          windows={analytics?.windows ?? []}
          onChange={onWindowChange}
          shortfallFor={windowShortfall}
          label="Analytics window"
          testId="print-analytics-window"
        />
        {/* The one thing the control cannot say about itself: that a greyed
            token is a statement about THIS PRINT's recorded history, not about
            Atlas being broken or the button being unimplemented. */}
        {analytics?.windows.some((row) => !row.available) && (
          <p className="text-[10px] leading-snug text-text-faint">
            Dimmed spans reach further back than this card&rsquo;s recorded history.
          </p>
        )}
      </div>

      <PrintSeriesChartPanel
        series={analytics}
        loading={loading}
        chartHeightClass="h-[240px] sm:h-[260px] lg:h-[260px]"
      />

      <PrintChartExportAction analytics={analytics} identity={identity} updating={loading} />
    </section>
  );
}

/** Separate presentation lets the mobile DOM follow its visual order without
 * duplicating the headline or adding any data requests. */
export function PrintMarketIndexHeadline({ analytics }: { analytics: PrintAnalytics | null }) {
  const headline = analytics?.headline ?? null;
  return (
    <section className={styles.index} data-testid="print-analytics-headline">
      <h2>Recorded Market Value</h2>
      <p className={styles.archiveLabel}>Historical reference · recorded daily</p>
      {headline ? (
        <AnalyticsHeadline headline={headline} />
      ) : (
        <div className="mt-2 h-[92px]" aria-hidden="true" />
      )}
    </section>
  );
}

/** "Download chart" - the visible half of the PNG export.
 *
 * DELIBERATELY QUIET, AND DELIBERATELY BELOW THE CHART. The timeframe control
 * is how a reader changes what they are looking at and the chart is what they
 * came for; a save action is neither, so it takes the footnote tier's type
 * scale and sits after both rather than competing with them.
 *
 * WHAT IT EXPORTS IS WHAT IS ON SCREEN, AND IT COSTS NOTHING TO PRESS. The
 * plan is built from the `analytics` object this component is already
 * rendering, so the file is a picture of the window the reader is looking at
 * and the click issues NO request - there is no network state to report and so
 * no spinner beyond the momentary "Saving…" the encode itself takes.
 *
 * UNAVAILABLE ONLY WHEN THERE IS NOTHING DRAWABLE - `buildPrintChartExport`
 * returning null, which happens exactly when no selected series has a
 * plottable point in this window. It is `aria-disabled` rather than natively
 * `disabled`, for the reason the window control already learned: a natively
 * disabled button leaves the tab order entirely and its `title` never fires on
 * touch, so the one reader most likely to wonder why nothing happens is the
 * one who cannot find out.
 *
 * UNAVAILABLE, TOO, WHILE THE NEXT WINDOW IS IN FLIGHT. A window change keeps
 * the previous window's chart on screen, dimmed, until the answer for the new
 * one lands. That dimmed chart is no longer what the reader asked for, so a
 * press in that gap would save a file of the window they just left - with
 * nothing on the button to say so. The button waits for the answer instead.
 *
 * The accessible name names the CARD and the WINDOW, because "Download chart"
 * alone says neither which card nor which of seven timeframes it saved.
 */
function PrintChartExportAction({
  analytics,
  identity,
  updating,
}: {
  analytics: PrintAnalytics | null;
  identity: PrintExportIdentity;
  /** True while the response for the reader's chosen window is outstanding. */
  updating: boolean;
}) {
  const [state, setState] = useState<"idle" | "working" | "failed">("idle");
  const plan = buildPrintChartExport(analytics, identity);
  const empty = plan === null;
  const unavailable = empty || updating;
  const label = analytics ? windowLabel(analytics.requested_window) : "";
  const reason = empty
    ? "There is no recorded price history to save for this card yet."
    : "The chart is updating to the timeframe you picked.";

  return (
    <div className="mt-2 flex items-center justify-end gap-3">
      {state === "failed" && (
        <span
          className="text-[12px] leading-relaxed text-text-muted"
          data-testid="print-export-error"
          role="status"
        >
          The chart could not be saved. Please try again.
        </span>
      )}
      <button
        type="button"
        data-testid="print-export"
        aria-label={
          empty
            ? "Download chart — there is no recorded price history to save for this card yet"
            : updating
              ? "Download chart — the chart is updating to the timeframe you picked"
              : `Download the ${identity.displayName} (${identity.cardCode}) price chart for ${label} as a PNG image`
        }
        title={unavailable ? reason : undefined}
        aria-disabled={unavailable || undefined}
        aria-busy={state === "working" || undefined}
        disabled={state === "working"}
        onClick={() => {
          // The guard the omitted `disabled` attribute would have provided.
          if (unavailable || plan === null) return;
          setState("working");
          // The fonts the page actually loaded, read off a live element -
          // next/font names are hashed, so the canvas cannot guess them.
          const fonts = resolveExportFonts(
            typeof document === "undefined" ? null : document.documentElement,
          );
          void downloadPrintChartExport(plan, { fonts }).then((ok) => {
            setState(ok ? "idle" : "failed");
          });
        }}
        className={`rounded-[4px] border border-border-muted px-2 py-1 text-xs font-medium text-text-muted transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-teal/60 disabled:cursor-not-allowed ${
          unavailable ? "cursor-not-allowed opacity-[0.65]" : "hover:text-text-secondary"
        }`}
      >
        {state === "working" ? "Saving…" : "Download chart"}
      </button>
    </div>
  );
}

/** The archived headline: the value, the day it is, its movement, and the four
 * figures that describe the window around it.
 *
 * WHY THE FOUR ARE A ROW AND NOT FOUR CARDS. Four bordered stat tiles is the
 * generic analytics-product gesture the visual rubric names outright, and it
 * would also lie about weight: these are context for the gold figure and the
 * chart, not four peers of it. A single quiet row keeps the band's centre on
 * the value and the plot.
 *
 * Each figure carries its own date where the server publishes one. That is not
 * decoration - "high ¥27,400" and "high ¥27,400 on Aug 21" are different
 * claims, and the second is the one that lets a reader find the point on the
 * chart directly below.
 */
function AnalyticsHeadline({ headline }: { headline: PrintAnalyticsHeadline }) {
  // The newest archived value is a middle value no source reported, so the
  // server withholds it (and every figure measured from it). Say so instead of
  // "Index unavailable", which would claim there is no data.
  if (headline.sources_disagree === true) {
    return (
      <div className="mt-2" data-testid="print-analytics-withheld">
        <p className="text-base font-medium text-text-primary">Sources disagree</p>
        <p className="mt-1.5 text-[11px] leading-snug text-text-secondary">
          No single Market Value is recorded while the source prices are far apart.
          See the source prices below.
        </p>
      </div>
    );
  }

  // A print with no archived index has no headline to render. Never ¥0, and
  // never a dash standing where a price belongs - see the same rule in
  // MarketIndexValue and app.services.market_index.
  if (headline.current_value_jpy === null) {
    return (
      <div className="mt-2">
        <p className="text-base font-medium price-muted">Index unavailable</p>
        <p className="mt-1.5 text-[11px] leading-snug text-text-secondary">
          No daily Market Value has been recorded for this version yet.
        </p>
      </div>
    );
  }

  const coverage = coverageQualifier(headline.coverage_status);

  return (
    <div className="mt-2">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span
          className={`${styles.indexValue} tabular`}
          data-testid="print-analytics-current"
        >
          {formatJpy(headline.current_value_jpy)}
        </span>
        {headline.current_as_of && (
          <span className="text-[11px] text-text-faint">
            As of {formatDate(headline.current_as_of)}
          </span>
        )}
      </div>

      <ChangeLine headline={headline} />

      {coverage && (
        <p className="mt-1.5 text-[11px] leading-snug text-text-secondary">{coverage}</p>
      )}

      <dl
        className="mt-3 flex flex-wrap gap-x-6 gap-y-2"
        data-testid="print-analytics-stats"
      >
        <Stat
          label="Starting"
          value={headline.starting_value_jpy}
          asOf={headline.starting_as_of}
        />
        <Stat label="High" value={headline.high_value_jpy} asOf={headline.high_as_of} />
        <Stat label="Low" value={headline.low_value_jpy} asOf={headline.low_as_of} />
        <ObservedDays days={headline.observed_days} />
      </dl>
    </div>
  );
}

/** One archived figure and the day it belongs to. */
function Stat({
  label,
  value,
  asOf,
}: {
  label: string;
  value: number | null;
  asOf: string | null;
}) {
  return (
    <div>
      <dt className="text-[11px] leading-snug text-text-muted">
        {label}
      </dt>
      <dd className="mono tabular mt-1 text-sm font-medium text-text-primary">
        {value === null ? <span className="price-muted">—</span> : formatJpy(value)}
        {value !== null && asOf && (
          <span className="ml-1.5 text-[10px] font-normal text-text-faint">
            {formatDate(asOf)}
          </span>
        )}
      </dd>
    </div>
  );
}

/** How many days the window actually holds a usable archived index for.
 *
 * DISTINCT ARCHIVED DAYS - NOT SALES, TRADES, VOLUME, LISTINGS OR A SAMPLE
 * SIZE. No such figure exists anywhere in Atlas, and the wording here stays
 * "observed" precisely so it cannot be read as one: it counts days Atlas
 * recorded a number, and says nothing whatever about how often the card
 * changed hands.
 */
function ObservedDays({ days }: { days: number }) {
  return (
    <div>
      <dt className="text-[11px] leading-snug text-text-muted">
        Observed
      </dt>
      <dd className="mono tabular mt-1 text-sm font-medium text-text-primary">
        {days}
        <span className="ml-1.5 text-[10px] font-normal text-text-faint">
          {days === 1 ? "day" : "days"}
        </span>
      </dd>
    </div>
  );
}

/** The window's movement, or the server's reason there isn't one.
 *
 * NEVER COMPUTED HERE, AND NEVER IN RED OR GREEN. The server publishes a
 * change only where the two ends of the window are genuinely comparable - it
 * refuses across an index-version bump, a source-semantics bump, or a change
 * in which sources built the number - so a first-vs-last subtraction in the
 * browser would confidently report a methodology change as a price movement.
 * When it refuses, the refusal is the content: the reason is why a chart with
 * a visible slope can honestly report no movement.
 *
 * The direction is carried by the sign, in the collector palette. A red/green
 * delta is the trading-terminal vocabulary this product reserves for the
 * admin surface (docs/brand.md "Colour rules"), and a card that lost value is
 * not an alarm.
 */
function ChangeLine({ headline }: { headline: PrintAnalyticsHeadline }) {
  if (headline.change) return <PublishedChange change={headline.change} />;

  const reason = changeUnavailableCopy(headline.change_unavailable_reason);
  return (
    <p
      className="mt-2 text-[11px] leading-snug text-text-muted"
      data-testid="print-analytics-change-unavailable"
    >
      {/* An unrecognised reason gets the neutral sentence rather than a
          guessed one: the server may name a refusal this build has never
          heard of, and inventing prose for it would assert a meaning we do
          not have. */}
      {reason ?? "No comparable change to report for this window."}
    </p>
  );
}

function PublishedChange({ change }: { change: PrintAnalyticsChange }) {
  const absolute = formatSignedJpy(change.absolute_jpy);
  const pct = formatSignedPct(change.pct);

  return (
    <p
      className="mono tabular mt-2 text-[13px] leading-snug text-text-primary"
      data-testid="print-analytics-change"
    >
      <span>{absolute}</span>
      <span className="ml-2 text-text-secondary">({pct})</span>
      <span className="mono ml-2 text-[10px] font-normal text-text-faint">
        {formatDate(change.from_date)} → {formatDate(change.to_date)}
      </span>
      {/* The window still crosses a methodology boundary; the ENDS were
          comparable, which is a narrower claim than "nothing changed in
          between". Saying so is what keeps this figure from being read as a
          clean like-for-like across the whole span. */}
      {change.spans_break && (
        <span className="ml-2 block text-[10px] font-normal text-text-muted sm:ml-0 sm:mt-1">
          Atlas changed how this was measured inside the window; the two ends are still
          comparable.
        </span>
      )}
    </p>
  );
}
