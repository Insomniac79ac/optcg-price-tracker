-- b1_summary
with ys as (select id from sources where name = 'yuyutei'),
ss as (select id from sources where name = 'snkrdunk'),
orig80(print_id) as (values (6973), (6979), (6988), (6993), (6996), (7004), (7010), (7017), (7022), (7032), (7034), (7035), (7036), (7037), (7192), (7193), (7194), (7195), (7196), (7197), (7198), (7226), (7227), (7228), (7229), (7230), (7231), (7232), (7233), (7252), (7253), (7254), (7255), (7256), (7261), (7264), (7265), (7266), (7267), (7268), (7269), (7271), (7272), (7562), (7564), (7565), (7595), (7596), (7597), (7598), (7599), (7600), (7601), (7602), (7603), (7604), (7605), (7606), (7607), (7608), (7609), (7610), (7611), (7612), (7613), (7614), (7615), (7616), (7617), (7618), (7619), (7620), (7621), (7622), (7623), (7624), (7625), (7626), (7627), (7628)),
pr as (
  select p.id print_id, p.release_product_id, p.canonical_card_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant, p.official_rarity, p.treatment, p.language,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id,
    upper(replace(replace(replace(rp.official_code, '-', ''), '_', ''), ' ', '')) release_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  left join release_products rp on rp.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
ym as (
  select m.card_print_id print_id,
    bool_or(m.is_active and m.superseded_at is null and m.review_status = 'approved') eligible,
    string_agg(distinct case when m.superseded_at is not null then 'superseded' when not m.is_active then 'inactive'
      when m.review_status <> 'approved' then m.review_status end, ',') other_states
  from source_card_mappings m where m.source_id = (select id from ys) and m.card_print_id is not null group by 1),
yf as (
  select m.card_print_id print_id,
    bool_or(ps.availability = 'listed' and ps.last_valid_price_observed_at >= now() - interval '24 hours') fresh
  from source_card_mappings m
  left join freshness_work w on w.source_card_mapping_id = m.id and w.kind = 'refresh'
  left join freshness_price_states ps on ps.work_id = w.id and ps.price_category = 'raw'
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null and m.review_status = 'approved'
    and m.card_print_id is not null
  group by 1),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped, coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null group by 1),
cls as (
  select pr.*,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
st as (
  select cls.*,
    case
      when cls.klass <> 'b' then 'not_class_b:' || cls.klass
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end current_bucket
  from cls),
cur_b1 as (select * from st where klass = 'b' and exact_pending_recommending > 0),
scope as (
  select coalesce(o.print_id, c.print_id) print_id, o.print_id is not null in_original_80,
    c.print_id is not null in_current_b1,
    case when o.print_id is not null and c.print_id is not null then 'original_80_still_present'
      when o.print_id is not null then 'original_80_departed'
      else 'newly_added_exact_pending' end reconcile_class
  from orig80 o full join cur_b1 c on c.print_id = o.print_id),
lk as (
  select y.id cand_id,
    case when y.name_jp ~ '(ラメフォイル|海賊旗フォイル)' then 'foil'
      when trim(y.detected_rarity) ~ '^P-(C|UC|R|SR|SEC|L)$' then 'parallel'
      when trim(y.detected_rarity) in ('C', 'UC', 'R', 'SR', 'SEC', 'L') then
        case when y.name_jp like '%パラレル%' then 'parallel' else 'plain' end
      else 'unknown' end listing_kind,
    coalesce(y.name_jp ~ '(ラメフォイル|海賊旗フォイル)', false) title_foil_marker,
    coalesce(y.name_jp like '%パラレル%', false) title_parallel_marker,
    coalesce(y.name_jp ~ '(コミパラ|スーパーパラレル|漫画|手配書)', false) title_special_art_marker,
    (select count(*) from regexp_matches(coalesce(y.name_jp, ''), '\(', 'g')) title_label_count,
    y.image_url is not null image_present
  from yuyutei_candidates y),
pk as (
  select p.id print_id,
    case when p.treatment ~* '(foil|フォイル)' then 'foil'
      when p.official_rarity in ('SPカード', 'SP P', 'TR') then 'special'
      when p.official_asset_variant ~ '^(base|r[1-9][0-9]*)$' then 'plain'
      when p.official_asset_variant ~ '^p[1-9][0-9]*$' then 'parallel' else 'unknown' end print_kind
  from card_prints p),
lm as (
  select m.canonical_source_listing_identity listing, count(*) listing_mapping_rows,
    string_agg(m.id || ':' || coalesce(m.card_print_id::text, 'null') || ':' || m.review_status || ':'
      || case when m.is_active then 'active' else 'inactive' end, ' ' order by m.id) listing_mappings
  from source_card_mappings m
  where m.source_id = (select id from ys) and m.superseded_at is null and m.canonical_source_listing_identity is not null
  group by 1),
prop as (
  select scope.print_id, g.id group_id, g.source_candidate_id cand_id, a.id alternative_id, a.recommended,
    a.review_disposition, g.release_product_id group_release_product_id, g.resolver_version,
    g.resolution_reasons_json::jsonb reasons, g.evidence_summary_json::jsonb evidence,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id) alternatives,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id
      and x.recommended and x.review_disposition = 'pending') pending_recommended_alternatives,
    (select count(*) from jsonb_array_elements_text(g.resolution_reasons_json::jsonb) rr
      where rr in ('unique_listing_kind_resolves_one_release_sibling', 'retained_positive_unique_physical_artwork_review',
        'exactly_one_eligible_print_in_resolved_release')) rules_named,
    y.set_slug, y.product_id, y.detected_rarity, y.detected_card_code, y.price_jpy, y.availability,
    y.match_status, y.matched_card_print_id,
    lower(y.set_slug) || ':' || y.product_id listing,
    lk.listing_kind, lk.title_foil_marker, lk.title_parallel_marker, lk.title_special_art_marker, lk.title_label_count,
    lk.image_present, pk.print_kind
  from scope
  join source_mapping_proposal_alternatives a on a.card_print_id = scope.print_id
  join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  left join yuyutei_candidates y on y.id = g.source_candidate_id
  left join lk on lk.cand_id = y.id
  left join pk on pk.print_id = scope.print_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null
    and g.resolution_status = 'exact' and g.review_status = 'pending' and a.recommended),
gated as (
  select prop.*,
    lm.listing_mapping_rows, lm.listing_mappings,
    prop.rules_named = 1 rule_ok,
    prop.alternatives = 1 and prop.pending_recommended_alternatives = 1 single_pending_recommended_ok,
    prop.cand_id is not null and prop.match_status in ('print_matched', 'family_matched')
      and prop.match_status is not distinct from prop.evidence ->> 'candidate_match_status'
      and prop.matched_card_print_id is not distinct from (prop.evidence ->> 'candidate_matched_card_print_id')::int
      candidate_state_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.canonical_source_listing_identity = prop.listing and m.superseded_at is null
      and (m.review_status = 'rejected' or (m.card_print_id is not null and m.card_print_id <> prop.print_id)))
      listing_mapping_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.card_print_id = prop.print_id and m.is_active and m.superseded_at is null
      and m.canonical_source_listing_identity is distinct from prop.listing) print_unmapped_ok,
    case when prop.reasons @> '["exactly_one_eligible_print_in_resolved_release"]'::jsonb and prop.rules_named = 1
      then prop.listing_kind <> 'unknown' and prop.listing_kind = prop.print_kind
      else true end kind_gate_ok
  from prop left join lm on lm.listing = prop.listing),
surv as (
  select gated.*,
    (gated.rule_ok and gated.single_pending_recommended_ok and gated.candidate_state_ok and gated.listing_mapping_ok
      and gated.print_unmapped_ok and gated.kind_gate_ok) preliminary_sql_gates_pass
  from gated),
claims as (
  select surv.*,
    count(*) over (partition by surv.print_id) recommending_groups,
    count(*) filter (where surv.preliminary_sql_gates_pass) over (partition by surv.print_id) preliminary_surviving_claims
  from surv),
obs_latest as (
  select o.id observation_id, o.card_print_id print_id, s.name source_name, o.price_type, o.price_jpy, o.promotion_state,
    o.stock_status, o.observed_at, o.source_card_mapping_id,
    row_number() over (partition by o.card_print_id, o.source_id, o.price_type
      order by o.observed_at desc, o.id desc) rn
  from price_observations o join sources s on s.id = o.source_id
  where o.card_print_id in (select print_id from scope)),
yv as (
  select scope.print_id, l.observation_id, l.price_jpy, l.promotion_state, l.stock_status, l.observed_at,
    case when l.observation_id is null then 'no_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.promotion_state = 'sale' then 'sale_price'
      else 'eligible' end yuyu_eligibility
  from scope left join obs_latest l on l.print_id = scope.print_id and l.rn = 1
    and l.source_name = 'yuyutei' and l.price_type = 'sell'),
snk_sold as (
  select o.card_print_id print_id, count(*) sold_count,
    percentile_cont(0.5) within group (order by o.price_jpy) sold_median
  from price_observations o
  where o.source_id = (select id from ss) and o.price_type = 'sold'
    and o.observed_at >= now() - interval '30 days' and o.card_print_id in (select print_id from scope)
  group by 1),
snkv as (
  select scope.print_id, coalesce(sd.sold_count, 0) sold_count, l.observation_id floor_observation_id, l.price_jpy floor_price_jpy,
    case when l.observation_id is null then 'no_floor_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end floor_observation_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'eligible_transaction_median'
      when l.observation_id is null then 'insufficient_sold_and_no_floor'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end snkr_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'snkrdunk_sold_median'
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then 'snkrdunk_floor_fallback'
      else 'none' end snkr_selected_input_type,
    case when coalesce(sd.sold_count, 0) >= 3 then round(sd.sold_median::numeric)::int
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then l.price_jpy end snkr_selected_value_jpy,
    (coalesce(sd.sold_count, 0) < 3 and l.observation_id is not null
      and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000) snkr_floor_used
  from scope left join snk_sold sd on sd.print_id = scope.print_id
  left join obs_latest l on l.print_id = scope.print_id and l.rn = 1 and l.source_name = 'snkrdunk' and l.price_type = 'floor'),
calc as (
  select scope.print_id, yv.yuyu_eligibility, snkv.snkr_eligibility,
    (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null) yuyu_contributes,
    (snkv.snkr_selected_input_type <> 'none') snkr_contributes,
    yv.price_jpy yuyu_value_jpy, snkv.snkr_selected_value_jpy snkr_value_jpy, snkv.snkr_selected_input_type, snkv.snkr_floor_used,
    snkv.floor_observation_eligibility, snkv.sold_count,
    case when (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null)
        and (snkv.snkr_eligibility like 'eligible%' and snkv.snkr_selected_value_jpy is not null)
      then greatest(yv.price_jpy, snkv.snkr_selected_value_jpy) * 2 > least(yv.price_jpy, snkv.snkr_selected_value_jpy) * 3
      else false end sources_disagree_calc
  from scope join yv on yv.print_id = scope.print_id join snkv on snkv.print_id = scope.print_id),
calc2 as (
  select calc.*,
    case when yuyu_contributes and snkr_contributes then round((yuyu_value_jpy + snkr_value_jpy) / 2.0)::int
      when yuyu_contributes then yuyu_value_jpy when snkr_contributes then snkr_value_jpy end computed_index_value_jpy
  from calc),
calc3 as (
  select calc2.*,
    case when sources_disagree_calc then null else computed_index_value_jpy end computed_shown_value_jpy
  from calc2),
snap as (
  select distinct on (m.card_print_id) m.card_print_id print_id, m.snapshot_date, m.index_value_jpy, m.source_count,
    m.source_price_range_low_jpy lo, m.source_price_range_high_jpy hi
  from market_index_snapshots m where m.card_print_id in (select print_id from scope)
  order by m.card_print_id, m.snapshot_date desc, m.id desc),
sview as (
  select scope.print_id, scope.in_original_80, scope.in_current_b1, scope.reconcile_class,
    st.current_bucket, st.klass, st.release_code, st.code, st.variant
  from scope left join st on st.print_id = scope.print_id)
select
  (select count(*) from orig80) original_80_ids,
  (select count(*) from orig80 o where not exists (select 1 from st where st.print_id = o.print_id)) original_80_not_active_verified_now,
  (select count(*) from scope) scope_prints,
  (select count(*) from scope where reconcile_class = 'original_80_still_present') original_80_still_present,
  (select count(*) from scope where reconcile_class = 'original_80_departed') original_80_departed,
  (select count(*) from scope where reconcile_class = 'newly_added_exact_pending') newly_added_exact_pending,
  (select count(*) from cur_b1) current_b1_prints,
  (select count(*) from cur_b1) - (select count(*) from orig80) current_b1_drift_from_original_80,
  (select count(*) from cur_b1 where exact_pending_recommending = 1) current_b1_single_recommending,
  (select count(*) from cur_b1 where exact_pending_recommending = 2) current_b1_two_recommending,
  (select count(*) from cur_b1 where exact_pending_recommending > 2) current_b1_more_than_two_recommending,
  (select count(*) from scope join st on st.print_id = scope.print_id where scope.in_current_b1 and st.release_code is null) current_b1_uncoded_prints,
  (select count(*) from scope join st on st.print_id = scope.print_id where scope.in_current_b1 and st.release_code is not null) current_b1_coded_prints,
  (select string_agg(v.current_bucket || ':' || v.n, ' ' order by v.current_bucket)
     from (select coalesce(sview.current_bucket, 'not_active_verified') current_bucket, count(*) n from sview
       where reconcile_class = 'original_80_departed' group by 1) v) departed_by_current_bucket,
  (select count(distinct c.print_id) from claims c where c.preliminary_surviving_claims = 0) prints_no_preliminary_surviving_claim,
  (select count(distinct c.print_id) from claims c where c.preliminary_surviving_claims = 1) prints_one_preliminary_surviving_claim,
  (select count(distinct c.print_id) from claims c where c.preliminary_surviving_claims > 1) prints_several_preliminary_surviving_claims,
  (select count(*) from claims) recommending_group_rows,
  (select count(*) from claims where preliminary_sql_gates_pass) recommending_group_rows_passing_preliminary_sql_gates,
  (select count(*) from scope s where exists (select 1 from snap where snap.print_id = s.print_id and snap.index_value_jpy is not null))
    historical_stored_snapshot_priced,
  (select count(*) from calc3 where computed_shown_value_jpy is not null) computed_customer_visible_estimate,
  (select count(*) from calc3 where sources_disagree_calc) computed_sources_disagree,
  (select count(*) from calc3 where yuyu_eligibility = 'eligible') yuyu_sell_eligible_prints,
  (select count(*) from calc3 where yuyu_eligibility = 'sale_price') yuyu_sell_sale_prints,
  (select count(*) from calc3 where snkr_eligibility like 'eligible%') snkr_eligible_prints,
  (select max(snapshot_date) from snap) newest_stored_snapshot_date,
  'preliminary_only_fresh_resolver_validation_outstanding' approval_check_status
order by 1;

-- b1_reconcile
with ys as (select id from sources where name = 'yuyutei'),
ss as (select id from sources where name = 'snkrdunk'),
orig80(print_id) as (values (6973), (6979), (6988), (6993), (6996), (7004), (7010), (7017), (7022), (7032), (7034), (7035), (7036), (7037), (7192), (7193), (7194), (7195), (7196), (7197), (7198), (7226), (7227), (7228), (7229), (7230), (7231), (7232), (7233), (7252), (7253), (7254), (7255), (7256), (7261), (7264), (7265), (7266), (7267), (7268), (7269), (7271), (7272), (7562), (7564), (7565), (7595), (7596), (7597), (7598), (7599), (7600), (7601), (7602), (7603), (7604), (7605), (7606), (7607), (7608), (7609), (7610), (7611), (7612), (7613), (7614), (7615), (7616), (7617), (7618), (7619), (7620), (7621), (7622), (7623), (7624), (7625), (7626), (7627), (7628)),
pr as (
  select p.id print_id, p.release_product_id, p.canonical_card_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant, p.official_rarity, p.treatment, p.language,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id,
    upper(replace(replace(replace(rp.official_code, '-', ''), '_', ''), ' ', '')) release_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  left join release_products rp on rp.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
ym as (
  select m.card_print_id print_id,
    bool_or(m.is_active and m.superseded_at is null and m.review_status = 'approved') eligible,
    string_agg(distinct case when m.superseded_at is not null then 'superseded' when not m.is_active then 'inactive'
      when m.review_status <> 'approved' then m.review_status end, ',') other_states
  from source_card_mappings m where m.source_id = (select id from ys) and m.card_print_id is not null group by 1),
yf as (
  select m.card_print_id print_id,
    bool_or(ps.availability = 'listed' and ps.last_valid_price_observed_at >= now() - interval '24 hours') fresh
  from source_card_mappings m
  left join freshness_work w on w.source_card_mapping_id = m.id and w.kind = 'refresh'
  left join freshness_price_states ps on ps.work_id = w.id and ps.price_category = 'raw'
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null and m.review_status = 'approved'
    and m.card_print_id is not null
  group by 1),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped, coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null group by 1),
cls as (
  select pr.*,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
st as (
  select cls.*,
    case
      when cls.klass <> 'b' then 'not_class_b:' || cls.klass
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end current_bucket
  from cls),
cur_b1 as (select * from st where klass = 'b' and exact_pending_recommending > 0),
scope as (
  select coalesce(o.print_id, c.print_id) print_id, o.print_id is not null in_original_80,
    c.print_id is not null in_current_b1,
    case when o.print_id is not null and c.print_id is not null then 'original_80_still_present'
      when o.print_id is not null then 'original_80_departed'
      else 'newly_added_exact_pending' end reconcile_class
  from orig80 o full join cur_b1 c on c.print_id = o.print_id),
lk as (
  select y.id cand_id,
    case when y.name_jp ~ '(ラメフォイル|海賊旗フォイル)' then 'foil'
      when trim(y.detected_rarity) ~ '^P-(C|UC|R|SR|SEC|L)$' then 'parallel'
      when trim(y.detected_rarity) in ('C', 'UC', 'R', 'SR', 'SEC', 'L') then
        case when y.name_jp like '%パラレル%' then 'parallel' else 'plain' end
      else 'unknown' end listing_kind,
    coalesce(y.name_jp ~ '(ラメフォイル|海賊旗フォイル)', false) title_foil_marker,
    coalesce(y.name_jp like '%パラレル%', false) title_parallel_marker,
    coalesce(y.name_jp ~ '(コミパラ|スーパーパラレル|漫画|手配書)', false) title_special_art_marker,
    (select count(*) from regexp_matches(coalesce(y.name_jp, ''), '\(', 'g')) title_label_count,
    y.image_url is not null image_present
  from yuyutei_candidates y),
pk as (
  select p.id print_id,
    case when p.treatment ~* '(foil|フォイル)' then 'foil'
      when p.official_rarity in ('SPカード', 'SP P', 'TR') then 'special'
      when p.official_asset_variant ~ '^(base|r[1-9][0-9]*)$' then 'plain'
      when p.official_asset_variant ~ '^p[1-9][0-9]*$' then 'parallel' else 'unknown' end print_kind
  from card_prints p),
lm as (
  select m.canonical_source_listing_identity listing, count(*) listing_mapping_rows,
    string_agg(m.id || ':' || coalesce(m.card_print_id::text, 'null') || ':' || m.review_status || ':'
      || case when m.is_active then 'active' else 'inactive' end, ' ' order by m.id) listing_mappings
  from source_card_mappings m
  where m.source_id = (select id from ys) and m.superseded_at is null and m.canonical_source_listing_identity is not null
  group by 1),
prop as (
  select scope.print_id, g.id group_id, g.source_candidate_id cand_id, a.id alternative_id, a.recommended,
    a.review_disposition, g.release_product_id group_release_product_id, g.resolver_version,
    g.resolution_reasons_json::jsonb reasons, g.evidence_summary_json::jsonb evidence,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id) alternatives,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id
      and x.recommended and x.review_disposition = 'pending') pending_recommended_alternatives,
    (select count(*) from jsonb_array_elements_text(g.resolution_reasons_json::jsonb) rr
      where rr in ('unique_listing_kind_resolves_one_release_sibling', 'retained_positive_unique_physical_artwork_review',
        'exactly_one_eligible_print_in_resolved_release')) rules_named,
    y.set_slug, y.product_id, y.detected_rarity, y.detected_card_code, y.price_jpy, y.availability,
    y.match_status, y.matched_card_print_id,
    lower(y.set_slug) || ':' || y.product_id listing,
    lk.listing_kind, lk.title_foil_marker, lk.title_parallel_marker, lk.title_special_art_marker, lk.title_label_count,
    lk.image_present, pk.print_kind
  from scope
  join source_mapping_proposal_alternatives a on a.card_print_id = scope.print_id
  join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  left join yuyutei_candidates y on y.id = g.source_candidate_id
  left join lk on lk.cand_id = y.id
  left join pk on pk.print_id = scope.print_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null
    and g.resolution_status = 'exact' and g.review_status = 'pending' and a.recommended),
gated as (
  select prop.*,
    lm.listing_mapping_rows, lm.listing_mappings,
    prop.rules_named = 1 rule_ok,
    prop.alternatives = 1 and prop.pending_recommended_alternatives = 1 single_pending_recommended_ok,
    prop.cand_id is not null and prop.match_status in ('print_matched', 'family_matched')
      and prop.match_status is not distinct from prop.evidence ->> 'candidate_match_status'
      and prop.matched_card_print_id is not distinct from (prop.evidence ->> 'candidate_matched_card_print_id')::int
      candidate_state_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.canonical_source_listing_identity = prop.listing and m.superseded_at is null
      and (m.review_status = 'rejected' or (m.card_print_id is not null and m.card_print_id <> prop.print_id)))
      listing_mapping_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.card_print_id = prop.print_id and m.is_active and m.superseded_at is null
      and m.canonical_source_listing_identity is distinct from prop.listing) print_unmapped_ok,
    case when prop.reasons @> '["exactly_one_eligible_print_in_resolved_release"]'::jsonb and prop.rules_named = 1
      then prop.listing_kind <> 'unknown' and prop.listing_kind = prop.print_kind
      else true end kind_gate_ok
  from prop left join lm on lm.listing = prop.listing),
surv as (
  select gated.*,
    (gated.rule_ok and gated.single_pending_recommended_ok and gated.candidate_state_ok and gated.listing_mapping_ok
      and gated.print_unmapped_ok and gated.kind_gate_ok) preliminary_sql_gates_pass
  from gated),
claims as (
  select surv.*,
    count(*) over (partition by surv.print_id) recommending_groups,
    count(*) filter (where surv.preliminary_sql_gates_pass) over (partition by surv.print_id) preliminary_surviving_claims
  from surv),
obs_latest as (
  select o.id observation_id, o.card_print_id print_id, s.name source_name, o.price_type, o.price_jpy, o.promotion_state,
    o.stock_status, o.observed_at, o.source_card_mapping_id,
    row_number() over (partition by o.card_print_id, o.source_id, o.price_type
      order by o.observed_at desc, o.id desc) rn
  from price_observations o join sources s on s.id = o.source_id
  where o.card_print_id in (select print_id from scope)),
yv as (
  select scope.print_id, l.observation_id, l.price_jpy, l.promotion_state, l.stock_status, l.observed_at,
    case when l.observation_id is null then 'no_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.promotion_state = 'sale' then 'sale_price'
      else 'eligible' end yuyu_eligibility
  from scope left join obs_latest l on l.print_id = scope.print_id and l.rn = 1
    and l.source_name = 'yuyutei' and l.price_type = 'sell'),
snk_sold as (
  select o.card_print_id print_id, count(*) sold_count,
    percentile_cont(0.5) within group (order by o.price_jpy) sold_median
  from price_observations o
  where o.source_id = (select id from ss) and o.price_type = 'sold'
    and o.observed_at >= now() - interval '30 days' and o.card_print_id in (select print_id from scope)
  group by 1),
snkv as (
  select scope.print_id, coalesce(sd.sold_count, 0) sold_count, l.observation_id floor_observation_id, l.price_jpy floor_price_jpy,
    case when l.observation_id is null then 'no_floor_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end floor_observation_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'eligible_transaction_median'
      when l.observation_id is null then 'insufficient_sold_and_no_floor'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end snkr_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'snkrdunk_sold_median'
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then 'snkrdunk_floor_fallback'
      else 'none' end snkr_selected_input_type,
    case when coalesce(sd.sold_count, 0) >= 3 then round(sd.sold_median::numeric)::int
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then l.price_jpy end snkr_selected_value_jpy,
    (coalesce(sd.sold_count, 0) < 3 and l.observation_id is not null
      and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000) snkr_floor_used
  from scope left join snk_sold sd on sd.print_id = scope.print_id
  left join obs_latest l on l.print_id = scope.print_id and l.rn = 1 and l.source_name = 'snkrdunk' and l.price_type = 'floor'),
calc as (
  select scope.print_id, yv.yuyu_eligibility, snkv.snkr_eligibility,
    (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null) yuyu_contributes,
    (snkv.snkr_selected_input_type <> 'none') snkr_contributes,
    yv.price_jpy yuyu_value_jpy, snkv.snkr_selected_value_jpy snkr_value_jpy, snkv.snkr_selected_input_type, snkv.snkr_floor_used,
    snkv.floor_observation_eligibility, snkv.sold_count,
    case when (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null)
        and (snkv.snkr_eligibility like 'eligible%' and snkv.snkr_selected_value_jpy is not null)
      then greatest(yv.price_jpy, snkv.snkr_selected_value_jpy) * 2 > least(yv.price_jpy, snkv.snkr_selected_value_jpy) * 3
      else false end sources_disagree_calc
  from scope join yv on yv.print_id = scope.print_id join snkv on snkv.print_id = scope.print_id),
calc2 as (
  select calc.*,
    case when yuyu_contributes and snkr_contributes then round((yuyu_value_jpy + snkr_value_jpy) / 2.0)::int
      when yuyu_contributes then yuyu_value_jpy when snkr_contributes then snkr_value_jpy end computed_index_value_jpy
  from calc),
calc3 as (
  select calc2.*,
    case when sources_disagree_calc then null else computed_index_value_jpy end computed_shown_value_jpy
  from calc2),
snap as (
  select distinct on (m.card_print_id) m.card_print_id print_id, m.snapshot_date, m.index_value_jpy, m.source_count,
    m.source_price_range_low_jpy lo, m.source_price_range_high_jpy hi
  from market_index_snapshots m where m.card_print_id in (select print_id from scope)
  order by m.card_print_id, m.snapshot_date desc, m.id desc),
sview as (
  select scope.print_id, scope.in_original_80, scope.in_current_b1, scope.reconcile_class,
    st.current_bucket, st.klass, st.release_code, st.code, st.variant
  from scope left join st on st.print_id = scope.print_id)
select s.print_id, s.in_original_80, s.in_current_b1, s.reconcile_class,
  coalesce(s.current_bucket, 'not_active_verified') current_bucket, s.klass current_class,
  st.fresh current_yuyu_fresh, st.mapped current_yuyu_eligible_mapping, st.other_states current_yuyu_other_mapping_states,
  st.exact_pending_recommending current_exact_pending_recommending,
  st.ambiguous_pending_naming current_ambiguous_pending_naming,
  st.cands_code, st.cands_release, st.cands_release_unmapped, st.release_intent_pending,
  st.release_code, st.code, st.variant, st.release_product_id,
  count(*) over () rows_total, count(*) over () > 499 would_exceed_limit
from sview s left join st on st.print_id = s.print_id
order by s.print_id
limit 499;

-- b1_prints
with ys as (select id from sources where name = 'yuyutei'),
ss as (select id from sources where name = 'snkrdunk'),
orig80(print_id) as (values (6973), (6979), (6988), (6993), (6996), (7004), (7010), (7017), (7022), (7032), (7034), (7035), (7036), (7037), (7192), (7193), (7194), (7195), (7196), (7197), (7198), (7226), (7227), (7228), (7229), (7230), (7231), (7232), (7233), (7252), (7253), (7254), (7255), (7256), (7261), (7264), (7265), (7266), (7267), (7268), (7269), (7271), (7272), (7562), (7564), (7565), (7595), (7596), (7597), (7598), (7599), (7600), (7601), (7602), (7603), (7604), (7605), (7606), (7607), (7608), (7609), (7610), (7611), (7612), (7613), (7614), (7615), (7616), (7617), (7618), (7619), (7620), (7621), (7622), (7623), (7624), (7625), (7626), (7627), (7628)),
pr as (
  select p.id print_id, p.release_product_id, p.canonical_card_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant, p.official_rarity, p.treatment, p.language,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id,
    upper(replace(replace(replace(rp.official_code, '-', ''), '_', ''), ' ', '')) release_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  left join release_products rp on rp.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
ym as (
  select m.card_print_id print_id,
    bool_or(m.is_active and m.superseded_at is null and m.review_status = 'approved') eligible,
    string_agg(distinct case when m.superseded_at is not null then 'superseded' when not m.is_active then 'inactive'
      when m.review_status <> 'approved' then m.review_status end, ',') other_states
  from source_card_mappings m where m.source_id = (select id from ys) and m.card_print_id is not null group by 1),
yf as (
  select m.card_print_id print_id,
    bool_or(ps.availability = 'listed' and ps.last_valid_price_observed_at >= now() - interval '24 hours') fresh
  from source_card_mappings m
  left join freshness_work w on w.source_card_mapping_id = m.id and w.kind = 'refresh'
  left join freshness_price_states ps on ps.work_id = w.id and ps.price_category = 'raw'
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null and m.review_status = 'approved'
    and m.card_print_id is not null
  group by 1),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped, coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null group by 1),
cls as (
  select pr.*,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
st as (
  select cls.*,
    case
      when cls.klass <> 'b' then 'not_class_b:' || cls.klass
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end current_bucket
  from cls),
cur_b1 as (select * from st where klass = 'b' and exact_pending_recommending > 0),
scope as (
  select coalesce(o.print_id, c.print_id) print_id, o.print_id is not null in_original_80,
    c.print_id is not null in_current_b1,
    case when o.print_id is not null and c.print_id is not null then 'original_80_still_present'
      when o.print_id is not null then 'original_80_departed'
      else 'newly_added_exact_pending' end reconcile_class
  from orig80 o full join cur_b1 c on c.print_id = o.print_id),
lk as (
  select y.id cand_id,
    case when y.name_jp ~ '(ラメフォイル|海賊旗フォイル)' then 'foil'
      when trim(y.detected_rarity) ~ '^P-(C|UC|R|SR|SEC|L)$' then 'parallel'
      when trim(y.detected_rarity) in ('C', 'UC', 'R', 'SR', 'SEC', 'L') then
        case when y.name_jp like '%パラレル%' then 'parallel' else 'plain' end
      else 'unknown' end listing_kind,
    coalesce(y.name_jp ~ '(ラメフォイル|海賊旗フォイル)', false) title_foil_marker,
    coalesce(y.name_jp like '%パラレル%', false) title_parallel_marker,
    coalesce(y.name_jp ~ '(コミパラ|スーパーパラレル|漫画|手配書)', false) title_special_art_marker,
    (select count(*) from regexp_matches(coalesce(y.name_jp, ''), '\(', 'g')) title_label_count,
    y.image_url is not null image_present
  from yuyutei_candidates y),
pk as (
  select p.id print_id,
    case when p.treatment ~* '(foil|フォイル)' then 'foil'
      when p.official_rarity in ('SPカード', 'SP P', 'TR') then 'special'
      when p.official_asset_variant ~ '^(base|r[1-9][0-9]*)$' then 'plain'
      when p.official_asset_variant ~ '^p[1-9][0-9]*$' then 'parallel' else 'unknown' end print_kind
  from card_prints p),
lm as (
  select m.canonical_source_listing_identity listing, count(*) listing_mapping_rows,
    string_agg(m.id || ':' || coalesce(m.card_print_id::text, 'null') || ':' || m.review_status || ':'
      || case when m.is_active then 'active' else 'inactive' end, ' ' order by m.id) listing_mappings
  from source_card_mappings m
  where m.source_id = (select id from ys) and m.superseded_at is null and m.canonical_source_listing_identity is not null
  group by 1),
prop as (
  select scope.print_id, g.id group_id, g.source_candidate_id cand_id, a.id alternative_id, a.recommended,
    a.review_disposition, g.release_product_id group_release_product_id, g.resolver_version,
    g.resolution_reasons_json::jsonb reasons, g.evidence_summary_json::jsonb evidence,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id) alternatives,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id
      and x.recommended and x.review_disposition = 'pending') pending_recommended_alternatives,
    (select count(*) from jsonb_array_elements_text(g.resolution_reasons_json::jsonb) rr
      where rr in ('unique_listing_kind_resolves_one_release_sibling', 'retained_positive_unique_physical_artwork_review',
        'exactly_one_eligible_print_in_resolved_release')) rules_named,
    y.set_slug, y.product_id, y.detected_rarity, y.detected_card_code, y.price_jpy, y.availability,
    y.match_status, y.matched_card_print_id,
    lower(y.set_slug) || ':' || y.product_id listing,
    lk.listing_kind, lk.title_foil_marker, lk.title_parallel_marker, lk.title_special_art_marker, lk.title_label_count,
    lk.image_present, pk.print_kind
  from scope
  join source_mapping_proposal_alternatives a on a.card_print_id = scope.print_id
  join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  left join yuyutei_candidates y on y.id = g.source_candidate_id
  left join lk on lk.cand_id = y.id
  left join pk on pk.print_id = scope.print_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null
    and g.resolution_status = 'exact' and g.review_status = 'pending' and a.recommended),
gated as (
  select prop.*,
    lm.listing_mapping_rows, lm.listing_mappings,
    prop.rules_named = 1 rule_ok,
    prop.alternatives = 1 and prop.pending_recommended_alternatives = 1 single_pending_recommended_ok,
    prop.cand_id is not null and prop.match_status in ('print_matched', 'family_matched')
      and prop.match_status is not distinct from prop.evidence ->> 'candidate_match_status'
      and prop.matched_card_print_id is not distinct from (prop.evidence ->> 'candidate_matched_card_print_id')::int
      candidate_state_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.canonical_source_listing_identity = prop.listing and m.superseded_at is null
      and (m.review_status = 'rejected' or (m.card_print_id is not null and m.card_print_id <> prop.print_id)))
      listing_mapping_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.card_print_id = prop.print_id and m.is_active and m.superseded_at is null
      and m.canonical_source_listing_identity is distinct from prop.listing) print_unmapped_ok,
    case when prop.reasons @> '["exactly_one_eligible_print_in_resolved_release"]'::jsonb and prop.rules_named = 1
      then prop.listing_kind <> 'unknown' and prop.listing_kind = prop.print_kind
      else true end kind_gate_ok
  from prop left join lm on lm.listing = prop.listing),
surv as (
  select gated.*,
    (gated.rule_ok and gated.single_pending_recommended_ok and gated.candidate_state_ok and gated.listing_mapping_ok
      and gated.print_unmapped_ok and gated.kind_gate_ok) preliminary_sql_gates_pass
  from gated),
claims as (
  select surv.*,
    count(*) over (partition by surv.print_id) recommending_groups,
    count(*) filter (where surv.preliminary_sql_gates_pass) over (partition by surv.print_id) preliminary_surviving_claims
  from surv),
obs_latest as (
  select o.id observation_id, o.card_print_id print_id, s.name source_name, o.price_type, o.price_jpy, o.promotion_state,
    o.stock_status, o.observed_at, o.source_card_mapping_id,
    row_number() over (partition by o.card_print_id, o.source_id, o.price_type
      order by o.observed_at desc, o.id desc) rn
  from price_observations o join sources s on s.id = o.source_id
  where o.card_print_id in (select print_id from scope)),
yv as (
  select scope.print_id, l.observation_id, l.price_jpy, l.promotion_state, l.stock_status, l.observed_at,
    case when l.observation_id is null then 'no_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.promotion_state = 'sale' then 'sale_price'
      else 'eligible' end yuyu_eligibility
  from scope left join obs_latest l on l.print_id = scope.print_id and l.rn = 1
    and l.source_name = 'yuyutei' and l.price_type = 'sell'),
snk_sold as (
  select o.card_print_id print_id, count(*) sold_count,
    percentile_cont(0.5) within group (order by o.price_jpy) sold_median
  from price_observations o
  where o.source_id = (select id from ss) and o.price_type = 'sold'
    and o.observed_at >= now() - interval '30 days' and o.card_print_id in (select print_id from scope)
  group by 1),
snkv as (
  select scope.print_id, coalesce(sd.sold_count, 0) sold_count, l.observation_id floor_observation_id, l.price_jpy floor_price_jpy,
    case when l.observation_id is null then 'no_floor_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end floor_observation_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'eligible_transaction_median'
      when l.observation_id is null then 'insufficient_sold_and_no_floor'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end snkr_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'snkrdunk_sold_median'
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then 'snkrdunk_floor_fallback'
      else 'none' end snkr_selected_input_type,
    case when coalesce(sd.sold_count, 0) >= 3 then round(sd.sold_median::numeric)::int
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then l.price_jpy end snkr_selected_value_jpy,
    (coalesce(sd.sold_count, 0) < 3 and l.observation_id is not null
      and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000) snkr_floor_used
  from scope left join snk_sold sd on sd.print_id = scope.print_id
  left join obs_latest l on l.print_id = scope.print_id and l.rn = 1 and l.source_name = 'snkrdunk' and l.price_type = 'floor'),
calc as (
  select scope.print_id, yv.yuyu_eligibility, snkv.snkr_eligibility,
    (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null) yuyu_contributes,
    (snkv.snkr_selected_input_type <> 'none') snkr_contributes,
    yv.price_jpy yuyu_value_jpy, snkv.snkr_selected_value_jpy snkr_value_jpy, snkv.snkr_selected_input_type, snkv.snkr_floor_used,
    snkv.floor_observation_eligibility, snkv.sold_count,
    case when (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null)
        and (snkv.snkr_eligibility like 'eligible%' and snkv.snkr_selected_value_jpy is not null)
      then greatest(yv.price_jpy, snkv.snkr_selected_value_jpy) * 2 > least(yv.price_jpy, snkv.snkr_selected_value_jpy) * 3
      else false end sources_disagree_calc
  from scope join yv on yv.print_id = scope.print_id join snkv on snkv.print_id = scope.print_id),
calc2 as (
  select calc.*,
    case when yuyu_contributes and snkr_contributes then round((yuyu_value_jpy + snkr_value_jpy) / 2.0)::int
      when yuyu_contributes then yuyu_value_jpy when snkr_contributes then snkr_value_jpy end computed_index_value_jpy
  from calc),
calc3 as (
  select calc2.*,
    case when sources_disagree_calc then null else computed_index_value_jpy end computed_shown_value_jpy
  from calc2),
snap as (
  select distinct on (m.card_print_id) m.card_print_id print_id, m.snapshot_date, m.index_value_jpy, m.source_count,
    m.source_price_range_low_jpy lo, m.source_price_range_high_jpy hi
  from market_index_snapshots m where m.card_print_id in (select print_id from scope)
  order by m.card_print_id, m.snapshot_date desc, m.id desc),
sview as (
  select scope.print_id, scope.in_original_80, scope.in_current_b1, scope.reconcile_class,
    st.current_bucket, st.klass, st.release_code, st.code, st.variant
  from scope left join st on st.print_id = scope.print_id),
mp as (
  select m.card_print_id print_id, s.name source_name,
    count(*) mapping_rows,
    count(*) filter (where m.is_active and m.superseded_at is null and m.review_status = 'approved') approved_current,
    string_agg(m.id || ':' || m.review_status || ':' || case when m.is_active then 'active' else 'inactive' end
      || case when m.superseded_at is not null then ':superseded' else '' end, ' ' order by m.id) mapping_states
  from source_card_mappings m join sources s on s.id = m.source_id
  where m.card_print_id in (select print_id from scope)
  group by 1, 2)
select s.print_id, s.reconcile_class, coalesce(s.current_bucket, 'not_active_verified') current_bucket,
  st.code, st.variant, st.variant_kind, pk.print_kind, st.official_rarity, st.treatment, st.language,
  st.release_product_id, st.release_code, st.source_series_id,
  st.exact_pending_recommending,
  case when st.exact_pending_recommending is null then null
    when st.exact_pending_recommending = 1 then 'single' else 'multiple' end recommending_split,
  (select count(*) from claims c where c.print_id = s.print_id) recommending_groups,
  (select count(*) from claims c where c.print_id = s.print_id and c.preliminary_sql_gates_pass) preliminary_surviving_claims,
  (select string_agg(c.group_id || ':' || case when c.preliminary_sql_gates_pass then 'pass' else 'fail' end,
      ' ' order by c.group_id) from claims c where c.print_id = s.print_id) recommending_group_preliminary_gates,
  (select count(*) from card_prints q where q.canonical_card_id = st.canonical_card_id
      and q.release_product_id = st.release_product_id and q.is_active and q.verification_status = 'verified'
      and q.language = 'jp') release_sibling_prints,
  st.cands_code, st.cands_release, st.cands_release_unmapped,
  (select string_agg(mp.source_name || ':' || mp.mapping_rows || ':' || mp.approved_current || ':' || mp.mapping_states,
      ' | ' order by mp.source_name) from mp where mp.print_id = s.print_id) mappings_by_source,
  coalesce((select sum(mp.approved_current) from mp where mp.print_id = s.print_id and mp.source_name = 'snkrdunk'), 0)
    snkr_approved_current_mappings,
  snap.snapshot_date historical_stored_snapshot_date, snap.index_value_jpy historical_stored_snapshot_index_value_jpy,
  snap.source_count historical_stored_snapshot_source_count,
  snap.index_value_jpy is not null historical_stored_snapshot_priced,
  c3.yuyu_eligibility current_yuyu_sell_eligibility, c3.snkr_eligibility current_snkrdunk_eligibility,
  c3.yuyu_contributes current_yuyu_contributes, c3.snkr_contributes current_snkrdunk_contributes,
  c3.computed_index_value_jpy current_computed_index_value_jpy,
  c3.sources_disagree_calc current_sources_disagree,
  c3.computed_shown_value_jpy current_computed_shown_value_jpy,
  c3.computed_shown_value_jpy is not null current_computed_customer_visible_estimate,
  'stock_state_not_used_by_market_index' stock_rule,
  count(*) over () rows_total, count(*) over () > 499 would_exceed_limit
from sview s
left join st on st.print_id = s.print_id
left join pk on pk.print_id = s.print_id
left join snap on snap.print_id = s.print_id
left join calc3 c3 on c3.print_id = s.print_id
order by s.reconcile_class, st.release_product_id nulls last, s.print_id
limit 499;

-- b1_proposals
with ys as (select id from sources where name = 'yuyutei'),
ss as (select id from sources where name = 'snkrdunk'),
orig80(print_id) as (values (6973), (6979), (6988), (6993), (6996), (7004), (7010), (7017), (7022), (7032), (7034), (7035), (7036), (7037), (7192), (7193), (7194), (7195), (7196), (7197), (7198), (7226), (7227), (7228), (7229), (7230), (7231), (7232), (7233), (7252), (7253), (7254), (7255), (7256), (7261), (7264), (7265), (7266), (7267), (7268), (7269), (7271), (7272), (7562), (7564), (7565), (7595), (7596), (7597), (7598), (7599), (7600), (7601), (7602), (7603), (7604), (7605), (7606), (7607), (7608), (7609), (7610), (7611), (7612), (7613), (7614), (7615), (7616), (7617), (7618), (7619), (7620), (7621), (7622), (7623), (7624), (7625), (7626), (7627), (7628)),
pr as (
  select p.id print_id, p.release_product_id, p.canonical_card_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant, p.official_rarity, p.treatment, p.language,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id,
    upper(replace(replace(replace(rp.official_code, '-', ''), '_', ''), ' ', '')) release_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  left join release_products rp on rp.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
ym as (
  select m.card_print_id print_id,
    bool_or(m.is_active and m.superseded_at is null and m.review_status = 'approved') eligible,
    string_agg(distinct case when m.superseded_at is not null then 'superseded' when not m.is_active then 'inactive'
      when m.review_status <> 'approved' then m.review_status end, ',') other_states
  from source_card_mappings m where m.source_id = (select id from ys) and m.card_print_id is not null group by 1),
yf as (
  select m.card_print_id print_id,
    bool_or(ps.availability = 'listed' and ps.last_valid_price_observed_at >= now() - interval '24 hours') fresh
  from source_card_mappings m
  left join freshness_work w on w.source_card_mapping_id = m.id and w.kind = 'refresh'
  left join freshness_price_states ps on ps.work_id = w.id and ps.price_category = 'raw'
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null and m.review_status = 'approved'
    and m.card_print_id is not null
  group by 1),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped, coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null group by 1),
cls as (
  select pr.*,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
st as (
  select cls.*,
    case
      when cls.klass <> 'b' then 'not_class_b:' || cls.klass
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end current_bucket
  from cls),
cur_b1 as (select * from st where klass = 'b' and exact_pending_recommending > 0),
scope as (
  select coalesce(o.print_id, c.print_id) print_id, o.print_id is not null in_original_80,
    c.print_id is not null in_current_b1,
    case when o.print_id is not null and c.print_id is not null then 'original_80_still_present'
      when o.print_id is not null then 'original_80_departed'
      else 'newly_added_exact_pending' end reconcile_class
  from orig80 o full join cur_b1 c on c.print_id = o.print_id),
lk as (
  select y.id cand_id,
    case when y.name_jp ~ '(ラメフォイル|海賊旗フォイル)' then 'foil'
      when trim(y.detected_rarity) ~ '^P-(C|UC|R|SR|SEC|L)$' then 'parallel'
      when trim(y.detected_rarity) in ('C', 'UC', 'R', 'SR', 'SEC', 'L') then
        case when y.name_jp like '%パラレル%' then 'parallel' else 'plain' end
      else 'unknown' end listing_kind,
    coalesce(y.name_jp ~ '(ラメフォイル|海賊旗フォイル)', false) title_foil_marker,
    coalesce(y.name_jp like '%パラレル%', false) title_parallel_marker,
    coalesce(y.name_jp ~ '(コミパラ|スーパーパラレル|漫画|手配書)', false) title_special_art_marker,
    (select count(*) from regexp_matches(coalesce(y.name_jp, ''), '\(', 'g')) title_label_count,
    y.image_url is not null image_present
  from yuyutei_candidates y),
pk as (
  select p.id print_id,
    case when p.treatment ~* '(foil|フォイル)' then 'foil'
      when p.official_rarity in ('SPカード', 'SP P', 'TR') then 'special'
      when p.official_asset_variant ~ '^(base|r[1-9][0-9]*)$' then 'plain'
      when p.official_asset_variant ~ '^p[1-9][0-9]*$' then 'parallel' else 'unknown' end print_kind
  from card_prints p),
lm as (
  select m.canonical_source_listing_identity listing, count(*) listing_mapping_rows,
    string_agg(m.id || ':' || coalesce(m.card_print_id::text, 'null') || ':' || m.review_status || ':'
      || case when m.is_active then 'active' else 'inactive' end, ' ' order by m.id) listing_mappings
  from source_card_mappings m
  where m.source_id = (select id from ys) and m.superseded_at is null and m.canonical_source_listing_identity is not null
  group by 1),
prop as (
  select scope.print_id, g.id group_id, g.source_candidate_id cand_id, a.id alternative_id, a.recommended,
    a.review_disposition, g.release_product_id group_release_product_id, g.resolver_version,
    g.resolution_reasons_json::jsonb reasons, g.evidence_summary_json::jsonb evidence,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id) alternatives,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id
      and x.recommended and x.review_disposition = 'pending') pending_recommended_alternatives,
    (select count(*) from jsonb_array_elements_text(g.resolution_reasons_json::jsonb) rr
      where rr in ('unique_listing_kind_resolves_one_release_sibling', 'retained_positive_unique_physical_artwork_review',
        'exactly_one_eligible_print_in_resolved_release')) rules_named,
    y.set_slug, y.product_id, y.detected_rarity, y.detected_card_code, y.price_jpy, y.availability,
    y.match_status, y.matched_card_print_id,
    lower(y.set_slug) || ':' || y.product_id listing,
    lk.listing_kind, lk.title_foil_marker, lk.title_parallel_marker, lk.title_special_art_marker, lk.title_label_count,
    lk.image_present, pk.print_kind
  from scope
  join source_mapping_proposal_alternatives a on a.card_print_id = scope.print_id
  join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  left join yuyutei_candidates y on y.id = g.source_candidate_id
  left join lk on lk.cand_id = y.id
  left join pk on pk.print_id = scope.print_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null
    and g.resolution_status = 'exact' and g.review_status = 'pending' and a.recommended),
gated as (
  select prop.*,
    lm.listing_mapping_rows, lm.listing_mappings,
    prop.rules_named = 1 rule_ok,
    prop.alternatives = 1 and prop.pending_recommended_alternatives = 1 single_pending_recommended_ok,
    prop.cand_id is not null and prop.match_status in ('print_matched', 'family_matched')
      and prop.match_status is not distinct from prop.evidence ->> 'candidate_match_status'
      and prop.matched_card_print_id is not distinct from (prop.evidence ->> 'candidate_matched_card_print_id')::int
      candidate_state_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.canonical_source_listing_identity = prop.listing and m.superseded_at is null
      and (m.review_status = 'rejected' or (m.card_print_id is not null and m.card_print_id <> prop.print_id)))
      listing_mapping_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.card_print_id = prop.print_id and m.is_active and m.superseded_at is null
      and m.canonical_source_listing_identity is distinct from prop.listing) print_unmapped_ok,
    case when prop.reasons @> '["exactly_one_eligible_print_in_resolved_release"]'::jsonb and prop.rules_named = 1
      then prop.listing_kind <> 'unknown' and prop.listing_kind = prop.print_kind
      else true end kind_gate_ok
  from prop left join lm on lm.listing = prop.listing),
surv as (
  select gated.*,
    (gated.rule_ok and gated.single_pending_recommended_ok and gated.candidate_state_ok and gated.listing_mapping_ok
      and gated.print_unmapped_ok and gated.kind_gate_ok) preliminary_sql_gates_pass
  from gated),
claims as (
  select surv.*,
    count(*) over (partition by surv.print_id) recommending_groups,
    count(*) filter (where surv.preliminary_sql_gates_pass) over (partition by surv.print_id) preliminary_surviving_claims
  from surv),
obs_latest as (
  select o.id observation_id, o.card_print_id print_id, s.name source_name, o.price_type, o.price_jpy, o.promotion_state,
    o.stock_status, o.observed_at, o.source_card_mapping_id,
    row_number() over (partition by o.card_print_id, o.source_id, o.price_type
      order by o.observed_at desc, o.id desc) rn
  from price_observations o join sources s on s.id = o.source_id
  where o.card_print_id in (select print_id from scope)),
yv as (
  select scope.print_id, l.observation_id, l.price_jpy, l.promotion_state, l.stock_status, l.observed_at,
    case when l.observation_id is null then 'no_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.promotion_state = 'sale' then 'sale_price'
      else 'eligible' end yuyu_eligibility
  from scope left join obs_latest l on l.print_id = scope.print_id and l.rn = 1
    and l.source_name = 'yuyutei' and l.price_type = 'sell'),
snk_sold as (
  select o.card_print_id print_id, count(*) sold_count,
    percentile_cont(0.5) within group (order by o.price_jpy) sold_median
  from price_observations o
  where o.source_id = (select id from ss) and o.price_type = 'sold'
    and o.observed_at >= now() - interval '30 days' and o.card_print_id in (select print_id from scope)
  group by 1),
snkv as (
  select scope.print_id, coalesce(sd.sold_count, 0) sold_count, l.observation_id floor_observation_id, l.price_jpy floor_price_jpy,
    case when l.observation_id is null then 'no_floor_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end floor_observation_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'eligible_transaction_median'
      when l.observation_id is null then 'insufficient_sold_and_no_floor'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end snkr_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'snkrdunk_sold_median'
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then 'snkrdunk_floor_fallback'
      else 'none' end snkr_selected_input_type,
    case when coalesce(sd.sold_count, 0) >= 3 then round(sd.sold_median::numeric)::int
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then l.price_jpy end snkr_selected_value_jpy,
    (coalesce(sd.sold_count, 0) < 3 and l.observation_id is not null
      and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000) snkr_floor_used
  from scope left join snk_sold sd on sd.print_id = scope.print_id
  left join obs_latest l on l.print_id = scope.print_id and l.rn = 1 and l.source_name = 'snkrdunk' and l.price_type = 'floor'),
calc as (
  select scope.print_id, yv.yuyu_eligibility, snkv.snkr_eligibility,
    (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null) yuyu_contributes,
    (snkv.snkr_selected_input_type <> 'none') snkr_contributes,
    yv.price_jpy yuyu_value_jpy, snkv.snkr_selected_value_jpy snkr_value_jpy, snkv.snkr_selected_input_type, snkv.snkr_floor_used,
    snkv.floor_observation_eligibility, snkv.sold_count,
    case when (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null)
        and (snkv.snkr_eligibility like 'eligible%' and snkv.snkr_selected_value_jpy is not null)
      then greatest(yv.price_jpy, snkv.snkr_selected_value_jpy) * 2 > least(yv.price_jpy, snkv.snkr_selected_value_jpy) * 3
      else false end sources_disagree_calc
  from scope join yv on yv.print_id = scope.print_id join snkv on snkv.print_id = scope.print_id),
calc2 as (
  select calc.*,
    case when yuyu_contributes and snkr_contributes then round((yuyu_value_jpy + snkr_value_jpy) / 2.0)::int
      when yuyu_contributes then yuyu_value_jpy when snkr_contributes then snkr_value_jpy end computed_index_value_jpy
  from calc),
calc3 as (
  select calc2.*,
    case when sources_disagree_calc then null else computed_index_value_jpy end computed_shown_value_jpy
  from calc2),
snap as (
  select distinct on (m.card_print_id) m.card_print_id print_id, m.snapshot_date, m.index_value_jpy, m.source_count,
    m.source_price_range_low_jpy lo, m.source_price_range_high_jpy hi
  from market_index_snapshots m where m.card_print_id in (select print_id from scope)
  order by m.card_print_id, m.snapshot_date desc, m.id desc),
sview as (
  select scope.print_id, scope.in_original_80, scope.in_current_b1, scope.reconcile_class,
    st.current_bucket, st.klass, st.release_code, st.code, st.variant
  from scope left join st on st.print_id = scope.print_id)
select c.print_id, s.reconcile_class, st.release_code, st.code, st.variant, c.group_id, c.alternative_id, c.cand_id,
  c.set_slug listing_category_slug, c.detected_card_code, c.detected_rarity, c.listing_kind, c.print_kind,
  case when c.listing_kind is null or c.print_kind is null or c.listing_kind = 'unknown' or c.print_kind = 'unknown'
      then 'unknown'
    when c.listing_kind = c.print_kind then 'equal' else 'different' end listing_kind_vs_print_kind,
  c.title_foil_marker, c.title_parallel_marker, c.title_special_art_marker, c.title_label_count,
  case when jsonb_typeof(c.evidence -> 'source_product_labels') = 'array'
    then jsonb_array_length(c.evidence -> 'source_product_labels') end evidence_source_product_label_count,
  c.image_present candidate_image_present,
  c.reasons::text resolution_reasons, c.rules_named,
  case when c.rules_named = 1 then
    case when c.reasons @> '["unique_listing_kind_resolves_one_release_sibling"]'::jsonb then 'f1'
      when c.reasons @> '["retained_positive_unique_physical_artwork_review"]'::jsonb then 'physical_review'
      else 'one_eligible_print' end
    else 'none' end approvable_rule,
  c.resolver_version, c.group_release_product_id, case when c.group_release_product_id is null or st.release_product_id is null then 'unknown'
    when c.group_release_product_id = st.release_product_id then 'equal' else 'different' end
    group_release_vs_print_release,
  c.evidence -> 'named_release_product_ids' evidence_named_release_product_ids,
  c.evidence -> 'resolved_release_product_id' evidence_resolved_release_product_id,
  c.alternatives, c.pending_recommended_alternatives, c.recommended, c.review_disposition,
  c.match_status candidate_match_status, c.matched_card_print_id candidate_matched_card_print_id,
  c.evidence ->> 'candidate_match_status' evidence_candidate_match_status,
  c.evidence ->> 'candidate_matched_card_print_id' evidence_candidate_matched_card_print_id,
  c.price_jpy candidate_price_jpy, c.availability candidate_availability,
  c.listing_mapping_rows, c.listing_mappings,
  c.rule_ok, c.single_pending_recommended_ok, c.candidate_state_ok, c.listing_mapping_ok, c.print_unmapped_ok,
  c.kind_gate_ok, c.preliminary_sql_gates_pass, c.recommending_groups, c.preliminary_surviving_claims,
  case when not c.preliminary_sql_gates_pass then 'fails_preliminary_sql_gate'
    when c.preliminary_surviving_claims = 1 then 'survives_duplicate_claim_rule_preliminarily'
    else 'dropped_print_claimed_by_two_proposals' end preliminary_duplicate_claim_outcome,
  'not_checkable_in_sql_outstanding' fresh_resolver_plan_match,
  count(*) over () rows_total, count(*) over () > 499 would_exceed_limit
from claims c join sview s on s.print_id = c.print_id left join st on st.print_id = c.print_id
order by c.print_id, c.group_id, c.alternative_id
limit 499;

-- b1_code_candidates
with ys as (select id from sources where name = 'yuyutei'),
ss as (select id from sources where name = 'snkrdunk'),
orig80(print_id) as (values (6973), (6979), (6988), (6993), (6996), (7004), (7010), (7017), (7022), (7032), (7034), (7035), (7036), (7037), (7192), (7193), (7194), (7195), (7196), (7197), (7198), (7226), (7227), (7228), (7229), (7230), (7231), (7232), (7233), (7252), (7253), (7254), (7255), (7256), (7261), (7264), (7265), (7266), (7267), (7268), (7269), (7271), (7272), (7562), (7564), (7565), (7595), (7596), (7597), (7598), (7599), (7600), (7601), (7602), (7603), (7604), (7605), (7606), (7607), (7608), (7609), (7610), (7611), (7612), (7613), (7614), (7615), (7616), (7617), (7618), (7619), (7620), (7621), (7622), (7623), (7624), (7625), (7626), (7627), (7628)),
pr as (
  select p.id print_id, p.release_product_id, p.canonical_card_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant, p.official_rarity, p.treatment, p.language,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id,
    upper(replace(replace(replace(rp.official_code, '-', ''), '_', ''), ' ', '')) release_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  left join release_products rp on rp.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
ym as (
  select m.card_print_id print_id,
    bool_or(m.is_active and m.superseded_at is null and m.review_status = 'approved') eligible,
    string_agg(distinct case when m.superseded_at is not null then 'superseded' when not m.is_active then 'inactive'
      when m.review_status <> 'approved' then m.review_status end, ',') other_states
  from source_card_mappings m where m.source_id = (select id from ys) and m.card_print_id is not null group by 1),
yf as (
  select m.card_print_id print_id,
    bool_or(ps.availability = 'listed' and ps.last_valid_price_observed_at >= now() - interval '24 hours') fresh
  from source_card_mappings m
  left join freshness_work w on w.source_card_mapping_id = m.id and w.kind = 'refresh'
  left join freshness_price_states ps on ps.work_id = w.id and ps.price_category = 'raw'
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null and m.review_status = 'approved'
    and m.card_print_id is not null
  group by 1),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped, coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null group by 1),
cls as (
  select pr.*,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
st as (
  select cls.*,
    case
      when cls.klass <> 'b' then 'not_class_b:' || cls.klass
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end current_bucket
  from cls),
cur_b1 as (select * from st where klass = 'b' and exact_pending_recommending > 0),
scope as (
  select coalesce(o.print_id, c.print_id) print_id, o.print_id is not null in_original_80,
    c.print_id is not null in_current_b1,
    case when o.print_id is not null and c.print_id is not null then 'original_80_still_present'
      when o.print_id is not null then 'original_80_departed'
      else 'newly_added_exact_pending' end reconcile_class
  from orig80 o full join cur_b1 c on c.print_id = o.print_id),
lk as (
  select y.id cand_id,
    case when y.name_jp ~ '(ラメフォイル|海賊旗フォイル)' then 'foil'
      when trim(y.detected_rarity) ~ '^P-(C|UC|R|SR|SEC|L)$' then 'parallel'
      when trim(y.detected_rarity) in ('C', 'UC', 'R', 'SR', 'SEC', 'L') then
        case when y.name_jp like '%パラレル%' then 'parallel' else 'plain' end
      else 'unknown' end listing_kind,
    coalesce(y.name_jp ~ '(ラメフォイル|海賊旗フォイル)', false) title_foil_marker,
    coalesce(y.name_jp like '%パラレル%', false) title_parallel_marker,
    coalesce(y.name_jp ~ '(コミパラ|スーパーパラレル|漫画|手配書)', false) title_special_art_marker,
    (select count(*) from regexp_matches(coalesce(y.name_jp, ''), '\(', 'g')) title_label_count,
    y.image_url is not null image_present
  from yuyutei_candidates y),
pk as (
  select p.id print_id,
    case when p.treatment ~* '(foil|フォイル)' then 'foil'
      when p.official_rarity in ('SPカード', 'SP P', 'TR') then 'special'
      when p.official_asset_variant ~ '^(base|r[1-9][0-9]*)$' then 'plain'
      when p.official_asset_variant ~ '^p[1-9][0-9]*$' then 'parallel' else 'unknown' end print_kind
  from card_prints p),
lm as (
  select m.canonical_source_listing_identity listing, count(*) listing_mapping_rows,
    string_agg(m.id || ':' || coalesce(m.card_print_id::text, 'null') || ':' || m.review_status || ':'
      || case when m.is_active then 'active' else 'inactive' end, ' ' order by m.id) listing_mappings
  from source_card_mappings m
  where m.source_id = (select id from ys) and m.superseded_at is null and m.canonical_source_listing_identity is not null
  group by 1),
prop as (
  select scope.print_id, g.id group_id, g.source_candidate_id cand_id, a.id alternative_id, a.recommended,
    a.review_disposition, g.release_product_id group_release_product_id, g.resolver_version,
    g.resolution_reasons_json::jsonb reasons, g.evidence_summary_json::jsonb evidence,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id) alternatives,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id
      and x.recommended and x.review_disposition = 'pending') pending_recommended_alternatives,
    (select count(*) from jsonb_array_elements_text(g.resolution_reasons_json::jsonb) rr
      where rr in ('unique_listing_kind_resolves_one_release_sibling', 'retained_positive_unique_physical_artwork_review',
        'exactly_one_eligible_print_in_resolved_release')) rules_named,
    y.set_slug, y.product_id, y.detected_rarity, y.detected_card_code, y.price_jpy, y.availability,
    y.match_status, y.matched_card_print_id,
    lower(y.set_slug) || ':' || y.product_id listing,
    lk.listing_kind, lk.title_foil_marker, lk.title_parallel_marker, lk.title_special_art_marker, lk.title_label_count,
    lk.image_present, pk.print_kind
  from scope
  join source_mapping_proposal_alternatives a on a.card_print_id = scope.print_id
  join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  left join yuyutei_candidates y on y.id = g.source_candidate_id
  left join lk on lk.cand_id = y.id
  left join pk on pk.print_id = scope.print_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null
    and g.resolution_status = 'exact' and g.review_status = 'pending' and a.recommended),
gated as (
  select prop.*,
    lm.listing_mapping_rows, lm.listing_mappings,
    prop.rules_named = 1 rule_ok,
    prop.alternatives = 1 and prop.pending_recommended_alternatives = 1 single_pending_recommended_ok,
    prop.cand_id is not null and prop.match_status in ('print_matched', 'family_matched')
      and prop.match_status is not distinct from prop.evidence ->> 'candidate_match_status'
      and prop.matched_card_print_id is not distinct from (prop.evidence ->> 'candidate_matched_card_print_id')::int
      candidate_state_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.canonical_source_listing_identity = prop.listing and m.superseded_at is null
      and (m.review_status = 'rejected' or (m.card_print_id is not null and m.card_print_id <> prop.print_id)))
      listing_mapping_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.card_print_id = prop.print_id and m.is_active and m.superseded_at is null
      and m.canonical_source_listing_identity is distinct from prop.listing) print_unmapped_ok,
    case when prop.reasons @> '["exactly_one_eligible_print_in_resolved_release"]'::jsonb and prop.rules_named = 1
      then prop.listing_kind <> 'unknown' and prop.listing_kind = prop.print_kind
      else true end kind_gate_ok
  from prop left join lm on lm.listing = prop.listing),
surv as (
  select gated.*,
    (gated.rule_ok and gated.single_pending_recommended_ok and gated.candidate_state_ok and gated.listing_mapping_ok
      and gated.print_unmapped_ok and gated.kind_gate_ok) preliminary_sql_gates_pass
  from gated),
claims as (
  select surv.*,
    count(*) over (partition by surv.print_id) recommending_groups,
    count(*) filter (where surv.preliminary_sql_gates_pass) over (partition by surv.print_id) preliminary_surviving_claims
  from surv),
obs_latest as (
  select o.id observation_id, o.card_print_id print_id, s.name source_name, o.price_type, o.price_jpy, o.promotion_state,
    o.stock_status, o.observed_at, o.source_card_mapping_id,
    row_number() over (partition by o.card_print_id, o.source_id, o.price_type
      order by o.observed_at desc, o.id desc) rn
  from price_observations o join sources s on s.id = o.source_id
  where o.card_print_id in (select print_id from scope)),
yv as (
  select scope.print_id, l.observation_id, l.price_jpy, l.promotion_state, l.stock_status, l.observed_at,
    case when l.observation_id is null then 'no_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.promotion_state = 'sale' then 'sale_price'
      else 'eligible' end yuyu_eligibility
  from scope left join obs_latest l on l.print_id = scope.print_id and l.rn = 1
    and l.source_name = 'yuyutei' and l.price_type = 'sell'),
snk_sold as (
  select o.card_print_id print_id, count(*) sold_count,
    percentile_cont(0.5) within group (order by o.price_jpy) sold_median
  from price_observations o
  where o.source_id = (select id from ss) and o.price_type = 'sold'
    and o.observed_at >= now() - interval '30 days' and o.card_print_id in (select print_id from scope)
  group by 1),
snkv as (
  select scope.print_id, coalesce(sd.sold_count, 0) sold_count, l.observation_id floor_observation_id, l.price_jpy floor_price_jpy,
    case when l.observation_id is null then 'no_floor_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end floor_observation_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'eligible_transaction_median'
      when l.observation_id is null then 'insufficient_sold_and_no_floor'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end snkr_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'snkrdunk_sold_median'
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then 'snkrdunk_floor_fallback'
      else 'none' end snkr_selected_input_type,
    case when coalesce(sd.sold_count, 0) >= 3 then round(sd.sold_median::numeric)::int
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then l.price_jpy end snkr_selected_value_jpy,
    (coalesce(sd.sold_count, 0) < 3 and l.observation_id is not null
      and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000) snkr_floor_used
  from scope left join snk_sold sd on sd.print_id = scope.print_id
  left join obs_latest l on l.print_id = scope.print_id and l.rn = 1 and l.source_name = 'snkrdunk' and l.price_type = 'floor'),
calc as (
  select scope.print_id, yv.yuyu_eligibility, snkv.snkr_eligibility,
    (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null) yuyu_contributes,
    (snkv.snkr_selected_input_type <> 'none') snkr_contributes,
    yv.price_jpy yuyu_value_jpy, snkv.snkr_selected_value_jpy snkr_value_jpy, snkv.snkr_selected_input_type, snkv.snkr_floor_used,
    snkv.floor_observation_eligibility, snkv.sold_count,
    case when (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null)
        and (snkv.snkr_eligibility like 'eligible%' and snkv.snkr_selected_value_jpy is not null)
      then greatest(yv.price_jpy, snkv.snkr_selected_value_jpy) * 2 > least(yv.price_jpy, snkv.snkr_selected_value_jpy) * 3
      else false end sources_disagree_calc
  from scope join yv on yv.print_id = scope.print_id join snkv on snkv.print_id = scope.print_id),
calc2 as (
  select calc.*,
    case when yuyu_contributes and snkr_contributes then round((yuyu_value_jpy + snkr_value_jpy) / 2.0)::int
      when yuyu_contributes then yuyu_value_jpy when snkr_contributes then snkr_value_jpy end computed_index_value_jpy
  from calc),
calc3 as (
  select calc2.*,
    case when sources_disagree_calc then null else computed_index_value_jpy end computed_shown_value_jpy
  from calc2),
snap as (
  select distinct on (m.card_print_id) m.card_print_id print_id, m.snapshot_date, m.index_value_jpy, m.source_count,
    m.source_price_range_low_jpy lo, m.source_price_range_high_jpy hi
  from market_index_snapshots m where m.card_print_id in (select print_id from scope)
  order by m.card_print_id, m.snapshot_date desc, m.id desc),
sview as (
  select scope.print_id, scope.in_original_80, scope.in_current_b1, scope.reconcile_class,
    st.current_bucket, st.klass, st.release_code, st.code, st.variant
  from scope left join st on st.print_id = scope.print_id),
codes as (select distinct st.code_n from scope join st on st.print_id = scope.print_id where st.code_n is not null),
cc as (
  select y.id candidate_id, y.set_slug listing_category_slug, y.detected_card_code, y.detected_rarity, lk.listing_kind,
    lk.title_foil_marker, lk.title_parallel_marker, lk.title_special_art_marker, lk.title_label_count, lk.image_present,
    y.price_jpy, y.availability, y.match_status, y.matched_card_print_id,
    upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    lower(y.set_slug) || ':' || y.product_id listing,
    pg.resolution_status current_group_resolution, pg.review_status current_group_review
  from yuyutei_candidates y
  left join lk on lk.cand_id = y.id
  left join (select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
    from source_mapping_proposal_groups g
    where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null
    order by g.source_candidate_id, g.id desc) pg on pg.cand_id = y.id
  where y.detected_card_code is not null)
select cc.candidate_id, cc.listing_category_slug, cc.detected_card_code, cc.detected_rarity, cc.listing_kind,
  cc.title_foil_marker, cc.title_parallel_marker, cc.title_special_art_marker, cc.title_label_count,
  cc.image_present candidate_image_present, cc.price_jpy, cc.availability,
  cc.match_status, cc.matched_card_print_id,
  cc.slug_n = any (select st.release_n from scope join st on st.print_id = scope.print_id where st.code_n = cc.code_n)
    same_category_as_a_coded_scope_print,
  (select string_agg(st.print_id::text, ' ' order by st.print_id) from scope join st on st.print_id = scope.print_id
    where st.code_n = cc.code_n) scope_prints_same_code,
  ml.listing is not null listing_approved_mapped,
  (select string_agg(m.id || ':' || coalesce(m.card_print_id::text, 'null') || ':' || m.review_status, ' ' order by m.id)
    from source_card_mappings m
    where m.source_id = (select id from ys) and m.superseded_at is null
      and m.canonical_source_listing_identity = cc.listing) listing_mapping_prints,
  cc.current_group_resolution, cc.current_group_review,
  (select string_agg(c.print_id || ':' || c.group_id, ' ' order by c.group_id) from claims c where c.cand_id = cc.candidate_id)
    recommends_scope_prints,
  count(*) over () rows_total, count(*) over () > 499 would_exceed_limit
from cc
left join ml on ml.listing = cc.listing
where cc.code_n in (select code_n from codes)
order by cc.code_n, cc.slug_n, cc.candidate_id
limit 499;

-- b1_price_observations
with ys as (select id from sources where name = 'yuyutei'),
ss as (select id from sources where name = 'snkrdunk'),
orig80(print_id) as (values (6973), (6979), (6988), (6993), (6996), (7004), (7010), (7017), (7022), (7032), (7034), (7035), (7036), (7037), (7192), (7193), (7194), (7195), (7196), (7197), (7198), (7226), (7227), (7228), (7229), (7230), (7231), (7232), (7233), (7252), (7253), (7254), (7255), (7256), (7261), (7264), (7265), (7266), (7267), (7268), (7269), (7271), (7272), (7562), (7564), (7565), (7595), (7596), (7597), (7598), (7599), (7600), (7601), (7602), (7603), (7604), (7605), (7606), (7607), (7608), (7609), (7610), (7611), (7612), (7613), (7614), (7615), (7616), (7617), (7618), (7619), (7620), (7621), (7622), (7623), (7624), (7625), (7626), (7627), (7628)),
pr as (
  select p.id print_id, p.release_product_id, p.canonical_card_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant, p.official_rarity, p.treatment, p.language,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id,
    upper(replace(replace(replace(rp.official_code, '-', ''), '_', ''), ' ', '')) release_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  left join release_products rp on rp.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
ym as (
  select m.card_print_id print_id,
    bool_or(m.is_active and m.superseded_at is null and m.review_status = 'approved') eligible,
    string_agg(distinct case when m.superseded_at is not null then 'superseded' when not m.is_active then 'inactive'
      when m.review_status <> 'approved' then m.review_status end, ',') other_states
  from source_card_mappings m where m.source_id = (select id from ys) and m.card_print_id is not null group by 1),
yf as (
  select m.card_print_id print_id,
    bool_or(ps.availability = 'listed' and ps.last_valid_price_observed_at >= now() - interval '24 hours') fresh
  from source_card_mappings m
  left join freshness_work w on w.source_card_mapping_id = m.id and w.kind = 'refresh'
  left join freshness_price_states ps on ps.work_id = w.id and ps.price_category = 'raw'
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null and m.review_status = 'approved'
    and m.card_print_id is not null
  group by 1),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped, coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null group by 1),
cls as (
  select pr.*,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
st as (
  select cls.*,
    case
      when cls.klass <> 'b' then 'not_class_b:' || cls.klass
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end current_bucket
  from cls),
cur_b1 as (select * from st where klass = 'b' and exact_pending_recommending > 0),
scope as (
  select coalesce(o.print_id, c.print_id) print_id, o.print_id is not null in_original_80,
    c.print_id is not null in_current_b1,
    case when o.print_id is not null and c.print_id is not null then 'original_80_still_present'
      when o.print_id is not null then 'original_80_departed'
      else 'newly_added_exact_pending' end reconcile_class
  from orig80 o full join cur_b1 c on c.print_id = o.print_id),
lk as (
  select y.id cand_id,
    case when y.name_jp ~ '(ラメフォイル|海賊旗フォイル)' then 'foil'
      when trim(y.detected_rarity) ~ '^P-(C|UC|R|SR|SEC|L)$' then 'parallel'
      when trim(y.detected_rarity) in ('C', 'UC', 'R', 'SR', 'SEC', 'L') then
        case when y.name_jp like '%パラレル%' then 'parallel' else 'plain' end
      else 'unknown' end listing_kind,
    coalesce(y.name_jp ~ '(ラメフォイル|海賊旗フォイル)', false) title_foil_marker,
    coalesce(y.name_jp like '%パラレル%', false) title_parallel_marker,
    coalesce(y.name_jp ~ '(コミパラ|スーパーパラレル|漫画|手配書)', false) title_special_art_marker,
    (select count(*) from regexp_matches(coalesce(y.name_jp, ''), '\(', 'g')) title_label_count,
    y.image_url is not null image_present
  from yuyutei_candidates y),
pk as (
  select p.id print_id,
    case when p.treatment ~* '(foil|フォイル)' then 'foil'
      when p.official_rarity in ('SPカード', 'SP P', 'TR') then 'special'
      when p.official_asset_variant ~ '^(base|r[1-9][0-9]*)$' then 'plain'
      when p.official_asset_variant ~ '^p[1-9][0-9]*$' then 'parallel' else 'unknown' end print_kind
  from card_prints p),
lm as (
  select m.canonical_source_listing_identity listing, count(*) listing_mapping_rows,
    string_agg(m.id || ':' || coalesce(m.card_print_id::text, 'null') || ':' || m.review_status || ':'
      || case when m.is_active then 'active' else 'inactive' end, ' ' order by m.id) listing_mappings
  from source_card_mappings m
  where m.source_id = (select id from ys) and m.superseded_at is null and m.canonical_source_listing_identity is not null
  group by 1),
prop as (
  select scope.print_id, g.id group_id, g.source_candidate_id cand_id, a.id alternative_id, a.recommended,
    a.review_disposition, g.release_product_id group_release_product_id, g.resolver_version,
    g.resolution_reasons_json::jsonb reasons, g.evidence_summary_json::jsonb evidence,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id) alternatives,
    (select count(*) from source_mapping_proposal_alternatives x where x.proposal_group_id = g.id
      and x.recommended and x.review_disposition = 'pending') pending_recommended_alternatives,
    (select count(*) from jsonb_array_elements_text(g.resolution_reasons_json::jsonb) rr
      where rr in ('unique_listing_kind_resolves_one_release_sibling', 'retained_positive_unique_physical_artwork_review',
        'exactly_one_eligible_print_in_resolved_release')) rules_named,
    y.set_slug, y.product_id, y.detected_rarity, y.detected_card_code, y.price_jpy, y.availability,
    y.match_status, y.matched_card_print_id,
    lower(y.set_slug) || ':' || y.product_id listing,
    lk.listing_kind, lk.title_foil_marker, lk.title_parallel_marker, lk.title_special_art_marker, lk.title_label_count,
    lk.image_present, pk.print_kind
  from scope
  join source_mapping_proposal_alternatives a on a.card_print_id = scope.print_id
  join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  left join yuyutei_candidates y on y.id = g.source_candidate_id
  left join lk on lk.cand_id = y.id
  left join pk on pk.print_id = scope.print_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys) and g.superseded_at is null
    and g.resolution_status = 'exact' and g.review_status = 'pending' and a.recommended),
gated as (
  select prop.*,
    lm.listing_mapping_rows, lm.listing_mappings,
    prop.rules_named = 1 rule_ok,
    prop.alternatives = 1 and prop.pending_recommended_alternatives = 1 single_pending_recommended_ok,
    prop.cand_id is not null and prop.match_status in ('print_matched', 'family_matched')
      and prop.match_status is not distinct from prop.evidence ->> 'candidate_match_status'
      and prop.matched_card_print_id is not distinct from (prop.evidence ->> 'candidate_matched_card_print_id')::int
      candidate_state_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.canonical_source_listing_identity = prop.listing and m.superseded_at is null
      and (m.review_status = 'rejected' or (m.card_print_id is not null and m.card_print_id <> prop.print_id)))
      listing_mapping_ok,
    not exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.card_print_id = prop.print_id and m.is_active and m.superseded_at is null
      and m.canonical_source_listing_identity is distinct from prop.listing) print_unmapped_ok,
    case when prop.reasons @> '["exactly_one_eligible_print_in_resolved_release"]'::jsonb and prop.rules_named = 1
      then prop.listing_kind <> 'unknown' and prop.listing_kind = prop.print_kind
      else true end kind_gate_ok
  from prop left join lm on lm.listing = prop.listing),
surv as (
  select gated.*,
    (gated.rule_ok and gated.single_pending_recommended_ok and gated.candidate_state_ok and gated.listing_mapping_ok
      and gated.print_unmapped_ok and gated.kind_gate_ok) preliminary_sql_gates_pass
  from gated),
claims as (
  select surv.*,
    count(*) over (partition by surv.print_id) recommending_groups,
    count(*) filter (where surv.preliminary_sql_gates_pass) over (partition by surv.print_id) preliminary_surviving_claims
  from surv),
obs_latest as (
  select o.id observation_id, o.card_print_id print_id, s.name source_name, o.price_type, o.price_jpy, o.promotion_state,
    o.stock_status, o.observed_at, o.source_card_mapping_id,
    row_number() over (partition by o.card_print_id, o.source_id, o.price_type
      order by o.observed_at desc, o.id desc) rn
  from price_observations o join sources s on s.id = o.source_id
  where o.card_print_id in (select print_id from scope)),
yv as (
  select scope.print_id, l.observation_id, l.price_jpy, l.promotion_state, l.stock_status, l.observed_at,
    case when l.observation_id is null then 'no_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.promotion_state = 'sale' then 'sale_price'
      else 'eligible' end yuyu_eligibility
  from scope left join obs_latest l on l.print_id = scope.print_id and l.rn = 1
    and l.source_name = 'yuyutei' and l.price_type = 'sell'),
snk_sold as (
  select o.card_print_id print_id, count(*) sold_count,
    percentile_cont(0.5) within group (order by o.price_jpy) sold_median
  from price_observations o
  where o.source_id = (select id from ss) and o.price_type = 'sold'
    and o.observed_at >= now() - interval '30 days' and o.card_print_id in (select print_id from scope)
  group by 1),
snkv as (
  select scope.print_id, coalesce(sd.sold_count, 0) sold_count, l.observation_id floor_observation_id, l.price_jpy floor_price_jpy,
    case when l.observation_id is null then 'no_floor_observation'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end floor_observation_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'eligible_transaction_median'
      when l.observation_id is null then 'insufficient_sold_and_no_floor'
      when l.observed_at < now() - interval '7 days' then 'stale'
      when l.price_jpy = 1000 then 'platform_floor'
      when l.price_jpy < 1000 then 'below_platform_minimum'
      else 'eligible_listing_floor' end snkr_eligibility,
    case when coalesce(sd.sold_count, 0) >= 3 then 'snkrdunk_sold_median'
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then 'snkrdunk_floor_fallback'
      else 'none' end snkr_selected_input_type,
    case when coalesce(sd.sold_count, 0) >= 3 then round(sd.sold_median::numeric)::int
      when l.observation_id is not null and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000
        then l.price_jpy end snkr_selected_value_jpy,
    (coalesce(sd.sold_count, 0) < 3 and l.observation_id is not null
      and l.observed_at >= now() - interval '7 days' and l.price_jpy > 1000) snkr_floor_used
  from scope left join snk_sold sd on sd.print_id = scope.print_id
  left join obs_latest l on l.print_id = scope.print_id and l.rn = 1 and l.source_name = 'snkrdunk' and l.price_type = 'floor'),
calc as (
  select scope.print_id, yv.yuyu_eligibility, snkv.snkr_eligibility,
    (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null) yuyu_contributes,
    (snkv.snkr_selected_input_type <> 'none') snkr_contributes,
    yv.price_jpy yuyu_value_jpy, snkv.snkr_selected_value_jpy snkr_value_jpy, snkv.snkr_selected_input_type, snkv.snkr_floor_used,
    snkv.floor_observation_eligibility, snkv.sold_count,
    case when (yv.yuyu_eligibility = 'eligible' and yv.price_jpy is not null)
        and (snkv.snkr_eligibility like 'eligible%' and snkv.snkr_selected_value_jpy is not null)
      then greatest(yv.price_jpy, snkv.snkr_selected_value_jpy) * 2 > least(yv.price_jpy, snkv.snkr_selected_value_jpy) * 3
      else false end sources_disagree_calc
  from scope join yv on yv.print_id = scope.print_id join snkv on snkv.print_id = scope.print_id),
calc2 as (
  select calc.*,
    case when yuyu_contributes and snkr_contributes then round((yuyu_value_jpy + snkr_value_jpy) / 2.0)::int
      when yuyu_contributes then yuyu_value_jpy when snkr_contributes then snkr_value_jpy end computed_index_value_jpy
  from calc),
calc3 as (
  select calc2.*,
    case when sources_disagree_calc then null else computed_index_value_jpy end computed_shown_value_jpy
  from calc2),
snap as (
  select distinct on (m.card_print_id) m.card_print_id print_id, m.snapshot_date, m.index_value_jpy, m.source_count,
    m.source_price_range_low_jpy lo, m.source_price_range_high_jpy hi
  from market_index_snapshots m where m.card_print_id in (select print_id from scope)
  order by m.card_print_id, m.snapshot_date desc, m.id desc),
sview as (
  select scope.print_id, scope.in_original_80, scope.in_current_b1, scope.reconcile_class,
    st.current_bucket, st.klass, st.release_code, st.code, st.variant
  from scope left join st on st.print_id = scope.print_id)
select s.print_id, s.reconcile_class, st.release_code, st.code, st.variant,
  l.observation_id, l.source_name, l.price_type, l.price_jpy raw_observation_price_jpy, l.promotion_state, l.stock_status,
  l.observed_at, l.source_card_mapping_id,
  case when l.observation_id is null then 'no_observation'
    when l.source_name = 'yuyutei' and l.price_type = 'sell' then c3.yuyu_eligibility
    when l.source_name = 'snkrdunk' and l.price_type = 'floor' then c3.floor_observation_eligibility
    when l.source_name = 'yuyutei' and l.price_type = 'buy' then 'auxiliary_only'
    when l.source_name = 'snkrdunk' and l.price_type = 'sold' then 'sold_sample_input_only'
    else 'not_an_index_input_at_latest' end source_eligibility_at_latest,
  case when l.source_name = 'yuyutei' and l.price_type = 'sell' then c3.yuyu_contributes
    when l.source_name = 'snkrdunk' and l.price_type = 'floor' then c3.snkr_floor_used
    when l.source_name = 'snkrdunk' and l.price_type = 'sold' then c3.snkr_selected_input_type = 'snkrdunk_sold_median'
    else false end contributes_to_source_value,
  c3.snkr_selected_input_type snkrdunk_selected_input_type,
  c3.sold_count snkrdunk_sold_sample_size,
  c3.snkr_value_jpy snkrdunk_selected_value_jpy,
  c3.snkr_floor_used snkrdunk_floor_used,
  c3.floor_observation_eligibility snkrdunk_floor_observation_eligibility,
  c3.computed_shown_value_jpy current_computed_shown_value_jpy,
  snap.snapshot_date historical_stored_snapshot_date,
  snap.index_value_jpy historical_stored_snapshot_index_value_jpy,
  count(*) over () rows_total, count(*) over () > 499 would_exceed_limit
from sview s
left join st on st.print_id = s.print_id
left join obs_latest l on l.print_id = s.print_id and l.rn = 1
left join calc3 c3 on c3.print_id = s.print_id
left join snap on snap.print_id = s.print_id
order by s.print_id, l.source_name nulls last, l.price_type nulls last, l.observation_id nulls last
limit 499;
