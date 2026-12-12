// Market Value is published once a day by the pipeline (cron 20:00 UTC, 04:00 MYT).
// Public Market reads are cached until just after that (04:05 MYT = 20:05 UTC) so a
// cache entry filled during the day does not outlive the next publish. The cap keeps
// an entry filled shortly after 04:05, or while a late publish is still running, from
// holding the previous day for 24 hours.
const PUBLISH_CHECK_UTC_SECONDS = 20 * 3600 + 5 * 60;
const DAY_SECONDS = 24 * 3600;
export const MARKET_REVALIDATE_CAP_SECONDS = 3600;

export function marketRevalidateSeconds(now: Date = new Date()): number {
  const utcSeconds = now.getUTCHours() * 3600 + now.getUTCMinutes() * 60 + now.getUTCSeconds();
  const untilCheck = (PUBLISH_CHECK_UTC_SECONDS - utcSeconds + DAY_SECONDS) % DAY_SECONDS || DAY_SECONDS;
  return Math.max(1, Math.min(untilCheck, MARKET_REVALIDATE_CAP_SECONDS));
}
