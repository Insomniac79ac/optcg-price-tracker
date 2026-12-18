import { describe, expect, it } from "vitest";

import { MARKET_REVALIDATE_CAP_SECONDS, marketRevalidateSeconds } from "./marketRevalidate";

// 04:05 MYT is 20:05 UTC the day before.
const utc = (h: number, m: number, s = 0) => new Date(Date.UTC(2026, 11, 10, h, m, s));

describe("marketRevalidateSeconds", () => {
  it("ends exactly at 04:05 MYT when that is within the cap", () => {
    expect(marketRevalidateSeconds(utc(20, 0))).toBe(300); // 04:00 MYT
    expect(marketRevalidateSeconds(utc(19, 30))).toBe(35 * 60); // 03:30 MYT
    expect(marketRevalidateSeconds(utc(20, 4, 58))).toBe(2);
  });
  it("never reaches zero and wraps to the next day at the boundary", () => {
    expect(marketRevalidateSeconds(utc(20, 5, 0))).toBe(MARKET_REVALIDATE_CAP_SECONDS);
    expect(marketRevalidateSeconds(utc(20, 5, 1))).toBe(MARKET_REVALIDATE_CAP_SECONDS);
  });
  it("is capped so a fill just after the publish cannot hold a day", () => {
    for (const now of [utc(0, 0), utc(6, 30), utc(12, 0), utc(18, 0)]) {
      expect(marketRevalidateSeconds(now)).toBe(MARKET_REVALIDATE_CAP_SECONDS);
    }
  });
  it("stays between 1 second and the cap at every minute of the day", () => {
    for (let minute = 0; minute < 24 * 60; minute += 1) {
      const seconds = marketRevalidateSeconds(utc(Math.floor(minute / 60), minute % 60, 30));
      expect(seconds).toBeGreaterThanOrEqual(1);
      expect(seconds).toBeLessThanOrEqual(MARKET_REVALIDATE_CAP_SECONDS);
    }
  });
});
