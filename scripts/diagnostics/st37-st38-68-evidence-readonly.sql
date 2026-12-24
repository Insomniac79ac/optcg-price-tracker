-- st37_st38_listing_identity
with expected(cand_id, expected_code, expected_release_product_id, expected_base_print_id) as (values
  (5106, 'ST38-003', 388, 7614), (5107, 'ST38-008', 388, 7619), (5108, 'ST38-003', 388, 7614), (5109, 'ST38-008', 388, 7619),
  (5110, 'ST38-002', 388, 7613), (5111, 'ST38-004', 388, 7615), (5112, 'ST38-005', 388, 7616), (5113, 'ST38-006', 388, 7617),
  (5114, 'ST38-007', 388, 7618), (5115, 'ST38-009', 388, 7620), (5116, 'ST38-010', 388, 7621), (5117, 'ST38-011', 388, 7622),
  (5118, 'ST38-012', 388, 7623), (5119, 'ST38-013', 388, 7624), (5120, 'ST38-014', 388, 7625), (5121, 'ST38-015', 388, 7626),
  (5122, 'ST38-016', 388, 7627), (5123, 'ST38-017', 388, 7628), (5124, 'ST38-002', 388, 7613), (5125, 'ST38-004', 388, 7615),
  (5126, 'ST38-005', 388, 7616), (5127, 'ST38-006', 388, 7617), (5128, 'ST38-007', 388, 7618), (5129, 'ST38-009', 388, 7620),
  (5130, 'ST38-010', 388, 7621), (5131, 'ST38-011', 388, 7622), (5132, 'ST38-012', 388, 7623), (5133, 'ST38-013', 388, 7624),
  (5134, 'ST38-014', 388, 7625), (5135, 'ST38-015', 388, 7626), (5136, 'ST38-016', 388, 7627), (5137, 'ST38-017', 388, 7628),
  (5138, 'ST38-001', 388, 7612), (5139, 'ST38-001', 388, 7612), (5140, 'ST37-007', 387, 7601), (5141, 'ST37-013', 387, 7607),
  (5142, 'ST37-007', 387, 7601), (5143, 'ST37-013', 387, 7607), (5144, 'ST37-002', 387, 7596), (5145, 'ST37-003', 387, 7597),
  (5146, 'ST37-004', 387, 7598), (5147, 'ST37-005', 387, 7599), (5148, 'ST37-006', 387, 7600), (5149, 'ST37-008', 387, 7602),
  (5150, 'ST37-009', 387, 7603), (5151, 'ST37-010', 387, 7604), (5152, 'ST37-011', 387, 7605), (5153, 'ST37-012', 387, 7606),
  (5154, 'ST37-014', 387, 7608), (5155, 'ST37-015', 387, 7609), (5156, 'ST37-016', 387, 7610), (5157, 'ST37-017', 387, 7611),
  (5158, 'ST37-002', 387, 7596), (5159, 'ST37-003', 387, 7597), (5160, 'ST37-004', 387, 7598), (5161, 'ST37-005', 387, 7599),
  (5162, 'ST37-006', 387, 7600), (5163, 'ST37-008', 387, 7602), (5164, 'ST37-009', 387, 7603), (5165, 'ST37-010', 387, 7604),
  (5166, 'ST37-011', 387, 7605), (5167, 'ST37-012', 387, 7606), (5168, 'ST37-014', 387, 7608), (5169, 'ST37-015', 387, 7609),
  (5170, 'ST37-016', 387, 7610), (5171, 'ST37-017', 387, 7611), (5172, 'ST37-001', 387, 7595), (5173, 'ST37-001', 387, 7595)),
ys as (select id from sources where name = 'yuyutei'),
expected_source_check as (
  select count(*) as matched_source_rows, min(id) as source_id,
    case when count(*) = 0 then 'unknown_expected_source_missing' else 'present' end as expected_source_status
  from sources where name = 'yuyutei'),
parsed as (
  select e.cand_id, e.expected_code, e.expected_release_product_id, e.expected_base_print_id,
    y.id is not null as candidate_row_present, y.detected_card_code, y.detected_rarity,
    y.image_url is not null as listing_image_url_present,
    btrim(y.image_url, ' ' || chr(9) || chr(10) || chr(13) || chr(12) || chr(11)) as u,
    btrim(y.detected_card_code, ' ' || chr(9) || chr(10) || chr(13) || chr(12) || chr(11)) as code
  from expected e left join yuyutei_candidates y on y.id = e.cand_id),
url_clean as (
  select p.*,
    replace(replace(replace(p.u, chr(9), ''), chr(10), ''), chr(13), '') as u2
  from parsed p),
scheme_split as (
  select p.*,
    case when p.u2 ~ '^[A-Za-z][A-Za-z0-9+.-]*:' then regexp_replace(p.u2, '^[A-Za-z][A-Za-z0-9+.-]*:', '') else p.u2 end as after_scheme
  from url_clean p),
authority_split as (
  select p.*,
    case
      when left(p.after_scheme, 2) <> '//' then p.after_scheme
      when substr(p.after_scheme, 3) ~ '[/?#]' then substring(substr(p.after_scheme, 3) from '[/?#].*$')
      else ''
    end as after_authority
  from scheme_split p),
parts as (
  select p.*,
    regexp_replace(split_part(split_part(p.after_authority, '#', 1), '?', 1), '^.*/', '') as base
  from authority_split p),
stems as (
  select p.*,
    left(p.base, length(p.base) - 4) as stem
  from parts p),
classified as (
  select s.*,
    case
      when not s.candidate_row_present then 'unknown_candidate_missing'
      when coalesce(s.u, '') = '' or coalesce(s.code, '') = '' then 'unknown_missing_input'
      when lower(right(s.base, 4)) <> '.png' then 'unknown_unfamiliar_extension'
      when upper(s.stem) = upper(s.code) then 'base'
      when length(s.stem) <= length(s.code) or upper(left(s.stem, length(s.code))) <> upper(s.code) then 'unknown_wrong_code'
      when left(substr(s.stem, length(s.code) + 1), 1) <> '_' then 'unknown_no_separator'
      when substr(s.stem, length(s.code) + 2) = '' then 'unknown_empty_marker'
      when left(substr(s.stem, length(s.code) + 2), 1) not in ('p', 'r') then 'unknown_marker_letter'
      when substr(s.stem, length(s.code) + 3) !~ '^[0-9]+$' then 'unknown_marker_digits'
      when left(substr(s.stem, length(s.code) + 3), 1) = '0' then 'unknown_zero_or_leading_zero'
      else left(substr(s.stem, length(s.code) + 2), 1) || substr(s.stem, length(s.code) + 3)
    end as filename_variant,
    case
      when not s.candidate_row_present then 'unknown_candidate_missing'
      when coalesce(s.u, '') = '' or coalesce(s.code, '') = '' then 'unknown_missing_input'
      when lower(right(s.base, 4)) <> '.png' then 'unknown_unfamiliar_extension'
      when upper(s.stem) = upper(s.code) then 'base'
      when length(s.stem) <= length(s.code) or upper(left(s.stem, length(s.code))) <> upper(s.code) then 'unknown_wrong_code'
      when left(substr(s.stem, length(s.code) + 1), 1) <> '_' then 'unknown_no_separator'
      when substr(s.stem, length(s.code) + 2) = '' then 'unknown_empty_marker'
      when left(substr(s.stem, length(s.code) + 2), 1) not in ('p', 'r') then 'unknown_marker_letter'
      when substr(s.stem, length(s.code) + 3) !~ '^[0-9]+$' then 'unknown_marker_digits'
      when left(substr(s.stem, length(s.code) + 3), 1) = '0' then 'unknown_zero_or_leading_zero'
      else 'parsed'
    end as parse_status
  from stems s),
capture as (
  select c.cand_id, w.id as work_id, w.last_outcome,
    coalesce(w.resume_cursor::jsonb ? 'source_image_snapshot_id', false) as ref_key_present,
    jsonb_typeof(w.resume_cursor::jsonb -> 'source_image_snapshot_id') as ref_json_type,
    (w.resume_cursor::jsonb ->> 'source_image_snapshot_id') as ref_text
  from classified c
  join freshness_work w on w.source_id = (select id from ys) and w.kind = 'discovery'
    and (w.scope_key = 'yuyu-identity:' || c.cand_id or w.scope_key like 'yuyu-identity:' || c.cand_id || ':%')),
capture_form as (
  select cp.*,
    case
      when not cp.ref_key_present then 'key_absent'
      when cp.ref_json_type = 'null' or cp.ref_text is null then 'null'
      when cp.ref_json_type not in ('number', 'string') then 'malformed'
      when cp.ref_text !~ '^[1-9][0-9]*$' then 'malformed'
      when length(cp.ref_text) > 10 then 'out_of_range'
      when length(cp.ref_text) = 10 and cp.ref_text > '2147483647' then 'out_of_range'
      else 'in_range'
    end as ref_form
  from capture cp),
capture_ref as (
  select cf.*,
    rs.id is not null as snapshot_row_present,
    rs.source_id as snapshot_source_id,
    rs.http_status as snapshot_http_status,
    rs.content_hash is not null and rs.content_hash <> '' as snapshot_content_hash_present,
    case
      when cf.ref_form <> 'in_range' then cf.ref_form
      when rs.id is null then 'dangling'
      when (select id from ys) is null then 'unknown_expected_source_missing'
      when rs.source_id is distinct from (select id from ys) then 'wrong_source'
      else 'valid'
    end as ref_state
  from capture_form cf
  left join raw_snapshots rs on cf.ref_form = 'in_range' and rs.id::text = cf.ref_text)
select c.cand_id, c.expected_code, c.expected_release_product_id, c.expected_base_print_id,
  c.candidate_row_present,
  c.detected_card_code,
  c.code as detected_code_trimmed,
  case when not c.candidate_row_present then 'unknown_candidate_missing'
       when c.detected_card_code is null then 'unknown_detected_code_missing'
       when coalesce(c.code, '') = '' then 'unknown_detected_code_blank'
       when upper(c.code) = upper(c.expected_code) then 'same_as_expected'
       else 'differs_from_expected' end as detected_code_vs_expected,
  c.detected_rarity,
  c.listing_image_url_present,
  case
    when c.parse_status not in ('base', 'parsed') then c.filename_variant
    when upper(c.code) <> upper(c.expected_code) then 'unknown_detected_code_differs_from_expected'
    else c.filename_variant
  end as listing_image_filename_variant,
  case
    when c.parse_status not in ('base', 'parsed') then c.parse_status
    when upper(c.code) <> upper(c.expected_code) then 'unknown_detected_code_differs_from_expected'
    else c.parse_status
  end as listing_image_filename_parse_status,
  case
    when c.parse_status in ('base', 'parsed') and upper(c.code) = upper(c.expected_code) then 'filename_similarity_only'
    else 'unknown'
  end as listing_image_filename_evidence_kind,
  'unknown_not_established_by_filename' as official_provenance,
  'unknown_not_reviewed' as confirmed_artwork,
  (select s.expected_source_status from expected_source_check s) as expected_source_status,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id) end as identity_capture_items,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed') end as identity_capture_completed,
  case
    when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then 'unknown_expected_source_missing'
    when not exists (select 1 from capture_ref r where r.cand_id = c.cand_id) then 'no_capture_item'
    when not exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed') then 'no_completed_capture'
    when exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'valid') then 'valid_reference_present'
    when exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'wrong_source') then 'reference_wrong_source'
    when exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'dangling') then 'reference_dangling'
    when exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'out_of_range') then 'reference_out_of_range'
    when exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'malformed') then 'reference_malformed'
    when exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'null') then 'reference_null'
    when exists (select 1 from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'unknown_expected_source_missing') then 'unknown_expected_source_missing'
    else 'reference_key_absent' end as completed_capture_image_reference,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'valid') end as completed_capture_reference_valid,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'wrong_source') end as completed_capture_reference_wrong_source,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'dangling') end as completed_capture_reference_dangling,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'out_of_range') end as completed_capture_reference_out_of_range,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'malformed') end as completed_capture_reference_malformed,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'null') end as completed_capture_reference_null,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'key_absent') end as completed_capture_reference_key_absent,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'valid' and r.snapshot_http_status = 200) end as completed_capture_valid_snapshot_rows_http_200,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from capture_ref r where r.cand_id = c.cand_id and r.last_outcome = 'completed' and r.ref_state = 'valid' and r.snapshot_content_hash_present) end as completed_capture_valid_snapshot_rows_with_content_hash,
  'unknown_not_independently_verified' as retained_content_independently_verified,
  count(*) over () as rows_total,
  count(*) filter (where c.candidate_row_present) over () as candidate_rows_present_total,
  (select count(*) from expected) as expected_candidates_total,
  (select count(*) from expected e where e.cand_id in (select c2.cand_id from classified c2)) as expected_candidates_in_result,
  (select count(*) from expected e where e.cand_id not in (select c2.cand_id from classified c2)) as missing_from_result
from classified c
order by c.cand_id;

-- st37_st38_listing_proposal_history
with expected(cand_id, expected_code, expected_release_product_id, expected_base_print_id) as (values
  (5106, 'ST38-003', 388, 7614), (5107, 'ST38-008', 388, 7619), (5108, 'ST38-003', 388, 7614), (5109, 'ST38-008', 388, 7619),
  (5110, 'ST38-002', 388, 7613), (5111, 'ST38-004', 388, 7615), (5112, 'ST38-005', 388, 7616), (5113, 'ST38-006', 388, 7617),
  (5114, 'ST38-007', 388, 7618), (5115, 'ST38-009', 388, 7620), (5116, 'ST38-010', 388, 7621), (5117, 'ST38-011', 388, 7622),
  (5118, 'ST38-012', 388, 7623), (5119, 'ST38-013', 388, 7624), (5120, 'ST38-014', 388, 7625), (5121, 'ST38-015', 388, 7626),
  (5122, 'ST38-016', 388, 7627), (5123, 'ST38-017', 388, 7628), (5124, 'ST38-002', 388, 7613), (5125, 'ST38-004', 388, 7615),
  (5126, 'ST38-005', 388, 7616), (5127, 'ST38-006', 388, 7617), (5128, 'ST38-007', 388, 7618), (5129, 'ST38-009', 388, 7620),
  (5130, 'ST38-010', 388, 7621), (5131, 'ST38-011', 388, 7622), (5132, 'ST38-012', 388, 7623), (5133, 'ST38-013', 388, 7624),
  (5134, 'ST38-014', 388, 7625), (5135, 'ST38-015', 388, 7626), (5136, 'ST38-016', 388, 7627), (5137, 'ST38-017', 388, 7628),
  (5138, 'ST38-001', 388, 7612), (5139, 'ST38-001', 388, 7612), (5140, 'ST37-007', 387, 7601), (5141, 'ST37-013', 387, 7607),
  (5142, 'ST37-007', 387, 7601), (5143, 'ST37-013', 387, 7607), (5144, 'ST37-002', 387, 7596), (5145, 'ST37-003', 387, 7597),
  (5146, 'ST37-004', 387, 7598), (5147, 'ST37-005', 387, 7599), (5148, 'ST37-006', 387, 7600), (5149, 'ST37-008', 387, 7602),
  (5150, 'ST37-009', 387, 7603), (5151, 'ST37-010', 387, 7604), (5152, 'ST37-011', 387, 7605), (5153, 'ST37-012', 387, 7606),
  (5154, 'ST37-014', 387, 7608), (5155, 'ST37-015', 387, 7609), (5156, 'ST37-016', 387, 7610), (5157, 'ST37-017', 387, 7611),
  (5158, 'ST37-002', 387, 7596), (5159, 'ST37-003', 387, 7597), (5160, 'ST37-004', 387, 7598), (5161, 'ST37-005', 387, 7599),
  (5162, 'ST37-006', 387, 7600), (5163, 'ST37-008', 387, 7602), (5164, 'ST37-009', 387, 7603), (5165, 'ST37-010', 387, 7604),
  (5166, 'ST37-011', 387, 7605), (5167, 'ST37-012', 387, 7606), (5168, 'ST37-014', 387, 7608), (5169, 'ST37-015', 387, 7609),
  (5170, 'ST37-016', 387, 7610), (5171, 'ST37-017', 387, 7611), (5172, 'ST37-001', 387, 7595), (5173, 'ST37-001', 387, 7595)),
ys as (select id from sources where name = 'yuyutei'),
expected_source_check as (
  select count(*) as matched_source_rows, min(id) as source_id,
    case when count(*) = 0 then 'unknown_expected_source_missing' else 'present' end as expected_source_status
  from sources where name = 'yuyutei'),
hist as (
  select e.cand_id, e.expected_code, e.expected_release_product_id, e.expected_base_print_id,
    y.id is not null as candidate_row_present,
    g.id as group_id, g.superseded_at is null and g.id is not null as is_current,
    g.resolution_status, g.review_status, g.release_product_id as group_release_product_id,
    g.selected_alternative_id,
    a.id as alternative_id, a.card_print_id as alternative_card_print_id, a.recommended, a.review_disposition,
    cp.official_asset_variant as alternative_print_variant, cp.release_product_id as alternative_print_release_product_id,
    g.created_at, g.updated_at, g.superseded_at, g.reviewed_at, g.resolver_version
  from expected e
  left join yuyutei_candidates y on y.id = e.cand_id
  left join source_mapping_proposal_groups g on g.source_candidate_id = e.cand_id
    and g.source_candidate_type = 'yuyutei_candidate' and g.source_id = (select id from ys)
  left join source_mapping_proposal_alternatives a on a.proposal_group_id = g.id
  left join card_prints cp on cp.id = a.card_print_id),
hist_totals as (
  select count(*) as total_rows,
    count(distinct h.cand_id) as candidates_in_result,
    count(distinct h.cand_id) filter (where h.group_id is not null) as candidates_with_any_group,
    count(distinct h.group_id) filter (where not h.is_current and h.group_id is not null) as superseded_groups_total,
    count(distinct h.cand_id) filter (where h.group_id is null) as candidates_without_group,
    count(distinct h.group_id) as groups_total
  from hist h)
select h.cand_id, h.expected_code, h.expected_release_product_id, h.expected_base_print_id, h.candidate_row_present,
  (select s.expected_source_status from expected_source_check s) as expected_source_status,
  h.group_id,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then 'unknown_expected_source_missing'
       when h.group_id is null then 'no_group' when h.is_current then 'current' else 'superseded' end as group_state,
  h.resolution_status, h.review_status, h.group_release_product_id,
  h.selected_alternative_id,
  h.alternative_id, h.alternative_card_print_id, h.recommended, h.review_disposition,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else h.alternative_id is not null and h.alternative_id = h.selected_alternative_id end as alternative_is_selected,
  h.alternative_print_variant, h.alternative_print_release_product_id,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then 'unknown_expected_source_missing'
       when h.group_id is null then 'unknown_no_group'
       when h.alternative_id is null then 'unknown_group_has_no_alternatives'
       when h.alternative_card_print_id = h.expected_base_print_id then 'expected_base_print'
       else 'changed_target' end as alternative_target_vs_expected,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then 'unknown_expected_source_missing'
       when h.group_id is null then 'unknown_no_group'
       when h.selected_alternative_id is null then 'none_selected'
       when not exists (select 1 from source_mapping_proposal_alternatives sa where sa.id = h.selected_alternative_id and sa.proposal_group_id = h.group_id) then 'selected_alternative_not_in_group'
       when (select sa.card_print_id from source_mapping_proposal_alternatives sa where sa.id = h.selected_alternative_id) = h.expected_base_print_id then 'selected_expected_base_print'
       else 'selected_changed_target' end as selected_target_vs_expected,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select count(*) from source_mapping_proposal_alternatives ga where ga.proposal_group_id = h.group_id) end as group_alternative_count,
  h.created_at, h.updated_at, h.superseded_at, h.reviewed_at, h.resolver_version,
  (select t.total_rows from hist_totals t) as rows_total,
  (select t.candidates_in_result from hist_totals t) as candidates_in_result,
  (select count(*) from expected) as expected_candidates_total,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select t.candidates_with_any_group from hist_totals t) end as candidates_with_any_group,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select t.superseded_groups_total from hist_totals t) end as superseded_groups_total,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select t.candidates_without_group from hist_totals t) end as candidates_without_group,
  case when (select s.expected_source_status from expected_source_check s) = 'unknown_expected_source_missing' then null
       else (select t.groups_total from hist_totals t) end as groups_total,
  (select count(*) from expected e where e.cand_id in (select h2.cand_id from hist h2)) as expected_candidates_in_result,
  (select count(*) from expected e where e.cand_id not in (select h2.cand_id from hist h2)) as missing_from_result
from hist h
order by h.cand_id, h.group_id nulls first, h.alternative_id nulls first;

-- st37_st38_official_variant_catalogue
with expected_codes(expected_code, expected_release_product_id, expected_base_print_id) as (values
  ('ST37-001', 387, 7595), ('ST37-002', 387, 7596), ('ST37-003', 387, 7597), ('ST37-004', 387, 7598),
  ('ST37-005', 387, 7599), ('ST37-006', 387, 7600), ('ST37-007', 387, 7601), ('ST37-008', 387, 7602),
  ('ST37-009', 387, 7603), ('ST37-010', 387, 7604), ('ST37-011', 387, 7605), ('ST37-012', 387, 7606),
  ('ST37-013', 387, 7607), ('ST37-014', 387, 7608), ('ST37-015', 387, 7609), ('ST37-016', 387, 7610),
  ('ST37-017', 387, 7611), ('ST38-001', 388, 7612), ('ST38-002', 388, 7613), ('ST38-003', 388, 7614),
  ('ST38-004', 388, 7615), ('ST38-005', 388, 7616), ('ST38-006', 388, 7617), ('ST38-007', 388, 7618),
  ('ST38-008', 388, 7619), ('ST38-009', 388, 7620), ('ST38-010', 388, 7621), ('ST38-011', 388, 7622),
  ('ST38-012', 388, 7623), ('ST38-013', 388, 7624), ('ST38-014', 388, 7625), ('ST38-015', 388, 7626),
  ('ST38-016', 388, 7627), ('ST38-017', 388, 7628)),
slots(slot, slot_order) as (values ('base', 1), ('p1', 2)),
cards as (
  select ec.expected_code, ec.expected_release_product_id, ec.expected_base_print_id, cc.id as canonical_card_id
  from expected_codes ec left join canonical_cards cc on upper(cc.card_code) = upper(ec.expected_code)),
prints as (
  select c.expected_code, p.id as print_id, p.official_asset_variant, p.release_product_id, p.language,
    p.is_active, p.verification_status, p.artwork_key is not null as artwork_key_present, p.image_url is not null as official_image_url_present
  from cards c join card_prints p on p.canonical_card_id = c.canonical_card_id),
slot_rows as (
  select c.expected_code, c.expected_release_product_id, c.expected_base_print_id, c.canonical_card_id,
    s.slot, s.slot_order, 'expected_slot' as row_kind,
    pr.print_id, pr.official_asset_variant, pr.release_product_id, pr.language, pr.is_active, pr.verification_status,
    pr.artwork_key_present, pr.official_image_url_present,
    (select count(*) from prints x where x.expected_code = c.expected_code and x.official_asset_variant = s.slot and x.release_product_id = c.expected_release_product_id) as slot_prints_in_expected_release,
    (select count(*) from prints x where x.expected_code = c.expected_code and x.official_asset_variant = s.slot and x.release_product_id is not null and x.release_product_id <> c.expected_release_product_id) as slot_prints_other_release,
    (select count(*) from prints x where x.expected_code = c.expected_code and x.official_asset_variant = s.slot and x.release_product_id is null) as slot_prints_unknown_release,
    (select count(*) from prints x where x.expected_code = c.expected_code and x.official_asset_variant is null) as prints_variant_null
  from cards c cross join slots s
  left join prints pr on pr.expected_code = c.expected_code and pr.official_asset_variant = s.slot),
extra_rows as (
  select c.expected_code, c.expected_release_product_id, c.expected_base_print_id, c.canonical_card_id,
    coalesce(pr.official_asset_variant, 'null') as slot, 3 as slot_order, 'additional_variant' as row_kind,
    pr.print_id, pr.official_asset_variant, pr.release_product_id, pr.language, pr.is_active, pr.verification_status,
    pr.artwork_key_present, pr.official_image_url_present,
    null::bigint as slot_prints_in_expected_release, null::bigint as slot_prints_other_release,
    null::bigint as slot_prints_unknown_release,
    (select count(*) from prints x where x.expected_code = c.expected_code and x.official_asset_variant is null) as prints_variant_null
  from cards c join prints pr on pr.expected_code = c.expected_code
  where pr.official_asset_variant is null or pr.official_asset_variant not in ('base', 'p1')),
combined as (
  select * from slot_rows union all select * from extra_rows),
expected_slots as (
  select c.expected_code, s.slot
  from expected_codes c cross join slots s)
select z.expected_code, z.expected_release_product_id, z.expected_base_print_id,
  z.canonical_card_id is not null as canonical_card_present,
  z.slot, z.row_kind,
  case
    when z.row_kind = 'additional_variant' then 'not_an_expected_slot'
    when z.canonical_card_id is null then 'unknown_canonical_card_missing'
    when z.slot_prints_in_expected_release > 1 then 'duplicate'
    when z.slot_prints_in_expected_release = 1 then 'present'
    when z.prints_variant_null > 0 then 'unknown_variant_null_prints_exist'
    else 'missing' end as expected_slot_status,
  case
    when z.print_id is null then 'no_row'
    when z.release_product_id is null then 'unknown_release'
    when z.release_product_id = z.expected_release_product_id then 'expected_release'
    else 'other_release' end as returned_row_release_relationship,
  coalesce(z.row_kind = 'expected_slot' and z.print_id is not null and z.release_product_id = z.expected_release_product_id, false) as returned_row_fills_expected_slot,
  z.slot_prints_other_release > 0 as expected_slot_seen_in_other_release,
  z.slot_prints_unknown_release > 0 as expected_slot_seen_with_unknown_release,
  z.print_id, z.official_asset_variant, z.release_product_id, z.language, z.is_active, z.verification_status,
  z.artwork_key_present, z.official_image_url_present,
  z.print_id is not null and z.print_id = z.expected_base_print_id as print_is_expected_base_print,
  z.slot_prints_in_expected_release, z.slot_prints_other_release, z.slot_prints_unknown_release, z.prints_variant_null,
  count(*) over () as rows_total,
  count(*) filter (where z.row_kind = 'expected_slot') over () as expected_slot_rows_total,
  count(*) filter (where z.row_kind = 'additional_variant') over () as additional_variant_rows_total,
  (select count(*) from (
     select distinct d.expected_code, d.slot from combined d where d.row_kind = 'expected_slot') q) as expected_code_slot_combinations_in_result,
  (select count(*) from expected_slots) as expected_code_slot_combinations_expected,
  (select count(*) from expected_slots es where not exists (
     select 1 from combined d where d.row_kind = 'expected_slot' and d.expected_code = es.expected_code and d.slot = es.slot)) as expected_code_slot_combinations_missing_from_result
from combined z
order by z.expected_code, z.slot_order, z.row_kind, z.print_id nulls first;
