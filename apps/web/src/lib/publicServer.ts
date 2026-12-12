import "server-only";
import { cache } from "react";
import type { PrintDetail, PrintCatalogueList } from "./prints";
import type { ReleaseCatalogueList } from "./releases";
import type { MarketValue, MarketValueMostValuable, MarketValueMoverOrder, MarketValueMovers, MarketValueReleases, MarketValueWindow } from "./marketValue";
import { marketRevalidateSeconds } from "./marketRevalidate";

// Public reads only: no cookie, session, token or private API is forwarded.
// Cache bounded public responses, never relabel retrieval time as source freshness.
export const publicRead = cache(async <T,>(path: string, revalidate = 300): Promise<T | null> => {
  try {
    const origin = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
    const response = await fetch(`${origin.replace(/\/$/, "")}${path}`, { next: { revalidate }, signal: AbortSignal.timeout(6000) });
    if (!response.ok) return null;
    return await response.json() as T;
  } catch { return null; }
});
export const readPrint = (printId: string) => /^\d+$/.test(printId) ? publicRead<PrintDetail>(`/prints/${printId}`) : Promise.resolve(null);
export const readReleases = () => publicRead<ReleaseCatalogueList>("/releases");
export const readCatalogue = (query: string) => publicRead<PrintCatalogueList>(`/prints?${query}`);
// Market data only changes when the daily pipeline publishes (about 04:00 MYT),
// so its public reads stay cached until 04:05 MYT instead of a flat 300 s.
const marketRead = <T,>(path: string) => publicRead<T>(path, marketRevalidateSeconds());
export const readMarket = (id: number | null, window: MarketValueWindow = "7d") => marketRead<MarketValue>(`/analytics/market-value?window=${window}${id ? `&release_product_id=${id}` : ""}`);
export const readMarketReleases = () => marketRead<MarketValueReleases>("/analytics/market-value/releases");
// Same query strings as fetchMarketValueMovers and fetchMarketValueMostValuable, so the
// server-rendered first view is exactly what the client would have loaded.
export const readMarketMovers = (id: number | null, order: MarketValueMoverOrder = "gainers") => marketRead<MarketValueMovers>(`/analytics/market-value/movers?order=${order}&limit=5${id ? `&release_product_id=${id}` : ""}`);
export const readMarketMostValuable = (id: number | null) => marketRead<MarketValueMostValuable>(`/analytics/market-value/most-valuable?limit=6${id ? `&release_product_id=${id}` : ""}`);
