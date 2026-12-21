import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { CollectionHistoryChart } from "./CollectionHistoryChart";

function countMoves(pathD: string | null): number {
  return (pathD ?? "").match(/M/g)?.length ?? 0;
}

function countLines(pathD: string | null): number {
  return (pathD ?? "").match(/L/g)?.length ?? 0;
}

describe("CollectionHistoryChart", () => {
  const previewLabel = "Preview of today's cards";

  it("joins consecutive calendar days in the same segment into one subpath", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: false },
          { date: "2026-12-11", value_jpy: 1200, segment_number: 1, step_publishable: true },
          { date: "2026-12-12", value_jpy: 1500, segment_number: 1, step_publishable: true },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const paths = container.querySelectorAll("svg path");
    expect(paths).toHaveLength(1);
    const d = paths[0].getAttribute("d");
    expect(countMoves(d)).toBe(1);
    expect(countLines(d)).toBe(2);
  });

  it("breaks recorded series on a missing calendar date", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: true },
          { date: "2026-12-11", value_jpy: 1100, segment_number: 1, step_publishable: true },
          // 2026-12-12 omitted
          { date: "2026-12-13", value_jpy: 1400, segment_number: 2, step_publishable: false },
          { date: "2026-12-14", value_jpy: 1500, segment_number: 2, step_publishable: true },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
  });

  it("breaks recorded series on a missing calendar date even without segment_number", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000 },
          { date: "2026-12-11", value_jpy: 1100 },
          { date: "2026-12-13", value_jpy: 1400 },
          { date: "2026-12-14", value_jpy: 1500 },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
  });

  it("breaks preview series on a missing calendar date", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[]}
        preview={[
          { date: "2026-12-10", value_jpy: 2000, step_publishable: null },
          { date: "2026-12-11", value_jpy: 2100, step_publishable: true },
          // 2026-12-12 omitted
          { date: "2026-12-13", value_jpy: 2300, step_publishable: false },
          { date: "2026-12-14", value_jpy: 2400, step_publishable: true },
        ]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
  });

  it("breaks on explicit null values", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: true },
          { date: "2026-12-11", value_jpy: 1100, segment_number: 1, step_publishable: true },
          { date: "2026-12-12", value_jpy: null, segment_number: 2, step_publishable: false },
          { date: "2026-12-13", value_jpy: 1300, segment_number: 3, step_publishable: false },
          { date: "2026-12-14", value_jpy: 1400, segment_number: 3, step_publishable: true },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
  });

  it("breaks on a recorded segment_number change on consecutive calendar dates", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: true },
          { date: "2026-12-11", value_jpy: 1100, segment_number: 1, step_publishable: true },
          { date: "2026-12-12", value_jpy: 1200, segment_number: 2, step_publishable: true },
          { date: "2026-12-13", value_jpy: 1300, segment_number: 2, step_publishable: true },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
  });

  it("breaks on step_publishable false on consecutive calendar dates in preview", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[]}
        preview={[
          { date: "2026-12-10", value_jpy: 1000, step_publishable: null },
          { date: "2026-12-11", value_jpy: 1100, step_publishable: true },
          { date: "2026-12-12", value_jpy: 1200, step_publishable: false },
          { date: "2026-12-13", value_jpy: 1300, step_publishable: true },
        ]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
  });

  it("sorts unsorted dates before checking calendar gaps", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-14", value_jpy: 1500 },
          { date: "2026-12-10", value_jpy: 1000 },
          { date: "2026-12-13", value_jpy: 1400 },
          { date: "2026-12-11", value_jpy: 1100 },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
  });

  it("shows empty message for a single priced point or all-null series", () => {
    const { rerender } = render(
      <CollectionHistoryChart
        recorded={[{ date: "2026-12-10", value_jpy: 1000, segment_number: 1 }]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    expect(screen.getByText("The history chart starts once your cards have two days of prices.")).toBeInTheDocument();

    rerender(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: null },
          { date: "2026-12-11", value_jpy: null },
        ]}
        preview={[{ date: "2026-12-10", value_jpy: null }]}
        previewLabel={previewLabel}
      />,
    );
    expect(screen.getByText("The history chart starts once your cards have two days of prices.")).toBeInTheDocument();
  });

  // Isolated priced points: a run of one point draws no line, so it is
  // rendered as a marker and never left invisible.

  it("(a) draws a marker for each of two disconnected priced points separated by a gap", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: false },
          // 2026-12-11 omitted
          { date: "2026-12-12", value_jpy: 1400, segment_number: 2, step_publishable: false },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    expect(container.querySelector("svg")).not.toBeNull();
    const markers = container.querySelectorAll("svg circle[data-isolated-point]");
    expect(markers).toHaveLength(2);
    expect(countLines(container.querySelector("svg path")?.getAttribute("d") ?? null)).toBe(0);
    const xs = [...markers].map((m) => Number(m.getAttribute("cx")));
    expect(xs[0]).toBeLessThan(xs[1]);
    expect(xs.every((v) => Number.isFinite(v))).toBe(true);
    expect([...markers].every((m) => Number.isFinite(Number(m.getAttribute("cy"))))).toBe(true);
  });

  it("(b) breaks the line at a segment boundary on consecutive dates and marks a single-point side", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: false },
          { date: "2026-12-11", value_jpy: 1100, segment_number: 1, step_publishable: true },
          { date: "2026-12-12", value_jpy: 1300, segment_number: 2, step_publishable: true },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(1);
    expect(countLines(d)).toBe(1);
    const markers = container.querySelectorAll('svg circle[data-isolated-point="recorded"]');
    expect(markers).toHaveLength(1);
    expect(Number(markers[0].getAttribute("cx"))).toBe(640);
  });

  it("(b) breaks the line at a segment boundary and marks both sides when each side is a single point", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: false },
          { date: "2026-12-11", value_jpy: 1300, segment_number: 2, step_publishable: true },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    expect(container.querySelector("svg")).not.toBeNull();
    expect(countLines(container.querySelector("svg path")?.getAttribute("d") ?? null)).toBe(0);
    expect(container.querySelectorAll('svg circle[data-isolated-point="recorded"]')).toHaveLength(2);
  });

  it("(b) keeps two multi-point segments apart without adding markers", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: false },
          { date: "2026-12-11", value_jpy: 1100, segment_number: 1, step_publishable: true },
          { date: "2026-12-12", value_jpy: 1200, segment_number: 2, step_publishable: true },
          { date: "2026-12-13", value_jpy: 1300, segment_number: 2, step_publishable: true },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(2);
    expect(countLines(d)).toBe(2);
    expect(container.querySelectorAll("svg circle[data-isolated-point]")).toHaveLength(0);
  });

  it("(c) draws one marker per series when recorded and preview each have one point on the same date", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[{ date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: false }]}
        preview={[{ date: "2026-12-10", value_jpy: 2000, step_publishable: null }]}
        previewLabel={previewLabel}
      />,
    );
    expect(container.querySelector("svg")).not.toBeNull();
    expect(
      screen.queryByText("The history chart starts once your cards have two days of prices."),
    ).not.toBeInTheDocument();
    const recordedMarkers = container.querySelectorAll('svg circle[data-isolated-point="recorded"]');
    const previewMarkers = container.querySelectorAll('svg circle[data-isolated-point="preview"]');
    expect(recordedMarkers).toHaveLength(1);
    expect(previewMarkers).toHaveLength(1);
    for (const m of [...recordedMarkers, ...previewMarkers]) {
      expect(Number(m.getAttribute("cx"))).toBe(320);
      expect(Number.isFinite(Number(m.getAttribute("cy")))).toBe(true);
    }
    expect(Number(recordedMarkers[0].getAttribute("cy"))).not.toBe(Number(previewMarkers[0].getAttribute("cy")));
  });

  it("(d) draws a singleton marker beside a valid multi-point line", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000, segment_number: 1, step_publishable: false },
          { date: "2026-12-11", value_jpy: 1100, segment_number: 1, step_publishable: true },
          { date: "2026-12-12", value_jpy: 1200, segment_number: 1, step_publishable: true },
          // 2026-12-13 omitted
          { date: "2026-12-14", value_jpy: 1500, segment_number: 2, step_publishable: false },
        ]}
        preview={[]}
        previewLabel={previewLabel}
      />,
    );
    const d = container.querySelector("svg path")?.getAttribute("d") ?? null;
    expect(countMoves(d)).toBe(1);
    expect(countLines(d)).toBe(2);
    const markers = container.querySelectorAll('svg circle[data-isolated-point="recorded"]');
    expect(markers).toHaveLength(1);
    expect(Number(markers[0].getAttribute("cx"))).toBe(640);
  });

  it("(d) draws a singleton preview marker beside a valid recorded line", () => {
    const { container } = render(
      <CollectionHistoryChart
        recorded={[
          { date: "2026-12-10", value_jpy: 1000 },
          { date: "2026-12-11", value_jpy: 1100 },
          { date: "2026-12-12", value_jpy: 1200 },
        ]}
        preview={[{ date: "2026-12-11", value_jpy: 2000, step_publishable: null }]}
        previewLabel={previewLabel}
      />,
    );
    const paths = [...container.querySelectorAll("svg path")].map((p) => p.getAttribute("d"));
    expect(paths.some((d) => countLines(d) === 2)).toBe(true);
    expect(container.querySelectorAll('svg circle[data-isolated-point="preview"]')).toHaveLength(1);
    expect(container.querySelectorAll('svg circle[data-isolated-point="recorded"]')).toHaveLength(0);
  });
});
