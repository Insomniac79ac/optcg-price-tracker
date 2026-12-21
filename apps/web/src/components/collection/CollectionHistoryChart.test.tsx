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
});
