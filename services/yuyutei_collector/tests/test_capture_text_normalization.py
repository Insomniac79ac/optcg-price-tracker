"""Captured page text that cannot be stored (a lone UTF-16 surrogate) and free
exception text, Yuyu-Tei side of the #325 helper. Fake pages only: no network,
no browser, no database."""

import ast
import hashlib
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from yuyutei_collector import browser
from yuyutei_collector.browser import (
    LOG_TEXT_MAX,
    NORMALIZED_OFFSETS_MAX,
    capture_response,
    goto_and_capture_raw,
    log_event,
    log_text,
    normalize_capture_text,
)

PACKAGE = Path(browser.__file__).resolve().parent


class FakeResponse:
    status = 200
    ok = True


class FakePage:
    def __init__(self, html, title="遊々亭", url="https://yuyu-tei.jp/", error=None):
        self._html, self._title, self.url, self._error = html, title, url, error

    def goto(self, url, wait_until=None, timeout=None):
        if self._error is not None:
            raise self._error
        return FakeResponse()

    def wait_for_timeout(self, ms):
        return None

    def title(self):
        return self._title

    def content(self):
        return self._html


class NormalizeCaptureTextTest(unittest.TestCase):
    def test_text_that_encodes_is_returned_unchanged(self):
        for text in ("遊々亭 トップ", "pair \U0001f600 ok", ""):
            self.assertEqual(normalize_capture_text(text), (text, None))

    def test_lone_high_and_low_surrogates_become_replacement_characters(self):
        for point in (0xD83D, 0xDE00):
            text = "ab" + chr(point) + "cd"
            out, evidence = normalize_capture_text(text)
            self.assertEqual(out, "ab\ufffdcd")
            self.assertEqual(evidence["lone_surrogates"], 1)
            self.assertEqual(evidence["offsets"], [f"2:{point:04x}"])
            self.assertEqual(
                evidence["original_sha256"],
                hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest(),
            )

    def test_offsets_are_capped_and_the_count_is_not(self):
        text = "\ud800" * 17
        out, evidence = normalize_capture_text(text)
        self.assertEqual(out, "\ufffd" * 17)
        self.assertEqual(evidence["lone_surrogates"], 17)
        self.assertEqual(len(evidence["offsets"]), NORMALIZED_OFFSETS_MAX)


class CaptureResponseTest(unittest.TestCase):
    def test_clean_page_has_no_evidence_and_is_unchanged(self):
        html = "<html><body>遊々亭 " + "x" * 600 + "</body></html>"
        step = capture_response(FakePage(html), FakeResponse(), 0.5)
        self.assertEqual(step["html"], html)
        self.assertNotIn("text_normalized", step)
        self.assertEqual(step["html_bytes"], len(html.encode("utf-8")))

    def test_lone_surrogate_in_html_and_title_is_normalized_with_evidence(self):
        html = "<html><body>遊々亭 \udc00 " + "x" * 600 + "</body></html>"
        step = capture_response(FakePage(html, title="t\ud800"), FakeResponse(), 0.5)
        self.assertNotIn("\udc00", step["html"])
        self.assertIn("\ufffd", step["html"])
        self.assertEqual(step["page_title"], "t\ufffd")
        self.assertEqual(set(step["text_normalized"]), {"html", "page_title"})
        self.assertEqual(step["html_bytes"], len(step["html"].encode("utf-8")))
        # Classification runs on the normalized text exactly as before.
        classified = browser.classify_capture(step, ["遊々亭"])
        self.assertIn("classification", classified)


class ExceptionTextTest(unittest.TestCase):
    def test_navigation_error_is_escaped_capped_and_classed(self):
        message = "é" * 300
        step = goto_and_capture_raw(FakePage("", error=RuntimeError(message)), "https://yuyu-tei.jp/x")
        self.assertEqual(step["error_class"], "RuntimeError")
        self.assertLessEqual(len(step["error"]), LOG_TEXT_MAX)
        self.assertTrue(step["error"].isascii())
        self.assertTrue(step["error"].startswith("RuntimeError: \\xe9"))

    def test_log_text_keeps_none_and_caps(self):
        self.assertIsNone(log_text(None))
        self.assertEqual(log_text("a" * 500), "a" * LOG_TEXT_MAX)
        self.assertEqual(log_text("ü", 10), "\\xfc")

    def test_log_event_never_raises_on_a_lone_surrogate(self):
        out = io.StringIO()
        with redirect_stdout(out):
            log_event("product_result", error="bad \ud800 text", title="遊々亭")
        line = out.getvalue().strip()
        self.assertEqual(len(line.splitlines()), 1)
        self.assertEqual(json.loads(line)["error"], "bad \ud800 text")

    def test_log_event_keeps_readable_text_when_it_encodes(self):
        out = io.StringIO()
        with redirect_stdout(out):
            log_event("homepage_result", title="遊々亭")
        self.assertIn("遊々亭", out.getvalue())


class NoRawExceptionTextTest(unittest.TestCase):
    """Security (4 Dec 2026): no f-string that formats the exception is left in
    yuyutei_collector outside log_text."""

    def test_every_exception_f_string_is_inside_log_text(self):
        offenders = []
        for path in sorted(PACKAGE.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            inside = set()
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "log_text"):
                    for sub in ast.walk(node):
                        inside.add(id(sub))
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr) and id(node) not in inside:
                    for value in node.values:
                        if (isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name)
                                and value.value.id == "exc"):
                            offenders.append(f"{path.name}:{node.lineno}")
        self.assertEqual(offenders, [])


class ListingPage:
    """One listing page for enumerate_slug: anchors as _scrape_listing reads them."""

    def __init__(self, anchors, html="<html>listing</html>"):
        self.anchors, self.html, self.url = anchors, html, ""

    def goto(self, url, **kwargs):
        self.url = url
        return type("R", (), {"status": 200, "ok": True})()

    def wait_for_timeout(self, ms):
        return None

    def content(self):
        return self.html

    def eval_on_selector_all(self, selector, script):
        if "page=" in selector:
            return []
        return self.anchors


def anchor(product_id, card_text):
    return {
        "href": f"https://yuyu-tei.jp/sell/opc/card/op01/{product_id}",
        "text": "OP01-001 L ロロノア・ゾロ",
        "card_text": card_text,
        "img_alt": "",
        "img_src": "",
        "price_texts": ["1,000 円"],
    }


class UnencodableListingRowTest(unittest.TestCase):
    """Security (4 Dec 2026): a parsed listing row whose text cannot be encoded is
    dropped with a counted reason, and the slug then never reads as complete, so
    a product the run did not read is not counted as absent from the source."""

    def test_the_row_is_dropped_counted_and_the_slug_is_incomplete(self):
        from yuyutei_collector.discovery import enumerate_slug

        page = ListingPage([anchor(10001, "OP01-001 ok 1,000 円"), anchor(10002, "OP01-001 bad \ud800 1,000 円")])
        out = io.StringIO()
        with redirect_stdout(out):
            result = enumerate_slug(page, "op01", max_pages=1)
        self.assertEqual([p.product_id for p in result.products], ["10001"])
        self.assertEqual(result.unencodable_listing_rows, 1)
        self.assertFalse(result.enumeration_complete)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        dropped = [line for line in lines if line.get("event") == "listing_rows_dropped"]
        self.assertEqual(len(dropped), 1)
        self.assertEqual(dropped[0]["reason"], "unencodable_listing_text")
        self.assertEqual(dropped[0]["count"], 1)
        self.assertNotIn("bad", out.getvalue())

    def test_clean_rows_leave_the_slug_complete(self):
        from yuyutei_collector.discovery import enumerate_slug

        page = ListingPage([anchor(10001, "OP01-001 ok 1,000 円")])
        with redirect_stdout(io.StringIO()):
            result = enumerate_slug(page, "op01", max_pages=1)
        self.assertEqual(result.unencodable_listing_rows, 0)
        self.assertTrue(result.enumeration_complete)

    def test_listing_html_is_normalized_before_the_evidence_sink(self):
        from yuyutei_collector.discovery_probe import _scrape_listing

        seen = {}
        page = ListingPage([], html="<html>\udc00</html>")
        with redirect_stdout(io.StringIO()):
            _scrape_listing(page, "https://yuyu-tei.jp/sell/opc/s/op01", 30,
                            evidence_sink=lambda url, body: seen.update(body))
        self.assertEqual(seen["html"], "<html>\ufffd</html>")


if __name__ == "__main__":
    unittest.main()
