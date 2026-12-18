"""Read role credential selection, the database-name child and the identity check.

Offline: selection with no fallback, the role path never reads the Postgres service's variables,
the child's output is accepted only as one identifier line, and the child's environment carries no
database password. On Postgres (OPS_TEST_POSTGRES_URL, CI sets REQUIRE_POSTGRES=1): the identity
check passes the correct role and refuses a wrong user, a superuser, a member role, an over-grant
of one user column, a write grant and a database mismatch.
"""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import common, db  # noqa: E402
import generate_staging_state as state  # noqa: E402

PROXY = [{"domain": "proxy.example", "proxyPort": 1234, "applicationPort": 5432}]


def child_result(stdout, code=0):
    return subprocess.CompletedProcess(["x"], code, stdout=stdout.encode(), stderr=b"")


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(db.set_runbook, None)
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (db.READONLY_USER_ENV, db.READONLY_PASSWORD_ENV, db.READONLY_RUNBOOKS_ENV):
            os.environ.pop(name, None)

    def test_only_the_two_role_only_runbooks_are_selected_by_default(self):
        db.set_runbook("db-diagnostic")
        self.assertTrue(db.role_selected())
        db.set_runbook(None)
        self.assertFalse(db.role_selected())
        for name in ("db-diagnostic", "connection-check", "role-proof"):
            self.assertTrue(db.role_selected(name), name)
        for name in ("staging-state", "storage-rates", "verify-lossless", "snkr-page-check",
                     "identity-proof-check", "catalogue-import", "readonly-role", "nonsense"):
            self.assertFalse(db.role_selected(name), name)

    def test_variable_widens_the_list(self):
        os.environ[db.READONLY_RUNBOOKS_ENV] = "db-diagnostic, connection-check"
        self.assertTrue(db.role_selected("db-diagnostic"))
        self.assertTrue(db.role_selected("connection-check"))
        self.assertFalse(db.role_selected("storage-rates"))

    def test_eligible_runbooks_are_the_plans_ten_plus_role_proof(self):
        # Plan 9.1 / G6 / G7: the ten database-reading runbooks that may move to the role,
        # plus role-proof. Not included: staging-state (stays on the owner credential) and
        # storage-rates, fleet-vs-receipt and web-smoke (they read no database).
        self.assertEqual(db.ROLE_ELIGIBLE_RUNBOOKS, frozenset({
            "db-diagnostic", "connection-check", "verify-lossless", "snkr-page-check",
            "snkr-refused-photos", "official-series-index", "bandai-label-evidence",
            "official-images-status", "capture-batch-preview", "identity-proof-check",
            "role-proof",
        }))
        for name in ("storage-rates", "staging-state", "fleet-vs-receipt", "web-smoke"):
            os.environ[db.READONLY_RUNBOOKS_ENV] = name
            with self.assertRaises(common.Refused):
                db.listed_runbooks()

    def test_variable_may_not_name_staging_state_or_a_write_runbook(self):
        for name in ("staging-state", "catalogue-import", "readonly-role", "nonsense"):
            os.environ[db.READONLY_RUNBOOKS_ENV] = name
            with self.assertRaises(common.Refused):
                db.role_selected("verify-lossless")

    def test_role_only_in_code_survives_a_blank_variable(self):
        os.environ[db.READONLY_RUNBOOKS_ENV] = ""
        with mock.patch.object(db, "ROLE_ONLY_RUNBOOKS", frozenset({"db-diagnostic"})):
            self.assertTrue(db.role_selected("db-diagnostic"))

    def test_role_proof_is_always_the_role(self):
        self.assertTrue(db.role_selected("role-proof"))

    def test_selected_runbook_with_missing_secret_refuses_without_reading_variables(self):
        db.set_runbook("db-diagnostic")
        os.environ[db.READONLY_RUNBOOKS_ENV] = "db-diagnostic"
        for user, password in (("", ""), (db.READONLY_ROLE, ""), ("", "pw-123456")):
            os.environ[db.READONLY_USER_ENV] = user
            os.environ[db.READONLY_PASSWORD_ENV] = password
            with mock.patch.object(state, "service_variables") as variables, \
                    mock.patch.object(state, "staging_environment"), \
                    mock.patch.object(state, "railway", return_value={"tcpProxies": PROXY}):
                with self.assertRaises(common.Refused) as caught:
                    db.resolve()
                variables.assert_not_called()
            self.assertIn("no fallback", str(caught.exception))

    def test_wrong_role_user_refuses(self):
        db.set_runbook("db-diagnostic")
        os.environ.update({db.READONLY_RUNBOOKS_ENV: "db-diagnostic", db.READONLY_USER_ENV: "postgres",
                           db.READONLY_PASSWORD_ENV: "pw-123456"})
        with mock.patch.object(state, "service_variables") as variables:
            with self.assertRaises(common.Refused):
                db.resolve()
            variables.assert_not_called()

    def test_role_path_uses_the_secrets_and_the_child_never_the_service_variables(self):
        db.set_runbook("db-diagnostic")
        os.environ.update({db.READONLY_RUNBOOKS_ENV: "db-diagnostic", db.READONLY_USER_ENV: db.READONLY_ROLE,
                           db.READONLY_PASSWORD_ENV: "pw-role-123456"})
        with mock.patch.object(state, "service_variables") as variables, \
                mock.patch.object(state, "staging_environment"), \
                mock.patch.object(db, "adopt_staging_app_environment"), \
                mock.patch.object(state, "railway", return_value={"tcpProxies": PROXY}), \
                mock.patch.object(db, "database_name_from_railway", return_value="railway"):
            proxy, values = db.resolve()
            variables.assert_not_called()
        self.assertEqual(values, {"PGUSER": db.READONLY_ROLE, "PGPASSWORD": "pw-role-123456",
                                  "PGDATABASE": "railway"})
        self.assertEqual(db.expected_identity(), db.Expected("role", db.READONLY_ROLE, "railway"))

    def test_unlisted_runbook_uses_the_owner_path(self):
        db.set_runbook("storage-rates")
        owner = {"PGUSER": "owner_user", "PGPASSWORD": "pw-owner-123456", "PGDATABASE": "railway"}
        with mock.patch.object(state, "service_variables", return_value=dict(owner)) as variables, \
                mock.patch.object(state, "staging_environment"), \
                mock.patch.object(db, "adopt_staging_app_environment"), \
                mock.patch.object(state, "railway", return_value={"tcpProxies": PROXY}):
            db.resolve()
            variables.assert_called_once()
        self.assertEqual(db.expected_identity(), db.Expected("owner", "owner_user"))


class RoleOnlyRunbookTests(unittest.TestCase):
    """db-diagnostic and connection-check are role-only in code: no owner-credential path."""
    RUNBOOKS = ("db-diagnostic", "connection-check")

    def setUp(self):
        self.addCleanup(db.set_runbook, None)
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (db.READONLY_USER_ENV, db.READONLY_PASSWORD_ENV, db.READONLY_RUNBOOKS_ENV):
            os.environ.pop(name, None)

    def resolve_refusal(self, runbook):
        db.set_runbook(runbook)
        with mock.patch.object(state, "service_variables") as variables, \
                mock.patch.object(state, "staging_environment"), \
                mock.patch.object(db, "adopt_staging_app_environment"), \
                mock.patch.object(state, "railway", return_value={"tcpProxies": PROXY}), \
                mock.patch.object(db, "database_name_from_railway", return_value="railway"):
            with self.assertRaises(common.Refused) as caught:
                db.resolve()
            variables.assert_not_called()
        self.assertIn("no fallback", str(caught.exception))

    def test_the_two_runbooks_are_role_only_in_code(self):
        self.assertEqual(db.ROLE_ONLY_RUNBOOKS, frozenset(self.RUNBOOKS))
        self.assertLessEqual(db.ROLE_ONLY_RUNBOOKS, db.ROLE_ELIGIBLE_RUNBOOKS)
        self.assertTrue(db.ROLE_ONLY_RUNBOOKS.isdisjoint(db.ALWAYS_ROLE_RUNBOOKS))

    def test_selected_with_the_variable_unset_blank_or_naming_another_runbook(self):
        for value in (None, "", " , ", "verify-lossless"):
            if value is None:
                os.environ.pop(db.READONLY_RUNBOOKS_ENV, None)
            else:
                os.environ[db.READONLY_RUNBOOKS_ENV] = value
            for name in self.RUNBOOKS:
                self.assertTrue(db.role_selected(name), (name, value))

    def test_refuse_when_the_role_user_or_password_is_missing_never_the_owner_credential(self):
        for runbook in self.RUNBOOKS:
            for user, password in ((None, None), ("", ""), (db.READONLY_ROLE, None),
                                   (db.READONLY_ROLE, ""), (None, "pw-123456"), ("", "pw-123456")):
                for name in (db.READONLY_USER_ENV, db.READONLY_PASSWORD_ENV):
                    os.environ.pop(name, None)
                if user is not None:
                    os.environ[db.READONLY_USER_ENV] = user
                if password is not None:
                    os.environ[db.READONLY_PASSWORD_ENV] = password
                self.resolve_refusal(runbook)

    def test_refuse_with_the_variable_blank_and_the_secrets_missing(self):
        os.environ[db.READONLY_RUNBOOKS_ENV] = ""
        for runbook in self.RUNBOOKS:
            self.resolve_refusal(runbook)

    def test_blank_variable_with_the_secrets_set_still_uses_the_role(self):
        os.environ.update({db.READONLY_RUNBOOKS_ENV: "", db.READONLY_USER_ENV: db.READONLY_ROLE,
                           db.READONLY_PASSWORD_ENV: "pw-role-123456"})
        for runbook in self.RUNBOOKS:
            db.set_runbook(runbook)
            with mock.patch.object(state, "service_variables") as variables, \
                    mock.patch.object(state, "staging_environment"), \
                    mock.patch.object(db, "adopt_staging_app_environment"), \
                    mock.patch.object(state, "railway", return_value={"tcpProxies": PROXY}), \
                    mock.patch.object(db, "database_name_from_railway", return_value="railway"):
                _, values = db.resolve()
                variables.assert_not_called()
            self.assertEqual(values["PGUSER"], db.READONLY_ROLE)
            self.assertEqual(db.expected_identity(), db.Expected("role", db.READONLY_ROLE, "railway"))

    def test_wrong_role_user_refuses_for_both(self):
        os.environ.update({db.READONLY_USER_ENV: "postgres", db.READONLY_PASSWORD_ENV: "pw-123456"})
        for runbook in self.RUNBOOKS:
            db.set_runbook(runbook)
            with mock.patch.object(state, "service_variables") as variables:
                with self.assertRaises(common.Refused):
                    db.resolve()
                variables.assert_not_called()

    def test_staging_state_still_selects_the_owner_credential(self):
        os.environ.update({db.READONLY_USER_ENV: db.READONLY_ROLE,
                           db.READONLY_PASSWORD_ENV: "pw-role-123456"})
        self.assertFalse(db.role_selected("staging-state"))
        db.set_runbook("staging-state")
        owner = {"PGUSER": "owner_user", "PGPASSWORD": "pw-owner-123456", "PGDATABASE": "railway"}
        with mock.patch.object(state, "service_variables", return_value=dict(owner)) as variables, \
                mock.patch.object(state, "staging_environment"), \
                mock.patch.object(db, "adopt_staging_app_environment"), \
                mock.patch.object(state, "railway", return_value={"tcpProxies": PROXY}):
            db.resolve()
            variables.assert_called_once()
        self.assertEqual(db.expected_identity(), db.Expected("owner", "owner_user"))

    def test_role_proof_selection_is_unchanged(self):
        self.assertEqual(db.ALWAYS_ROLE_RUNBOOKS, frozenset({"role-proof"}))
        self.assertTrue(db.role_selected("role-proof"))
        self.assertNotIn("role-proof", db.ROLE_ONLY_RUNBOOKS)

    def test_the_variable_cannot_shrink_the_role_only_list(self):
        os.environ[db.READONLY_RUNBOOKS_ENV] = "verify-lossless"
        for name in self.RUNBOOKS:
            self.assertTrue(db.role_selected(name))
        self.assertTrue(db.role_selected("verify-lossless"))


class DatabaseNameChildTests(unittest.TestCase):
    def test_one_identifier_line_is_accepted(self):
        self.assertEqual(db.database_name_from_railway(run=lambda *a, **k: child_result("railway\n")), "railway")

    def test_anything_else_refuses_with_a_fixed_message(self):
        for out, code in (("railway\nPGPASSWORD=hunter22\n", 0), ("a" * 64 + "\n", 0), ("rail way\n", 0),
                          ("railway", 0), ("", 0), ("railway\n", 3), ("\n", 0), ("rail-way\n", 0)):
            with self.assertRaises(common.Refused) as caught:
                db.database_name_from_railway(run=lambda *a, _o=out, _c=code, **k: child_result(_o, _c))
            self.assertEqual(str(caught.exception), "database name read failed; refused")

    def test_child_environment_is_an_allowlist_without_any_database_password(self):
        seen = {}

        def run(args, **kwargs):
            seen.update(kwargs["env"])
            seen["args"] = args
            return child_result("railway\n")

        with mock.patch.dict(os.environ, {db.READONLY_PASSWORD_ENV: "pw-role-123456", "PGPASSWORD": "pw-x-123456",
                                          "STAGING_RAILWAY_TOKEN": "tok-123456", "GITHUB_ACTIONS": "true"}):
            db.database_name_from_railway(run=run)
        self.assertNotIn(db.READONLY_PASSWORD_ENV, seen)
        self.assertNotIn("PGPASSWORD", seen)
        self.assertNotIn("GITHUB_ACTIONS", seen)
        self.assertEqual(seen["STAGING_RAILWAY_TOKEN"], "tok-123456")
        self.assertEqual(set(seen) - {"args"} - set(db.DBNAME_CHILD_ENV), set())
        self.assertEqual(seen["args"][1], str(db.DBNAME_CHILD))

    def test_child_prints_only_the_name(self):
        from ops import railway_dbname
        values = {"PGDATABASE": "railway", "PGPASSWORD": "pw-owner-123456", "PGUSER": "owner_user"}
        with mock.patch.object(state, "staging_environment"), \
                mock.patch.object(state, "service_variables", return_value=values), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(railway_dbname.main(), 0)
        self.assertEqual("".join(c.args[0] for c in out.write.call_args_list), "railway\n")

    def test_child_failure_prints_nothing(self):
        from ops import railway_dbname
        with mock.patch.object(state, "staging_environment", side_effect=state.VerificationError("x")), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(railway_dbname.main(), 3)
        out.write.assert_not_called()


@unittest.skipUnless(os.environ.get("OPS_TEST_POSTGRES_URL") or os.environ.get("REQUIRE_POSTGRES"),
                     "OPS_TEST_POSTGRES_URL not set")
class IdentityCheckOnPostgres(unittest.TestCase):
    """Uses a unique role name per run (roles are cluster-wide) through a patched READONLY_ROLE."""

    def setUp(self):
        import psycopg

        url = os.environ.get("OPS_TEST_POSTGRES_URL")
        if not url:
            raise AssertionError("REQUIRE_POSTGRES=1 but OPS_TEST_POSTGRES_URL is not set")
        self.psycopg = psycopg
        self.base = url.replace("postgresql+psycopg://", "postgresql://", 1)
        suffix = uuid.uuid4().hex[:12]
        self.db = f"ops_id_{suffix}"
        self.role = f"ops_id_ro_{suffix}"
        self.other = f"ops_id_other_{suffix}"
        self.password = uuid.uuid4().hex
        with psycopg.connect(self.base, autocommit=True) as admin:
            admin.execute(f"create database {self.db}")
            admin.execute(f"create role {self.role} login nosuperuser noinherit password '{self.password}'")
            admin.execute(f"create role {self.other} nologin")
        self.addCleanup(self.cleanup)
        self.admin("create table sources (id int primary key)",
                   "create table users (id int primary key, email text)",
                   "create table app_log_events (id int primary key, message text)",
                   f"grant connect on database {self.db} to {self.role}",
                   f"grant usage on schema public to {self.role}",
                   f"grant select on sources to {self.role}")
        self.expected = db.Expected("role", self.role, self.db)
        denied = mock.patch.object(db, "denied_tables", return_value=["app_log_events", "users"])
        denied.start()
        self.addCleanup(denied.stop)

    def url(self, user=None):
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(self.base)
        netloc = parts.netloc
        if user:
            netloc = f"{user}:{self.password}@{netloc.rsplit('@', 1)[-1]}"
        return urlunsplit((parts.scheme, netloc, f"/{self.db}", parts.query, parts.fragment))

    def admin(self, *statements):
        with self.psycopg.connect(self.url(), autocommit=True) as conn:
            for statement in statements:
                conn.execute(statement)

    def cleanup(self):
        with self.psycopg.connect(self.base, autocommit=True) as admin:
            admin.execute(f"drop database if exists {self.db} with (force)")
            admin.execute(f"drop role if exists {self.role}")
            admin.execute(f"drop role if exists {self.other}")

    def check(self, expected=None, user="role"):
        with self.psycopg.connect(self.url(self.role if user == "role" else None)) as conn:
            db.assert_expected_user(conn, expected or self.expected)

    def test_correct_role_passes(self):
        self.check()
        self.assertEqual(db.credential_used(), "role")

    def test_owner_connection_on_a_role_run_refuses(self):
        with self.assertRaises(common.Refused):
            self.check(user="owner")

    def test_wrong_database_refuses(self):
        with self.assertRaises(common.Refused):
            self.check(db.Expected("role", self.role, "other_db"))

    def test_one_column_over_grant_refuses(self):
        self.admin(f"grant select (email) on users to {self.role}")
        with self.assertRaises(common.Refused):
            self.check()

    def test_base_table_grant_on_app_log_events_refuses(self):
        self.admin(f"grant select on app_log_events to {self.role}")
        with self.assertRaises(common.Refused):
            self.check()

    def test_write_grant_refuses(self):
        self.admin(f"grant insert on sources to {self.role}")
        with self.assertRaises(common.Refused):
            self.check()

    def test_schema_create_refuses(self):
        self.admin(f"grant create on schema public to {self.role}")
        with self.assertRaises(common.Refused):
            self.check()

    def test_membership_refuses(self):
        self.admin(f"grant {self.other} to {self.role}")
        with self.assertRaises(common.Refused):
            self.check()

    def test_elevated_attribute_refuses(self):
        self.admin(f"alter role {self.role} createdb")
        with self.assertRaises(common.Refused):
            self.check()

    def test_owner_run_checks_the_owner_user(self):
        with self.psycopg.connect(self.url()) as conn:
            owner = conn.execute("select current_user").fetchone()[0]
        self.check(db.Expected("owner", owner), user="owner")
        self.assertEqual(db.credential_used(), "owner")
        with self.assertRaises(common.Refused):
            self.check(db.Expected("owner", "someone_else"), user="owner")


if __name__ == "__main__":
    unittest.main()
