-- yuyu_release_scope_state
with ys as (select id from sources where name = 'yuyutei'),
rel as (
  select rp.official_code release_code, rp.released_on,
    upper(replace(replace(replace(rp.official_code, '-', ''), '_', ''), ' ', '')) release_n,
    count(*) active_prints
  from card_prints p join release_products rp on rp.id = p.release_product_id
  where p.is_active and p.verification_status = 'verified'
  group by rp.official_code, rp.released_on),
sc as (
  select upper(replace(replace(replace(substr(w.scope_key, 15), '-', ''), '_', ''), ' ', '')) slug_n,
    min(w.state) scope_state, min(w.next_due_at) next_due_at,
    max(w.last_successfully_checked_at) last_checked_at, count(*) scope_rows
  from freshness_work w
  where w.source_id = (select id from ys) and w.kind = 'discovery' and w.scope_key like 'yuyu-category:%'
  group by 1)
select rel.release_code, rel.released_on, rel.active_prints,
  sc.slug_n is not null has_category_scope, sc.scope_state, sc.next_due_at, sc.last_checked_at, sc.scope_rows
from rel left join sc on sc.slug_n = rel.release_n
order by (sc.slug_n is not null), rel.released_on desc nulls first, rel.release_code
limit 200;
