"""The order-import preview picks which orders to add (sp-vk0isw).

Tier 1 -- no container, no network. The real `static/ingest_order.html` runs in
Chromium with the parse/resolve/commit endpoints and the deck/binder lists answered by
`page.route`, as `test_tcg_batched_entry.py` drives its page.

To run: uv run pytest tests/test_ingest_order_selection.py -v
"""

import json
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
PAGE_URL = "http://mtgc.test/ingestor-order"


def _order(number, state, differences=()):
    return {
        "order_number": number, "seller_name": "Seller", "order_date": "2026-12-04",
        "total": 3.5, "import_state": state, "differences": list(differences),
        "items": [{
            "card_name": "Lightning Bolt", "parsed_name": "Lightning Bolt", "set_hint": "",
            "set_code": "lea", "collector_number": "161", "printing_id": "p1",
            "image_uri": None, "condition": "NM", "foil": False, "quantity": 1,
            "price": 3.5, "error": None, "resolved": True,
        }],
    }


QTY_DIFF = {"kind": "quantity", "printing_id": "p1", "finish": "nonfoil", "condition": "NM",
            "card_name": "Lightning Bolt", "set_code": "lea", "collector_number": "161",
            "stored": 1, "pasted": 2}


class Server:
    def __init__(self, resolved, commit):
        self.resolved = resolved
        self.commit = commit
        self.commits = []

    def answer(self, route):
        path = urlparse(route.request.url).path
        if path == "/api/order/parse":
            body = [{"order_number": o["order_number"], "items": o["items"]} for o in self.resolved]
        elif path == "/api/order/resolve":
            body = self.resolved
        elif path == "/api/order/commit":
            self.commits.append(json.loads(route.request.post_data))
            body = self.commit
        elif path in ("/api/decks", "/api/binders"):
            body = []
        elif path == "/ingestor-order":
            route.fulfill(status=200, content_type="text/html",
                          body=(STATIC / "ingest_order.html").read_bytes())
            return
        else:
            route.fulfill(status=404, body="")
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def parsed(browser):
    contexts = []

    def go(resolved, commit=None):
        server = Server(resolved, commit or {})
        ctx = browser.new_context()
        contexts.append(ctx)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", server.answer)
        page.goto(PAGE_URL)
        page.fill("#order-text", "pasted")
        page.click("#parse-btn")
        page.wait_for_selector("#commit-btn")
        assert not errors, errors
        return page, server

    yield go
    for ctx in contexts:
        ctx.close()


def _mixed():
    return [_order(f"OLD-{i}", "unchanged") for i in range(25)] + [_order("NEW-1", "new")]


def test_new_order_is_checked_and_unchanged_ones_sit_collapsed_unchecked(parsed):
    page, _ = parsed(_mixed())

    assert page.locator(".order-group input.pick").count() == 26
    assert page.locator(".order-group input.pick:checked").count() == 1
    assert page.locator(".order-group:has-text('NEW-1') input.pick").is_checked()
    section = page.locator("details#unchanged-section")
    assert section.locator("summary").inner_text() == "25 already imported, unchanged"
    assert section.get_attribute("open") is None
    assert section.locator("input.pick").count() == 25
    assert section.locator("input.pick:checked").count() == 0
    assert page.inner_text("#commit-btn") == "Add 1 order"


def test_commit_posts_only_the_checked_orders_and_says_what_was_left_out(parsed):
    page, server = parsed(_mixed(), {
        "cards_added": 2, "orders_created": 1, "orders_updated": 0,
        "orders_skipped": 0, "errors": []})
    page.click("#commit-btn")
    page.wait_for_selector(".status-msg.success")

    assert [o["order_number"] for o in server.commits[0]["orders"]] == ["NEW-1"]
    assert "Added 2 cards across 1 order; 25 orders already imported were left out" in \
        page.inner_text(".status-msg.success")


def test_changed_order_lists_its_difference_and_can_be_checked_in(parsed):
    page, server = parsed(
        [_order("NEW-1", "new"), _order("CHG-1", "changed", [QTY_DIFF])],
        {"cards_added": 3, "orders_created": 1, "orders_updated": 1,
         "orders_skipped": 0, "errors": []})
    group = page.locator(".order-group:has-text('CHG-1')")

    assert not group.locator("input.pick").is_checked()
    assert "1 → 2" in group.locator(".order-diffs").inner_text()
    assert "Lightning Bolt" in group.locator(".order-diffs").inner_text()
    group.locator("input.pick").check()
    assert page.inner_text("#commit-btn") == "Add 2 orders"
    page.click("#commit-btn")
    page.wait_for_selector(".status-msg.success")
    assert [o["order_number"] for o in server.commits[0]["orders"]] == ["NEW-1", "CHG-1"]


def test_unchecking_the_only_checked_order_disables_the_button(parsed):
    page, _ = parsed(_mixed())
    page.locator(".order-group:has-text('NEW-1') input.pick").uncheck()

    assert page.locator("#commit-btn").is_disabled()
    assert page.inner_text("#commit-btn") == "Add 0 orders"


def _diff(kind, **kw):
    return {**QTY_DIFF, "kind": kind, **kw}


def test_every_kind_of_difference_has_its_line_and_names_are_not_markup(parsed):
    diffs = [
        _diff("missing_in_stored", card_name="Fire & <b>Ice</b>", stored=0, pasted=1),
        _diff("missing_in_paste", stored=1, pasted=0),
        _diff("price", stored=[1.0], pasted=[2.5]),
        {"kind": "total", "field": "shipping", "stored": 0.0, "pasted": 1.5},
    ]
    page, _ = parsed([_order("CHG-1", "changed", diffs)])
    lines = page.locator(".order-diffs div").all_inner_texts()

    assert "Fire & <b>Ice</b> (LEA #161): added" in lines
    assert "Lightning Bolt (LEA #161): removed" in lines
    assert "Lightning Bolt (LEA #161): price $1.00 → $2.50" in lines
    assert "Shipping: $0.00 → $1.50" in lines
    assert page.locator(".order-diffs b").count() == 0


def test_leaving_out_one_order_of_each_kind_is_said_in_the_singular(parsed):
    page, server = parsed(
        [_order("NEW-1", "new"), _order("NEW-2", "new"), _order("OLD-1", "unchanged")],
        {"cards_added": 1, "orders_created": 1, "orders_updated": 0,
         "orders_skipped": 0, "errors": []})
    page.locator(".order-group:has-text('NEW-2') input.pick").uncheck()
    assert page.inner_text("#commit-btn") == "Add 1 order"
    page.click("#commit-btn")
    page.wait_for_selector(".status-msg.success")

    assert page.inner_text(".status-msg.success") == (
        "Added 1 card across 1 order; 1 order already imported was left out; "
        "1 new order was left out.")
