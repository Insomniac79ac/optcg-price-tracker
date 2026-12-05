"""Run one named, reviewed SQL file from scripts/diagnostics/ over a read-only staging session.

A diagnostic file holds one or more statements, each introduced by a `-- name` line and ended
by `;` (the format of docs/agent/evidence/staging-state-read.sql). Every statement must be a
SELECT or WITH query and may not contain a write or session keyword; the read-only
transaction (default_transaction_read_only=on) remains the enforcement. `{{ELIGIBLE}}` expands
to the shared operational-health population (app.services.operational_health_sql.ELIGIBLE).
Adding a diagnostic is a reviewed PR; there is no free-form SQL input. The only value input is the
optional bounded `print_ids` list, bound as a parameter (SEC-001 R13).
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from ops import common

DIRECTORY = common.ROOT / "scripts/diagnostics"
# Rows small enough for the ops-summary annotations (9 x 4000 bytes; measured here as ASCII-escaped
# JSON, which is never shorter than the UTF-8 the annotations carry) go into the summary, so
# an agent reads them over REST; a larger statement keeps only its count (rows in the artifact).
INLINE_CHARS = 18000
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
FORBIDDEN = re.compile(
    r"\b(insert|update|delete|merge|upsert|truncate|drop|alter|create|grant|revoke|copy|vacuum|analyze"
    r"|reindex|cluster|lock|set|reset|begin|commit|rollback|savepoint|call|do|execute|prepare|listen|notify"
    r"|refresh|security|pg_terminate_backend|pg_cancel_backend|pg_reload_conf|lo_import|lo_export"
    r"|pg_read_\w+|pg_ls_\w+|pg_stat_file|lo_get|current_setting|dblink\w*|nextval|setval|set_config|pg_notify"
    r"|pg_advisory\w*|pg_try_advisory\w*|txid_current|pg_switch_wal|pg_create\w*|pg_drop\w*"
    # SEC-001 R13: functions that run a query given as text, or read a table named at run time.
    r"|query_to_xml\w*|cursor_to_xml\w*|table_to_xml\w*|schema_to_xml\w*|database_to_xml\w*"
    r"|ts_stat|ts_rewrite|crosstab\w*|connectby"
    # A regclass/regproc cast resolves a name built from string pieces at run time.
    r"|regclass|regproc|regprocedure)\b"
    # to_reg*() resolves a name given as text; Postgres accepts a space before the paren
    # (CP security 19377ff: `to_regclass ('x')` must be refused) and the quoted name "to_regclass".
    r"|\bto_reg\w+\"?\s*\(", re.I)
# Literal forms the '...' stripper below misreads (SEC-001 R13). Checked on the comment-stripped
# text before literals are blanked. E'' only at a token start, so the plain literal 'e' passes.
# A dollar tag may hold any non-ASCII character, as the server allows, not only \w.
LITERAL_FORMS = re.compile(r"(?<![\w'])[eE]'|\b[uU]&['\"]|\$[\w\u0080-\U0010ffff]*\$|/\*")
# Results land in public Actions logs and artifacts: a diagnostic may not name a user-data table
# or a credential column (SEC-001 R13). A lint, not a control; the database role is the control.
# app_log_events stays readable for counts and sizes, never its free-text columns.
SENSITIVE = re.compile(
    r"\b(users|user_preferences|watchlist_entries|wishlist_items|alert_rules|alert_events"
    r"|collector_activity_events|collector_groups|collector_notes|collector_tags|collection_entries"
    r"|collection_entry_events|collection_items|collection_item_groups|collection_item_tags"
    r"|collection_value_points|saved_views|search_history|dashboard_preferences"
    r"|portfolio_valuation_snapshots|grading_submissions|file_jobs"
    r"|email|password|password_hash|secret|token|access_token|refresh_token|google_sub|pgpassword"
    r"|context_json|traceback)\b", re.I)
APP_LOG_TEXT = re.compile(r"\bmessage\b", re.I)
# System catalogs and views that hold role credentials, user mappings or other sessions' query text
# never go into a public result either. pg_roles stays readable (its password column is masked) and
# its password column name is refused anyway.
SYSTEM_CATALOG = re.compile(
    r"\b(pg_authid|pg_shadow|pg_user_mapping\w*|user_mapping\w*|pg_stat_activity|pg_stat_statements\w*"
    r"|pg_stat_get_activity|pg_stat_get_backend_activity|pg_subscription\w*|pg_largeobject\w*"
    r"|pg_file_settings|pg_hba_file_rules|pg_ident_file_mappings|pg_settings|rolpassword)\b", re.I)
# Optional bounded input (SEC-001 R13): a statement declares it with this placeholder, and the
# value is bound as a SQL parameter (an int array), never formatted into the SQL text.
PRINT_IDS = "%(print_ids)s"
PRINT_IDS_MAX = 50
PRINT_ID = re.compile(r"[1-9][0-9]{0,9}")


def available():
    return sorted(p.stem for p in DIRECTORY.glob("*.sql") if NAME.fullmatch(p.stem))


def fragments():
    from app.services.operational_health_sql import ELIGIBLE

    return {"ELIGIBLE": ELIGIBLE}


def _strip_comments(sql):
    return re.sub(r"--[^\n]*", "", sql)


def _quoted_identifier_with_quote(sql):
    """The first double-quoted identifier that holds a single quote, or None.

    Keeps literal blanking unambiguous: identifiers stay plain. Walks the text once, honouring
    '' and \"\" escapes."""
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            if c == '"' and "'" in sql[i + 1:j]:
                return sql[i:j + 1]
            i = j + 1
        else:
            i += 1
    return None


def parse(text, expand=None):
    """{name: sql} or Refused. Validation runs on the file text, before expansion."""
    statements = dict(re.findall(r"^-- ([a-z0-9_]+)\n(.*?);\s*$", text, re.M | re.S))
    if not statements:
        raise common.Refused("no named statements")
    out = {}
    for name, sql in statements.items():
        body = _strip_comments(sql).strip()
        if not body.lower().startswith(("select", "with")):
            raise common.Refused(f"{name}: only SELECT/WITH statements")
        if ";" in body:
            raise common.Refused(f"{name}: one statement per name")
        form = LITERAL_FORMS.search(body)
        if form:
            raise common.Refused(f"{name}: escape, Unicode or dollar-quoted literal or block comment {form.group(0)!r}")
        quoted = _quoted_identifier_with_quote(body)
        if quoted:
            raise common.Refused(f"{name}: a quoted identifier may not hold a single quote")
        blanked = re.sub(r"'[^']*'", "''", body)
        hit = FORBIDDEN.search(blanked)
        if hit:
            raise common.Refused(f"{name}: forbidden keyword {hit.group(0)!r}")
        hit = SENSITIVE.search(blanked)
        if hit or (re.search(r"\bapp_log_events\b", blanked, re.I) and APP_LOG_TEXT.search(blanked)):
            word = hit.group(0) if hit else "message"
            raise common.Refused(f"{name}: names a user-data table or credential column {word!r}")
        hit = SYSTEM_CATALOG.search(blanked)
        if hit:
            raise common.Refused(f"{name}: names a role, user mapping or session catalog {hit.group(0)!r}")
        if "%" in body.replace(PRINT_IDS, "") and PRINT_IDS in body:
            raise common.Refused(f"{name}: a statement with {PRINT_IDS} may not use another %")
        for key in re.findall(r"\{\{(\w+)\}\}", body):
            if expand is None or key not in expand:
                raise common.Refused(f"{name}: unknown fragment {key}")
            body = body.replace("{{" + key + "}}", expand[key])
        out[name] = body
    return out


def load(name):
    if not NAME.fullmatch(name or "") or name not in available():
        raise common.Refused(f"unknown diagnostic {name!r}; available: {', '.join(available())}")
    text = (DIRECTORY / f"{name}.sql").read_text()
    return parse(text, fragments() if "{{" in text else None)


def parse_print_ids(raw):
    """[] for empty, else up to PRINT_IDS_MAX distinct positive integers from a comma-separated string."""
    items = [p.strip() for p in (raw or "").split(",")] if (raw or "").strip() else []
    if any(not PRINT_ID.fullmatch(p) for p in items):
        raise common.Refused("print_ids: comma-separated positive integers only")
    ids = [int(p) for p in items]
    if len(ids) > PRINT_IDS_MAX:
        raise common.Refused(f"print_ids: at most {PRINT_IDS_MAX} ids, got {len(ids)}")
    if len(set(ids)) != len(ids):
        raise common.Refused("print_ids: duplicate id")
    return ids


def declares_print_ids(statements):
    return any(PRINT_IDS in sql for sql in statements.values())


def execute(conn, statements, row_limit=500, print_ids=()):
    out = {}
    for name, sql in statements.items():
        if PRINT_IDS in sql:
            cursor = conn.execute(sql, {"print_ids": list(print_ids)})
        else:
            cursor = conn.execute(sql)
        rows = cursor.fetchmany(row_limit + 1)
        out[name] = {"rows": rows[:row_limit], "truncated": len(rows) > row_limit}
    conn.rollback()
    return out


def run(out_dir, name, print_ids=""):
    from ops import db as ops_db

    statements = load(name)
    ids = parse_print_ids(print_ids)
    if ids and not declares_print_ids(statements):
        raise common.Refused(f"diagnostic {name!r} takes no print_ids")
    with ops_db.connection() as conn:
        result = execute(conn, statements, print_ids=ids)
    common.write_json(Path(out_dir) / f"diagnostic-{name}.json",
                      {"diagnostic": name, "read_only": True, "database_writes": 0, "results": result})
    return {"diagnostic": name, "statements": {k: len(v["rows"]) for k, v in result.items()},
            "truncated": sorted(k for k, v in result.items() if v["truncated"]), **inline(result)}


def inline(result, limit=INLINE_CHARS):
    """{"rows": {name: {columns, rows}}, "rows_omitted": [...]}, statements in order until the budget is spent."""
    rows, omitted, used = {}, [], 0
    for name, value in result.items():
        table = {"columns": list(value["rows"][0]) if value["rows"] else [],
                 "rows": [list(row.values()) for row in value["rows"]]}
        size = len(json.dumps(table, separators=(",", ":"), default=common.json_default))
        if used + size > limit:
            omitted.append(name)
            continue
        rows[name] = table
        used += size
    return {"rows": rows, "rows_omitted": omitted}
