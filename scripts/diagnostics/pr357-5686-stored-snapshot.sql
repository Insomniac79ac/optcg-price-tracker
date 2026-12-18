-- pr357_5686_stored_snapshot
SELECT
    s.id,
    s.card_print_id,
    s.snapshot_date,
    s.calculated_at,
    s.created_at,
    s.index_value_jpy,
    s.coverage_status,
    s.confidence,
    s.source_count,
    s.calculation_method,
    s.source_price_range_low_jpy,
    s.source_price_range_high_jpy,
    CASE
        WHEN s.source_price_range_low_jpy IS NULL OR s.source_price_range_high_jpy IS NULL THEN false
        ELSE s.source_price_range_high_jpy * 2 > s.source_price_range_low_jpy * 3
    END AS sources_disagree_from_stored_range
FROM market_index_snapshots s
WHERE s.card_print_id = 5686
  AND s.snapshot_date >= DATE '2026-12-14'
ORDER BY s.snapshot_date
LIMIT 3;
