"""Alembic cycle for the ST-37 and ST-38 release dates on a disposable local PostgreSQL database."""

import os
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from tests.pg_url import admin_url, postgres_unavailable, postgres_url, server_label

API = Path(__file__).resolve().parents[1]
PARENT = "b7c3e5a91d42"
REVISION = "fb757d444b30"
INSERT = ("INSERT INTO release_products (source_catalogue,official_code,display_name,first_seen_name,"
          "source_series_id,source_url,verification_status) VALUES ('bandai_jp',:code,:code,:code,:code,"
          "'https://example.test/evidence','verified')")


def test_st37_st38_upgrade_downgrade_upgrade_and_absent_products():
    name = "opcg_test_st37_date_" + uuid.uuid4().hex[:12]
    admin = create_engine(admin_url(), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    except OperationalError:
        admin.dispose()
        postgres_unavailable(f"Disposable PostgreSQL unavailable at {server_label()}")
    engine = create_engine(postgres_url(name))

    def migrate(action, revision):
        result = subprocess.run([sys.executable, "-m", "alembic", action, revision], cwd=API,
                                env=dict(os.environ, DATABASE_URL=postgres_url(name)),
                                capture_output=True, text=True, timeout=300)
        assert result.returncode == 0, result.stdout + result.stderr

    def dates():
        with engine.connect() as conn:
            return {r[0]: (str(r[1]) if r[1] else None, r[2], str(r[3])) for r in conn.execute(text(
                "SELECT official_code,released_on,release_date_source,updated_at FROM release_products "
                "WHERE official_code IN ('ST-36','ST-37','ST-38','EB-05') ORDER BY official_code"))}

    try:
        # Before the imports the products do not exist: the revision changes no rows and does not fail.
        migrate("upgrade", PARENT)
        migrate("upgrade", REVISION)
        assert "ST-37" not in dates() and "ST-38" not in dates()
        migrate("downgrade", PARENT)

        with engine.begin() as conn:
            for code in ("ST-36", "ST-37", "ST-38", "EB-05"):
                conn.execute(text(INSERT + " ON CONFLICT DO NOTHING"), {"code": code})
            # ST-36 stays undated: the revision names only ST-37 and ST-38.
            conn.execute(text("UPDATE release_products SET released_on='2026-10-31',"
                              "release_date_source='DATE_VERIFIED_SINGLE_SOURCE' WHERE official_code='EB-05'"))
        before = dates()
        assert before["ST-37"][:2] == (None, None) and before["ST-38"][:2] == (None, None)

        migrate("upgrade", REVISION)
        after = dates()
        for code in ("ST-37", "ST-38"):
            assert after[code][:2] == ("2026-12-19", "DATE_VERIFIED_SINGLE_SOURCE")
            assert after[code][2] == before[code][2]  # updated_at preserved
        assert after["ST-36"] == before["ST-36"] and after["EB-05"] == before["EB-05"]

        migrate("downgrade", PARENT)
        assert dates() == before
        migrate("upgrade", REVISION)
        assert dates() == after
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def test_a_dated_st37_keeps_its_date():
    """An ST-37 already dated (by hand or another source) is not overwritten, and downgrade leaves it."""
    name = "opcg_test_st37_kept_" + uuid.uuid4().hex[:12]
    admin = create_engine(admin_url(), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    except OperationalError:
        admin.dispose()
        postgres_unavailable(f"Disposable PostgreSQL unavailable at {server_label()}")
    engine = create_engine(postgres_url(name))
    env = dict(os.environ, DATABASE_URL=postgres_url(name))

    def migrate(action, revision):
        result = subprocess.run([sys.executable, "-m", "alembic", action, revision], cwd=API, env=env,
                                capture_output=True, text=True, timeout=300)
        assert result.returncode == 0, result.stdout + result.stderr

    def st37():
        with engine.connect() as conn:
            return conn.execute(text("SELECT released_on::text, release_date_source FROM release_products "
                                     "WHERE official_code='ST-37'")).one()

    try:
        migrate("upgrade", PARENT)
        with engine.begin() as conn:
            conn.execute(text(INSERT), {"code": "ST-37"})
            conn.execute(text("UPDATE release_products SET released_on='2026-12-20',"
                              "release_date_source='DATE_VERIFIED_CORROBORATED' WHERE official_code='ST-37'"))
        migrate("upgrade", REVISION)
        assert tuple(st37()) == ("2026-12-20", "DATE_VERIFIED_CORROBORATED")
        migrate("downgrade", PARENT)
        assert tuple(st37()) == ("2026-12-20", "DATE_VERIFIED_CORROBORATED")
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
