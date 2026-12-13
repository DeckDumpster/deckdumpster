"""The cube page offers Take, Release and Buy missing.

Tier 1 -- the real `cube.html` / `cube.js` in Chromium with `/api/cubes/7`
answered by `page.route`, as `test_set_browse_tile_number.py` does.

To run: uv run pytest tests/test_cube_page.py -v
"""

import json
import sqlite3
import threading
from functools import partial
from pathlib import Path
from urllib.parse import quote, urlparse

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.schema import init_db
from tests.legacy_handler import BoundCrackPackHandler

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}

COUNTS = {"held": 0, "held_on_order": 0, "on_order": 0, "free": 1, "elsewhere": 0, "short": 1, "to_buy": 0}


def _show(oracle_id, name, type_line, cmc, mana_cost, colors, rarity, price):
    return {"oracle_id": oracle_id, "name": name, "type_line": type_line, "cmc": cmc,
            "mana_cost": mana_cost, "colors": colors, "rarity": rarity, "price": price,
            "image_uri": f"https://img.test/{oracle_id}.jpg", "set_code": "m10",
            "collector_number": "1", "layout": "normal"}


CUBE = {
    "id": 7, "name": "Test Cube", "description": "d", "source_rule": None, "line_count": 5,
    "total_value": 1234.5,
    "packs": [{"id": 3, "name": "Pack A", "card_count": 15, "color_identity": ["U", "R"]}],
    "lines": [
        {**_show("snap", "Snapcaster Mage", "Creature — Human Wizard", 2, "{1}{U}", ["U"], "rare", 5.0),
         "qty": 1, "printing_id": "p-snap-b",
         "held": [], "on_order": [], "elsewhere": [],
         "free": [{"copy_id": 11, "printing_id": "p-snap-a", "finish": "nonfoil"},
                  {"copy_id": 12, "printing_id": "p-snap-b", "finish": "nonfoil"}],
         "counts": COUNTS},
        {**_show("bolt", "Lightning Bolt", "Instant", 1, "{R}", ["R"], "common", 1.0),
         "qty": 2, "printing_id": "p-bolt",
         "held": [], "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "free": 0, "short": 2, "to_buy": 2}},
        {**_show("birds", "Birds of Paradise", "Creature — Bird", 1, "{G}", ["G"], "rare", 20.0),
         "qty": 1, "printing_id": "p-birds",
         "held": [{"copy_id": 31, "printing_id": "p-birds", "finish": "nonfoil", "pack_id": None}],
         "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "held": 1, "free": 0, "short": 0}},
        {**_show("tower", "Command Tower", "Land", 0, "", [], "common", 3.0),
         "qty": 1, "printing_id": "p-tower",
         "held": [{"copy_id": 32, "printing_id": "p-tower", "finish": "nonfoil", "pack_id": None}],
         "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "held": 1, "free": 0, "short": 0}},
        {**_show("swamp", "Swamp", "Basic Land — Swamp", 0, "", [], "common", 0.1),
         "qty": 142, "printing_id": "p-swamp",
         "held": [], "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "held": 142, "free": 0, "short": 0}},
    ],
    "changes": [
        {"id": 1, "oracle_id": "snap", "name": "Snapcaster Mage", "changed_at": "2026-12-01T10:00:00Z",
         "qty_before": None, "qty_after": 1, "printing_before": None, "printing_after": None},
        {"id": 2, "oracle_id": "bolt", "name": "Lightning Bolt", "changed_at": "2026-12-02T10:00:00Z",
         "qty_before": 1, "qty_after": 2, "printing_before": None, "printing_after": "p-bolt"},
        {"id": 3, "oracle_id": "elf", "name": "Llanowar Elves", "changed_at": "2026-12-03T10:00:00Z",
         "qty_before": 1, "qty_after": None, "printing_before": None, "printing_after": None},
    ],
    "not_on_list": [{**_show("bw", "Brain Weevil", "Creature — Insect", 3, "{3}", [], "common", 0.5),
                     "copy_id": 21, "printing_id": "p-bw", "finish": "nonfoil"}],
    "buy_list": [{"oracle_id": "bolt", "name": "Lightning Bolt", "qty": 2,
                  "printing_id": "p-bolt", "set_code": "m10"}],
}

AFTER = {**CUBE, "lines": [{**CUBE["lines"][0], "free": [], "held": [
    {"copy_id": 12, "printing_id": "p-snap-b", "finish": "nonfoil", "pack_id": None}],
    "counts": {**COUNTS, "held": 1, "free": 1, "short": 0}}, *CUBE["lines"][1:]],
         "not_on_list": []}

def _deck_card(cid, name, type_line, qty, pid):
    return {"id": cid, "oracle_id": name.lower(), "name": name, "type_line": type_line,
            "mana_cost": "", "printing_id": pid, "set_code": "m10", "collector_number": str(cid),
            "image_uri": f"https://img.test/{pid}.jpg", "rarity": "common",
            "deck_zone": "mainboard", "quantity": qty, "collection_ids": [cid]}


_BEAR = _deck_card(1, "Grizzly Bears", "Creature — Bear", 1, "p-bear")
_SWAMP = _deck_card(2, "Swamp", "Basic Land — Swamp", 20, "p-swamp")


def _pack_deck(cube_id):
    deck = {"id": 3, "name": "Pack A", "format": None, "state": STATE.get("deck_state", "constructed"),
            "cube_id": cube_id, "cube_name": "Test Cube" if cube_id else None, "total_value": 2345.6}
    return {"deck": deck, "commander": None,
            "groups": {"Creatures": [_BEAR], "Lands": [_SWAMP]}}, [_BEAR, _SWAMP]



DECKS = [{"id": 3, "name": "Pack A", "cube_id": 7, "cube_name": "Test Cube"},
         {"id": 4, "name": "Free Deck", "cube_id": None, "cube_name": None},
         {"id": 5, "name": "Other Pack", "cube_id": 8, "cube_name": "Other Cube"},
         {"id": 6, "name": "Spare Deck", "cube_id": None, "cube_name": None}]
POSTS = []
PUTS = []
#: oracle_id -> printings, as /api/printings/by-oracle answers.
PRINTINGS = {"bolt": [{"printing_id": "p-bolt", "set_code": "m10", "collector_number": "1",
                       "set_name": "Magic 2010", "owned_count": 0, "finishes": '["nonfoil", "foil"]'}],
             "grizzly bears": [{"printing_id": "p-bear", "set_code": "m10", "collector_number": "1", "set_name": "Magic 2010", "owned_count": 1}],
             "snap": [{"printing_id": "p-snap-a", "set_code": "isd", "collector_number": "78", "set_name": "Innistrad"},
                      {"printing_id": "p-snap-b", "set_code": "m10", "collector_number": "1", "set_name": "Magic 2010"}]}
CARDS = [{"oracle_id": "bolt", "name": "Lightning Bolt", "mana_cost": "{R}", "type_line": "Instant",
          "set_code": "m10", "collector_number": "146", "image_uri": "https://img.test/bolt.jpg", "owned": 2},
         {"oracle_id": "light", "name": "Lightning Helix", "mana_cost": "{R}{W}", "type_line": "Instant",
          "set_code": "rav", "collector_number": "213", "image_uri": "https://img.test/light.jpg", "owned": 0}]
#: A path -> (status, body) the server refuses a write with.
REFUSE = {}
#: What PUT and DELETE on the cube answer: (status, body), set per test.
WRITE_REPLY = {}
#: What GET answers; a POST swaps in `AFTER` the way the server's state would move.
STATE = {}


#: Every (method, path, query, body) sent about the new cube 9, and what its build answers.
NEW = {"calls": [], "build_status": 200}


def _fulfill_new_cube(route, path):
    req = route.request
    body = json.loads(req.post_data) if req.post_data else None
    if req.method != "GET":
        NEW["calls"].append((req.method, path, urlparse(req.url).query, body))
    if path == "/api/cubes":
        out, status = {**CUBE, "id": 9, "name": body["name"]}, 201
    elif path.endswith("/build"):
        out, status = ({"error": "no such set"}, 400) if NEW["build_status"] == 400 else (CUBE, 200)
    else:
        out, status = {"deleted": 9}, 200
    route.fulfill(status=status, content_type="application/json", body=json.dumps(out))


def _fulfill(route):
    path = urlparse(route.request.url).path
    if (route.request.method in ("POST", "DELETE") and path == "/api/cubes") \
            or path.startswith("/api/cubes/9"):
        _fulfill_new_cube(route, path)
        return
    if path == "/api/collection" and route.request.method == "POST":
        POSTS.append((path, json.loads(route.request.post_data)))
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"id": 90, "ids": [90]}))
        return
    if path == "/api/cards/search":
        route.fulfill(status=200, content_type="application/json", body=json.dumps(CARDS))
        return
    if path.startswith("/api/printings/by-oracle/"):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(PRINTINGS[path.rsplit("/", 1)[1]]))
        return
    if path == "/api/decks":
        if route.request.method == "POST":
            POSTS.append((path, json.loads(route.request.post_data)))
            route.fulfill(status=201, content_type="application/json",
                          body=json.dumps({"id": 9, "name": "Pack B"}))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(DECKS))
        return
    if path.startswith("/api/decks/") and path.count("/") == 3 and route.request.method == "DELETE":
        POSTS.append((path, "DELETE"))
        route.fulfill(status=200, content_type="application/json", body="{}")
        return
    if path.startswith("/api/cubes/7"):
        if route.request.method in ("PUT", "DELETE") and path == "/api/cubes/7":
            query = urlparse(route.request.url).query
            POSTS.append((route.request.method, path + (f"?{query}" if query else ""),
                          json.loads(route.request.post_data) if route.request.post_data else None))
            status, body = WRITE_REPLY["reply"]
            route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
            return
        if route.request.method in ("POST", "PUT"):
            (POSTS if route.request.method == "POST" else PUTS).append(
                (path, json.loads(route.request.post_data)))
            if path in REFUSE:
                status, body = REFUSE[path]
                route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
                return
            STATE["cube"] = STATE.get("after", AFTER)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(STATE["cube"]))
        return
    if path in ("/api/deck-builder/3", "/api/decks/3/cards"):
        builder, cards = _pack_deck(STATE["deck_cube_id"])
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(builder if "builder" in path else cards))
        return
    if path == "/api/decks/3/cards/quantity":
        route.fulfill(status=200, content_type="application/json", body="{}")
        return
    if path == "/api/decks/3/expected":
        route.fulfill(status=200, content_type="application/json", body="[]")
        return
    if path == "/api/cubes":
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([{"id": 7, "name": STATE["cube"]["name"], "line_count": 2}]))
        return
    file = (STATIC / "cube.html" if path.startswith("/cubes/")
            else STATIC / "deck_builder.html" if path == "/decks/3"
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
    PUTS.clear()
    REFUSE.clear()
    STATE.pop("after", None)
    STATE["cube"] = CUBE
    WRITE_REPLY["reply"] = (200, CUBE)
    p.goto("https://cube.test/cubes/7")
    p.wait_for_selector(".line")
    yield p
    assert not errors, errors
    ctx.close()


def test_a_short_line_with_a_free_copy_offers_take_of_the_preferred_printing(page):
    take = page.locator('.line[data-oracle-id="snap"] button.take')
    assert page.locator('.line[data-oracle-id="bolt"] button.take').count() == 0
    assert "short 1" in page.locator('.line[data-oracle-id="snap"] .cube-badges').inner_text()

    take.click()
    page.wait_for_selector('.line[data-oracle-id="snap"] button.take', state="detached")

    assert POSTS == [("/api/cubes/7/hold", {"copy_ids": [12]})]


def test_a_line_with_copies_in_the_mail_says_so_and_is_not_filed_as_held(page):
    birds = {**CUBE["lines"][2], "held": [], "counts": {**COUNTS, "free": 0, "short": 0,
                                                        "held_on_order": 2}}
    _load(page, [*CUBE["lines"][:2], birds])

    assert "on order 2" in page.locator('.line[data-oracle-id="birds"] .cube-badges').inner_text()
    page.locator('.line[data-oracle-id="birds"] .price').click()
    page.wait_for_selector(".card-modal-overlay.active .cube-counts")
    assert "2 on order" in page.locator(".card-modal-overlay .cube-counts").first.inner_text()
    page.keyboard.press("Escape")
    page.locator("#filter-status").select_option("held")
    assert _names(page, ".line") == []


def test_a_not_on_list_copy_offers_release(page):
    assert "1 not on list" in page.locator(".extra .cube-badges").inner_text()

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


def _names(page, selector):
    return page.locator(selector).evaluate_all(
        "els => els.map(e => e.querySelector('.card-name').innerText)")


def test_the_list_view_groups_by_type_in_the_deck_builders_order_with_counts(page):
    headers = [h.replace("\n", " ") for h in page.locator(".type-group-header").all_inner_texts()]
    assert headers == ["CREATURES (2)", "INSTANTS (2)", "LANDS (1)"]
    assert _names(page, '.type-group[data-type="Creatures"] .card-row') == ["Birds of Paradise", "Snapcaster Mage"]
    assert page.locator('.type-group[data-type] .card-row[data-oracle-id="swamp"]').count() == 0


def test_basic_lands_are_one_collapsed_row_that_expands_on_request(page):
    toggle = page.locator(".basics-toggle")
    assert toggle.inner_text() == "Basic lands (142)"
    assert page.locator('.line[data-oracle-id="swamp"]').count() == 0

    toggle.click()

    assert page.locator('.line[data-oracle-id="swamp"]').count() == 1
    assert page.locator('.type-group[data-type] .card-row[data-oracle-id="swamp"]').count() == 0


def test_the_grid_view_shows_an_image_per_card_with_its_badges(page):
    page.locator("#view-grid-btn").click()

    assert page.locator("#grid-lines .grid-card img").count() == 4
    assert page.locator("#col-count").inner_text() == "3"
    bolt = page.locator('#grid-lines .grid-card[data-key="l:bolt"]')
    assert "2×" in bolt.inner_text() and "to buy 2" in bolt.inner_text()
    assert "1 not on list" in page.locator('#grid-extras .grid-card[data-key="e:21"]').inner_text()
    page.locator("#col-plus").click()
    assert page.locator("#col-count").inner_text() == "4"
    assert page.evaluate("localStorage.getItem('cubeGridCols')") == "4"
    page.locator(".basics-toggle").click()
    assert page.locator('#grid-basics .grid-card[data-key="l:swamp"]').count() == 1


def test_sorting_by_price_and_by_status_reorders_the_cards(page):
    page.locator("#view-grid-btn").click()
    page.locator("#sort").select_option("price")
    assert page.locator("#grid-lines .grid-card").evaluate_all(
        "els => els.map(e => e.dataset.key)") == ["l:birds", "l:snap", "l:bolt", "l:tower"]

    page.locator("#sort").select_option("status")
    assert page.locator("#grid-lines .grid-card").evaluate_all(
        "els => els.map(e => e.dataset.key)") == ["l:snap", "l:birds", "l:bolt", "l:tower"]


def test_the_status_filter_to_buy_leaves_only_lightning_bolt(page):
    page.locator("#filter-status").select_option("to-buy")

    assert _names(page, ".line") == ["Lightning Bolt"]
    assert page.locator(".extra").count() == 0


def test_the_status_filter_not_on_list_leaves_only_the_extra_copies(page):
    page.locator("#filter-status").select_option("not-on-list")

    assert page.locator(".line").count() == 0
    assert _names(page, ".extra") == ["Brain Weevil"]


def test_name_and_colour_filters_narrow_the_list(page):
    page.locator("#filter-text").fill("snap")
    assert _names(page, ".line") == ["Snapcaster Mage"]
    page.locator("#filter-text").fill("")
    page.locator("#filter-color").select_option("C")
    assert _names(page, ".line") == ["Command Tower"]


def test_the_chosen_view_and_sort_survive_a_reload(page):
    page.locator("#view-grid-btn").click()
    page.locator("#sort").select_option("price")

    page.reload()
    page.wait_for_selector(".grid-card")

    assert page.locator("#sort").input_value() == "price"
    assert page.locator("#view-grid-btn.active").count() == 1


def test_clicking_a_card_opens_the_card_modal(page):
    page.locator('.line[data-oracle-id="bolt"] .price').click()

    page.wait_for_selector(".card-modal-overlay.active")


def test_hovering_a_card_shows_its_image_in_the_preview_panel_and_leaving_resets_it(page):
    page.set_viewport_size({"width": 1200, "height": 800})
    page.locator('.line[data-oracle-id="bolt"]').hover()

    assert page.locator(".card-preview #preview-img").get_attribute("src") == "https://img.test/bolt.jpg"
    assert page.locator("#preview-name").inner_text() == "Lightning Bolt"
    page.mouse.move(5, 5)
    assert page.locator("#preview-img").count() == 0
    assert page.locator("#preview-name").inner_text() == "Test Cube"
    assert page.locator(".hover-preview").count() == 0


def test_the_grid_view_fits_a_narrow_viewport(page):
    page.locator("#view-grid-btn").click()
    page.locator(".basics-toggle").click()

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_short_and_held_status_filters_split_the_lines_on_short(page):
    page.locator("#filter-status").select_option("short")
    assert sorted(_names(page, ".line")) == ["Lightning Bolt", "Snapcaster Mage"]
    page.locator("#filter-status").select_option("held")
    assert sorted(_names(page, ".line")) == ["Birds of Paradise", "Command Tower"]


def test_the_type_filter_leaves_one_group(page):
    page.locator("#filter-type").select_option("Instants")

    assert [h.split()[0] for h in page.locator(".type-group-header").all_inner_texts()] == ["INSTANTS"]


def test_a_short_line_with_a_free_copy_offers_take_in_the_grid_view(page):
    page.locator("#view-grid-btn").click()

    page.locator('#grid-lines .grid-card[data-key="l:snap"] button.take').click()
    page.wait_for_selector("button.take", state="detached")

    assert POSTS == [("/api/cubes/7/hold", {"copy_ids": [12]})]


def test_the_list_view_fits_a_narrow_viewport_with_the_basics_open(page):
    page.locator(".basics-toggle").click()

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_grid_column_count_survives_a_reload(page):
    page.locator("#view-grid-btn").click()
    page.locator("#col-minus").click()

    page.reload()
    page.wait_for_selector(".grid-card")

    assert page.locator("#col-count").inner_text() == "2"


def test_the_type_categories_agree_with_the_servers(page):
    type_lines = ["", "Creature — Elf", "Artifact Creature — Golem", "Legendary Planeswalker — Jace",
                  "Instant", "Sorcery", "Enchantment — Aura", "Artifact", "Basic Land — Swamp",
                  "Land Creature — Dryad", "Battle — Siege", "Kindred Instant"]
    expected = [cps.CrackPackHandler._categorize_card_type(None, t) for t in type_lines]
    assert page.evaluate("ts => ts.map(cardTypeGroup)", type_lines) == expected
    assert page.evaluate("CARD_TYPE_ORDER") == [
        "Creatures", "Planeswalkers", "Instants", "Sorceries", "Enchantments", "Artifacts",
        "Lands", "Other"]


def _load(page, lines, not_on_list=None):
    STATE["cube"] = {**CUBE, "lines": lines, "not_on_list": not_on_list or []}
    page.reload()
    page.wait_for_selector(".line, .grid-card")


def _line(base, **changes):
    return {**next(l for l in CUBE["lines"] if l["oracle_id"] == base), **changes}


def _headers(page):
    return [h.replace("\n", " ") for h in page.locator(".type-group-header").all_inner_texts()]


def _keys(page):
    return page.locator("#grid-lines .grid-card").evaluate_all("els => els.map(e => e.dataset.key)")


def test_sorting_by_colour_runs_white_blue_black_red_green_then_colourless(page):
    page.locator("#sort").select_option("color")
    page.locator("#group").select_option("set")

    assert _names(page, ".line") == ["Snapcaster Mage", "Lightning Bolt", "Birds of Paradise", "Command Tower"]
    assert _names(page, ".extra") == ["Brain Weevil"]


def test_sorting_by_colour_puts_multicolour_between_the_five_and_colourless(page):
    _load(page, [_line("snap", colors=["U", "R"], name="Izzet"), _line("tower"),
                 _line("birds"), _line("bolt")])
    page.locator("#sort").select_option("color")
    page.locator("#group").select_option("set")

    assert _names(page, ".line") == ["Lightning Bolt", "Birds of Paradise", "Izzet", "Command Tower"]


LINES_WITH_SETS = lambda: [
    _line("snap", set_code="m10", collector_number="10a"),
    _line("bolt", set_code="m10", collector_number="9"),
    _line("birds", set_code="isd", collector_number="10"),
    _line("tower", set_code="m10", collector_number="10", name="Ten Tower"),
    _line("bolt", oracle_id="np", name="No Print", set_code=None, collector_number=None, printing_id=None),
]


def test_sorting_by_set_orders_set_codes_then_collector_numbers_with_no_printing_last(page):
    _load(page, LINES_WITH_SETS())
    page.locator("#sort").select_option("set")
    page.locator("#group").select_option("set")

    assert _names(page, ".line") == ["Birds of Paradise", "Lightning Bolt", "Ten Tower",
                                     "Snapcaster Mage", "No Print"]


def test_sorting_by_collector_number_reads_the_leading_digits_so_9_precedes_10_precedes_10a(page):
    _load(page, LINES_WITH_SETS())
    page.locator("#sort").select_option("cn")
    page.locator("#group").select_option("set")

    assert _names(page, '.type-group[data-type="M10"] .line') == [
        "Lightning Bolt", "Ten Tower", "Snapcaster Mage"]


def test_grouping_by_set_gives_a_header_per_set_code_with_counts_in_list_and_grid(page):
    _load(page, LINES_WITH_SETS())
    page.locator("#group").select_option("set")
    expected = ["ISD (1)", "M10 (4)", "NO PRINTING (2)"]  # M10: snap 1 + bolt 2 + tower 1; the no-print line copies bolt qty 2
    assert _headers(page) == expected

    page.locator("#view-grid-btn").click()
    assert _headers(page) == expected
    assert _keys(page)[0] == "l:birds"


def test_grouping_by_type_in_the_grid_view_gives_the_type_headers(page):
    page.locator("#view-grid-btn").click()

    assert _headers(page) == ["CREATURES (2)", "INSTANTS (2)", "LANDS (1)"]


def test_the_group_choice_survives_a_reload(page):
    page.locator("#group").select_option("set")

    page.reload()
    page.wait_for_selector(".line")

    assert page.locator("#group").input_value() == "set"
    assert _headers(page) == ["M10 (5)"]
    assert page.evaluate("localStorage.getItem('cubeGroup')") == "set"


def _big_cube(n=540):
    types = ["Creature — Elf", "Planeswalker — Jace", "Instant", "Sorcery", "Enchantment", "Artifact"]
    rarities = ["common", "uncommon", "rare", "mythic"]
    colours = [["W"], ["U"], ["B"], ["R"], ["G"], ["W", "U"], []]
    sets = ["m10", "isd", "znr", "mh2", "lci"]
    return [{**_line("bolt", oracle_id=f"o{i}", name=f"Card {i:03d}", type_line=types[i % 6],
                     rarity=rarities[i % 4], colors=colours[i % 7], set_code=sets[i % 5],
                     collector_number=str(i), printing_id=f"p{i}", qty=1, cmc=i % 8, price=float(i))}
            for i in range(n)]


@pytest.mark.parametrize("view", ["list", "grid"])
def test_a_540_line_cube_renders_every_card_and_resorts_by_colour_and_regroups_by_set(page, view):
    _load(page, _big_cube())
    if view == "grid":
        page.locator("#view-grid-btn").click()
    row = ".line" if view == "list" else "#grid-lines .grid-card"
    assert page.locator(row).count() == 540

    page.locator("#sort").select_option("color")
    page.locator("#group").select_option("set")

    assert page.locator(row).count() == 540
    assert _headers(page) == [f"{c.upper()} (108)" for c in ["isd", "lci", "m10", "mh2", "znr"]]
    assert page.locator(".type-group-header").first.inner_text().startswith("ISD")
    keys = page.evaluate("""() => [...document.querySelectorAll('.type-group')].filter(g => g.querySelector('.type-group-header'))
        .map(g => [...g.querySelectorAll('.card-row.line, .grid-card')].map(e => e.dataset.key))""")
    by_set = {s: [] for s in ["isd", "lci", "m10", "mh2", "znr"]}
    for c in sorted(_big_cube(), key=lambda c: (["W", "U", "B", "R", "G"].index(c["colors"][0]) if len(c["colors"]) == 1
                                                 else 5 if c["colors"] else 6, c["name"])):
        by_set[c["set_code"]].append("l:" + c["oracle_id"])
    assert keys == list(by_set.values())


def test_the_group_control_fits_a_narrow_viewport_grouped_by_set_in_the_grid(page):
    page.locator("#group").select_option("set")
    page.locator("#view-grid-btn").click()

    assert page.locator("#group").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

def test_the_cubes_page_links_each_cube_with_its_counts(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    STATE["cube"] = {**CUBE, "line_count": 2, "card_count": 3, "lines": CUBE["lines"][:2]}
    p.goto("https://cube.test/cubes")
    p.wait_for_selector(".deck-card h3 a")

    assert p.locator(".deck-card h3 a").get_attribute("href") == "/cubes/7"
    assert p.locator(".deck-card .stats").inner_text().split() == [
        "3", "cards", "0", "held", "2", "to", "buy", "$1,234.50", "Pack", "A"]
    assert p.locator(".deck-card .packs").inner_text() == "Pack A"
    ctx.close()


def _cubes_page(browser, width=390):
    ctx = browser.new_context(viewport={"width": width, "height": 844})
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    STATE["cube"] = {**CUBE, "line_count": 2, "card_count": 3, "lines": CUBE["lines"][:2]}
    p.goto("https://cube.test/cubes")
    p.wait_for_selector(".deck-card h3 a")
    return ctx, p


def _fits(p):
    return p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_cubes_page_shows_one_deck_card_tile_per_cube_with_its_stats(browser):
    ctx, p = _cubes_page(browser)

    assert p.locator(".deck-card").count() == 1
    assert p.locator(".deck-card h3 a").get_attribute("href") == "/cubes/7"
    assert p.locator(".deck-card .meta").inner_text() == "d"
    assert p.locator(".deck-card .stats").inner_text().split() == [
        "3", "cards", "0", "held", "2", "to", "buy", "$1,234.50", "Pack", "A"]
    ctx.close()


def test_the_cubes_table_toggle_shows_the_same_cubes_and_survives_a_reload(browser):
    ctx, p = _cubes_page(browser)
    p.locator("#view-table-btn").click()
    p.wait_for_selector(".deck-table")
    p.reload()
    p.wait_for_selector(".deck-table")

    assert p.locator(".deck-card").count() == 0
    assert p.locator(".deck-table tbody tr").count() == 1
    assert p.locator(".deck-table tbody tr").inner_text().split() == [
        "Test", "Cube", "d", "3", "0", "2", "$1,234.50", "Pack", "A"]
    assert p.locator(".deck-table td a").get_attribute("href") == "/cubes/7"
    assert _fits(p)
    ctx.close()


def test_new_cube_opens_the_create_form_in_the_shared_modal(browser):
    ctx, p = _cubes_page(browser)
    assert p.locator(".modal-backdrop.active").count() == 0
    p.locator("#new-cube").click()

    assert p.locator(".modal-backdrop.active .modal #new-cube-form").is_visible()
    p.locator("#nc-mode-rule").check()
    assert _fits(p)
    ctx.close()


def test_the_cubes_page_fits_a_phone_in_card_view(browser):
    ctx, p = _cubes_page(browser)

    assert _fits(p)
    ctx.close()


def test_the_cubes_page_holds_no_style_element_of_its_own():
    assert "<style" not in (STATIC / "cubes.html").read_text()


def test_the_decks_page_still_draws_deck_card_tiles_and_a_table_toggle(browser):
    def serve(route):
        path = urlparse(route.request.url).path
        if path == "/decks":
            body = (STATIC / "decks.html").read_text().replace(
                "/*INIT_DATA*/",
                json.dumps([{"id": 4, "name": "Free Deck", "state": "idea", "total_value": 3456.7}]))
            route.fulfill(status=200, content_type="text/html", body=body)
        elif path == "/api/deck-groups":
            route.fulfill(status=200, content_type="application/json", body="[]")
        else:
            _fulfill(route)

    ctx = browser.new_context(viewport={"width": 1200, "height": 800})
    p = ctx.new_page()
    p.route("**/*", serve)
    p.goto("https://cube.test/decks")
    p.wait_for_selector(".deck-card h3 a")
    assert p.locator(".deck-card h3 a").inner_text() == "Free Deck"
    assert "$3,456.70" in p.locator(".deck-card .stats").inner_text()
    p.locator("#view-table-btn").click()
    p.wait_for_selector(".deck-table")
    assert p.locator(".deck-table td a").inner_text() == "Free Deck"
    assert "$3,456.70" in p.locator(".deck-table tbody tr").inner_text()
    ctx.close()


def _without(oracle_id):
    return {**CUBE, "lines": [x for x in CUBE["lines"] if x["oracle_id"] != oracle_id]}


def test_picking_a_listed_card_from_the_autocomplete_raises_its_quantity_by_one(page):
    page.locator("#add-card").fill("Light")
    page.locator('#add-card-list .ac-item[data-key="bolt"]').click()
    page.wait_for_selector("#add-card-list", state="hidden")

    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 3, "printing_id": "p-bolt"})]


def test_picking_an_unlisted_card_from_the_autocomplete_adds_it_with_one(page):
    page.locator("#add-card").fill("Light")
    page.locator('#add-card-list .ac-item[data-key="light"]').click()
    page.wait_for_selector("#add-card-list", state="hidden")

    assert PUTS == [("/api/cubes/7/lines/light", {"qty": 1, "printing_id": None})]


def test_plus_sets_the_quantity_one_higher(page):
    page.locator('.line[data-oracle-id="snap"] .qty-plus').click()
    page.wait_for_selector(".line")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 2, "printing_id": "p-snap-b"})]


def test_minus_at_one_cuts_the_line_and_the_row_is_gone_after_the_reread(page):
    STATE["after"] = _without("snap")
    page.locator('.line[data-oracle-id="snap"] .qty-minus').click()
    page.wait_for_selector('.line[data-oracle-id="snap"]', state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 0})]


def test_minus_above_one_lowers_the_quantity_in_the_grid_view(page):
    page.locator("#view-grid-btn").click()
    page.locator('#grid-lines .grid-card[data-key="l:bolt"] .qty-minus').click()
    page.wait_for_selector(".grid-card")

    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 1, "printing_id": "p-bolt"})]


def test_choosing_a_printing_sends_it_and_no_preference_sends_null(page):
    page.locator('.line[data-oracle-id="snap"] .swap-btn').click()
    page.wait_for_selector("#swap-modal.active .swap-option")
    assert page.locator(".swap-option .swap-set").all_inner_texts()[0] == "No preference"
    page.locator('.swap-option[data-pid="p-snap-a"]').click()
    page.wait_for_selector("#swap-modal.active", state="detached")
    page.locator('.line[data-oracle-id="snap"] .swap-btn').click()
    page.locator('.swap-option[data-pid=""]').click()
    page.wait_for_selector("#swap-modal.active", state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 1, "printing_id": "p-snap-a"}),
                    ("/api/cubes/7/lines/snap", {"qty": 1, "printing_id": None})]


def test_the_paste_dialog_names_every_unmatched_line_and_leaves_the_list_alone(page):
    REFUSE["/api/cubes/7/paste"] = (400, {"error": "Some lines could not be resolved",
                                          "details": ["Line 1: card not found: Nope One",
                                                      "Line 3: card not found: Nope Two"]})
    page.locator("#paste-btn").click()
    page.locator("#paste-text").fill("1 Nope One\n2 Lightning Bolt\n1 Nope Two")
    page.locator("#paste-submit").click()
    page.wait_for_selector("#paste-errors div")

    shown = page.locator("#paste-errors").inner_text()
    assert "Line 1: card not found: Nope One" in shown and "Line 3: card not found: Nope Two" in shown
    assert POSTS == [("/api/cubes/7/paste", {"decklist": "1 Nope One\n2 Lightning Bolt\n1 Nope Two"})]
    assert page.locator("#paste-modal.active").count() == 1
    assert sorted(_names(page, ".line")) == [
        "Birds of Paradise", "Command Tower", "Lightning Bolt", "Snapcaster Mage"]


def _fill_rule(page, set_code="m10"):
    page.locator("#build-btn").click()
    page.locator("#build-set").fill(set_code)
    for rarity, n in (("common", 1), ("uncommon", 2), ("rare", 3), ("mythic", 4)):
        page.locator(f"#build-{rarity}").fill(str(n))
    page.locator("#build-no-basics").check()


def test_the_rule_form_builds_only_after_the_replace_warning_is_confirmed(page):
    warnings = []
    answers = iter([False, True])

    def on_dialog(d):
        warnings.append(d.message)
        d.accept() if next(answers) else d.dismiss()
    page.on("dialog", on_dialog)
    _fill_rule(page)

    page.locator("#build-submit").click()
    assert POSTS == [] and "replaces the whole list" in warnings[0]
    page.locator("#build-submit").click()
    page.wait_for_selector("#build-modal", state="hidden")

    assert POSTS == [("/api/cubes/7/build", {"set_code": "m10", "no_basics": True,
                                             "qty": {"common": 1, "uncommon": 2, "rare": 3, "mythic": 4}})]


def test_a_refused_build_shows_in_the_form(page):
    REFUSE["/api/cubes/7/build"] = (400, {"error": "unknown set 'nope'"})
    page.on("dialog", lambda d: d.accept())
    _fill_rule(page, "nope")
    page.locator("#build-submit").click()
    page.wait_for_function("document.getElementById('build-error').innerText.includes('unknown set')")


def test_the_rule_form_refuses_a_fractional_quantity_without_asking(page):
    asked = []
    page.on("dialog", lambda d: (asked.append(d), d.dismiss()))
    _fill_rule(page)
    page.locator("#build-rare").fill("1.5")
    page.locator("#build-submit").click()

    assert "whole number" in page.locator("#build-error").inner_text()
    assert asked == [] and POSTS == []


def test_the_change_log_is_collapsed_until_opened_and_lists_newest_first(page):
    assert page.locator("#change-log").evaluate("d => d.open") is False
    assert not page.locator(".change-entry").first.is_visible()

    page.locator("#change-log summary").click()

    entries = page.locator(".change-entry").all_inner_texts()
    assert len(entries) == 3
    assert [e.split()[0] for e in entries] == ["cut", "changed", "added"]
    assert "Llanowar Elves" in entries[0] and "1 → —" in entries[0] and "2026-12-03" in entries[0]
    assert "1 → 2" in entries[1] and "— → p-bolt" in entries[1]
    assert "— → 1" in entries[2]


def test_the_edit_controls_fit_a_narrow_viewport(page):
    page.locator("#paste-btn").click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator("#paste-cancel").click()
    page.locator("#view-grid-btn").click()


def test_renaming_sends_the_name_and_description_and_the_new_name_shows_on_both_pages(page):
    renamed = {**CUBE, "name": "New Name"}
    WRITE_REPLY["reply"] = (200, renamed)
    page.locator("#rename-btn").click()
    assert page.locator("#rename-name").input_value() == "Test Cube"
    assert page.locator("#rename-desc").input_value() == "d"
    page.locator("#rename-name").fill("New Name")
    STATE["cube"] = renamed

    page.locator("#rename-save").click()
    page.wait_for_function("document.querySelector('#cube-head h2').innerText === 'New Name'")

    assert POSTS == [("PUT", "/api/cubes/7",
                      {"name": "New Name", "description": "d", "storage_location": ""})]
    assert not page.locator("#rename-modal.active").count()
    page.goto("https://cube.test/cubes")
    page.wait_for_selector(".deck-card h3 a")
    assert page.locator(".deck-card h3 a").inner_text() == "New Name"


def test_a_location_saved_in_the_edit_modal_shows_on_the_cube_page_and_the_cubes_list(page):
    stored = {**CUBE, "storage_location": "shelf 2, left side"}
    WRITE_REPLY["reply"] = (200, stored)
    page.locator("#rename-btn").click()
    assert page.locator("#rename-location").input_value() == ""
    page.locator("#rename-location").fill("  shelf 2, left side ")
    STATE["cube"] = stored

    page.locator("#rename-save").click()
    page.wait_for_selector("#cube-location")

    assert POSTS == [("PUT", "/api/cubes/7", {
        "name": "Test Cube", "description": "d", "storage_location": "shelf 2, left side"})]
    assert page.locator("#cube-location").inner_text() == "Location: shelf 2, left side"
    page.locator("#rename-btn").click()
    assert page.locator("#rename-location").input_value() == "shelf 2, left side"

    page.goto("https://cube.test/cubes")
    page.wait_for_selector(".deck-card h3 a")
    assert page.locator(".deck-card .meta .location").inner_text() == "shelf 2, left side"
    page.locator("#view-table-btn").click()
    page.wait_for_selector(".deck-table")
    assert page.locator(".deck-table tbody tr .location").inner_text() == "shelf 2, left side"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_refused_rename_shows_in_the_modal_which_stays_open(page):
    WRITE_REPLY["reply"] = (400, {"error": "cube 'X' already exists"})
    page.locator("#rename-btn").click()
    page.locator("#rename-name").fill("X")

    page.locator("#rename-save").click()
    page.wait_for_function("document.querySelector('#rename-error').innerText !== ''")

    assert page.locator("#rename-error").inner_text() == "cube 'X' already exists"
    assert page.locator("#rename-modal.active").count() == 1
    assert page.locator("#cube-head h2").inner_text() == "Test Cube"


def test_deleting_with_detach_packs_sends_it_and_lands_on_the_cubes_page(page):
    WRITE_REPLY["reply"] = (200, {"deleted": 7})
    page.locator("#delete-btn").click()
    assert "Pack A" in page.locator("#delete-packs-list").inner_text()

    page.locator("#delete-confirm").click()
    page.wait_for_url("**/cubes")

    assert POSTS == [("DELETE", "/api/cubes/7?packs=detach", None)]


def test_deleting_with_delete_packs_sends_delete(page):
    WRITE_REPLY["reply"] = (200, {"deleted": 7})
    page.locator("#delete-btn").click()
    page.locator('input[name="del-packs"][value="delete"]').check()

    page.locator("#delete-confirm").click()
    page.wait_for_url("**/cubes")

    assert POSTS == [("DELETE", "/api/cubes/7?packs=delete", None)]


def test_cancelling_the_delete_sends_nothing(page):
    page.locator("#delete-btn").click()
    page.locator("#delete-modal [data-close]").click()

    assert page.locator("#delete-modal.active").count() == 0
    assert POSTS == []
    assert page.url.endswith("/cubes/7")


def test_the_header_and_open_modals_fit_a_narrow_viewport(page):
    fits = "document.documentElement.scrollWidth <= window.innerWidth"
    page.locator("#rename-btn").click()
    assert page.evaluate(fits)
    page.locator("#rename-modal [data-close]").click()
    page.locator("#delete-btn").click()
    assert page.evaluate(fits)
    page.locator("#delete-modal [data-close]").click()
    page.locator("#build-btn").click()
    assert page.evaluate(fits)
    page.locator("#build-cancel").click()
    page.locator("#paste-btn").click()
    assert page.evaluate(fits)


def _open_deck(browser, cube_id, view):
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.route("**/*", _fulfill)
    STATE["deck_cube_id"] = cube_id
    p.add_init_script(f"localStorage.setItem('deckDetailView', '{view}')")
    p.goto("https://cube.test/decks/3")
    p.wait_for_selector(".type-group-header" if view == "list" else ".grid-card")
    return ctx, p, errors


def test_a_packs_basic_lands_form_one_collapsed_row_that_expands(browser):
    ctx, p, errors = _open_deck(browser, 7, "list")
    toggle = p.locator("#type-groups .basics-toggle")
    assert toggle.inner_text() == "Basic lands (20)"
    assert p.locator('.card-row:has-text("Swamp")').count() == 0
    assert ["CREATURES\n(1)", "LANDS\n(20)"] == p.locator(".type-group-header").all_inner_texts()

    toggle.click()

    assert p.locator('.card-row:has-text("Swamp") .qty-btn').count() == 2
    assert p.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")

    # A quantity change reloads the builder; the row must still toggle after it.
    with p.expect_response(lambda r: urlparse(r.url).path == "/api/decks/3/cards"):
        # Hovering the row swaps the preview image in, which shifts the layout under a
        # real pointer at 390px; the click event is what the handler answers to.
        p.locator('.card-row:has-text("Swamp") .qty-btn[data-delta="1"]').dispatch_event("click")
    toggle.click()
    p.wait_for_function("document.querySelectorAll('#type-groups .card-row').length === 1")
    assert p.locator('.card-row:has-text("Swamp")').count() == 0
    ctx.close()
    assert not errors, errors


def test_a_packs_basic_lands_collapse_in_the_grid_too(browser):
    ctx, p, errors = _open_deck(browser, 7, "grid")
    toggle = p.locator("#deck-grid .basics-toggle")
    assert toggle.inner_text() == "Basic lands (20)"
    assert p.locator('#deck-grid .grid-card:has-text("Swamp")').count() == 0

    toggle.click()

    assert p.locator('#deck-grid .grid-card:has-text("Swamp")').count() == 1
    assert p.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    # Each tile's idx still names its own card after the split into two grids.
    names = p.evaluate("""[...document.querySelectorAll('#deck-grid .grid-card')].map(t =>
        [t.textContent, window._deckCards.filter(c => (c.deck_zone || 'mainboard') === 'mainboard')[+t.dataset.idx].name])""")
    assert len(names) == 2
    assert all(n in text for text, n in names), names
    ctx.close()
    assert not errors, errors


def test_a_deck_that_is_no_cubes_pack_keeps_its_swamps_in_lands(browser):
    ctx, p, errors = _open_deck(browser, None, "list")
    assert p.locator(".basics-toggle").count() == 0
    assert p.locator('.card-row:has-text("Swamp")').count() == 1
    ctx.close()
    assert not errors, errors

def test_a_pack_shows_as_a_tile_with_its_count_and_colours_linking_to_its_deck(page):
    tile = page.locator(".pack-tile")

    assert tile.count() == 1
    assert tile.locator("a").get_attribute("href") == "/decks/3"
    assert tile.locator("a").inner_text() == "Pack A"
    assert "15 cards" in tile.inner_text()
    assert tile.locator(".ms-u").count() == 1 and tile.locator(".ms-r").count() == 1


def test_the_pack_tiles_fit_a_narrow_viewport(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_new_pack_creates_a_deck_makes_it_a_pack_and_opens_it(page):
    page.locator("#new-pack-name").fill("Pack B")
    page.locator("#new-pack").click()
    page.wait_for_url("**/decks/9")

    assert POSTS == [("/api/decks", {"name": "Pack B"}),
                     ("/api/cubes/7/add-packs", {"deck_ids": [9]})]


def test_a_refused_new_pack_deletes_the_deck_and_shows_the_refusal(page):
    REFUSE["/api/cubes/7/add-packs"] = (400, {"error": "deck 9 is a pack of cube 'Other'"})
    page.locator("#new-pack-name").fill("Pack B")
    page.locator("#new-pack").click()
    page.wait_for_function("document.getElementById('pack-error').innerText.includes('is a pack of cube')")

    assert POSTS[-1] == ("/api/decks/9", "DELETE")
    assert page.url.endswith("/cubes/7")


def test_add_decks_lists_only_decks_that_are_no_cubes_pack_and_adds_the_chosen(page):
    page.locator("#add-decks").click()
    page.wait_for_selector("#add-decks-list label")
    options = page.locator("#add-decks-list label")
    assert [t.strip() for t in options.all_inner_texts()] == ["Free Deck", "Spare Deck"]

    page.locator('#add-decks-list input[value="6"]').check()
    STATE["after"] = {**CUBE, "packs": CUBE["packs"] + [
        {"id": 6, "name": "Spare Deck", "card_count": 0, "color_identity": []}]}
    page.locator("#add-decks-confirm").click()
    page.wait_for_function("document.querySelectorAll('.pack-tile').length === 2")

    assert POSTS == [("/api/cubes/7/add-packs", {"deck_ids": [6]})]


def test_removing_a_pack_confirms_then_sends_remove_packs_and_drops_the_tile(page):
    messages = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    STATE["after"] = {**CUBE, "packs": []}
    page.locator(".pack-tile .remove-pack").click()
    page.wait_for_selector(".pack-tile", state="detached")

    assert POSTS == [("/api/cubes/7/remove-packs", {"deck_ids": [3]})]
    assert "stay" in messages[0]


@pytest.fixture
def cubes_page(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    STATE["cube"] = CUBE
    NEW["calls"].clear()
    NEW["build_status"] = 200
    p.goto("https://cube.test/cubes")
    p.wait_for_selector(".deck-card h3 a")
    p.locator("#new-cube").click()
    p.locator("#nc-name").fill("Fresh")
    p.locator("#nc-description").fill("my cube")
    yield p
    ctx.close()


def test_a_new_empty_cube_is_created_and_opened(cubes_page):
    cubes_page.locator("#nc-create").click()
    cubes_page.wait_for_url("**/cubes/9")

    assert NEW["calls"] == [("POST", "/api/cubes", "",
                             {"name": "Fresh", "description": "my cube"})]


def test_a_new_cube_built_from_a_set_rule_sends_the_rule_then_opens(cubes_page):
    cubes_page.locator("#nc-mode-rule").check()
    cubes_page.locator("#nc-set").fill("m10")
    cubes_page.locator("#nc-no-basics").check()
    for r, n in (("common", "10"), ("uncommon", "3"), ("rare", "1"), ("mythic", "0")):
        cubes_page.locator(f"#nc-qty-{r}").fill(n)
    assert cubes_page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    cubes_page.locator("#nc-create").click()
    cubes_page.wait_for_url("**/cubes/9")

    assert NEW["calls"][1] == ("POST", "/api/cubes/9/build", "", {
        "set_code": "m10", "no_basics": True,
        "qty": {"common": 10, "uncommon": 3, "rare": 1, "mythic": 0}})


def test_a_refused_build_shows_its_error_and_deletes_the_new_cube(cubes_page):
    NEW["build_status"] = 400
    cubes_page.locator("#nc-mode-rule").check()
    cubes_page.locator("#nc-set").fill("zzz")
    cubes_page.locator("#nc-create").click()
    cubes_page.wait_for_function("document.querySelector('#nc-error').textContent.includes('no such set')")

    assert NEW["calls"][-1] == ("DELETE", "/api/cubes/9", "packs=detach", None)
    assert cubes_page.url.endswith("/cubes")


def test_an_emptied_quantity_is_refused_before_any_cube_is_created(cubes_page):
    cubes_page.locator("#nc-mode-rule").check()
    cubes_page.locator("#nc-set").fill("m10")
    cubes_page.locator("#nc-qty-rare").fill("")
    cubes_page.locator("#nc-create").click()
    cubes_page.wait_for_function("document.querySelector('#nc-error').textContent.includes('whole number')")

    assert NEW["calls"] == []


def test_clearing_filters_that_hide_every_card_shows_the_list_again(page):
    page.fill("#filter-text", "no such card")
    page.locator("#cube-cards .empty-state-action").click()
    page.wait_for_selector("#cube-cards .line")
    assert page.input_value("#filter-text") == ""


def test_the_cube_page_header_shows_the_cubes_total_value(page):
    assert page.locator("#cube-head .total-value").inner_text() == "$1,234.50"


def test_the_deck_page_header_shows_the_decks_total_value(browser):
    ctx = browser.new_context(viewport={"width": 1200, "height": 800})
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    STATE["deck_cube_id"] = None
    STATE["cube"] = CUBE
    p.goto("https://cube.test/decks/3")
    p.wait_for_selector(".deck-header")

    assert p.locator(".deck-header .total-value").inner_text() == "$2,345.60"
    ctx.close()


@pytest.mark.parametrize("page_file,path,api,body,selector", [
    ("binders.html", "/binders", "/api/binders",
     [{"id": 1, "name": "B", "card_count": 2, "total_value": 4567.8}], ".binder-card .stats"),
    ("deck_group.html", "/deck-groups/1", "/api/deck-groups/1",
     {"id": 1, "name": "G", "card_count": 2, "total_value": 4567.8, "decks": []}, "#totals"),
])
def test_binders_and_deck_groups_show_totals_through_the_shared_formatter(
        browser, page_file, path, api, body, selector):
    def serve(route):
        requested = urlparse(route.request.url).path
        if requested == path:
            route.fulfill(status=200, content_type="text/html", body=(STATIC / page_file).read_bytes())
        elif requested == api:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        else:
            _fulfill(route)

    ctx = browser.new_context()
    p = ctx.new_page()
    p.route("**/*", serve)
    p.goto(f"https://cube.test{path}")
    p.wait_for_selector(f"{selector} span")

    assert "$4,567.80" in p.locator(selector).inner_text()
    assert "function formatPrice" not in (STATIC / page_file).read_text()
    ctx.close()


def test_the_decks_table_sorts_by_value_as_money_not_as_text(browser):
    # Name order, value order and the order of the values as text all differ.
    decks = [{"id": i, "name": name, "state": "idea", "total_value": value}
             for i, (name, value) in enumerate([("A", 100), ("B", 9), ("C", 25)])]

    def serve(route):
        path = urlparse(route.request.url).path
        if path == "/decks":
            body = (STATIC / "decks.html").read_text().replace("/*INIT_DATA*/", json.dumps(decks))
            route.fulfill(status=200, content_type="text/html", body=body)
        elif path == "/api/deck-groups":
            route.fulfill(status=200, content_type="application/json", body="[]")
        else:
            _fulfill(route)

    ctx = browser.new_context(viewport={"width": 1200, "height": 800})
    p = ctx.new_page()
    p.route("**/*", serve)
    p.goto("https://cube.test/decks")
    p.locator("#view-table-btn").click()
    p.locator('.deck-table th[data-col="value"]').click()
    assert p.locator(".deck-table td a").all_inner_texts() == ["B", "C", "A"]
    p.locator('.deck-table th[data-col="value"]').click()
    assert p.locator(".deck-table td a").all_inner_texts() == ["A", "C", "B"]
    ctx.close()


# ── "Add a copy" from the name box, over the real server ──


@pytest.fixture
def real_cube(tmp_path, browser):
    """The real handler over a database owning one Bolt, and a cube that lists none."""
    db = str(tmp_path / "c.sqlite")
    conn = sqlite3.connect(db)
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    conn.execute("INSERT INTO cards (oracle_id, name, type_line, mana_cost) "
                 "VALUES ('bolt', 'Lightning Bolt', 'Instant', '{R}')")
    conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
                 " rarity, finishes) VALUES ('p-bolt', 'bolt', 'tst', '1', 'common', ?)",
                 ('["nonfoil", "foil"]',))
    conn.execute("INSERT INTO cards (oracle_id, name, type_line, mana_cost) "
                 "VALUES ('helix', 'Lightning Helix', 'Instant', '{R}{W}')")
    for number, printing_id in ((2, "p-helix-a"), (3, "p-helix-b")):
        conn.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
                     " rarity, finishes) VALUES (?, 'helix', 'tst', ?, 'common', '[\"nonfoil\"]')",
                     (printing_id, str(number)))
    conn.execute("INSERT INTO collection (printing_id, finish, status, acquired_at, source)"
                 " VALUES ('p-bolt', 'nonfoil', 'owned', '2026-01-01T00:00:00Z', 'test')")
    conn.commit()
    conn.close()
    handler = partial(BoundCrackPackHandler, None, STATIC, db)
    httpd = cps.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    ctx = browser.new_context()
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    made = p.request.post(f"{base}/api/cubes", data={"name": "Real"}).json()
    cube_url = f"{base}/api/cubes/{made['id']}"

    def open_cube():
        p.goto(f"{base}/cubes/{made['id']}")
        p.wait_for_selector("#add-card")
        return p

    yield p, open_cube, lambda: p.request.get(cube_url).json(), cube_url
    assert not errors, errors
    ctx.close()
    httpd.shutdown()
    httpd.server_close()


def _add_a_copy(page):
    page.locator("#add-card").fill("Light")
    item = page.locator('#add-card-list .ac-item[data-key="bolt"]')
    owned = item.locator(".ac-owned").inner_text()
    item.locator("button.add-copy").click()
    page.select_option("#add-finish", "foil")
    page.select_option("#add-condition", "Lightly Played")
    page.click("#add-confirm-btn")
    page.wait_for_selector("#add-copy-modal", state="hidden")
    return owned


def _held(cube):
    [line] = cube["lines"]
    return line["qty"], line["counts"]["held"], [c["copy_id"] for c in cube["copies"]]


@pytest.mark.parametrize("listed", [False, True], ids=["not on the list", "on the list"])
def test_add_a_copy_from_the_name_box_makes_it_and_the_cube_holds_it(real_cube, listed):
    page, open_cube, cube, cube_url = real_cube
    if listed:
        page.request.put(f"{cube_url}/lines/bolt", data={"qty": 1})
    open_cube()

    assert _add_a_copy(page) == "1 owned"

    page.wait_for_selector('.line[data-oracle-id="bolt"]')
    qty, held, copy_ids = _held(cube())
    assert (qty, held, len(copy_ids)) == (1, 1, 1)
    [copy] = cube()["copies"]
    added = page.request.get(f"{cube_url.split('/api/')[0]}/api/collection/copies"
                             f"?printing_id=p-bolt&finish=foil&status=owned").json()
    assert [(c["id"], c["condition"]) for c in added] == [(copy["copy_id"], "Lightly Played")]


def _pick_from_name_box(page, oracle_id):
    page.locator("#add-card").fill("Light")
    page.locator(f'#add-card-list .ac-item[data-key="{oracle_id}"] button.add-copy').click()


def _confirm_add(page):
    page.click("#add-confirm-btn")
    page.wait_for_selector("#add-copy-modal", state="hidden")
    page.wait_for_selector(".line")


def test_adding_two_copies_holds_both_and_lists_the_card_twice(real_cube):
    page, open_cube, cube, _ = real_cube
    open_cube()
    _pick_from_name_box(page, "bolt")
    page.select_option("#add-finish", "foil")
    page.fill("#add-qty", "2")

    _confirm_add(page)

    qty, held, copy_ids = _held(cube())
    assert (qty, held, len(copy_ids)) == (2, 2, 2)


@pytest.mark.parametrize("preferred", [None, "p-helix-b"], ids=["no preference", "line prefers b"])
def test_the_printing_chosen_is_the_one_added_and_held(real_cube, preferred):
    page, open_cube, cube, cube_url = real_cube
    if preferred:
        page.request.put(f"{cube_url}/lines/helix", data={"qty": 1, "printing_id": preferred})
    open_cube()
    _pick_from_name_box(page, "helix")
    page.wait_for_selector(".swap-option")
    if preferred:
        assert page.locator(".swap-option.current").get_attribute("data-pid") == preferred
        other = "p-helix-a"
    else:
        assert page.locator("#add-confirm-btn").count() == 0
        other = "p-helix-b"
    page.locator(f'.swap-option[data-pid="{other}"]').click()

    _confirm_add(page)

    assert [c["printing_id"] for c in cube()["copies"]] == [other]


def test_a_refused_hold_leaves_the_copy_added_and_says_why(page):
    REFUSE["/api/cubes/7/hold"] = (400, {"error": "copy 90 is held by Other Cube"})

    _add_a_copy(page)

    page.wait_for_selector("#edit-error:has-text('held by Other Cube')")
    assert [path for path, _ in POSTS] == ["/api/collection", "/api/cubes/7/hold"]
