"""sslmode floor for every automated staging Postgres client under scripts/ (owner t789u).

Unit tests for the two helpers in scripts/ops/db.py, the in-scope call sites, and a guard that
fails when a script under scripts/ opens a Postgres connection without the floor. No live
connection; no DSN, host or password in any fixture.
"""
import ast
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
from ops import common  # noqa: E402
from ops import db as ops_db  # noqa: E402

PROXY = {"domain": "example.invalid", "proxyPort": 1}


def variables():
    return {"PGUSER": "u", "PGPASSWORD": "not-a-secret", "PGDATABASE": "d"}


class KeywordHelper(unittest.TestCase):
    def test_default_is_require_and_keeps_read_only_options(self):
        kwargs = ops_db.connect_kwargs(PROXY, variables())
        self.assertEqual(kwargs["sslmode"], "require")
        self.assertNotIn("sslrootcert", kwargs)
        self.assertIn("-c default_transaction_read_only=on", kwargs["options"])
        self.assertIn("statement_timeout=60000", kwargs["options"])

    def test_weaker_modes_are_refused_not_upgraded(self):
        for mode in ("disable", "allow", "prefer", "", "unknown", "REQUIRE", 1):
            with self.subTest(mode=mode), self.assertRaises(common.Refused):
                ops_db.connect_kwargs(PROXY, variables(), sslmode=mode)

    def test_verifying_modes_need_sslrootcert(self):
        for mode in ("verify-ca", "verify-full"):
            with self.subTest(mode=mode):
                with self.assertRaises(common.Refused):
                    ops_db.connect_kwargs(PROXY, variables(), sslmode=mode)
                kwargs = ops_db.connect_kwargs(PROXY, variables(), sslmode=mode, sslrootcert="/x/root.crt")
                self.assertEqual((kwargs["sslmode"], kwargs["sslrootcert"]), (mode, "/x/root.crt"))

    def test_environment_cannot_weaken_it(self):
        # libpq reads PGSSLMODE only when the caller sets no sslmode; the builder always sets one.
        with mock.patch.dict("os.environ", {"PGSSLMODE": "disable"}):
            self.assertEqual(ops_db.connect_kwargs(PROXY, variables())["sslmode"], "require")

    def test_session_options_override_keeps_the_floor(self):
        kwargs = ops_db.connect_kwargs(PROXY, variables(), session_options="-c lock_timeout=1")
        self.assertEqual((kwargs["options"], kwargs["sslmode"]), ("-c lock_timeout=1", "require"))

    def test_refusal_never_echoes_a_long_value(self):
        with self.assertRaises(common.Refused) as caught:
            ops_db.sslmode_settings("x" * 40)
        self.assertNotIn("x" * 40, str(caught.exception))


class UrlHelper(unittest.TestCase):
    def test_missing_becomes_require(self):
        self.assertEqual(ops_db.url_with_sslmode("postgresql://u:p@h:1/d"),
                         "postgresql://u:p@h:1/d?sslmode=require")

    def test_other_query_kept_and_accepted_modes_pass(self):
        self.assertEqual(ops_db.url_with_sslmode("postgresql://h/d?application_name=a&sslmode=require"),
                         "postgresql://h/d?application_name=a&sslmode=require")
        self.assertEqual(ops_db.url_with_sslmode("postgresql://h/d?sslmode=verify-ca&sslrootcert=%2Fr"),
                         "postgresql://h/d?sslmode=verify-ca&sslrootcert=%2Fr")

    def test_weaker_or_duplicate_query_is_refused(self):
        for url in ("postgresql://h/d?sslmode=disable", "postgresql://h/d?sslmode=prefer",
                    "postgresql://h/d?sslmode=", "postgresql://h/d?sslmode=require&sslmode=disable",
                    "postgresql://h/d?sslmode=verify-full", "mysql://h/d"):
            with self.subTest(url=url), self.assertRaises(common.Refused):
                ops_db.url_with_sslmode(url)

    def test_url_query_for_url_create(self):
        self.assertEqual(ops_db.url_query(), {"sslmode": "require"})

    def test_catalogue_import_proxy_url_carries_the_floor(self):
        from ops import catalogue_import

        with mock.patch.object(common, "register_secret") as secret:
            url = catalogue_import.proxy_url(resolve=lambda: (PROXY, variables()))
        self.assertTrue(url.startswith("postgresql://") and url.endswith("?sslmode=require"))
        registered = [c.args[0] for c in secret.call_args_list]
        self.assertIn(url, registered)
        self.assertIn("postgresql+psycopg://" + url.split("://", 1)[1], registered)


class CallSites(unittest.TestCase):
    """Each in-scope keyword client passes sslmode=require to psycopg.connect."""

    def _railway(self, *_args, **_kw):
        return {"tcpProxies": [{"domain": "example.invalid", "proxyPort": 1, "applicationPort": 5432}]}

    def test_deploy_open_attempts_uses_the_floor_and_classifies_tls(self):
        import deploy_staging_collectors as deploy

        seen = {}

        def connect(**kwargs):
            seen.update(kwargs)
            raise RuntimeError("SSL SYSCALL error: EOF detected")

        with mock.patch.object(deploy.state, "railway", self._railway), \
                mock.patch.object(deploy.state, "service_variables", lambda _s: variables()), \
                mock.patch("psycopg.connect", connect):
            with self.assertRaises(deploy.state.VerificationError) as caught:
                deploy.open_attempts("x")
        self.assertEqual(seen["sslmode"], "require")
        self.assertIn("could not connect", str(caught.exception))
        self.assertNotIn("no safe slot", str(caught.exception))
        self.assertNotIn("example.invalid", str(caught.exception))

    def test_snkr_storage_canary_uses_the_floor(self):
        import snkr_storage_canary as canary

        with mock.patch.object(canary.state, "railway", self._railway), \
                mock.patch.object(canary.state, "command_json", lambda _a: variables()), \
                mock.patch.object(canary.psycopg, "connect", return_value="c") as connect:
            self.assertEqual(canary.connection(), "c")
        self.assertEqual(connect.call_args.kwargs["sslmode"], "require")

    def test_yuyu_enqueue_session_uses_the_floor(self):
        import generate_staging_state as state
        import yuyu_identity_capture_enqueue as enqueue

        with mock.patch.object(state, "staging_environment"), \
                mock.patch.object(state, "railway", self._railway), \
                mock.patch.object(state, "service_variables", lambda _s: variables()), \
                mock.patch("sqlalchemy.create_engine") as engine, mock.patch("psycopg.connect") as connect:
            enqueue.staging_session(writable=True)
            engine.call_args.kwargs["creator"]()
        self.assertEqual(connect.call_args.kwargs["sslmode"], "require")
        self.assertNotIn("default_transaction_read_only", connect.call_args.kwargs["options"])

    def test_apply_migration_classifies_connect_failure(self):
        from ops import apply_migration

        with mock.patch.object(ops_db, "resolve", return_value=(PROXY, variables())), \
                mock.patch("sqlalchemy.create_engine") as engine, \
                mock.patch("psycopg.connect", side_effect=RuntimeError("SSL error: certificate verify failed")) as connect:
            apply_migration.staging_engine(writable=False)
            with self.assertRaises(common.Refused) as caught:
                engine.call_args.kwargs["creator"]()
        self.assertEqual(connect.call_args.kwargs["sslmode"], "require")
        self.assertIn("(", str(caught.exception))


# --- guard ---------------------------------------------------------------------------------

# Named exceptions. Each says why; none is a ninth proxy client.
ALLOWLIST = {
    # t783u sent this file's tunnel / --url-env path to the cleanup PR; this PR must not change it.
    "scripts/staging_db_read_check.py",
    # Temporary (owner t789u): caller-supplied --database-url, not a tcpProxies client. Follow-up:
    # route that URL through ops.db.url_with_sslmode, or delete the script if it is dead (no
    # workflow or runbook calls it; last changed 22 Sep 2026).
    "scripts/canonicalize_snkrdunk_mapping_urls.py",
}
ACCEPTED = set(ops_db.ACCEPTED_SSLMODES)
ROUTED = ("connect_kwargs", "url_with_sslmode", "url_query")
SECRET_ONLY = ("register_secret",)


def _name(node):
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _is_routed(node):
    return isinstance(node, ast.Call) and _name(node.func) in ROUTED


def _postgres_literal(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(
        ("postgresql://", "postgresql+psycopg://", "postgres://"))


def violations(path, tree):
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    routed_names, other_names = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    (routed_names if _is_routed(node.value) else other_names).add(target.id)
    safe_names = routed_names - other_names

    def literal_mode(call):
        return any(k.arg == "sslmode" and isinstance(k.value, ast.Constant) and k.value.value in ACCEPTED
                   for k in call.keywords)

    found = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Call) and _name(node.func) == "connect" and _name(
                getattr(node.func, "value", None)) == "psycopg":
            spread = [k.value for k in node.keywords if k.arg is None]
            ok = literal_mode(node) or any(
                _is_routed(v) or (isinstance(v, ast.Name) and v.id in safe_names) for v in spread)
            if not ok:
                found.append(f"{path}:{line} psycopg.connect without the sslmode floor")
        elif isinstance(node, ast.Call) and _name(node.func) == "create_engine" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                # A dialect placeholder with creator= is checked where its connect call lives.
                if _postgres_literal(first) and not any(k.arg == "creator" for k in node.keywords) \
                        and "sslmode=" not in first.value:
                    found.append(f"{path}:{line} create_engine on a postgres URL without sslmode")
            elif not (_is_routed(first) or (isinstance(first, ast.Name) and first.id in safe_names)):
                if not (isinstance(first, ast.Name) and first.id in url_create_names):
                    found.append(f"{path}:{line} create_engine on an unrouted URL")
        elif isinstance(node, ast.Call) and _name(node.func) == "create" and _name(
                getattr(node.func, "value", None)) == "URL":
            dialect = node.args[0] if node.args else None
            if isinstance(dialect, ast.Constant) and str(dialect.value).startswith("postgres"):
                query = [k.value for k in node.keywords if k.arg == "query"]
                if not (query and _is_routed(query[0])):
                    found.append(f"{path}:{line} URL.create postgres without query=url_query()")
        elif isinstance(node, (ast.BinOp, ast.JoinedStr)):
            pieces = [node.left] if isinstance(node, ast.BinOp) else node.values[:1]
            if pieces and _postgres_literal(pieces[0]) and not isinstance(parents.get(node), ast.BinOp):
                parent = parents.get(node)
                if not (isinstance(parent, ast.Call) and _name(parent.func) in ROUTED + SECRET_ONLY):
                    found.append(f"{path}:{line} postgres URL built outside url_with_sslmode")
    return found


url_create_names = set()


def scan():
    problems = []
    for path in sorted(SCRIPTS.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if relative.startswith("scripts/tests/") or relative in ALLOWLIST:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        url_create_names.clear()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _name(
                    node.value.func) == "create" and _name(getattr(node.value.func, "value", None)) == "URL":
                url_create_names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        problems += violations(relative, tree)
    return problems


class Guard(unittest.TestCase):
    def test_every_script_postgres_client_has_the_floor(self):
        self.assertEqual(scan(), [])

    def test_allowlist_entries_exist(self):
        for relative in ALLOWLIST:
            self.assertTrue((ROOT / relative).is_file(), relative)

    def test_guard_catches_an_unrouted_client(self):
        bad = ast.parse(
            "import psycopg\n"
            "psycopg.connect(host='h')\n"
            "psycopg.connect(sslmode='prefer')\n"
            "u = 'postgresql://' + tail\n")
        self.assertEqual(len(violations("x.py", bad)), 3)

    def test_guard_accepts_the_routed_shapes(self):
        good = ast.parse(
            "import psycopg\n"
            "kwargs = ops_db.connect_kwargs(p, v)\n"
            "psycopg.connect(**kwargs)\n"
            "psycopg.connect(**ops_db.connect_kwargs(p, v))\n"
            "psycopg.connect(host='h', sslmode='require')\n"
            "u = ops_db.url_with_sslmode('postgresql://' + tail)\n"
            "create_engine('postgresql+psycopg://', creator=f)\n")
        self.assertEqual(violations("x.py", good), [])


if __name__ == "__main__":
    unittest.main()
