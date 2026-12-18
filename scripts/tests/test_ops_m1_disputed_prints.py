"""Fixture test for scripts/diagnostics/m1-disputed-prints.sql on the real schema.

Rows are inserted in one transaction and diagnostic.execute rolls it back, so nothing persists.
"""
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import diagnostic  # noqa: E402

NAME = "m1-disputed-prints"
COLUMNS = ["source_count", "prints", "pair_over_1_5x", "pair_over_2x",
           "range_over_1_5x_3plus_upper_bound", "range_over_2x_3plus_upper_bound"]


class Loads(unittest.TestCase):
    def test_one_statement_and_lint(self):
        statements = diagnostic.load(NAME)
        self.assertEqual(list(statements), ["m1_disputed_prints"])
        self.assertFalse(diagnostic.declares_print_ids(statements))

    def test_reads_one_table_only(self):
        sql = diagnostic.load(NAME)["m1_disputed_prints"].lower()
        self.assertNotIn("join", sql)
        self.assertNotIn("provenance", sql)
        self.assertEqual(sql.count("from market_index_snapshots"), 2)


@unittest.skipUnless(os.environ.get("OPS_TEST_POSTGRES_URL") or os.environ.get("REQUIRE_POSTGRES"),
                     "OPS_TEST_POSTGRES_URL not set")
class DisputedPrintsOnPostgres(unittest.TestCase):
    """Newest day: one source, two sources at exactly 1.5x, 1.51x and 2.5x, three sources at 1.6x
    and 1.2x, four sources at 3x, and a no-coverage row. An older day holds a 3x pair that must
    not be counted."""

    @classmethod
    def setUpClass(cls):
        url = os.environ.get("OPS_TEST_POSTGRES_URL")
        if not url:
            raise AssertionError("REQUIRE_POSTGRES=1 but OPS_TEST_POSTGRES_URL is not set")
        import sqlalchemy as sa
        import app.models  # noqa: F401
        import app.official_images.models  # noqa: F401
        from app.db import Base

        engine = sa.create_engine(url)
        Base.metadata.create_all(engine)
        engine.dispose()
        cls.dsn = url.replace("postgresql+psycopg://", "postgresql://")

    def _one(self, conn, sql, params):
        return conn.execute(sql + " returning id", params).fetchone()["id"]

    def _fixture(self, conn):
        rel = self._one(conn, "insert into release_products (source_catalogue, display_name, first_seen_name,"
                        " source_series_id, source_url, official_code) values ('fixture', 'M1', 'M1', 'M1',"
                        " 'https://example.invalid/M1', 'M1')", ())
        prints = []
        for n in range(9):
            card = self._one(conn, "insert into canonical_cards (card_code, card_type, original_set_code, rarity,"
                             " name_en) values (%s, 'CHARACTER', 'M1', 'R', %s)", (f"M1-{n:03d}", f"M1-{n:03d}"))
            prints.append(self._one(conn, "insert into card_prints (canonical_card_id, language, release_product_id,"
                                    " official_asset_variant, artwork_key, official_rarity, verification_status,"
                                    " is_active) values (%s, 'ja', %s, 'base', %s, 'R', 'verified', true)",
                                    (card, rel, f"M1-{n:03d}-base")))

        def snap(print_id, day, sources, low, high):
            value = None if sources == 0 else (low or 1000)
            coverage = "none" if sources == 0 else "full"
            conn.execute("insert into market_index_snapshots (card_print_id, calculated_at, snapshot_date,"
                         " index_value_jpy, calculation_method, source_count, coverage_status, confidence,"
                         " source_price_range_low_jpy, source_price_range_high_jpy, index_version,"
                         " source_semantics_version, provenance) values (%s, %s, %s, %s, 'fixture', %s, %s, 'low',"
                         " %s, %s, 3, 1, '{}')",
                         (print_id, f"{day} 00:10:00+00", day, value, sources, coverage, low, high))

        newest, older = "2999-01-02", "2999-01-01"
        snap(prints[0], newest, 1, None, None)
        snap(prints[1], newest, 2, 1000, 1500)   # exactly 1.5x: not disputed
        snap(prints[2], newest, 2, 1000, 1510)   # 1.51x: over 1.5x, not over 2x
        snap(prints[3], newest, 2, 1000, 2500)   # 2.5x: over both
        snap(prints[4], newest, 3, 1000, 1600)   # 3 sources, 1.6x: upper bound only
        snap(prints[5], newest, 3, 1000, 1200)   # 3 sources, 1.2x: not counted
        snap(prints[6], newest, 4, 1000, 3000)   # 4 sources, 3x: upper bound, both
        snap(prints[7], newest, 0, None, None)   # no coverage, null value and range
        snap(prints[8], older, 2, 1000, 3000)    # older day: never counted
        return prints

    def test_fixture(self):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            self._fixture(conn)
            out = diagnostic.execute(conn, diagnostic.load(NAME))
            # execute rolled the fixture back
            self.assertEqual(conn.execute("select count(*) n from market_index_snapshots"
                                          " where calculation_method = 'fixture'").fetchone()["n"], 0)

        rows = out["m1_disputed_prints"]["rows"]
        self.assertFalse(out["m1_disputed_prints"]["truncated"])
        self.assertEqual(list(rows[0]), COLUMNS)
        got = {r["source_count"]: [r[c] for c in COLUMNS[1:]] for r in rows}
        self.assertEqual(got, {
            0: [1, 0, 0, 0, 0],
            1: [1, 0, 0, 0, 0],
            2: [3, 2, 1, 0, 0],
            3: [2, 0, 0, 1, 0],
            4: [1, 0, 0, 1, 1],
        })
        self.assertEqual([r["source_count"] for r in rows], [0, 1, 2, 3, 4])


if __name__ == "__main__":
    unittest.main()
