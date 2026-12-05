"""Does a wall-clock deadline that fires inside page.goto reach collect's
DeadlineExceeded handler? Local fakes only: a real signal.alarm deadline and a
fake page whose goto blocks longer than the deadline. No network.

The existing deadline tests (test_turn_browser "deadline") patch
goto_and_capture_raw itself to raise, so they never run its `except Exception`.
These tests run the real helper.
"""

import time
import unittest
from unittest.mock import MagicMock, patch

from yuyutei_collector import browser, collect
from yuyutei_collector.batch import run_batch
from yuyutei_collector.browser import DeadlineExceeded, deadline, goto_and_capture_raw

from tests.test_raw_before_parse import GOOD_EXTRACTION, RawBeforeParseFixture


def _blocking_goto(*_args, **_kwargs):
    time.sleep(3)  # longer than the 1 s deadline below; the alarm interrupts it
    raise AssertionError("the deadline should have fired first")


class DeadlineInsideGotoHelperTests(unittest.TestCase):
    def test_deadline_raised_inside_goto_is_returned_as_an_error_step(self):
        page = MagicMock()
        page.goto.side_effect = _blocking_goto
        start = time.monotonic()
        with deadline(1, "product_navigation"):
            step = goto_and_capture_raw(page, "https://example.invalid/card")
        self.assertLess(time.monotonic() - start, 2.5)
        # Observed behaviour at staging 79741b08: the helper swallows it.
        self.assertEqual(step["error"], "DeadlineExceeded: product_navigation")
        self.assertNotIn("html", step)


class DeadlineInsideGotoCollectTests(RawBeforeParseFixture):
    def test_product_deadline_during_goto_does_not_reach_the_watchdog_handler(self):
        playwright = collect.sync_playwright.return_value
        page = playwright.chromium.launch.return_value.new_context.return_value.new_page.return_value
        page.goto.side_effect = _blocking_goto
        events = []
        with (
            patch.object(collect, "warm_up_homepage", return_value=self._normal_homepage()),
            patch.object(collect, "extract_with_agreement", return_value=GOOD_EXTRACTION),
            patch.object(collect.settings, "PRODUCT_NAV_TIMEOUT_S", 1),
            patch.object(collect, "log_event", side_effect=lambda e, **f: events.append((e, f))),
        ):
            result = run_batch(session_factory=self.Session)
        names = [e for e, _ in events]
        product = [f for e, f in events if e == "product_result"]
        print("events:", names)
        print("product_result:", product)
        print("outcomes:", [(r.stage, r.failure_stage, r.reasons) for r in result.results])
        # Observed: no watchdog_triggered event; the deadline shows up as a
        # product_result navigation error instead.
        self.assertNotIn("watchdog_triggered", names)
        self.assertEqual(product[0]["error"], "DeadlineExceeded: product_navigation")


if __name__ == "__main__":
    unittest.main()
