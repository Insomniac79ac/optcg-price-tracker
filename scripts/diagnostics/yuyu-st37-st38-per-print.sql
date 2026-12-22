-- ST-37 and ST-38 per-print Yuyu-Tei proposal state, read-only.
-- Population: active verified card_prints with official_asset_variant base whose release
-- product official_code normalises to ST37 or ST38 (17 plus 17 prints). A fixed release
-- filter, not print_ids. Codes, slugs and release codes compare after removing '-', '_'
-- and spaces, as source_mapping_proposals._norm does.
-- Current proposal group: source_candidate_type yuyutei_candidate, superseded_at null.
-- Code candidates: yuyutei_candidates whose detected_card_code normalises to the print's
-- card code, in any Yuyu-Tei category, so candidates listed only in another category are
-- included (the OP-18 and EB-05 per-print query reaches candidates only through proposal
-- alternatives that name the print).
-- Capture intent: a yuyutei discovery work row whose resume_cursor names the candidate_id,
-- as yuyu-coverage-gap reads it. Pending: state pending.
-- Buckets overlap; bucket is the first match in this order: mapped, exact pending,
-- ambiguous pending, pending capture intent, non-approved mapping, other category only,
-- without actionable proposals.

-- population
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('ST37', 'ST38'))
select rel.release_n,
  count(*) filter (where p.is_active and p.verification_status = 'verified') active_verified,
  count(*) filter (where p.is_active and p.verification_status = 'verified'
    and p.official_asset_variant = 'base') active_verified_base,
  count(*) filter (where p.is_active and p.verification_status = 'verified'
    and p.official_asset_variant is distinct from 'base') active_verified_not_base,
  count(*) filter (where not p.is_active or p.verification_status <> 'verified') not_active_or_unverified,
  min(p.id) filter (where p.is_active and p.verification_status = 'verified') min_print_id,
  max(p.id) filter (where p.is_active and p.verification_status = 'verified') max_print_id
from rel left join card_prints p on p.release_product_id = rel.id
group by rel.release_n
order by 1;

-- per_print
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('ST37', 'ST38')),
pr as (
  select p.id print_id, rel.release_n, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n,
    p.official_asset_variant variant,
    coalesce(nullif(p.official_rarity, ''), c.rarity, '?') rarity
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified' and p.official_asset_variant = 'base'),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
pm as (
  select m.card_print_id print_id,
    count(*) filter (where m.is_active and m.superseded_at is null and m.review_status = 'approved') approved_current,
    count(*) filter (where not (m.is_active and m.superseded_at is null and m.review_status = 'approved')) non_approved,
    string_agg(distinct case when m.is_active and m.superseded_at is null and m.review_status = 'approved' then null
      when m.superseded_at is not null then 'superseded' when not m.is_active then 'inactive'
      else m.review_status end, ',') non_approved_states
  from source_card_mappings m
  where m.source_id = (select id from ys) and m.card_print_id is not null
  group by 1),
ga as (
  select g.id group_id, g.resolution_status, g.review_status, a.card_print_id, a.recommended
  from source_mapping_proposal_groups g
  join source_mapping_proposal_alternatives a on a.proposal_group_id = g.id
  where g.source_id = (select id from ys) and g.source_candidate_type = 'yuyutei_candidate'
    and g.superseded_at is null),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) intent_rows,
    count(*) filter (where w.state = 'pending') intent_pending,
    string_agg(distinct w.state, ',') intent_states
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys)
    and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1),
yc as (
  select y.id cand_id, upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n,
    ml.listing is not null listing_mapped,
    coalesce(iw.intent_rows, 0) intent_rows, coalesce(iw.intent_pending, 0) intent_pending
  from yuyutei_candidates y
  left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
  left join iw on iw.cand_key = y.id::text
  where y.detected_card_code is not null),
pc as (
  select pr.print_id,
    count(yc.cand_id) cands_code,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n) cands_release,
    count(yc.cand_id) filter (where yc.slug_n is distinct from pr.release_n) cands_other_category,
    count(yc.cand_id) filter (where yc.slug_n = pr.release_n and not yc.listing_mapped) cands_release_unmapped,
    string_agg(distinct yc.slug_n, ',') filter (where yc.slug_n is distinct from pr.release_n) other_category_slugs,
    coalesce(sum(yc.intent_rows), 0) intent_rows,
    coalesce(sum(yc.intent_pending), 0) intent_pending
  from pr join yc on yc.code_n = pr.code_n
  group by 1),
pp as (
  select pr.print_id,
    count(distinct ga.group_id) filter (where ga.resolution_status = 'exact' and ga.review_status = 'pending'
      and ga.recommended) exact_pending_recommending,
    count(distinct ga.group_id) filter (where ga.resolution_status = 'exact' and ga.review_status = 'pending') exact_pending_naming,
    count(distinct ga.group_id) filter (where ga.resolution_status = 'ambiguous' and ga.review_status = 'pending') ambiguous_pending_naming,
    count(distinct ga.group_id) filter (where ga.resolution_status = 'ambiguous') ambiguous_naming,
    count(distinct ga.group_id) filter (where ga.review_status = 'pending'
      and ga.resolution_status not in ('exact', 'ambiguous')) other_pending_naming,
    count(distinct ga.group_id) groups_naming
  from pr left join ga on ga.card_print_id = pr.print_id
  group by 1),
f as (
  select pr.release_n, pr.print_id, pr.code, pr.variant, pr.rarity,
    coalesce(pm.approved_current, 0) > 0 mapped_approved,
    coalesce(pm.non_approved, 0) non_approved_mappings, pm.non_approved_states,
    coalesce(pp.exact_pending_recommending, 0) exact_pending_recommending,
    coalesce(pp.exact_pending_naming, 0) exact_pending_naming,
    coalesce(pp.ambiguous_pending_naming, 0) ambiguous_pending_naming,
    coalesce(pp.ambiguous_naming, 0) ambiguous_naming,
    coalesce(pp.other_pending_naming, 0) other_pending_naming,
    coalesce(pp.groups_naming, 0) groups_naming,
    coalesce(pc.cands_code, 0) cands_code,
    coalesce(pc.cands_release, 0) cands_release,
    coalesce(pc.cands_other_category, 0) cands_other_category,
    coalesce(pc.cands_release_unmapped, 0) cands_release_unmapped,
    pc.other_category_slugs,
    coalesce(pc.intent_rows, 0) capture_intent_rows,
    coalesce(pc.intent_pending, 0) capture_intent_pending,
    coalesce(pc.cands_code, 0) > 0 and coalesce(pc.cands_release, 0) = 0 listed_only_in_other_category
  from pr left join pm on pm.print_id = pr.print_id
  left join pp on pp.print_id = pr.print_id
  left join pc on pc.print_id = pr.print_id)
select f.*,
  case
    when f.mapped_approved then 'mapped_approved'
    when f.exact_pending_recommending > 0 then 'exact_pending'
    when f.ambiguous_pending_naming > 0 then 'ambiguous_pending'
    when f.capture_intent_pending > 0 then 'pending_capture_intent'
    when f.non_approved_mappings > 0 then 'non_approved_mapping'
    when f.listed_only_in_other_category then 'listed_only_in_other_category'
    else 'without_actionable_proposals' end bucket,
  not f.mapped_approved and f.exact_pending_recommending = 0 and f.ambiguous_pending_naming = 0
    and f.capture_intent_pending = 0 and f.non_approved_mappings = 0 without_actionable_proposals
from f
order by 1, 3, 4;

-- proposals
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('ST37', 'ST38')),
pr as (
  select p.id print_id, rel.release_n, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified' and p.official_asset_variant = 'base'),
codes as (select distinct code_n from pr),
ycc as (
  select y.id cand_id, y.set_slug, y.product_id, y.match_status,
    upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) code_n,
    upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) slug_n
  from yuyutei_candidates y
  where y.detected_card_code is not null
    and upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) in (select code_n from codes)),
g as (
  select g.* from source_mapping_proposal_groups g
  where g.source_id = (select id from ys) and g.source_candidate_type = 'yuyutei_candidate'
    and g.superseded_at is null
    and (g.source_candidate_id in (select cand_id from ycc)
      or exists (select 1 from source_mapping_proposal_alternatives a join pr on pr.print_id = a.card_print_id
        where a.proposal_group_id = g.id)))
select g.id group_id, y.set_slug candidate_set_slug, y.product_id candidate_product_id, y.detected_card_code candidate_code,
  y.match_status candidate_match_status, g.source_candidate_id candidate_id,
  g.resolution_status, g.review_status, g.release_product_id group_release_product_id,
  grp_rel.release_n group_release_n,
  y.id is not null and ycc.cand_id is null candidate_code_outside_population,
  g.resolution_reasons_json::text reasons,
  (select count(*) from source_mapping_proposal_alternatives a where a.proposal_group_id = g.id) alternatives,
  (select string_agg(a.card_print_id || ':' || case when a.recommended then 'rec' else 'alt' end || ':'
      || a.review_disposition, ' ' order by a.card_print_id)
    from source_mapping_proposal_alternatives a where a.proposal_group_id = g.id) alternative_prints,
  (select string_agg(distinct pr.release_n || ':' || pr.print_id, ' ')
    from source_mapping_proposal_alternatives a join pr on pr.print_id = a.card_print_id
    where a.proposal_group_id = g.id) population_prints_named,
  (select string_agg(distinct pr.release_n || ':' || pr.print_id, ' ')
    from pr where pr.code_n = ycc.code_n) population_prints_same_code,
  g.updated_at
from g
left join yuyutei_candidates y on y.id = g.source_candidate_id
left join ycc on ycc.cand_id = g.source_candidate_id
left join rel grp_rel on grp_rel.id = g.release_product_id
order by 2, 3, g.id;

-- candidates
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('ST37', 'ST38')),
pr as (
  select p.id print_id, rel.release_n, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified' and p.official_asset_variant = 'base'),
ml as (
  select distinct m.canonical_source_listing_identity listing from source_card_mappings m
  where m.source_id = (select id from ys) and m.is_active and m.superseded_at is null
    and m.review_status = 'approved'),
pg as (
  select distinct on (g.source_candidate_id) g.source_candidate_id cand_id, g.id group_id,
    g.resolution_status, g.review_status
  from source_mapping_proposal_groups g
  where g.source_id = (select id from ys) and g.source_candidate_type = 'yuyutei_candidate'
    and g.superseded_at is null
  order by g.source_candidate_id, g.id desc),
iw as (
  select w.resume_cursor::jsonb ->> 'candidate_id' cand_key,
    count(*) intent_rows, string_agg(distinct w.state, ',') intent_states
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys)
    and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null
  group by 1)
select pr.release_n, pr.print_id, pr.code, y.id candidate_id, y.set_slug, y.product_id,
  upper(replace(replace(replace(y.set_slug, '-', ''), '_', ''), ' ', '')) = pr.release_n same_category,
  y.match_status, y.matched_card_print_id, y.availability,
  ml.listing is not null listing_approved_mapped,
  pg.group_id current_group_id, coalesce(pg.resolution_status, 'none') proposal_resolution,
  coalesce(pg.review_status, 'none') proposal_review,
  (select string_agg(a.card_print_id::text, ' ' order by a.card_print_id)
    from source_mapping_proposal_alternatives a where a.proposal_group_id = pg.group_id) proposal_alternative_prints,
  coalesce(iw.intent_rows, 0) capture_intent_rows, iw.intent_states,
  y.updated_at candidate_updated_at
from pr
join yuyutei_candidates y
  on upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) = pr.code_n
left join ml on ml.listing = lower(y.set_slug) || ':' || y.product_id
left join pg on pg.cand_id = y.id
left join iw on iw.cand_key = y.id::text
order by 1, 3, same_category desc, 5, 6;

-- capture_intents
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('ST37', 'ST38')),
pr as (
  select p.id print_id, rel.id release_product_id, rel.release_n, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified' and p.official_asset_variant = 'base'),
ci as (
  select w.id work_id, w.scope_key, w.state, w.attempt_count, w.last_outcome,
    w.next_due_at, w.last_attempted_at, w.updated_at, w.resume_cursor::jsonb c
  from freshness_work w
  where w.kind = 'discovery' and w.source_id = (select id from ys)
    and w.resume_cursor is not null
    and w.resume_cursor::jsonb ->> 'candidate_id' is not null)
select ci.work_id, ci.scope_key, ci.state, ci.attempt_count, ci.last_outcome,
  ci.next_due_at, ci.last_attempted_at, ci.updated_at,
  (ci.c ->> 'candidate_id')::int candidate_id,
  (ci.c ->> 'release_product_id')::int intent_release_product_id,
  ci.c -> 'considered_print_ids' considered_print_ids,
  y.set_slug, y.product_id, y.detected_card_code,
  (select string_agg(distinct pr.release_n || ':' || pr.print_id, ' ') from pr
    where pr.code_n = upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', ''))) population_prints_same_code,
  (select string_agg(distinct pr.release_n || ':' || pr.print_id, ' ') from pr
    where ci.c -> 'considered_print_ids' @> to_jsonb(pr.print_id)) population_prints_considered,
  (select string_agg(distinct pr.release_n, ' ') from pr
    where pr.release_product_id = (ci.c ->> 'release_product_id')::int) intent_release_n
from ci
left join yuyutei_candidates y on y.id = (ci.c ->> 'candidate_id')::int
where exists (select 1 from pr
    where pr.code_n = upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')))
  or exists (select 1 from pr where ci.c -> 'considered_print_ids' @> to_jsonb(pr.print_id))
  or exists (select 1 from pr where pr.release_product_id = (ci.c ->> 'release_product_id')::int)
  or exists (select 1 from source_mapping_proposal_alternatives a join pr on pr.print_id = a.card_print_id
    join source_mapping_proposal_groups g on g.id = a.proposal_group_id
    where g.source_candidate_type = 'yuyutei_candidate' and g.source_candidate_id = (ci.c ->> 'candidate_id')::int)
order by ci.work_id;

-- mappings
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select id, upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) release_n
  from release_products
  where upper(replace(replace(replace(official_code, '-', ''), '_', ''), ' ', '')) in ('ST37', 'ST38')),
pr as (
  select p.id print_id, rel.release_n, c.card_code code,
    upper(replace(replace(replace(c.card_code, '-', ''), '_', ''), ' ', '')) code_n
  from card_prints p join canonical_cards c on c.id = p.canonical_card_id
  join rel on rel.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified' and p.official_asset_variant = 'base')
select pr.release_n, pr.print_id, pr.code, 'print' linked_by,
  m.id mapping_id, m.canonical_source_listing_identity listing, m.review_status, m.is_active,
  m.superseded_at, m.manual_verified, m.card_print_id mapping_print_id, m.updated_at
from pr join source_card_mappings m on m.card_print_id = pr.print_id
where m.source_id = (select id from ys)
union all
select pr.release_n, pr.print_id, pr.code, 'listing_code' linked_by,
  m.id mapping_id, m.canonical_source_listing_identity listing, m.review_status, m.is_active,
  m.superseded_at, m.manual_verified, m.card_print_id mapping_print_id, m.updated_at
from pr
join yuyutei_candidates y
  on upper(replace(replace(replace(y.detected_card_code, '-', ''), '_', ''), ' ', '')) = pr.code_n
join source_card_mappings m
  on m.canonical_source_listing_identity = lower(y.set_slug) || ':' || y.product_id
where m.source_id = (select id from ys) and m.card_print_id is distinct from pr.print_id
order by 1, 3, 4, 5;
