import { beforeEach, describe, expect, it, vi } from "vitest";

const reads = vi.hoisted(() => ({ readMarket: vi.fn(), readMarketMovers: vi.fn(), readMarketMostValuable: vi.fn() }));
vi.mock("@/lib/publicServer", () => reads);
vi.mock("./MarketClient", () => ({ default: () => null }));

import MarketPage from "./page";

const element = async (query: Record<string, string>) => await MarketPage({ searchParams: Promise.resolve(query) }) as { props: Record<string, unknown> };

beforeEach(() => {
  reads.readMarket.mockReset().mockResolvedValue({ headline: true });
  reads.readMarketMovers.mockReset().mockResolvedValue({ movers: true });
  reads.readMarketMostValuable.mockReset().mockResolvedValue({ valuable: true });
});

describe("Market page server reads", () => {
  it("reads headline, movers and most valuable for Overall and passes all three down", async () => {
    const { props } = await element({});
    expect(reads.readMarket).toHaveBeenCalledWith(null, "7d");
    expect(reads.readMarketMovers).toHaveBeenCalledWith(null);
    expect(reads.readMarketMostValuable).toHaveBeenCalledWith(null);
    expect(props).toEqual({ initialData: { headline: true }, initialMovers: { movers: true }, initialMostValuable: { valuable: true } });
  });

  it("uses the release scope from the URL for all three reads", async () => {
    await element({ release_product_id: "186", window: "30d" });
    expect(reads.readMarket).toHaveBeenCalledWith(186, "30d");
    expect(reads.readMarketMovers).toHaveBeenCalledWith(186);
    expect(reads.readMarketMostValuable).toHaveBeenCalledWith(186);
  });

  it("makes no read for an invalid release", async () => {
    const { props } = await element({ release_product_id: "abc" });
    expect(reads.readMarket).not.toHaveBeenCalled();
    expect(reads.readMarketMovers).not.toHaveBeenCalled();
    expect(reads.readMarketMostValuable).not.toHaveBeenCalled();
    expect(props).toEqual({ initialData: null, initialMovers: null, initialMostValuable: null });
  });

  it("passes null for a failed ranking read so the client loads it", async () => {
    reads.readMarketMovers.mockResolvedValue(null);
    const { props } = await element({});
    expect(props.initialMovers).toBeNull();
    expect(props.initialData).toEqual({ headline: true });
  });
});
