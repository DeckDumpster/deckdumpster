"""Orders and Order detail show shipping status and expected delivery (sp-0146mt).

Tier 1 -- no container, no network. The real `orders.html` / `order_detail.html` and the
scripts they name run in Chromium with `/api/orders*` answered by `page.route`, as
`test_cube_page.py` does. The clock is fixed, west of UTC, so "overdue" does not depend
on when or where the test runs.

A browser, because what is promised is what the person sees rendered and what their
typing sends; the repository's page tests have no lower level that runs a page's script.

To run: uv run pytest tests/test_order_delivery_pages.py -v
"""

import datetime
import json
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
ORIGIN = "http://mtgc.test"
NOW = datetime.datetime(2026, 6, 15, 19, 0, tzinfo=datetime.timezone.utc)


def _order(oid, seller, status, delivery, ordered=1):
    return {"id": oid, "order_number": f"N-{oid}", "source": "tcgplayer", "seller_name": seller,
            "order_date": "2026-06-01", "subtotal": 1.0, "shipping": 0.0, "tax": 0.0,
            "total": 1234.5, "shipping_status": status, "estimated_delivery": delivery,
            "notes": None, "created_at": f"2026-06-01T00:00:0{oid}Z",
            "card_count": 1, "ordered_count": ordered}


# In the order GET /api/orders returns them (newest first).
ORDERS = [
    _order(7, "Undated", None, None),
    _order(6, "Vague", "Label made", "sometime soon"),
    _order(5, "Yearless", None, "June 20"),
    _order(4, "Later", "Shipped", "July 04, 2026"),
    _order(3, "DueToday", "Shipped", "2026-06-15"),
    _order(2, "Late", "1Z<b>999", "June 14, 2026"),
    _order(1, "Arrived", "Delivered", "May 02, 2026", ordered=0),
]


class Server:
    def __init__(self):
        self.order = _order(2, "Late", "In transit", "June 14, 2026")
        self.status = "ordered"
        self.puts = []
        self.put_status = 200
        self.hold_puts = False
        self.held = []

    def answer(self, route):
        req = route.request
        path = urlparse(req.url).path
        code = 200
        if path == "/api/orders":
            body = ORDERS
        elif path == "/api/orders/2" and req.method == "PUT":
            self.puts.append(json.loads(req.post_data))
            if self.hold_puts:
                self.held.append(route)
                return
            code = self.put_status
            body = {"ok": True} if code == 200 else {"error": "database is locked"}
        elif path == "/api/orders/2":
            body = self.order
        elif path == "/api/orders/2/cards":
            body = [{"id": 11, "name": "Lightning Bolt", "set_code": "m10", "collector_number": "1",
                     "condition": "Near Mint", "finish": "nonfoil", "purchase_price": 1.0,
                     "image_uri": None, "status": self.status}]
        elif path == "/api/orders/2/receive":
            self.status = "owned"
            body = {"received": 1}
        else:
            name = {"/orders": "orders.html", "/orders/2": "order_detail.html"}.get(path)
            file = STATIC / (name or path.removeprefix("/static/"))
            if not file.is_file():
                route.fulfill(status=404, body="")
                return
            kind = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
            route.fulfill(status=200, body=file.read_bytes(),
                          content_type=kind.get(file.suffix, "application/octet-stream"))
            return
        route.fulfill(status=code, content_type="application/json", body=json.dumps(body))


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def page(browser, server):
    ctx = browser.new_context(timezone_id="America/Los_Angeles")
    p = ctx.new_page()
    p.clock.set_fixed_time(NOW)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.route("**/*", server.answer)
    yield p
    ctx.close()
    assert errors == []


def _row(page, seller):
    name = page.locator(".seller", has_text=re.compile(f"^{seller}$"))
    return page.locator(".order-card", has=name)


def _sellers(page):
    return page.locator(".order-card .seller").all_inner_texts()


def test_orders_row_shows_shipping_status_and_expected_delivery_as_stored(page):
    page.goto(f"{ORIGIN}/orders")
    expect(_row(page, "Late")).to_contain_text("Shipping: 1Z<b>999")
    expect(_row(page, "Late")).to_contain_text("Expected: June 14, 2026")
    expect(_row(page, "DueToday")).to_contain_text("Expected: 2026-06-15")
    expect(_row(page, "Undated")).not_to_contain_text("Expected")
    expect(_row(page, "Late")).to_contain_text("$1,234.50")


def test_orders_marks_overdue_only_a_pending_order_past_its_delivery_day(page):
    page.goto(f"{ORIGIN}/orders")
    expect(page.locator(".order-card")).to_have_count(len(ORDERS))
    overdue = page.locator(".order-card", has=page.locator(".overdue-badge"))
    expect(overdue.locator(".seller")).to_have_text(["Late"])


def test_orders_sorts_by_expected_delivery_with_undated_orders_last(page):
    page.goto(f"{ORIGIN}/orders")
    expect(page.locator(".order-card")).to_have_count(len(ORDERS))
    page.select_option("#sort-order", "delivery")
    assert _sellers(page) == ["Arrived", "Late", "DueToday", "Later", "Undated", "Vague", "Yearless"]
    page.select_option("#sort-order", "newest")
    assert _sellers(page) == [o["seller_name"] for o in ORDERS]


def test_order_detail_shows_both_fields_and_the_overdue_mark(page):
    page.goto(f"{ORIGIN}/orders/2")
    expect(page.locator("#meta-shipping-status")).to_have_value("In transit")
    expect(page.locator("#meta-delivery")).to_have_value("June 14, 2026")
    expect(page.locator(".overdue-badge")).to_be_visible()


def test_order_detail_edit_puts_only_the_changed_field_and_updates_overdue(page, server):
    page.goto(f"{ORIGIN}/orders/2")
    page.fill("#meta-delivery", 'June 30, 2026')
    page.press("#meta-delivery", "Tab")
    expect(page.locator("#delivery-save-status")).to_contain_text("Saved")
    expect(page.locator(".overdue-badge")).to_have_count(0)
    with page.expect_response(lambda r: r.request.method == "PUT"):
        page.fill("#meta-shipping-status", "")
        page.press("#meta-shipping-status", "Tab")
    assert server.puts == [{"estimated_delivery": "June 30, 2026"}, {"shipping_status": None}]


def test_order_detail_sends_a_second_save_only_after_the_first_answers(page, server):
    # Each PUT rewrites every column of the order, so two in flight can undo one another.
    server.hold_puts = True
    page.goto(f"{ORIGIN}/orders/2")
    page.fill("#meta-delivery", "June 30, 2026")
    with page.expect_request(lambda r: r.method == "PUT"):
        page.click("#save-meta-btn")
    page.evaluate("1")  # a round trip, so the route handler has been dispatched
    assert server.puts == [{"estimated_delivery": "June 30, 2026"}]
    server.hold_puts = False
    with page.expect_response(lambda r: r.request.method == "PUT" and "seller_name" in r.request.post_data):
        server.held.pop().fulfill(status=200, content_type="application/json", body='{"ok": true}')
    assert len(server.puts) == 2


def test_order_detail_shows_a_refused_edit_and_keeps_the_stored_overdue_mark(page, server):
    server.put_status = 500
    page.goto(f"{ORIGIN}/orders/2")
    page.fill("#meta-delivery", "June 30, 2026")
    page.press("#meta-delivery", "Tab")
    expect(page.locator("#delivery-save-status")).to_contain_text("database is locked")
    expect(page.locator(".overdue-badge")).to_be_visible()


def test_order_detail_drops_the_overdue_mark_once_the_order_is_received(page):
    page.goto(f"{ORIGIN}/orders/2")
    expect(page.locator(".overdue-badge")).to_be_visible()
    page.click("#receive-all-btn")
    expect(page.locator(".received")).to_be_visible()
    expect(page.locator(".overdue-badge")).to_have_count(0)
