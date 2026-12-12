-- Newest market_index_snapshots day: prints whose stored source price range is over 1.5x and over 2x,
-- by number of sources. For source_count = 2 the range is exactly the pair. For 3 or more sources the
-- range is min to max, so those columns are an upper bound and are never summed with the pair columns.
-- Archive, not live: the first snapshot of each UTC day. Read-only, one table, grouped counts only.
-- m1_disputed_prints
SELECT source_count,
       count(*) AS prints,
       count(*) FILTER (WHERE source_count = 2 AND source_price_range_high_jpy > 1.5 * source_price_range_low_jpy) AS pair_over_1_5x,
       count(*) FILTER (WHERE source_count = 2 AND source_price_range_high_jpy > 2 * source_price_range_low_jpy) AS pair_over_2x,
       count(*) FILTER (WHERE source_count >= 3 AND source_price_range_high_jpy > 1.5 * source_price_range_low_jpy) AS range_over_1_5x_3plus_upper_bound,
       count(*) FILTER (WHERE source_count >= 3 AND source_price_range_high_jpy > 2 * source_price_range_low_jpy) AS range_over_2x_3plus_upper_bound
FROM market_index_snapshots
WHERE snapshot_date = (SELECT max(snapshot_date) FROM market_index_snapshots)
GROUP BY source_count
ORDER BY source_count;
