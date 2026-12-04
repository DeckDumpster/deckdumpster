"""The cube page offers Take, Release and Buy missing.

Tier 1 -- the real `cube.html` / `cube.js` in Chromium with `/api/cubes/7`
answered by `page.route`, as `test_set_browse_tile_number.py` does.

To run: uv run pytest tests/test_cube_page.py -v
"""

import json
from pathlib import Path
from urllib.parse import quote, urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}

COUNTS = {"held": 0, "on_order": 0, "free": 1, "elsewhere": 0, "short": 1, "to_buy": 0}
CUBE = {
    "id": 7, "name": "Test Cube", "description": "d", "source_rule": None, "line_count": 2,
    "packs": [{"id": 3, "name": "Pack A", "card_count": 15}],
    "lines": [
        {"oracle_id": "snap", "name": "Snapcaster Mage", "qty": 1, "printing_id": "p-snap-b",
         "held": [], "on_order": [], "elsewhere": [],
         "free": [{"copy_id": 11, "printing_id": "p-snap-a", "finish": "nonfoil"},
                  {"copy_id": 12, "printing_id": "p-snap-b", "finish": "nonfoil"}],
         "counts": COUNTS},
        {"oracle_id": "bolt", "name": "Lightning Bolt", "qty": 2, "printing_id": "p-bolt",
         "held": [], "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "free": 0, "short": 2, "to_buy": 2}},
    ],
    "not_on_list": [{"copy_id": 21, "printing_id": "p-bw", "finish": "nonfoil",
                     "oracle_id": "bw", "name": "Brain Weevil"}],
    "buy_list": [{"oracle_id": "bolt", "name": "Lightning Bolt", "qty": 2,
                  "printing_id": "p-bolt", "set_code": "m10"}],
}

AFTER = {**CUBE, "lines": [{**CUBE["lines"][0], "free": [], "held": [
    {"copy_id": 12, "printing_id": "p-snap-b", "finish": "nonfoil", "pack_id": None}],
    "counts": {**COUNTS, "held": 1, "free": 1, "short": 0}}, CUBE["lines"][1]],
         "not_on_list": []}

POSTS = []
#: What GET answers; a POST swaps in `AFTER` the way the server's state would move.
STATE = {}


def _fulfill(route):
    path = urlparse(route.request.url).path
    if path.startswith("/api/cubes/7"):
        if route.request.method == "POST":
            POSTS.append((path, json.loads(route.request.post_data)))
            STATE["cube"] = AFTER
        route.fulfill(status=200, content_type="application/json", body=json.dumps(STATE["cube"]))
        return
    if path == "/api/cubes":
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([{"id": 7, "name": "Test Cube", "line_count": 2}]))
        return
    file = (STATIC / "cube.html" if path.startswith("/cubes/")
            else STATIC / "cubes.html" if path == "/cubes" else None)
    if file is None and path.startswith("/static/"):
        file = STATIC / path.removeprefix("/static/")
    if file is not None and file.is_file():
        route.fulfill(status=200,
                      content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"),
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
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.route("**/*", _fulfill)
    POSTS.clear()
    STATE["cube"] = CUBE
    p.goto("https://cube.test/cubes/7")
    p.wait_for_selector(".line")
    yield p
    assert not errors, errors
    ctx.close()


def test_a_short_line_with_a_free_copy_offers_take_of_the_preferred_printing(page):
    take = page.locator('.line[data-oracle-id="snap"] button.take')
    assert page.locator('.line[data-oracle-id="bolt"] button.take').count() == 0
    assert "short 1" in page.locator('.line[data-oracle-id="snap"] .offer').inner_text()

    take.click()
    page.wait_for_selector('.line[data-oracle-id="snap"] button.take', state="detached")

    assert POSTS == [("/api/cubes/7/hold", {"copy_ids": [12]})]


def test_a_not_on_list_copy_offers_release(page):
    assert "1 extra, not on the list" in page.locator(".extra .offer").inner_text()

    page.locator(".extra button.release").click()
    page.wait_for_selector(".extra", state="detached")

    assert POSTS == [("/api/cubes/7/release", {"copy_ids": [21]})]


def test_buy_missing_for_tcgplayer_lists_the_preferred_printings(page):
    with page.context.expect_page() as popup:
        page.locator("#buy-tcg").click()
    url = popup.value.url
    assert url.startswith("https://www.tcgplayer.com/massentry?productline=Magic&c=")
    assert url.endswith(quote("2 Lightning Bolt [M10]"))


def test_the_page_fits_a_narrow_viewport(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_buy_missing_for_card_kingdom_copies_one_line_per_copy_wanted(page):
    page.evaluate("""() => {
        window.__copied = null; window.open = () => null;
        navigator.clipboard.writeText = async t => { window.__copied = t; };
    }""")
    page.locator("#buy-ck").click()
    page.wait_for_function("window.__copied !== null")

    assert page.evaluate("window.__copied") == "1 Lightning Bolt\n1 Lightning Bolt"


def test_the_cubes_page_links_each_cube_with_its_counts(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    STATE["cube"] = CUBE
    p.goto("https://cube.test/cubes")
    p.wait_for_selector(".row a.name")

    assert p.locator(".row a.name").get_attribute("href") == "/cubes/7"
    assert p.locator(".row .counts").inner_text().split() == [
        "2", "lines", "0", "held", "2", "to", "buy"]
    ctx.close()
