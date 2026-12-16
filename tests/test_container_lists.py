"""Decks, Cubes, Binders, Boxes and a deck group's decks are one list of containers.

The real pages and scripts in Chromium with their API answered by `page.route`,
as `test_cube_page.py` does; the markup sweep goes through the page handler.

To run: uv run pytest tests/test_container_lists.py -v
"""

import contextlib
import http.client
import json
import re
import threading
from functools import partial
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.schema import init_db
from tests.legacy_handler import BoundCrackPackHandler

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
LONG = "Supercalifragilisticexpialidocious-Unbreakable-Container-Name " * 2

# Name order (A, B, C), value order (B, C, A), value-as-text order, card order
# (C, A, B) and last-changed order (B, A, C) all differ.
ROWS = [
    {"id": 1, "name": "A", "total_value": 100.0, "card_count": 20, "updated_at": "2026-02-01T00:00:00Z"},
    {"id": 2, "name": "B", "total_value": 9.0, "card_count": 30, "updated_at": "2026-01-01T00:00:00Z"},
    {"id": 3, "name": "C", "total_value": 25.0, "card_count": 10, "updated_at": "2026-03-01T00:00:00Z"},
]
BINDERS = [{**r, "binder_type": "9-pocket", "color": "blue", "storage_location": "shelf",
            "description": None} for r in ROWS]
DECKS = [{**r, "state": "idea", "format": "modern"} for r in ROWS]
BOXES = [{**r, "description": "bulk"} for r in ROWS]
CUBES = [{**r, "description": "d", "storage_location": None, "packs": [],
          "lines": [{"counts": {"held": r["id"], "to_buy": 3 - r["id"]}}]} for r in ROWS]
GROUP = {"id": 1, "name": "G", "description": None, "format": "Jumpstart",
         "card_count": 60, "total_value": 134.0, "decks": [{**d, "deck_group": "G"} for d in DECKS]}

#: (method, path, body) of every write a page sent.
WRITES = []

#: page -> (file served at it, tile selector)
PAGES = {
    "/binders": "binders.html",
    "/boxes": "boxes.html",
    "/cubes": "cubes.html",
    "/decks": "decks.html",
    "/deck-groups/1": "deck_group.html",
}


def _listed_cube(cube):
    """A cube as GET /api/cubes lists it."""
    total = {k: sum(ln["counts"][k] for ln in cube["lines"]) for k in ("held", "to_buy")}
    keys = ("id", "name", "description", "storage_location", "card_count", "total_value",
            "updated_at", "packs")
    return {**{k: cube[k] for k in keys}, **total, "on_order": 0}


def _serve(data):
    def serve(route):
        req = route.request
        path = urlparse(req.url).path

        def answer(body, status=200):
            route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

        if req.method != "GET":
            WRITES.append((req.method, path, json.loads(req.post_data)))
            answer({"id": 9}, 201)
        elif path in PAGES:
            html = (STATIC / PAGES[path]).read_text().replace("/*INIT_DATA*/", json.dumps(data["decks"]))
            route.fulfill(status=200, content_type="text/html", body=html)
        elif path == "/api/binders":
            answer(data["binders"])
        elif path == "/api/boxes":
            answer(data["boxes"])
        elif path == "/api/cubes":
            answer([_listed_cube(c) for c in data["cubes"]])
        elif path.startswith("/api/cubes/"):
            answer(next(c for c in data["cubes"] if c["id"] == int(path.rsplit("/", 1)[1])))
        elif path == "/api/deck-groups":
            answer(data["groups"])
        elif path == "/api/deck-groups/1":
            answer(data["group"])
        else:
            file = STATIC / path.removeprefix("/static/")
            if path.startswith("/static/") and file.is_file():
                route.fulfill(status=200,
                              content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"),
                              body=file.read_bytes())
            else:
                route.fulfill(status=404, body="")
    return serve


DATA = {"binders": BINDERS, "boxes": BOXES, "cubes": CUBES, "decks": DECKS, "groups": [], "group": GROUP}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def open_list(browser):
    contexts, errors = [], []

    def open_at(path, width=1200, data=DATA):
        ctx = browser.new_context(viewport={"width": width, "height": 844})
        contexts.append(ctx)
        p = ctx.new_page()
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.route("**/*", _serve(data))
        WRITES.clear()
        p.goto(f"https://list.test{path}")
        p.wait_for_selector(".deck-card h3 a", state="attached")
        return p

    yield open_at
    for ctx in contexts:
        ctx.close()
    assert not errors, errors


def names(p):
    """Container names in the order shown, in whichever view is on."""
    return p.locator(".deck-card h3 a, .deck-table tbody td:first-child a").all_inner_texts()


def sort_by(p, key, descending=False):
    p.locator("#sort-col").select_option(key)
    if descending:
        p.locator("#sort-dir").click()


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("view", ["grid", "table"])
def test_every_list_sorts_by_the_four_common_fields_both_ways(open_list, path, view):
    p = open_list(path)
    p.locator(f"#view-{view}-btn").click()
    assert names(p) == ["A", "B", "C"]
    for key, ascending in (("value", "BCA"), ("cards", "CAB"), ("changed", "BAC"), ("name", "ABC")):
        sort_by(p, key)
        assert names(p) == list(ascending), key
        sort_by(p, key, descending=True)
        assert names(p) == list(ascending)[::-1], key


@pytest.mark.parametrize("path,fields", [
    ("/binders", ["type", "color"]),
    ("/cubes", ["held", "tobuy", "packs"]),
    ("/decks", ["format", "state"]),
    ("/deck-groups/1", ["format", "state"]),
])
def test_each_list_also_sorts_by_its_own_fields(open_list, path, fields):
    options = open_list(path).locator("#sort-col option").evaluate_all("os => os.map(o => o.value)")
    assert {"name", "cards", "value", "changed", *fields} <= set(options)


def test_the_cubes_own_counts_sort_as_numbers(open_list):
    p = open_list("/cubes")
    asked = []
    p.on("request", lambda r: asked.append(urlparse(r.url).path))
    p.reload()
    p.wait_for_selector(".deck-card h3 a", state="attached")
    assert "/api/cubes" in asked and not [u for u in asked if u.startswith("/api/cubes/")]
    sort_by(p, "held", descending=True)
    assert names(p) == ["C", "B", "A"]
    sort_by(p, "tobuy")
    assert names(p) == ["C", "B", "A"]


@pytest.mark.parametrize("path", PAGES)
def test_the_table_shows_the_tiles_containers_and_their_values(open_list, path):
    p = open_list(path)
    tiles = p.locator(".deck-card")
    assert [t for t in tiles.locator(".stats").all_inner_texts()] and all(
        v in t for v, t in zip(("$100.00", "$9.00", "$25.00"), tiles.locator(".stats").all_inner_texts()))
    p.locator("#view-table-btn").click()
    assert p.locator(".deck-card").count() == 0
    assert names(p) == ["A", "B", "C"]
    rows = p.locator(".deck-table tbody tr").all_inner_texts()
    assert all(v in r for v, r in zip(("$100.00", "$9.00", "$25.00"), rows))


@pytest.mark.parametrize("path", PAGES)
def test_the_view_and_sort_survive_a_reload(open_list, path):
    p = open_list(path)
    p.locator("#view-table-btn").click()
    sort_by(p, "value", descending=True)
    p.reload()
    p.wait_for_selector(".deck-table")

    assert names(p) == ["A", "C", "B"]
    assert p.locator("#sort-col").input_value() == "value"


def test_a_table_heading_sorts_and_the_sort_control_follows(open_list):
    p = open_list("/binders")
    p.locator("#view-table-btn").click()
    p.locator('.deck-table th[data-col="value"]').click()
    assert names(p) == ["B", "C", "A"]
    assert p.locator("#sort-col").input_value() == "value"


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("view", ["grid", "table"])
def test_every_list_fits_a_phone_with_long_names(open_list, path, view):
    def long(rows):
        return [{**r, "name": LONG, "total_value": 1234567.89} for r in rows]

    data = {**DATA, "binders": long(BINDERS), "boxes": long(BOXES), "cubes": long(CUBES), "decks": long(DECKS),
            "group": {**GROUP, "decks": long(GROUP["decks"])}}
    p = open_list(path, width=390, data=data)
    p.locator(f"#view-{view}-btn").click()

    assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("path,label,field", [
    ("/binders", "New Binder", "#f-name"),
    ("/boxes", "New Box", "#f-name"),
    ("/cubes", "New Cube", "#nc-name"),
    ("/decks", "New Deck", "#f-name"),
    ("/deck-groups/1", "New Deck", "#f-name"),
])
def test_every_list_has_a_new_button_opening_the_shared_modal(open_list, path, label, field):
    p = open_list(path)
    p.locator("#list-controls button", has_text=label).click()

    assert p.locator(f".modal-backdrop.active .modal {field}").is_visible()


def test_a_new_deck_from_a_group_joins_that_group(open_list):
    p = open_list("/deck-groups/1")
    p.locator("#list-controls button", has_text="New Deck").click()
    p.locator("#f-name").fill("Fresh")
    p.locator("#f-format").select_option("jumpstart")
    p.locator("#deck-save").click()
    p.wait_for_url("**/decks/9")

    assert WRITES == [("POST", "/api/decks", {
        "name": "Fresh", "format": "jumpstart", "description": None, "deck_group": "G"})]


def test_a_group_on_the_decks_page_lists_its_decks_in_the_chosen_view_and_order(open_list):
    group = {"id": 1, "name": "G", "deck_count": 3, "card_count": 60, "total_value": 134.0}
    data = {**DATA, "decks": GROUP["decks"] + [{**DECKS[0], "id": 4, "name": "Loose"}],
            "groups": [group]}
    p = open_list("/decks", data=data)
    p.locator("details.deck-group summary").click()
    members = p.locator("details.deck-group .deck-card h3 a, details.deck-group .deck-table td:first-child a")
    sort_by(p, "value")
    assert members.all_inner_texts() == ["B", "C", "A"]
    p.locator("#view-table-btn").click()

    assert members.all_inner_texts() == ["B", "C", "A"]
    assert all(members.nth(i).is_visible() for i in range(3)), "re-rendering closed the group"
    assert "$9.00" in p.locator("details.deck-group tbody tr").first.inner_text()


def test_the_decks_page_keeps_its_state_and_format_headings_and_sorting_orders_them(open_list):
    decks = [{**DECKS[0], "state": "idea", "format": "modern"},
             {**DECKS[1], "state": "idea", "format": "commander"},
             {**DECKS[2], "state": "constructed", "format": "commander"}]
    p = open_list("/decks", data={**DATA, "decks": decks})
    states = p.locator("#deck-grid .format-header")
    formats = p.locator("#deck-grid .format-section").filter(has_text="Idea").locator(".subformat-header")
    assert [t.split(" (")[0] for t in states.all_inner_texts()] == ["Idea", "Constructed"]
    assert formats.all_inner_texts() == ["Commander", "Modern"]

    sort_by(p, "state", descending=True)
    assert [t.split(" (")[0] for t in states.all_inner_texts()] == ["Constructed", "Idea"]
    sort_by(p, "format", descending=True)
    assert formats.all_inner_texts() == ["Modern", "Commander"]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    db = tmp_path_factory.mktemp("lists") / "c.sqlite"
    conn = cps.sqlite3.connect(db)
    init_db(conn)
    conn.close()
    handler = partial(BoundCrackPackHandler, None, STATIC, str(db))
    httpd = cps.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def _get(server, path):
    with contextlib.closing(http.client.HTTPConnection(*server.server_address, timeout=10)) as conn:
        conn.request("GET", path)
        resp = conn.getresponse()
        assert resp.status == 200, path
        return resp.read().decode()


@pytest.mark.parametrize("path", PAGES)
def test_every_list_page_loads_the_one_shared_list_and_formats_no_prices_itself(server, path):
    html = _get(server, path)
    scripts = re.findall(r'<script src="(/static/[^"]+)"', html)
    assert any(re.fullmatch(r"/static/container-list(\.[0-9a-f]+)?\.js", s) for s in scripts), scripts

    served = html + "".join(_get(server, s) for s in scripts if "/shared." not in s)
    assert "function formatPrice" not in served
    assert "formatPrice =" not in served


@pytest.mark.parametrize("path, landing", [
    ("/binders", "/binders/1"), ("/boxes", "/boxes/1"), ("/cubes", "/cubes/1"), ("/decks", "/decks/1"),
    ("/deck-groups/1", "/decks/1"),
])
def test_clicking_anywhere_on_a_tile_opens_its_container(open_list, path, landing):
    p = open_list(path)
    p.locator(".deck-card").first.click(position={"x": 200, "y": 12})
    p.wait_for_url(f"**{landing}")
