"""readonly-role runbook: plan hash, pre-flight refusals, and create, prove, refuse twice, drop.

Offline: modes, plan hash, statement split, apply locked to the dry run's SHA-256, unexpected
pre-flight values listed. On Postgres (OPS_TEST_POSTGRES_URL; CI sets REQUIRE_POSTGRES=1): a scratch
database with every manifest table; create gives a role that reads a granted table and the view,
and is refused on a user table, the app_log_events base table and the view's absent columns; the
identity check passes it; an over-grant makes the identity check refuse; a second create refuses
on the pre-flight; disable and drop work. The role name is the real constant, so this test needs a
cluster of its own (CI's service container is per job).
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import common, db, readonly_role  # noqa: E402


class PlanTests(unittest.TestCase):
    def test_modes(self):
        for mode in readonly_role.MODES:
            self.assertTrue(readonly_role.plan_text(mode))
        for mode in ("", "CREATE", "create; drop", "grant"):
            with self.assertRaises(common.Refused):
                readonly_role.plan_text(mode)

    def test_plan_hash_differs_by_mode_and_has_no_password(self):
        hashes = {readonly_role.plan_sha256(m) for m in readonly_role.MODES}
        self.assertEqual(len(hashes), 3)
        for mode in readonly_role.MODES:
            for statement in readonly_role.statements(readonly_role.plan_text(mode)):
                self.assertNotIn("PASSWORD", statement.upper())

    def test_do_block_is_one_statement(self):
        statements = readonly_role.statements(readonly_role.plan_text("create"))
        self.assertEqual(sum(s.startswith("DO ") for s in statements), 1)
        self.assertTrue(all(not s.startswith("END") for s in statements))

    def test_apply_needs_the_dry_run_hash(self):
        sha = readonly_role.plan_sha256("create")
        readonly_role.check_apply(False, "", sha)
        for given in ("", "x" * 64, sha.upper(), readonly_role.plan_sha256("drop")):
            with self.assertRaises(common.Refused):
                readonly_role.check_apply(True, given, sha)
        readonly_role.check_apply(True, sha, sha)

    def test_unexpected_lists_every_bad_value(self):
        good = dict(readonly_role.EXPECTED, role_exists=False, view_exists=False)
        self.assertEqual(readonly_role.unexpected(good, "create"), [])
        bad = dict(good, role_exists=True, rls_tables=2, database_name_matches=False)
        self.assertEqual(readonly_role.unexpected(bad, "create"),
                         ["database_name_matches", "rls_tables", "role_exists"])
        self.assertEqual(readonly_role.unexpected(dict(good, role_exists=True), "drop"), [])
        self.assertEqual(readonly_role.unexpected(dict(good, nonsystem_functions_public_exec=1), "create"),
                         ["nonsystem_functions_public_exec"])

    def test_role_password_needs_the_pinned_user(self):
        with mock.patch.dict(os.environ, {db.READONLY_USER_ENV: "postgres", db.READONLY_PASSWORD_ENV: "p" * 32}):
            with self.assertRaises(common.Refused):
                readonly_role.role_password()
        with mock.patch.dict(os.environ, {db.READONLY_USER_ENV: db.READONLY_ROLE, db.READONLY_PASSWORD_ENV: "short"}):
            with self.assertRaises(common.Refused):
                readonly_role.role_password()


NEEDS_POSTGRES = unittest.skipUnless(os.environ.get("OPS_TEST_POSTGRES_URL") or os.environ.get("REQUIRE_POSTGRES"),
                                     "OPS_TEST_POSTGRES_URL not set")


class ScratchDatabase(unittest.TestCase):
    """A scratch database holding every manifest table (no tests of its own)."""

    def setUp(self):
        import psycopg

        url = os.environ.get("OPS_TEST_POSTGRES_URL")
        if not url:
            raise AssertionError("REQUIRE_POSTGRES=1 but OPS_TEST_POSTGRES_URL is not set")
        self.psycopg = psycopg
        self.base = url.replace("postgresql+psycopg://", "postgresql://", 1)
        self.db = f"ops_rr_{uuid.uuid4().hex[:12]}"
        self.password = uuid.uuid4().hex + uuid.uuid4().hex
        with psycopg.connect(self.base, autocommit=True) as admin:
            if admin.execute("select 1 from pg_roles where rolname = %s", (db.READONLY_ROLE,)).fetchone():
                self.skipTest("the role already exists in this cluster")
            admin.execute(f"create database {self.db}")
        self.addCleanup(self.cleanup)
        with psycopg.connect(self.url(), autocommit=True) as owner:
            owner.execute("revoke create on schema public from public")
            for name in readonly_role.manifest_tables():
                if name == "app_log_events":
                    owner.execute("create table app_log_events (id int primary key, created_at timestamptz, "
                                  "level text, service text, event_type text, message text, context_json jsonb, "
                                  "traceback text, related_run_id text, related_entity_type text, "
                                  "related_entity_id text)")
                    owner.execute("""insert into app_log_events (id, message, context_json)
                                     values (1, 'm', '{"exit": {"stopped_reason": "deadline"}}')""")
                elif name == "users":
                    owner.execute("create table users (id int primary key, email text, google_sub text)")
                else:
                    owner.execute(f"create table {name} (id int primary key)")
        self.out = Path(tempfile.mkdtemp())
        env = mock.patch.dict(os.environ, {db.READONLY_USER_ENV: db.READONLY_ROLE,
                                           db.READONLY_PASSWORD_ENV: self.password})
        env.start()
        self.addCleanup(env.stop)
        fp = mock.patch.object(readonly_role, "fingerprint")
        fp.start()
        self.addCleanup(fp.stop)

    def url(self, user=None, password=None):
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(self.base)
        netloc = parts.netloc
        if user:
            netloc = f"{user}:{password}@{netloc.rsplit('@', 1)[-1]}"
        return urlunsplit((parts.scheme, netloc, f"/{self.db}", parts.query, parts.fragment))

    def cleanup(self):
        with self.psycopg.connect(self.base, autocommit=True) as admin:
            if admin.execute("select 1 from pg_roles where rolname = %s", (db.READONLY_ROLE,)).fetchone():
                with self.psycopg.connect(self.url(), autocommit=True) as owner:
                    owner.execute(f"drop owned by {db.READONLY_ROLE}")
                admin.execute(f"drop role {db.READONLY_ROLE}")
            admin.execute(f"drop database if exists {self.db} with (force)")

    def run_mode(self, mode, apply, database=None):
        sha = readonly_role.plan_sha256(mode)
        return readonly_role.run(self.out, mode=mode, apply=apply, expected_sha256=sha if apply else "",
                                 connect=lambda: self.psycopg.connect(self.url()),
                                 database_name=lambda: database or self.db)

    def as_role(self):
        return self.psycopg.connect(self.url(db.READONLY_ROLE, self.password), autocommit=True)

    def denied(self, conn, statement):
        try:
            conn.execute(statement)
        except self.psycopg.errors.InsufficientPrivilege:
            return "42501"
        except self.psycopg.errors.UndefinedColumn:
            return "42703"
        return None



@NEEDS_POSTGRES
class RunbookOnPostgres(ScratchDatabase):
    def test_create_prove_refuse_twice_disable_drop(self):
        dry = self.run_mode("create", False)
        self.assertEqual(dry["unexpected"], [])
        self.assertTrue(dry["preflight"]["database_name_matches"])
        self.assertEqual(dry["preflight"]["public_table_count"], 69)
        self.assertNotIn(self.db, json.dumps(dry))

        applied = self.run_mode("create", True)
        self.assertTrue(applied["applied"] and applied["role_exists_after"])
        self.assertNotIn(self.password, (self.out / "readonly-role.json").read_text())

        with self.as_role() as conn:
            self.assertEqual(conn.execute("select count(*) from sources").fetchone()[0], 0)
            self.assertEqual(conn.execute("select stopped_reason from ops_ro_app_log_summary").fetchone()[0],
                             "deadline")
            self.assertEqual(self.denied(conn, "select * from users"), "42501")
            self.assertEqual(self.denied(conn, "select context_json from app_log_events"), "42501")
            self.assertEqual(self.denied(conn, "select message from ops_ro_app_log_summary"), "42703")
            # The role default is read-only; a session can switch it off, so the privileges are the control.
            with self.assertRaises(self.psycopg.errors.ReadOnlySqlTransaction):
                conn.execute("create table x (id int)")
            conn.execute("set default_transaction_read_only = off")
            self.assertEqual(self.denied(conn, "create table x (id int)"), "42501")
            self.assertEqual(self.denied(conn, "insert into sources values (1)"), "42501")
            with mock.patch.object(db, "MANIFEST_PATH", db.MANIFEST_PATH):
                db.assert_expected_user(conn, db.Expected("role", db.READONLY_ROLE, self.db))
            self.assertEqual(db.credential_used(), "role")

        with self.psycopg.connect(self.url(), autocommit=True) as owner:
            owner.execute(f"grant select (email) on users to {db.READONLY_ROLE}")
        with self.as_role() as conn:
            with self.assertRaises(common.Refused):
                db.assert_expected_user(conn, db.Expected("role", db.READONLY_ROLE, self.db))
        with self.psycopg.connect(self.url(), autocommit=True) as owner:
            owner.execute(f"revoke select (email) on users from {db.READONLY_ROLE}")

        with self.assertRaises(common.Refused) as caught:
            self.run_mode("create", True)
        self.assertIn("role_exists", str(caught.exception))

        self.assertTrue(self.run_mode("disable", True)["applied"])
        with self.assertRaises(self.psycopg.OperationalError):
            self.as_role().close()
        self.assertFalse(self.run_mode("drop", True)["role_exists_after"])

    def test_database_name_mismatch_refuses_the_apply(self):
        dry = self.run_mode("create", False, database="other_db")
        self.assertEqual(dry["unexpected"], ["database_name_matches"])
        with self.assertRaises(common.Refused):
            self.run_mode("create", True, database="other_db")

    def test_public_grant_on_a_user_table_refuses_the_apply(self):
        with self.psycopg.connect(self.url(), autocommit=True) as owner:
            owner.execute("grant select on users to public")
        self.assertIn("public_relation_grants", self.run_mode("create", False)["unexpected"])
        with self.assertRaises(common.Refused):
            self.run_mode("create", True)

    def test_public_execute_on_a_nonsystem_function_refuses_the_apply(self):
        with self.psycopg.connect(self.url(), autocommit=True) as owner:
            owner.execute("create function ops_public_exec_probe() returns integer language sql as $$ select 1 $$")
            owner.execute("grant execute on function ops_public_exec_probe() to public")
        self.assertIn("nonsystem_functions_public_exec", self.run_mode("create", False)["unexpected"])
        with self.assertRaises(common.Refused):
            self.run_mode("create", True)


@NEEDS_POSTGRES
class RoleProofOnPostgres(ScratchDatabase):
    """P8: the proof passes the role as created and fails each planted over-grant.

    P5 runs one synthetic diagnostic here (the scratch tables carry no real columns) and P6 is the
    fingerprint, which needs the real schema; both are covered on staging by the G5 dispatch."""

    def setUp(self):
        super().setUp()
        from ops import role_proof

        self.role_proof = role_proof
        self.run_mode("create", True)
        p5 = mock.patch.object(role_proof, "p5_diagnostics", lambda conn: (
            role_proof.sqlstate_of(conn, "select count(*) from sources") is None, {"files": 1}))
        p6 = mock.patch.object(role_proof, "p6_fingerprint", lambda conn: (True, {"checks": 0}))
        p5.start(), p6.start()
        self.addCleanup(p5.stop)
        self.addCleanup(p6.stop)

    def prove(self):
        with self.as_role() as conn:
            conn.autocommit = False
            return self.role_proof.prove(conn)

    def owner(self, statement):
        with self.psycopg.connect(self.url(), autocommit=True) as owner:
            owner.execute(statement)

    def test_role_as_created_passes(self):
        result = self.prove()
        self.assertEqual({k: v["result"] for k, v in result["tests"].items() if v["result"] != "PASS"}, {})
        self.assertEqual(result["overall"], "PASS")
        text = json.dumps(result)
        self.assertNotIn(self.db, text)
        self.assertNotIn(db.READONLY_ROLE, text)

    def assert_fails(self, statement, *test_ids):
        self.owner(statement)
        result = self.prove()
        self.assertEqual(result["overall"], "FAIL")
        for test_id in test_ids:
            self.assertEqual(result["tests"][test_id]["result"], "FAIL", test_id)

    def test_user_table_over_grant_fails(self):
        self.assert_fails(f"grant select on users to {db.READONLY_ROLE}", "P1", "P2")

    def test_one_column_over_grant_fails(self):
        self.assert_fails(f"grant select (email) on users to {db.READONLY_ROLE}", "P1", "P2")

    def test_pg_authid_over_grant_fails(self):
        self.assert_fails(f"grant select on pg_authid to {db.READONLY_ROLE}", "P2")

    def test_predefined_role_fails(self):
        # NOINHERIT: membership alone grants no privilege, so P0 is the test that catches it.
        self.assert_fails(f"grant pg_read_all_data to {db.READONLY_ROLE}", "P0")

    def test_write_grant_fails(self):
        self.assert_fails(f"grant insert on sources to {db.READONLY_ROLE}", "P1")

    def test_unclassified_table_fails(self):
        self.assert_fails("create table brand_new_table (id int)", "P1", "P7")


if __name__ == "__main__":
    unittest.main()
