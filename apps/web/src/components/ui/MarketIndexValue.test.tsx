/** MarketIndexValue withholds its figure when the API says the sources
 * disagree, and renders exactly as before otherwise. */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MarketIndexValue, type MarketIndexDisplay } from "./MarketIndexValue";

function index(overrides: Partial<MarketIndexDisplay> = {}): MarketIndexDisplay {
  return {
    index_value_jpy: 16400,
    coverage_status: "full",
    source_count: 2,
    freshest_observation_at: null,
    ...overrides,
  };
}

describe("MarketIndexValue sources_disagree", () => {
  it("shows no figure when sources disagree", () => {
    const { container } = render(<MarketIndexValue index={index({ sources_disagree: true })} />);
    expect(screen.getByTestId("market-index-withheld")).toHaveTextContent("Sources disagree");
    expect(container.textContent).not.toMatch(/16,400|￥\d/);
  });

  it.each([false, undefined])("shows the figure when the flag is %s", (flag) => {
    const { container } = render(<MarketIndexValue index={index({ sources_disagree: flag })} />);
    expect(screen.queryByTestId("market-index-withheld")).toBeNull();
    expect(container.textContent).toMatch(/16,400/);
  });

  it("still says Index unavailable for a missing index", () => {
    render(<MarketIndexValue index={index({ index_value_jpy: null, coverage_status: "none", source_count: 0 })} />);
    expect(screen.getByText("Index unavailable")).toBeInTheDocument();
  });
});
