"""The collection page opens a card in the shared card modal, not a modal of its own.

Tier 1 -- the served page is read through the real handler, and the page's
script runs in Chromium with its API answered by `page.route`, as
`test_cube_page.py` does.

To run: uv run pytest tests/test_collection_page_modal.py -v
"""

import contextlib
import http.client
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

CARD = {
    "printing_id": "p-bolt", "oracle_id": "bolt", "name": "Lightning Bolt", "qty": 1,
    "set_code": "m10", "set_name": "Magic 2010", "collector_number": "146", "rarity": "common",
    "type_line": "Instant", "mana_cost": "{R}", "cmc": 1, "layout": "normal",
    "finish": "nonfoil", "condition": "Near Mint", "image_uri": "https://img.test/bolt.jpg",
    "frame_effects": "[]", "colors": '["R"]', "finishes": '["nonfoil"]',
}
COPY = {"id": 5, "printing_id": "p-bolt", "status": "owned", "finish": "nonfoil",
        "condition": "Near Mint", "source": "manual"}


def test_the_served_collection_page_uses_the_shared_modal_and_has_none_of_its_own(tmp_path):
    handler = partial(BoundCrackPackHandler, None, str(STATIC), str(tmp_path / "nodb.sqlite"))
    httpd = cps.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection(*httpd.server_address, timeout=60)
        conn.request("GET", "/collection")
        body = conn.getresponse().read().decode()
        conn.close()
    finally:
        stopper = threading.Thread(target=httpd.shutdown, daemon=True)
        stopper.start()
        stopper.join(timeout=5)
        with contextlib.suppress(Exception):
            httpd.server_close()
        thread.join(timeout=5)

    assert "shared-card-modal" in body and ".js" in body
    assert 'src="/static/shared-card-modal' in body
    assert 'id="card-modal-overlay"' not in body


def _fulfill(route):
    path = urlparse(route.request.url).path
    if path == "/api/collection":
        out = {"rows": [CARD], "total": 1, "total_qty": 1, "total_value": 0, "limit": 250, "offset": 0}
    elif path == "/api/collection/copies":
        out = [COPY]
    elif path == "/api/settings":
        out = {}
    elif path.startswith("/api/") and path != "/api/price-history":
        out = []
    else:
        out = None
    if out is not None:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(out))
        return
    if path == "/collection":
        file = STATIC / "collection.html"
    elif path.startswith("/static/"):
        file = STATIC / path.removeprefix("/static/")
    else:
        file = None
    if file is not None and file.is_file():
        route.fulfill(status=200, content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"),
                      body=file.read_bytes())
        return
    route.fulfill(status=404, body="")


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.route("**/*", _fulfill)
    p.goto("https://collection.test/collection")
    p.wait_for_selector(".collection-table tbody tr .card-name")
    yield p
    assert not errors, errors
    ctx.close()


def test_opening_a_collection_card_shows_the_shared_modal_with_its_collection_controls(page):
    page.locator(".collection-table tbody tr .card-name").first.click()

    page.wait_for_selector(".card-modal-overlay.active")
    overlay = page.locator(".card-modal-overlay")
    assert overlay.count() == 1
    assert overlay.locator('[data-filter-type="set"]').count() == 1
    assert overlay.locator("#modal-want-btn").count() == 1
    assert overlay.locator("#modal-add-btn").count() == 1
    page.wait_for_selector(".card-modal-overlay.active #copies-container .copy-section")


def test_the_close_button_escape_and_the_backdrop_each_close_the_modal(page):
    for close in (
        lambda: page.locator(".card-modal-close").click(),
        lambda: page.keyboard.press("Escape"),
        lambda: page.locator(".card-modal-overlay").click(position={"x": 5, "y": 5}),
    ):
        page.locator(".collection-table tbody tr .card-name").first.click()
        page.wait_for_selector(".card-modal-overlay.active")
        close()
        page.wait_for_selector(".card-modal-overlay.active", state="detached")


def test_clicking_the_set_in_the_modal_closes_it_and_filters_the_search(page):
    page.locator(".collection-table tbody tr .card-name").first.click()
    page.wait_for_selector(".card-modal-overlay.active")

    page.locator('.card-modal-overlay [data-filter-type="set"]').click()

    page.wait_for_selector(".card-modal-overlay.active", state="detached")
    assert page.locator("#search-input").input_value() == "s:m10"
