"""Read-only staging Postgres connection for runbooks (from the session 13 handoff tools/db.py).

Destination: the pinned staging project/environment (generate_staging_state.staging_environment)
and the Postgres service's one TCP proxy. Identity: the schema fingerprint of
staging_db_read_check must pass before any query (a wrong database that answers is refused).
Every session runs with default_transaction_read_only=on and a statement timeout; the
password is masked in the Actions log and never written anywhere.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys

from ops import common  # noqa: F401  (import paths)

READ_ONLY_OPTION = "-c default_transaction_read_only=on"


def options(statement_timeout_ms=60000):
    return f"{READ_ONLY_OPTION} -c statement_timeout={int(statement_timeout_ms)} -c search_path=public"


# Every automated connection through the staging public address is encrypted (owner t789u,
# 27 Nov 2026): a missing sslmode becomes require; disable, allow, prefer, empty or unknown is
# refused, never upgraded. verify-ca and verify-full are accepted only with sslrootcert (a later
# step turns them on). An explicit keyword or URL sslmode overrides PGSSLMODE in libpq, so the
# environment cannot weaken it.
SSLMODE_FLOOR = "require"
VERIFYING_SSLMODES = ("verify-ca", "verify-full")
ACCEPTED_SSLMODES = (SSLMODE_FLOOR,) + VERIFYING_SSLMODES


def sslmode_settings(sslmode=None, sslrootcert=None):
    """{"sslmode": ...} (plus "sslrootcert") at or above the floor; anything weaker refuses."""
    if sslmode is None:
        mode = SSLMODE_FLOOR
    elif isinstance(sslmode, str) and sslmode in ACCEPTED_SSLMODES:
        mode = sslmode
    else:
        shown = sslmode if isinstance(sslmode, str) and len(sslmode) <= 16 else type(sslmode).__name__
        raise common.Refused(f"sslmode {shown!r} is weaker than {SSLMODE_FLOOR}; refused, not upgraded")
    settings = {"sslmode": mode}
    if mode in VERIFYING_SSLMODES:
        if not sslrootcert:
            raise common.Refused(f"sslmode {mode} needs sslrootcert")
        settings["sslrootcert"] = str(sslrootcert)
    elif sslrootcert:
        settings["sslrootcert"] = str(sslrootcert)
    return settings


def connect_kwargs(proxy, variables, statement_timeout_ms=60000, *, session_options=None,
                   sslmode=None, sslrootcert=None):
    """psycopg.connect keyword arguments with the sslmode floor.

    session_options defaults to the read-only options; a caller that must write (apply-migration,
    yuyu enqueue) or adds lock_timeout passes its own. Encryption is not optional for anyone."""
    built = dict(host=proxy["domain"], port=proxy["proxyPort"], user=variables["PGUSER"],
                 password=variables["PGPASSWORD"], dbname=variables["PGDATABASE"], connect_timeout=15,
                 options=options(statement_timeout_ms) if session_options is None else session_options)
    built.update(sslmode_settings(sslmode, sslrootcert))
    return built


def url_with_sslmode(url):
    """The same floor for a postgresql:// URL client: a missing sslmode query becomes require; a
    weaker one refuses. Never reads DATABASE_URL or DATABASE_PUBLIC_URL; the caller owns the URL
    (a credential) and registers it as a secret."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgresql+psycopg", "postgres"):
        raise common.Refused("not a postgresql URL")
    query = parse_qsl(parts.query, keep_blank_values=True)
    modes = [value for key, value in query if key == "sslmode"]
    if len(modes) > 1:
        raise common.Refused("more than one sslmode in the URL")
    roots = [value for key, value in query if key == "sslrootcert"]
    settings = sslmode_settings(modes[0] if modes else None, roots[0] if roots else None)
    kept = [(key, value) for key, value in query if key not in ("sslmode", "sslrootcert")]
    return urlunsplit(parts._replace(query=urlencode(kept + sorted(settings.items()))))


def url_query():
    """sqlalchemy URL.create(query=...) for a URL client built from parts: the floor."""
    return sslmode_settings()


def adopt_staging_app_environment():
    """Tell the app code a runbook runs that it is on staging, once the destination is proven.

    Staging-only evidence (retained physical artwork reviews, app.services.physical_artwork_proof)
    resolves only when the app environment is staging. Runbook jobs set none, so the resolver
    they run reported every review-resolved listing as still ambiguous (owner 2026-10-29). Called
    only after staging_environment() has pinned the staging project; any other set value refuses.
    """
    from app.settings import settings

    current = (settings.ENVIRONMENT or settings.APP_ENV or "").strip().lower()
    if current not in ("", "staging"):
        raise common.Refused(f"app environment {current!r} is not staging")
    settings.ENVIRONMENT = "staging"


# The SELECT-only ops role (docs/agent/ops_readonly_role_manifest.json, scripts/ops/readonly_role.sql).
# A read runbook uses it when it is role-only in code (ROLE_ONLY_RUNBOOKS) or listed in the
# STAGING_READONLY_RUNBOOKS variable. A selected runbook never falls back to the owner credential:
# a missing secret refuses. The variable may widen the list; it cannot shrink ROLE_ONLY_RUNBOOKS,
# and blanking it is not a rollback for a role-only runbook.
READONLY_ROLE = "atlas_ops_ro"
READONLY_USER_ENV = "STAGING_READONLY_PGUSER"
READONLY_PASSWORD_ENV = "STAGING_READONLY_PGPASSWORD"
READONLY_RUNBOOKS_ENV = "STAGING_READONLY_RUNBOOKS"
ROLE_ONLY_RUNBOOKS: frozenset[str] = frozenset({"db-diagnostic", "connection-check"})
# Read runbooks that may move to the role: the plan's ten (G6 then G7) plus role-proof.
# staging-state keeps the owner credential (it reads app_log_events free text). storage-rates,
# fleet-vs-receipt and web-smoke read no database. Write runbooks and their dry runs never use the role.
ROLE_ELIGIBLE_RUNBOOKS = frozenset({
    "db-diagnostic", "connection-check", "verify-lossless", "snkr-page-check",
    "snkr-refused-photos", "official-series-index", "bandai-label-evidence",
    "official-images-status", "capture-batch-preview", "identity-proof-check",
    "role-proof",
})
# role-proof always runs as the role (its purpose is to test the role).
ALWAYS_ROLE_RUNBOOKS = frozenset({"role-proof"})
MANIFEST_PATH = common.ROOT / "docs/agent/ops_readonly_role_manifest.json"
DBNAME_CHILD = common.ROOT / "scripts/ops/railway_dbname.py"
DBNAME_PATTERN = re.compile(r"[A-Za-z0-9_]{1,63}")
# What the database-name child may see: enough to run the Railway CLI, never a database password.
DBNAME_CHILD_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR",
                    "RAILWAY_TOKEN", "STAGING_RAILWAY_TOKEN")

_runbook: str | None = None
_expected: "Expected | None" = None
_credential_used: str | None = None


@dataclass(frozen=True)
class Expected:
    """Who a connection must be: kind is "role" or "owner"."""
    kind: str
    user: str
    database: str | None = None


def set_runbook(name):
    """run.py names the runbook before it starts; selection reads it."""
    global _runbook
    _runbook = name


def listed_runbooks():
    raw = os.environ.get(READONLY_RUNBOOKS_ENV, "")
    names = {part.strip() for part in raw.split(",") if part.strip()}
    unknown = names - ROLE_ELIGIBLE_RUNBOOKS
    if unknown:
        raise common.Refused(f"{READONLY_RUNBOOKS_ENV} names a runbook that may not use the read role")
    return names


def role_selected(runbook=None):
    name = runbook if runbook is not None else _runbook
    if name is None:
        return False
    return name in ROLE_ONLY_RUNBOOKS or name in ALWAYS_ROLE_RUNBOOKS or name in listed_runbooks()


def credential_used():
    """"role" or "owner" from the last identity check that passed, None before any."""
    return _credential_used


def database_name_from_railway(run=subprocess.run):
    """The staging database name, read by a fixed child process (scripts/ops/railway_dbname.py).

    The child gets an allowlisted environment and returns one identifier-shaped line. Anything
    else refuses with a fixed message; the child's output is never printed."""
    env = {name: os.environ[name] for name in DBNAME_CHILD_ENV if name in os.environ}
    try:
        result = run([sys.executable, str(DBNAME_CHILD)], env=env, capture_output=True, timeout=90,
                     check=False)
    except (OSError, subprocess.SubprocessError):
        raise common.Refused("database name read failed; refused") from None
    out = result.stdout.decode() if isinstance(result.stdout, bytes) else (result.stdout or "")
    if result.returncode != 0 or not out.endswith("\n") or out.count("\n") != 1:
        raise common.Refused("database name read failed; refused")
    name = out[:-1]
    if not DBNAME_PATTERN.fullmatch(name):
        raise common.Refused("database name read failed; refused")
    common.register_secret(name)
    return name


def resolve():
    """(proxy, variables) for the pinned staging Postgres. Caller must clear variables.

    On a role run the variables are the read role's, from the GitHub secrets, and the database
    name from the child above; this process never reads the Postgres service's variables."""
    global _expected
    import generate_staging_state as state

    role = role_selected()
    if role:
        user = os.environ.get(READONLY_USER_ENV, "")
        password = os.environ.get(READONLY_PASSWORD_ENV, "")
        common.register_secret(password)
        if not user or not password:
            raise common.Refused("read role credential is not configured; refused, no fallback")
        if user != READONLY_ROLE:
            raise common.Refused("read role user is not the pinned role; refused, no fallback")
    state.staging_environment()
    adopt_staging_app_environment()
    proxies = state.railway(
        f'query {{ tcpProxies(environmentId:"{state.ENVIRONMENT}", serviceId:"{state.POSTGRES}") '
        "{ domain proxyPort applicationPort } }")["tcpProxies"]
    if len(proxies) != 1 or proxies[0]["applicationPort"] != 5432:
        raise common.Refused("staging Postgres proxy is not uniquely identified")
    if role:
        database = database_name_from_railway()
        variables = {"PGUSER": user, "PGPASSWORD": password, "PGDATABASE": database}
        _expected = Expected("role", READONLY_ROLE, database)
        return proxies[0], variables
    variables = state.service_variables(state.POSTGRES)
    common.register_secret(variables.get("PGPASSWORD"))
    _expected = Expected("owner", variables.get("PGUSER") or "")
    return proxies[0], variables


def expected_identity():
    """The identity the last resolve() expects every connection it feeds to have."""
    if _expected is None:
        raise common.Refused("no credential resolved; refused")
    return _expected


def denied_tables():
    tables = json.loads(MANIFEST_PATH.read_text())["tables"]
    return sorted(name for name, entry in tables.items() if entry["class"] != "read")


IDENTITY_SQL = "select current_user, session_user, current_database()"
ROLE_FLAGS_SQL = (
    "select r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolreplication, r.rolbypassrls, "
    "(select count(*) from pg_catalog.pg_auth_members m where m.member = r.oid) "
    "from pg_catalog.pg_roles r where r.rolname = current_user"
)
# One round trip, no data: any readable denied relation or column, any write privilege in public.
PRIVILEGE_SQL = (
    "select "
    "exists (select 1 from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
    "join pg_catalog.pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped "
    "where n.nspname = 'public' and c.relname = any(%s) "
    "and has_column_privilege(c.oid, a.attnum, 'SELECT')), "
    "exists (select 1 from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
    "where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm', 'f') "
    "and has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')), "
    "has_schema_privilege('public', 'CREATE'), "
    "has_database_privilege(current_database(), 'CREATE')"
)
IDENTITY_REFUSAL = "connected identity does not match the expected credential; refused"


def owner_expected(variables):
    """The owner identity for a connection built from the Postgres service's own variables."""
    return Expected("owner", (variables or {}).get("PGUSER") or "")


def assert_expected_user(connection, expected, *, rollback=True, identity_only=False):
    """Refuse unless this connection is exactly the expected credential (every connect).

    Role: current_user and session_user are the role, the database is the one Railway names, the
    role has no elevated attribute or membership, and it can read no denied relation and write
    nothing. Owner: current_user and session_user are the owner user. The message names no role."""
    global _credential_used
    if expected.kind not in ("owner", "role"):
        raise common.Refused(IDENTITY_REFUSAL)
    current, session, database = connection.execute(IDENTITY_SQL).fetchone()
    if current != expected.user or session != current:
        raise common.Refused(IDENTITY_REFUSAL)
    if expected.kind == "role":
        if database != expected.database:
            raise common.Refused(IDENTITY_REFUSAL)
    if expected.kind == "role" and not identity_only:
        # identity_only: role-proof itself, which reports attributes and privileges as test results.
        flags = connection.execute(ROLE_FLAGS_SQL).fetchone()
        if flags is None or any(flags[:5]) or flags[5] != 0:
            raise common.Refused(IDENTITY_REFUSAL)
        privileges = connection.execute(PRIVILEGE_SQL, (denied_tables(),)).fetchone()
        if any(privileges):
            raise common.Refused(IDENTITY_REFUSAL)
    if rollback:
        # A caller inside its own transaction (rollback=False) keeps it; the reads above changed nothing.
        connection.rollback()
    _credential_used = expected.kind


def verify(connection, guard=None):
    """Fingerprint and read-only checks on a fresh connection (tuple rows)."""
    import staging_db_read_check as default_guard

    guard = guard or default_guard
    checks = guard.evaluate(guard.collect_facts(connection),
                            guard.expected_revisions_from_repo(str(common.ROOT)))
    failed = [c.name for c in checks if not c.ok]
    if failed:
        raise common.Refused("staging database fingerprint failed: " + ", ".join(failed))
    if connection.execute("show transaction_read_only").fetchone()[0] != "on":
        raise common.Refused("session is not read-only")
    connection.rollback()


def connection(row_factory=None, statement_timeout_ms=60000):
    """A verified read-only psycopg connection to staging."""
    import psycopg
    from psycopg.rows import dict_row

    proxy, variables = resolve()
    expected = expected_identity()
    try:
        kwargs = connect_kwargs(proxy, variables, statement_timeout_ms)
    finally:
        variables.clear()
    try:
        conn = psycopg.connect(**kwargs)
    except Exception as error:
        # Driver errors can carry host and user; never echo them. Class, type and SQLSTATE only.
        import generate_staging_state as state
        raise common.Refused(f"staging database connection failed ({state.db_failure_class(error)})") from None
    finally:
        kwargs.clear()
    conn.read_only = True
    assert_expected_user(conn, expected)
    verify(conn)
    conn.row_factory = row_factory or dict_row
    return conn


def engine(statement_timeout_ms=60000):
    """SQLAlchemy engine over verified read-only connections (one per checkout, no pool)."""
    import sqlalchemy
    from psycopg.rows import tuple_row

    return sqlalchemy.create_engine(
        "postgresql+psycopg://",
        creator=lambda: connection(row_factory=tuple_row, statement_timeout_ms=statement_timeout_ms),
        poolclass=sqlalchemy.pool.NullPool)
