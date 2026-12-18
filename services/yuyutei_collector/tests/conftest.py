"""Keep the collector unit tests off any network database.

Some code under test writes through module-level session factories built from
settings.DATABASE_URL (telemetry.py, collect.py, and db.SessionLocal for lazy
imports), even when a test injects its own session_factory into run_batch.
Without this fixture the tests pass only because that connect fails fast on a
runner where the default host does not resolve; on a machine where it resolves
to something that accepts the socket and never answers, psycopg waits forever.

Every test gets factories whose sessions build normally but refuse at the first
connect, without opening a socket: the same outcome as CI's failed connect. A
test that needs a real session still patches the name itself
(patch.object(telemetry, "SessionLocal", ...)); its patch wins for its scope.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from yuyutei_collector import collect, db, telemetry


class UnitTestDatabaseRefused(ConnectionRefusedError):
    """Raised at connect by the default session factories inside unit tests."""


def _refuse_connect():
    raise UnitTestDatabaseRefused("no database in collector unit tests")


refusing_engine = create_engine("postgresql+psycopg://", creator=_refuse_connect)
RefusingSessionLocal = sessionmaker(
    bind=refusing_engine, autoflush=False, expire_on_commit=False
)


@pytest.fixture(autouse=True)
def _module_sessions_refuse(monkeypatch):
    monkeypatch.setattr(telemetry, "SessionLocal", RefusingSessionLocal)
    monkeypatch.setattr(collect, "SessionLocal", RefusingSessionLocal)
    monkeypatch.setattr(db, "SessionLocal", RefusingSessionLocal)
