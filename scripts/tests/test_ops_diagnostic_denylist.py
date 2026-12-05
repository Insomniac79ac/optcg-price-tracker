"""SEC-001 R13: the diagnostic SQL lint and the bounded print_ids input (offline).

Diagnostic results land in public Actions logs and artifacts, so scripts/ops/diagnostic.py refuses
SQL that runs a query given as text, hides code from the literal stripper, or names a user-data
table or credential column. This is a lint, not a control: the read-only session and the planned
SELECT-only database role are the controls.
"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import common, diagnostic, run  # noqa: E402


def refused(sql):
    try:
        diagnostic.parse(f"-- q\n{sql};\n")
    except common.Refused as error:
        return str(error)
    return None


class QueryFromText(unittest.TestCase):
    CASES = [
        "select query_to_xml('select 1', true, false, '')",
        "select query_to_xml_and_xmlschema('select 1', true, false, '')",
        "select query_to_xmlschema('select 1', true, false, '')",
        "select cursor_to_xml('c', 1, true, false, '')",
        "select cursor_to_xmlschema('c', true, false, '')",
        "select table_to_xml('prints', true, false, '')",
        "select table_to_xmlschema('prints', true, false, '')",
        "select schema_to_xml('public', true, false, '')",
        "select database_to_xml(true, false, '')",
        "select * from ts_stat('select v from t')",
        "select ts_rewrite('a'::tsquery, 'select t, s from aliases')",
        "select current_setting('server_version')",
        "select pg_stat_file('postgresql.conf')",
        "select lo_get(1)",
        "select pg_ls_waldir()",
        "select pg_read_file('x')",
        "select dblink('c', 'select 1')",
        "select dblink_exec('c', 'select 1')",
        "select * from crosstab('select 1')",
        "select * from crosstab3('select 1')",
        "select * from connectby('t', 'a', 'b', '1', 0)",
        "select to_regclass('prints')",
        "select to_regproc('now')",
        "select 'prints'::regclass",
        "select 'now'::regproc",
        "select regclass('prints')",
        "select cast('prints' as regclass)",
    ]

    def test_each_is_refused(self):
        for sql in self.CASES:
            with self.subTest(sql=sql):
                self.assertIsNotNone(refused(sql))

    def test_to_reg_with_space_or_newline_before_paren(self):
        # CP security 19377ff: the pattern is \bto_reg\w+\s*\( so the space form is refused too.
        for sql in ["select to_regclass ('x')", "select to_regclass\n('x')", "select TO_REGTYPE\t('int')",
                    "select pg_catalog.to_regnamespace ('public')", "select \"to_regclass\" ('x')"]:
            with self.subTest(sql=sql):
                self.assertIsNotNone(refused(sql))

    def test_to_reg_word_without_a_call_is_not_refused(self):
        self.assertIsNone(refused("select 1 as to_region"))

    def test_schema_qualified_quoted_and_mixed_case(self):
        for sql in ["select pg_catalog.query_to_xml('select 1', true, false, '')",
                    "select \"query_to_xml\"('select 1', true, false, '')",
                    "select Query_To_XML('select 1', true, false, '')",
                    "select pg_catalog.\"ts_rewrite\"('a'::tsquery, 'select 1')",
                    "select DBLINK_EXEC('c', 'select 1')"]:
            with self.subTest(sql=sql):
                self.assertIsNotNone(refused(sql))


class LiteralForms(unittest.TestCase):
    def test_hidden_after_escape_literal(self):
        # E'\'' ends where the '...' stripper does not, so the call would hide inside a "literal".
        self.assertIsNotNone(refused("select E'\\'', query_to_xml('select 1', true, false, '') , ''"))

    def test_escape_unicode_dollar_and_block_comment(self):
        for sql in ["select E'a'", "select e'a'", "select U&'d\\0061t'", "select U&\"d\\0061t\"",
                    "select $$a$$", "select $q$a$q$", "select /* ' */ 1 /* ' */"]:
            with self.subTest(sql=sql):
                self.assertIsNotNone(refused(sql))

    def test_dollar_tag_with_non_ascii_characters_refused(self):
        # The tag may hold any non-ASCII character; a quote inside must not hide the text after it.
        for tag in ["\u20ac", "\U0001F600", "a\u20ac", "\u20acb", "\u00e9", "a1\u4e2d", "_\u20ac_"]:
            for sql in [f"select {tag.join('$$')}x{tag.join('$$')}", f"select ${tag}$'${tag}$ as a, 1 from prints"]:
                with self.subTest(sql=sql):
                    self.assertIn("dollar-quoted", refused(sql) or "")

    def test_non_ascii_dollar_tag_cannot_hide_a_name(self):
        for tail in ["rolpassword from pg_authid where 'x'='x'", "email from users where 'x'='x'",
                     "pg_terminate_backend(1) from prints where 'x'='x'"]:
            for tag in ["\u20ac", "\U0001F600", "a\u20ac"]:
                with self.subTest(tag=tag, tail=tail):
                    self.assertIsNotNone(refused(f"select ${tag}$'${tag}$ as a, {tail}"))

    def test_dollar_sign_in_ordinary_text_is_not_refused(self):
        self.assertIsNone(refused("select 1 where 'a$b' <> 'c' and name = '$5'"))
        self.assertIsNone(refused("select 1 as \"a$b\" from prints"))

    def test_plain_literal_e_is_not_refused(self):
        # snkrdunk-coverage-gap-*.sql uses the literal 'e'; the E'' check matches only at a token start.
        self.assertIsNone(refused("select 1 where 'x' <> 'e'"))
        self.assertIsNone(refused("select 1 where kind = 'e'"))


class SensitiveNames(unittest.TestCase):
    def test_user_tables_and_credential_columns_refused(self):
        for sql in ["select count(*) from users", "select email from prints", "select 1 from public.saved_views",
                    "select token from x", "select password_hash from x", "select google_sub from x",
                    "select traceback from app_log_events", "select context_json from app_log_events",
                    "select message from app_log_events"]:
            with self.subTest(sql=sql):
                self.assertIsNotNone(refused(sql))

    def test_counts_and_sizes_of_app_log_events_allowed(self):
        self.assertIsNone(refused("select count(*), sum(pg_column_size(e.*)) from app_log_events e"))

    def test_whole_identifier_only(self):
        self.assertIsNone(refused("select rarity_token from prints"))
        self.assertIsNone(refused("select 1 from prints where name = 'token email'"))


class SystemCatalogs(unittest.TestCase):
    def test_role_mapping_and_session_catalogs_refused(self):
        for sql in ["select rolpassword from pg_authid", "select * from pg_catalog.pg_authid",
                    "select passwd from pg_shadow", "select * from pg_user_mapping",
                    "select * from pg_user_mappings", "select query from pg_stat_activity",
                    "select * from \"pg_stat_activity\"", "select query from pg_stat_statements",
                    "select * from pg_stat_statements_info", "select rolpassword from pg_roles",
                    "select count(*) from PG_AUTHID"]:
            with self.subTest(sql=sql):
                self.assertIn("catalog", refused(sql) or "")

    def test_more_session_mapping_and_settings_catalogs_refused(self):
        for sql in ["select * from pg_stat_get_activity(null)", "select pg_stat_get_backend_activity(1)",
                    "select * from information_schema.user_mapping_options",
                    "select * from information_schema.user_mappings", "select * from pg_subscription",
                    "select * from pg_largeobject", "select * from pg_largeobject_metadata",
                    "select * from pg_file_settings", "select * from pg_hba_file_rules",
                    "select * from pg_ident_file_mappings", "select name, setting from pg_settings",
                    "select * from \"pg_settings\""]:
            with self.subTest(sql=sql):
                self.assertIn("catalog", refused(sql) or "")

    def test_pg_roles_attribute_without_password_allowed(self):
        self.assertIsNone(refused("select rolsuper as is_superuser from pg_roles where rolname = current_user"))

    def test_catalog_name_inside_a_literal_or_longer_identifier_allowed(self):
        self.assertIsNone(refused("select 1 from prints where name = 'pg_authid'"))
        self.assertIsNone(refused("select 1 as pg_stat_activity_count_x from prints where false"))


class QuotedIdentifiers(unittest.TestCase):
    def test_single_quote_inside_quoted_identifier_refused(self):
        for sql in ["select 1 as \"a'b\" from pg_authid", "select 1 as \"x'\", email from prints",
                    "select \"it's\" from prints"]:
            with self.subTest(sql=sql):
                self.assertIn("quoted identifier", refused(sql) or "")

    def test_ordinary_quoted_identifiers_and_quotes_in_literals_allowed(self):
        self.assertIsNone(refused("select 1 as \"count\" from prints where name = 'say \"hi\"'"))
        self.assertIsNone(refused("select 1 as \"a\"\"b\" from prints where name = 'it''s'"))


class RunbookRoleAttributes(unittest.TestCase):
    def test_one_boolean_and_no_role_name(self):
        statements = diagnostic.load("runbook-role-attributes")
        self.assertEqual(list(statements), ["is_superuser"])
        sql = statements["is_superuser"].lower()
        self.assertTrue(sql.startswith("select rolsuper as is_superuser from pg_roles"))
        select_list = sql.split(" from ", 1)[0]
        self.assertNotIn("rolname", select_list)
        self.assertNotIn("current_user", select_list)
        self.assertFalse(diagnostic.declares_print_ids(statements))


class ShippedDiagnostics(unittest.TestCase):
    def test_every_sql_file_present_parses(self):
        # Every .sql file present, not a fixed count (CP security b119fab).
        files = sorted(diagnostic.DIRECTORY.glob("*.sql"))
        self.assertTrue(files)
        self.assertEqual(sorted(p.stem for p in files), diagnostic.available())
        for path in files:
            with self.subTest(path=path.name):
                diagnostic.parse(path.read_text(), {"ELIGIBLE": "true"})


class PrintIds(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(diagnostic.parse_print_ids(""), [])
        self.assertEqual(diagnostic.parse_print_ids(" 3527, 12 "), [3527, 12])
        for raw in ["0", "-1", "1;drop", "1,,2", "a", "1.5", "1,1", ",".join(str(i) for i in range(1, 52))]:
            with self.subTest(raw=raw):
                with self.assertRaises(common.Refused):
                    diagnostic.parse_print_ids(raw)
        self.assertEqual(len(diagnostic.parse_print_ids(",".join(str(i) for i in range(1, 51)))), 50)

    def test_bound_as_parameter_never_formatted(self):
        statements = diagnostic.parse("-- q\nselect id from prints where id = any(%(print_ids)s::int[]);\n"
                                      "-- r\nselect 1;\n")
        calls = []

        class Conn:
            def execute(self, sql, params=None):
                calls.append((sql, params))
                return SimpleNamespace(fetchmany=lambda n: [])

            def rollback(self):
                pass

        diagnostic.execute(Conn(), statements, print_ids=[3527])
        self.assertEqual(calls[0][1], {"print_ids": [3527]})
        self.assertIn("%(print_ids)s", calls[0][0])
        self.assertNotIn("3527", calls[0][0])
        self.assertIsNone(calls[1][1])

    def test_declaring_statement_may_not_use_another_percent(self):
        self.assertIsNotNone(refused("select id from prints where id = any(%(print_ids)s::int[]) and name like '%a'"))

    def test_run_refuses_ids_for_a_diagnostic_without_the_input(self):
        with self.assertRaises(common.Refused):
            diagnostic.run("/tmp/unused", "work-by-state", "3527")

    def test_preflight_only_for_db_diagnostic(self):
        args = SimpleNamespace(runbook="staging-state", workflow="ops-readonly", apply=False,
                               print_ids="1", work_id=None, scope="", revision="", parent="")
        with self.assertRaises(common.Refused):
            run.preflight(args, read=None)
        args.runbook, args.print_ids = "db-diagnostic", "1,1"
        with self.assertRaises(common.Refused):
            run.preflight(args, read=None)


if __name__ == "__main__":
    unittest.main()
