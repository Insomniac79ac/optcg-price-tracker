"""Captured page text that cannot be stored (lone UTF-16 surrogates) is normalized at capture,
and a turn stops after repeated identical internal errors (docs/agent/INVARIANTS.md, data and
source integrity). No browser, no socket: the fake page from test_condition_prices_wait."""

import hashlib
import io
import json
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

from snkrdunk_collector import browser
from snkrdunk_collector.browser import (
    LOCAL_ERROR_STOP_AFTER,
    NORMALIZED_OFFSETS_MAX,
    REPEATED_LOCAL_ERROR,
    TurnBrowser,
    log_event,
    log_text,
    normalize_capture_text,
)
from snkrdunk_collector.collect import failure_class_name
from test_condition_prices_wait import AWAITING, FakePage, page_html

HIGH, LOW = "\ud83d", "\ude00"


def encodes(text):
    text.encode("utf-8")  # raises if anything unstorable is left
    return True


def test_text_that_encodes_is_returned_unchanged():
    for text in ("", "<html>ok</html>", "ワンピース \U0001f600", "\ufffd already"):
        assert normalize_capture_text(text) == (text, None)
    assert normalize_capture_text(None) == (None, None)


@pytest.mark.parametrize("lone", [HIGH, LOW])
def test_a_lone_surrogate_becomes_the_replacement_character(lone):
    original = f"<p>a{lone}b</p>"
    text, evidence = normalize_capture_text(original)
    assert text == "<p>a\ufffdb</p>" and encodes(text)
    assert evidence == {
        "lone_surrogates": 1,
        "offsets": [f"4:{ord(lone):04x}"],
        "original_sha256": hashlib.sha256(original.encode("utf-8", "surrogatepass")).hexdigest(),
    }


def test_a_joined_pair_is_untouched_and_an_unjoined_pair_is_two_lone_surrogates():
    joined = "x\U0001f600y"
    assert normalize_capture_text(joined) == (joined, None)
    text, evidence = normalize_capture_text("x" + HIGH + LOW + "y")
    assert text == "x\ufffd\ufffdy" and encodes(text) and evidence["lone_surrogates"] == 2
    assert evidence["offsets"] == ["1:d83d", "2:de00"]


def test_more_than_the_offset_cap_keeps_the_count_and_the_hash():
    original = HIGH * (NORMALIZED_OFFSETS_MAX + 1)
    text, evidence = normalize_capture_text(original)
    assert encodes(text) and text == "\ufffd" * (NORMALIZED_OFFSETS_MAX + 1)
    assert evidence["lone_surrogates"] == NORMALIZED_OFFSETS_MAX + 1
    assert len(evidence["offsets"]) == NORMALIZED_OFFSETS_MAX
    assert evidence["original_sha256"] == hashlib.sha256(original.encode("utf-8", "surrogatepass")).hexdigest()


def test_nothing_else_is_cleaned_trimmed_or_replaced():
    original = "  <p>\x00 tab\t ワン" + HIGH + " \r\n</p>  "
    text, _ = normalize_capture_text(original)
    assert text == original.replace(HIGH, "\ufffd") and len(text) == len(original)


def test_a_homepage_with_a_lone_surrogate_is_a_normal_page_with_evidence():
    html = f"<html><title>Home</title><body>emoji {HIGH} split</body></html>"
    page = FakePage(renders=[(0, html)], title="Home" + LOW)
    kept = []
    step = browser.goto_and_capture(page, "https://snkrdunk.com/", before_parse=kept.append)
    assert "error" not in step and step["classification"] == "normal_page"
    assert encodes(step["html"]) and encodes(step["page_title"]) and encodes(kept[0]["html"])
    assert step["html_bytes"] == len(step["html"].encode("utf-8"))
    assert set(step["text_normalized"]) == {"html", "title"}
    assert step["text_normalized"]["html"]["lone_surrogates"] == 1


def test_a_product_page_re_read_carries_only_the_stored_text_evidence():
    from test_condition_prices_wait import BODY_PRICES, PRODUCT, RENDERED, FakeResponse

    rendered = page_html(RENDERED)
    page = FakePage(responses=[(FakeResponse(body=BODY_PRICES), 0)],
                    renders=[(0, page_html(AWAITING).replace("<div>", "<div>" + HIGH)), (1, rendered)])
    kept = []
    step = browser.goto_and_capture(page, PRODUCT, condition_prices=True, before_parse=kept.append)
    assert step["classification"] == "normal_page" and step["html"] == rendered
    assert "text_normalized" not in step  # the stored (re-read) html needed no normalization


def test_the_capture_classification_is_unchanged_by_normalization():
    body = "<html><title>Just a moment...</title><body>cf-chl " + HIGH + "</body></html>"
    plain = browser.goto_and_capture(FakePage(renders=[(0, body.replace(HIGH, ""))], status=403,
                                              title="Just a moment..."), "https://snkrdunk.com/")
    split = browser.goto_and_capture(FakePage(renders=[(0, body)], status=403, title="Just a moment..."),
                                     "https://snkrdunk.com/")
    assert split["classification"] == plain["classification"] != "normal_page"


def test_an_internal_error_reports_its_class_and_a_capped_ascii_message():
    class Boom(FakePage):
        def title(self):
            raise TypeError("bad " + HIGH + "x" * 500)

    step = browser.goto_and_capture(Boom(renders=[(0, "<html></html>")]), "https://snkrdunk.com/")
    assert step["error_class"] == "TypeError"
    assert len(step["error"]) <= browser.LOG_TEXT_MAX and step["error"].isascii()


def test_log_event_never_raises_on_unstorable_text():
    out = io.StringIO()
    with redirect_stdout(out):
        log_event("homepage_result", error=HIGH, reason="r" + LOW, classification=HIGH + LOW,
                  mapping_id=1, extra={"nested": HIGH})
    line = out.getvalue().strip()
    assert encodes(line) and json.loads(line)["event"] == "homepage_result"


def test_log_text_caps_and_escapes():
    assert log_text(None) is None
    assert log_text("ワ" * 300) == ("\\u30ef" * 300)[: browser.LOG_TEXT_MAX]
    assert log_text("a" + HIGH) == "a\\ud83d"


def test_failure_class_names_are_identifiers_only():
    assert failure_class_name("UnicodeEncodeError") == "UnicodeEncodeError"
    for bad in (None, "", "Bad Name", "x" * 65, "Error: message", "名前"):
        assert failure_class_name(bad) == "other"


def test_three_identical_local_errors_stop_the_turn():
    turn = TurnBrowser()
    for _ in range(LOCAL_ERROR_STOP_AFTER - 1):
        turn.note_attempt("UnicodeEncodeError")
        assert turn.stop_reason() is None
    turn.note_attempt("UnicodeEncodeError")
    assert turn.stop_reason() == REPEATED_LOCAL_ERROR == "repeated_local_error"


def test_a_clean_attempt_between_resets_the_count():
    turn = TurnBrowser()
    turn.note_attempt("UnicodeEncodeError")
    turn.note_attempt("UnicodeEncodeError")
    turn.note_attempt(None)
    turn.note_attempt("UnicodeEncodeError")
    assert turn.stop_reason() is None


def test_different_local_classes_do_not_stop_the_turn():
    turn = TurnBrowser()
    for name in ("UnicodeEncodeError", "TypeError", "KeyError"):
        turn.note_attempt(name)
    assert turn.stop_reason() is None


@pytest.mark.parametrize("source_side", ["TimeoutError", "Error", "DeadlineExceeded", "JSONDecodeError", "ValueError"])
def test_source_side_errors_never_count(source_side):
    turn = TurnBrowser()
    for _ in range(LOCAL_ERROR_STOP_AFTER + 2):
        turn.note_attempt(source_side)
    assert turn.stop_reason() is None


def test_the_count_survives_a_discarded_browser():
    turn = TurnBrowser()
    for _ in range(LOCAL_ERROR_STOP_AFTER):
        turn.note_attempt("UnicodeEncodeError")
        turn.discard("attempt_not_clean")
    assert turn.stop_reason() == REPEATED_LOCAL_ERROR
