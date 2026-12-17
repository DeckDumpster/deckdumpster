"""The batch page: its photos, refusals, Edit, Undo, the empty batch and the phone's header.

Tier 1 -- the real `batch_detail.html` in Chromium with `/api/*` answered by `page.route`.

To run: uv run pytest tests/test_batch_page.py -v
"""

import json
import threading
from functools import partial
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from tests.legacy_handler import BoundCrackPackHandler

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}

BATCH = {
    "id": 84, "name": None, "batch_type": "corner", "created_at": "2026-07-02T15:14:00Z",
    "product_type": None, "set_code": None, "notes": None, "deck_id": None, "deck_zone": None,
    "order_id": None, "opened_sealed": None,
}
COPY = {
    "printing_id": "p1", "finish": "nonfoil", "condition": "Near Mint", "status": "owned",
    "set_code": "fin", "collector_number": "171", "rarity": "common", "name": "Airship Crash",
    "type_line": "Instant", "mana_cost": "{2}{G}", "cmc": 3, "colors": '["G"]',
    "image_uri": "https://img.test/crash.jpg", "holder_name": None, "tcg_price": "0.16",
    "ck_price": "0.35", "ck_url": None,
}


@pytest.fixture(scope="module")
def base():
    handler = partial(BoundCrackPackHandler, None, STATIC, ":memory:")
    server = cps.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


class Api:
    """What the server holds, and every write the page sent."""

    def __init__(self):
        self.batch, self.copies, self.photos = dict(BATCH), [{**COPY, "id": 1}, {**COPY, "id": 2}], []
        self.writes, self.refusal = [], None

    def answer(self, route):
        request, path = route.request, urlparse(route.request.url).path
        status, body = 200, {}
        if request.method != "GET":
            self.writes.append((request.method, path, request.post_data_json))
            if self.refusal:
                status, body = 409, {"error": self.refusal}
            elif path.endswith("/update"):
                self.batch.update(request.post_data_json)
        elif path == "/api/batches/84/cards":
            body = {"batch": self.batch, "cards": self.copies, "photos": self.photos}
        elif path == "/api/decks":
            body = [{"id": 5, "name": "Bolt Tribal", "format": "modern"}]
        else:
            body = []
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


@pytest.fixture
def open_page(browser, base):
    pages = []

    def open_(api, width=1280):
        page = browser.new_page(viewport={"width": width, "height": 844})
        page.route("**/api/**", api.answer)
        page.route("https://img.test/**", lambda r: r.fulfill(status=404))
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.goto(f"{base}/batches/84")
        page.wait_for_selector(".phead h1")
        pages.append(page)
        return page

    yield open_
    for page in pages:
        assert not page.errors
        page.close()


def test_lines_count_their_copies_and_a_batch_with_no_photos_has_no_strip(open_page):
    page = open_page(Api())
    assert page.inner_text("h1") == "Corners #84"
    assert page.locator(".ctable .trow").count() == 1
    assert page.inner_text(".trow .c-qty") == "2"
    assert "$0.32" in page.inner_text(".phead .stats")
    assert page.inner_text(".trow .c-price").split() == ["$0.16", "CK", "$0.35"]
    assert page.locator("#photos").is_hidden()


def test_each_photo_opens_from_the_source_image_route(open_page):
    api = Api()
    api.photos = ["scan 1.jpg"]
    page = open_page(api)
    assert page.get_attribute("#photos a", "href") == "/api/source-image/scan%201.jpg"


def test_the_search_box_filters(open_page):
    page = open_page(Api())
    page.fill("#q", "t:creature")
    assert "No cards match" in page.inner_text("#cards")
    page.fill("#q", "t:instant")
    assert page.inner_text("#tcount") == "2 of 2"


def _edit(page):
    page.click(".phead button:has-text('Edit')")
    page.fill(".sheet [name=notes]", "from the LGS")
    page.fill(".sheet [name=set_code]", "FIN")
    page.click(".sheet button:has-text('Save')")


def test_edit_saves_the_fields(open_page):
    api = Api()
    page = open_page(api)
    _edit(page)
    page.wait_for_selector("#notes:has-text('from the LGS')")
    assert api.writes == [("POST", "/api/batches/84/update",
                           {"notes": "from the LGS", "set_code": "fin", "product_type": None})]


def _assign(page):
    page.click(".phead button:has-text('Put in a deck')")
    page.select_option(".sheet [name=deck]", "5")
    page.click(".sheet button:has-text('Put them in')")


def _undo(page):
    page.click(".phead [aria-label=More]")
    page.click("[role=menuitem]:has-text('Undo this import')")
    page.click(".sheet button:has-text('Undo import')")


@pytest.mark.parametrize("act", [_edit, _assign, _undo])
def test_a_refusal_shows_the_servers_reason_and_changes_nothing(open_page, act):
    api = Api()
    api.refusal = "Cannot reverse: 1 card(s) have moved — Airship Crash"
    page = open_page(api)
    before = page.inner_text("#head")
    act(page)
    page.wait_for_selector(f".sheet [role=alert]:has-text('{api.refusal}')")
    assert page.url.endswith("/batches/84")
    assert page.inner_text("#head") == before


def test_undo_opens_the_batches_list(open_page):
    api = Api()
    page = open_page(api)
    _undo(page)
    page.wait_for_url("**/batches")
    assert api.writes == [("DELETE", "/api/batches/84", None)]


def test_a_batch_with_no_cards_offers_to_delete_it(open_page):
    api = Api()
    api.copies = []
    page = open_page(api)
    assert "This batch holds no cards" in page.inner_text("#cards")
    page.click("#cards button:has-text('Delete the batch')")
    page.click(".sheet button:has-text('Delete the batch')")
    page.wait_for_url("**/batches")


def test_a_phone_keeps_every_header_action_in_the_menu_and_does_not_scroll_sideways(open_page):
    page = open_page(Api(), width=390)
    assert page.locator(".phead .actions button:visible").count() == 1
    page.click(".phead [aria-label=More]")
    assert page.locator("[role=menuitem]").all_inner_texts() == [
        "Put in a deck…", "Edit", "Copy the card list", "Undo this import…"]
    page.click("[role=menuitem]:has-text('Put in a deck')")
    for selector in ("html", ".sheet"):
        assert page.eval_on_selector(selector, "e => e.scrollWidth <= e.clientWidth"), selector
