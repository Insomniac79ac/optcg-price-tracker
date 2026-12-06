"""The schema fingerprint reads the catalog, so every role sees the same schema.

collect_facts in scripts/staging_db_read_check.py must give the same table and column sets to a
least-privilege read role as to the database owner, with no grant added on a user-data table for
its sake. The text test is offline; the equal-sets test needs OPS_TEST_POSTGRES_URL (CI sets it
and REQUIRE_POSTGRES=1) and a user that may create a database and a role.
"""
import ast
import os
from pathlib import Path
import sys
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import staging_db_read_check as check  # noqa: E402


class CatalogTextTests(unittest.TestCase):
    def test_collect_facts_does_not_read_the_privilege_filtered_views(self):
        tree = ast.parse((ROOT / "scripts/staging_db_read_check.py").read_text())
        func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "collect_facts")
        source = ast.get_source_segment((ROOT / "scripts/staging_db_read_check.py").read_text(), func)
        self.assertNotIn("information_schema", source)
        self.assertIn("pg_catalog.pg_attribute", source)
        self.assertIn("NOT a.attisdropped", source)


@unittest.skipUnless(os.environ.get("OPS_TEST_POSTGRES_URL") or os.environ.get("REQUIRE_POSTGRES"),
                     "OPS_TEST_POSTGRES_URL not set")
class CatalogEqualSetsOnPostgres(unittest.TestCase):
    def setUp(self):
        import psycopg

        url = os.environ.get("OPS_TEST_POSTGRES_URL")
        if not url:
            raise AssertionError("REQUIRE_POSTGRES=1 but OPS_TEST_POSTGRES_URL is not set")
        self.base = url.replace("postgresql+psycopg://", "postgresql://", 1)
        suffix = uuid.uuid4().hex[:12]
        self.db = f"ops_fp_{suffix}"
        self.role = f"ops_fp_ro_{suffix}"
        self.password = uuid.uuid4().hex
        self.psycopg = psycopg
        with psycopg.connect(self.base, autocommit=True) as admin:
            admin.execute(f"create database {self.db}")
            admin.execute(f"create role {self.role} login nosuperuser noinherit password '{self.password}'")
        self.addCleanup(self.cleanup)
        with psycopg.connect(self.url_for(self.db), autocommit=True) as owner:
            owner.execute("create table sources (id int primary key, name text not null)")
            owner.execute("create table users (id int primary key, email text, google_sub text)")
            owner.execute("create table collection_items (id int primary key, user_id int references users(id), notes text)")
            owner.execute("alter table users drop column google_sub")
            owner.execute("create table app_log_events (id int primary key, message text, context_json jsonb)")
            owner.execute("create view ops_ro_app_log_summary with (security_barrier = true) as "
                          "select e.id, pg_column_size(e.*) as row_bytes from app_log_events e")
            owner.execute(f"grant connect on database {self.db} to {self.role}")
            owner.execute(f"grant usage on schema public to {self.role}")
            owner.execute(f"grant select on sources, ops_ro_app_log_summary to {self.role}")

    def url_for(self, db, user=None, password=None):
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(self.base)
        netloc = parts.netloc
        if user:
            host = netloc.rsplit("@", 1)[-1]
            netloc = f"{user}:{password}@{host}"
        return urlunsplit((parts.scheme, netloc, f"/{db}", parts.query, parts.fragment))

    def cleanup(self):
        with self.psycopg.connect(self.base, autocommit=True) as admin:
            admin.execute(f"drop database if exists {self.db} with (force)")
            admin.execute(f"drop role if exists {self.role}")

    def facts(self, url):
        with self.psycopg.connect(url) as conn:
            return check.collect_facts(conn)

    def test_owner_and_read_role_see_the_same_schema(self):
        owner = self.facts(self.url_for(self.db))
        reader = self.facts(self.url_for(self.db, self.role, self.password))
        self.assertEqual(reader.tables_present, owner.tables_present)
        self.assertEqual(reader.columns_present, owner.columns_present)
        self.assertEqual(reader.relations_present, owner.relations_present)
        self.assertEqual(reader.constraints_present, owner.constraints_present)
        self.assertIn("users", reader.tables_present)
        self.assertIn("collection_items", reader.tables_present)
        self.assertIn(("users", "email"), reader.columns_present)
        self.assertNotIn(("users", "google_sub"), reader.columns_present)
        self.assertNotIn("ops_ro_app_log_summary", reader.tables_present)

    def test_read_role_holds_no_privilege_on_user_tables(self):
        with self.psycopg.connect(self.url_for(self.db, self.role, self.password)) as conn:
            row = conn.execute(
                "select has_table_privilege('users', 'select'), "
                "has_table_privilege('collection_items', 'select'), "
                "has_table_privilege('app_log_events', 'select')").fetchone()
        self.assertEqual(row, (False, False, False))


if __name__ == "__main__":
    unittest.main()
