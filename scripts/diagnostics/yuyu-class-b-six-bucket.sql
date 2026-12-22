-- Fleet-wide Yuyu-Tei class B six-bucket diagnostic, read-only. DRAFT ONLY. Revision 2.
-- Population: active verified card_prints, as yuyu-coverage-gap.sql.
-- Class rules copied from yuyu-coverage-gap.sql: fresh = eligible Yuyu-Tei mapping
-- (active, current, approved) with a listed raw price in the last 24 h; c = eligible
-- mapping without a fresh price; b = no eligible mapping and either a same-release
-- Yuyu-Tei candidate for the code not under an approved mapping, or a non-approved
-- Yuyu-Tei mapping on the print, or the code listed only in another category;
-- d_est = same-release candidates all mapped to sibling prints; a = no candidate
-- carries the code. Codes, slugs and release codes compare after removing '-', '_'
-- and spaces.
-- Uncoded releases (release_products.official_code null, or no release product) have no
-- expected Yuyu-Tei category, so a candidate for their code is an unknown release match,
-- never an other-category candidate. release_match labels each print: unknown_release_match,
-- same_release_unmapped_candidate, same_release_candidates_all_mapped, other_category_only
-- or no_code_candidate. The coverage-gap subclass label b_code_listed_only_in_other_category
-- is renamed b_unknown_release_match for uncoded prints; class membership is unchanged.
-- Six buckets (t1626u item 3), mutually exclusive, first match in this order:
-- b1_exact_pending (a current exact pending Yuyu-Tei proposal group recommends the print),
-- b2_ambiguous_identity (a current ambiguous pending group names the print),
-- b3_capture_intent (a pending Yuyu-Tei discovery intent on a same-release unmapped
-- candidate for the code; never for uncoded prints, whose release match is unknown),
-- b4_non_approved_mapping (a non-approved, inactive or superseded Yuyu-Tei mapping on the
-- print), b5_other_category_candidate (coded prints only: candidates for the code exist
-- only in another category), b6_unresolved (none of the above). Uncoded prints that reach
-- b6 are split out as b6_unresolved_unknown_release_match in the by-release-match counts.
-- Independent flag counts (a print can carry several) are reported beside the buckets.
-- Family Deck Set: uncoded product, release_products.source_series_id 550701 or id 232;
-- family_deck_check shows whether the two identifiers agree.
-- Baseline: 1,070 class B prints in run 50709515173 (2026-12-21 09:45 MYT).

-- class_totals
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select count(*) verified_prints,
  count(*) filter (where klass = 'fresh') fresh,
  count(*) filter (where klass = 'a') a,
  count(*) filter (where klass = 'b') b,
  count(*) filter (where klass = 'c') c,
  count(*) filter (where klass = 'd_est') d_est,
  count(*) filter (where klass <> 'fresh') yuyu_gap,
  count(*) filter (where mapped) yuyu_eligible_mapped,
  1070 baseline_b_50709515173,
  count(*) filter (where klass = 'b') - 1070 b_drift_from_baseline,
  count(*) filter (where klass = 'b' and variant_kind = 'base') b_base,
  count(*) filter (where klass = 'b' and variant_kind <> 'base') b_not_base,
  count(*) filter (where klass = 'b' and release_code is null) b_uncoded_unknown_release_match,
  count(*) filter (where klass = 'b' and release_code is not null) b_coded
from cls;

-- bucket_totals
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b'),
buckets(ord, bucket) as (values (1, 'b1_exact_pending'), (2, 'b2_ambiguous_identity'), (3, 'b3_capture_intent'),
  (4, 'b4_non_approved_mapping'), (5, 'b5_other_category_candidate'), (6, 'b6_unresolved'), (7, 'total_class_b'))
select b.bucket,
  count(bk.print_id) prints,
  count(bk.print_id) filter (where bk.variant_kind = 'base') base_prints,
  count(bk.print_id) filter (where bk.variant_kind <> 'base') not_base_prints,
  count(bk.print_id) filter (where bk.release_code is not null) coded_prints,
  count(bk.print_id) filter (where bk.release_code is null) uncoded_prints,
  count(distinct bk.release_product_id) release_products,
  count(bk.print_id) filter (where bk.release_match = 'unknown_release_match') match_unknown_release,
  count(bk.print_id) filter (where bk.release_match = 'same_release_unmapped_candidate') match_same_release_unmapped,
  count(bk.print_id) filter (where bk.release_match = 'same_release_candidates_all_mapped') match_same_release_all_mapped,
  count(bk.print_id) filter (where bk.release_match = 'other_category_only') match_other_category_only,
  count(bk.print_id) filter (where bk.release_match = 'no_code_candidate') match_no_code_candidate,
  count(bk.print_id) filter (where bk.exact_pending_recommending > 0) flag_exact_pending_recommending,
  count(bk.print_id) filter (where bk.exact_pending_naming > 0) flag_exact_pending_naming,
  count(bk.print_id) filter (where bk.ambiguous_pending_naming > 0) flag_ambiguous_pending_naming,
  count(bk.print_id) filter (where bk.ambiguous_naming > 0) flag_ambiguous_naming,
  count(bk.print_id) filter (where bk.other_pending_naming > 0) flag_other_pending_naming,
  count(bk.print_id) filter (where bk.release_intent_pending > 0) flag_release_capture_intent_pending,
  count(bk.print_id) filter (where bk.intent_states is not null) flag_release_capture_intent_any_state,
  count(bk.print_id) filter (where bk.code_intent_pending > 0) flag_code_capture_intent_pending,
  count(bk.print_id) filter (where bk.code_intent_states is not null) flag_code_capture_intent_any_state,
  count(bk.print_id) filter (where bk.other_states is not null) flag_non_approved_mapping,
  count(bk.print_id) filter (where bk.release_code is not null and bk.cands_code > 0 and bk.cands_release = 0) flag_other_category_only_coded,
  count(bk.print_id) filter (where bk.groups_naming = 0) flag_no_proposal_group_names_print,
  case when b.ord = 7 then count(bk.print_id) - 1070 end total_drift_from_baseline_1070
from buckets b
left join bk on b.ord = 7 or bk.bucket = b.bucket
group by b.ord, b.bucket
order by b.ord;

-- bucket_by_release_group
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select bk.release_group, bk.bucket,
  count(*) prints,
  count(*) filter (where bk.variant_kind = 'base') base_prints,
  count(*) filter (where bk.variant_kind <> 'base') not_base_prints,
  count(*) filter (where bk.release_match = 'unknown_release_match') match_unknown_release,
  count(distinct bk.release_product_id) release_products,
  string_agg(distinct coalesce(bk.release_code, 'NULL'), ' ' order by coalesce(bk.release_code, 'NULL')) release_codes,
  string_agg(distinct bk.family_deck_check, ' ') family_deck_checks
from bk
group by rollup (bk.release_group, bk.bucket)
order by bk.release_group nulls last, bk.bucket nulls last;

-- release_detail
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select coalesce(bk.release_product_id::text, 'none') release_product_id,
  coalesce(bk.release_code, 'NULL') release_code,
  min(bk.release_group) release_group,
  min(bk.source_series_id) source_series_id,
  min(bk.release_name) release_name,
  min(bk.family_deck_check) family_deck_check,
  min(bk.release_match) release_match_min, max(bk.release_match) release_match_max,
  count(*) class_b_prints,
  count(*) filter (where bk.bucket = 'b1_exact_pending') b1_exact_pending,
  count(*) filter (where bk.bucket = 'b2_ambiguous_identity') b2_ambiguous_identity,
  count(*) filter (where bk.bucket = 'b3_capture_intent') b3_capture_intent,
  count(*) filter (where bk.bucket = 'b4_non_approved_mapping') b4_non_approved_mapping,
  count(*) filter (where bk.bucket = 'b5_other_category_candidate') b5_other_category_candidate,
  count(*) filter (where bk.bucket = 'b6_unresolved') b6_unresolved,
  count(*) filter (where bk.bucket = 'b1_exact_pending') + count(*) filter (where bk.bucket = 'b2_ambiguous_identity')
    + count(*) filter (where bk.bucket = 'b3_capture_intent') + count(*) filter (where bk.bucket = 'b4_non_approved_mapping')
    + count(*) filter (where bk.bucket = 'b5_other_category_candidate') + count(*) filter (where bk.bucket = 'b6_unresolved')
    - count(*) bucket_sum_minus_class_b,
  count(*) over () release_rows_total
from bk
group by bk.release_product_id, bk.release_code
order by class_b_prints desc, release_code, release_product_id
limit 499;

-- detail_partition_totals
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select p.partition,
  case when p.partition = 'release_detail_rows'
    then count(distinct coalesce(bk.release_product_id::text, 'none') || '|' || coalesce(bk.release_code, 'NULL'))
    else count(bk.print_id) end rows_before_limit,
  499 detail_limit,
  case when p.partition = 'release_detail_rows'
    then count(distinct coalesce(bk.release_product_id::text, 'none') || '|' || coalesce(bk.release_code, 'NULL'))
    else count(bk.print_id) end > 499 would_exceed_limit,
  count(bk.print_id) filter (where bk.bucket = 'b1_exact_pending') b1_exact_pending,
  count(bk.print_id) filter (where bk.bucket = 'b2_ambiguous_identity') b2_ambiguous_identity,
  count(bk.print_id) filter (where bk.bucket = 'b3_capture_intent') b3_capture_intent,
  count(bk.print_id) filter (where bk.bucket = 'b4_non_approved_mapping') b4_non_approved_mapping,
  count(bk.print_id) filter (where bk.bucket = 'b5_other_category_candidate') b5_other_category_candidate,
  count(bk.print_id) filter (where bk.bucket = 'b6_unresolved') b6_unresolved,
  count(bk.print_id) filter (where bk.release_match = 'unknown_release_match') match_unknown_release
from (values (1, 'detail_null_release'), (2, 'detail_prb01'), (3, 'detail_prb02'), (4, 'detail_coded_other'),
  (5, 'release_detail_rows'), (6, 'all_class_b')) p(ord, partition)
left join bk on
  (p.partition = 'detail_null_release' and bk.release_code is null)
  or (p.partition = 'detail_prb01' and bk.release_n = 'PRB01')
  or (p.partition = 'detail_prb02' and bk.release_n = 'PRB02')
  or (p.partition = 'detail_coded_other' and bk.release_code is not null and bk.release_n not in ('PRB01', 'PRB02'))
  or p.partition = 'all_class_b'
  or p.partition = 'release_detail_rows'
group by p.ord, p.partition
order by p.ord;

-- detail_null_release
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select bk.release_group, coalesce(bk.release_code, 'NULL') release_code, bk.release_product_id,
  bk.source_series_id, bk.family_deck_check,
  bk.print_id, bk.code, bk.variant, bk.variant_kind, bk.bucket, bk.release_match, bk.subclass,
  bk.exact_pending_recommending, bk.exact_pending_naming, bk.ambiguous_pending_naming, bk.ambiguous_naming,
  bk.other_pending_naming, bk.groups_naming, bk.alt_states,
  bk.release_intent_pending, bk.intent_states, bk.code_intent_pending, bk.code_intent_states,
  bk.other_states non_approved_mapping_states,
  bk.cands_code, bk.cands_release, bk.cands_release_unmapped, bk.cands_other_category, bk.other_category_slugs,
  bk.unmapped_proposals,
  count(*) over () detail_rows_total
from bk
where bk.release_code is null
order by bk.release_group, bk.release_code, bk.code, bk.variant, bk.print_id
limit 499;

-- detail_prb01
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select bk.release_group, coalesce(bk.release_code, 'NULL') release_code, bk.release_product_id,
  bk.source_series_id, bk.family_deck_check,
  bk.print_id, bk.code, bk.variant, bk.variant_kind, bk.bucket, bk.release_match, bk.subclass,
  bk.exact_pending_recommending, bk.exact_pending_naming, bk.ambiguous_pending_naming, bk.ambiguous_naming,
  bk.other_pending_naming, bk.groups_naming, bk.alt_states,
  bk.release_intent_pending, bk.intent_states, bk.code_intent_pending, bk.code_intent_states,
  bk.other_states non_approved_mapping_states,
  bk.cands_code, bk.cands_release, bk.cands_release_unmapped, bk.cands_other_category, bk.other_category_slugs,
  bk.unmapped_proposals,
  count(*) over () detail_rows_total
from bk
where bk.release_n = 'PRB01'
order by bk.release_group, bk.release_code, bk.code, bk.variant, bk.print_id
limit 499;

-- detail_prb02
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select bk.release_group, coalesce(bk.release_code, 'NULL') release_code, bk.release_product_id,
  bk.source_series_id, bk.family_deck_check,
  bk.print_id, bk.code, bk.variant, bk.variant_kind, bk.bucket, bk.release_match, bk.subclass,
  bk.exact_pending_recommending, bk.exact_pending_naming, bk.ambiguous_pending_naming, bk.ambiguous_naming,
  bk.other_pending_naming, bk.groups_naming, bk.alt_states,
  bk.release_intent_pending, bk.intent_states, bk.code_intent_pending, bk.code_intent_states,
  bk.other_states non_approved_mapping_states,
  bk.cands_code, bk.cands_release, bk.cands_release_unmapped, bk.cands_other_category, bk.other_category_slugs,
  bk.unmapped_proposals,
  count(*) over () detail_rows_total
from bk
where bk.release_n = 'PRB02'
order by bk.release_group, bk.release_code, bk.code, bk.variant, bk.print_id
limit 499;

-- detail_coded_other
with ys as (select id from sources where name = 'yuyutei'),
pr as (
  select p.id print_id, p.release_product_id, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    case when p.official_asset_variant = 'base' then 'base' when p.official_asset_variant like 'p%' then 'parallel'
      when p.official_asset_variant like 'r%' then 'reprint' else 'unknown' end variant_kind,
    rp.official_code release_code, rp.source_series_id, rp.display_name release_name,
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
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key, string_agg(distinct w.state, ',') intent_state,
    count(*) filter (where w.state = 'pending') intent_pending
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys) and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(pg.resolution_status, 'none') || '/' || coalesce(pg.review_status, '-') proposal, iw.intent_state,
    coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join pg on pg.cand_id = y.id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id, count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    string_agg(distinct yc.proposal, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) unmapped_proposals,
    string_agg(distinct yc.intent_state, ',') filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) intent_states,
    coalesce(sum(yc.intent_pending) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped), 0) release_intent_pending,
    coalesce(sum(yc.intent_pending), 0) code_intent_pending,
    string_agg(distinct yc.intent_state, ',') code_intent_states
  from pr join yc on yc.code_n = pr.code_n group by 1),
pa as (
  select a.card_print_id print_id,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending'
      and a.recommended) exact_pending_recommending,
    count(distinct g.id) filter (where g.resolution_status = 'exact' and g.review_status = 'pending') exact_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous' and g.review_status = 'pending') ambiguous_pending_naming,
    count(distinct g.id) filter (where g.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct g.id) filter (where g.review_status = 'pending'
      and g.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct g.id) groups_naming,
    string_agg(distinct g.resolution_status || '/' || g.review_status || case when a.recommended then '/rec' else '' end, ',') alt_states
  from source_mapping_proposal_alternatives a join source_mapping_proposal_groups g on g.id = a.proposal_group_id
  where g.source_candidate_type = 'yuyutei_candidate' and g.superseded_at is null group by 1),
cls as (
  select pr.print_id, pr.release_product_id, pr.code, pr.code_n, pr.variant, pr.variant_kind,
    pr.release_code, pr.release_n, pr.source_series_id, pr.release_name,
    coalesce(ym.eligible, false) mapped, ym.other_states, coalesce(yf.fresh, false) fresh,
    coalesce(pc.cands_code, 0) cands_code, coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs, pc.unmapped_proposals, pc.intent_states,
    coalesce(pc.release_intent_pending, 0) release_intent_pending,
    coalesce(pc.code_intent_pending, 0) code_intent_pending, pc.code_intent_states,
    coalesce(pa.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pa.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pa.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pa.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pa.other_pending_naming, 0) other_pending_naming,
    coalesce(pa.groups_naming, 0) groups_naming, pa.alt_states,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 or ym.other_states is not null then 'b'
      when coalesce(pc.cands_release, 0) > 0 then 'd_est'
      when coalesce(pc.cands_code, 0) > 0 then 'b'
      else 'a' end klass,
    case
      when coalesce(yf.fresh, false) then 'fresh'
      when coalesce(ym.eligible, false) then 'c'
      when coalesce(pc.cands_release_unmapped, 0) > 0 then
        case when pc.intent_states is not null then 'b_capture_intent'
          else 'b_proposal:' || coalesce(pc.unmapped_proposals, 'none') end
      when ym.other_states is not null then 'b_mapping:' || ym.other_states
      when coalesce(pc.cands_release, 0) > 0 then 'd_release_listings_all_mapped_to_siblings'
      when coalesce(pc.cands_code, 0) > 0 and pr.release_code is null then 'b_unknown_release_match'
      when coalesce(pc.cands_code, 0) > 0 then 'b_code_listed_only_in_other_category'
      when pr.release_n is null then 'a_release_uncoded'
      else 'a_other' end subclass
  from pr left join ym using (print_id) left join yf using (print_id) left join pc using (print_id)
  left join pa using (print_id)),
bk as (
  select cls.*,
    case
      when cls.release_code is null then 'unknown_release_match'
      when cls.cands_release_unmapped > 0 then 'same_release_unmapped_candidate'
      when cls.cands_release > 0 then 'same_release_candidates_all_mapped'
      when cls.cands_code > 0 then 'other_category_only'
      else 'no_code_candidate' end release_match,
    case
      when cls.release_code is not null then 'coded'
      when cls.source_series_id = '550701' and cls.release_product_id = 232 then 'family_deck_series_and_id'
      when cls.source_series_id = '550701' then 'family_deck_series_only'
      when cls.release_product_id = 232 then 'family_deck_id_only'
      else 'uncoded_other' end family_deck_check,
    case
      when cls.release_code is null and (cls.source_series_id = '550701' or cls.release_product_id = 232) then 'NULL_family_deck_set'
      when cls.release_code is null and cls.release_product_id is null then 'no_release_product'
      when cls.release_code is null then 'NULL_other'
      when cls.release_n = 'PRB01' then 'PRB-01'
      when cls.release_n = 'PRB02' then 'PRB-02'
      when cls.release_n in ('ST37', 'ST38') then 'ST-37_ST-38'
      when cls.release_n like 'ST%' then 'ST-other'
      when cls.release_n like 'OP%' then 'OP'
      when cls.release_n like 'EB%' then 'EB'
      else 'other_coded' end release_group,
    case
      when cls.exact_pending_recommending > 0 then 'b1_exact_pending'
      when cls.ambiguous_pending_naming > 0 then 'b2_ambiguous_identity'
      when cls.release_intent_pending > 0 then 'b3_capture_intent'
      when cls.other_states is not null then 'b4_non_approved_mapping'
      when cls.release_code is not null and cls.cands_code > 0 and cls.cands_release = 0 then 'b5_other_category_candidate'
      else 'b6_unresolved' end bucket
  from cls where cls.klass = 'b')
select bk.release_group, coalesce(bk.release_code, 'NULL') release_code, bk.release_product_id,
  bk.source_series_id, bk.family_deck_check,
  bk.print_id, bk.code, bk.variant, bk.variant_kind, bk.bucket, bk.release_match, bk.subclass,
  bk.exact_pending_recommending, bk.exact_pending_naming, bk.ambiguous_pending_naming, bk.ambiguous_naming,
  bk.other_pending_naming, bk.groups_naming, bk.alt_states,
  bk.release_intent_pending, bk.intent_states, bk.code_intent_pending, bk.code_intent_states,
  bk.other_states non_approved_mapping_states,
  bk.cands_code, bk.cands_release, bk.cands_release_unmapped, bk.cands_other_category, bk.other_category_slugs,
  bk.unmapped_proposals,
  count(*) over () detail_rows_total
from bk
where bk.release_code is not null and bk.release_n not in ('PRB01', 'PRB02')
order by bk.release_group, bk.release_code, bk.code, bk.variant, bk.print_id
limit 499;
