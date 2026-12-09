"""readonly-role (ops-write): create, disable or drop the SELECT-only ops role. Owner-gated.

Route B only: fixed SQL (scripts/ops/readonly_role.sql for create, fixed statements below for
disable and drop), the role name a constant, no input naming a role, table or SQL. The dry run
reads the pre-flight facts as booleans and counts (no names, no rows), checks the database name
Railway gives against the connected database, and prints the plan SHA-256. The apply needs that
SHA-256 (expected_sha256), the owner's approval in staging-ops, and a clean pre-flight; any
unexpected value refuses. The password is never in the plan text: it is turned into a SCRAM
verifier client-side and set by one separate statement; both are masked and kept out of outputs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

from ops import common
from ops import db as ops_db

ROLE = ops_db.READONLY_ROLE
VIEW = "ops_ro_app_log_summary"
SQL_PATH = common.ROOT / "scripts/ops/readonly_role.sql"
MODES = ("create", "disable", "drop")
STATEMENT_TIMEOUT_MS = 60000
LOCK_TIMEOUT_MS = 10000

DISABLE_SQL = (
    f"ALTER ROLE {ROLE} NOLOGIN;\n"
    f"SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE usename = '{ROLE}';\n"
)
DROP_SQL = (
    f"DROP VIEW IF EXISTS {VIEW};\n"
    f"DROP OWNED BY {ROLE};\n"
    f"DROP ROLE {ROLE};\n"
)

# Pre-flight facts: booleans and counts only. Names never leave the database.
PREFLIGHT_SQL = f"""
select
  current_setting('server_version_num')::int as server_version_num,
  exists (select 1 from pg_roles where rolname = '{ROLE}') as role_exists,
  exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
          where n.nspname = 'public' and c.relname = '{VIEW}') as view_exists,
  (select count(*) from pg_roles where rolsuper and rolname <> current_user) as other_superusers,
  (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace,
          lateral aclexplode(c.relacl) a
   where n.nspname = 'public' and a.grantee = 0) as public_relation_grants,
  (select count(*) from pg_attribute a join pg_class c on c.oid = a.attrelid
          join pg_namespace n on n.oid = c.relnamespace
   where n.nspname = 'public' and a.attacl is not null) as column_acls,
  (select count(*) from pg_default_acl) as default_acls,
  (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where n.nspname = 'public' and c.relkind in ('v', 'm') and c.relname <> '{VIEW}') as other_views,
  (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where n.nspname = 'public' and c.relrowsecurity) as rls_tables,
  (select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace
   where p.prosecdef and n.nspname not in ('pg_catalog', 'information_schema')) as definer_functions,
  (select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace
   where n.nspname not in ('pg_catalog', 'information_schema')
     and has_function_privilege('public', p.oid, 'EXECUTE')) as nonsystem_functions_public_exec,
  (select count(*) from pg_extension
   where extname in ('dblink', 'file_fdw', 'postgres_fdw', 'adminpack')) as remote_or_file_extensions,
  has_schema_privilege('public', 'public', 'CREATE') as public_can_create_in_schema,
  has_database_privilege('public', current_database(), 'TEMP') as public_has_temp,
  (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where n.nspname = 'public' and c.relkind in ('r', 'p')) as public_table_count,
  (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where n.nspname = 'public' and c.relkind in ('r', 'p') and c.relname <> all(%(manifest)s)) as tables_not_in_manifest,
  (select count(*) from unnest(%(manifest)s::text[]) t(name)
   where not exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
                     where n.nspname = 'public' and c.relname = t.name)) as manifest_tables_missing
"""

# Every value the apply accepts; anything else refuses (B4). public_has_temp is reported only.
EXPECTED = {
    "other_superusers": 0, "public_relation_grants": 0, "column_acls": 0, "default_acls": 0,
    "other_views": 0, "rls_tables": 0, "definer_functions": 0, "nonsystem_functions_public_exec": 0,
    "remote_or_file_extensions": 0,
    "public_can_create_in_schema": False, "tables_not_in_manifest": 0, "manifest_tables_missing": 0,
    "database_name_matches": True,
}
EXPECTED_BY_MODE = {
    "create": {"role_exists": False, "view_exists": False},
    "disable": {"role_exists": True},
    "drop": {"role_exists": True},
}


def manifest_tables():
    return sorted(json.loads(ops_db.MANIFEST_PATH.read_text())["tables"])


def plan_text(mode):
    if mode not in MODES:
        raise common.Refused(f"readonly-role mode must be one of {', '.join(MODES)}")
    if mode == "create":
        return SQL_PATH.read_text()
    return DISABLE_SQL if mode == "disable" else DROP_SQL


def plan_sha256(mode):
    return hashlib.sha256(f"readonly-role {mode}\n{plan_text(mode)}".encode()).hexdigest()


def statements(text):
    """Statements end with ';' at the end of a line; comments are dropped. The DO block's inner
    ';' is mid-line, so it stays one statement."""
    body = "\n".join(line.split("--", 1)[0] for line in text.splitlines())
    return [s.strip() for s in re.split(r";[ \t]*(?:\n|$)", body) if s.strip()]


def preflight_facts(conn, database_name):
    row = conn.execute(PREFLIGHT_SQL, {"manifest": manifest_tables()}).fetchone()
    names = ["server_version_num", "role_exists", "view_exists", "other_superusers",
             "public_relation_grants", "column_acls", "default_acls", "other_views", "rls_tables",
             "definer_functions", "nonsystem_functions_public_exec", "remote_or_file_extensions",
             "public_can_create_in_schema",
             "public_has_temp", "public_table_count", "tables_not_in_manifest", "manifest_tables_missing"]
    facts = dict(zip(names, (row[n] if isinstance(row, dict) else row[i] for i, n in enumerate(names))))
    current = conn.execute("select current_database()").fetchone()
    current = current["current_database"] if isinstance(current, dict) else current[0]
    facts["database_name_matches"] = database_name == current
    facts["manifest_table_count"] = len(manifest_tables())
    return facts


def unexpected(facts, mode):
    wanted = dict(EXPECTED, **EXPECTED_BY_MODE[mode])
    return sorted(name for name, value in wanted.items() if facts.get(name) != value)


def check_apply(apply, expected_sha256, sha):
    if not apply:
        return
    if not (isinstance(expected_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
        raise common.Refused("apply needs expected_sha256: the plan SHA-256 from the dry run")
    if expected_sha256 != sha:
        raise common.Refused("the plan differs from the dry run's (expected_sha256); dry run again")


def role_password():
    user = os.environ.get(ops_db.READONLY_USER_ENV, "")
    password = os.environ.get(ops_db.READONLY_PASSWORD_ENV, "")
    common.register_secret(password)
    if user != ROLE or len(password) < 24:
        raise common.Refused("read role secrets are missing or do not match the pinned role")
    return password


def owner_connection():
    """Writable owner connection to the pinned staging database, identity checked as the owner."""
    import psycopg

    proxy, variables = ops_db.resolve()
    expected = ops_db.expected_identity()
    if expected.kind != "owner":
        raise common.Refused("readonly-role runs only on the owner credential")
    try:
        kwargs = ops_db.connect_kwargs(
            proxy, variables, session_options=(
                f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c lock_timeout={LOCK_TIMEOUT_MS} "
                "-c search_path=public"))
    finally:
        variables.clear()
    try:
        conn = psycopg.connect(**kwargs)
    except Exception as error:
        from generate_staging_state import db_failure_class
        raise common.Refused(f"staging database connection failed ({db_failure_class(error)})") from None
    finally:
        kwargs.clear()
    ops_db.assert_expected_user(conn, expected)
    return conn


def fingerprint(conn):
    """The staging fingerprint on the writable owner connection.

    Its first check wants a read-only session, so the connection is made read-only for the check
    only, then put back. psycopg changes read_only only outside a transaction, so each switch has
    a rollback before it; execute() needs the original writable setting afterwards."""
    import staging_db_read_check as guard

    expected = guard.expected_revisions_from_repo(str(common.ROOT))
    conn.rollback()
    previous = conn.read_only
    conn.read_only = True
    try:
        checks = guard.evaluate(guard.collect_facts(conn), expected)
    finally:
        conn.rollback()
        conn.read_only = previous
    failed = [c.name for c in checks if not c.ok]
    if failed:
        raise common.Refused("staging database fingerprint failed: " + ", ".join(failed))


def set_password(conn, password):
    from psycopg import sql

    verifier = conn.pgconn.encrypt_password(password.encode(), ROLE.encode(), b"scram-sha-256").decode()
    common.register_secret(verifier)
    conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(verifier)))


def execute(conn, mode, password=None):
    with conn.transaction():
        for statement in statements(plan_text(mode)):
            conn.execute(statement)
        if mode == "create":
            set_password(conn, password)


def run(out_dir, *, mode="", apply=False, expected_sha256="", connect=owner_connection,
        database_name=ops_db.database_name_from_railway):
    sha = plan_sha256(mode)
    check_apply(apply, expected_sha256, sha)
    password = role_password() if apply and mode == "create" else None
    name = database_name()
    conn = connect()
    try:
        fingerprint(conn)
        facts = preflight_facts(conn, name)
        conn.rollback()
        problems = unexpected(facts, mode)
        result = {"mode": mode, "plan_sha256": sha, "plan_sha256_short": sha[:8],
                  "statements": len(statements(plan_text(mode))), "preflight": facts,
                  "unexpected": problems, "applied": False}
        if apply:
            if problems:
                raise common.Refused("pre-flight has unexpected values: " + ", ".join(problems))
            execute(conn, mode, password)
            result["applied"] = True
            after = preflight_facts(conn, name)
            conn.rollback()
            result["role_exists_after"] = after["role_exists"]
        common.write_json(out_dir / "readonly-role.json", result)
        result["ok"] = not problems
        return result
    finally:
        conn.close()
