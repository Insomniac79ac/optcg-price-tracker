-- OP-18 and EB-05 per-print Yuyu-Tei proposal state (EB-05 step 2, widened to OP-18).
-- Read-only. Population: active verified card_prints whose release product's official code
-- normalises to OP18 or EB05 (about 159 plus 96 prints). A fixed release filter, not print_ids,
-- because 255 prints is over the print_ids limit of 50.
-- Current proposal group: source_candidate_type yuyutei_candidate, superseded_at null.
-- a_upper_bound is a ceiling, not the approvable count: it applies only the guards SQL can check
-- (exact, pending, reasons naming exactly one rule when exactly_one_eligible_print_in_resolved_release
-- is counted as a rule, one recommended pending alternative, print not already mapped, print
-- claimed by one such group only). Plan match and priceable need the Python services
-- (scripts/ops/f1_approve.py select_batch) and are not applied here.
-- Not included: Yuyu-Tei candidates for the code listed only in another category.
-- Order: a_upper_bound first so the counts stay in the inline summary; per_print (about 255 rows)
-- may land in rows_omitted and is always in the run artifact.

-- a_upper_bound
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('OP18', 'EB05')),
pr as (
  select p.id print_id, rel.release_n from card_prints p join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
g as (
  select g.id group_id, g.resolution_reasons_json::jsonb reasons,
    (select count(*) from jsonb_array_elements_text(g.resolution_reasons_json::jsonb) r
      where r in ('unique_listing_kind_resolves_one_release_sibling',
        'retained_positive_unique_physical_artwork_review',
        'exactly_one_eligible_print_in_resolved_release')) rules_named,
    (select count(*) from source_mapping_proposal_alternatives a where a.proposal_group_id = g.id) alternatives,
    (select min(a.card_print_id) from source_mapping_proposal_alternatives a where a.proposal_group_id = g.id
      and a.recommended and a.review_disposition = 'pending') print_id
  from source_mapping_proposal_groups g
  where g.source_id = (select id from ys) and g.source_candidate_type = 'yuyutei_candidate'
    and g.superseded_at is null and g.resolution_status = 'exact' and g.review_status = 'pending'),
gp as (
  select g.*, pr.release_n,
    g.rules_named = 1 one_rule,
    g.alternatives = 1 and g.print_id is not null single_pending_recommended,
    exists (select 1 from source_card_mappings m where m.source_id = (select id from ys)
      and m.card_print_id = g.print_id and m.is_active and m.superseded_at is null) print_mapped
  from g join pr on pr.print_id = g.print_id),
ok as (
  select gp.*, count(*) over (partition by gp.print_id) claims
  from gp where gp.one_rule and gp.single_pending_recommended and not gp.print_mapped)
select gp.release_n,
  count(*) exact_pending_groups,
  count(*) filter (where gp.reasons ? 'exactly_one_eligible_print_in_resolved_release') naming_exactly_one_eligible,
  count(*) filter (where not gp.one_rule) excluded_not_exactly_one_rule,
  count(*) filter (where gp.one_rule and not gp.single_pending_recommended) excluded_no_single_pending_recommended_alternative,
  count(*) filter (where gp.one_rule and gp.single_pending_recommended and gp.print_mapped) excluded_print_source_already_mapped,
  (select count(*) from ok where ok.release_n = gp.release_n and ok.claims > 1) excluded_print_claimed_by_two_proposals,
  (select count(*) from ok where ok.release_n = gp.release_n and ok.claims = 1) a_upper_bound
from gp
group by gp.release_n
order by 1;

-- groups
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('OP18', 'EB05')),
pr as (
  select p.id print_id, rel.release_n from card_prints p join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
g as (
  select g.* from source_mapping_proposal_groups g
  where g.source_id = (select id from ys) and g.source_candidate_type = 'yuyutei_candidate'
    and g.superseded_at is null
    and exists (select 1 from source_mapping_proposal_alternatives a join pr on pr.print_id = a.card_print_id
      where a.proposal_group_id = g.id))
select (select min(pr.release_n) from source_mapping_proposal_alternatives a join pr on pr.print_id = a.card_print_id
    where a.proposal_group_id = g.id) release_n,
  g.id group_id, g.resolution_status, g.review_status, g.resolution_reasons_json::text reasons,
  g.source_candidate_id candidate_id,
  (select count(*) from source_mapping_proposal_alternatives a where a.proposal_group_id = g.id) alternatives,
  (select count(*) from source_mapping_proposal_alternatives a where a.proposal_group_id = g.id and a.recommended) recommended,
  (select min(a.card_print_id) from source_mapping_proposal_alternatives a
    where a.proposal_group_id = g.id and a.recommended and a.review_disposition = 'pending') recommended_pending_print_id,
  exists (select 1 from source_card_mappings m where m.source_id = g.source_id
    and m.canonical_source_listing_identity = g.canonical_source_listing_identity
    and m.is_active and m.superseded_at is null and m.review_status = 'approved'
    and m.card_print_id not in (select a.card_print_id from source_mapping_proposal_alternatives a
      where a.proposal_group_id = g.id and a.recommended)) listing_mapped_to_other_print,
  g.updated_at
from g
order by 1, g.resolution_status, g.id;

-- per_print
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('OP18', 'EB05')),
pr as (
  select p.id print_id, rel.release_n, c.card_code code, p.official_asset_variant variant,
    coalesce(nullif(p.official_rarity, ''), c.rarity, '?') rarity,
    case when p.treatment ~* '(foil|フォイル)' then 'foil'
      when p.official_rarity in ('SPカード', 'SP P', 'TR') then 'special'
      when p.official_asset_variant = 'base' or p.official_asset_variant like 'r%' then 'plain'
      when p.official_asset_variant like 'p%' then 'parallel' else 'unknown' end kind,
    exists (select 1 from source_card_mappings m where m.card_print_id = p.id and m.source_id = (select id from ys)
      and m.is_active and m.superseded_at is null and m.review_status = 'approved') mapped
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'),
ga as (
  select g.id group_id, g.resolution_status, g.review_status, a.card_print_id, a.recommended, a.review_disposition
  from source_mapping_proposal_groups g
  join source_mapping_proposal_alternatives a on a.proposal_group_id = g.id
  where g.source_id = (select id from ys) and g.source_candidate_type = 'yuyutei_candidate'
    and g.superseded_at is null)
select pr.release_n, pr.print_id, pr.code, pr.variant, pr.rarity, pr.kind, pr.mapped,
  count(distinct ga.group_id) filter (where ga.resolution_status = 'exact' and ga.review_status = 'pending'
    and ga.recommended) exact_pending_recommending,
  count(distinct ga.group_id) filter (where ga.resolution_status = 'ambiguous') ambiguous_naming,
  count(distinct ga.group_id) filter (where ga.resolution_status not in ('exact', 'ambiguous')) other_naming,
  count(distinct ga.group_id) groups_naming
from pr left join ga on ga.card_print_id = pr.print_id
group by 1, 2, 3, 4, 5, 6, 7
order by 1, 3, 4;
