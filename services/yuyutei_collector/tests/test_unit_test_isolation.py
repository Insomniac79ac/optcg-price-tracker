"""Guard for tests/conftest.py: module-level sessions refuse at connect, at once."""
from __future__ import annotations

import time
import unittest

from sqlalchemy import text

from yuyutei_collector import collect, db, telemetry


class ModuleSessionsRefuseTestCase(unittest.TestCase):
    def test_module_factories_are_bound_to_the_refusing_engine(self):
        for module in (telemetry, collect, db):
            with self.subTest(module=module.__name__):
                session = module.SessionLocal()
                try:
                    self.assertEqual(session.get_bind().url.host, None)
                    with self.assertRaises(ConnectionRefusedError):
                        session.execute(text("select 1"))
                finally:
                    session.close()

    def test_selected_batch_write_fails_fast_and_returns_false(self):
        started = time.monotonic()
        ok = telemetry.record_selected_batch(
            batch_run_id="isolation-guard", source_id=1, mapping_ids=[1, 2]
        )
        self.assertFalse(ok)
        self.assertLess(time.monotonic() - started, 2.0)
