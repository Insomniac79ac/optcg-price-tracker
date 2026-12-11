"""P-160 card type correction on a disposable local PostgreSQL database: exactly one row, both ways."""

import os
import runpy
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from tests.pg_url import admin_url, postgres_unavailable, postgres_url, server_label

API = Path(__file__).resolve().parents[1]
MIGRATION = API / "alembic/versions/b7c3e5a91d42_correct_p160_card_type.py"
PARENT = "e216c1c45131"
REVISION = "b7c3e5a91d42"
STORED = "キャラクタークター"

INSERT = ("INSERT INTO canonical_cards (id, card_code, name_jp, rarity, card_type) "
          "VALUES (:i, :c, 'n', 'P', :t)")
NEIGHBOURS = ((1, "OP01-001", "Leader"), (2, "P-159", "Character"), (3, "P-161", STORED))


@pytest.fixture()
def database():
    name = "opcg_test_p160_type_" + uuid.uuid4().hex[:12]
    admin = create_engine(admin_url(), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    except OperationalError:
        admin.dispose()
        postgres_unavailable(f"Disposable PostgreSQL unavailable at {server_label()}")
    engine = create_engine(postgres_url(name))

    def migrate(action, revision, *, expect_success=True):
        result = subprocess.run([sys.executable, "-m", "alembic", action, revision], cwd=API,
                                env=dict(os.environ, DATABASE_URL=postgres_url(name)),
                                capture_output=True, text=True, timeout=300)
        output = result.stdout + result.stderr
        if expect_success:
            assert result.returncode == 0, output
        else:
            assert result.returncode != 0, output
        return output

    def seed(rows):
        with engine.begin() as conn:
            for i, c, t in rows:
                conn.execute(text(INSERT), {"i": i, "c": c, "t": t})

    def cards():
        with engine.connect() as conn:
            return {r[0]: tuple(r[1:]) for r in conn.execute(text(
                "SELECT id, card_code, card_type, updated_at FROM canonical_cards ORDER BY id"))}

    def revision():
        with engine.connect() as conn:
            return conn.scalar(text("SELECT version_num FROM alembic_version"))

    def edit(card_type):
        with engine.begin() as conn:
            conn.execute(text("UPDATE canonical_cards SET card_type = :t WHERE id = 8057"), {"t": card_type})

    migrate("upgrade", PARENT)
    try:
        yield migrate, seed, cards, revision, edit
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def test_upgrade_changes_only_that_row_and_downgrade_restores_it_exactly(database):
    migrate, seed, cards, revision, edit = database
    seed(NEIGHBOURS + ((8057, "P-160", STORED),))
    before = cards()

    migrate("upgrade", REVISION)
    after = cards()
    assert after[8057][:2] == ("P-160", "Character")
    assert after[8057][2] == before[8057][2]  # updated_at untouched
    assert {k: v for k, v in after.items() if k != 8057} == {k: v for k, v in before.items() if k != 8057}

    migrate("downgrade", PARENT)
    assert cards() == before
    assert cards()[8057][1] == STORED
    migrate("upgrade", REVISION)
    assert cards() == after


@pytest.mark.parametrize(
    "rows",
    [
        ((8057, "P-160", "Event"),),  # the card holds some other value
        ((8057, "P-161", STORED),),  # the id holds another card
        ((9000, "P-160", STORED),),  # the code sits on another id
    ],
)
def test_any_other_match_fails_the_step_and_changes_nothing(database, rows):
    migrate, seed, cards, revision, edit = database
    seed(NEIGHBOURS[:2] + rows)
    before = cards()
    output = migrate("upgrade", REVISION, expect_success=False)
    assert "expected exactly 1" in output
    assert cards() == before
    assert revision() == PARENT


def test_downgrade_fails_when_the_card_no_longer_holds_the_corrected_value(database):
    migrate, seed, cards, revision, edit = database
    seed((NEIGHBOURS[0], (8057, "P-160", STORED)))
    migrate("upgrade", REVISION)
    edit("Event")
    before = cards()
    output = migrate("downgrade", PARENT, expect_success=False)
    assert "expected exactly 1" in output
    assert cards() == before
    assert revision() == REVISION


def test_an_already_corrected_card_makes_the_upgrade_fail(database):
    migrate, seed, cards, revision, edit = database
    seed((NEIGHBOURS[0], (8057, "P-160", "Character")))
    before = cards()
    output = migrate("upgrade", REVISION, expect_success=False)
    assert "matched 0 rows" in output
    assert cards() == before
    assert revision() == PARENT


def test_a_database_without_the_card_passes_both_ways_unchanged(database):
    migrate, seed, cards, revision, edit = database
    seed(NEIGHBOURS)
    before = cards()
    migrate("upgrade", REVISION)
    assert revision() == REVISION and cards() == before
    migrate("downgrade", PARENT)
    assert revision() == PARENT and cards() == before


def test_offline_plan_is_the_same_checked_statement(database):
    migrate, seed, cards, revision, edit = database
    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", f"{PARENT}:{REVISION}", "--sql"],
                            cwd=API, env=dict(os.environ, DATABASE_URL=postgres_url()),
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr
    assert "UPDATE canonical_cards SET card_type = 'Character'" in result.stdout
    assert "expected exactly 1" in result.stdout


def test_revision_sits_on_the_eb05_release_date_in_one_linear_history():
    config = Config()
    config.set_main_option("script_location", str(API / "alembic"))
    scripts = ScriptDirectory.from_config(config)
    migration = runpy.run_path(str(MIGRATION))
    # Later revisions may sit on top of it; it must stay in the one linear history.
    assert len(scripts.get_heads()) == 1
    assert migration["revision"] in {r.revision for r in scripts.walk_revisions()}
    assert migration["down_revision"] == PARENT
