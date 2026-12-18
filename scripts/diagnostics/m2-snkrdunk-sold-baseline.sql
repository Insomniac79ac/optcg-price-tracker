-- PROPOSAL (M2 plan, 13 Dec 2026). Read-only grouped counts for the SNKRDUNK sold-price baseline.

-- snkrdunk_mappings
SELECT m.is_active, m.review_status, m.manual_verified, count(*) AS mappings
FROM source_card_mappings m
JOIN sources s ON s.id = m.source_id
WHERE s.name = 'snkrdunk'
GROUP BY m.is_active, m.review_status, m.manual_verified
ORDER BY 1, 2, 3;

-- snkrdunk_observations_24h
SELECT po.price_type, po.condition_label, count(*) AS observations,
       count(DISTINCT po.card_print_id) AS prints
FROM price_observations po
JOIN sources s ON s.id = po.source_id
WHERE s.name = 'snkrdunk'
  AND po.observed_at > now() - interval '24 hours'
GROUP BY po.price_type, po.condition_label
ORDER BY 1, 2;

-- snkrdunk_sold_rows_all_time
SELECT count(*) AS sold_rows,
       min(po.observed_at) AS first_sold_observed_at,
       max(po.observed_at) AS last_sold_observed_at
FROM price_observations po
JOIN sources s ON s.id = po.source_id
WHERE s.name = 'snkrdunk'
  AND po.price_type = 'sold';

-- snkrdunk_sales_history_snapshots_24h
SELECT count(*) AS sales_history_snapshots,
       count(DISTINCT rs.source_url) AS distinct_urls
FROM raw_snapshots rs
JOIN sources s ON s.id = rs.source_id
WHERE s.name = 'snkrdunk'
  AND rs.source_url LIKE '%/sales-histories%'
  AND rs.fetched_at > now() - interval '24 hours';

-- snkrdunk_fallback_status_latest_day
SELECT sv ->> 'reference_type' AS reference_type,
       sv ->> 'fallback_used' AS fallback_used,
       count(*) AS snapshot_rows
FROM market_index_snapshots mis
CROSS JOIN LATERAL jsonb_array_elements(mis.provenance::jsonb -> 'source_values') AS sv
WHERE mis.snapshot_date = (SELECT max(snapshot_date) FROM market_index_snapshots)
  AND sv ->> 'source' = 'snkrdunk'
GROUP BY 1, 2
ORDER BY 1, 2;
