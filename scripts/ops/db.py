"""Read-only staging Postgres connection for runbooks (from the session 13 handoff tools/db.py).

Destination: the pinned staging project/environment (generate_staging_state.staging_environment)
and the Postgres service's one TCP proxy. Identity: the schema fingerprint of
staging_db_read_check must pass before any query (a wrong database that answers is refused).
Every session runs with default_transaction_read_only=on and a statement timeout; the
password is masked in the Actions log and never written anywhere.
"""
from __future__ import annotations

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


def resolve():
    """(proxy, variables) for the pinned staging Postgres. Caller must clear variables."""
    import generate_staging_state as state

    state.staging_environment()
    adopt_staging_app_environment()
    proxies = state.railway(
        f'query {{ tcpProxies(environmentId:"{state.ENVIRONMENT}", serviceId:"{state.POSTGRES}") '
        "{ domain proxyPort applicationPort } }")["tcpProxies"]
    if len(proxies) != 1 or proxies[0]["applicationPort"] != 5432:
        raise common.Refused("staging Postgres proxy is not uniquely identified")
    variables = state.service_variables(state.POSTGRES)
    common.register_secret(variables.get("PGPASSWORD"))
    return proxies[0], variables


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
