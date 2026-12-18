"""The binder page: a binder as its pages of pockets, and as Compact, List and Grid.

The real `binder.html` / `binder.js` / `container-page.js` in Chromium with the binder API answered by
`page.route`, as `test_cube_page.py` does. The stub keeps the copies, so a write shows on the page.

To run: uv run pytest tests/test_binder_page.py -v
"""

import copy
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
LONG = "Ashcoat of the Shadow Swarm, the Extremely Long Named Card"


def _copy(cid, name, **extra):
    return {"id": cid, "printing_id": f"p{cid}", "name": name, "type_line": "Creature — Bear",
            "cmc": 2, "mana_cost": "{1}{G}", "colors": '["G"]', "rarity": "common",
            "set_code": "m10", "set_name": "Magic 2010", "collector_number": str(cid),
            "finish": "nonfoil", "condition": "Near Mint", "status": "owned", "price": None,
            "tcg_price": None, "ck_price": None, "ck_url": None,
            "layout": "normal", "frame_effects": None, "border_color": "black", "full_art": 0,
            "promo": 0, "image_uri": None, "finishes": '["nonfoil"]', "artist": None,
            "deck_id": None, "deck_name": None, "cube_id": None, "cube_name": None,
            "page": None, "slot": None, **extra}


COPIES = [
    _copy(1, "Grizzly Bears", price=1.5, tcg_price="1.5", ck_price="0.5",
          deck_id=5, deck_name="Burn"),
    _copy(2, LONG, finish="foil", status="ordered", cube_id=6, cube_name="Box", page=2, slot=1),
    _copy(3, "Zebra", status="sold", page=1, slot=9, price=7.25, tcg_price="7.25"),
]
BINDER = {"id": 1, "name": "Trade Binder", "color": "blue", "binder_type": "9-pocket",
          "storage_location": "Shelf, top", "description": "The good ones.", "card_count": 3,
          "total_value": 8.75, "slots_per_page": 9}
OTHER = {**BINDER, "id": 2, "name": "Foil Collection", "card_count": 0, "total_value": 0}
#: /api/collection/copies for a picked card: one held by a cube, one in a box, one free.
PICKED = [{"id": 8, "deck_id": None, "cube_id": 6, "binder_id": None, "box_id": None},
          {"id": 7, "deck_id": None, "cube_id": None, "binder_id": None, "box_id": 3},
          {"id": 9, "deck_id": None, "cube_id": None, "binder_id": None, "box_id": None}]


class Store:
    """The binder API's answers, with the writes applied to the copies."""

    def __init__(self):
        self.picked = PICKED
        self.cards = copy.deepcopy(COPIES)
        self.writes = []
        self.queries = []
        self.total = 1  # what the server says the whole result holds
        self.elsewhere = []  # copies of a held printing that are not in this binder
        self.refuse = {}  # path -> error text

    def fulfill(self, route):
        req = route.request
        url = urlparse(req.url)
        path, query = url.path, parse_qs(url.query)

        def answer(body, status=200):
            route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

        if req.method != "GET":
            body = json.loads(req.post_data) if req.post_data else None
            self.writes.append((req.method, path, body))
            if path in self.refuse:
                return answer({"error": self.refuse[path]}, 400)
            self._apply(req.method, path, body)
            return answer({"ok": True, "count": 1})
        if path == "/api/collection":
            q = query["q"][0]
            self.queries.append(q)
            if q.startswith("(("):
                return answer({"error": "unbalanced parenthesis"}, 400)
            found = q.startswith(("is:", "(orni)"))
            return answer({"total": self.total if found else 0,
                           "rows": [{**_copy(8, "Ornithopter"), "qty": 2}] if found else []})
        if path == "/api/collection/copies":
            if "finish" in query:
                return answer(self.picked)
            cid = int(query["printing_id"][0][1:])
            return answer([{**c, "purchase_price": None, "allowed_statuses": ["listed", "sold"],
                            "status_allows_delete": True, "binder_id": 1, "binder_name": "Trade Binder"}
                           if not (c["deck_id"] or c["cube_id"]) else
                           {**c, "purchase_price": None, "allowed_statuses": [], "status_allows_delete": False}
                           for c in self.cards + self.elsewhere if c["printing_id"] == f"p{cid}"])
        if path == "/api/card/by-set-cn":
            return answer({"finishes": '["nonfoil"]', "oracle_text": "", "keywords": [], "flavor_text": None})
        if path.startswith("/api/price-history/"):
            return answer({})
        answers = {"/api/binders": [BINDER, OTHER], "/api/binders/1": BINDER, "/api/boxes": [],
                   "/api/binders/1/cards": self.cards}
        if path in answers:
            return answer(answers[path])
        file = (STATIC / "binder.html" if path == "/binders/1"
                else STATIC / path.removeprefix("/static/") if path.startswith("/static/") else None)
        if file is not None and file.is_file():
            return route.fulfill(status=200,
                                 content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"),
                                 body=file.read_bytes())
        route.fulfill(status=404, body="")

    def _apply(self, method, path, body):
        if method == "PUT" and "/cards/" in path:
            cid = int(path.rsplit("/", 1)[1])
            next(c for c in self.cards if c["id"] == cid).update(body)
        elif method == "POST" and path == "/api/binders/1/cards":
            self.cards += [_copy(cid, "Ornithopter") for cid in body["collection_ids"]]
        elif method in ("DELETE", "POST") and body and "collection_ids" in body:
            self.cards = [c for c in self.cards if c["id"] not in body["collection_ids"]]


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def store():
    return Store()


@pytest.fixture
def context(browser, store):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route("**/*", store.fulfill)
    yield ctx
    ctx.close()


@pytest.fixture
def page(context):
    p = context.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(e.stack or str(e)))
    p.goto("https://binder.test/binders/1")
    p.wait_for_selector(".pocket")
    yield p
    assert not errors, errors


def _view(page, view):
    page.click(f"#view-{view}-btn")


def _sort(page, label):
    page.click("#viewmore")
    page.get_by_role("menuitemradio", name=label).click()


def _order(page):
    return [r.locator(".c-name .nm").inner_text() for r in page.locator(".ctable .trow").all()]


def _row(page, name):
    return page.locator(".ctable .trow", has_text=name)


def _pocket(page, page_no, slot):
    return page.locator(f'.page[data-page="{page_no}"] .pockets > :nth-child({slot})')


def _open_card(page, name):
    _view(page, "list")
    _row(page, name).locator(".c-name").click()
    sheet = page.locator(".sheet .cardsheet")
    sheet.wait_for()
    return page.locator(".sheet")


def _pos(sheet, name):
    return sheet.locator(f'[data-pos="{name}"]')


def _fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def _select(page, name):
    _view(page, "list")
    page.click("#selbtn")
    _row(page, name).locator("[data-pick]").check()


# ── Pages ────────────────────────────────────────────────────


def test_a_binder_opens_as_its_pages_with_each_copy_in_its_pocket_and_the_loose_after(page):
    assert page.locator("#view-pages-btn").get_attribute("aria-pressed") == "true"
    assert LONG in _pocket(page, 2, 1).get_attribute("title")
    assert "Zebra" in _pocket(page, 1, 9).get_attribute("title")
    assert page.locator('.page[data-page="1"] .pocket.empty').count() == 8
    assert page.locator(".page h3").all_inner_texts()[0].split("\n")[-1].strip() == "1 of 9"
    # One blank page follows the last in use.
    assert page.locator(".page").count() == 3
    assert page.locator('.page[data-page="3"] .pocket.empty').count() == 9
    assert page.locator(".loose .tile").count() == 1
    assert page.locator(".pages > :last-child").get_attribute("class") == "loose"


def test_a_view_the_old_page_stored_does_not_override_pages(context):
    context.add_init_script("localStorage.setItem('binderView', 'list')")
    p = context.new_page()
    p.goto("https://binder.test/binders/1")

    p.wait_for_selector(".pocket")


def test_the_view_picked_on_this_page_is_remembered(page):
    _view(page, "grid")
    page.reload()

    page.wait_for_selector(".tiles-wrap")
    assert page.locator("#view-grid-btn").get_attribute("aria-pressed") == "true"


def test_two_copies_in_one_pocket_show_the_first_with_a_count(page, store):
    store.cards[0].update(page=1, slot=9)
    page.reload()

    expect(_pocket(page, 1, 9).locator(".badge.q")).to_have_text("2×")


def test_filling_a_pocket_from_the_loose_copies_sends_that_page_and_slot(page, store):
    page.locator('[data-fill="1-3"]').click()
    page.click("#add-cards-form [data-place='1']")
    page.wait_for_selector("#add-cards-form", state="detached")

    assert store.writes == [("PUT", "/api/binders/1/cards/1", {"page": 1, "slot": 3})]
    expect(_pocket(page, 1, 3)).to_have_attribute("title", "Grizzly Bears · page 1, slot 3")


def test_filling_a_pocket_with_a_free_copy_adds_one_and_leaves_it_there(page, store):
    store.picked = PICKED + [{**PICKED[-1], "id": 10}]
    page.locator('[data-fill="1-3"]').click()
    page.fill("#picker-search", "orni")
    page.click("#picker-cards .picker-card")
    expect(page.locator("#add-picked")).to_have_text("Add 1 card")
    page.click("#add-picked")
    page.wait_for_selector("#add-cards-form", state="detached")

    assert store.writes == [("POST", "/api/binders/1/cards", {"collection_ids": [9]}),
                            ("PUT", "/api/binders/1/cards/9", {"page": 1, "slot": 3})]
    expect(_pocket(page, 1, 3)).to_have_attribute("title", "Ornithopter · page 1, slot 3")


def test_a_refused_fill_says_why_and_shows_what_the_store_holds(page, store):
    store.refuse["/api/binders/1/cards/1"] = "no such pocket"
    page.locator('[data-fill="1-3"]').click()
    page.click("#add-cards-form [data-place='1']")

    expect(page.locator(".toast")).to_have_text("no such pocket")
    expect(_pocket(page, 1, 3)).to_have_class("pocket empty")


# ── Search, header, sorts ────────────────────────────────────


@pytest.mark.parametrize("view,items", [("pages", ".pocket.tile:not(.dimmed), .loose .tile"),
                                        ("compact", ".crow"), ("list", ".ctable .trow"),
                                        ("grid", ".tiles .tile")])
def test_the_search_narrows_every_view(page, view, items):
    _view(page, view)
    expect(page.locator(items)).to_have_count(3)

    page.fill("#q", "zebra")

    expect(page.locator(items)).to_have_count(1)
    assert page.locator("select:visible").count() == 0


def test_a_search_leaves_out_pages_with_no_match_and_dims_the_rest(page, store):
    store.cards[0].update(page=1, slot=1)
    page.reload()
    page.fill("#q", "grizzly")

    expect(page.locator(".page")).to_have_count(1)
    expect(page.locator(".page .pocket.dimmed")).to_have_count(1)


def test_the_header_shows_the_binders_facts(page):
    assert page.locator("#binder-name").inner_text() == "Trade Binder"
    assert page.locator("#binder-value").inner_text() == "$8.75"
    stats = page.locator(".phead .stats").inner_text()
    for fact in ("3 cards", "9-pocket, 9 a page", "blue", "Shelf, top"):
        assert fact in stats
    assert page.locator("#notes").inner_text() == "The good ones."


def test_the_sorts_order_the_list(page):
    _view(page, "list")
    assert _order(page) == ["Zebra", LONG, "Grizzly Bears"]

    _sort(page, "Price")
    assert _order(page) == ["Zebra", "Grizzly Bears", LONG]

    page.click("#viewmore")
    names = page.locator("[role=menuitemradio]").all_inner_texts()
    for label in ("Page and slot", "Mana value", "Name", "Type", "Rarity", "Colour", "Set",
                  "Collector number", "Price", "Status"):
        assert any(label in n for n in names), label


def test_grouping_by_type_heads_the_list(page):
    _view(page, "list")
    _sort(page, "Name")
    page.click("#viewmore")
    page.get_by_role("menuitemradio", name="Type").first.click()

    assert "Creatures" in page.locator(".tgroup h2").inner_text()


def _group(page, label):
    page.click("#viewmore")
    page.get_by_role("menuitemradio", name=label).first.click()


def test_grouping_applies_under_the_binders_default_page_and_slot_sort(page):
    _view(page, "list")
    _group(page, "Type")

    assert "Creatures" in page.locator(".tgroup h2").inner_text()


def test_the_tag_of_an_etched_copy_searches_for_the_etched_copies(page, store):
    store.cards[2]["finish"] = "etched"
    page.reload()
    _view(page, "list")

    _row(page, "Zebra").locator('.tag[title="Etched"]').click()

    expect(page.locator(".ctable .trow")).to_have_count(1)
    assert page.locator("#q").input_value() == "is:etched"


def test_cards_a_row_sort_and_group_are_remembered_for_binders(page):
    _view(page, "grid")
    page.locator('#gridsize [aria-label="More a row"]').click()
    _sort(page, "Name")
    _group(page, "Type")

    page.reload()
    page.wait_for_selector(".tiles-wrap")

    assert page.evaluate("""() => [localStorage.getItem('dd-gcols'), localStorage.getItem('binderSort'),
        localStorage.getItem('binderGroup')]""") == ["7", "name", "type"]
    assert page.locator(".tiles-wrap .tiles").first.evaluate("t => t.style.getPropertyValue('--gcols')") == "7"
    assert "Creatures" in page.locator(".tiles-wrap h2").first.inner_text()


def test_an_ungrouped_compact_list_has_no_heading(page):
    _view(page, "compact")

    expect(page.locator(".crow")).to_have_count(3)
    expect(page.locator(".cgroup h2")).to_have_count(0)


def test_the_search_box_reads_the_same_on_a_phone(page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.wait_for_selector(".pocket")

    assert page.locator("#q").get_attribute("placeholder") == "Search (e.g. r:m c:r)"
    assert _fits(page)


def test_a_binder_that_cannot_be_read_shows_the_empty_state(context):
    context.route("**/api/binders/1", lambda route: route.fulfill(
        status=404, content_type="application/json", body='{"error": "Binder not found"}'))
    p = context.new_page()
    p.goto("https://binder.test/binders/1")

    expect(p.locator("#cards .empty")).to_contain_text("Binder not loaded: Binder not found")
    assert p.locator("#cards .empty").get_by_role("link", name="All binders").get_attribute("href") == "/binders"
    expect(p.locator(".error")).to_have_count(0)


def test_columns_start_in_the_same_place_on_every_row(page):
    _view(page, "list")
    starts = page.evaluate("""() => [...document.querySelectorAll('.ctable .trow')]
        .map(r => [...r.children].map(c => Math.round(c.getBoundingClientRect().left)).join())""")

    assert len(set(starts)) == 1, starts


# ── The card sheet ───────────────────────────────────────────


def test_the_sheet_shows_the_copys_condition_status_and_holder(page):
    sheet = _open_card(page, "Grizzly Bears")

    row = sheet.locator(".copyrow")
    assert "NM" in row.inner_text()
    assert "Owned" in row.inner_text()
    assert "Burn" in row.inner_text()


def test_leaving_both_position_fields_saves_the_pair_once(page, store):
    sheet = _open_card(page, "Grizzly Bears")
    _pos(sheet, "page").fill("1")
    _pos(sheet, "page").press("Tab")
    assert store.writes == []

    _pos(sheet, "slot").fill("2")
    with page.expect_response("**/api/binders/1/cards/1"):
        _pos(sheet, "slot").press("Enter")
    expect(sheet.locator('[data-act="clearpos"]')).to_be_enabled()

    assert store.writes == [("PUT", "/api/binders/1/cards/1", {"page": 1, "slot": 2})]


def test_clearing_both_fields_clears_the_position(page, store):
    sheet = _open_card(page, LONG)
    _pos(sheet, "page").fill("")
    _pos(sheet, "page").press("Tab")
    _pos(sheet, "slot").fill("")
    with page.expect_response("**/api/binders/1/cards/2"):
        _pos(sheet, "slot").press("Enter")

    assert store.writes == [("PUT", "/api/binders/1/cards/2", {"page": None, "slot": None})]


@pytest.mark.parametrize("pair,message", [
    (("4", ""), "Enter both a page and a slot, or clear both."),
    (("1", "10"), "Slot 10 is past the binder's 9 slots a page."),
])
def test_a_pair_the_binder_cannot_hold_is_not_sent_and_says_why(page, store, pair, message):
    sheet = _open_card(page, "Grizzly Bears")
    _pos(sheet, "page").fill(pair[0])
    _pos(sheet, "page").press("Tab")
    _pos(sheet, "slot").fill(pair[1])
    _pos(sheet, "slot").press("Enter")

    expect(sheet.locator("#poserr")).to_have_text(message)
    assert store.writes == []


def test_moving_from_the_sheet_takes_the_copy_off_the_page(page, store):
    sheet = _open_card(page, "Zebra")
    sheet.locator('[data-act="move1"]').click()
    page.get_by_role("menuitem", name="Foil Collection (binder)").click()

    expect(page.locator(".cardsheet")).to_have_count(0)
    assert store.writes == [("POST", "/api/binders/2/cards/move", {"collection_ids": [3]})]


def test_moving_a_deck_held_copy_that_is_not_in_the_binder_names_its_deck_first(page, store):
    store.elsewhere = [_copy(30, "Zebra", printing_id="p3", deck_id=5, deck_name="Burn")]
    sheet = _open_card(page, "Zebra")
    sheet.locator('.copyrow[data-c="30"] .cond').click()
    sheet.locator('[data-act="move"]').click()
    page.get_by_role("menuitem", name="Foil Collection (binder)").click()

    warning = page.locator("#move-confirm")
    assert 'Zebra (deck "Burn")' in warning.inner_text()
    warning.get_by_role("button", name="Cancel").click()
    assert store.writes == []


def test_a_search_that_matches_the_copy_under_the_top_of_a_pocket_draws_that_copy(page, store):
    store.cards.append(_copy(4, "Yak", page=1, slot=9))
    page.reload()
    page.wait_for_selector(".pocket")
    assert "Zebra" in _pocket(page, 1, 9).get_attribute("title")

    page.fill("#q", "yak")

    assert "Yak" in _pocket(page, 1, 9).get_attribute("title")
    assert "dimmed" not in _pocket(page, 1, 9).get_attribute("class")
    assert _pocket(page, 1, 9).locator(".badge.q").inner_text() == "2×"


def test_a_refused_wishlist_add_from_the_sheet_is_said(page, store):
    store.refuse["/api/wishlist"] = "that printing is gone"
    sheet = _open_card(page, "Zebra")
    sheet.locator('[data-act="buy"]').click()
    page.get_by_role("menuitem", name="Add to wishlist").click()

    expect(page.get_by_text("that printing is gone")).to_be_visible()


def test_a_list_column_header_sorts_by_it_and_again_reverses(page):
    _view(page, "list")
    header = page.locator('.chead [data-sort="name"]')

    header.click()
    assert _order(page) == [LONG, "Grizzly Bears", "Zebra"]
    header.click()
    assert _order(page) == ["Zebra", "Grizzly Bears", LONG]


def test_the_finish_header_sorts_by_finish_and_again_reverses(page, store):
    # Neither finish order nor the name tie-break is the order the store answers in.
    store.cards += [_copy(4, "Yak", finish="etched"), _copy(5, "Aardvark")]
    ascending = ["Yak", LONG, "Aardvark", "Grizzly Bears", "Zebra"]
    page.reload()
    _view(page, "list")
    header = page.locator('.chead [data-sort="fin"]')

    header.click()
    assert _order(page) == ascending
    header.click()
    assert _order(page) == ascending[::-1]

    page.reload()
    page.wait_for_selector(".ctable .trow")
    assert _order(page) == ascending[::-1]
    expect(header).to_have_attribute("aria-sort", "descending")


def test_a_reversed_sort_is_still_reversed_after_a_reload_until_one_is_picked_from_the_menu(page):
    _view(page, "list")
    header = page.locator('.chead [data-sort="name"]')
    header.click()
    header.click()

    page.reload()
    page.wait_for_selector(".ctable .trow")

    assert _order(page) == ["Zebra", "Grizzly Bears", LONG]
    expect(header).to_have_attribute("aria-sort", "descending")
    expect(header.locator(".arrow")).to_have_text("▼")

    # Grouping chooses no sort, so the direction stays.
    _group(page, "Type")
    expect(header).to_have_attribute("aria-sort", "descending")

    _sort(page, "Name")
    page.reload()
    page.wait_for_selector(".ctable .trow")
    expect(header).to_have_attribute("aria-sort", "ascending")


# ── Actions ──────────────────────────────────────────────────


def test_the_edit_dialog_shows_and_sends_the_slots_per_page(page, store):
    page.get_by_role("button", name="Edit", exact=True).click()
    assert page.locator("#f-slots").input_value() == "9"

    page.fill("#f-slots", "12")
    page.click("#save-binder")
    page.wait_for_selector("#edit-form", state="detached")

    assert [(m, p, body["slots_per_page"]) for m, p, body in store.writes] == [("PUT", "/api/binders/1", 12)]


def test_fewer_slots_than_the_highest_in_use_shows_the_refusal_and_keeps_the_size(page, store):
    refusal = "a copy is in slot 9; move it before making the page smaller"
    store.refuse["/api/binders/1"] = refusal
    page.get_by_role("button", name="Edit", exact=True).click()
    page.fill("#f-slots", "4")
    page.click("#save-binder")

    expect(page.locator(".toast")).to_have_text(refusal)
    assert "9 a page" in page.locator(".phead .stats").inner_text()


def test_removing_selected_copies_sends_their_ids_to_this_binder(page, store):
    _select(page, "Zebra")
    page.click("#remove-selected")

    expect(_row(page, "Zebra")).to_have_count(0)
    assert store.writes == [("DELETE", "/api/binders/1/cards", {"collection_ids": [3]})]


def test_a_refused_removal_of_selected_copies_is_said_in_a_toast(page, store):
    store.refuse["/api/binders/1/cards"] = "that copy has moved"
    _select(page, "Zebra")
    page.click("#remove-selected")

    expect(page.locator(".toast")).to_have_text("that copy has moved")
    expect(page.locator(".error")).to_have_count(0)
    expect(_row(page, "Zebra")).to_have_count(1)


def test_a_pick_with_no_free_copy_is_said_in_a_toast(page, store):
    store.picked = PICKED[:2]
    page.get_by_role("button", name="Add cards").click()
    page.fill("#picker-search", "orni")
    page.click("#picker-cards .picker-card")

    expect(page.locator(".toast")).to_have_text("No unassigned copies found")
    expect(page.locator("#add-cards-form .error")).to_have_count(0)


def test_a_refused_delete_is_said_in_a_toast(page, store):
    store.refuse["/api/binders/1"] = "the binder is gone"
    page.get_by_role("button", name="More").click()
    page.get_by_role("menuitem", name="Delete binder").click()
    page.click("#delete-binder")

    expect(page.locator(".toast")).to_have_text("the binder is gone")
    expect(page.locator("#delete-binder")).to_be_visible()


def test_a_refused_read_of_a_picks_copies_is_said_in_a_toast(page):
    page.route("**/api/collection/copies?*", lambda route: route.fulfill(
        status=500, content_type="application/json", body='{"error": "database is locked"}'))
    page.get_by_role("button", name="Add cards").click()
    page.fill("#picker-search", "orni")
    page.click("#picker-cards .picker-card")

    expect(page.locator(".toast")).to_have_text("database is locked")


def test_a_refused_pocket_save_is_said_in_a_toast_and_not_under_the_fields(page, store):
    store.refuse["/api/binders/1/cards/1"] = "no such pocket"
    sheet = _open_card(page, "Grizzly Bears")
    _pos(sheet, "page").fill("1")
    _pos(sheet, "page").press("Tab")
    _pos(sheet, "slot").fill("2")
    _pos(sheet, "slot").press("Enter")

    expect(page.locator(".toast")).to_have_text("no such pocket")
    expect(sheet.locator("#poserr")).to_have_text("")


def test_a_pocket_picked_in_the_pages_view_is_checked_and_outlined(page):
    page.click("#selbtn")
    pocket = _pocket(page, 1, 9)
    pocket.locator("[data-pick]").check()

    expect(pocket.locator("[data-pick]")).to_be_checked()
    expect(pocket).to_have_class("pocket tile picked")


def test_select_all_selects_every_shown_copy(page):
    page.click("#selbtn")
    page.click("#select-all")

    expect(page.locator("#selbar b")).to_have_text("3")


def test_moving_selected_copies_sends_their_ids_to_the_chosen_binder(page, store):
    _select(page, "Zebra")
    page.select_option("#move-target", "binder:2")

    expect(_row(page, "Zebra")).to_have_count(0)
    assert store.writes == [("POST", "/api/binders/2/cards/move", {"collection_ids": [3]})]


@pytest.mark.parametrize("accept", [False, True])
def test_moving_a_copy_a_deck_holds_asks_first_and_names_the_deck(page, store, accept):
    _select(page, "Grizzly Bears")
    page.select_option("#move-target", "binder:2")
    assert 'Grizzly Bears (deck "Burn")' in page.locator("#move-confirm").inner_text()
    assert store.writes == []

    page.get_by_role("button", name="Move" if accept else "Cancel", exact=True).click()

    expect(page.locator("#move-confirm")).to_have_count(0)
    if accept:
        expect(_row(page, "Grizzly Bears")).to_have_count(0)
    assert store.writes == ([("POST", "/api/binders/2/cards/move", {"collection_ids": [1]})] if accept else [])


def _sheet_lists_the_free_copy(page):
    expect(page.locator("#picker-search")).to_be_focused()
    row = page.locator("#picker-cards .picker-card")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Ornithopter")
    expect(row).to_contain_text("M10 #8 · nonfoil")
    expect(row.locator(".own")).to_have_text("2 free")


def test_add_cards_lists_the_free_copies_before_anything_is_typed(page, store):
    page.get_by_role("button", name="Add cards").click()

    _sheet_lists_the_free_copy(page)
    assert store.queries == ["is:unassigned status:owned"]


def test_filling_a_pocket_lists_the_free_copies_before_anything_is_typed(page):
    page.locator('[data-fill="1-3"]').click()

    _sheet_lists_the_free_copy(page)


def test_typing_narrows_the_list_and_a_pick_stays_marked_until_pressed_again(page):
    page.get_by_role("button", name="Add cards").click()
    row = page.locator("#picker-cards .picker-card")
    row.click()
    expect(page.locator("#add-picked")).to_have_text("Add 1 card")

    page.fill("#picker-search", "zzz")
    expect(row).to_have_count(0)
    expect(page.locator("#picker-note")).to_have_text("No free copies match.")
    page.fill("#picker-search", "orni")
    expect(row).to_have_attribute("aria-pressed", "true")

    row.click()

    expect(row).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#add-picked")).to_be_disabled()


def test_more_matches_than_one_page_are_counted_under_the_list(page, store):
    store.total = 1200

    page.get_by_role("button", name="Add cards").click()

    expect(page.locator("#picker-note")).to_have_text(
        "Showing 1 of 1,200 matches — narrow the search to see the rest")


def test_a_failed_search_says_why_and_leaves_no_earlier_row_to_pick(page):
    page.get_by_role("button", name="Add cards").click()
    expect(page.locator("#picker-cards .picker-card")).to_have_count(1)

    page.fill("#picker-search", "(")

    expect(page.locator(".toast")).to_have_text("Search failed: unbalanced parenthesis")
    expect(page.locator("#picker-note")).to_be_hidden()
    expect(page.locator("#picker-cards .picker-card")).to_have_count(0)


def test_the_free_copies_can_be_tapped_on_a_phone(browser, store):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    ctx.route("**/*", store.fulfill)
    page = ctx.new_page()
    page.goto("https://binder.test/binders/1")
    page.locator('[data-fill="1-3"]').tap()

    page.locator("#picker-cards .picker-card").tap()

    expect(page.locator("#add-picked")).to_have_text("Add 1 card")
    assert _fits(page)
    ctx.close()


def test_adding_a_pick_files_only_its_free_copies_and_counts_them(page, store):
    page.get_by_role("button", name="Add cards").click()
    page.fill("#picker-search", "orni")
    expect(page.locator("#picker-cards .own")).to_have_text(["2 free"])
    page.click("#picker-cards .picker-card")
    expect(page.locator("#add-picked")).to_have_text("Add 1 card")
    page.click("#add-picked")
    page.wait_for_selector("#add-cards-form", state="detached")

    assert store.queries[0] == "is:unassigned status:owned"
    assert store.queries[-1] == "(orni) is:unassigned status:owned"
    assert store.writes == [("POST", "/api/binders/1/cards", {"collection_ids": [9]})]


def test_deleting_the_binder_asks_first(page, store):
    page.get_by_role("button", name="More").click()
    page.get_by_role("menuitem", name="Delete binder").click()
    assert store.writes == []
    page.route("**/binders", lambda route: route.fulfill(status=200, body="gone"))
    page.click("#delete-binder")

    page.wait_for_url("https://binder.test/binders")
    assert store.writes == [("DELETE", "/api/binders/1", None)]


def test_the_menu_copies_the_list_and_opens_the_collection(page, context):
    context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.get_by_role("button", name="More").click()
    link = page.get_by_role("menuitem", name="Open in the collection")
    assert link.get_attribute("href") == "/collection?q=binder%3A%22Trade%20Binder%22"

    page.get_by_role("menuitem", name="Copy the card list").click()

    expect(page.locator(".toast")).to_have_text("Copied the card list")
    assert "1 Zebra (M10) 3" in page.evaluate("navigator.clipboard.readText()").splitlines()


@pytest.mark.parametrize("view", ["pages", "compact", "list", "grid"])
def test_the_page_fits_a_phone(page, view):
    page.set_viewport_size({"width": 390, "height": 844})
    _view(page, view)

    assert _fits(page)
    page.get_by_role("button", name="More").click()
    for name in ("Add cards", "Edit", "Delete binder…"):
        expect(page.get_by_role("menuitem", name=name, exact=True)).to_be_visible()
    if view == "list":
        row = _row(page, "Grizzly Bears")
        assert row.locator(".c-price a:visible").all_inner_texts() == ["$1.50"]


def test_removing_from_the_sheet_takes_the_copy_out_of_the_binder(page, store):
    sheet = _open_card(page, "Zebra")
    sheet.locator('[data-act="remove1"]').click()

    expect(page.locator(".cardsheet")).to_have_count(0)
    expect(_row(page, "Zebra")).to_have_count(0)
    assert store.writes == [("DELETE", "/api/binders/1/cards", {"collection_ids": [3]})]


def _copy_pane(page, name, copy_id):
    sheet = _open_card(page, name)
    sheet.locator(f'.copyrow[data-c="{copy_id}"] .cond').click()
    return sheet


def test_a_status_picked_in_the_sheet_is_sent(page, store):
    sheet = _copy_pane(page, "Zebra", 3)
    sheet.locator('[data-act="status"]').click()
    with page.expect_response("**/api/collection/3/dispose"):
        page.get_by_role("menuitem").filter(has_text=re.compile("sold", re.I)).click()

    assert store.writes == [("POST", "/api/collection/3/dispose", {"new_status": "sold"})]


def test_an_ordered_copy_is_marked_received_from_the_sheet(page, store):
    sheet = _copy_pane(page, LONG, 2)
    with page.expect_response("**/api/collection/2/receive"):
        sheet.locator('[data-act="receive"]').click()

    assert store.writes == [("POST", "/api/collection/2/receive", None)]


def test_a_copy_is_deleted_from_the_sheet_only_once_confirmed(page, store):
    sheet = _copy_pane(page, "Zebra", 3)
    page.once("dialog", lambda d: d.dismiss())
    sheet.locator('[data-act="copymore"]').click()
    page.get_by_role("menuitem", name="Delete copy").click()
    assert store.writes == []

    page.once("dialog", lambda d: d.accept())
    sheet.locator('[data-act="copymore"]').click()
    with page.expect_response("**/api/collection/3?confirm=true"):
        page.get_by_role("menuitem", name="Delete copy").click()

    assert store.writes == [("DELETE", "/api/collection/3", None)]


def test_a_copy_is_added_from_the_sheet(page, store):
    sheet = _open_card(page, "Zebra")
    with page.expect_response(lambda r: r.url.endswith("/api/collection") and r.request.method == "POST"):
        sheet.locator(".cardsheet-foot [data-act='add-one']").click()

    assert store.writes == [("POST", "/api/collection", {"printing_id": "p3", "finish": "nonfoil"})]
