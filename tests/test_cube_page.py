"""The cube page: its header, search, three views, editing mode, Assign, Release and Buy missing.

Tier 1 -- the real `cube.html` / `cube.js` in Chromium with `/api/cubes/7`
answered by `page.route`, as `test_set_page.py` does.

To run: uv run pytest tests/test_cube_page.py -v
"""

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.schema import init_db
from mtg_collector.search.compiler import _IS_FLAG_MAP
from tests.live_server import serving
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


#: "set number" -> what the cube's read says of that printing beyond its line's own fields.
WHOLE = {}


def _with_printings(cube):
    """The cube as the page's route answers it: ``printings`` with it, each with its copies."""
    printings = {}

    def printing(entry, set_code, number, printing_id):
        shown = (set_code, number) == (entry["set_code"], entry["collector_number"])
        return printings.setdefault((entry["oracle_id"], set_code, number), {
            "set_name": "Magic 2010", "finishes": '["nonfoil"]', "tcg_price": entry.get("price") if shown else None,
            "ck_price": None, "oracle_id": entry["oracle_id"], "printing_id": printing_id,
            **{k: entry.get(k) for k in ("name", "type_line", "mana_cost", "image_uri", "rarity", "layout")},
            "set_code": set_code, "collector_number": number, "copies": [], **WHOLE.get(f"{set_code} {number}", {})})

    def add(entry, copy, kind):
        ordered, at = kind in ("held_on_order", "on_order"), copy.get("holder")
        place = (at["kind"], at["id"], at["name"]) if at else ("cube", 7, cube["name"]) if kind.startswith("held") else None
        printing(entry, copy.get("set_code", entry["set_code"]), copy.get("collector_number", entry["collector_number"]),
                 copy["printing_id"])["copies"].append({
                     "id": copy["copy_id"], "printing_id": copy["printing_id"], "finish": copy["finish"],
                     "condition": "Near Mint", "status": "ordered" if ordered else "owned",
                     "order_id": copy.get("order_id"), "landed_at": None if ordered else "2026-01-02", "source": None,
                     "allowed_statuses": [], "status_allows_delete": False, "status_history": [],
                     **({f"{place[0]}_id": place[1], f"{place[0]}_name": place[2]} if place else {})})

    for line in cube["lines"]:
        for kind in ("held", "held_on_order", "on_order", "free", "elsewhere"):
            for copy in line.get(kind, []):
                add(line, copy, kind)
        if line.get("set_code"):
            printing(line, line["set_code"], line["collector_number"], line["printing_id"] or f"p-{line['oracle_id']}")
    for copy in cube["not_on_list"]:
        add(copy, copy, "held")
    return {**cube, "printings": list(printings.values())}


#: What the card modal reads beside the cube.
MODAL_READS = {"/api/wishlist": [], "/api/settings": {"price_sources": "tcg,ck"}}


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
    if path in MODAL_READS or path.startswith("/api/price-history/"):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(MODAL_READS.get(path, {})))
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
        route.fulfill(status=200, content_type="application/json", body=json.dumps(_with_printings(STATE["cube"])))
        return
    if path == "/api/cubes":
        cube = STATE["cube"]
        row = {k: v for k, v in cube.items() if k != "lines"}
        row.update(card_count=sum(line["qty"] for line in cube["lines"]),
                   held=sum(line["counts"]["held"] for line in cube["lines"]),
                   on_order=sum(line["counts"]["held_on_order"] for line in cube["lines"]),
                   to_buy=sum(line["counts"]["to_buy"] for line in cube["lines"]))
        route.fulfill(status=200, content_type="application/json", body=json.dumps([row]))
        return
    file = (STATIC / "cube.html" if path.startswith("/cubes/")
            else STATIC / "lists.html" if path == "/cubes" else None)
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
    WHOLE.clear()
    STATE.pop("after", None)
    STATE["cube"] = CUBE
    WRITE_REPLY["reply"] = (200, CUBE)
    p.goto("https://cube.test/cubes/7")
    p.wait_for_selector(".line")
    yield p
    assert not errors, errors
    ctx.close()


def _row(oracle_id):
    return f'.line[data-key="l:{oracle_id}"]'


def _more(page, item):
    page.locator("#more").click()
    page.get_by_role("menuitem", name=item, exact=True).click()


def _edit(page):
    if page.viewport_size["width"] < 600:
        page.locator("#more").click()
        page.get_by_role("menuitem", name=re.compile("^(Edit list|Done editing)$")).click()
    else:
        page.locator("#edit").click()


def _view(page, view):
    page.locator(f'#view [data-view="{view}"]').click()


def _choose(page, label):
    """A group or sort from the ⇅ menu."""
    page.locator("#viewmore").click()
    page.get_by_role("menuitemradio", name=label).last.click()


def _group(page, label):
    page.locator("#viewmore").click()
    page.get_by_role("menuitemradio", name=label).first.click()


def _open_card(page, oracle_id):
    page.locator(f"{_row(oracle_id)} .nm").click()
    page.wait_for_selector(".cmodal .here")
    return page.locator(".cmodal .sheet")


def _rows(sheet, group="here"):
    """The card modal's rows, of the cube or of your other copies: printing, standing, then the button."""
    return [[row.locator(".pr").inner_text(), row.locator(".where").inner_text(),
             *row.locator("button").all_inner_texts()] for row in sheet.locator(f".{group} .copyline").all()]


def _stats(sheet):
    return " ".join(sheet.locator(".here .stats").inner_text().split())


def _search(page, text):
    page.locator("#q").fill(text)


def _narrow(page):
    resize(page, 390, 844)


def _show_cube(page, cube, ready=".line"):
    STATE["cube"] = cube
    page.reload()
    page.wait_for_selector(ready)


def _names(page):
    """The card names on screen, in order."""
    return page.locator(".line").evaluate_all("""els => els.map(e => (e.querySelector('.face')
        || e.querySelector('.nm')).textContent)""")


def _front(name):
    return name.split(" // ")[0]


def _free(copy_id, printing_id, cn):
    return {"copy_id": copy_id, "printing_id": printing_id, "finish": "nonfoil",
            "set_code": "isd", "collector_number": cn}


#: Three short lines: one with the listed printing free, one with only another, one with none.
def _short_cube():
    free = {"snap": [_free(11, "p-snap-other", "900"), _free(12, "p-snap", "78")],
            "bears": [_free(13, "p-bears-other", "901")]}
    return [{**_show(o, name, "Creature", 2, "{1}{U}", ["U"], "rare", 1.0), "qty": 1,
             "printing_id": f"p-{o}", "held": [], "held_on_order": [], "on_order": [],
             "elsewhere": [], "free": free.get(o, []),
             "counts": {**COUNTS, "free": len(free.get(o, [])), "short": 1}}
            for o, name in (("snap", "Snapcaster Mage"), ("bears", "Grizzly Bears"),
                            ("birds", "Birds of Paradise"))]


def test_a_refused_assign_is_said_in_the_sheet_and_changes_nothing(page):
    _show_cube(page, {**CUBE, "lines": _short_cube(), "not_on_list": []})
    STATE["after"] = STATE["cube"]
    REFUSE["/api/cubes/7/swap"] = (400, {"error": "copy 12 is not free"})
    page.get_by_role("button", name="Assign them…").click()
    page.locator(".sheet #confirm").click()
    page.locator(".sheet .err").filter(has_text="copy 12 is not free").wait_for()
    assert page.locator("#fillnote").is_visible()


def test_a_card_with_no_printing_opens_the_modal_without_a_set_or_its_page(page):
    bare = _line("bolt", set_code=None, collector_number=None, printing_id=None,
                 rarity=None, image_uri=None, price=None, layout=None)
    _load(page, [bare, _line("snap")])

    sheet = _open_card(page, "bolt")

    assert sheet.locator("h2").first.inner_text() == "Lightning Bolt"
    assert "Instant" in sheet.inner_text()
    assert _rows(sheet) == [["Any", "Missing", "Buy ▾"]] * 2
    of_a_printing = sheet.locator('a[href^="/card/"], .pset, .setmark, .prices, [data-act="add-one"]')
    assert of_a_printing.count() == 0

    page.keyboard.press("Escape")
    sheet = _open_card(page, "snap")
    assert sheet.locator('a[href="/card/m10/1"]').count() == 1
    assert sheet.locator('.pset, .prices, [data-act="add-one"]').count() == 3


def test_the_modal_with_no_place_reads_the_card_and_lists_every_copy(swap_db, browser):
    with _swapping(swap_db, browser, DESKTOP) as (page, ids, _, writes):
        held = []
        page.route("**/api/card/page?*", lambda route: held.append(route))
        page.evaluate("DD.card.modal({ name: 'Parallel Lives', set_code: 'isd', cn: '3', set: 'ISD' }, null)")
        sheet = page.locator(".cmodal .sheet")
        page.wait_for_timeout(100)
        expect(sheet.locator(".cardsheet")).to_have_count(0)

        held[0].continue_()

        expect(sheet.locator(".ctitle h2")).to_have_text("Parallel Lives")
        expect(sheet.locator(".copyline[data-c]")).to_have_count(len(ids["lives"]))
        assert sheet.locator(".sect-head h2").first.inner_text() == "Your copies"
        assert sheet.locator(".copyline button, .placebar").count() == 0
        assert sorted(r[0] for r in _rows(sheet, "rest")) == ["FDN 3", "ISD 3"] and writes == []


def test_a_line_with_copies_in_the_mail_says_so_and_is_not_filed_as_held(page):
    birds = {**CUBE["lines"][2], "held": [], "counts": {**COUNTS, "free": 0, "short": 0,
                                                        "held_on_order": 1},
             "held_on_order": [{"copy_id": 31, "printing_id": "p-birds", "finish": "nonfoil",
                                "set_code": "m10", "collector_number": "1", "pack_id": None}]}
    _load(page, [*CUBE["lines"][:2], birds])

    assert page.locator(f"{_row('birds')}.st-ordered").count() == 1
    assert _rows(_open_card(page, "birds")) == [["M10 1", "On order", "Release"]]


def test_the_sheet_links_each_copy_on_order_to_its_order(page):
    def copy(copy_id, order_id):
        return {"copy_id": copy_id, "printing_id": "p-birds", "finish": "nonfoil", "order_id": order_id,
                "set_code": "m10", "collector_number": "1"}

    birds = _line("birds", qty=3, held=[], held_on_order=[copy(31, 116)], on_order=[copy(32, 116), copy(33, 118)],
                  counts={**COUNTS, "free": 0, "short": 2, "held_on_order": 1, "on_order": 2})
    _load(page, [birds])
    sheet = _open_card(page, "birds")

    # Only the copy the cube holds can be released.
    assert _rows(sheet) == [["M10 1", "On order · #116", "Release"], ["M10 1", "On order · #116"],
                             ["M10 1", "On order · #118"]]
    assert [a.get_attribute("href") for a in sheet.locator(".copyline a").all()] == [
        "/orders/116", "/orders/116", "/orders/118"]


@pytest.mark.parametrize("own_held", [False, True], ids=["only another printing", "both printings"])
def test_the_modal_opens_on_the_printing_held_and_a_copy_picked_shows_its_own(page, own_held):
    def copy(copy_id, printing_id, set_code, number):
        return {"copy_id": copy_id, "printing_id": printing_id, "finish": "nonfoil",
                "set_code": set_code, "collector_number": number}

    held = [copy(1, "p-fdn", "fdn", "632"), *([copy(2, "p-birds", "m10", "1")] if own_held else [])]
    WHOLE["fdn 632"] = {"set_name": "Foundations", "image_uri": "https://img.test/fdn.jpg", "tcg_price": 7.5}
    _load(page, [_line("birds", qty=len(held), held=held, free=[copy(3, "p-birds", "m10", "1")],
                       counts={**COUNTS, "free": 1, "short": 0, "held": len(held)})])
    sheet = _open_card(page, "birds")
    named, buy, art = sheet.locator(".pset"), sheet.locator('.side [data-act="buy"]'), sheet.locator(".side .frame img")
    if own_held:
        expect(named).to_have_text("Magic 2010")
        expect(buy).to_contain_text("$20.00")
        sheet.locator(".here .copyline", has_text="FDN 632").click()
    expect(named).to_have_text("Foundations")
    expect(buy).to_contain_text("$7.50")
    expect(art).to_have_attribute("src", "https://img.test/fdn.jpg")

    sheet.locator(".rest .copyline", has_text="M10 1").click()

    expect(named).to_have_text("Magic 2010")
    expect(buy).to_contain_text("$20.00")
    assert page.locator(".sheet").count() == 1


def test_escape_closes_the_copy_picked_and_then_the_modal(page):
    sheet = _open_card(page, "birds")
    sheet.locator(".here .copyline").click()
    expect(sheet.locator(".side .copypanel")).to_be_visible()

    page.keyboard.press("Escape")
    expect(sheet.locator(".copypanel")).to_have_count(0)
    assert sheet.count() == 1
    page.keyboard.press("Escape")
    expect(sheet).to_have_count(0)


def test_two_quick_taps_on_plus_ask_for_two_more(page):
    def answer(route):
        body = json.loads(route.request.post_data)
        PUTS.append(body)
        line = {**next(x for x in CUBE["lines"] if x["oracle_id"] == "bolt"), "qty": body["qty"]}
        STATE["cube"] = {**CUBE, "lines": [line]}
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("**/api/cubes/7/lines/bolt", answer)
    sheet = _open_card(page, "bolt")
    sheet.get_by_label("One more").evaluate("b => { b.click(); b.click(); }")

    expect(sheet.locator(".placebar .stepper .num")).to_have_text("4")
    assert [p["qty"] for p in PUTS] == [3, 4]
    assert sheet.get_by_label("One more").evaluate("b => b.isConnected")


def test_the_steppers_button_keeps_the_keyboard_through_a_write(page):
    STATE["after"] = CUBE
    sheet = _open_card(page, "bolt")
    sheet.get_by_label("One more").focus()
    with page.expect_response(lambda r: r.url.endswith("/api/cubes/7") and r.request.method == "GET"):
        page.keyboard.press("Enter")
    page.wait_for_timeout(200)
    expect(sheet.get_by_label("One more")).to_be_focused()


def test_a_long_line_shows_eight_rows_until_asked(page):
    _view(page, "table")
    page.evaluate("document.querySelector('.basics')?.click()")
    page.locator(f"{_row('swamp')} .nm").first.click()
    sheet = page.locator(".cmodal .sheet")
    expect(sheet.locator(".here .copyline")).to_have_count(8)
    sheet.get_by_role("button", name="Show all 142").click()
    expect(sheet.locator(".here .copyline")).to_have_count(142)


def test_buying_and_wanting_from_the_modal(page):
    sheet = _open_card(page, "bolt")
    sheet.locator(".here .ghost").first.get_by_role("button", name="Buy").click()
    with page.context.expect_page() as popup:
        page.get_by_role("menuitem", name="TCGplayer").click()
    assert popup.value.url == "https://www.tcgplayer.com/search/magic/product?q=Lightning%20Bolt"

    asked = []
    page.route("**/api/wishlist", lambda route: (asked.append(json.loads(route.request.post_data)),
                                                  route.fulfill(status=200, content_type="application/json", body="{}")))
    sheet.get_by_role("button", name="Want", exact=True).click()
    page.locator(".toast", has_text="Added to your wishlist").wait_for()
    assert asked == [{"name": "Lightning Bolt", "set_code": "m10", "collector_number": "1"}]


def test_the_modal_opens_whole_and_reads_nothing_more_of_the_card(page):
    WHOLE["m10 1"] = {"power": "0", "toughness": "1", "keywords": ["Flying"], "artist": "Marcelo Vignali",
                      "flavor_text": "Long before."}
    _load(page, [_line("birds", oracle_text="Flying", held=[
        {"copy_id": 31, "printing_id": "p-birds", "finish": "nonfoil", "pack_id": None,
         "set_code": "m10", "collector_number": "1"}])])
    asked = []
    page.on("request", lambda r: asked.append(urlparse(r.url).path))
    page.locator(f"{_row('birds')} .nm").click()
    page.locator(".sheet .cardsheet").wait_for()
    first = page.locator(".sheet").text_content()
    for part in ("0/1", "Flying", "Long before.", "Marcelo Vignali", "Magic 2010", "non-foil", "In Test Cube", "Release"):
        assert part in first, part
    page.wait_for_timeout(300)
    # The chart, the stores it draws and the wishlist's button; nothing of the card.
    assert {path for path in asked if path.startswith("/api/")} == {
        "/api/price-history/m10/1", "/api/settings", "/api/wishlist"}


def test_a_card_with_no_line_is_not_part_of_this_cube_and_offers_release(page):
    assert page.locator(".colcards h2", has_text="Not part of this cube").count() == 1
    page.locator(".stray").click()
    assert _stats(page.locator(".sheet")) == "not part of this cube"

    page.locator(".sheet").get_by_role("button", name="Release").click()
    page.wait_for_selector(".stray", state="detached")

    assert POSTS == [("/api/cubes/7/swap", {"swaps": [{"in": None, "out": 21}]})]
    assert page.locator(".sheet").count() == 0


def test_buy_missing_for_tcgplayer_lists_the_preferred_printings(page):
    with page.context.expect_page() as popup:
        page.locator("#buy").click()
        page.get_by_role("menuitem", name="TCGplayer").click()
    url = popup.value.url
    assert url.startswith("https://www.tcgplayer.com/massentry?productline=Magic&c=")
    assert url.endswith(quote("2 Lightning Bolt [M10]"))


def test_buy_missing_for_card_kingdom_copies_one_line_per_copy_wanted(page):
    page.evaluate("""() => {
        window.__copied = null; window.open = () => null;
        navigator.clipboard.writeText = async t => { window.__copied = t; };
    }""")
    page.locator("#buy").click()
    page.get_by_role("menuitem", name="Card Kingdom").click()
    page.wait_for_function("window.__copied !== null")

    assert page.evaluate("window.__copied") == "1 Lightning Bolt\n1 Lightning Bolt"


def test_compact_heads_each_colour_and_sub_groups_by_type_sorted_by_mana_value(page):
    _show_cube(page, CUBE1)

    heads = page.locator(".colcards h2").evaluate_all(
        "els => els.map(e => [e.childNodes[1].textContent, +e.querySelector('.num').textContent])")
    assert [name for name, _ in heads] == [
        "White", "Blue", "Black", "Red", "Green", "Multicolour", "Colourless", "Lands"]
    assert sum(n for _, n in heads) == 249
    white = page.locator(".cgroup", has=page.locator("#g-W"))
    assert [t.split(" · ")[0] for t in white.locator("h3").all_inner_texts()] == [
        t.upper() for t in ["Creatures", "Instants", "Sorceries", "Enchantments"]]
    names = page.evaluate("""() => {
        const out = [];
        for (let el = document.querySelector('#g-W ~ h3').nextElementSibling;
             el && el.classList.contains('crow'); el = el.nextElementSibling) out.push(el.querySelector('.nm').textContent);
        return out;
    }""")
    by_name = {_front(line["name"]): line for line in CUBE1["lines"]}
    assert len(names) > 3
    assert names == sorted(names, key=lambda n: (by_name[n]["cmc"], n))


#: CUBE1 with nothing to assign, so no line under the bar takes rows from the first screen.
CUBE1_NONE_FREE = {**CUBE1, "lines": [{**x, "free": [], "counts": {**x["counts"], "free": 0}}
                                      for x in CUBE1["lines"]]}


def test_the_first_screen_holds_about_84_cards_in_four_colour_columns(page):
    page.set_viewport_size({"width": 1440, "height": 813})
    _show_cube(page, CUBE1_NONE_FREE)

    seen = page.evaluate("""() => {
        const rows = [...document.querySelectorAll('.crow')].filter(el => {
            const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; });
        return {rows: rows.length, columns: new Set(rows.map(r => Math.round(r.getBoundingClientRect().left))).size};
    }""")

    assert seen["columns"] == 4, seen
    assert seen["rows"] >= 75, seen  # about 84 counting the part-rows at the fold
    assert page.locator("#colchips").is_hidden()


def test_the_header_holds_three_controls_and_buy_has_three_ways(page):
    controls = page.locator("#actions .btn")
    assert [t.strip() for t in controls.all_inner_texts()] == ["Buy 2 missing ▾", "Edit", "⋯"]

    page.locator("#buy").click()
    items = page.get_by_role("menuitem")
    assert [t.split("\n")[0].split("Mass")[0].split("Deck Builder")[0].strip() for t in items.all_inner_texts()] == [
        "TCGplayer", "Card Kingdom", "Copy list"]
    page.evaluate("navigator.clipboard.writeText = async t => { window.__copied = t; }")
    items.last.click()
    assert page.evaluate("window.__copied") == "2 Lightning Bolt [M10]"
    assert page.get_by_role("menuitem").count() == 0


def test_with_nothing_to_buy_there_is_no_buy_control_and_the_rare_actions_share_a_menu(page):
    _show_cube(page, CUBE1)
    assert page.locator("#buy").is_hidden()

    page.locator("#more").click()

    assert page.get_by_role("menuitem").all_inner_texts() == [
        "Rename…", "Replace list from paste…", "Rebuild list from rule…", "Add a pack…",
        "Change history", "Delete cube…"]
    assert page.locator(".menu-list hr + .danger").inner_text() == "Delete cube…"


def test_the_fact_line_names_the_rule_and_a_description_repeating_it_is_left_out(page):
    _show_cube(page, CUBE1)

    copies = sum(line["qty"] for line in CUBE1["lines"])
    assert " ".join(page.locator("#facts").inner_text().split()) == (
        "Set cube · Innistrad (ISD) · 2 per common and uncommon, 1 per rare and mythic, no basics"
        f" 249 cards {copies} copies $199")
    assert page.locator("#desc").is_hidden()

    _show_cube(page, {**CUBE1, "description": "kept in the red box"})

    assert page.locator("#desc").inner_text() == "kept in the red box"


def _legend(page):
    """Each count of the legend by its words."""
    return {words: int(n) for n, words in (t.split(None, 1) for t in page.locator("#legend .count").all_inner_texts())}


def test_the_completion_legend_sums_to_the_copies_and_names_carry_their_status(page):
    _show_cube(page, CUBE1)

    legend = _legend(page)
    assert list(legend) == ["held", "other printing", "on order", "missing"]
    assert sum(legend.values()) == sum(line["qty"] for line in CUBE1["lines"])
    assert legend["other printing"] == 6 and legend["missing"] == 1
    for number, name in enumerate(REPRINTS, 100):
        row = page.locator(".crow", has=page.locator(f'.nm:text-is("{name}")'))
        assert row.get_attribute("title") == f"held as DBL #{number}", name
        assert row.and_(page.locator(".st-other")).locator(".nm").evaluate("e => getComputedStyle(e).fontStyle") == "italic"
    ordered = next(_front(line["name"]) for line in CUBE1["lines"] if line["held_on_order"])
    assert page.locator(f'.crow.st-ordered .nm:text-is("{ordered}")').count() == 1
    assert page.locator('.crow.st-missing .nm:text-is("Ambush Viper")').count() == 1


def test_a_legend_count_puts_its_term_in_the_search_and_a_second_click_clears_it(page):
    _show_cube(page, CUBE1)
    count = page.locator('#legend [data-term="is:missing"]')

    count.click()

    assert page.locator("#q").input_value() == "is:missing"
    assert count.get_attribute("aria-pressed") == "true"
    assert _names(page) == ["Ambush Viper"]
    assert page.url.endswith("?q=is%3Amissing")

    count.click()

    assert page.locator("#q").input_value() == "" and page.locator(".line").count() == 249
    assert page.url.endswith("/cubes/7")


def test_the_search_is_the_only_filter(page):
    assert page.locator("#q").get_attribute("placeholder") == "Search cube"
    assert page.get_by_role("link", name="Search syntax help").get_attribute("href") == "/search-help"
    assert page.locator("select").count() == 0
    assert page.locator("#toolbar button:visible").all_inner_texts() == ["≡ Compact", "☰ List", "▦ Grid", "⇅"]


@pytest.mark.parametrize("term,keep", [
    ("c:r", lambda x: x["colors"] == ["R"] and "Land" not in x["type_line"]),
    ("c:wm", lambda x: (x["colors"] == ["W"] or len(x["colors"]) > 1) and "Land" not in x["type_line"]),
    ("is:ordered", lambda x: bool(x["held_on_order"])),
    ("is:other", lambda x: x["name"] in REPRINTS),
    ("-is:missing", lambda x: not x["counts"]["short"]),
], ids=["c:r", "c:wm", "is:ordered", "is:other", "-is:missing"])
def test_each_search_term_narrows_the_cards(page, term, keep):
    _show_cube(page, CUBE1)
    _search(page, term)

    assert sorted(_names(page)) == sorted(_front(x["name"]) for x in CUBE1["lines"] if keep(x))
    assert page.locator("#tcount").inner_text() == f"{len(_names(page))} of 249"


def test_search_finds_cards_by_rules_text_and_by_type(page):
    _show_cube(page, CUBE1)

    _search(page, "DEATHTOUCH")
    assert _names(page) == ["Ambush Viper"]
    _search(page, "zombie warrior")
    assert "Armored Skaab" in _names(page)
    assert "Ambush Viper" not in _names(page)


def test_a_search_in_the_address_is_applied(page):
    page.goto("https://cube.test/cubes/7?q=is%3Amissing")
    page.wait_for_selector(".line")

    assert page.locator("#q").input_value() == "is:missing"
    assert sorted(_names(page)) == ["Lightning Bolt", "Snapcaster Mage"]


def test_clearing_a_search_that_hides_every_card_shows_the_list_again(page):
    _search(page, "no such card")
    page.locator("#cards .empty [data-reset]").click()
    page.wait_for_selector("#cards .line")
    assert page.locator("#q").input_value() == ""


def test_the_toolbar_is_one_row_that_stays_in_view(page):
    _show_cube(page, CUBE1)
    tops = page.locator("#toolbar > :visible").evaluate_all(
        "els => els.map(e => { const r = e.getBoundingClientRect(); return r.top + r.height / 2; })")
    assert len(tops) == 3 and max(tops) - min(tops) < 2, tops

    _view(page, "images")
    page.evaluate("window.scrollTo(0, 2000)")

    assert page.evaluate("window.scrollY") == 2000
    assert page.locator("#toolbar").bounding_box()["y"] == 52


@pytest.mark.parametrize("width", [1280, 800, 390])
def test_a_jump_in_the_list_lands_the_groups_title_below_what_sticks(page, width):
    _show_cube(page, CUBE1)
    resize(page, width, 844)
    _view(page, "table")
    page.evaluate("() => { window.landed = new Promise(r => addEventListener('scrollend', r, {once: true})); }")
    page.locator("#colchips [data-jump]").nth(1).click()
    page.evaluate("window.landed")

    # A phone has no column heads, so the group lands under the page's own sticky bars.
    above = page.locator("#stickybar" if width < 600 else "#cards .chead").bounding_box()
    group = page.locator("#cards .tgroup").nth(1)
    assert abs(group.bounding_box()["y"] - (above["y"] + above["height"])) <= 1


def test_no_column_moves_with_another_cells_content(page):
    _show_cube(page, CUBE1)
    ordered = next(line["name"] for line in CUBE1["lines"] if line["held_on_order"] and line["colors"] == ["W"])
    held = next(line["name"] for line in CUBE1["lines"]
                if line["held"] and not line["held_on_order"] and line["colors"] == ["W"])
    right = "e => e.getBoundingClientRect().right"
    cost = lambda name: page.locator(".crow", has=page.locator(f'.nm:text-is("{name}")')).locator(".cost")  # noqa: E731
    assert cost(held).evaluate(right) == cost(ordered).evaluate(right)

    _view(page, "table")

    for column in ("mana", "price"):
        lefts = page.locator(f".ctable .trow > .c-{column}").evaluate_all(
            "els => [...new Set(els.map(e => e.getBoundingClientRect().left))]")
        assert len(lefts) == 1, (column, lefts)


def test_a_narrower_list_marks_standing_on_the_row_and_lines_up_the_set_line(page):
    _show_cube(page, CUBE1)
    _view(page, "table")
    under = ".ctable .under .badge"
    name = page.locator(".trow.st-missing .nm", has_text="Ambush Viper")
    mark = "e => [getComputedStyle(e.querySelector('.nm')).color, getComputedStyle(e).boxShadow]"

    for width in (900, 390):
        resize(page, width, 844)
        assert page.locator(f"{under}:visible").count() == 0
        assert page.locator(".ctable .c-standing").count() == 0
        color, shadow = page.locator(".trow.st-missing").first.evaluate(mark)
        assert color in shadow and "3px" in shadow and name.is_visible()

    assert page.locator(".trow.line:not([class*='st-'])").first.evaluate(mark)[1] == "none"
    for slot in (".ss", ".sc", ".cn"):
        edges = page.locator(f".trow.line .u-set {slot}").evaluate_all(
            "els => [...new Set(els.map(e => { const r = e.getBoundingClientRect(); return `${r.left} ${r.right}`; }))]")
        assert len(edges) == 1, (slot, edges)


def _heads(page):
    return [t.rstrip("▲▼").strip().upper() for t in page.locator(".ctable .chead > span").all_inner_texts()]


def test_the_list_has_the_cubes_columns_and_a_header_sorts_then_reverses(page):
    _view(page, "table")
    assert _heads(page) == ["IN CUBE", "CARD", "TYPE", "COST", "SET", "#", "PRICE"]
    _group(page, "Status")
    assert page.locator(f"{_row('bolt')}.st-missing").count() == 1

    price = page.locator('.ctable [data-sort="price"]')
    price.click()

    def held():
        return [t.split("\n")[0] for t in page.locator(".ctable .line .c-price").all_inner_texts()][-2:]
    assert held() == ["$20.00", "$3.00"]
    assert price.get_attribute("aria-sort") == "descending"
    price.click()
    assert held() == ["$3.00", "$20.00"]
    assert price.get_attribute("aria-sort") == "ascending"


def test_the_sort_menu_orders_the_rows(page):
    _show_cube(page, {**CUBE, "not_on_list": [], "lines": [_line("snap", colors=["G"]), _line("birds")]})
    assert _names(page) == ["Birds of Paradise", "Snapcaster Mage"]

    _show_cube(page, {**CUBE, "not_on_list": [], "lines": [_line("snap", colors=["G"], price=50.0), _line("birds")]})
    _choose(page, "Price")

    assert _names(page) == ["Snapcaster Mage", "Birds of Paradise"]

    def order():  # a Grid tile carries no name, so every view is read by its cards' keys
        return page.locator(".line").evaluate_all("els => els.map(e => e.dataset.key)")

    for view in ("columns", "images", "table"):
        _view(page, view)
        _choose(page, "Price ↓")
        page.reload()
        page.wait_for_selector(".line")
        assert order() == ["l:birds", "l:snap"], view
        _choose(page, "Price ↑")
        assert order() == ["l:snap", "l:birds"], view


def test_a_header_of_another_column_leaves_the_chosen_sorts_direction(page):
    _view(page, "table")
    name = page.locator('.ctable [data-sort="name"]')
    name.click()
    name.click()
    page.locator("#viewmore").click()

    assert page.get_by_role("menuitemradio", name="Mana value ↑").count() == 1


def test_the_group_is_colour_in_compact_and_type_elsewhere_until_one_is_chosen(page):
    def checked():
        page.locator("#viewmore").click()
        out = page.locator('[role="menuitemradio"][aria-checked="true"]').first.inner_text().lstrip("✓ \n")
        page.keyboard.press("Escape")
        return out

    assert checked() == "Colour"
    for view in ("images", "table"):
        _view(page, view)
        assert checked() == "Type"
    _group(page, "Rarity")
    _view(page, "columns")
    assert checked() == "Rarity"


def test_counting_takes_the_lowest_copies_then_unheld_orders_and_reads_the_rules_set(page):
    def copy(copy_id, set_code="m10"):
        return {"copy_id": copy_id, "printing_id": f"p-{copy_id}", "finish": "nonfoil",
                "set_code": set_code, "collector_number": str(copy_id)}

    def counts(**changes):
        return {**COUNTS, "free": 0, "short": 0, **changes}

    rule = {"set_code": "m10", "set_name": "Magic 2010", "no_basics": False,
            "qty": {"common": 1, "uncommon": 1, "rare": 1, "mythic": 1}}
    _show_cube(page, {**CUBE, "source_rule": rule, "not_on_list": [], "lines": [
        # Two copies for a line of one: the lower id, on order, fills it. The other is extra.
        _line("birds", held=[copy(9)], held_on_order=[copy(8)], printing_id="p-9",
              counts=counts(held=1, held_on_order=1)),
        # No preferred printing: a copy of another set than the rule's counts apart.
        _line("tower", printing_id=None, held=[copy(7, "isd")], counts=counts(held=1)),
        # Three ordered copies nothing holds fill no more than the two still wanted.
        _line("bolt", qty=3, held=[copy(6)], on_order=[copy(c) for c in (3, 4, 5)], printing_id="p-6",
              counts=counts(held=1, on_order=3)),
    ]})

    assert list(_legend(page).values()) == [1, 1, 3, 0, 1]  # held, other printing, on order, missing, extra
    for oracle_id, state in (("birds", "st-extra"), ("tower", "st-other"), ("bolt", "st-ordered")):
        assert page.locator(f"{_row(oracle_id)}.{state}").count() == 1, oracle_id

    # A line only partly filled says so in In cube: held/qty. A line held in full reads its quantity.
    _view(page, "table")
    assert page.locator(f"{_row('bolt')} .c-qty").inner_text() == "1/3"
    assert page.locator(f"{_row('tower')} .c-qty").inner_text() == "1"
    _view(page, "columns")

    sheet = _open_card(page, "bolt")
    assert _stats(sheet) == "1 of 3 2 on order"
    assert _rows(sheet) == [["M10 3", "On order"], ["M10 4", "On order"], ["M10 6", "In the cube", "Release"]]


def _copies(*ids, printing_id="p-birds", **more):
    return [{"copy_id": i, "printing_id": printing_id, "finish": "nonfoil", "set_code": "m10",
             "collector_number": "1", "pack_id": None, **more} for i in ids]


def _over(extra_strays=()):
    """Birds: three held for two. Bolt: one held and one on order for one. Tower: a double-faced
    card with the four it wants. Snap: held as asked."""
    def counts(held, held_on_order=0):
        return {**COUNTS, "free": 0, "short": 0, "held": held, "held_on_order": held_on_order}

    past = [{**{k: v for k, v in _line(card).items() if k not in ("qty", "held", "counts")},
             "copy_id": copy_id, "finish": "nonfoil"} for card, copy_id in (("birds", 43), ("bolt", 52))]
    return {**CUBE, "not_on_list": [*past, *extra_strays], "lines": [
        _line("birds", qty=2, held=_copies(41, 42, 43), counts=counts(3)),
        _line("bolt", qty=1, held=_copies(51, printing_id="p-bolt"),
              held_on_order=_copies(52, printing_id="p-bolt", order_id=123), counts=counts(1, 1)),
        _line("tower", qty=4, layout="transform", name="Command Tower // Tower Command",
              held=_copies(61, 62, 63, 64, printing_id="p-tower"), counts=counts(4)),
        _line("snap", held=_copies(71, printing_id="p-snap-b"), free=[], counts=counts(1)),
    ]}


@pytest.mark.parametrize("width", [1280, 390])
def test_a_card_past_its_quantity_says_so_on_its_own_row_in_every_view(page, width):
    page.set_viewport_size({"width": width, "height": 844})
    _show_cube(page, _over())

    for view, number in (("columns", ".qty"), ("table", ".c-qty" if width > 600 else ".q"), ("images", ".q")):
        _view(page, view)
        for card, said in (("birds", "3/2"), ("bolt", "2/1")):
            row = page.locator(f"{_row(card)}.st-extra")
            assert row.locator(number).inner_text() == said, (view, card)
            assert row.get_by_text("1 extra", exact=True).is_visible(), (view, card)
        assert page.locator(".st-extra").count() == 2, view
        assert page.locator(f"{_row('tower')}").get_by_text("extra").count() == 0, view
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), view
    # They are on their rows, not drawn again at the end.
    assert page.locator(".stray").count() == 0 and page.locator("h2", has_text="Not part of").count() == 0


@pytest.mark.parametrize("width", [1280, 390])
def test_the_header_counts_every_extra_copy_and_searches_for_them(page, width):
    page.set_viewport_size({"width": width, "height": 844})
    stray = CUBE["not_on_list"][0]
    _show_cube(page, _over([stray]))
    count = page.locator('#legend [data-term="is:extra"]')

    assert count.inner_text() .split() == ["3", "extra"] and count.is_visible()
    # They count toward neither the copies held nor the bar.
    assert _meter(page) == {"held": 8, "other printing": 0, "on order": 0, "missing": 0}

    count.click()
    assert page.locator("#q").input_value() == "is:extra"
    assert sorted(_names(page)) == ["Birds of Paradise", "Lightning Bolt"]
    assert page.locator(".stray .nm").all_inner_texts() == ["Brain Weevil"]
    _search(page, "-is:extra")
    assert sorted(_names(page)) == ["Command Tower", "Snapcaster Mage"]
    assert page.locator(".stray").count() == 0

    _show_cube(page, {**CUBE, "not_on_list": []})
    assert page.locator('#legend [data-term="is:extra"]').count() == 0


def test_grouped_by_status_the_cards_past_their_quantity_are_extra(page):
    _show_cube(page, _over())
    _group(page, "Status")

    assert [t.split("\n")[0] for t in page.locator(".colcards h2").all_inner_texts()] == ["Extra", "Held"]


def test_a_card_with_no_line_answers_no_standing_term_but_extra(page):
    assert page.locator(".stray").count() == 1

    for term in ("is:missing", "-is:missing"):
        _search(page, term)
        assert page.locator(".stray").count() == 0, term


def test_the_grid_takes_cards_a_row_and_marks_quantity_and_standing(page):
    page.set_viewport_size({"width": 1600, "height": 1000})
    _show_cube(page, CUBE1)

    _view(page, "images")

    def across():
        tops = page.locator(".tiles").first.locator(".tile").evaluate_all("els => els.map(e => e.offsetTop)")
        return tops.count(tops[0])
    assert across() == 6
    page.locator('#gridsize [aria-label="More a row"]').click()
    assert across() == 7
    assert page.locator(".tile.line").count() == 249
    assert page.locator(".tile .q").count() == sum(x["qty"] > 1 for x in CUBE1["lines"])
    apart = {x["name"] for x in CUBE1["lines"]
             if x["held_on_order"] or x["name"] in REPRINTS or x["counts"]["short"]}
    assert set(page.locator(".tile:has(.stchip) img").evaluate_all("els => els.map(e => e.alt)")) == apart


def test_hovering_a_row_floats_its_card_and_leaving_hides_it(page):
    page.locator(_row("bolt")).hover()

    assert page.locator(".peek img").get_attribute("src") == "https://img.test/bolt.jpg"
    page.mouse.move(5, 5)
    assert page.locator(".peek").count() == 0


def test_the_249_line_cube_renders_every_card_in_each_view_and_grouping(page):
    _show_cube(page, CUBE1)
    for view in ("columns", "images", "table"):
        _view(page, view)
        for group in ("Colour", "Type", "Mana value", "Rarity", "Status"):
            _group(page, group)
            assert page.locator(".line").count() == 249, (view, group)


EDITS = "#cards :is([data-step], [data-swap], [data-cut], .stepper)"


def test_no_row_edits_the_cube_until_edit_is_pressed(page):
    assert page.locator("#add-card").is_hidden()
    assert page.locator(EDITS).count() == 0
    _view(page, "table")
    assert page.locator(EDITS).count() == 0


def test_the_modal_changes_the_line_without_edit_mode(page):
    sheet = _open_card(page, "bolt")

    assert sheet.locator(".placebar button").all_inner_texts() == ["−", "+", "M10 #1 ▾", "Cut"]
    assert _rows(sheet) == [["M10 1", "Missing", "Buy ▾"]] * 2
    STATE["after"] = _without("bolt")
    sheet.get_by_role("button", name="Cut").click()
    page.wait_for_selector(".sheet", state="detached")

    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 0})]


def test_basic_lands_are_one_row_that_expands_on_request(page):
    basics = page.locator(".crow.basics")
    assert basics.locator(".nm").inner_text() == "Basic lands"
    assert basics.locator(".qty").inner_text() == "142"
    assert page.locator(_row("swamp")).count() == 0

    basics.click()

    assert page.locator(f".cgroup:has(#g-L) {_row('swamp')}").count() == 1
    page.keyboard.press("Escape")
    _view(page, "images")
    assert page.locator(f".tile{_row('swamp')}").count() == 1
    page.locator(".basics-toggle").click()
    assert page.locator(_row("swamp")).count() == 0


def test_the_chosen_view_sort_and_group_survive_a_reload(page):
    _view(page, "images")
    _choose(page, "Price")
    _group(page, "Rarity")

    page.reload()
    page.wait_for_selector(".tile")

    assert page.locator('#view [data-view="images"][aria-pressed="true"]').count() == 1
    page.locator("#viewmore").click()
    assert [t.lstrip("✓ \n") for t in page.locator('[aria-checked="true"]').all_inner_texts()] == [
        "Rarity", "Price ↓"]


def test_a_phones_list_draws_a_count_over_the_art_and_adds_no_line(page):
    _view(page, "table")
    assert not page.locator(f"{_row('bolt')} .thumb .q").is_visible()  # the In cube column has it
    _narrow(page)
    expect(page.locator(f"{_row('bolt')} .thumb .q")).to_have_text("2×")
    expect(page.locator(f"{_row('bolt')} .thumb .q")).to_be_visible()
    assert page.locator(f"{_row('snap')} .q").count() == 0

    def lines(oracle_id):
        return page.locator(f"{_row(oracle_id)} .txt > *:visible").count()
    assert lines("bolt") == lines("snap")


@pytest.mark.parametrize("view", ["columns", "images", "table"])
def test_each_view_fits_a_narrow_viewport_with_the_basics_open(page, view):
    _narrow(page)
    _view(page, view)
    page.locator('[data-i="basics"]').click()

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def _load(page, lines, not_on_list=None):
    STATE["cube"] = {**CUBE, "lines": lines, "not_on_list": not_on_list or []}
    page.reload()
    page.wait_for_selector(".line")


def _line(base, **changes):
    return {**next(x for x in CUBE["lines"] if x["oracle_id"] == base), **changes}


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
    page.locator(f'{_row("snap")} [data-step="1"]').click()
    page.wait_for_selector(".line")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 2, "printing_id": "p-snap-b"})]


def test_minus_at_one_cuts_the_line_and_the_row_is_gone_after_the_reread(page):
    STATE["after"] = _without("snap")
    _edit(page)
    page.locator(f'{_row("snap")} [data-step="-1"]').click()
    page.wait_for_selector(_row("snap"), state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 0})]


def test_minus_above_one_lowers_the_quantity_from_the_images_view(page):
    _view(page, "images")
    _edit(page)
    page.locator(f".tile{_row('bolt')}").click()
    with page.expect_response("**/api/cubes/7"):
        page.locator('.sheet [data-act="qty-dec"]').click()

    assert PUTS == [("/api/cubes/7/lines/bolt", {"qty": 1, "printing_id": "p-bolt"})]


def test_choosing_a_printing_sends_it_and_no_preference_sends_null(page):
    _edit(page)
    page.locator(f"{_row('snap')} [data-swap]").click()
    page.wait_for_selector(".sheet .printings")
    assert page.locator(".sheet [data-printing]").first.inner_text() == "No preference"
    page.locator('.sheet [data-printing="p-snap-a"]').click()
    page.wait_for_selector(".sheet", state="detached")
    page.locator(f"{_row('snap')} [data-swap]").click()
    page.locator('.sheet [data-printing=""]').click()
    page.wait_for_selector(".sheet", state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 1, "printing_id": "p-snap-a"}),
                    ("/api/cubes/7/lines/snap", {"qty": 1, "printing_id": None})]


def test_the_paste_dialog_names_every_unmatched_line_and_leaves_the_list_alone(page):
    REFUSE["/api/cubes/7/paste"] = (400, {"error": "Some lines could not be resolved",
                                          "details": ["Line 1: card not found: Nope One",
                                                      "Line 3: card not found: Nope Two"]})
    _more(page, "Replace list from paste…")
    page.locator("#paste-text").fill("1 Nope One\n2 Lightning Bolt\n1 Nope Two")
    page.locator("#paste-submit").click()
    page.wait_for_function("document.getElementById('paste-errors').innerText !== ''")

    shown = page.locator("#paste-errors").inner_text()
    assert "Line 1: card not found: Nope One" in shown and "Line 3: card not found: Nope Two" in shown
    assert POSTS == [("/api/cubes/7/paste", {"decklist": "1 Nope One\n2 Lightning Bolt\n1 Nope Two"})]
    assert page.locator("#paste-text").is_visible()
    assert sorted(_names(page)) == [
        "Birds of Paradise", "Command Tower", "Lightning Bolt", "Snapcaster Mage"]


def _fill_rule(page, set_code="m10"):
    _more(page, "Rebuild list from rule…")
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
    page.wait_for_selector("#build-set", state="detached")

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

    _more(page, "Change history")

    assert page.locator('[role="tab"][aria-selected="true"]').inner_text() == "History"
    assert page.locator("#cards").is_hidden()
    entries = page.locator(".change-entry").all_inner_texts()
    assert [e.get_attribute("class").split()[1] for e in page.locator(".change-entry").all()] == [
        "cut", "changed", "added"]
    assert "Llanowar Elves" in entries[0] and "1 → —" in entries[0] and "2026-12-03" in entries[0]
    assert "1 → 2" in entries[1] and "— → p-bolt" in entries[1]
    assert "— → 1" in entries[2]


def test_the_edit_controls_fit_a_narrow_viewport(page):
    _narrow(page)
    _edit(page)
    page.wait_for_selector("#add-card")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_renaming_sends_the_name_and_description_and_the_new_name_shows_on_both_pages(page):
    renamed = {**CUBE, "name": "New Name"}
    WRITE_REPLY["reply"] = (200, renamed)
    _more(page, "Rename…")
    assert page.locator("#rename-name").input_value() == "Test Cube"
    assert page.locator("#rename-desc").input_value() == "d"
    page.locator("#rename-name").fill("New Name")
    STATE["cube"] = renamed

    page.locator("#rename-save").click()
    page.wait_for_function("document.querySelector('#title').innerText === 'New Name'")

    assert POSTS == [("PUT", "/api/cubes/7",
                      {"name": "New Name", "description": "d", "storage_location": ""})]
    page.wait_for_selector("#rename-name", state="detached")
    page.goto("https://cube.test/cubes")
    page.wait_for_selector(".trow")
    assert page.locator('.trow a[href="/cubes/7"]').inner_text() == "New Name"


def test_the_order_a_cube_is_kept_by_is_chosen_from_its_menu(page):
    WRITE_REPLY["reply"] = (200, {**CUBE, "order": "rarity"})
    STATE["cube"] = {**CUBE, "order": "name"}
    _show_cube(page, STATE["cube"])
    page.locator("#more").click()
    expect(page.get_by_role("menuitemradio", name="Name")).to_have_attribute("aria-checked", "true")
    STATE["cube"] = WRITE_REPLY["reply"][1]

    page.get_by_role("menuitemradio", name="Rarity, then number").click()

    page.wait_for_load_state("networkidle")
    page.locator("#more").click()
    expect(page.get_by_role("menuitemradio", name="Rarity, then number")).to_have_attribute(
        "aria-checked", "true")
    assert POSTS == [("PUT", "/api/cubes/7", {"order": "rarity"})]


def test_a_location_saved_in_the_edit_modal_shows_on_the_cube_page_and_the_cubes_list(page):
    stored = {**CUBE, "storage_location": "shelf 2, left side"}
    WRITE_REPLY["reply"] = (200, stored)
    _more(page, "Rename…")
    assert page.locator("#rename-location").input_value() == ""
    page.locator("#rename-location").fill("  shelf 2, left side ")
    STATE["cube"] = stored

    page.locator("#rename-save").click()
    page.wait_for_selector("#cube-location")
    page.wait_for_selector("#rename-name", state="detached")

    assert POSTS == [("PUT", "/api/cubes/7", {
        "name": "Test Cube", "description": "d", "storage_location": "shelf 2, left side"})]
    assert page.locator("#cube-location").inner_text() == "Kept in shelf 2, left side"
    _more(page, "Rename…")
    assert page.locator("#rename-location").input_value() == "shelf 2, left side"

    page.goto("https://cube.test/cubes")
    page.wait_for_selector(".trow")
    assert page.locator(".trow .loc").inner_text() == "shelf 2, left side"
    _view(page, "grid")
    assert "shelf 2, left side" in page.locator(".itile .meta").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_refused_rename_shows_in_the_modal_which_stays_open(page):
    WRITE_REPLY["reply"] = (400, {"error": "cube 'X' already exists"})
    _more(page, "Rename…")
    page.locator("#rename-name").fill("X")

    page.locator("#rename-save").click()
    page.wait_for_function("document.querySelector('#rename-error').innerText !== ''")

    assert page.locator("#rename-error").inner_text() == "cube 'X' already exists"
    assert page.locator("#rename-name").is_visible()
    assert page.locator("#title").inner_text() == "Test Cube"


def test_deleting_with_detach_packs_sends_it_and_lands_on_the_cubes_page(page):
    WRITE_REPLY["reply"] = (200, {"deleted": 7})
    _more(page, "Delete cube…")
    assert "Pack A" in page.locator("#delete-packs-list").inner_text()

    page.locator("#delete-confirm").click()
    page.wait_for_url("**/cubes")

    assert POSTS == [("DELETE", "/api/cubes/7?packs=detach", None)]


def test_deleting_with_delete_packs_sends_delete(page):
    WRITE_REPLY["reply"] = (200, {"deleted": 7})
    _more(page, "Delete cube…")
    page.locator('input[name="del-packs"][value="delete"]').check()

    page.locator("#delete-confirm").click()
    page.wait_for_url("**/cubes")

    assert POSTS == [("DELETE", "/api/cubes/7?packs=delete", None)]


def test_cancelling_the_delete_sends_nothing(page):
    _more(page, "Delete cube…")
    page.locator(".sheet [data-close]").click()

    assert page.locator(".sheet").count() == 0
    assert POSTS == []
    assert page.url.endswith("/cubes/7")


def test_the_header_and_open_modals_fit_a_narrow_viewport(page):
    _narrow(page)
    fits = "document.documentElement.scrollWidth <= window.innerWidth"
    _more(page, "Rename…")
    assert page.evaluate(fits)
    page.locator(".sheet [data-close]").click()
    _more(page, "Delete cube…")
    assert page.evaluate(fits)
    page.locator(".sheet [data-close]").click()
    _more(page, "Rebuild list from rule…")
    assert page.evaluate(fits)
    page.locator(".sheet [data-close]").click()
    _more(page, "Replace list from paste…")
    assert page.evaluate(fits)


def test_a_pack_shows_with_its_count_and_colours_linking_to_its_deck(page):
    page.locator('[data-tab="packs"]').click()
    tile = page.locator(".pack")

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
    _more(page, "Add a pack…")
    page.locator("#new-pack-name").fill("Pack B")
    page.locator("#new-pack").click()
    page.wait_for_url("**/decks/9")

    assert POSTS == [("/api/decks", {"name": "Pack B"}),
                     ("/api/cubes/7/add-packs", {"deck_ids": [9]})]


def test_a_refused_new_pack_deletes_the_deck_and_shows_the_refusal(page):
    REFUSE["/api/cubes/7/add-packs"] = (400, {"error": "deck 9 is a pack of cube 'Other'"})
    _more(page, "Add a pack…")
    page.locator("#new-pack-name").fill("Pack B")
    page.locator("#new-pack").click()
    page.wait_for_function("document.getElementById('pack-error').innerText.includes('is a pack of cube')")

    assert POSTS[-1] == ("/api/decks/9", "DELETE")
    assert page.url.endswith("/cubes/7")


def test_add_decks_lists_only_decks_that_are_no_cubes_pack_and_adds_the_chosen(page):
    _more(page, "Add a pack…")
    page.locator("#add-decks").click()
    page.wait_for_selector("#add-decks-list label")
    options = page.locator("#add-decks-list label")
    assert [t.strip() for t in options.all_inner_texts()] == ["Free Deck", "Spare Deck"]

    page.locator('#add-decks-list input[value="6"]').check()
    STATE["after"] = {**CUBE, "packs": CUBE["packs"] + [
        {"id": 6, "name": "Spare Deck", "card_count": 0, "color_identity": []}]}
    page.locator("#add-decks-confirm").click()
    page.wait_for_selector("#add-decks-list", state="detached")
    page.locator('[data-tab="packs"]').click()
    assert page.locator(".pack").count() == 2

    assert POSTS == [("/api/cubes/7/add-packs", {"deck_ids": [6]})]


def test_removing_a_pack_confirms_then_sends_remove_packs_and_drops_the_tile(page):
    messages = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    STATE["after"] = {**CUBE, "packs": []}
    page.locator('[data-tab="packs"]').click()
    page.locator(".pack .remove-pack").click()
    page.wait_for_selector(".pack", state="hidden")

    assert POSTS == [("/api/cubes/7/remove-packs", {"deck_ids": [3]})]
    assert "stay" in messages[0]


def test_a_set_pages_link_opens_new_cube_on_that_sets_rule(page):
    page.goto("https://cube.test/cubes?set=isd")
    expect(page.locator('.sheet [data-mode="rule"]')).to_have_attribute("aria-pressed", "true")
    assert page.locator("#nc-set").input_value() == "isd"


@pytest.fixture
def cubes_page(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    STATE["cube"] = CUBE
    NEW["calls"].clear()
    NEW["build_status"] = 200
    p.goto("https://cube.test/cubes")
    p.wait_for_selector(".trow")
    p.locator(".phead [aria-label=More]").click()
    p.locator(".menu-list button", has_text="New cube").click()
    p.locator("#nc-name").fill("Fresh")
    p.locator("#nc-description").fill("my cube")
    yield p
    ctx.close()


def test_a_new_empty_cube_is_created_and_opened(cubes_page):
    cubes_page.locator(".sheet .foot .btn-primary").click()
    cubes_page.wait_for_url("**/cubes/9")

    assert NEW["calls"] == [("POST", "/api/cubes", "",
                             {"name": "Fresh", "description": "my cube"})]


def test_a_new_cube_built_from_a_set_rule_sends_the_rule_then_opens(cubes_page):
    cubes_page.locator('.sheet [data-mode="rule"]').click()
    cubes_page.locator("#nc-set").fill("m10")
    cubes_page.locator("#nc-no-basics").check()
    for r, n in (("common", "10"), ("uncommon", "3"), ("rare", "1"), ("mythic", "0")):
        cubes_page.locator(f"#nc-qty-{r}").fill(n)
    assert cubes_page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    cubes_page.locator(".sheet .foot .btn-primary").click()
    cubes_page.wait_for_url("**/cubes/9")

    assert NEW["calls"][1] == ("POST", "/api/cubes/9/build", "", {
        "set_code": "m10", "no_basics": True,
        "qty": {"common": 10, "uncommon": 3, "rare": 1, "mythic": 0}})


def test_a_refused_build_shows_its_error_and_deletes_the_new_cube(cubes_page):
    NEW["build_status"] = 400
    cubes_page.locator('.sheet [data-mode="rule"]').click()
    cubes_page.locator("#nc-set").fill("zzz")
    cubes_page.locator(".sheet .foot .btn-primary").click()
    expect(cubes_page.locator(".sheet .err")).to_contain_text("no such set")

    assert NEW["calls"][-1] == ("DELETE", "/api/cubes/9", "packs=detach", None)
    assert cubes_page.url.endswith("/cubes")


def test_an_emptied_quantity_is_refused_before_any_cube_is_created(cubes_page):
    cubes_page.locator('.sheet [data-mode="rule"]').click()
    cubes_page.locator("#nc-set").fill("m10")
    cubes_page.locator("#nc-qty-rare").fill("")
    cubes_page.locator(".sheet .foot .btn-primary").click()
    expect(cubes_page.locator(".sheet .err")).to_contain_text("whole number")

    assert NEW["calls"] == []


def test_the_cube_page_header_shows_the_cubes_total_value(page):
    assert page.locator("#facts .total-value").inner_text() == "$1,235"


# ── "Add a copy" from the name box, over the real server ──


@contextmanager
def _served(db, browser, **context):
    """A page and the address of the real app over a database."""
    with serving(STATIC, db) as server:
        ctx = browser.new_context(**context)
        p = ctx.new_page()
        errors = []
        p.on("pageerror", lambda e: errors.append(str(e)))
        try:
            yield p, "http://127.0.0.1:%d" % server.server_address[1]
            assert not errors, errors
        finally:
            ctx.close()


@pytest.fixture
def real_cube(tmp_path, browser):
    """The real app over a database owning one Bolt, and a cube that lists none."""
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
    with _served(db, browser) as (p, base):
        made = p.request.post(f"{base}/api/cubes", data={"name": "Real"}).json()
        cube_url = f"{base}/api/cubes/{made['id']}"

        def open_cube():
            p.goto(f"{base}/cubes/{made['id']}")
            _edit(p)
            return p

        yield p, open_cube, lambda: p.request.get(cube_url).json(), cube_url


def _add_a_copy(page):
    page.locator("#add-card").fill("Light")
    item = page.locator('#add-card-list .ac-item[data-key="bolt"]')
    owned = item.locator(".ac-owned").inner_text()
    item.locator("button.add-copy").click()
    page.select_option("#add-finish", "foil")
    page.select_option("#add-condition", "Lightly Played")
    page.click("#add-confirm-btn")
    page.wait_for_selector("#add-copy-form", state="detached")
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

    page.wait_for_selector(_row("bolt"))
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
    page.wait_for_selector("#add-copy-form", state="detached")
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
    page.wait_for_selector(".sheet .printings")
    if preferred:
        assert page.locator('.sheet [data-printing][aria-current="true"]').get_attribute("data-printing") == preferred
        other = "p-helix-a"
    else:
        assert page.locator("#add-confirm-btn").count() == 0
        other = "p-helix-b"
    page.locator(f'.sheet [data-printing="{other}"]').click()

    _confirm_add(page)

    assert [c["printing_id"] for c in cube()["copies"]] == [other]


def test_a_refused_hold_leaves_the_copy_added_and_says_why(page):
    REFUSE["/api/cubes/7/hold"] = (400, {"error": "copy 90 is held by Other Cube"})

    _edit(page)
    _add_a_copy(page)

    page.wait_for_selector("#edit-error:has-text('held by Other Cube')")
    assert [path for path, _ in POSTS] == ["/api/collection", "/api/cubes/7/hold"]


# ── Swapping copies, over the real server ──

DESKTOP, PHONE = {"width": 1280, "height": 900}, {"width": 390, "height": 844}
#: A card, how many the list asks for (always the ISD printing), and its copies in id order:
#: (set, finish, where), where is free, cube, order (held by the cube) or pack.
SWAP_LINES = {
    "gap": ("Bump in the Night", 1, [("isd", "foil", "free"), ("isd", "nonfoil", "free")]),
    "heir": ("Rakish Heir", 2, [("isd", "nonfoil", "order"), ("isd", "nonfoil", "order"),
                                ("isd", "nonfoil", "free"), ("isd", "nonfoil", "free")]),
    "lives": ("Parallel Lives", 1, [("fdn", "nonfoil", "cube"), ("isd", "nonfoil", "free")]),
    "odd": ("Moan of the Unhallowed", 1, [("fdn", "nonfoil", "free"), ("mar", "nonfoil", "free")]),
    "stay": ("Stromkirk Noble", 1, [("isd", "nonfoil", "order"), ("fdn", "nonfoil", "free")]),
    "packed": ("Mentor of the Meek", 1, [("fdn", "nonfoil", "pack"), ("isd", "nonfoil", "free")]),
    # A copy past the quantity: once the FDN one leaves, the one on order fills the line.
    "past": ("Laboratory Maniac", 1, [("fdn", "nonfoil", "cube"), ("isd", "nonfoil", "order"),
                                      ("isd", "nonfoil", "free")]),
}


@pytest.fixture
def swap_db(tmp_path):
    """The database of SWAP_LINES in cube 1, and {card: [copy ids]}."""
    db = str(tmp_path / "swap.sqlite")
    conn = sqlite3.connect(db)
    init_db(conn)
    now = "2026-12-22T00:00:00Z"
    conn.executemany("INSERT INTO sets (set_code, set_name) VALUES (?, ?)",
                     [("isd", "Innistrad"), ("fdn", "Foundations"), ("mar", "Marvel")])
    conn.execute("INSERT INTO cubes (id, name, created_at, updated_at) VALUES (1, 'Innistrad', ?, ?)", (now, now))
    conn.execute("INSERT INTO decks (id, name, created_at, updated_at) VALUES (1, 'Pack', ?, ?)", (now, now))
    conn.execute("INSERT INTO cube_packs (deck_id, cube_id) VALUES (1, 1)")
    conn.execute("INSERT INTO orders (id, order_number, seller_name, created_at) VALUES (123, 'A-1', 'Shop', ?)", (now,))
    ids = {}
    for number, (card, (name, qty, copies)) in enumerate(SWAP_LINES.items(), 1):
        conn.execute("INSERT INTO cards (oracle_id, name, type_line, mana_cost, colors) "
                     "VALUES (?, ?, 'Creature', '{B}', '[\"B\"]')", (card, name))
        conn.executemany("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes)"
                         " VALUES (?, ?, ?, ?, 'rare', '[\"nonfoil\", \"foil\"]')",
                         [(f"{s}-{card}", card, s, str(number)) for s in ("isd", "fdn", "mar")])
        conn.execute("INSERT INTO cube_lines (cube_id, oracle_id, qty, printing_id) VALUES (1, ?, ?, ?)",
                     (card, qty, f"isd-{card}"))
        for set_code, finish, where in copies:
            order = where == "order"
            copy_id = conn.execute(
                "INSERT INTO collection (printing_id, finish, status, order_id, acquired_at, source) "
                "VALUES (?, ?, ?, ?, ?, 'test')", (f"{set_code}-{card}", finish, "ordered" if order else "owned",
                                                   123 if order else None, now)).lastrowid
            ids.setdefault(card, []).append(copy_id)
            if where in ("cube", "order"):
                conn.execute("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, 1)", (copy_id,))
            elif where == "pack":
                conn.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) VALUES (1, ?, ?)",
                             (f"{set_code}-{card}", copy_id))
    conn.commit()
    conn.close()
    return db, ids


@contextmanager
def _swapping(swap_db, browser, viewport):
    """The cube page, the copy ids by card, a read of what the cube holds, and the writes sent."""
    db, ids = swap_db
    small = viewport is PHONE
    with _served(db, browser, viewport=viewport, has_touch=small, is_mobile=small) as (p, base):
        writes = []
        p.on("request", lambda q: writes.append((urlparse(q.url).path, q.post_data_json))
             if q.method != "GET" else None)
        p.goto(f"{base}/cubes/1")
        p.wait_for_selector(".line")
        yield (p, ids, lambda: [c["copy_id"] for c in p.request.get(f"{base}/api/cubes/1").json()["copies"]], writes)


def _meter(page):
    """{state: copies} as the completion bar says it."""
    said = page.locator("#meter").get_attribute("aria-label").rsplit(" of ", 1)[0]
    return {what: int(n) for n, what in (part.split(" ", 1) for part in said.split(", "))}


def _said(page, text):
    """The toast is up, and the modal shows what the store then held."""
    page.locator(".toast", has_text=text).wait_for()
    expect(page.locator(".cmodal .working")).to_have_count(0)


def _undo(page):
    page.locator(".toast button", has_text="Undo").last.click()
    page.locator(".toast", has_text="Undone").wait_for()


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
@pytest.mark.parametrize("leave", [None, "On order", "Other printings", "Missing, free only in another printing"])
def test_every_useful_copy_is_assigned_from_one_review_and_undo_restores_the_cube(swap_db, browser, viewport, leave):
    with _swapping(swap_db, browser, viewport) as (page, ids, holds, writes):
        before, start = holds(), _meter(page)
        assert start == {"held": 0, "other printing": 3, "on order": 3, "missing": 2}
        assert page.locator("#fillnote span").inner_text() == (
            "6 cards you own can fill 2 missing and replace 2 on order and 2 in another printing.")
        page.get_by_role("button", name="Assign them…").click()
        sheet = page.locator(".review-sheet")
        assert sheet.locator("h3").all_inner_texts() == [
            "Missing (1)", "On order (2)", "Other printings (2)", "Missing, free only in another printing (1)"]
        rows = [" ".join(t.split()) for t in sheet.locator(".listrow").all_inner_texts()]
        assert rows == ["Bump in the Night ISD #1", "2 × Rakish Heir ISD #2 · instead of Order #123",
                        "Laboratory Maniac FDN #7 → ISD #7", "Parallel Lives FDN #3 → ISD #3",
                        "Moan of the Unhallowed FDN #4 for ISD #4"]
        moves = {  # the non-foil copy of the gap, though the foil one has the lower id
            "Missing": [(None, ids["gap"][1])],
            "On order": [(ids["heir"][0], ids["heir"][2]), (ids["heir"][1], ids["heir"][3])],
            "Other printings": [(ids["past"][0], ids["past"][2]), (ids["lives"][0], ids["lives"][1])],
            "Missing, free only in another printing": [(None, ids["odd"][0])]}
        if leave:
            sheet.locator(f'h3:text("{leave} (") + label input').uncheck()
        want = {move for group, some in moves.items() if group != leave for move in some}
        facts = dict(zip(sheet.locator("dt").all_inner_texts(), sheet.locator("dd").all_inner_texts()))

        sheet.get_by_role("button", name=f"Assign {len(want)}", exact=True).click()
        page.locator(".toast", has_text=f"Assigned {len(want)} cards").wait_for()

        [(path, body)] = writes
        assert path == "/api/cubes/1/swap" and {(x["out"], x["in"]) for x in body["swaps"]} == want
        after = _meter(page)
        assert facts == {
            "In hand": f"3 → {after['held'] + after['other printing']} of 8",
            "On order": f"3 → {after['on order']}", "Missing": f"2 → {after['missing']}"}
        assert page.locator("#fillnote").is_hidden() == (leave is None)

        _undo(page)

        assert holds() == before and _meter(page) == start and len(writes) == 2


def test_the_card_sheet_swaps_another_printing_in_one_click_and_undo_puts_it_back(swap_db, browser):
    with _swapping(swap_db, browser, DESKTOP) as (page, ids, holds, writes):
        before = holds()
        sheet = _open_card(page, "lives")
        was = ([["FDN 3", "Other printing", "Release"]], [["ISD 3", "Free", "Swap in"]])
        assert (_rows(sheet), _rows(sheet, "rest")) == was

        sheet.get_by_role("button", name="Swap in").click()
        _said(page, "Swapped in ISD #3")

        assert _rows(sheet) == [["ISD 3", "In the cube", "Release"]]
        assert _rows(sheet, "rest") == [["FDN 3", "Free"]]
        assert writes == [("/api/cubes/1/swap", {"swaps": [{"in": ids["lives"][1], "out": ids["lives"][0]}]})]
        assert ids["lives"][1] in holds() and ids["lives"][0] not in holds()

        _undo(page)  # the sheet, still open, follows

        assert (_rows(sheet), _rows(sheet, "rest")) == was and page.locator(".sheet").count() == 1
        assert holds() == before


def test_the_modal_uses_an_owned_copy_for_one_on_order_and_releases_any_direct_copy(swap_db, browser):
    with _swapping(swap_db, browser, DESKTOP) as (page, ids, holds, _):
        sheet = _open_card(page, "heir")
        on_order, in_cube, free = ["ISD 2", "On order · #123", "Release"], ["ISD 2", "In the cube", "Release"], ["ISD 2", "Free", "Swap in"]
        assert (_rows(sheet), _rows(sheet, "rest")) == ([on_order, on_order], [free, free])
        # One button is highlighted, however many copies would do.
        assert sheet.locator(".copyline .btn-primary").count() == 1
        sheet.locator(".copyline .btn-primary").click()
        _said(page, "Swapped in ISD #2")
        assert _rows(sheet) == [on_order, in_cube] and _stats(sheet) == "1 of 2 1 on order"

        # The replaced copy stayed on its order: given back, the next one still fills its place.
        sheet.locator(".here .t-ordered").get_by_role("button", name="Release").click()
        _said(page, "Released ISD #2")
        assert _rows(sheet) == [on_order[:2], in_cube]
        assert ids["heir"][1] not in holds()
        _undo(page)
        assert _rows(sheet) == [on_order, in_cube] and ids["heir"][1] in holds()


def test_releasing_an_extra_copy_from_its_modal_settles_the_row_and_the_header(swap_db, browser):
    with _swapping(swap_db, browser, DESKTOP) as (page, ids, holds, _):
        extras = page.locator('#legend [data-term="is:extra"]')
        assert extras.inner_text().split() == ["1", "extra"]
        sheet = _open_card(page, "past")
        assert "1 extra" in _stats(sheet)
        extra = sheet.locator(".here .t-extra")
        assert extra.locator(".where").inner_text() == "Extra · #123"

        extra.get_by_role("button", name="Release").click()

        expect(page.locator(".here .t-extra")).to_have_count(0)
        expect(extras).to_have_count(0)
        assert page.locator(f"{_row('past')} .qty").inner_text() == "1"
        assert ids["past"][1] not in holds()
        _undo(page)
        expect(extras).to_have_text(re.compile(r"1\s*extra"))


def _arrived(page, held):
    """The first request a route holds. The page shows it is working as it sends, which can
    be before the route has the request; waiting on the page lets the route run."""
    for _ in range(500):
        if held:
            return held[0]
        page.wait_for_timeout(10)
    raise AssertionError("the request never reached its route")


def test_a_release_shows_at_once_and_the_copy_can_be_put_back_from_its_row(swap_db, browser):
    with _swapping(swap_db, browser, DESKTOP) as (page, ids, holds, _):
        before, held_back = holds(), {"swap": [], "read": []}
        sheet = _open_card(page, "past")
        page.route("**/api/cubes/1/swap", lambda route: held_back["swap"].append(route), times=1)
        page.route("**/api/cubes/1", lambda route: held_back["read"].append(route), times=1)
        row = sheet.locator(f'.copyline[data-c="{ids["past"][1]}"]')
        working = re.compile("working")
        row.get_by_role("button", name="Release").click()
        expect(row).to_have_class(working)
        expect(row.locator("button")).to_be_disabled()
        assert page.locator(".toast").count() == 0

        _arrived(page, held_back["swap"]).continue_()  # the store takes it; the read is still to come
        page.locator(".toast", has_text="Released ISD #7").wait_for()
        expect(row).to_have_class(working)
        _arrived(page, held_back["read"]).continue_()
        expect(row).not_to_have_class(working)

        # The toast gone, the row still offers it.
        page.locator(".toast").evaluate("t => t.remove()")
        row.get_by_role("button", name="Put back").click()
        _said(page, "Put back ISD #7")
        assert holds() == before


def test_a_gap_is_filled_from_the_copy_picked_and_a_packs_copy_has_no_button(swap_db, browser):
    with _swapping(swap_db, browser, DESKTOP) as (page, ids, holds, _):
        before = holds()
        [[printing, where]] = _rows(_open_card(page, "packed"))
        assert printing == "FDN 6" and where.endswith("Other printing")
        page.keyboard.press("Escape")
        # Only another printing is free, so the copy on order is not to be bettered.
        sheet = _open_card(page, "stay")
        assert _rows(sheet) == [["ISD 5", "On order · #123", "Release"]]
        assert all(len(row) == 2 for row in _rows(sheet, "rest"))
        page.keyboard.press("Escape")
        # Two finishes of one printing: the non-foil is first, and is the one highlighted.
        sheet = _open_card(page, "gap")
        assert _rows(sheet) == [["ISD 1", "Missing", "Buy ▾"]]
        assert _rows(sheet, "rest") == [["ISD 1", "Free", "Assign"]] * 2
        sheet.locator(".rest .btn-primary").click()
        _said(page, "Assigned ISD #1")
        assert ids["gap"][1] in holds()
        _undo(page)
        page.keyboard.press("Escape")

        sheet = _open_card(page, "odd")
        assert _rows(sheet, "rest") == [["FDN 4", "Free", "Assign"], ["MAR 4", "Free", "Assign"]]
        sheet.locator(".rest .copyline", has_text="MAR 4").get_by_role("button", name="Assign").click()
        _said(page, "Assigned MAR #4")
        assert ids["odd"][1] in holds()
        _undo(page)
        assert holds() == before


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_the_modals_rows_keep_to_a_line_with_their_buttons_on_screen(swap_db, browser, viewport):
    with _swapping(swap_db, browser, viewport) as (page, *_):
        sheet = _open_card(page, "lives")
        expect(sheet.locator(":is(.sect, .pricebox)[role=status]")).to_have_count(0)  # its last drawing
        sheet.locator(".here .copyline").scroll_into_view_if_needed()
        row, *buttons = [x.bounding_box() for x in [sheet.locator(".here .copyline"), *sheet.locator(".here button").all()]]
        assert all(b["x"] >= 0 and b["x"] + b["width"] <= viewport["width"] for b in buttons)
        assert row["height"] < 2 * buttons[0]["height"]
        if viewport is PHONE:
            assert all(b["height"] >= 42 for b in buttons) and _fits(page)
            # What the card is to the cube comes before the rules its picture already shows.
            assert row["y"] < sheet.locator(".oracle").bounding_box()["y"]


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_a_long_review_keeps_its_buttons_on_screen(page, viewport):
    page.set_viewport_size(viewport)
    [_, bears, _] = _short_cube()
    other = _free(0, "p-old", "900")
    _load(page, [{**bears, "oracle_id": f"c{i}", "name": f"Card {i}", "free": [_free(100 + i, "p-bears", "1")],
                  **({"held": [{**other, "copy_id": 200 + i, "pack_id": None}],
                      "counts": {**COUNTS, "held": 1, "short": 0}} if i % 2 else {})} for i in range(60)])
    page.get_by_role("button", name="Assign them…").click()
    page.locator("#confirm").wait_for()
    for button in (page.locator(".review-sheet [data-close]"), page.locator("#confirm")):
        box = button.bounding_box()
        assert 0 <= box["y"] and box["y"] + box["height"] <= viewport["height"]
        # Nothing lies over it.
        assert button.evaluate("""e => { const b = e.getBoundingClientRect();
            return e.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2)); }""")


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
    p.wait_for_selector(".crow")
    assert p.evaluate("matchMedia('(hover: hover)').matches") is False
    yield p
    assert not errors, errors
    ctx.close()


def _fits(p):
    return p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_phones_first_screen_holds_the_controls_and_one_column_of_cards(phone):
    _show_cube(phone, CUBE1_NONE_FREE, ready=".crow")
    seen = phone.evaluate("""() => {
        const inside = el => { const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; };
        const rows = [...document.querySelectorAll('.crow')].filter(inside);
        return {chrome: ['#title', '#meter', '#toolbar', '#colchips'].every(s => inside(document.querySelector(s))),
                rows: rows.length, lefts: new Set(rows.map(r => r.getBoundingClientRect().left)).size}; }""")

    assert seen["chrome"]
    assert seen["rows"] >= 14 and seen["lefts"] == 1, seen
    assert _fits(phone)


def test_the_phone_header_holds_only_the_menu_which_has_every_action(phone):
    assert " ".join(phone.locator("#facts").inner_text().split()) == "Set cube · ISD · 2/2/1/1 249 cards $199"
    _show_cube(phone, CUBE, ready=".crow")
    assert " ".join(phone.locator("#facts").inner_text().split()) == "Cube 5 cards $1,235"
    assert phone.locator("#actions .btn:visible").all_inner_texts() == ["⋯"]

    phone.locator("#more").tap()

    assert phone.get_by_role("menuitem").all_inner_texts() == [
        "Edit list", "Buy 2 missing…", "Rename…", "Replace list from paste…", "Rebuild list from rule…",
        "Add a pack…", "Change history", "Delete cube…"]
    phone.get_by_role("menuitem", name="Buy 2 missing…").tap()
    assert phone.get_by_role("menuitem", name="Copy list").is_visible()


@pytest.mark.parametrize("view,jump", [("table", "Land"), ("images", "Land")])
def test_the_jump_strip_lands_a_group_of_the_list_and_grid_below_the_bars(phone, view, jump):
    _view(phone, view)

    phone.locator(f'[data-jump="{jump}"]').tap()

    # The bar is read as the page scrolls: it may not be stuck yet just after the tap.
    phone.wait_for_function(
        "id => { const b = document.getElementById('stickybar').getBoundingClientRect().bottom - 1;"
        " const y = document.getElementById(id).getBoundingClientRect().top; return y >= b && y < b + 80; }",
        arg=f"g-{jump}")
    assert _fits(phone)


def test_a_chip_scrolls_the_one_column_to_its_colour(phone):
    chips = [" ".join(t.split()) for t in phone.locator("#colchips .chip").all_inner_texts()]
    assert [c.rsplit(" ", 1)[0] for c in chips] == [
        "White", "Blue", "Black", "Red", "Green", "Multicolour", "Colourless", "Lands"]
    assert sum(int(c.rsplit(" ", 1)[1]) for c in chips) == 249
    assert phone.locator(".crow.line").count() == 249

    phone.locator('[data-jump="R"]').tap()

    # The bar is read as the page scrolls: it may not be stuck yet just after the tap.
    phone.wait_for_function(
        "() => { const b = document.getElementById('stickybar').getBoundingClientRect().bottom - 1;"
        " const y = document.getElementById('g-R').getBoundingClientRect().top; return y >= b && y < b + 80; }")
    assert _fits(phone)


def test_tapping_a_row_raises_the_card_sheet_from_the_bottom(phone):
    line = next(x for x in CUBE1["lines"] if x["colors"] == ["W"] and x["held_on_order"])
    phone.locator(f'.crow .nm:text-is("{_front(line["name"])}")').tap()
    sheet = phone.locator(".sheet")
    sheet.locator(".here").wait_for()

    box = sheet.bounding_box()
    assert (box["x"], box["width"], box["y"] + box["height"]) == (0, 390, 844)
    assert sheet.locator(".frame img").get_attribute("src") == line["image_uri"]
    text = sheet.inner_text()
    for said in (line["rarity"].capitalize(), line["set_code"].upper(), line["collector_number"],
                 f"${line['price']:,.2f}", "On order", "Wants",
                 "Card page"):
        assert said in text, said
    assert _fits(phone)


def test_a_phone_edits_a_line_in_its_modal(phone):
    _show_cube(phone, CUBE, ready=".crow")
    STATE["after"] = _without("birds")
    _edit(phone)

    assert phone.locator("#add-card").is_visible()
    assert phone.locator("#cards").get_attribute("data-view") == "columns"
    assert phone.locator(EDITS).count() == 0

    STATE["after"] = CUBE
    phone.locator(_row("snap")).tap()
    sheet = phone.locator(".sheet").first
    sheet.locator('[data-act="qty-inc"]').tap()
    sheet.locator('[data-act="which"]').tap()
    phone.locator(".sheet .printings").wait_for()
    phone.locator(".sheet [data-close]").tap()
    STATE["after"] = _without("snap")
    sheet.locator('[data-act="cut"]').tap()
    phone.wait_for_selector(".sheet", state="detached")

    assert PUTS == [("/api/cubes/7/lines/snap", {"qty": 2, "printing_id": "p-snap-b"}),
                    ("/api/cubes/7/lines/snap", {"qty": 0})]


def test_turning_the_phone_while_editing_shows_the_list_wide_and_compact_narrow(phone):
    _show_cube(phone, CUBE, ready=".crow")
    _edit(phone)
    cards = phone.locator("#cards")
    assert cards.get_attribute("data-view") == "columns"

    phone.set_viewport_size({"width": 844, "height": 390})
    phone.wait_for_selector(".ctable [data-step]")

    phone.set_viewport_size({"width": 390, "height": 844})
    phone.wait_for_selector('#cards[data-view="columns"] .crow')
    assert phone.locator(EDITS).count() == 0


def test_the_phone_grid_is_two_across_and_a_list_row_ends_in_one_price(phone):
    _view(phone, "images")
    tops = phone.locator(".tiles").first.locator(".tile").evaluate_all("els => els.map(e => e.offsetTop)")
    assert tops.count(tops[0]) == 2 and len(tops) > 2
    assert _fits(phone)

    _view(phone, "table")
    row = phone.locator(".ctable .trow.line").first
    assert row.locator(".c-price a:visible").count() == 1
    assert _fits(phone)


def _short_targets(page, scope, selector, floor):
    return page.locator(scope).locator(selector).evaluate_all(
        """(els, floor) => els.filter(e => e.getClientRects().length && e.type !== 'checkbox' && e.type !== 'radio')
            .filter(e => e.getBoundingClientRect().height < floor - 0.1)
            .map(e => [e.outerHTML.slice(0, 90), e.getBoundingClientRect().height])""", floor)


def test_everything_to_tap_on_a_phone_is_tall_enough(phone):
    controls = "#actions button, #toolbar button, #toolbar input, #colchips button, .crow"
    _show_cube(phone, CUBE, ready=".crow")

    def check(state):
        assert _short_targets(phone, "body", controls, 34) == [], state
        assert _fits(phone), state

    check("compact")
    for menu in ("more", "viewmore"):
        phone.locator(f"#{menu}").tap()
        assert _short_targets(phone, ".sheet", "button", 42) == [], menu
        phone.keyboard.press("Escape")
    for view in ("images", "table", "columns"):
        _view(phone, view)
        check(view)
    _edit(phone)
    check("edit mode")
    phone.locator(_row("snap")).tap()
    phone.locator(".cmodal .here").wait_for()
    assert _short_targets(phone, ".cmodal .here", "button", 42) == []


def _faced(oracle_id, name, type_line, layout):
    return {**CUBE["lines"][1], **_show(oracle_id, name, type_line, 1, "{R}", ["R"], "common", 1.0),
            "layout": layout, "printing_id": f"p-{oracle_id}"}


KEFKA = "Kefka, Court Mage // Kefka, Ruler of Ruin"
LONG = "Sphinx of the Unreasonably and Implausibly Long Front Name"
FACED = {**CUBE, "not_on_list": [], "lines": [
    _faced("kefka", KEFKA, "Legendary Creature — Human Wizard // Legendary Creature — Avatar", "transform"),
    _faced("long", f"{LONG} // Its Back", "Sorcery // Land", "modal_dfc"),
    _faced("fire", "Fire // Ice", "Instant // Instant", "split"),
    {**_faced("giant", "Bonecrusher Giant // Stomp", "Creature — Giant // Instant — Adventure", "adventure"), "mana_cost": "{R} // {1}{R}"},
    _faced("flip", "Akki Lavarunner // Tok-Tok, Volcano Born", "Creature — Goblin // Legendary Creature — Goblin", "flip"),
    {**_faced("art", "Sephiroth // Sephiroth, Fabled SOLDIER", "Card // Card", "art_series"), "mana_cost": ""},
]}


@pytest.mark.parametrize("view", ["columns", "table"])
def test_a_double_faced_card_is_listed_by_its_front_face_and_marked(page, view):
    _show_cube(page, FACED)
    _view(page, view)

    said = {oracle_id: (" // ".join(page.locator(f"{_row(oracle_id)} .nm > *").all_inner_texts())
                        or page.locator(f"{_row(oracle_id)} .nm").inner_text(),
                        page.locator(f"{_row(oracle_id)} .dfc").count())
            for oracle_id in ("kefka", "long", "fire", "giant", "flip", "art")}

    assert said == {
        "kefka": ("Kefka, Court Mage", 1), "long": (LONG, 1), "fire": ("Fire // Ice", 0),
        "giant": ("Bonecrusher Giant", 0), "flip": ("Akki Lavarunner", 1), "art": ("Sephiroth", 1)}
    assert page.locator(f"{_row('giant')} .spellname").inner_text() == "Stomp"
    assert page.locator(f"{_row('giant')} .cost .ms").count() == 1
    assert page.locator(f"{_row('flip')} .dfc").get_attribute("title") == "Tok-Tok, Volcano Born upside down"
    mark = page.get_by_role("img", name="Double-faced").first
    assert page.locator(f"{_row('kefka')} .dfc").get_attribute("title") == "Kefka, Ruler of Ruin on the back"
    expect(mark).to_be_visible()
    if view == "table":
        assert page.locator(f"{_row('kefka')} .c-type .main").all_inner_texts() == ["Legendary Creature"]
        types = {i: page.locator(f"{_row(i)} .c-type .main").all_inner_texts() for i in ("fire", "giant", "flip")}
        assert types == {"fire": ["Instant"], "giant": ["Creature"], "flip": ["Creature"]}
        assert page.locator(f"{_row('art')} .c-type").inner_text() == "Art card"
    _search(page, "ruler of ruin")
    expect(page.locator(".line")).to_have_count(1)
    expect(page.locator(_row("kefka"))).to_be_visible()


def test_a_spell_beside_a_land_leaves_the_land_without_a_cost_and_is_cut_before_its_name(page):
    ishgard = {**_faced("town", "Ishgard, the Holy See // Faith & Grief", "Land — Town // Sorcery — Adventure", "adventure"),
               "mana_cost": "{3}{W}{W}"}
    _narrow(page)
    _show_cube(page, {**FACED, "lines": [ishgard]})
    _view(page, "table")
    row = page.locator(_row("town"))
    assert row.locator(".cost .ms").count() == 0
    name, spell = row.locator(".nm"), row.locator(".spellname")
    page.evaluate("document.querySelector('.line1:has(.spellname)').style.width = '180px'")
    # The name is as wide as it is with all the room it wants: not a letter lost to the spell.
    wide = "e => { const c = e.cloneNode(true); c.style.cssText = 'position:absolute;overflow:visible'; e.after(c); const w = c.getBoundingClientRect().width; c.remove(); return w; }"
    assert abs(name.bounding_box()["width"] - name.evaluate(wide)) < 0.05
    assert spell.evaluate("e => e.scrollWidth > e.clientWidth")


def test_every_layout_is_dfc_finds_is_marked_double_faced(page):
    _show_cube(page, FACED)
    found = re.findall(r"'(\w+)'", _IS_FLAG_MAP["dfc"])
    assert sorted(page.evaluate("DD.TWO_FACED")) == sorted(found)


@pytest.mark.parametrize("view", ["columns", "table"])
def test_on_a_phone_a_long_name_is_cut_and_its_marker_stays(page, view):
    _narrow(page)
    _show_cube(page, FACED)
    _view(page, view)

    name, mark, row = (page.locator(f"{_row('long')}{s}").bounding_box() for s in (" .nm", " .dfc", ""))

    assert page.locator(f"{_row('long')} .nm").evaluate("e => e.scrollWidth > e.clientWidth")
    assert name["x"] + name["width"] <= mark["x"]
    assert mark["width"] > 0 and mark["x"] + mark["width"] <= row["x"] + row["width"]
    if view == "table":
        assert page.locator(f"{_row('long')} .u-phone").inner_text() == "Sorcery"
