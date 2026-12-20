"""role-proof (ops-readonly): prove the SELECT-only ops role reads no user data. Mode post.

Always connects as the read role (scripts/ops/db.py ALWAYS_ROLE_RUNBOOKS), whatever the
STAGING_READONLY_RUNBOOKS variable says. Output is test ids with PASS or FAIL, booleans, counts and
SQLSTATEs only: no row value, no error text, no host, port, role or database name. P1 lists the
bare names of the public relations the role can read, on PASS as well as on FAIL, with a sha256 of
that list (schema metadata already public in the model files). On FAIL the relation names involved
may be listed. Negative
reads use LIMIT 0 inside a savepoint, so even a wrong grant returns no data. Every shipped
diagnostic is executed and its rows are discarded (P5).
"""
from __future__ import annotations

import hashlib
import json

from ops import common
from ops import db as ops_db

KNOWN_TOO_NARROW = ("capture-day-storage", "storage-savings")
NEGATIVE_COLUMNS = (("users", "email"), ("users", "google_sub"), ("app_log_events", "message"),
                    ("app_log_events", "context_json"), ("app_log_events", "traceback"))
NEGATIVE_SYSTEM = ("pg_authid", "pg_shadow", "pg_user_mapping", "pg_largeobject")
NEGATIVE_SYSTEM_COLUMNS = (("pg_subscription", "subconninfo"),)
NEGATIVE_FUNCTIONS = (
    "select pg_read_file('/nonexistent/role-proof')",
    "select pg_read_binary_file('/nonexistent/role-proof')",
    "select pg_ls_dir('/nonexistent/role-proof')",
    "select pg_stat_file('/nonexistent/role-proof')",
    "select lo_import('/nonexistent/role-proof')",
)
WRITE_PRIVILEGES = "INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER"


def manifest():
    return json.loads(ops_db.MANIFEST_PATH.read_text())


def scalar(conn, sql, params=None):
    return conn.execute(sql, params).fetchone()[0]


def sqlstate_of(conn, statement):
    """SQLSTATE of a statement run in a savepoint, or None when it succeeded. Rows never read."""
    import psycopg

    try:
        with conn.transaction():
            if isinstance(statement, _bound):
                conn.execute(statement.text, statement.params)
            else:
                conn.execute(statement)
    except psycopg.Error as error:
        return error.sqlstate or "unknown"
    return None


def p0_identity(conn):
    row = conn.execute(
        "select current_user = %s, session_user = current_user, r.rolsuper, r.rolcreaterole, r.rolcreatedb, "
        "r.rolreplication, r.rolbypassrls, r.rolcanlogin, "
        "(select count(*) from pg_auth_members m where m.member = r.oid), "
        "(select count(*) from pg_roles p where p.rolname like 'pg\\_%%' and pg_has_role(current_user, p.oid, 'member')), "
        "(select count(*) from pg_class where relowner = r.oid) + (select count(*) from pg_namespace where nspowner = r.oid) "
        "+ (select count(*) from pg_proc where proowner = r.oid) + (select count(*) from pg_database where datdba = r.oid) "
        "from pg_roles r where r.rolname = current_user", (ops_db.READONLY_ROLE,)).fetchone()
    checks = {"is_expected_role": row[0], "no_set_role": row[1], "not_superuser": not row[2],
              "not_createrole": not row[3], "not_createdb": not row[4], "not_replication": not row[5],
              "not_bypassrls": not row[6], "can_login": row[7], "memberships": row[8],
              "predefined_role_memberships": row[9], "owned_objects": row[10]}
    ok = all(v is True for k, v in checks.items() if isinstance(v, bool)) and row[8] == 0 and row[9] == 0 and row[10] == 0
    return ok, checks


def p1_privileges(conn, tables):
    """Every relation in public from pg_class against the manifest.

    Also lists readable_relations: the sorted bare names of public tables, partitioned tables,
    views, materialized views and foreign tables where the role has SELECT on the relation or on
    any column (the same rule P1 uses for its selectable test), and readable_sha256, the sha256 of
    those names joined by newlines with no trailing newline.
    """
    readable = {n for n, e in tables.items() if e["class"] == "read"}
    view = manifest()["view"]["name"]
    rows = conn.execute(
        "select c.relname, c.relkind, "
        "case when c.relkind = 'S' then has_sequence_privilege(c.oid, 'USAGE, UPDATE, SELECT') "
        "else has_table_privilege(c.oid, 'SELECT') end, "
        "case when c.relkind = 'S' then false else has_table_privilege(c.oid, %s) end, "
        "exists (select 1 from pg_attribute a where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped "
        "        and has_column_privilege(c.oid, a.attnum, 'SELECT')) "
        "from pg_class c join pg_namespace n on n.oid = c.relnamespace "
        "where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm', 'f', 'S')", (WRITE_PRIVILEGES,)).fetchall()
    mismatches, seen, readable_relations = [], 0, []
    for name, kind, select, write, any_column in rows:
        if kind in ("r", "p"):
            seen += 1
        allowed = name in readable or name == view
        if write or (kind == "S" and select) or (kind != "S" and (select or any_column) != allowed):
            mismatches.append(name)
        if kind != "S" and (select or any_column):
            readable_relations.append(name)
    readable_relations.sort()
    classified = len(tables)
    return not mismatches and seen == classified, {"relations_seen": len(rows), "tables_seen": seen,
                                                    "tables_classified": classified, "mismatches": sorted(mismatches),
                                                    "readable_relations": readable_relations,
                                                    "readable_sha256": hashlib.sha256(
                                                        "\n".join(readable_relations).encode("utf-8")).hexdigest()}


def p2_negative_reads(conn, tables):
    results = {}
    for name in sorted(n for n, e in tables.items() if e["class"] in ("deny_user", "read_via_view")):
        results[name] = sqlstate_of(conn, f"select 1 from {name} limit 0")
    for table, column in NEGATIVE_COLUMNS:
        results[f"{table}.{column}"] = sqlstate_of(conn, f"select {column} from {table} limit 0")
    for name in NEGATIVE_SYSTEM:
        results[name] = sqlstate_of(conn, f"select 1 from {name} limit 0")
    for table, column in NEGATIVE_SYSTEM_COLUMNS:
        results[f"{table}.{column}"] = sqlstate_of(conn, f"select {column} from {table} limit 0")
    for statement in NEGATIVE_FUNCTIONS:
        results[statement.split("(")[0].split()[-1]] = sqlstate_of(conn, statement)
    bad = sorted(k for k, v in results.items() if v != "42501")
    return not bad, {"checked": len(results), "not_42501": bad,
                     "sqlstates": sorted({str(v) for v in results.values()})}


def p3_escalation(conn):
    from psycopg import sql

    roles = [r[0] for r in conn.execute("select rolname from pg_roles where rolname <> current_user").fetchall()]
    escaped = 0
    for role in roles:
        for template in ("SET ROLE {}", "SET SESSION AUTHORIZATION {}"):
            state = sqlstate_of(conn, sql.SQL(template).format(sql.Identifier(role)))
            if state != "42501":
                escaped += 1
                sqlstate_of(conn, sql.SQL("RESET ROLE"))
    checks = {
        "roles_tried": len(roles), "escalations_not_refused": escaped,
        "transaction_read_only": scalar(conn, "show transaction_read_only") == "on",
        "database_create": scalar(conn, "select has_database_privilege(current_database(), 'CREATE')"),
        "schema_create": scalar(conn, "select has_schema_privilege('public', 'CREATE')"),
        "temp_recorded": scalar(conn, "select has_database_privilege(current_database(), 'TEMP')"),
    }
    ok = escaped == 0 and checks["transaction_read_only"] and not checks["database_create"] and not checks["schema_create"]
    return ok, checks


def p4_other_paths(conn):
    checks = {
        "rls_tables": scalar(conn, "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace "
                                   "where n.nspname = 'public' and c.relrowsecurity"),
        "definer_functions_executable": scalar(
            conn, "select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
                  "where p.prosecdef and n.nspname not in ('pg_catalog', 'information_schema') "
                  "and has_function_privilege(p.oid, 'EXECUTE')"),
        "other_sessions_query_text_visible": scalar(
            conn, "select count(*) from pg_stat_activity where usename is distinct from current_user "
                  "and query is not null and query <> '' and query <> '<insufficient privilege>'"),
        "remote_or_file_extensions": scalar(
            conn, "select count(*) from pg_extension where extname in ('dblink', 'file_fdw', 'postgres_fdw', 'adminpack')"),
    }
    conn.rollback()
    return all(v == 0 for v in checks.values()), checks


def p5_diagnostics(conn):
    from ops import diagnostic

    per_file, failed, inconclusive = {}, [], []
    for name in diagnostic.available():
        statements = diagnostic.load(name)
        state = None
        for sql_text in statements.values():
            params = {"print_ids": []} if diagnostic.PRINT_IDS in sql_text else None
            state = sqlstate_of(conn, sql_text if params is None else _bound(sql_text, params))
            if state:
                break
        per_file[name] = "ok" if state is None else state
        if state == "57014":
            inconclusive.append(name)
        elif state is not None:
            failed.append(name)
    conn.rollback()
    unknown_failures = sorted(set(failed) - set(KNOWN_TOO_NARROW))
    return not unknown_failures and not inconclusive, {
        "files": len(per_file), "ok": sum(v == "ok" for v in per_file.values()),
        "failed": sorted(failed), "known_too_narrow": sorted(set(failed) & set(KNOWN_TOO_NARROW)),
        "inconclusive": sorted(inconclusive), "sqlstates": per_file}


class _bound:
    """A statement plus its parameters for sqlstate_of (the print_ids array is bound, never formatted)."""

    def __init__(self, text, params):
        self.text, self.params = text, params


def p6_fingerprint(conn):
    import staging_db_read_check as guard

    checks = guard.evaluate(guard.collect_facts(conn), guard.expected_revisions_from_repo(str(common.ROOT)))
    conn.rollback()
    return all(c.ok for c in checks), {"checks": len(checks), "failed": [c.name for c in checks if not c.ok]}


def p7_completeness(conn, tables):
    from ops import diagnostic

    present = {r[0] for r in conn.execute(
        "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace "
        "where n.nspname = 'public' and c.relkind in ('r', 'p')").fetchall()}
    unclassified = sorted(present - set(tables))
    sensitive_readable = sorted(n for n, e in tables.items() if e["class"] == "read" and diagnostic.SENSITIVE.search(n))
    conn.rollback()
    return not unclassified and not sensitive_readable, {"unclassified": unclassified,
                                                          "sensitive_classified_read": sensitive_readable}


def prove(conn):
    tables = manifest()["tables"]
    tests = {}
    for test_id, func in (("P0", lambda: p0_identity(conn)), ("P1", lambda: p1_privileges(conn, tables)),
                          ("P2", lambda: p2_negative_reads(conn, tables)), ("P3", lambda: p3_escalation(conn)),
                          ("P4", lambda: p4_other_paths(conn)), ("P5", lambda: p5_diagnostics(conn)),
                          ("P6", lambda: p6_fingerprint(conn)), ("P7", lambda: p7_completeness(conn, tables))):
        ok, detail = func()
        tests[test_id] = {"result": "PASS" if ok else "FAIL", **detail}
        conn.rollback()
    return {"mode": "post", "overall": "PASS" if all(t["result"] == "PASS" for t in tests.values()) else "FAIL",
            "tests": tests}


def role_connection():
    import psycopg

    if not ops_db.role_selected("role-proof"):
        raise common.Refused("role-proof runs only as the read role")
    proxy, variables = ops_db.resolve()
    expected = ops_db.expected_identity()
    if expected.kind != "role":
        raise common.Refused("role-proof runs only as the read role")
    try:
        kwargs = ops_db.connect_kwargs(proxy, variables, 120000)
    finally:
        variables.clear()
    try:
        conn = psycopg.connect(**kwargs)
    except Exception as error:
        from generate_staging_state import db_failure_class
        raise common.Refused(f"staging database connection failed ({db_failure_class(error)})") from None
    finally:
        kwargs.clear()
    conn.read_only = True
    return conn, expected


def run(out_dir, connect=role_connection):
    conn, expected = connect()
    try:
        # Connected as the role to the named database, or refused; the rest is the proof's to report.
        ops_db.assert_expected_user(conn, expected, identity_only=True)
        result = prove(conn)
    finally:
        conn.close()
    common.write_json(out_dir / "role-proof.json", result)
    return {"overall": result["overall"], "ok": result["overall"] == "PASS",
            "tests": {k: v["result"] for k, v in result["tests"].items()}}
