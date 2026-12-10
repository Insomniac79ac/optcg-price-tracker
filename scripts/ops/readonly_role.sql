-- readonly-role runbook, mode create: the fixed SQL for the SELECT-only ops role.
-- Run only by scripts/ops/readonly_role.py after the dry run, inside one transaction, as the
-- database owner, after the owner's approval in the staging-ops Environment.
-- The role name is a constant here and in readonly_role.py; no input names a role, table or SQL.
-- The password is never in this text: readonly_role.py sets it with one separate statement built
-- client-side from a SCRAM verifier. The plan hash covers this file only.
-- docs/agent/ops_readonly_role_manifest.json is the source for the table list; a CI test keeps
-- the GRANT SELECT list below equal to the manifest's read set.

CREATE ROLE atlas_ops_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 6;

-- Defaults only, never the control: the control is the absence of write privileges and CREATE.
ALTER ROLE atlas_ops_ro SET default_transaction_read_only = on;
ALTER ROLE atlas_ops_ro SET statement_timeout = '60s';
ALTER ROLE atlas_ops_ro SET search_path = public;

-- The database is the one this session is connected to, never a typed name.
DO $grant_connect$ BEGIN EXECUTE format('GRANT CONNECT ON DATABASE %I TO atlas_ops_ro', current_database()); END $grant_connect$;

GRANT USAGE ON SCHEMA public TO atlas_ops_ro;

GRANT SELECT ON
  alembic_version,
  canonical_cards,
  card_print_image_assets,
  card_prints,
  freshness_attempts,
  freshness_price_states,
  freshness_work,
  market_index_snapshot_completions,
  market_index_snapshots,
  market_value_points,
  price_observations,
  raw_snapshot_dictionaries,
  raw_snapshots,
  release_product_aliases,
  release_products,
  snkrdunk_candidates,
  snkrdunk_discovery_runs,
  source_card_mappings,
  source_collection_attempts,
  source_dispatch_budgets,
  source_mapping_proposal_alternatives,
  source_mapping_proposal_groups,
  sources,
  yuyutei_candidates,
  yuyutei_discovery_runs
  TO atlas_ops_ro;

-- app_log_events: no table grant and no column grant. Counts and sizes go through this
-- owner-owned security barrier view, which exposes eight fixed columns, the row size and one
-- extracted stop reason.
CREATE VIEW ops_ro_app_log_summary WITH (security_barrier = true) AS
  SELECT e.id, e.created_at, e.level, e.service, e.event_type,
         e.related_run_id, e.related_entity_type, e.related_entity_id,
         pg_column_size(e.*) AS row_bytes,
         e.context_json -> 'exit' ->> 'stopped_reason' AS stopped_reason
  FROM app_log_events e;

GRANT SELECT ON ops_ro_app_log_summary TO atlas_ops_ro;
