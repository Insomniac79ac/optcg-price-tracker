"""ST-37 and ST-38 release dates stay tied to their frozen Bandai evidence and the linear history."""

import json
import runpy
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.models.release_product import RELEASE_DATE_SOURCES
from app.services.official_cardlist import product_code_from_display_name

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "docs/evidence/st37-st38-release-date-2026-12-14.json"
MIGRATION = ROOT / "services/api/alembic/versions/fb757d444b30_st37_st38_release_date.py"
SCOPES = ROOT / "docs/agent/CATALOGUE_IMPORT_SCOPES.json"


def test_migration_matches_evidence_and_is_the_single_head():
    evidence = json.loads(EVIDENCE.read_text())
    migration = runpy.run_path(str(MIGRATION))
    rows = tuple((r["source_catalogue"], r["official_code"], r["release_date"], r["classification"])
                 for r in evidence["accepted_mapping"])
    assert rows == migration["ACCEPTED_RELEASE_DATES"] == (
        ("bandai_jp", "ST-37", "2026-12-19", "DATE_VERIFIED_SINGLE_SOURCE"),
        ("bandai_jp", "ST-38", "2026-12-19", "DATE_VERIFIED_SINGLE_SOURCE"))
    assert {r[3] for r in rows} <= set(RELEASE_DATE_SOURCES)
    assert all(o["source_url"].startswith("https://www.onepiece-cardgame.com/products/")
               for o in evidence["observations"])
    config = Config()
    config.set_main_option("script_location", str(ROOT / "services/api/alembic"))
    scripts = ScriptDirectory.from_config(config)
    # Later revisions may sit on top of it; it must stay in the one linear history.
    assert len(scripts.get_heads()) == 1
    assert migration["revision"] in {r.revision for r in scripts.walk_revisions()}
    assert migration["down_revision"] == "b7c3e5a91d42"


def test_codes_are_the_ones_the_import_derives_from_bandai_titles():
    # The import stores the code Bandai brackets at the end of the series title, so the
    # migration's match keys are the codes the st-37 and st-38 imports will create.
    for title, code in (("スタートデッキ 砂漠の王女と海賊たち【ST-37】", "ST-37"),
                        ("スタートデッキ バロックワークス【ST-38】", "ST-38")):
        assert product_code_from_display_name(title) == code
