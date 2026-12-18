"""The product page carries its chips as a Flight prop (seen live 2026-12-10).

Between 01:34Z and 07:30Z on 2026-12-10 SNKRDUNK dropped the __RQ size-chips push. The same chips
now arrive as the `chipsData` prop of the variant picker inside the Next.js Flight stream
(self.__next_f.push). The shapes below copy the live page /apparels/93511 read 2026-12-10
(A ¥4,500, B ¥3,480, PSA10 ¥12,999). No browser, no socket."""

import json

import pytest

from snkrdunk_collector import browser
from snkrdunk_collector.extractor import extract_raw_conditions
from bs4 import BeautifulSoup

from test_embedded_size_chips import CODES, OnePage, PID, URL, chip_html, fake_clock  # noqa: F401

YAMATO = {"A": 4500, "B": 3480, "C": None, "D": None, "PSA10": 12999}


def flight_chips(prices):
    out = []
    for n, (label, price) in enumerate(prices.items()):
        chip = {"conditionId": 18 + n, "conditionCode": CODES[label], "filterConditionId": "x"}
        if price is not None:
            chip["usedMinPrice"] = price
        chip.update({"text": label, "hasListing": price is not None})
        out.append(chip)
    return out


def flight_row(prices, pid=PID, chips=None):
    props = {"apparelId": int(pid), "apparelData": "$52:0:props:apparelData",
             "chipsData": {"chips": chips if chips is not None else flight_chips(prices)}}
    return "62:" + json.dumps(["$", "$L7e", None, props], ensure_ascii=False, separators=(",", ":")) + "\n"


def push(text):
    return f"<script>self.__next_f.push({json.dumps([1, text], ensure_ascii=False)})</script>"


def flight_page(rendered, embedded=None, *, pid=PID, chips=None, split=False, extra_rows=""):
    buttons = "".join(chip_html(label, price) for label, price in rendered.items())
    row = flight_row(rendered if embedded is None else embedded, pid, chips)
    rows = '7d:"VariantSelectSectionContainer"\n' + row + extra_rows
    if split:
        cut = len(rows) // 2
        scripts = push(rows[:cut]) + push(rows[cut:])
    else:
        scripts = push(rows)
    return (f'<html><head><title>ヤマト</title></head><body><div class="YOqw-G_container">{buttons}</div>'
            f"<script>(self.__next_f=self.__next_f||[]).push([0])</script>{scripts}</body></html>")


def capture(html):
    pg = OnePage(html)
    step = browser.goto_and_capture(pg, URL, condition_prices=True, before_parse=lambda _: None)
    return step, pg


def test_flight_chips_are_read_without_waiting_for_a_request():
    step, pg = capture(flight_page(YAMATO))
    assert step["classification"] == "normal_page"
    prices = step["condition_prices"]
    assert prices["status"] == "loaded" and prices["source"] == "embedded"
    assert prices["embedded_form"] == browser.FLIGHT_FORM
    assert prices["listed"] == ["A", "B", "PSA10"]
    assert pg.waits == 1
    raw = extract_raw_conditions(BeautifulSoup(step["html"], "html.parser"))
    assert (raw["raw_floor_jpy"], raw["raw_floor_condition"]) == (4500, "A")


def test_a_row_split_across_two_pushes_is_joined():
    step, _ = capture(flight_page(YAMATO, split=True))
    assert step["condition_prices"]["status"] == "loaded"


def test_only_this_products_flight_chips_count():
    step, pg = capture(flight_page(YAMATO, pid="11111"))
    assert step["condition_prices"]["status"] == "not_seen"
    assert pg.waits > 1


@pytest.mark.parametrize("rendered,embedded", [
    ({**YAMATO, "A": 4400}, YAMATO),
    (YAMATO, {**YAMATO, "B": None}),
])
def test_flight_chips_and_rendered_chips_must_agree(rendered, embedded):
    step, _ = capture(flight_page(rendered, embedded))
    assert step["classification"] == browser.PRICES_NOT_LOADED
    assert step["condition_prices"]["status"] == "embedded_dom_mismatch"


@pytest.mark.parametrize("chips", [
    [],
    [{"text": "A", "hasListing": True}],
    [{"text": "A", "hasListing": False, "usedMinPrice": 100}],
    [{"text": "A", "hasListing": False}, {"text": "A", "hasListing": False}],
])
def test_unusable_flight_chips_are_refused_not_guessed(chips):
    step, _ = capture(flight_page(YAMATO, chips=chips))
    assert step["classification"] == browser.PRICES_NOT_LOADED
    assert step["condition_prices"]["status"] == "embedded_unusable"


def test_two_flight_chip_props_for_one_product_are_refused():
    step, _ = capture(flight_page(YAMATO, extra_rows=flight_row(YAMATO).replace("62:", "63:", 1)))
    assert step["condition_prices"]["status"] == "embedded_ambiguous"


def test_the_react_query_push_still_wins_when_present():
    from test_embedded_size_chips import rq_script

    html = flight_page(YAMATO).replace("</body>", rq_script(YAMATO) + "</body>")
    prices = browser.embedded_size_chips(html, PID)
    assert prices["status"] == browser.EMBEDDED_STATUS
    assert "embedded_form" not in prices
