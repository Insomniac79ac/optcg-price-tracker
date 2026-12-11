"""A wall-clock deadline that fires inside page.goto must reach the caller
that set it. Local fakes only: a real signal.alarm deadline and a fake page
whose goto blocks longer than the deadline. No network.

The other deadline tests (test_turn_browser "deadline") patch
goto_and_capture_raw itself to raise, so they never run its except clauses.
These tests run the real helper.
"""

import time
import unittest
from unittest.mock import MagicMock, patch

from yuyutei_collector import collect
from yuyutei_collector.batch import run_batch
from yuyutei_collector.browser import DeadlineExceeded, deadline, goto_and_capture_raw

from tests.test_raw_before_parse import GOOD_EXTRACTION, RawBeforeParseFixture


def _blocking_goto(*_args, **_kwargs):
    time.sleep(3)  # longer than the 1 s deadline below; the alarm interrupts it
    raise AssertionError("the deadline should have fired first")


class DeadlineInsideGotoHelperTests(unittest.TestCase):
    def test_deadline_raised_inside_goto_propagates(self):
        page = MagicMock()
        page.goto.side_effect = _blocking_goto
        start = time.monotonic()
        with self.assertRaises(DeadlineExceeded) as raised:
            with deadline(1, "product_navigation"):
                goto_and_capture_raw(page, "https://example.invalid/card")
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertEqual(str(raised.exception), "product_navigation")

    def test_ordinary_navigation_error_is_still_an_error_step(self):
        page = MagicMock()
        page.goto.side_effect = RuntimeError("net::ERR_CONNECTION_RESET")
        step = goto_and_capture_raw(page, "https://example.invalid/card")
        self.assertEqual(step["error"], "RuntimeError: net::ERR_CONNECTION_RESET")
        self.assertNotIn("html", step)


class DeadlineInsideGotoCollectTests(RawBeforeParseFixture):
    def _page(self):
        playwright = collect.sync_playwright.return_value
        return playwright.chromium.launch.return_value.new_context.return_value.new_page.return_value

    def _run(self, patches):
        events = []
        with patch.object(collect, "log_event", side_effect=lambda e, **f: events.append((e, f))):
            for p in patches:
                p.start()
            try:
                result = run_batch(session_factory=self.Session)
            finally:
                for p in reversed(patches):
                    p.stop()
        return events, result

    def test_product_deadline_during_goto_reaches_the_watchdog_handler(self):
        self._page().goto.side_effect = _blocking_goto
        events, result = self._run([
            patch.object(collect, "warm_up_homepage", return_value=self._normal_homepage()),
            patch.object(collect, "extract_with_agreement", return_value=GOOD_EXTRACTION),
            patch.object(collect.settings, "PRODUCT_NAV_TIMEOUT_S", 1),
        ])
        names = [e for e, _ in events]
        self.assertIn("watchdog_triggered", names)
        self.assertNotIn("product_result", names)
        watchdog = [f for e, f in events if e == "watchdog_triggered"]
        self.assertEqual(watchdog[0]["label"], "product_navigation")
        outcome = result.results[0]
        self.assertEqual(outcome.stage, "operational_error")
        self.assertEqual(outcome.failure_stage, "product")
        self.assertFalse(outcome.browser_unusable)
        self.assertEqual(outcome.reasons, ["watchdog_triggered:product_navigation"])

    def test_homepage_deadline_during_goto_reaches_the_watchdog_handler(self):
        # The real warm_up_homepage: its own homepage_navigation deadline
        # around the real helper.
        self._page().goto.side_effect = _blocking_goto
        events, result = self._run([
            patch.object(collect.settings, "HOMEPAGE_NAV_TIMEOUT_S", 1),
        ])
        names = [e for e, _ in events]
        self.assertIn("watchdog_triggered", names)
        self.assertNotIn("homepage_result", names)
        self.assertNotIn("homepage_gate_failed", names)
        watchdog = [f for e, f in events if e == "watchdog_triggered"]
        self.assertEqual(watchdog[0]["label"], "homepage_navigation")
        outcome = result.results[0]
        self.assertEqual(outcome.stage, "operational_error")
        self.assertEqual(outcome.failure_stage, "homepage")
        self.assertFalse(outcome.browser_unusable)


if __name__ == "__main__":
    unittest.main()
