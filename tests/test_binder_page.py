"""The binder page: the binder's copies on the shared card list, with add, remove and move.

The real `binder.html` / `binder.js` / `container-page.js` in Chromium with the binder API answered by
`page.route`, as `test_cube_page.py` does.

To run: uv run pytest tests/test_binder_page.py -v
"""

import json
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}


def _copy(cid, name, **extra):
    return {"id": cid, "printing_id": f"p{cid}", "name": name, "type_line": "Creature — Bear",
            "cmc": 2, "mana_cost": "{1}{G}", "colors": '["G"]', "rarity": "common",
            "set_code": "m10", "set_name": "Magic 2010", "collector_number": str(cid),
            "finish": "nonfoil", "condition": "Near Mint", "status": "owned", "price": None,
            "layout": "normal", "frame_effects": None, "border_color": "black", "full_art": 0,
            "promo": 0, "image_uri": None,
            "deck_id": None, "deck_name": None, "cube_id": None, "cube_name": None,
            "page": None, "slot": None, **extra}


COPIES = [
    _copy(1, "Grizzly Bears", price=1.5, deck_id=5, deck_name="Burn"),
    _copy(2, "Ashcoat of the Shadow Swarm, the Extremely Long Named Card", price=7.25,
          status="ordered", cube_id=6, cube_name="Box", page=2, slot=1),
    _copy(3, "Zebra", status="sold", page=1, slot=9),
]
BINDER = {"id": 1, "name": "Trade Binder", "color": "blue", "binder_type": "9-pocket",
          "storage_location": None, "description": None, "card_count": 3, "total_value": 8.75,
          "slots_per_page": 9}
OTHER = {**BINDER, "id": 2, "name": "Foil Collection", "card_count": 0, "total_value": 0}
WRITES = []
#: /api/collection/copies answers: one copy held by a cube, one in a box, one free.
PICKED = [{"id": 8, "deck_id": None, "cube_id": 6, "binder_id": None, "box_id": None},
          {"id": 7, "deck_id": None, "cube_id": None, "binder_id": None, "box_id": 3},
          {"id": 9, "deck_id": None, "cube_id": None, "binder_id": None, "box_id": None}]


def _fulfill(route):
    req = route.request
    path = urlparse(req.url).path
    if req.method != "GET":
        WRITES.append((req.method, path, json.loads(req.post_data)))
        route.fulfill(status=200, content_type="application/json", body='{"ok": true, "count": 1}')
        return
    answers = {"/api/binders": [BINDER, OTHER], "/api/binders/1": BINDER, "/api/boxes": [],
               "/api/binders/1/cards": COPIES, "/api/collection/copies": PICKED,
               "/api/collection": {"total": 1, "rows": [{**_copy(8, "Ornithopter"), "qty": 2}]}}
    if path in answers:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answers[path]))
        return
    file = (STATIC / "binder.html" if path == "/binders/1"
            else STATIC / path.removeprefix("/static/") if path.startswith("/static/") else None)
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
    WRITES.clear()
    p.goto("https://binder.test/binders/1")
    p.wait_for_selector(".binder-line")
    yield p
    assert not errors, errors
    ctx.close()


def _row(page, copy_id):
    return page.locator(f'.binder-line[data-key="{copy_id}"]')


def _fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_row_shows_status_price_and_the_deck_or_cube_holding_the_copy(page):
    assert page.locator("#binder-value").inner_text() == "$8.75"

    first = _row(page, 1)
    assert first.locator(".copy-status").inner_text() == "Owned"
    assert first.locator(".price").inner_text() == "$1.50"
    assert first.locator(".holder a").get_attribute("href") == "/decks/5"
    assert _row(page, 2).locator(".copy-status").inner_text() == "Ordered"
    assert _row(page, 2).locator(".holder a").get_attribute("href") == "/cubes/6"
    assert _row(page, 3).locator(".holder").count() == 0
    assert _row(page, 3).locator(".price").inner_text() == ""


def test_the_shared_sort_orders_the_rows(page):
    page.select_option("#sort", "price")

    assert [r.get_attribute("data-key") for r in page.locator(".binder-line").all()] == ["2", "1", "3"]


def _order(page):
    return [r.get_attribute("data-key") for r in page.locator(".binder-line").all()]


def _field(page, copy_id, name):
    return _row(page, copy_id).locator(f".position-{name}")


def test_page_order_sorts_by_page_then_slot_with_unplaced_copies_last(page):
    page.select_option("#sort", "position")

    assert _order(page) == ["3", "2", "1"]
    assert page.locator(".type-group-header").count() == 0
    assert (_field(page, 2, "page").input_value(), _field(page, 2, "slot").input_value()) == ("2", "1")
    assert (_field(page, 1, "page").input_value(), _field(page, 1, "slot").input_value()) == ("", "")


def test_leaving_the_position_fields_saves_the_pair_and_resorts(page):
    page.select_option("#sort", "position")
    _field(page, 1, "page").fill("1")
    _field(page, 1, "page").press("Tab")
    assert WRITES == []
    assert page.locator("#card-error").inner_text() == ""

    _field(page, 1, "slot").fill("2")
    _field(page, 1, "slot").press("Enter")
    page.wait_for_function("document.querySelector('.binder-line').dataset.key === '1'")

    assert WRITES == [("PUT", "/api/binders/1/cards/1", {"page": 1, "slot": 2})]
    assert page.locator(".card-modal-overlay.active").count() == 0


def test_clearing_both_fields_clears_the_position(page):
    _field(page, 2, "page").fill("")
    _field(page, 2, "slot").fill("")
    with page.expect_response("**/api/binders/1/cards/2"):
        _field(page, 2, "slot").press("Enter")

    assert WRITES == [("PUT", "/api/binders/1/cards/2", {"page": None, "slot": None})]


def test_one_field_without_the_other_is_not_sent_and_says_so(page):
    _field(page, 1, "page").fill("4")
    _field(page, 1, "page").press("Enter")

    assert page.locator("#card-error").inner_text() == "Enter both a page and a slot, or clear both"
    assert WRITES == []


def test_a_save_that_returns_while_the_next_row_is_typed_leaves_that_row_alone(page):
    held = []
    page.route("**/api/binders/1/cards/2", lambda route: held.append(route))
    _field(page, 2, "slot").fill("3")
    _field(page, 2, "slot").press("Tab")
    _field(page, 1, "page").fill("4")

    with page.expect_response("**/api/binders/1/cards/2"):
        held[0].fulfill(status=200, content_type="application/json", body='{"ok": true}')
    page.wait_for_function("""document.querySelector(
        '.binder-line[data-key="2"] .position-slot').value === '3'""")

    assert page.locator("#card-error").inner_text() == ""
    assert WRITES == []
    assert _field(page, 1, "page").input_value() == "4"
    assert page.evaluate("document.activeElement.className") == "position-page"


def test_tabbing_on_from_a_reverted_edit_keeps_the_next_field(page):
    _field(page, 2, "slot").fill("3")
    _field(page, 2, "slot").fill("1")
    _field(page, 2, "slot").press("Tab")
    focused = page.evaluate("document.activeElement.tagName")

    assert focused != "BODY"
    assert WRITES == []


def test_a_grid_tile_edits_a_position_without_opening_the_card(page):
    page.click("#view-grid-btn")
    tile = page.locator('.grid-card[data-key="1"]')
    tile.locator(".position-page").click()
    tile.locator(".position-page").fill("3")
    tile.locator(".position-slot").fill("4")
    with page.expect_response("**/api/binders/1/cards/1"):
        tile.locator(".position-slot").press("Enter")

    assert WRITES == [("PUT", "/api/binders/1/cards/1", {"page": 3, "slot": 4})]
    assert page.locator(".card-modal-overlay.active").count() == 0


def test_the_edit_dialog_shows_and_sends_the_slots_per_page(page):
    page.click("#edit-binder")
    assert page.locator("#f-slots").input_value() == "9"

    page.fill("#f-slots", "12")
    page.click("#save-binder")
    page.wait_for_selector("#binder-modal.active", state="detached")

    assert [(m, p, body["slots_per_page"]) for m, p, body in WRITES] == [("PUT", "/api/binders/1", 12)]


def test_removing_selected_copies_sends_their_ids_to_this_binder(page):
    _row(page, 3).locator(".binder-select").check()
    page.click("#remove-selected")
    page.wait_for_function("!document.querySelector('.binder-select:checked')")

    assert WRITES == [("DELETE", "/api/binders/1/cards", {"collection_ids": [3]})]


def test_moving_selected_copies_sends_their_ids_to_the_chosen_binder(page):
    _row(page, 3).locator(".binder-select").check()
    page.select_option("#move-target", "2")
    page.click("#move-selected")
    page.wait_for_function("!document.querySelector('.binder-select:checked')")

    assert WRITES == [("POST", "/api/binders/2/cards/move", {"collection_ids": [3]})]


@pytest.mark.parametrize("accept,writes", [
    (False, []),
    (True, [("POST", "/api/binders/2/cards/move", {"collection_ids": [1]})]),
])
def test_moving_a_copy_a_deck_holds_asks_first_and_names_the_deck(page, accept, writes):
    asked = []

    def answer(dialog):
        asked.append(dialog.message)
        dialog.accept() if accept else dialog.dismiss()

    page.on("dialog", answer)
    _row(page, 1).locator(".binder-select").check()
    page.select_option("#move-target", "2")
    page.click("#move-selected")
    if accept:
        page.wait_for_function("!document.querySelector('.binder-select:checked')")

    assert 'Grizzly Bears (deck "Burn")' in asked[0]
    assert WRITES == writes


def test_copies_in_two_conditions_are_one_dropdown_row_with_their_total(page):
    rows = [{**_copy(8, "Ornithopter"), "qty": 2},
            {**_copy(8, "Ornithopter"), "condition": "Damaged", "qty": 1}]
    page.route("**/api/collection?*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"total": 2, "rows": rows})))
    page.click("#add-cards")
    page.fill("#picker-search", "orni")

    expect(page.locator("#picker-dropdown .ac-owned")).to_have_text(["3 owned"])


def test_adding_a_pick_files_only_its_free_copies(page):
    page.click("#add-cards")
    page.fill("#picker-search", "orni")
    page.wait_for_selector("#picker-dropdown .ac-item")
    assert _fits(page)
    page.click("#picker-dropdown .ac-item")
    page.click("#add-picked")
    page.wait_for_selector("#add-cards-modal.active", state="detached")

    assert WRITES == [("POST", "/api/binders/1/cards", {"collection_ids": [9]})]


@pytest.mark.parametrize("view,target", [("list", '.binder-line[data-key="1"] .mana-icons'),
                                         ("grid", '.grid-card[data-key="1"] .grid-card-name')])
def test_a_row_or_tile_opens_the_shared_card_modal(page, view, target):
    page.click(f"#view-{view}-btn")

    page.click(target)

    modal = page.locator(".card-modal-overlay.active")
    assert modal.locator("h2").inner_text() == "Grizzly Bears"
    assert page.locator(".card-modal-overlay.active .modal-links").is_visible()


@pytest.mark.parametrize("view", ["list", "grid"])
def test_the_page_fits_a_phone(page, view):
    page.click(f"#view-{view}-btn")

    assert _fits(page)
    assert page.locator(".holder a").count() == 2
