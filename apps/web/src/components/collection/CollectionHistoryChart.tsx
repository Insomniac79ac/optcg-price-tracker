import { shortDate, yen, type HistoryPoint } from "@/lib/collection";

import styles from "./Collection.module.css";

const WIDTH = 640;
const HEIGHT = 200;
const PAD_Y = 14;

type Series = { points: HistoryPoint[]; className: string; markerClassName: string };
type PricedPoint = HistoryPoint & { value_jpy: number };

/** Day number since the epoch for an ISO date, so both series share one
 * calendar axis. */
function dayNumber(iso: string): number {
  return Math.round(Date.parse(`${iso.slice(0, 10)}T00:00:00Z`) / 86_400_000);
}

/** Split one series into continuous runs of priced points. A run ends on a
 * null value, a missing calendar date, a recorded segment break, or a
 * non-publishable step, so no line is drawn across a gap. */
function runsFor(points: HistoryPoint[]): PricedPoint[][] {
  const ordered = [...points].sort((a, b) => dayNumber(a.date) - dayNumber(b.date));
  const runs: PricedPoint[][] = [];
  let current: PricedPoint[] = [];
  let prevDay: number | null = null;
  let prevSegment: number | undefined = undefined;
  const close = () => {
    if (current.length > 0) runs.push(current);
    current = [];
  };
  for (const point of ordered) {
    if (point.value_jpy === null) {
      close();
      prevDay = null;
      prevSegment = undefined;
      continue;
    }
    const day = dayNumber(point.date);
    const missingDay = prevDay !== null && day - prevDay !== 1;
    const segmentBreak =
      point.segment_number !== undefined &&
      prevSegment !== undefined &&
      point.segment_number !== prevSegment;
    const unpublishableStep = point.step_publishable === false;
    if (current.length > 0 && (missingDay || segmentBreak || unpublishableStep)) {
      close();
    }
    current.push(point as PricedPoint);
    prevDay = day;
    prevSegment = point.segment_number;
  }
  close();
  return runs;
}

/** SVG path for one series: one subpath per continuous run of two or more
 * points. A run of one point has no line and is drawn as a marker instead. */
function pathFor(points: HistoryPoint[], x: (iso: string) => number, y: (v: number) => number): string {
  return runsFor(points)
    .filter((run) => run.length >= 2)
    .map((run) =>
      run
        .map((point, i) => `${i === 0 ? "M" : "L"}${x(point.date).toFixed(1)} ${y(point.value_jpy).toFixed(1)}`)
        .join(" "),
    )
    .join(" ");
}

/** Priced points that belong to no line: runs of exactly one point. */
function isolatedFor(points: HistoryPoint[]): PricedPoint[] {
  return runsFor(points)
    .filter((run) => run.length === 1)
    .map((run) => run[0]);
}

/** The collection's recorded value history (solid) and, when there is one,
 * the day-one preview of today's cards over the last 30 days (dashed and
 * labelled, never mistaken for the recorded line: PLAN §C4, owner Q5).
 * Draws only the API's points; nothing is interpolated. A priced point that
 * is not joined to a neighbour is drawn as a marker, so it stays visible. */
export function CollectionHistoryChart({
  recorded,
  preview,
  previewLabel,
}: {
  recorded: HistoryPoint[];
  preview: HistoryPoint[];
  previewLabel: string;
}) {
  const series: Series[] = [
    { points: preview, className: styles.previewLine, markerClassName: styles.previewPoint },
    { points: recorded, className: styles.recordedLine, markerClassName: styles.recordedPoint },
  ].filter((s) => s.points.some((p) => p.value_jpy !== null));
  const all = series.flatMap((s) => s.points);
  const priced = all.filter((p): p is PricedPoint => p.value_jpy !== null);
  if (priced.length < 2) {
    return <p className={styles.chartEmpty}>The history chart starts once your cards have two days of prices.</p>;
  }

  const days = all.map((p) => dayNumber(p.date));
  const first = Math.min(...days);
  const last = Math.max(...days);
  const low = Math.min(...priced.map((p) => p.value_jpy));
  const high = Math.max(...priced.map((p) => p.value_jpy));
  const span = high - low || Math.max(1, high * 0.05);
  const x = (iso: string) => (last === first ? WIDTH / 2 : ((dayNumber(iso) - first) / (last - first)) * WIDTH);
  const y = (v: number) => PAD_Y + (1 - (v - low) / span) * (HEIGHT - PAD_Y * 2);
  const firstIso = all.find((p) => dayNumber(p.date) === first)?.date ?? null;
  const lastIso = all.find((p) => dayNumber(p.date) === last)?.date ?? null;
  const hasRecorded = recorded.some((p) => p.value_jpy !== null);
  const hasPreview = preview.some((p) => p.value_jpy !== null);

  return (
    <figure className={styles.chart}>
      <div className={styles.chartFrame}>
        <span className={styles.axisHigh}>{yen(high)}</span>
        <svg
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={`Collection value from ${shortDate(firstIso)} to ${shortDate(lastIso)}, between ${yen(low)} and ${yen(high)}.`}
          className={styles.chartSvg}
        >
          {[0.25, 0.5, 0.75].map((f) => (
            <line key={f} x1="0" x2={WIDTH} y1={HEIGHT * f} y2={HEIGHT * f} className={styles.gridLine} />
          ))}
          {series.map((s) => (
            <path key={s.className} d={pathFor(s.points, x, y)} className={s.className} />
          ))}
          {series.flatMap((s) =>
            isolatedFor(s.points).map((point, i) => (
              <circle
                key={`${s.markerClassName}-${point.date}-${i}`}
                cx={x(point.date).toFixed(1)}
                cy={y(point.value_jpy).toFixed(1)}
                r="4"
                className={s.markerClassName}
                data-isolated-point={s.markerClassName === styles.recordedPoint ? "recorded" : "preview"}
              />
            )),
          )}
        </svg>
        <span className={styles.axisLow}>{yen(low)}</span>
      </div>
      <div className={styles.axisDates} aria-hidden="true">
        <span>{shortDate(firstIso)}</span>
        <span>{shortDate(lastIso)}</span>
      </div>
      <figcaption className={styles.legend}>
        {hasRecorded && (
          <span className={styles.legendItem}>
            <span className={styles.legendRecorded} aria-hidden="true" />
            Your collection, as recorded each day
          </span>
        )}
        {hasPreview && (
          <span className={styles.legendItem}>
            <span className={styles.legendPreview} aria-hidden="true" />
            {previewLabel}
          </span>
        )}
      </figcaption>
    </figure>
  );
}
