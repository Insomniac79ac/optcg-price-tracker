"""The ops read role: manifest and fixed grant SQL agree with the models (offline).

docs/agent/ops_readonly_role_manifest.json classifies every table in the schema. A table a
migration adds fails here until it is classified, so the role never gains a table by default.
scripts/ops/readonly_role.sql is the fixed text the readonly-role runbook applies; its
GRANT SELECT list must equal the manifest's read set, and it must grant nothing else.
"""
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import diagnostic  # noqa: E402

MANIFEST = ROOT / "docs/agent/ops_readonly_role_manifest.json"
SQL = ROOT / "scripts/ops/readonly_role.sql"
APP = ROOT / "services/api/app"
CLASSES = {"read", "read_via_view", "deny_user", "deny_unused"}
VIEW_COLUMNS = [
    "e.id", "e.created_at", "e.level", "e.service", "e.event_type",
    "e.related_run_id", "e.related_entity_type", "e.related_entity_id",
    "pg_column_size(e.*) AS row_bytes",
    "e.context_json -> 'exit' ->> 'stopped_reason' AS stopped_reason",
]


def manifest():
    return json.loads(MANIFEST.read_text())


def model_tables():
    pattern = re.compile(r"__tablename__\s*=\s*[\"']([a-z0-9_]+)[\"']")
    found = set()
    for path in APP.rglob("*.py"):
        found.update(pattern.findall(path.read_text()))
    return found


def sql_text():
    # Comments dropped so prose cannot satisfy or break a check.
    return "\n".join(line.split("--", 1)[0] for line in SQL.read_text().splitlines())


def statements():
    # A statement ends with ";" at the end of a line; the DO block's inner ";" is mid-line.
    return [s.strip() for s in re.split(r";[ \t]*(?:\n|$)", sql_text()) if s.strip()]


def granted_tables():
    grants = [s for s in statements() if re.match(r"GRANT SELECT ON\s", s) and " TO atlas_ops_ro" in s]
    tables = set()
    for grant in grants:
        body = re.match(r"GRANT SELECT ON\s+(.*?)\s+TO atlas_ops_ro$", grant, re.S).group(1)
        tables.update(name.strip() for name in body.split(","))
    return tables


class ManifestTests(unittest.TestCase):
    def test_every_model_table_is_classified_and_nothing_else(self):
        tables = set(manifest()["tables"])
        expected = model_tables() | {"alembic_version"}
        self.assertEqual(sorted(expected - tables), [], "unclassified tables")
        self.assertEqual(sorted(tables - expected), [], "manifest names a table no model defines")

    def test_each_entry_has_a_known_class_and_a_reason(self):
        for name, entry in manifest()["tables"].items():
            self.assertIn(entry["class"], CLASSES, name)
            self.assertTrue(entry["reason"].strip(), name)

    def test_lint_sensitive_tables_are_denied_as_user_data(self):
        for name, entry in manifest()["tables"].items():
            if diagnostic.SENSITIVE.search(name):
                self.assertEqual(entry["class"], "deny_user", name)

    def test_app_log_events_is_read_via_view_only(self):
        data = manifest()
        self.assertEqual(data["tables"]["app_log_events"]["class"], "read_via_view")
        self.assertEqual(data["view"], {"name": "ops_ro_app_log_summary", "base_table": "app_log_events"})
        self.assertEqual([n for n, e in data["tables"].items() if e["class"] == "read_via_view"],
                         ["app_log_events"])

    def test_role_name_matches_the_sql(self):
        self.assertEqual(manifest()["role"], "atlas_ops_ro")


class GrantSqlTests(unittest.TestCase):
    def test_select_grants_equal_the_manifest_read_set(self):
        read = {n for n, e in manifest()["tables"].items() if e["class"] == "read"}
        tables = granted_tables() - {"ops_ro_app_log_summary"}
        self.assertEqual(tables, read)

    def test_view_is_the_only_other_select_grant(self):
        self.assertIn("ops_ro_app_log_summary", granted_tables())
        self.assertNotIn("app_log_events", granted_tables())

    def test_role_attributes(self):
        create = [s for s in statements() if s.startswith("CREATE ROLE")]
        self.assertEqual(len(create), 1)
        for attribute in ("LOGIN", "NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE", "NOREPLICATION",
                          "NOBYPASSRLS", "NOINHERIT", "CONNECTION LIMIT 6"):
            self.assertIn(attribute, create[0])
        self.assertNotIn("PASSWORD", create[0].upper())

    def test_nothing_but_the_listed_statement_kinds(self):
        allowed = (
            "CREATE ROLE atlas_ops_ro ",
            "ALTER ROLE atlas_ops_ro SET ",
            "DO $grant_connect$ ",
            "GRANT USAGE ON SCHEMA public TO atlas_ops_ro",
            "GRANT SELECT ON",
            "CREATE VIEW ops_ro_app_log_summary ",
        )
        for statement in statements():
            self.assertTrue(statement.startswith(allowed), statement[:60])

    def test_no_write_broad_or_inherited_privilege(self):
        text = sql_text().upper()
        for banned in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER",
                       "ALL TABLES", "ALL PRIVILEGES", "DEFAULT PRIVILEGES", "SEQUENCE",
                       "PG_READ_ALL_DATA", "PG_MONITOR", "PG_READ_SERVER_FILES", "PG_SIGNAL_BACKEND",
                       "SECURITY DEFINER", "EXECUTE ON", "CREATE ON", "PASSWORD", "IN ROLE",
                       "ROLE ATLAS_OPS_RO IN", "GRANT ATLAS_OPS_RO", " TO PUBLIC"):
            self.assertNotIn(banned, text, banned)

    def test_connect_grant_uses_current_database_not_a_name(self):
        do = [s for s in statements() if s.startswith("DO ")]
        self.assertEqual(len(do), 1)
        self.assertIn("format('GRANT CONNECT ON DATABASE %I TO atlas_ops_ro', current_database())", do[0])

    def test_view_exposes_only_the_fixed_columns(self):
        view = [s for s in statements() if s.startswith("CREATE VIEW")][0]
        self.assertIn("WITH (security_barrier = true)", view)
        body = re.search(r"SELECT\s+(.*?)\s+FROM app_log_events e$", view, re.S).group(1)
        columns = [c.strip() for c in re.split(r",\s*(?![^()]*\))", body)]
        self.assertEqual(columns, VIEW_COLUMNS)
        self.assertNotRegex(body, r"\bmessage\b|\btraceback\b")
        self.assertNotRegex(body, r"context_json\s*(,|$)")

    def test_no_idle_in_transaction_timeout(self):
        self.assertNotIn("idle_in_transaction_session_timeout", sql_text())


if __name__ == "__main__":
    unittest.main()
