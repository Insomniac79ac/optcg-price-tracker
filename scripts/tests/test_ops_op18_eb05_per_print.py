"""Fixture test for scripts/diagnostics/yuyu-op18-eb05-per-print.sql on the real schema.

Rows are inserted in one transaction and diagnostic.execute rolls it back, so nothing persists.
"""
import json
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import diagnostic  # noqa: E402

NAME = "yuyu-op18-eb05-per-print"
ONE = "exactly_one_eligible_print_in_resolved_release"
KIND = "unique_listing_kind_resolves_one_release_sibling"
ART = "retained_positive_unique_physical_artwork_review"


class Loads(unittest.TestCase):
    def test_sections_and_lint(self):
        statements = diagnostic.load(NAME)
        self.assertEqual(list(statements), ["a_upper_bound", "groups", "per_print"])
        self.assertFalse(diagnostic.declares_print_ids(statements))


@unittest.skipUnless(os.environ.get("OPS_TEST_POSTGRES_URL") or os.environ.get("REQUIRE_POSTGRES"),
                     "OPS_TEST_POSTGRES_URL not set")
class PerPrintOnPostgres(unittest.TestCase):
    """Two prints sharing a code (base and p1), a mapped print, a print claimed twice, a
    two-rule group, a SNKRDUNK-type group, an inactive print and another release."""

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
        found = conn.execute("select id from sources where name = 'yuyutei'").fetchone()
        src = found["id"] if found else self._one(
            conn, "insert into sources (name, base_url) values ('yuyutei', 'https://yuyu-tei.jp')", ())
        rel = {}
        for code in ("OP-18", "EB-05", "OP-17"):
            rel[code] = self._one(conn, "insert into release_products (source_catalogue, display_name, first_seen_name,"
                                  " source_series_id, source_url, official_code) values ('fixture', %s, %s, %s, %s, %s)",
                                  (code, code, code, f"https://example.invalid/{code}", code))
        card = {}
        for code in ("OP18-001", "OP18-002", "EB05-006", "EB05-010", "OP17-001"):
            card[code] = self._one(conn, "insert into canonical_cards (card_code, card_type, original_set_code, rarity,"
                                   " name_en) values (%s, 'CHARACTER', %s, 'R', %s)", (code, code[:4], code))

        def print_(code, release, variant, active=True):
            return self._one(conn, "insert into card_prints (canonical_card_id, language, release_product_id,"
                             " official_asset_variant, artwork_key, official_rarity, verification_status, is_active)"
                             " values (%s, 'ja', %s, %s, %s, 'R', 'verified', %s)",
                             (card[code], rel[release], variant, f"{code}-{variant}", active))

        p = {"base": print_("OP18-001", "OP-18", "base"), "p1": print_("OP18-001", "OP-18", "p1"),
             "inactive": print_("OP18-002", "OP-18", "base", active=False),
             "mapped": print_("EB05-006", "EB-05", "base"), "claimed": print_("EB05-010", "EB-05", "base"),
             "other": print_("OP17-001", "OP-17", "base")}
        conn.execute("insert into source_card_mappings (source_id, source_card_id, source_url, card_print_id,"
                     " canonical_source_listing_identity) values (%s, 'm1', 'https://yuyu-tei.jp/m1', %s, 'L-mapped')",
                     (src, p["mapped"]))
        groups = {}

        def group(key, status, reasons, alternatives, kind="yuyutei_candidate", listing=None):
            gid = self._one(conn, "insert into source_mapping_proposal_groups (source_id, canonical_source_listing_identity,"
                            " source_url, source_candidate_type, source_candidate_id, resolution_status, resolver_version,"
                            " evidence_digest, evidence_summary_json, resolution_reasons_json)"
                            " values (%s, %s, %s, %s, %s, %s, 'fixture', %s, '{}', %s)",
                            (src, listing or f"L-{key}", f"https://yuyu-tei.jp/{key}", kind, len(groups) + 1, status,
                             f"{len(groups) + 1:064d}", json.dumps(reasons)))
            groups[key] = gid
            for print_key, recommended in alternatives:
                conn.execute("insert into source_mapping_proposal_alternatives (proposal_group_id, card_print_id,"
                             " recommended, supporting_evidence_json, missing_evidence_json, conflict_reasons_json)"
                             " values (%s, %s, %s, '[]', '[]', '[]')", (gid, p[print_key], recommended))

        group("g1", "exact", [ONE], [("base", True)])
        group("g2", "ambiguous", [], [("base", False), ("p1", False)])
        group("g3", "exact", [KIND], [("mapped", True)])
        group("g4", "exact", [ONE], [("claimed", True)], listing="L-mapped")
        group("g5", "exact", [ART], [("claimed", True)])
        group("g6", "exact", [KIND, ART], [("p1", True)])
        group("g7", "exact", [ONE], [("p1", True)], kind="snkrdunk_candidate")
        group("g8", "exact", [ONE], [("other", True)])
        group("g9", "exact", [ONE], [("inactive", True)])
        return p, groups

    def test_fixture(self):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            p, g = self._fixture(conn)
            out = diagnostic.execute(conn, diagnostic.load(NAME))
            # execute rolled the fixture back
            self.assertEqual(conn.execute("select count(*) n from source_mapping_proposal_groups"
                                          " where resolver_version = 'fixture'").fetchone()["n"], 0)

        per = {r["print_id"]: r for r in out["per_print"]["rows"]}
        self.assertEqual(set(per), {p["base"], p["p1"], p["mapped"], p["claimed"]})
        self.assertEqual((per[p["base"]]["code"], per[p["base"]]["kind"]), ("OP18-001", "plain"))
        self.assertEqual((per[p["p1"]]["code"], per[p["p1"]]["kind"]), ("OP18-001", "parallel"))
        self.assertEqual([per[p["base"]][k] for k in ("exact_pending_recommending", "ambiguous_naming", "groups_naming")],
                         [1, 1, 2])
        self.assertEqual([per[p["p1"]][k] for k in ("exact_pending_recommending", "ambiguous_naming", "groups_naming")],
                         [1, 1, 2])
        self.assertTrue(per[p["mapped"]]["mapped"])
        self.assertFalse(per[p["claimed"]]["mapped"])
        self.assertEqual(per[p["claimed"]]["exact_pending_recommending"], 2)
        self.assertEqual({r["release_n"] for r in out["per_print"]["rows"]}, {"OP18", "EB05"})

        rows = {r["group_id"]: r for r in out["groups"]["rows"]}
        self.assertEqual(set(rows), {g["g1"], g["g2"], g["g3"], g["g4"], g["g5"], g["g6"]})
        self.assertEqual(rows[g["g2"]]["alternatives"], 2)
        self.assertIsNone(rows[g["g2"]]["recommended_pending_print_id"])
        self.assertTrue(rows[g["g4"]]["listing_mapped_to_other_print"])
        self.assertFalse(rows[g["g3"]]["listing_mapped_to_other_print"])

        bound = {r["release_n"]: r for r in out["a_upper_bound"]["rows"]}
        self.assertEqual(set(bound), {"OP18", "EB05"})
        op18, eb05 = bound["OP18"], bound["EB05"]
        self.assertEqual([op18[k] for k in ("exact_pending_groups", "naming_exactly_one_eligible",
                                            "excluded_not_exactly_one_rule", "a_upper_bound")], [2, 1, 1, 1])
        self.assertEqual([eb05[k] for k in ("exact_pending_groups", "excluded_print_source_already_mapped",
                                            "excluded_print_claimed_by_two_proposals", "a_upper_bound")], [3, 1, 2, 0])


if __name__ == "__main__":
    unittest.main()
