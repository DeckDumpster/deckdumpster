"""The cube page: its header, toolbar, three views, editing mode, Take, Release and Buy missing.

Tier 1 -- the real `cube.html` / `cube.js` in Chromium with `/api/cubes/7`
answered by `page.route`, as `test_set_page.py` does.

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
from tests.viewport import resize

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
#: get_cube's read of the Innistrad set cube (docs/design/cube-page/data.js on the design
#: branch), with six lines holding a copy of another printing and one line a copy short.
CUBE1 = json.loads((Path(__file__).parent / "fixtures" / "cube1-innistrad.json").read_text())
REPRINTS = ["Army of the Damned", "Falkenrath Marauders", "Laboratory Maniac",
            "Mentor of the Meek", "Stromkirk Noble", "Tribute to Hunger"]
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
         "held": [], "held_on_order": [], "on_order": [], "elsewhere": [],
         "free": [{"copy_id": 11, "printing_id": "p-snap-a", "finish": "nonfoil"},
                  {"copy_id": 12, "printing_id": "p-snap-b", "finish": "nonfoil"}],
         "counts": COUNTS},
        {**_show("bolt", "Lightning Bolt", "Instant", 1, "{R}", ["R"], "common", 1.0),
         "qty": 2, "printing_id": "p-bolt",
         "held": [], "held_on_order": [], "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "free": 0, "short": 2, "to_buy": 2}},
        {**_show("birds", "Birds of Paradise", "Creature — Bird", 1, "{G}", ["G"], "rare", 20.0),
         "qty": 1, "printing_id": "p-birds",
         "held": [{"copy_id": 31, "printing_id": "p-birds", "finish": "nonfoil", "pack_id": None}],
         "held_on_order": [], "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "held": 1, "free": 0, "short": 0}},
        {**_show("tower", "Command Tower", "Land", 0, "", [], "common", 3.0),
         "qty": 1, "printing_id": "p-tower",
         "held": [{"copy_id": 32, "printing_id": "p-tower", "finish": "nonfoil", "pack_id": None}],
         "held_on_order": [], "on_order": [], "free": [], "elsewhere": [],
         "counts": {**COUNTS, "held": 1, "free": 0, "short": 0}},
        {**_show("swamp", "Swamp", "Basic Land — Swamp", 0, "", [], "common", 0.1),
         "qty": 142, "printing_id": "p-swamp",
         "held": [{"copy_id": 1000 + i, "printing_id": "p-swamp", "finish": "nonfoil", "pack_id": None}
                  for i in range(142)],
         "held_on_order": [], "on_order": [], "free": [], "elsewhere": [],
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
        cube = STATE["cube"]
        row = {k: v for k, v in cube.items() if k != "lines"}
        row.update(held=sum(line["counts"]["held"] for line in cube["lines"]),
                   on_order=sum(line["counts"]["held_on_order"] for line in cube["lines"]),
                   to_buy=sum(line["counts"]["to_buy"] for line in cube["lines"]))
        route.fulfill(status=200, content_type="application/json", body=json.dumps([row]))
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
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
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


def _more(page, item):
    page.locator("#more-btn").click()
    page.locator(f"#{item}").click()


def _edit(page):
    page.locator("#edit-btn").click()


def _view(page, view):
    if page.viewport_size["width"] < 700:
        page.locator("#phone-view-btn").click()
        page.locator(f"#phone-view-{view}").click()
    else:
        page.locator(f'#cube-view [data-value="{view}"]').click()


def _open_card(page, oracle_id):
    """Click a card's row away from its name, which is a link to the card page."""
    page.locator(f'[data-oracle-id="{oracle_id}"][data-key] .card-qty').click()
    page.wait_for_selector(".card-modal-overlay.active")
    return page.locator(".card-modal-overlay")


def _narrow(page):
    resize(page, 390, 844)


def _show_cube(page, cube, ready=".line"):
    STATE["cube"] = cube
    page.reload()
    page.wait_for_selector(ready)


def test_a_short_line_with_a_free_copy_offers_take_of_the_preferred_printing(page):
    modal = _open_card(page, "bolt")
    assert modal.locator("button.take").count() == 0
    page.keyboard.press("Escape")
    modal = _open_card(page, "snap")
    assert modal.locator(".cube-modal-status").inner_text() == "1 of 1 missing"

    modal.locator("button.take").click()
    page.wait_for_selector("button.take", state="detached")

    assert POSTS == [("/api/cubes/7/hold", {"copy_ids": [12]})]


def test_a_card_with_no_printing_opens_the_modal_without_printing_rows_or_outside_links(page):
    bare = _line("bolt", set_code=None, collector_number=None, printing_id=None,
                 rarity=None, image_uri=None, price=None, layout=None)
    _load(page, [bare, _line("snap")])
    outside = 'a[href*="scryfall.com"], a[href*="cardkingdom"], a[href^="/card/"]'

    modal = _open_card(page, "bolt")

    assert modal.locator("h2").inner_text() == "Lightning Bolt"
    assert modal.locator(".modal-mana").count() == 1
    assert "Instant" in modal.locator(".card-modal-details").inner_text()
    assert modal.locator(f".modal-links :is({outside})").count() == 0
    labels = modal.locator(".modal-row .label").all_text_contents()
    assert "Rarity" in labels and not {"Set", "Number"} & set(labels)

    page.keyboard.press("Escape")
    links = _open_card(page, "snap").locator(".modal-links")
    for selector in outside.split(", "):
        assert links.locator(selector).count() == 1, selector


def test_a_line_with_copies_in_the_mail_says_so_and_is_not_filed_as_held(page):
    birds = {**CUBE["lines"][2], "held": [], "counts": {**COUNTS, "free": 0, "short": 0,
                                                        "held_on_order": 1},
             "held_on_order": [{"copy_id": 31, "printing_id": "p-birds", "finish": "nonfoil"}]}
    _load(page, [*CUBE["lines"][:2], birds])

    assert page.locator('.line[data-oracle-id="birds"] .card-name').get_attribute("class").endswith("st-order")
    assert _open_card(page, "birds").locator(".cube-modal-status").inner_text() == "1 of 1 on order"


def test_a_not_on_list_copy_offers_release(page):
    assert page.locator("h3.cube-section").inner_text() == "Held, not on the list"
    page.locator(".extra .card-qty").click()

    page.locator(".card-modal-overlay button.release").click()
    page.wait_for_selector(".extra", state="detached")

    assert POSTS == [("/api/cubes/7/release", {"copy_ids": [21]})]


def test_buy_missing_for_tcgplayer_lists_the_preferred_printings(page):
    with page.context.expect_page() as popup:
        page.locator("#buy-btn").click()
        page.locator("#buy-tcg").click()
    url = popup.value.url
    assert url.startswith("https://www.tcgplayer.com/massentry?productline=Magic&c=")
    assert url.endswith(quote("2 Lightning Bolt [M10]"))


def test_the_page_fits_a_narrow_viewport(page):
    _narrow(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_buy_missing_for_card_kingdom_copies_one_line_per_copy_wanted(page):
    page.evaluate("""() => {
        window.__copied = null; window.open = () => null;
        navigator.clipboard.writeText = async t => { window.__copied = t; };
    }""")
    page.locator("#buy-btn").click()
    page.locator("#buy-ck").click()
    page.wait_for_function("window.__copied !== null")

    assert page.evaluate("window.__copied") == "1 Lightning Bolt\n1 Lightning Bolt"


def _names(page, selector):
    return page.locator(selector).evaluate_all(
        "els => els.map(e => e.querySelector('.card-name').innerText)")


def test_columns_head_each_colour_and_sub_group_by_type_sorted_by_mana_value(page):
    _show_cube(page, CUBE1)

    heads = [h.replace("\n", " ") for h in page.locator(".column-head").all_inner_texts()]
    assert [h.rsplit(" ", 1)[0] for h in heads] == [
        "WHITE", "BLUE", "BLACK", "RED", "GREEN", "MULTICOLOUR", "COLOURLESS", "LANDS"]
    assert sum(int(h.rsplit(" ", 1)[1]) for h in heads) == 249
    white = page.locator('.card-column[data-column="W"]')
    subheads = [t.split()[0] for t in white.locator(".column-subhead").all_inner_texts()]
    assert subheads == [t.upper() for t in ["Creatures", "Instants", "Sorceries", "Enchantments"]]
    names = page.evaluate("""() => {
        const out = [];
        for (let el = document.querySelector('[data-column="W"] .column-subhead').nextElementSibling;
             el && el.classList.contains('col-row'); el = el.nextElementSibling) out.push(el.dataset.cardName);
        return out;
    }""")
    by_name = {line["name"]: line for line in CUBE1["lines"]}
    assert len(names) > 3
    assert names == sorted(names, key=lambda n: (by_name[n]["cmc"], n))


@pytest.mark.parametrize("width,height,rows", [(1440, 900, 150), (1200, 762, 80), (1600, 1000, 180)])
def test_the_first_screen_holds_header_toolbar_and_the_promised_cards(page, width, height, rows):
    page.set_viewport_size({"width": width, "height": height})
    _show_cube(page, CUBE1)

    visible = page.evaluate("""() => {
        const inside = el => { const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; };
        return {chrome: ['#cube-head', '.completion', '#cube-toolbar'].every(s => inside(document.querySelector(s))),
                rows: [...document.querySelectorAll('.col-row')].filter(inside).length};
    }""")

    assert visible["chrome"]
    assert visible["rows"] >= rows, visible


def test_the_header_holds_three_controls_of_one_size_and_buy_has_three_ways(page):
    controls = page.locator(".cube-actions .action-btn")
    assert [t.strip() for t in controls.all_inner_texts()] == ["Buy 2 missing ▾", "Edit", "⋯"]
    looks = controls.evaluate_all("""els => els.map(e => { const s = getComputedStyle(e);
        return [s.height, s.fontSize, s.paddingLeft, s.paddingRight, s.paddingTop, s.borderRadius].join(); })""")
    assert len(set(looks)) == 1, looks
    assert page.locator("#cube-head button:visible").count() == 3

    page.locator("#buy-btn").click()
    assert [t.split("\n")[0] for t in page.locator("#buy-menu .menu-item").all_inner_texts()] == [
        "TCGplayer", "Card Kingdom", "Copy list"]
    page.evaluate("navigator.clipboard.writeText = async t => { window.__copied = t; }")
    page.locator("#buy-copy").click()
    assert page.evaluate("window.__copied") == "2 Lightning Bolt [M10]"
    assert page.locator("#buy-menu").is_hidden()


def test_with_nothing_to_buy_there_is_no_buy_control_and_the_rare_actions_share_a_menu(page):
    _show_cube(page, CUBE1)
    assert page.locator(".cube-actions .action-btn").count() == 2
    assert page.locator("#buy-btn").count() == 0

    page.locator("#more-btn").click()

    items = page.locator("#more-menu .menu-item")
    assert items.all_inner_texts() == [
        "Rename…", "Replace list from paste…", "Rebuild list from rule…", "Add a pack…",
        "Change history", "Delete cube…"]
    assert items.last.evaluate("e => getComputedStyle(e).color") == "rgb(255, 92, 115)"
    assert page.locator("#more-menu hr + #delete-btn").count() == 1


def test_the_fact_line_names_the_rule_and_a_description_repeating_it_is_left_out(page):
    _show_cube(page, CUBE1)

    copies = sum(line["qty"] for line in CUBE1["lines"])
    assert page.locator(".cube-fact").inner_text() == (
        "Set cube · Innistrad (ISD) · 2 per common and uncommon, 1 per rare and mythic, no basics"
        f" · 249 cards · {copies} copies · $199.21")
    assert page.locator(".cube-desc").count() == 0

    _show_cube(page, {**CUBE1, "description": "kept in the red box"})

    assert page.locator(".cube-desc").inner_text() == "kept in the red box"


def test_the_completion_legend_sums_to_the_copies_and_names_carry_their_status(page):
    _show_cube(page, CUBE1)

    legend = dict(t.rsplit(" ", 1) for t in page.locator(".completion-legend > span").all_inner_texts())
    assert list(legend) == ["held", "held in another printing", "on order", "missing"]
    assert sum(map(int, legend.values())) == sum(line["qty"] for line in CUBE1["lines"])
    assert legend["held in another printing"] == "6" and legend["missing"] == "1"
    for number, name in enumerate(REPRINTS, 100):
        cell = page.locator(f'.col-row[data-card-name="{name}"] .card-name')
        assert cell.get_attribute("title") == f"held as DBL #{number}", name
        assert cell.locator("a").evaluate("e => [getComputedStyle(e).color, getComputedStyle(e).fontStyle]") \
            == ["rgb(156, 199, 238)", "italic"], name
    colour = "e => getComputedStyle(e).color"
    ordered = next(line["name"] for line in CUBE1["lines"] if line["held_on_order"])
    assert page.locator(f'.col-row[data-card-name="{ordered}"] a').evaluate(colour) == "rgb(246, 213, 138)"
    assert page.locator('.col-row[data-card-name="Ambush Viper"] a').evaluate(colour) == "rgb(233, 69, 96)"


def test_a_cube_with_no_packs_has_no_packs_tab(page):
    _show_cube(page, CUBE1)

    assert [t.strip() for t in page.locator('[role="tab"]').all_inner_texts()] == ["Cards 249", "History"]
    assert page.locator(".pack-tile").count() == 0
    assert page.locator("#new-pack").is_hidden()


def test_the_toolbar_is_one_labelled_row_that_stays_in_view(page):
    _show_cube(page, CUBE1)

    boxes = page.locator("#cube-toolbar > .tool-field").evaluate_all(
        "els => els.map(e => e.getBoundingClientRect().top)")
    assert len(boxes) == 6 and len(set(boxes)) == 1, boxes
    assert page.locator("#cube-toolbar .tool-label").all_inner_texts() == [
        "Search this cube", "Status", "Colour", "Group", "Sort", "View"]
    assert page.locator("#group option").all_inner_texts() == [
        "Colour", "Type", "Mana value", "Rarity", "Status"]
    assert page.locator("#sort").input_value() == "mv"
    _view(page, "images")
    page.evaluate("window.scrollTo(0, 2000)")
    assert page.evaluate("window.scrollY") == 2000
    assert 0 <= page.locator("#cube-toolbar").bounding_box()["y"] < 5


def test_search_finds_cards_by_rules_text_and_by_type(page):
    _show_cube(page, CUBE1)

    page.locator("#cube-search").fill("DEATHTOUCH")
    assert _names(page, ".line") == ["Ambush Viper"]
    page.locator("#cube-search").fill("zombie warrior")
    assert "Armored Skaab" in _names(page, ".line")
    assert "Ambush Viper" not in _names(page, ".line")


def test_a_status_segment_filters_and_is_kept_in_the_url(page):
    _show_cube(page, CUBE1)
    ordered = {line["name"].split(" // ")[0] for line in CUBE1["lines"] if line["held_on_order"]}
    segment = page.locator('#cube-status [data-value="on-order"]')
    assert segment.inner_text() == f"On order {len(ordered)}"

    segment.click()

    assert set(_names(page, ".line")) == ordered
    assert page.url.endswith("/cubes/7?status=on-order")
    page.reload()
    page.wait_for_selector(".line")
    assert set(_names(page, ".line")) == ordered
    page.locator('#cube-status [data-value="all"]').click()
    assert page.url.endswith("/cubes/7") and page.locator(".line").count() == 249


def test_a_status_nothing_has_is_greyed_and_does_nothing(page):
    zero = page.locator('#cube-status [data-value="on-order"]')
    assert zero.inner_text() == "On order 0"
    assert zero.get_attribute("aria-disabled") == "true" and zero.get_attribute("href") is None

    zero.click(force=True)

    assert page.url.endswith("/cubes/7") and page.locator(".line").count() == 4


def test_colour_pips_show_any_of_the_chosen(page):
    _show_cube(page, CUBE1)
    page.locator('#cube-pips [data-value="W"]').click()
    page.locator('#cube-pips [data-value="M"]').click()

    wanted = {line["name"].split(" // ")[0] for line in CUBE1["lines"]
              if line["colors"] == ["W"] or len(line["colors"]) > 1}
    assert set(_names(page, ".line")) == wanted


def test_no_column_moves_with_another_cells_content(page):
    _show_cube(page, CUBE1)
    ordered = next(line["name"] for line in CUBE1["lines"] if line["held_on_order"] and line["colors"] == ["W"])
    held = next(line["name"] for line in CUBE1["lines"]
                if line["held"] and not line["held_on_order"] and line["colors"] == ["W"])
    right = "e => e.getBoundingClientRect().right"
    assert page.locator(f'.col-row[data-card-name="{held}"] .mana-icons').evaluate(right) \
        == page.locator(f'.col-row[data-card-name="{ordered}"] .mana-icons').evaluate(right)

    _view(page, "table")

    assert page.locator(f'tr[data-card-name="{held}"] .col-cost').evaluate(right) \
        == page.locator(f'tr[data-card-name="{ordered}"] .col-cost').evaluate(right)
    for column in ("status", "price"):
        lefts = page.locator(f".list-table-row td.col-{column}").evaluate_all(
            "els => [...new Set(els.map(e => e.getBoundingClientRect().left))]")
        assert len(lefts) == 1, (column, lefts)
    assert len(set(page.locator(".pill").evaluate_all(
        "els => els.map(e => e.getBoundingClientRect().width)"))) == 1


def test_the_table_has_seven_columns_and_a_header_sorts_then_reverses(page):
    _view(page, "table")
    heads = page.locator(".list-table th")
    assert heads.all_inner_texts() == ["Qty", "Name", "Cost", "Type", "Rarity", "Status", "Price"]
    assert page.locator("td.col-cost").first.evaluate("e => getComputedStyle(e).textAlign") == "right"
    page.locator("#group").select_option("status")
    missing = '.list-table-row[data-oracle-id="bolt"] .pill'
    assert page.locator(missing).inner_text() == "missing"

    price = page.locator('.list-table th[data-sort="price"]')
    price.click()

    def held():
        return page.locator(".line .col-price").all_inner_texts()[-2:]
    assert held() == ["$20.00", "$3.00"]
    assert price.get_attribute("aria-sort") == "descending"
    price.click()
    assert held() == ["$3.00", "$20.00"]
    assert price.get_attribute("aria-sort") == "ascending"


def test_the_sort_control_orders_the_rows(page):
    creatures = '.card-column .line[data-oracle-id="snap"], .card-column .line[data-oracle-id="birds"]'
    _show_cube(page, {**CUBE, "lines": [_line("snap", colors=["G"]), _line("birds")]})
    assert _names(page, creatures) == ["Birds of Paradise", "Snapcaster Mage"]

    _show_cube(page, {**CUBE, "lines": [_line("snap", colors=["G"], price=50.0), _line("birds")]})
    page.locator("#sort").select_option("price")

    assert _names(page, creatures) == ["Snapcaster Mage", "Birds of Paradise"]


def test_images_and_table_group_by_type_until_a_group_is_chosen(page):
    assert page.locator("#group").input_value() == "color"
    for view in ("images", "table"):
        _view(page, view)
        assert page.locator("#group").input_value() == "type"


def test_counting_takes_the_lowest_copies_then_unheld_orders_and_reads_the_rules_set(page):
    def copy(copy_id, set_code="m10"):
        return {"copy_id": copy_id, "printing_id": f"p-{copy_id}", "finish": "nonfoil",
                "set_code": set_code, "collector_number": str(copy_id)}

    def counts(**changes):
        return {**COUNTS, "free": 0, "short": 0, **changes}

    rule = {"set_code": "m10", "set_name": "Magic 2010", "no_basics": False,
            "qty": {"common": 1, "uncommon": 1, "rare": 1, "mythic": 1}}
    _show_cube(page, {**CUBE, "source_rule": rule, "not_on_list": [], "lines": [
        # Two copies for a line of one: the lower id, on order, fills it.
        _line("birds", held=[copy(9)], held_on_order=[copy(8)], printing_id="p-9",
              counts=counts(held=1, held_on_order=1)),
        # No preferred printing: a copy of another set than the rule's counts apart.
        _line("tower", printing_id=None, held=[copy(7, "isd")], counts=counts(held=1)),
        # Three ordered copies nothing holds fill no more than the two still wanted.
        _line("bolt", qty=3, held=[copy(6)], printing_id="p-6", counts=counts(held=1, on_order=3)),
    ]})

    legend = [t.rsplit(" ", 1)[1] for t in page.locator(".completion-legend > span").all_inner_texts()]
    assert legend == ["1", "1", "3", "0"]  # held, other printing, on order, missing
    classes = {o: page.locator(f'.line[data-oracle-id="{o}"] .card-name').get_attribute("class")
               for o in ("birds", "tower", "bolt")}
    assert {o: c.split()[-1] for o, c in classes.items()} == {
        "birds": "st-order", "tower": "st-other", "bolt": "st-order"}

    modal = _open_card(page, "bolt")
    assert modal.locator(".cube-modal-info .modal-row").first.inner_text().split() == ["Quantity", "3"]
    assert modal.locator(".cube-modal-status").inner_text() == "1 of 3 held, 2 of 3 on order"


def test_copies_not_on_the_list_show_only_under_all(page):
    _show_cube(page, {**CUBE, "lines": [_line("snap"), _line("birds")]}, ready=".line")
    assert page.locator(".extra").count() == 1

    page.locator('#cube-status [data-value="missing"]').click()

    assert page.locator(".extra").count() == 0 and page.locator("h3.cube-section").count() == 0


def test_images_show_eight_to_a_row_with_quantity_and_status_chips(page):
    page.set_viewport_size({"width": 1600, "height": 1000})
    _show_cube(page, CUBE1)

    _view(page, "images")

    tiles = page.locator('[data-grid="0"] .grid-card')
    tops = tiles.evaluate_all("els => els.map(e => e.offsetTop)")
    assert len(tops) > 8 and tops.count(tops[0]) == 8
    assert page.locator(".grid-card.line").count() == 249
    assert page.locator(".grid-card .qty-chip").count() == 249
    chips = page.evaluate("""() => [...document.querySelectorAll('.grid-card.line')]
        .filter(t => t.querySelector('.status-chip')).map(t => t.dataset.cardName)""")
    not_held = {line["name"] for line in CUBE1["lines"]
                if line["held_on_order"] or line["name"] in REPRINTS or line["counts"]["short"]}
    assert set(chips) == not_held
    assert page.locator(".card-preview").count() == 0


def test_hovering_a_row_floats_its_image_by_the_pointer_and_leaving_hides_it(page):
    page.locator('.line[data-oracle-id="bolt"]').hover()

    assert page.locator("img.hover-image").get_attribute("src") == "https://img.test/bolt.jpg"
    assert page.locator(".card-preview").count() == 0
    page.mouse.move(5, 5)
    assert page.locator("img.hover-image").count() == 0


def test_the_249_line_cube_renders_every_card_in_each_view_and_grouping(page):
    _show_cube(page, CUBE1)
    for view, row in (("columns", ".col-row"), ("images", ".grid-card"), ("table", ".list-table-row")):
        _view(page, view)
        for group in ("color", "type", "mv", "rarity", "status"):
            page.locator("#group").select_option(group)
            assert page.locator(f"{row}.line").count() == 249, (view, group)


def test_nothing_edits_the_cube_until_edit_is_pressed(page):
    edits = "#add-card, .qty-btn, .printing-btn, .cut-btn"
    assert page.locator(edits).count() == 0
    modal = _open_card(page, "bolt")
    assert modal.locator(edits).count() == 0
    assert "card page" in modal.locator(".modal-links").inner_text().lower()
    assert "M10 #1" in modal.locator(".cube-modal-info").inner_text()
    page.keyboard.press("Escape")
    _view(page, "table")
    assert page.locator(edits).count() == 0


def test_edit_turns_the_columns_into_an_editable_table_and_done_returns(page):
    _edit(page)
    assert page.locator(".list-table").count() == 1
    assert page.locator("#edit-btn").inner_text() == "Done"
    assert page.locator("#add-card").get_attribute("placeholder") == "Add a card to the list…"
    look = """e => { const s = getComputedStyle(e);
        return [s.height, s.borderTop, s.borderRadius, s.backgroundColor, s.font].join(); }"""
    assert page.locator("#add-card").evaluate(look) == page.locator("#cube-search").evaluate(look)
    assert page.locator('tr[data-oracle-id="bolt"] .printing-btn').inner_text() == "M10 #1 ▾"

    page.locator('tr[data-oracle-id="bolt"] .qty-plus').click()
    page.wait_for_function("document.querySelector('#edit-btn') !== null")
    page.wait_for_selector('tr[data-oracle-id="snap"] .cut-btn')
    page.locator('tr[data-oracle-id="snap"] .cut-btn').click()
    page.wait_for_selector(".list-table")
    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 3, "printing_id": "p-bolt"}),
                    ("/api/cubes/7/lines/snap", {"qty": 0})]

    _edit(page)

    assert page.locator(".card-columns").count() == 1
    assert page.locator("#add-card, .qty-btn, .printing-btn, .cut-btn").count() == 0


def test_the_card_modal_in_edit_mode_adds_the_stepper_picker_and_cut(page):
    _edit(page)
    page.locator('tr[data-oracle-id="bolt"] .col-type').click()
    modal = page.locator(".card-modal-overlay.active")

    assert modal.locator(".qty-btn").count() == 2 and modal.locator(".printing-btn").count() == 1
    assert modal.locator(".cut-btn").inner_text() == "Cut"
    modal.locator(".cut-btn").click()
    page.wait_for_function("document.querySelector('#edit-btn') !== null")
    page.wait_for_selector(".list-table")

    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 0})]


def test_basic_lands_are_one_collapsed_row_that_expands_on_request(page):
    toggle = page.locator(".basics-toggle")
    assert toggle.inner_text() == "Basic lands (142)"
    assert page.locator('.line[data-oracle-id="swamp"]').count() == 0

    toggle.click()

    assert page.locator('.line[data-oracle-id="swamp"]').count() == 1
    assert page.locator('.card-column[data-column="L"] .basics .line[data-oracle-id="swamp"]').count() == 1


def test_the_chosen_view_and_sort_survive_a_reload(page):
    _view(page, "images")
    page.locator("#sort").select_option("price")
    page.locator("#group").select_option("rarity")

    page.reload()
    page.wait_for_selector(".grid-card")

    assert page.locator("#sort").input_value() == "price"
    assert page.locator("#group").input_value() == "rarity"
    assert page.locator('#cube-view [data-value="images"].active').count() == 1


@pytest.mark.parametrize("view", ["columns", "images", "table"])
def test_each_view_fits_a_narrow_viewport_with_the_basics_open(page, view):
    _narrow(page)
    _view(page, view)
    if view == "columns":
        page.locator('[data-section="L"]').click()
    page.locator(".basics-toggle").click()

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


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
    page.wait_for_selector(".line")


def _line(base, **changes):
    return {**next(x for x in CUBE["lines"] if x["oracle_id"] == base), **changes}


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


def test_a_set_pages_link_opens_new_cube_on_that_sets_rule(browser):
    ctx, p = _cubes_page(browser)
    p.goto("https://cube.test/cubes?set=isd")

    assert p.locator("#cube-modal.active").is_visible()
    assert p.locator("#nc-mode-rule").is_checked()
    assert p.input_value("#nc-set") == "isd"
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
    _edit(page)
    page.locator("#add-card").fill("Light")
    page.locator('#add-card-list .ac-item[data-key="bolt"]').click()
    page.wait_for_selector("#add-card-list", state="hidden")

    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 3, "printing_id": "p-bolt"})]


def test_picking_an_unlisted_card_from_the_autocomplete_adds_it_with_one(page):
    _edit(page)
    page.locator("#add-card").fill("Light")
    page.locator('#add-card-list .ac-item[data-key="light"]').click()
    page.wait_for_selector("#add-card-list", state="hidden")

    assert PUTS == [("/api/cubes/7/lines/light", {"qty": 1, "printing_id": None})]


def test_plus_sets_the_quantity_one_higher(page):
    _edit(page)
    page.locator('.line[data-oracle-id="snap"] .qty-plus').click()
    page.wait_for_selector(".line")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 2, "printing_id": "p-snap-b"})]


def test_minus_at_one_cuts_the_line_and_the_row_is_gone_after_the_reread(page):
    STATE["after"] = _without("snap")
    _edit(page)
    page.locator('.line[data-oracle-id="snap"] .qty-minus').click()
    page.wait_for_selector('.line[data-oracle-id="snap"]', state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 0})]


def test_minus_above_one_lowers_the_quantity_from_the_images_view(page):
    _view(page, "images")
    _edit(page)
    page.locator('.grid-card[data-key="l:bolt"]').click()
    page.locator(".card-modal-overlay .qty-minus").click()
    page.wait_for_selector(".card-modal-overlay .qty-count")

    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 1, "printing_id": "p-bolt"})]


def test_choosing_a_printing_sends_it_and_no_preference_sends_null(page):
    _edit(page)
    page.locator('.line[data-oracle-id="snap"] .printing-btn').click()
    page.wait_for_selector("#swap-modal.active .swap-option")
    assert page.locator(".swap-option .swap-set").all_inner_texts()[0] == "No preference"
    page.locator('.swap-option[data-pid="p-snap-a"]').click()
    page.wait_for_selector("#swap-modal.active", state="detached")
    page.locator('.line[data-oracle-id="snap"] .printing-btn').click()
    page.locator('.swap-option[data-pid=""]').click()
    page.wait_for_selector("#swap-modal.active", state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 1, "printing_id": "p-snap-a"}),
                    ("/api/cubes/7/lines/snap", {"qty": 1, "printing_id": None})]


def test_the_paste_dialog_names_every_unmatched_line_and_leaves_the_list_alone(page):
    REFUSE["/api/cubes/7/paste"] = (400, {"error": "Some lines could not be resolved",
                                          "details": ["Line 1: card not found: Nope One",
                                                      "Line 3: card not found: Nope Two"]})
    _more(page, "paste-btn")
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
    _more(page, "build-btn")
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


def test_the_history_tab_lists_the_change_log_newest_first(page):
    assert page.locator(".change-entry").first.is_hidden()

    _more(page, "history-btn")

    assert page.locator('[role="tab"][aria-selected="true"]').inner_text() == "History"
    assert page.locator("#cube-cards").is_hidden()
    entries = page.locator(".change-entry").all_inner_texts()
    assert len(entries) == 3
    assert [e.split()[0] for e in entries] == ["cut", "changed", "added"]
    assert "Llanowar Elves" in entries[0] and "1 → —" in entries[0] and "2026-12-03" in entries[0]
    assert "1 → 2" in entries[1] and "— → p-bolt" in entries[1]
    assert "— → 1" in entries[2]


def test_the_edit_controls_fit_a_narrow_viewport(page):
    _narrow(page)
    _edit(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_renaming_sends_the_name_and_description_and_the_new_name_shows_on_both_pages(page):
    renamed = {**CUBE, "name": "New Name"}
    WRITE_REPLY["reply"] = (200, renamed)
    _more(page, "rename-btn")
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
    _more(page, "rename-btn")
    assert page.locator("#rename-location").input_value() == ""
    page.locator("#rename-location").fill("  shelf 2, left side ")
    STATE["cube"] = stored

    page.locator("#rename-save").click()
    page.wait_for_selector("#cube-location")

    assert POSTS == [("PUT", "/api/cubes/7", {
        "name": "Test Cube", "description": "d", "storage_location": "shelf 2, left side"})]
    assert page.locator("#cube-location").inner_text() == "Kept in shelf 2, left side"
    _more(page, "rename-btn")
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
    _more(page, "rename-btn")
    page.locator("#rename-name").fill("X")

    page.locator("#rename-save").click()
    page.wait_for_function("document.querySelector('#rename-error').innerText !== ''")

    assert page.locator("#rename-error").inner_text() == "cube 'X' already exists"
    assert page.locator("#rename-modal.active").count() == 1
    assert page.locator("#cube-head h2").inner_text() == "Test Cube"


def test_deleting_with_detach_packs_sends_it_and_lands_on_the_cubes_page(page):
    WRITE_REPLY["reply"] = (200, {"deleted": 7})
    _more(page, "delete-btn")
    assert "Pack A" in page.locator("#delete-packs-list").inner_text()

    page.locator("#delete-confirm").click()
    page.wait_for_url("**/cubes")

    assert POSTS == [("DELETE", "/api/cubes/7?packs=detach", None)]


def test_deleting_with_delete_packs_sends_delete(page):
    WRITE_REPLY["reply"] = (200, {"deleted": 7})
    _more(page, "delete-btn")
    page.locator('input[name="del-packs"][value="delete"]').check()

    page.locator("#delete-confirm").click()
    page.wait_for_url("**/cubes")

    assert POSTS == [("DELETE", "/api/cubes/7?packs=delete", None)]


def test_cancelling_the_delete_sends_nothing(page):
    _more(page, "delete-btn")
    page.locator("#delete-modal [data-close]").click()

    assert page.locator("#delete-modal.active").count() == 0
    assert POSTS == []
    assert page.url.endswith("/cubes/7")


def test_the_header_and_open_modals_fit_a_narrow_viewport(page):
    _narrow(page)
    fits = "document.documentElement.scrollWidth <= window.innerWidth"
    _more(page, "rename-btn")
    assert page.evaluate(fits)
    page.locator("#rename-modal [data-close]").click()
    _more(page, "delete-btn")
    assert page.evaluate(fits)
    page.locator("#delete-modal [data-close]").click()
    _more(page, "build-btn")
    assert page.evaluate(fits)
    page.locator("#build-cancel").click()
    _more(page, "paste-btn")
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
    page.locator('[data-tab="packs"]').click()
    tile = page.locator(".pack-tile")

    assert tile.count() == 1
    assert tile.locator("a").get_attribute("href") == "/decks/3"
    assert tile.locator("a").inner_text() == "Pack A"
    assert "15 cards" in tile.inner_text()
    assert tile.locator(".ms-u").count() == 1 and tile.locator(".ms-r").count() == 1


def test_the_pack_tiles_fit_a_narrow_viewport(page):
    _narrow(page)
    page.locator('[data-tab="packs"]').click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_new_pack_creates_a_deck_makes_it_a_pack_and_opens_it(page):
    _more(page, "add-pack-btn")
    page.locator("#new-pack-name").fill("Pack B")
    page.locator("#new-pack").click()
    page.wait_for_url("**/decks/9")

    assert POSTS == [("/api/decks", {"name": "Pack B"}),
                     ("/api/cubes/7/add-packs", {"deck_ids": [9]})]


def test_a_refused_new_pack_deletes_the_deck_and_shows_the_refusal(page):
    REFUSE["/api/cubes/7/add-packs"] = (400, {"error": "deck 9 is a pack of cube 'Other'"})
    _more(page, "add-pack-btn")
    page.locator("#new-pack-name").fill("Pack B")
    page.locator("#new-pack").click()
    page.wait_for_function("document.getElementById('pack-error').innerText.includes('is a pack of cube')")

    assert POSTS[-1] == ("/api/decks/9", "DELETE")
    assert page.url.endswith("/cubes/7")


def test_add_decks_lists_only_decks_that_are_no_cubes_pack_and_adds_the_chosen(page):
    _more(page, "add-pack-btn")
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
    page.locator('[data-tab="packs"]').click()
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
    page.fill("#cube-search", "no such card")
    page.locator("#cube-cards .empty-state-action").click()
    page.wait_for_selector("#cube-cards .line")
    assert page.input_value("#cube-search") == ""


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
        _edit(p)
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

    _edit(page)
    _add_a_copy(page)

    page.wait_for_selector("#edit-error:has-text('held by Other Cube')")
    assert [path for path, _ in POSTS] == ["/api/collection", "/api/cubes/7/hold"]


# ── The phone layout: 390x844, touch, nothing that hovers ──


@pytest.fixture
def phone(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.route("**/*", _fulfill)
    POSTS.clear()
    PUTS.clear()
    REFUSE.clear()
    STATE.pop("after", None)
    STATE["cube"] = CUBE1
    WRITE_REPLY["reply"] = (200, CUBE1)
    p.goto("https://cube.test/cubes/7")
    p.wait_for_selector(".col-row")
    assert p.evaluate("matchMedia('(hover: hover)').matches") is False
    yield p
    assert not errors, errors
    ctx.close()


_INSIDE = "const inside = el => { const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; };"


def _shown(page):
    return page.locator(".col-row").evaluate_all("els => els.map(e => e.dataset.cardName)")


def _of_colour(colour):
    return {line["name"] for line in CUBE1["lines"]
            if line["colors"] == [colour] and "Land" not in line["type_line"]}


def test_a_phones_first_screen_holds_the_controls_and_sixteen_cards_of_one_colour(phone):
    seen = phone.evaluate("() => {" + _INSIDE + """
        return {chrome: ['#cube-head', '.completion', '#cube-toolbar', '.section-chips']
                    .every(s => inside(document.querySelector(s))),
                rows: [...document.querySelectorAll('.col-row')].filter(inside).length}; }""")

    assert seen["chrome"]
    assert seen["rows"] >= 16, seen
    assert set(_shown(phone)) == _of_colour("W")
    assert _fits(phone)


def test_the_phone_header_holds_name_and_controls_on_one_line_and_a_short_fact_line(phone):
    assert phone.locator(".cube-fact").inner_text() == "Set cube · ISD · 2/2/1/1 · 249 cards · $199.21"
    _show_cube(phone, CUBE, ready=".col-row")
    assert phone.locator(".cube-fact").inner_text() == "Cube · 5 cards · $1,234.50"
    controls = phone.locator(".cube-actions .action-btn")
    assert [t.strip() for t in controls.all_inner_texts()] == ["Buy 2", "Edit", "⋯"]
    name = phone.locator("#cube-head h2").bounding_box()
    for box in (c.bounding_box() for c in controls.all()):
        assert box["y"] < name["y"] + name["height"] / 2 < box["y"] + box["height"]
        assert box["x"] >= name["x"] + name["width"]


def test_the_phone_toolbar_is_search_filters_and_view_and_stays_in_view(phone):
    assert phone.locator("#cube-toolbar :is(input, button):visible").evaluate_all(
        "els => els.map(e => e.placeholder || e.innerText.trim())") == [
            "Search this cube", "Filters", "Columns ▾"]

    phone.evaluate("window.scrollTo(0, 2000)")

    assert phone.evaluate("window.scrollY") > 500
    assert 0 <= phone.locator("#cube-toolbar").bounding_box()["y"] < 5


def _swipe(page, dx, dy=0):
    page.evaluate("""([dx, dy]) => {
        const el = document.querySelector('.col-row');
        const at = (x, y) => new Touch({identifier: 1, target: el, clientX: x, clientY: y});
        const send = (type, touches, changed) => el.dispatchEvent(
            new TouchEvent(type, {bubbles: true, touches, changedTouches: changed}));
        send('touchstart', [at(200, 500)], [at(200, 500)]);
        send('touchend', [], [at(200 + dx, 500 + dy)]);
    }""", [dx, dy])


def _words(locator):
    """Each element's text on one line: a chip's label and count are separate boxes."""
    return [" ".join(t.split()) for t in locator.all_inner_texts()]


def _section(page):
    return _words(page.locator('.section-chips [aria-pressed="true"]'))[0]


def test_chips_and_swipes_show_one_colour_at_a_time(phone):
    chips = _words(phone.locator(".section-chips .chip"))
    assert [c.rsplit(" ", 1)[0] for c in chips] == [
        "White", "Blue", "Black", "Red", "Green", "Multicolour", "Colourless", "Lands"]
    assert sum(int(c.rsplit(" ", 1)[1]) for c in chips) == 249
    assert chips[0] == f"White {len(_of_colour('W'))}"

    phone.locator('[data-section="U"]').tap()
    assert set(_shown(phone)) == _of_colour("U")
    assert {r["height"] for r in (e.bounding_box() for e in phone.locator(".col-row").all())} == {34}

    phone.locator('[data-section="W"]').tap()
    _swipe(phone, -40)
    _swipe(phone, -80, 120)
    assert _section(phone).startswith("White")
    _swipe(phone, -80)
    assert _section(phone).startswith("Blue")
    _swipe(phone, 80)
    assert _section(phone).startswith("White")
    _swipe(phone, 80)
    assert _section(phone).startswith("White")


def test_tapping_a_row_raises_the_card_sheet_from_the_bottom(phone):
    line = next(x for x in CUBE1["lines"] if x["colors"] == ["W"] and x["held_on_order"])
    phone.locator(f'.col-row[data-card-name="{line["name"]}"] .card-name').tap()
    sheet = phone.locator(".card-modal-overlay.active .card-modal")

    box = sheet.bounding_box()
    assert (box["x"], box["width"], box["y"] + box["height"]) == (0, 390, 844)
    assert sheet.locator(".card-flip-front img").get_attribute("src") == line["image_uri"]
    text = sheet.inner_text()
    for said in (line["type_line"], line["rarity"].capitalize(), line["set_code"].upper(),
                 line["collector_number"], f"${line['price']:,.2f}", f"{line['qty']} of {line['qty']} on order",
                 "Quantity", "Printing"):
        assert said in text, said
    assert sheet.locator(".modal-links a", has_text="Card page").count() == 1
    assert sheet.locator(".qty-btn, .printing-btn, .cut-btn").count() == 0
    assert _fits(phone)


def test_in_edit_mode_the_card_sheet_holds_the_stepper_printing_and_cut(phone):
    _show_cube(phone, CUBE, ready=".col-row")
    STATE["after"] = _without("birds")
    _edit(phone)

    assert phone.locator("#cube-toolbar + #edit-bar #add-card").is_visible()
    assert phone.locator("#cube-cards").get_attribute("data-view") == "columns"
    assert phone.locator("#cube-cards :is(.qty-btn, .printing-btn, .cut-btn)").count() == 0

    STATE["after"] = CUBE
    phone.locator('.line[data-oracle-id="snap"]').tap()
    sheet = phone.locator(".card-modal-overlay.active")
    assert sheet.locator(".cut-btn").evaluate("e => getComputedStyle(e).color") == "rgb(233, 69, 96)"
    sheet.locator(".qty-plus").tap()
    sheet.locator(".printing-btn").tap()
    phone.locator("#swap-modal.active .swap-option").first.wait_for()
    phone.locator("#btn-cancel-swap").tap()
    STATE["after"] = _without("snap")
    sheet.locator(".cut-btn").tap()
    phone.wait_for_selector(".card-modal-overlay.active", state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 2, "printing_id": "p-snap-b"}),
                    ("/api/cubes/7/lines/snap", {"qty": 0})]


def test_the_filters_sheet_counts_what_it_would_show_then_applies_and_resets(phone):
    ordered = [x for x in CUBE1["lines"] if x["held_on_order"]]
    phone.locator("#filters-btn").tap()
    sheet = phone.locator(".filter-sheet")
    assert [h.lower() for h in sheet.locator("h4").all_inner_texts()] == [
        "status", "colour", "group by", "sort by"]
    assert _words(sheet.locator('[data-group="status"] .chip'))[0] == "All 249"
    show = sheet.locator('[data-act="show"]')
    assert show.inner_text() == "Show 249 cards"

    sheet.locator('[data-group="status"] [data-value="on-order"]').tap()
    assert show.inner_text() == f"Show {len(ordered)} cards"
    sheet.locator('[data-group="group"] [data-value="type"]').tap()
    sheet.locator('[data-group="pips"] [data-value="W"]').tap()
    assert show.inner_text() == f"Show {sum(x['colors'] == ['W'] for x in ordered)} cards"
    sheet.locator('[data-group="pips"] [data-value="W"]').tap()
    show.tap()

    assert phone.locator(".filter-sheet").count() == 0
    assert phone.url.endswith("?status=on-order")
    assert _words(phone.locator(".section-chips .chip"))[0].startswith("Creatures")

    phone.locator("#filters-btn").tap()
    phone.locator('.filter-sheet [data-act="reset"]').tap()
    assert _words(phone.locator('.filter-sheet [data-group="status"] [aria-pressed="true"]')) == ["All 249"]
    assert phone.locator('.filter-sheet [data-group="group"] [aria-pressed="true"]').inner_text() == "Colour"
    phone.locator('.filter-sheet [data-act="show"]').tap()

    assert phone.url.endswith("/cubes/7")
    assert _words(phone.locator(".section-chips .chip"))[0] == f"White {len(_of_colour('W'))}"


def _white(by):
    lines = [x for x in CUBE1["lines"] if x["name"] in _of_colour("W")]
    return [x["name"] for x in sorted(lines, key=by)]


def _show_with(page, *chips):
    page.locator("#filters-btn").tap()
    for chip in chips:
        page.locator(f".filter-sheet {chip}").tap()
    page.locator('.filter-sheet [data-act="show"]').tap()


def test_the_sheets_colour_and_sort_reach_the_rows_and_reset_undoes_both(phone):
    _view(phone, "table")
    rows = phone.locator(".list-table-row.line")
    names = lambda: rows.evaluate_all("els => els.map(e => e.dataset.cardName)")
    group = '[data-group="group"] [data-value="color"]'

    _show_with(phone, group, '[data-group="pips"] [data-value="W"]', '[data-group="sort"] [data-value="name"]')
    assert names() == _white(lambda x: x["name"])

    _show_with(phone, '[data-act="reset"]', group, '[data-group="pips"] [data-value="W"]')
    assert names() == _white(lambda x: (x["cmc"], x["name"]))

    _show_with(phone, '[data-act="reset"]')
    assert rows.count() == 249


@pytest.mark.parametrize("chip", ['[data-group="sort"] [data-value="mv"]', '[data-act="reset"]'],
                         ids=["mana value", "reset"])
def test_the_sheet_takes_the_order_back_from_a_table_header(phone, chip):
    _view(phone, "table")
    first = lambda: phone.locator(".list-table-row.line").first.get_attribute("data-card-name")
    by_mana_value = first()
    phone.locator('.list-table th[data-sort="name"]').tap()
    by_name = first()
    assert by_name != by_mana_value

    _show_with(phone)
    assert first() == by_name

    _show_with(phone, chip)
    assert first() == by_mana_value


def test_the_sheets_close_button_stays_in_view_when_the_sheet_is_scrolled(phone):
    _show_cube(phone, CUBE, ready=".col-row")
    _edit(phone)
    phone.set_viewport_size({"width": 390, "height": 480})
    phone.locator('.line[data-oracle-id="snap"]').tap()
    sheet = phone.locator(".card-modal")

    assert sheet.evaluate("e => (e.scrollTop = e.scrollHeight, e.scrollTop)") > 60

    box, close = sheet.bounding_box(), phone.locator(".card-modal-close").bounding_box()
    assert box["y"] <= close["y"] and close["y"] + close["height"] <= box["y"] + box["height"]
    phone.locator(".card-modal-close").tap()
    assert phone.locator(".card-modal-overlay.active").count() == 0


def test_turning_the_phone_while_editing_shows_the_table_wide_and_the_columns_narrow(phone):
    _show_cube(phone, CUBE, ready=".col-row")
    _edit(phone)
    cards = phone.locator("#cube-cards")
    assert cards.get_attribute("data-view") == "columns"

    phone.set_viewport_size({"width": 844, "height": 390})
    phone.wait_for_selector(".list-table .qty-btn")

    phone.set_viewport_size({"width": 390, "height": 844})
    phone.wait_for_selector('#cube-cards[data-view="columns"] .section-chips')
    assert cards.locator(".qty-btn").count() == 0
    phone.locator('.line[data-oracle-id="snap"]').tap()
    assert phone.locator(".card-modal-overlay .qty-btn").count() == 2


def test_phone_images_are_three_across_and_the_table_keeps_four_columns(phone):
    _view(phone, "images")
    tops = phone.locator('[data-grid="0"] .grid-card').evaluate_all("els => els.map(e => e.offsetTop)")
    assert tops.count(tops[0]) == 3 and len(tops) > 3
    assert phone.locator(".grid-card .qty-chip").count() == 249
    held_apart = {x["name"] for x in CUBE1["lines"]
                  if x["held_on_order"] or x["name"] in REPRINTS or x["counts"]["short"]}
    assert set(phone.locator(".grid-card:has(.status-chip)").evaluate_all(
        "els => els.map(e => e.dataset.cardName)")) == held_apart
    assert _fits(phone)

    _view(phone, "table")
    assert phone.locator(".list-table th").all_inner_texts() == ["Qty", "Name", "Cost", "Status"]
    assert phone.locator(".list-table-wrap").evaluate("e => e.scrollWidth <= e.clientWidth")
    assert _fits(phone)


def _short_targets(page, scope, selector, floor):
    return page.locator(scope).locator(selector).evaluate_all(
        """(els, floor) => els.filter(e => e.getClientRects().length && e.type !== 'checkbox' && e.type !== 'radio')
            .filter(e => e.getBoundingClientRect().height < floor - 0.1)
            .map(e => [e.outerHTML.slice(0, 90), e.getBoundingClientRect().height])""", floor)


def test_everything_to_tap_on_a_phone_is_tall_enough(phone):
    controls = "button, a, input, select"
    _show_cube(phone, CUBE, ready=".col-row")

    def check(state):
        assert _short_targets(phone, "body", controls, 34) == [], state
        assert _fits(phone), state

    check("columns")
    phone.locator('[data-section="L"]').tap()
    phone.locator(".basics-toggle").tap()
    check("lands with the basics open")
    for menu in ("buy", "more", "phone-view"):
        phone.locator(f"#{menu}-btn").tap()
        check(menu)
        phone.locator(f"#{menu}-btn").tap()
    for view in ("images", "table"):
        _view(phone, view)
        check(view)
    _view(phone, "columns")
    _edit(phone)
    check("edit mode")

    phone.locator('[data-section="U"]').tap()
    phone.locator(".col-row").first.tap()
    assert _short_targets(phone, ".card-modal-overlay", "button, a, select", 42) == []
    check("card sheet")
    phone.locator(".card-modal-close").tap()

    phone.locator("#filters-btn").tap()
    assert _short_targets(phone, ".filter-sheet", ".chip", 34) == []
    assert _short_targets(phone, ".filter-sheet", ".sheet-actions button", 42) == []
    check("filters sheet")
