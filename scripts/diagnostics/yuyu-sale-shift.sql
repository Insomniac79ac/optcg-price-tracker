-- yuyu_sale_shift_rows
with ids as (
  select unnest(array[18, 2741, 2745, 2747, 2761, 2765, 2910, 3244, 3331, 3464, 3525, 3626, 3669, 3681, 3684, 3747, 3767, 3990, 3993, 4105, 4116, 4177, 4196, 4205, 4307, 4312, 4317, 4475, 4779, 4781, 4932, 4935, 5002, 5087, 5090, 5238, 5240, 5288, 5367, 5684, 5739, 6874]) as print_id
),
ys as (select id from sources where name = 'yuyutei'),
yo as (
  select o.card_print_id, o.id, o.observed_at, o.price_type, o.price_jpy, o.promotion_state, o.stock_status, o.raw_snapshot_id,
    row_number() over (partition by o.card_print_id order by o.observed_at desc, o.id desc) rn
  from price_observations o
  where o.source_id = (select id from ys) and o.price_type = 'sell'
    and o.card_print_id in (select print_id from ids)
),
prev_regular as (
  select l.card_print_id, r.observed_at, r.price_jpy, r.promotion_state, r.stock_status, r.rn,
    row_number() over (partition by l.card_print_id order by r.rn) pick
  from yo l
  join yo r on r.card_print_id = l.card_print_id and r.rn > l.rn
  where l.rn = 1 and r.promotion_state is not null and r.promotion_state <> 'sale'
),
episode as (
  select l.card_print_id,
    case when l.promotion_state = 'sale' then (
      select min(s.observed_at) from yo s
      where s.card_print_id = l.card_print_id and s.rn >= 1 and s.promotion_state = 'sale'
        and s.rn < coalesce((select min(n.rn) from yo n where n.card_print_id = l.card_print_id and n.promotion_state is distinct from 'sale'), 2147483647)
    ) end as current_episode_start
  from yo l
  where l.rn = 1
)
select i.print_id, c.card_code, p.official_asset_variant,
  l.observed_at as latest_at, l.price_jpy as latest_price_jpy, l.promotion_state as latest_promotion_state, l.stock_status as latest_stock,
  rs.parser_version as latest_parser_version, rs.http_status as latest_http_status,
  ip.observed_at as prev_obs_at, ip.price_jpy as prev_obs_price_jpy, ip.promotion_state as prev_obs_promotion_state,
  pr.observed_at as prev_regular_at, pr.price_jpy as prev_regular_price_jpy, pr.promotion_state as prev_regular_promotion_state, pr.stock_status as prev_regular_stock,
  case when pr.rn is not null then pr.rn - 2 end as obs_between_prev_regular_and_latest,
  ep.current_episode_start,
  case when l.promotion_state = 'sale' and pr.price_jpy > 0 then round(100.0 * l.price_jpy / pr.price_jpy, 1) end as latest_pct_of_prev_regular
from ids i
left join card_prints p on p.id = i.print_id
left join canonical_cards c on c.id = p.canonical_card_id
left join yo l on l.card_print_id = i.print_id and l.rn = 1
left join yo ip on ip.card_print_id = i.print_id and ip.rn = 2
left join prev_regular pr on pr.card_print_id = i.print_id and pr.pick = 1
left join episode ep on ep.card_print_id = i.print_id
left join raw_snapshots rs on rs.id = l.raw_snapshot_id
order by l.observed_at, i.print_id;

-- yuyu_sale_shift_summary
with ids as (
  select unnest(array[18, 2741, 2745, 2747, 2761, 2765, 2910, 3244, 3331, 3464, 3525, 3626, 3669, 3681, 3684, 3747, 3767, 3990, 3993, 4105, 4116, 4177, 4196, 4205, 4307, 4312, 4317, 4475, 4779, 4781, 4932, 4935, 5002, 5087, 5090, 5238, 5240, 5288, 5367, 5684, 5739, 6874]) as print_id
),
ys as (select id from sources where name = 'yuyutei'),
yo as (
  select o.card_print_id, o.id, o.observed_at, o.price_jpy, o.promotion_state,
    row_number() over (partition by o.card_print_id order by o.observed_at desc, o.id desc) rn
  from price_observations o
  where o.source_id = (select id from ys) and o.price_type = 'sell'
    and o.card_print_id in (select print_id from ids)
),
prev_regular as (
  select l.card_print_id, r.price_jpy, r.rn,
    row_number() over (partition by l.card_print_id order by r.rn) pick
  from yo l
  join yo r on r.card_print_id = l.card_print_id and r.rn > l.rn
  where l.rn = 1 and r.promotion_state is not null and r.promotion_state <> 'sale'
)
select count(*) as prints_listed,
  count(*) filter (where l.promotion_state = 'sale') as latest_sale,
  count(*) filter (where l.id is not null and l.promotion_state is null) as latest_not_determined,
  count(*) filter (where l.id is not null and l.promotion_state is not null and l.promotion_state <> 'sale') as latest_regular,
  count(*) filter (where l.id is null) as prints_without_yuyu_sell,
  count(*) filter (where l.promotion_state = 'sale' and pr.card_print_id is null) as sale_without_earlier_regular,
  count(*) filter (where l.promotion_state = 'sale' and ip.promotion_state = 'sale') as sale_preceded_by_sale,
  count(*) filter (where l.promotion_state = 'sale' and l.price_jpy = 0) as sale_zero,
  count(*) filter (where l.promotion_state = 'sale' and pr.card_print_id is not null and l.price_jpy = pr.price_jpy) as sale_equals_prev_regular,
  count(*) filter (where l.promotion_state = 'sale' and pr.card_print_id is not null and l.price_jpy < pr.price_jpy) as sale_below_prev_regular,
  count(*) filter (where l.promotion_state = 'sale' and pr.card_print_id is not null and l.price_jpy > pr.price_jpy) as sale_above_prev_regular,
  count(distinct l.price_jpy) filter (where l.promotion_state = 'sale') as distinct_sale_prices,
  min(l.observed_at) as earliest_latest_at,
  max(l.observed_at) as newest_latest_at
from ids i
left join yo l on l.card_print_id = i.print_id and l.rn = 1
left join yo ip on ip.card_print_id = i.print_id and ip.rn = 2
left join prev_regular pr on pr.card_print_id = i.print_id and pr.pick = 1;

-- yuyu_sale_transitions_by_day
with ys as (select id from sources where name = 'yuyutei'),
yo as (
  select o.card_print_id, o.id, o.observed_at,
    case when o.promotion_state = 'sale' then 'sale' when o.promotion_state is null then 'not_determined' else 'regular' end as state
  from price_observations o
  where o.source_id = (select id from ys) and o.price_type = 'sell'
    and o.card_print_id is not null
),
lagged as (
  select y.*,
    lag(y.state) over (partition by y.card_print_id order by y.observed_at, y.id) prev_state
  from yo y
)
select (observed_at at time zone 'Asia/Kuala_Lumpur')::date as day_myt,
  count(*) as yuyu_sell_observations,
  count(*) filter (where state = 'sale') as sale_observations,
  count(*) filter (where state = 'not_determined') as not_determined_observations,
  count(*) filter (where prev_state is null) as first_observation_of_print,
  count(*) filter (where state = 'sale' and prev_state = 'regular') as regular_to_sale,
  count(*) filter (where state = 'regular' and prev_state = 'sale') as sale_to_regular,
  count(*) filter (where state = 'sale' and prev_state = 'not_determined') as not_determined_to_sale,
  count(*) filter (where state = 'not_determined' and prev_state = 'sale') as sale_to_not_determined,
  count(*) filter (where state = 'not_determined' and prev_state = 'regular') as regular_to_not_determined,
  count(*) filter (where state = 'regular' and prev_state = 'not_determined') as not_determined_to_regular,
  count(distinct card_print_id) filter (where state = 'sale' and prev_state = 'regular') as prints_regular_to_sale
from lagged
where observed_at >= timestamptz '2026-11-25 00:00:00+08'
group by 1
order by 1;

-- yuyu_parser_versions_by_day
select (o.observed_at at time zone 'Asia/Kuala_Lumpur')::date as day_myt,
  rs.parser_version,
  count(*) as observations,
  count(*) filter (where o.promotion_state = 'sale') as sale_observations
from price_observations o
join sources s on s.id = o.source_id and s.name = 'yuyutei'
left join raw_snapshots rs on rs.id = o.raw_snapshot_id
where o.price_type = 'sell' and o.observed_at >= timestamptz '2026-12-10 00:00:00+08'
group by 1, 2
order by 1, 2;
