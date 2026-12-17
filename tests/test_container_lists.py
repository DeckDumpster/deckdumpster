"""A deck group's decks are the list `static/container-list.js` draws: tiles or table, one sort
control, a value on every entry and the New button.

The real page and scripts in Chromium with their API answered by `page.route`,
as `test_cube_page.py` does.

To run: uv run pytest tests/test_container_lists.py -v
"""

import json
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
LONG = "Supercalifragilisticexpialidocious-Unbreakable-Container-Name " * 2
PATH = "/deck-groups/1"

# Name order (A, B, C), value order (B, C, A), value-as-text order, card order
# (C, A, B) and last-changed order (B, A, C) all differ.
ROWS = [
    {"id": 1, "name": "A", "total_value": 100.0, "card_count": 20, "updated_at": "2026-02-01T00:00:00Z"},
    {"id": 2, "name": "B", "total_value": 9.0, "card_count": 30, "updated_at": "2026-01-01T00:00:00Z"},
    {"id": 3, "name": "C", "total_value": 25.0, "card_count": 10, "updated_at": "2026-03-01T00:00:00Z"},
]
DECKS = [{**r, "state": "idea", "format": "modern", "deck_group": "G"} for r in ROWS]
GROUP = {"id": 1, "name": "G", "description": None, "format": "Jumpstart",
         "card_count": 60, "total_value": 134.0, "decks": DECKS}

#: (method, path, body) of every write the page sent.
WRITES = []


def _serve(group):
    def serve(route):
        req = route.request
        path = urlparse(req.url).path
        if req.method != "GET":
            WRITES.append((req.method, path, json.loads(req.post_data)))
            route.fulfill(status=201, json={"id": 9})
        elif path == PATH:
            route.fulfill(content_type="text/html", body=(STATIC / "deck_group.html").read_bytes())
        elif path == "/api/deck-groups/1":
            route.fulfill(json=group)
        else:
            file = STATIC / path.removeprefix("/static/")
            if path.startswith("/static/") and file.is_file():
                route.fulfill(content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"),
                              body=file.read_bytes())
            else:
                route.fulfill(status=404, body="")
    return serve


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def open_list(browser):
    contexts, errors = [], []

    def open_at(width=1200, group=GROUP):
        ctx = browser.new_context(viewport={"width": width, "height": 844})
        contexts.append(ctx)
        p = ctx.new_page()
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.route("**/*", _serve(group))
        WRITES.clear()
        p.goto(f"https://list.test{PATH}")
        p.wait_for_selector(".deck-card h3 a", state="attached")
        return p

    yield open_at
    for ctx in contexts:
        ctx.close()
    assert not errors, errors


def names(p):
    """Deck names in the order shown, in whichever view is on."""
    return p.locator(".deck-card h3 a, .deck-table tbody td:first-child a").all_inner_texts()


def sort_by(p, key, descending=False):
    p.locator("#sort-col").select_option(key)
    if descending:
        p.locator("#sort-dir").click()


@pytest.mark.parametrize("view", ["grid", "table"])
def test_the_list_sorts_by_the_common_fields_both_ways(open_list, view):
    p = open_list()
    p.locator(f"#view-{view}-btn").click()
    assert names(p) == ["A", "B", "C"]
    for key, ascending in (("value", "BCA"), ("cards", "CAB"), ("changed", "BAC"), ("name", "ABC")):
        sort_by(p, key)
        assert names(p) == list(ascending), key
        sort_by(p, key, descending=True)
        assert names(p) == list(ascending)[::-1], key


def test_the_list_also_sorts_by_the_decks_own_fields(open_list):
    options = open_list().locator("#sort-col option").evaluate_all("os => os.map(o => o.value)")
    assert {"name", "cards", "value", "changed", "format", "state"} <= set(options)


def test_the_table_shows_the_tiles_decks_and_their_values(open_list):
    p = open_list()
    tiles = p.locator(".deck-card .stats").all_inner_texts()
    assert len(tiles) == 3 and all(v in t for v, t in zip(("$100.00", "$9.00", "$25.00"), tiles))
    p.locator("#view-table-btn").click()
    assert p.locator(".deck-card").count() == 0
    assert names(p) == ["A", "B", "C"]
    rows = p.locator(".deck-table tbody tr").all_inner_texts()
    assert all(v in r for v, r in zip(("$100.00", "$9.00", "$25.00"), rows))


def test_the_view_and_sort_survive_a_reload(open_list):
    p = open_list()
    p.locator("#view-table-btn").click()
    sort_by(p, "value", descending=True)
    p.reload()
    p.wait_for_selector(".deck-table")

    assert names(p) == ["A", "C", "B"]
    assert p.locator("#sort-col").input_value() == "value"


def test_a_table_heading_sorts_and_the_sort_control_follows(open_list):
    p = open_list()
    p.locator("#view-table-btn").click()
    p.locator('.deck-table th[data-col="value"]').click()
    assert names(p) == ["B", "C", "A"]
    assert p.locator("#sort-col").input_value() == "value"


@pytest.mark.parametrize("view", ["grid", "table"])
def test_the_list_fits_a_phone_with_long_names(open_list, view):
    decks = [{**r, "name": LONG, "total_value": 1234567.89} for r in DECKS]
    p = open_list(width=390, group={**GROUP, "decks": decks})
    p.locator(f"#view-{view}-btn").click()

    assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_new_deck_from_a_group_joins_that_group(open_list):
    p = open_list()
    p.locator("#list-controls button", has_text="New Deck").click()
    p.locator("#f-name").fill("Fresh")
    p.locator("#f-format").select_option("jumpstart")
    p.locator("#deck-save").click()
    p.wait_for_url("**/decks/9")

    assert WRITES == [("POST", "/api/decks", {
        "name": "Fresh", "format": "jumpstart", "description": None, "deck_group": "G"})]


def test_clicking_anywhere_on_a_tile_opens_its_deck(open_list):
    p = open_list()
    p.locator(".deck-card").first.click(position={"x": 200, "y": 12})
    p.wait_for_url("**/decks/1")
