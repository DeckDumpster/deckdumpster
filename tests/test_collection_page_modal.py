"""The collection page is built from the design system's shared parts.

Tier 1 -- the served page is read through the real handler, and the page's
script runs in Chromium with its API answered by `page.route`, as
`test_cube_page.py` does.

To run: uv run pytest tests/test_collection_page_modal.py -v
"""

import contextlib
import http.client
import json
import re
import threading
from functools import partial
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import pytest
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.tenancy.apikey import NO_KEY_MESSAGE
from tests.card_page_answer import card_page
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
        "condition": "Near Mint", "source": None,
        "allowed_statuses": ["listed", "sold", "traded", "gifted", "lost", "removed", "ordered"],
        "status_allows_delete": True}


#: What /api/card says of the printing and the collection row does not.
DETAIL = {"oracle_text": "Lightning Bolt deals 3 damage to any target.",
          "flavor_text": "The sparkmage shrieked."}


def test_the_served_collection_page_is_built_from_the_design_systems_parts(tmp_path):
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

    loaded = re.findall(r'(?:src|href)="/static/([\w-]+)(?:\.[0-9a-f]+)?\.(css|js)"', body)
    assert {("tokens", "css"), ("components", "css"), ("components", "js"),
            ("card-parts", "js"), ("card-table", "js")} <= set(loaded)


#: Query strings /api/collection was asked with, per test.
ASKED = []

CUBES = [{"id": 7, "name": "Vintage <Cube>"}, {"id": 8, "name": "Pauper"}]
HELD_BY_CUBE = {"cube_id": 7, "cube_name": "Vintage <Cube>"}


def _fulfill(route):
    path = urlparse(route.request.url).path
    if path == "/api/collection":
        ASKED.append(parse_qs(urlparse(route.request.url).query))
        out = {"rows": [CARD], "total": 1, "total_qty": 1, "total_value": 0, "limit": 250, "offset": 0}
    elif path == "/api/collection/copies":
        out = [COPY]
    elif path == "/api/orders/1":
        out = {"id": 1, "created_at": "2026-01-01T00:00:00Z"}
    elif path == "/api/orders/1/cards":
        out = [{**CARD, "id": 5, "status": "owned", "condition": "Near Mint"}]
    elif path == "/api/card/by-set-cn":
        out = CARD
    elif path == "/api/card/page":
        printing = {**CARD, "finishes": json.loads(CARD["finishes"]), "tcg_price": None, "ck_price": None,
                    "flavor_text": DETAIL["flavor_text"], "copies": [{**COPY, "status_history": [], "value": None}]}
        out = {"card": {**CARD, "oracle_text": DETAIL["oracle_text"]}, "printing_id": "p-bolt", "printings": [printing], "cubes": []}
    elif path == "/api/card/p-bolt":
        out = {**CARD, **DETAIL}
    elif path.startswith("/api/price-history/"):
        out = {}
    elif path == "/api/settings":
        out = {}
    elif path == "/api/ingest2/search-card":
        out = {"candidates": [{**CARD, "finishes": ["nonfoil", "foil"], "owned": 2}]}
    elif path == "/api/cubes":
        out = CUBES
    elif path == "/api/ingest2/usage-stats":
        out = {"usage": {m: {"input": 0, "output": 0} for m in ("haiku", "sonnet", "opus")},
               "estimated_cost_usd": 0}
    elif path.startswith("/api/"):
        out = []
    else:
        out = None
    if out is not None:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(out))
        return
    if path == "/collection":
        file = STATIC / "collection.html"
    elif path == "/orders/1":
        file = STATIC / "order_detail.html"
    elif path.startswith("/card/"):
        file = STATIC / "card_detail.html"
    elif path == "/recent":
        file = STATIC / "review.html"
    elif path == "/upload":
        file = STATIC / "upload.html"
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
    p.errors = errors  # a test that provokes one takes it out
    p.route("**/*", _fulfill)
    p.goto("https://collection.test/collection")
    p.locator("#vtbody .trow .nm").first.wait_for()
    yield p
    assert not errors, errors
    ctx.close()


def _open_card(page, i=0):
    """Tap the i-th row's name: the shared card sheet."""
    page.locator(f'#vtbody .trow[data-i="{i}"] .nm').click()
    page.locator(".cardsheet").wait_for()


def _open_copy(page, copy=5, row=0):
    """The panel of one copy under "Your copies"."""
    _open_card(page, row)
    page.locator(f'.copyline[data-c="{copy}"] .cond').click()
    page.locator(".copypanel").wait_for()


def _copy_menu(page, button):
    """Open the copy sheet's menu under `button` and return its items."""
    page.locator(f'.copypanel [data-do="{button}"]').click()
    items = page.locator('[role="menu"] [role="menuitem"]')
    items.first.wait_for()
    return items


def _serve_json(page, pattern, body):
    page.route(pattern, lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(body)))


def _dispose_form(page):
    """The form that asks for a price or a note before a copy's status changes."""
    return page.locator(".sheet-form").last


#: What the card modal reads once it is open.
READS = {"card": "**/api/card/page?*", "prices": "**/api/price-history/**"}


def _hold_reads(page, *parts):
    """Hold those reads until each is let go: {part: [route, …]}."""
    held = {part: [] for part in parts}

    def hold(part):
        return lambda route: held[part].append(route)

    for part in parts:
        page.route(READS[part], hold(part))
    return held


def test_the_modal_opens_before_any_of_its_reads_is_in_and_keeps_its_shape_as_they_come(page):
    held = _hold_reads(page, *READS)
    sheet = page.locator(".sheet")

    _open_card(page)
    expect(sheet.locator("h2").first).to_have_text("Lightning Bolt")
    expect(sheet.locator(".side img")).to_have_attribute("src", CARD["image_uri"])
    expect(sheet.locator("[role=status]")).to_have_count(2)
    # Nothing is said of your copies that is not known yet, and none can be added.
    expect(sheet.get_by_text("You have no copy")).to_have_count(0)
    expect(sheet.locator('[data-act="add-one"]')).to_have_count(0)

    held["card"][0].fallback()
    expect(sheet.locator(".copyline[data-c]")).to_have_count(1)
    expect(sheet.locator(".rules")).to_have_text(DETAIL["oracle_text"])
    expect(sheet.locator(".flavor")).to_have_text(DETAIL["flavor_text"])
    expect(sheet.locator('[data-act="add-one"]')).to_be_visible()
    expect(sheet.locator("[role=status]")).to_have_count(1)
    held["prices"][0].fallback()
    expect(sheet.locator("[role=status]")).to_have_count(0)
    expect(sheet.locator("[role=alert]")).to_have_count(0)


@pytest.mark.parametrize("part", list(READS))
def test_a_read_that_answers_500_says_so_in_its_part_of_the_modal_and_can_be_tried_again(page, part):
    asked = []

    def broken_once(route):
        asked.append(1)
        if len(asked) == 1:
            route.fulfill(status=500, content_type="text/plain", body="Internal Server Error")
        else:
            route.fallback()

    page.route(READS[part], broken_once)
    _open_card(page)

    alert = page.locator(".sheet [role=alert]")
    expect(alert.locator("span")).to_have_text("Couldn't load this card (server error)")
    alert.get_by_role("button", name="Try again").click()
    expect(page.locator(".sheet [role=alert], .sheet [role=status]")).to_have_count(0)
    assert len(asked) == 2
    expect(page.locator(".sheet .rules")).to_have_text(DETAIL["oracle_text"])
    expect(page.locator(".sheet .copyline[data-c]")).to_have_count(1)


def test_a_double_click_on_a_card_opens_its_sheet_and_does_nothing_in_it(page):
    page.locator('#vtbody .trow[data-i="0"] .nm').dblclick()
    expect(page.locator(".cardsheet")).to_be_visible()

    # Near the edge, the second click falls on the backdrop, which closes a sheet.
    page.keyboard.press("Escape")
    expect(page.locator(".cardsheet")).to_have_count(0)
    page.locator('#vtbody .trow[data-i="0"]').dblclick(position={"x": 5, "y": 5})
    expect(page.locator(".cardsheet")).to_be_visible()
    assert page.url.endswith("/collection")


def test_a_read_that_comes_in_late_leaves_what_is_being_typed(page):
    held = _hold_reads(page, "prices")
    page.goto("https://collection.test/orders/1")
    page.locator(".ctable .trow .nm").click()
    paid = page.locator('.sheet [data-edit="purchase_price"]')
    paid.click()
    page.keyboard.type("12")

    held["prices"][0].fallback()
    page.wait_for_timeout(200)
    page.keyboard.type("5")
    expect(paid).to_have_value("125")

    paid.press("Tab")  # once the field is left, what came in is drawn
    expect(page.locator(".sheet [role=status]")).to_have_count(0)


def test_opening_a_collection_card_shows_the_modal_and_a_copy_opens_its_panel(page):
    _open_card(page)

    sheet = page.locator(".sheet")
    assert sheet.count() == 1
    expect(sheet.locator('a[title="Search s:m10"]').first).to_be_visible()
    expect(sheet.locator('[data-act="want"]')).to_be_visible()
    expect(sheet.locator('[data-act="add-one"]')).to_be_visible()
    # The collection is not a place a copy is in: there is one group, and no "other" copies.
    expect(sheet.locator(".rest h2")).to_have_text("Your copies")
    expect(sheet.locator(".here")).to_have_count(0)
    sheet.locator('.copyline[data-c="5"] .cond').click()
    for step in ("status", "more", "place"):
        expect(page.locator(f'.copypanel [data-do="{step}"]')).to_be_visible()


def test_escape_and_the_backdrop_each_close_the_card_sheet(page):
    for close in (
        lambda: page.keyboard.press("Escape"),
        lambda: page.locator(".scrim").click(position={"x": 5, "y": 5}),
    ):
        _open_card(page)
        close()
        page.wait_for_selector(".sheet", state="detached")


def test_clicking_the_set_in_the_card_sheet_searches_the_collection_for_it(page):
    _open_card(page)

    page.locator('.cardsheet a[title="Search s:m10"]').first.click()

    page.wait_for_url("**/collection?q=s%3Am10")
    expect(page.locator("#search-input")).to_have_value("s:m10")
    assert page.locator(".sheet").count() == 0


def test_a_sold_copy_offers_going_back_to_owned_in_the_copy_sheet(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "sold")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned"])
    monkeypatch.setitem(COPY, "status_allows_delete", False)
    _open_copy(page)

    assert _copy_menu(page, "status").all_inner_texts() == ["Back to owned"]
    page.keyboard.press("Escape")
    assert "Delete copy…" not in _copy_menu(page, "more").all_inner_texts()


def test_the_copy_sheet_offers_exactly_what_the_server_says_a_copy_may_become(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "listed")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned", "sold"])
    monkeypatch.setitem(COPY, "status_allows_delete", False)
    _open_copy(page)

    assert _copy_menu(page, "status").all_inner_texts() == ["Unlist", "Sold"]


def _open_detail_copy(page):
    page.goto("https://collection.test/card/m10/146")
    page.locator('#copies .copyrow[data-c="5"] .cond').click()
    return page.locator(".copypanel")


def test_card_detail_offers_a_removed_copy_back_and_shows_the_servers_refusal(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "removed")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned"])
    monkeypatch.setitem(COPY, "status_allows_delete", False)
    refusal = "copy 5 is reserved by deck 'Burn' (id 1); release it from the deck first"
    page.route("**/api/collection/5/dispose", lambda route: route.fulfill(
        status=400, content_type="application/json", body=json.dumps({"error": refusal})))
    sheet = _open_detail_copy(page)

    sheet.get_by_role("button", name="Status").click()
    offered = page.get_by_role("menuitem")
    assert offered.all_inner_texts() == ["Back to owned"]
    offered.click()
    page.locator(".sheet-form").get_by_role("button", name="Back to owned").click()

    expect(page.locator(".toast")).to_have_text(refusal)


def test_a_sold_copy_is_listed_as_sold_and_not_counted(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "sold")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned"])
    _open_card(page)

    expect(page.locator('.copyline[data-c="5"] .where')).to_have_text("Sold")
    expect(page.locator(".rest .stats")).to_have_text("none now")


def test_removing_a_held_card_from_an_order_shows_the_servers_refusal(page):
    refusal = "copy 5 is held by cube 'Keeper' (id 1); release it from the cube first"
    page.route("**/api/collection/5*", lambda route: route.fulfill(
        status=400, content_type="application/json", body=json.dumps({"error": refusal})))
    page.goto("https://collection.test/orders/1")
    page.locator(".ctable .trow .nm").click()

    page.locator('.sheet [data-do="more"]').click()
    page.get_by_role("menuitem", name="Delete copy…").click()
    _answer(page, "Delete")

    expect(page.locator(".toast")).to_have_text(refusal)
    expect(page.locator(".ctable .trow")).to_have_count(1)


def _hold(monkeypatch):
    for target in (CARD, COPY):
        for key, value in HELD_BY_CUBE.items():
            monkeypatch.setitem(target, key, value)


def test_a_cube_held_copy_names_its_cube_and_offers_release_instead_of_a_deck(page, monkeypatch):
    _hold(monkeypatch)
    posts = []

    def release(route):
        posts.append((route.request.url, route.request.post_data_json))
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("**/api/cubes/7/release", release)
    _open_copy(page)
    assert page.locator('.copypanel .pfacts a[href="/cubes/7"]').inner_text() == "Vintage <Cube>"
    with page.expect_response("**/api/cubes/7/release"):
        page.locator(".copypanel").get_by_role("button", name="Release from cube").click()
    assert posts == [("https://collection.test/api/cubes/7/release", {"copy_ids": [5]})]


def test_card_detail_names_the_holding_cube_and_releases_from_it(page, monkeypatch):
    _hold(monkeypatch)
    posts = []

    def release(route):
        posts.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("**/api/cubes/7/release", release)
    sheet = _open_detail_copy(page)

    assert sheet.locator('.pfacts a[href="/cubes/7"]').inner_text() == "Vintage <Cube>"
    with page.expect_response("**/api/cubes/7/release"):
        sheet.get_by_role("button", name="Release from cube").click()
    assert posts == [{"copy_ids": [5]}]


def test_a_collection_row_names_and_links_its_cube_in_location_only(page, monkeypatch):
    _toggle(page, "location")
    _hold(monkeypatch)
    monkeypatch.setitem(CARD, "location", {"kind": "cube", "id": 7, "name": "Vintage <Cube>"})
    page.reload()

    link = page.locator('#vtbody .c-location a[href="/cubes/7"]')
    link.wait_for()
    assert link.inner_text() == "Vintage <Cube>"
    expect(page.locator("#vtbody .c-name .line1 .tag")).to_have_count(0)


def test_an_unowned_wanted_row_says_so_in_status_and_on_its_second_line(page, monkeypatch):
    monkeypatch.setitem(CARD, "owned", False)
    _serve_json(page, "**/api/wishlist?*", [{"id": 1, "oracle_id": "bolt", "printing_id": None, "name": CARD["name"]}])
    page.reload()

    status = page.locator('#vtbody .c-status [data-q="is:wanted"]')
    expect(status).to_have_text("Wanted")
    expect(page.locator("#vtbody .c-name .line1 .tag")).to_have_count(0)

    page.set_viewport_size({"width": 800, "height": 900})
    line = page.locator('#vtbody .c-name .under [data-q="is:wanted"]')
    expect(line).to_be_visible()
    expect(line).to_have_text("Wanted")
    assert _asked_for(page, line.click) == "is:wanted"


def test_an_ordered_row_has_no_tag_beside_its_name(page, monkeypatch):
    monkeypatch.setitem(CARD, "status", "ordered")
    page.reload()

    expect(page.locator("#vtbody .c-status")).to_have_text("Ordered")
    expect(page.locator("#vtbody .c-name .line1 .tag")).to_have_count(0)


def _asked_for(page, act):
    """The `q` of the /api/collection request that ``act`` sets off."""
    with page.expect_request("**/api/collection?*") as asked:
        act()
    return parse_qs(urlparse(asked.value.url).query).get("q", [""])[0]


def test_a_value_no_suggestion_matches_is_typed_without_a_page_error(page):
    bar = page.locator("#search-input")
    bar.fill("deck:zzz")
    # Coming back to the bar asks for the same token's suggestions again.
    bar.blur()
    bar.focus()


def _more(page, item):
    page.locator("#more-menu-btn").click()
    page.get_by_role("menuitem", name=item).click()


def test_bulk_add_to_deck_leaves_out_the_copies_a_cube_holds(page):
    held, free = {**COPY, "id": 5, **HELD_BY_CUBE}, {**COPY, "id": 6}
    page.route("**/api/collection/copies?*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps([held, free])))
    page.route("**/api/decks", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps([{"id": 3, "name": "Burn"}])))
    posted = []

    def assign(route):
        posted.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("**/api/decks/3/cards", assign)
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()
    _more(page, "Select cards")
    page.locator("#vtbody [data-pick]").check()
    page.locator("#sel-deck-btn").click()
    page.locator("#assign-deck-select").select_option("3")
    with page.expect_response("**/api/decks/3/cards"):
        page.evaluate("assignSelectedToDeck()")

    assert posted[0]["collection_ids"] == [6]


def test_a_saved_view_keeps_a_typed_cube_term_and_applying_it_filters_again(page):
    saved = []

    def views(route):
        if route.request.method == "POST":
            saved.append(route.request.post_data_json)
            out = {"id": 1}
        else:
            out = [{"id": 1, "name": v["name"]} for v in saved]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(out))

    page.route("**/api/views", views)
    page.route("**/api/views/1", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(saved[0])))
    bar = page.locator("#search-input")
    assert _asked_for(page, lambda: bar.fill("cube:8")) == "cube:8"

    page.locator("#more-menu-btn").click()
    page.locator("#save-view").click()
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/views")):
        _answer(page, "Save", "Pauper only")
    page.wait_for_selector("#save-view", state="detached")
    assert json.loads(saved[0]["filters_json"]) == {"q": "cube:8"}

    _asked_for(page, lambda: bar.fill(""))
    page.locator("#more-menu-btn").click()

    assert _asked_for(page, lambda: page.locator("#view-select").select_option("1")) == "cube:8"
    expect(bar).to_have_value("cube:8")


def test_upload_shows_the_servers_refusal_and_adds_no_photo(page):
    page.route("**/api/ingest2/upload", lambda route: route.fulfill(
        status=503, content_type="application/json", body=json.dumps({"error": NO_KEY_MESSAGE})))
    page.goto("https://collection.test/upload")

    page.locator("#files").set_input_files(
        files=[{"name": "card.jpg", "mimeType": "image/jpeg", "buffer": b"x"}])

    expect(page.get_by_text(NO_KEY_MESSAGE)).to_be_visible()
    expect(page.locator(".shot")).to_have_count(0)


def test_upload_shows_each_photos_progress_and_names_the_collisions(page):
    stored = []

    def upload(route):
        held = b'filename="held.jpg"' in route.request.post_data_buffer
        if not held:
            stored.append({"id": 7, "filename": "card.jpg", "image_url": "/static/favicon-32.png",
                           "border_status": "processing", "no_card_found": False, "cards": []})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"uploaded": [] if held else [{"id": 7}], "collisions": ["held.jpg"] if held else []}))

    page.route("**/api/ingest2/upload", upload)
    page.route("**/api/ingest2/recent*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(stored)))
    page.goto("https://collection.test/upload")

    page.locator("#files").set_input_files(files=[
        {"name": name, "mimeType": "image/jpeg", "buffer": b"x"} for name in ("card.jpg", "held.jpg")])

    expect(page.get_by_text("Already added: held.jpg")).to_be_visible()
    expect(page.locator(".shot .badge")).to_have_text(["Reading"])

    stored[0]["border_status"] = "done"
    expect(page.locator(".shot .badge")).to_have_text(["Ready"], timeout=10_000)
    expect(page.locator(".shots .next")).to_have_text("Review 1 →")


def _capture_adds(page):
    """Record what each POST to the add endpoint carries; answer it as added."""
    posted = []

    def add(route):
        if route.request.method != "POST":
            route.fallback()
            return
        posted.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": 9}))

    page.route("**/api/collection", add)
    return posted


def _open_add_form(page, where):
    """The add form, one and the same from both."""
    if where == "card detail":
        page.goto("https://collection.test/card/m10/146")
        page.locator("#add").click()
    else:
        # The rows were fetched before the test set the card's finishes.
        page.reload()
        _open_card(page)
        page.locator('.sheet [data-act="add-one"]').click()
    return page.locator(".sheet-form")


ADD_FORMS = ["card detail", "collection"]


@pytest.mark.parametrize("where", ADD_FORMS)
def test_an_add_posts_the_finish_condition_and_quantity_chosen(page, monkeypatch, where):
    monkeypatch.setitem(CARD, "finishes", '["nonfoil", "foil"]')
    posted = _capture_adds(page)
    form = _open_add_form(page, where)

    assert form.locator("[name=finish]").input_value() == ""  # two finishes: neither is assumed
    form.locator("[name=finish]").select_option("foil")
    form.locator("[name=condition]").select_option("Lightly Played")
    form.locator("[name=qty]").fill("2")
    with page.expect_response(lambda r: r.request.method == "POST"):
        form.get_by_role("button", name="Add", exact=True).click()

    (body,) = posted
    assert (body["finish"], body["condition"], body["qty"]) == ("foil", "Lightly Played", 2)


@pytest.mark.parametrize("where", ADD_FORMS)
def test_a_one_finish_printing_is_preselected_with_near_mint(page, monkeypatch, where):
    monkeypatch.setitem(CARD, "finishes", '["etched"]')
    posted = _capture_adds(page)
    form = _open_add_form(page, where)

    with page.expect_response(lambda r: r.request.method == "POST"):
        form.get_by_role("button", name="Add", exact=True).click()

    (body,) = posted
    assert (body["finish"], body["condition"], body["qty"]) == ("etched", "Near Mint", 1)


def test_an_add_takes_every_wishlist_entry_it_fulfilled_off_the_collection_page(page):
    wishlist = [
        {"id": 1, "oracle_id": "bolt", "printing_id": "p-bolt", "name": "Lightning Bolt"},
        {"id": 2, "oracle_id": "bolt", "printing_id": None, "name": "Lightning Bolt"},
    ]
    page.route("**/api/wishlist*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(wishlist)))

    def add(route):
        if route.request.method != "POST":
            return route.fallback()
        wishlist.clear()  # the server fulfils both
        route.fulfill(json={"id": 9, "fulfilled_wishlist_id": 1, "fulfilled_wishlist_ids": [1, 2]})

    page.route("**/api/collection", add)

    def count():
        page.locator("#more-menu-btn").click()
        label = page.get_by_role("menuitem", name="Wishlist").text_content()
        page.keyboard.press("Escape")
        return label

    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()
    assert count() == "Wishlist (2)"
    _open_card(page)
    page.locator('.sheet [data-act="add-one"]').click()

    page.locator(".sheet-form").get_by_role("button", name="Add", exact=True).click()
    page.locator(".toast", has_text="Added Lightning Bolt").wait_for()
    expect(page.locator('.sheet [data-act="want"]')).to_have_text("Want")
    page.keyboard.press("Escape")

    assert count() == "Wishlist (0)"


def test_a_query_suggestion_already_known_is_offered_while_the_rest_are_still_loading(page):
    asked = []
    page.route("**/api/search-suggest*", lambda route: asked.append(route))
    page.locator("#search-input").fill("deck:")
    expect(page.locator("#ac-dropdown .ac-hint")).to_have_text(["Any deck"])

    page.press("#search-input", "Tab")
    expect(page.locator("#search-input")).to_have_value("deck:* ")

    page.locator("#search-input").fill("binder:")
    expect(page.locator("#ac-dropdown .ac-hint")).to_have_text(["Any binder"])
    asked[-1].fulfill(status=200, content_type="application/json", body='[{"value": "trades"}]')
    expect(page.locator("#ac-dropdown .ac-label")).to_have_text(["*", "trades"])


# ── Status and Location columns ──


def _toggle(page, *keys):
    """Choose columns. The control is a wider screen's, so a phone is widened for it."""
    size = page.viewport_size
    page.set_viewport_size({"width": 1280, "height": 900})
    page.locator("#cols-btn").click()
    for key in keys:
        page.locator(f'.chip[data-col="{key}"]').click()
    page.keyboard.press("Escape")
    page.set_viewport_size(size)


def _headers(page):
    return [h.get_attribute("data-sort") for h in page.locator("#main .chead [data-sort]").all()]


def _card_width(page):
    return page.locator("#vtbody .trow > .c-name").first.bounding_box()["width"]


def test_location_is_off_by_default_and_turning_it_on_narrows_the_card_column(page):
    assert page.locator('#main .chead [data-sort="status"]').count() == 1
    assert "location" not in _headers(page)
    wide = _card_width(page)

    _toggle(page, "location")
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()

    assert "location" in _headers(page)
    assert _card_width(page) < wide


def test_a_saved_column_choice_loses_location_once(page):
    page.evaluate("""localStorage.clear();
        localStorage.setItem('collectionCols', JSON.stringify(['name', 'price', 'status', 'location']))""")
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()
    assert _headers(page) == ["name", "price", "status"]

    _toggle(page, "location")
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()

    assert _headers(page) == ["name", "price", "status", "location"]


def test_a_long_collector_number_is_cut_on_one_line_and_whole_in_its_title(page, monkeypatch):
    cell = page.locator("#vtbody .trow > .c-cn")
    one_line = cell.bounding_box()["height"]
    monkeypatch.setitem(CARD, "collector_number", "NEO-175")
    page.reload()

    expect(cell.locator("[title]")).to_have_attribute("title", "NEO-175")
    assert cell.bounding_box()["width"] == 52
    assert cell.evaluate("e => e.scrollWidth > e.clientWidth && getComputedStyle(e).textOverflow") == "ellipsis"
    assert cell.bounding_box()["height"] == one_line


def _on_a_phone(page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()


def test_a_phone_shows_status_and_location_under_the_card_name(page, monkeypatch):
    _toggle(page, "location")
    monkeypatch.setitem(CARD, "location", {"kind": "binder", "id": 2, "name": "Trade binder"})
    monkeypatch.setitem(CARD, "status", "owned")
    _on_a_phone(page)

    line = page.locator("#vtbody .c-name .under.u-tablet")
    assert line.inner_text() == "Owned \u00b7 Trade binder"
    box = line.bounding_box()
    assert box["x"] + box["width"] <= 390
    assert line.locator("a").get_attribute("href") == "/binders/2"

    _toggle(page, "status", "location")

    assert page.locator("#vtbody .under.u-tablet").count() == 0


def test_an_ordered_row_carries_the_shared_standing_mark(page, monkeypatch):
    monkeypatch.setitem(CARD, "status", "ordered")
    _on_a_phone(page)

    color, shadow = page.locator("#vtbody .trow.st-ordered").evaluate(
        "e => [getComputedStyle(e.querySelector('.nm')).color, getComputedStyle(e).boxShadow]")
    assert color in shadow and "3px" in shadow


def test_a_phone_drops_the_two_columns_it_already_says_under_the_name(page, monkeypatch):
    _toggle(page, "location")
    monkeypatch.setitem(CARD, "location", {"kind": "binder", "id": 2, "name": "x" * 60})
    monkeypatch.setitem(CARD, "status", "owned")
    _on_a_phone(page)
    width = "document.documentElement.scrollWidth"

    for key in ("status", "location"):
        assert not page.locator(f"#vtbody .trow > .c-{key}").is_visible()
    with_them = page.evaluate(width)
    _toggle(page, "status", "location")

    assert with_them <= page.evaluate(width)


MIXED = {"kind": "mixed", "id": None, "name": "mixed", "places": [
    {"kind": "binder", "id": 2, "name": "Trade binder", "count": 2},
    {"kind": "unassigned", "id": None, "name": "Unassigned", "count": 1}]}


def test_a_phone_shows_the_whole_search_hint_and_the_whole_status_line(page, monkeypatch):
    monkeypatch.setitem(CARD, "location", MIXED)
    monkeypatch.setitem(CARD, "status", "owned")
    _on_a_phone(page)

    hint_room, hint_width = page.locator("#search-input").evaluate("""el => {
        const s = getComputedStyle(el), c = document.createElement('canvas').getContext('2d');
        c.font = s.font;
        return [el.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight),
                c.measureText(el.placeholder).width];
    }""")
    assert hint_width <= hint_room
    # The row's end is the design's 72px, which leaves the name column the rest.
    columns = page.locator("#vtbody .trow").first.evaluate("el => getComputedStyle(el).gridTemplateColumns")
    assert columns.split()[-1] == "72px"


def test_a_foil_tag_is_drawn_as_the_design_draws_it(page, monkeypatch):
    monkeypatch.setitem(CARD, "finish", "foil")
    page.reload()

    tag = page.locator("#vtbody .trow .tag.foil")
    drawn = tag.evaluate("el => { const s = getComputedStyle(el);"
                         " return [s.fontSize, s.paddingLeft, s.backgroundImage]; }")

    assert drawn[:2] == ["11px", "5px"]
    assert drawn[2].startswith("linear-gradient(120deg, rgba(255, 138, 138, 0.333)")


FINISHES = [("foil", "foil-fx"), ("etched", "etched-fx"), ("nonfoil", None)]


@pytest.mark.parametrize("finish, drawn", FINISHES)
def test_a_tile_and_a_rows_thumbnail_and_its_peek_show_the_copys_finish(page, monkeypatch, finish, drawn):
    monkeypatch.setitem(CARD, "finish", finish)

    def effects(root):
        return page.locator(f"{root} .foil-fx, {root} .etched-fx, {root}.foil-fx, {root}.etched-fx").evaluate_all(
            "els => els.map(e => [...e.classList].find(c => c.endsWith('-fx')))")

    page.reload()
    page.locator("#vtbody .trow .thumb img").hover()
    expect(page.locator(".peek .frame")).to_be_visible()
    assert effects("#vtbody .thumb") == effects(".peek .frame") == ([drawn] if drawn else [])
    page.goto("https://collection.test/collection?view=grid")
    page.locator(".tile img").wait_for()
    assert effects(".tile") == ([drawn] if drawn else [])
    if drawn:
        image, over = (page.locator(s).bounding_box() for s in (".tile img", f".tile .{drawn}"))
        assert image == over


@pytest.mark.parametrize("view, image", [("list", ".thumb img"), ("grid", ".tile img")])
def test_each_finish_changes_how_the_art_looks(page, monkeypatch, view, image):
    """Measured on flat art, since a class alone does not say the effect is painted over the image."""
    page.emulate_media(reduced_motion="reduce")
    art = "data:image/svg+xml," + quote('<svg xmlns="http://www.w3.org/2000/svg" width="488" height="680">'
                                        '<rect width="488" height="680" fill="#5a82aa"/></svg>')
    monkeypatch.setitem(CARD, "image_uri", art)
    left = {}
    for finish, _ in FINISHES:
        monkeypatch.setitem(CARD, "finish", finish)
        page.goto(f"https://collection.test/collection?view={view}")
        page.locator(image).wait_for()
        shot = Image.open(BytesIO(page.locator(image).screenshot())).convert("RGB")
        width, height = shot.size
        left[finish] = [shot.getpixel((width // 5 + dx, height * 2 // 3)) for dx in range(6)]  # clear of the glint

    def apart(a, b):
        return max(abs(x - y) for p, q in zip(left[a], left[b]) for x, y in zip(p, q))
    assert apart("nonfoil", "nonfoil") == 0
    assert min(apart("foil", "nonfoil"), apart("etched", "nonfoil"), apart("foil", "etched")) >= 12, left


def test_a_card_you_do_not_own_shows_no_finish(page, monkeypatch):
    monkeypatch.setitem(CARD, "finish", "foil")
    monkeypatch.setitem(CARD, "owned", False)
    page.goto("https://collection.test/collection?view=grid")
    page.locator(".tile img").wait_for()
    assert page.locator(".foil-fx").count() == 0


@pytest.mark.parametrize("finish, drawn", FINISHES)
def test_the_modal_shows_the_finish_of_the_copy_in_view(page, monkeypatch, finish, drawn):
    monkeypatch.setitem(COPY, "finish", finish)
    _open_card(page)
    frame = page.locator(".cardsheet .side .frame")
    expect(frame).to_have_class("frame fr-common")
    page.locator('.copyline[data-c="5"] .cond').click()
    expect(frame).to_have_class(f"frame fr-common {drawn}" if drawn else "frame fr-common")
    page.locator(".copypanel").get_by_role("button", name="Close").click()
    expect(frame).to_have_class("frame fr-common")


@pytest.mark.parametrize("motion, passes", [("no-preference", "foil-pass"), ("reduce", "none")])
def test_with_reduced_motion_a_foils_streak_stays_still(page, monkeypatch, motion, passes):
    monkeypatch.setitem(CARD, "finish", "foil")
    page.emulate_media(reduced_motion=motion)
    page.goto("https://collection.test/collection?view=grid")
    fx = page.locator(".tile .foil-fx")
    streak = "el => { const s = getComputedStyle(el, '::after'); return [s.animationName, s.animationIterationCount]; }"
    assert fx.evaluate(streak) == [passes, "1"]
    fx.hover()
    assert fx.evaluate(streak)[0] == (passes if passes == "none" else "foil-pass-again")


def test_the_foil_effect_is_written_once():
    rules = [f.name for f in STATIC.rglob("*") if f.suffix in (".css", ".html", ".js") for line in f.read_text().splitlines()
             if re.search(r"\.(foil|etched)-fx::before \{ background|--foil-sheen|foilwash|\.(tile|frame)\.foil[ :]", line)]
    assert rules == ["components.css", "components.css"]


def test_with_card_kingdom_the_only_price_source_a_row_shows_its_price(page, monkeypatch):
    monkeypatch.setitem(CARD, "tcg_price", "3.00")
    monkeypatch.setitem(CARD, "ck_price", "2.00")
    page.route("**/api/settings", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"price_sources": "ck"})))
    _on_a_phone(page)

    cell = page.locator("#vtbody .trow > .c-price").first
    expect(cell).to_contain_text("$2.00")
    expect(cell).not_to_contain_text("$3.00")
    expect(cell).not_to_contain_text("\u2014")


def _sent(page):
    """The writes the page makes from here on, as (method, path, body)."""
    writes = []

    def answer(route):
        request = route.request
        if request.method == "GET":
            route.fallback()
            return
        writes.append((request.method, urlparse(request.url).path, request.post_data_json))
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"id": 9, "printing_id": "p-bolt"}))

    page.route("**/api/**", answer)
    return writes


@pytest.mark.parametrize("label,status", [("sold", "sold"), ("listed", "listed")])
def test_a_status_change_in_the_copy_sheet_sends_the_price_and_note(page, label, status):
    writes = _sent(page)
    _open_copy(page)
    _copy_menu(page, "status").filter(has_text=re.compile(label, re.I)).click()
    if status == "sold":
        _dispose_form(page).locator("[name=price]").fill("4.50")
    _dispose_form(page).locator("[name=note]").fill("at the shop")
    with page.expect_response("**/api/collection/5/dispose"):
        _dispose_form(page).locator("[type=submit]").click()

    body = {"new_status": status, "note": "at the shop", **({"sale_price": 4.5} if status == "sold" else {})}
    assert writes == [("POST", "/api/collection/5/dispose", body)]


@pytest.mark.parametrize("act,status", [("marksold", "sold"), ("marklisted", "listed")])
def test_the_sell_menu_disposes_of_an_owned_copy(page, monkeypatch, act, status):
    monkeypatch.setitem(CARD, "ck_price", "2.00")
    page.reload()
    writes = _sent(page)
    _open_card(page)
    page.locator('.cardsheet [data-act="sell"]').click()
    page.get_by_role("menuitem", name=re.compile(f"mark {status}", re.I)).click()
    with page.expect_response("**/api/collection/5/dispose"):
        _dispose_form(page).locator("[type=submit]").click()

    assert writes == [("POST", "/api/collection/5/dispose", {"new_status": status})]


def test_want_adds_the_printing_and_it_can_be_taken_off(page):
    writes, wished = _sent(page), []
    page.route("**/api/wishlist?*", lambda route: route.fulfill(json=wished))
    _open_card(page)
    want = page.locator('.cardsheet-foot [data-act="want"]')
    wished.append({"id": 9, "oracle_id": "bolt", "printing_id": "p-bolt", "name": "Lightning Bolt", "notes": "cheap"})
    want.click()
    expect(want).to_have_text("Remove from wishlist")
    expect(page.locator(".wishline")).to_contain_text("cheap")
    wished.clear()
    want.click()
    expect(want).to_have_text("Want")

    assert writes == [
        ("POST", "/api/wishlist", {"name": "Lightning Bolt", "set_code": "m10", "collector_number": "146"}),
        ("DELETE", "/api/wishlist/9", None),
    ]


def test_the_price_column_is_the_width_the_design_gives_it(page):
    cell = page.locator("#vtbody .trow > .c-price").first
    assert cell.bounding_box()["width"] == 72


def test_the_view_toggle_shows_the_chosen_view_while_the_rows_load(browser):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    p.route("**/api/settings", lambda route: None)  # never answered
    p.goto("https://collection.test/collection?view=grid")

    expect(p.locator('[data-view="grid"]')).to_have_attribute("aria-pressed", "true")
    ctx.close()


def test_a_phone_says_mixed_once_when_status_and_location_both_differ(page, monkeypatch):
    _toggle(page, "location")
    monkeypatch.setitem(CARD, "location", MIXED)
    monkeypatch.setitem(CARD, "status", "mixed")
    _on_a_phone(page)

    assert page.locator("#vtbody .under.u-tablet").inner_text() == "Mixed \u00b7 2 places"


def test_a_wide_screen_leaves_status_and_location_to_their_columns(page, monkeypatch):
    _toggle(page, "location")
    monkeypatch.setitem(CARD, "location", {"kind": "deck", "id": 3, "name": "Burn"})
    monkeypatch.setitem(CARD, "status", "owned")
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()

    assert not page.locator("#vtbody .under.u-tablet").is_visible()


@pytest.mark.parametrize("location, text, href", [
    ({"kind": "deck", "id": 3, "name": "Burn"}, "Burn", "/decks/3"),
    ({"kind": "cube", "id": 7, "name": "Vintage <Cube>"}, "Vintage <Cube>", "/cubes/7"),
    ({"kind": "binder", "id": 2, "name": 'The "Good" Binder'}, 'The "Good" Binder', "/binders/2"),
    ({"kind": "box", "id": 5, "name": "Shoebox"}, "Shoebox", "/boxes/5"),
    ({"kind": "order", "id": 1, "name": "Card Shop #A-1"}, "In the mail \u00b7 Card Shop #A-1", "/orders/1"),
    ({"kind": "unassigned", "id": None, "name": "Unassigned"}, "Unassigned", None),
    (MIXED, "Mixed \u00b7 2 places", None),
], ids=lambda v: v["kind"] if isinstance(v, dict) else "")
def test_a_location_cell_links_to_the_holder(page, monkeypatch, location, text, href):
    _toggle(page, "location")
    monkeypatch.setitem(CARD, "location", location)
    monkeypatch.setitem(CARD, "status", "owned")
    page.reload()

    cell = page.locator("#vtbody .trow > .c-location")
    expect(cell).to_have_text(text)
    assert page.locator("#vtbody .trow > .c-status").inner_text() == "Owned"
    links = cell.locator("a")
    assert [a.get_attribute("href") for a in links.all()] == ([href] if href else [])
    if location["kind"] == "mixed":
        assert cell.locator("[title]").get_attribute("title") == "2\u00d7 Trade binder\n1\u00d7 Unassigned"


def test_choosing_the_location_header_sorts_on_the_server(page):
    _toggle(page, "location")
    ASKED.clear()

    with page.expect_response(lambda r: "sort=location" in r.url):
        page.locator('#main .chead [data-sort="location"]').click()

    assert ASKED[-1]["sort"] == ["location"]


def test_a_change_in_the_modal_updates_the_row_where_the_reader_is(page):
    _toggle(page, "location")
    placed = {"name": "Unassigned", "kind": "unassigned", "id": None}

    def rows(route):
        query = parse_qs(urlparse(route.request.url).query)
        offset = int(query["offset"][0])
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "rows": [{**CARD, "location": dict(placed)}
                     for _ in range(offset, min(offset + 250, 600))],
            "total": 600, "total_qty": 600, "total_value": 0,
            "limit": 250, "offset": offset,
        }))

    page.route("**/api/collection?*", rows)
    page.reload()
    page.locator("#vtbody .trow .nm").first.wait_for()
    # Past the first window, so the row on screen came from a later one.
    page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.6)")
    page.wait_for_function(
        "() => [...document.querySelectorAll('#vtbody .trow[data-i]:not([data-pending])')]"
        ".some(row => +row.dataset.i > 300)")
    _open_copy(page, row=360)
    _copy_menu(page, "status").filter(has_text="Listed").click()
    before = page.evaluate("window.scrollY")
    placed.update(name="Trade binder", kind="binder", id=2)

    _dispose_form(page).locator("[type=submit]").click()

    expect(page.locator('#vtbody .trow[data-i="360"] > .c-location')).to_have_text("Trade binder")
    assert page.evaluate("window.scrollY") == before


def test_assigning_a_copy_to_a_binder_in_the_modal_updates_its_row(page):
    _toggle(page, "location")
    placed = {"name": "Unassigned", "kind": "unassigned", "id": None}
    page.route("**/api/collection?*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({
            "rows": [{**CARD, "location": placed}], "total": 1, "total_qty": 1,
            "total_value": 0, "limit": 250, "offset": 0})))
    page.route("**/api/binders", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps([{"id": 2, "name": "Trade binder"}])))

    def assign(route):
        placed.update(name="Trade binder", kind="binder", id=2)
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("**/api/binders/2/cards", assign)
    page.reload()
    _open_copy(page)
    page.locator('.copypanel [data-do="place"]').click()

    page.locator('select[name="binder"]').select_option("2")

    expect(page.locator("#vtbody .trow > .c-location")).to_have_text("Trade binder")


def test_a_change_in_the_modal_redraws_the_grid_where_the_reader_is(page):
    held = {"image_uri": CARD["image_uri"]}

    def rows(route):
        offset = int(parse_qs(urlparse(route.request.url).query)["offset"][0])
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "rows": [{**CARD, **held} for _ in range(offset, min(offset + 250, 600))],
            "total": 600, "total_qty": 600, "total_value": 0,
            "limit": 250, "offset": offset,
        }))

    page.route("**/api/collection?*", rows)
    page.reload()
    page.locator("#view-grid-btn").click()
    page.wait_for_selector("#vgrid [data-i='0']")
    page.evaluate("window.scrollTo(0, 3000)")
    page.wait_for_function("() => !document.querySelector(\"#vgrid [data-i='0']\")")
    page.evaluate(
        "[...document.querySelectorAll('#vgrid [data-i]')]"
        ".find(el => el.getBoundingClientRect().top > 200).click()")
    page.locator('.copyline[data-c="5"] .cond').click()
    _copy_menu(page, "status").filter(has_text="Listed").click()
    before = page.evaluate("window.scrollY")
    held["image_uri"] = "https://img.test/relisted.jpg"

    _dispose_form(page).locator("[type=submit]").click()

    page.wait_for_selector("#vgrid img[src*='relisted']", state="attached")
    assert page.evaluate("window.scrollY") == before


def _more_columns(page, label):
    page.locator("#cols-btn").click()
    page.locator(".sheet .chip", has_text=label).click()
    page.keyboard.press("Escape")


def _answer(page, button, text=None):
    """Answer the page's own question sheet, typing `text` where it asks for one."""
    sheet = page.locator(".sheet").last
    if text is not None:
        sheet.locator("input").fill(text)
    sheet.get_by_role("button", name=button, exact=True).click()


def _no_browser_dialogs(page):
    """A browser confirm or prompt is dismissed and counted: the page asks for itself."""
    seen = []
    page.on("dialog", lambda dialog: (seen.append(dialog.message), dialog.dismiss()))
    return seen


def test_a_change_that_takes_a_row_out_of_the_result_removes_it_and_its_selection(page):
    held = {"total": 5}

    def rows(route):
        query = parse_qs(urlparse(route.request.url).query)
        offset = int(query["offset"][0])
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "rows": [CARD] * max(0, held["total"] - offset),
            "total": held["total"], "total_qty": held["total"], "total_value": 0,
            "limit": 250, "offset": offset,
        }))

    page.route("**/api/collection?*", rows)
    _more(page, "Select cards")
    page.wait_for_selector("#vtbody .trow[data-i='4'] .nm")
    page.locator("[data-selall]").check()
    # A tap on a row only selects while selecting, so the sheet is opened beneath it.
    page.evaluate("openCard(allCards[4])")
    page.locator('.copyline[data-c="5"] .cond').click()
    _copy_menu(page, "status").filter(has_text="Sold").click()
    held["total"] = 4

    _dispose_form(page).locator("[type=submit]").click()

    page.wait_for_selector("#vtbody .trow[data-i='4']", state="detached")
    assert page.locator("#vtbody .trow").count() == 4
    assert page.locator("#vtbody .trow[data-pending]").count() == 0
    assert not page.locator("[data-selall]").is_checked()


# ── The design-system page ──


def test_the_search_box_is_the_only_filter(page):
    assert page.locator("#cube-filter").count() == 0
    assert page.locator("#toolbar select").count() == 0

    page.locator("#more-menu-btn").click()
    assert [s.get_attribute("id") for s in page.locator("select").all()] == ["view-select"]
    page.get_by_role("menuitem", name="Select cards").click()
    page.locator("#vtbody [data-pick]").check()
    for button, ids in (("#sel-deck-btn", {"view-select", "assign-deck-select", "assign-deck-zone"}),
                        ("#sel-binder-btn", {"view-select", "assign-binder-select"})):
        page.locator(button).click()
        assert {s.get_attribute("id") for s in page.locator("select").all()} <= ids
        page.keyboard.press("Escape")


def test_compact_list_and_grid_show_lines_table_rows_and_tiles(page):
    page.locator("#view-compact-btn").click()
    expect(page.locator("#main .ctable.compact .trow")).to_have_count(1)
    assert page.locator("#main .trow .thumb").count() == 0

    page.locator("#view-table-btn").click()
    expect(page.locator("#main .ctable:not(.compact) .trow .thumb")).to_have_count(1)

    page.locator("#view-grid-btn").click()
    expect(page.locator("#main .tiles .tile")).to_have_count(1)
    shown = page.locator("#grid-size .stepper span")
    start = int(shown.inner_text())
    page.get_by_role("button", name="Fewer a row").click()
    assert int(shown.inner_text()) == start - 1
    assert page.locator("#vgrid").get_attribute("style") == f"--gcols:{start - 1}"
    page.get_by_role("button", name="More a row").click()
    assert int(shown.inner_text()) == start


@pytest.mark.parametrize("view, entry", [("table", ".trow .nm"), ("compact", ".trow .nm"), ("grid", ".tile")])
def test_a_tap_on_a_card_in_any_view_opens_the_card_sheet(page, view, entry):
    page.locator(f"#view-{view}-btn").click()

    page.locator(f"#main {entry}").first.click()



def test_the_modal_shows_the_printings_rules_and_flavor(page):
    assert not set(DETAIL) & set(CARD)

    _open_card(page)

    expect(page.locator(".cardsheet .rules")).to_have_text(DETAIL["oracle_text"])
    expect(page.locator(".cardsheet .flavor")).to_have_text(DETAIL["flavor_text"])


def test_a_printing_with_no_flavor_text_has_no_flavor_line(page, monkeypatch):
    monkeypatch.setitem(DETAIL, "flavor_text", None)

    _open_card(page)

    assert page.locator(".cardsheet .flavor").count() == 0


def test_flipping_a_double_faced_card_drops_the_front_faces_flavor(page, monkeypatch):
    monkeypatch.setitem(CARD, "layout", "transform")
    monkeypatch.setitem(CARD, "name", "Delver of Secrets // Insectile Aberration")
    page.reload()
    _open_card(page)
    expect(page.locator(".cardsheet .flavor")).to_have_count(1)

    page.locator('.cardsheet [data-act="flip"]').click()

    expect(page.locator(".cardsheet h2").first).to_contain_text("Insectile Aberration")
    assert page.locator(".cardsheet .flavor").count() == 0


@pytest.mark.parametrize("size", [(1280, 1400), (390, 900)], ids=["desktop", "phone"])
def test_flipping_to_a_longer_face_leaves_the_sheets_top_and_the_card_where_they_were(page, monkeypatch, size):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    monkeypatch.setitem(CARD, "layout", "transform")
    monkeypatch.setitem(CARD, "name", "Delver of Secrets // Insectile Aberration")
    monkeypatch.setitem(DETAIL, "oracle_text", "Flying\n//\n" + "It does one more thing.\n" * 30)
    monkeypatch.setitem(DETAIL, "flavor_text", None)
    page.reload()
    _open_card(page)
    expect(page.locator(".cardsheet [role=status]")).to_have_count(0)
    boxes = lambda: [page.locator(s).bounding_box() for s in (".sheet", ".cardsheet .frame", ".cardsheet .flip")]  # noqa: E731
    front, rules = boxes(), page.locator(".oracle").bounding_box()["height"]

    page.locator('.cardsheet [data-act="flip"]').click()

    assert page.locator(".oracle").bounding_box()["height"] > rules + 100
    assert [b["y"] for b in boxes()] == [b["y"] for b in front]


def _rows(page, rows, **envelope):
    def fulfill(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"rows": rows, "total": len(rows), "total_qty": len(rows), "total_value": 0,
             "limit": 250, "offset": 0, **envelope}))

    page.route("**/api/collection?*", fulfill)


_CONTRAST = """el => {
  const rgb = c => c.match(/[\\d.]+/g).map(Number);
  const lum = c => c.slice(0, 3).map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4)
    .reduce((s, v, i) => s + v * [.2126, .7152, .0722][i], 0);
  let node = el, back;
  for (; node; node = node.parentElement) {
    back = rgb(getComputedStyle(node).backgroundColor);
    if (back.length === 3 || back[3] === 1) break;
  }
  const [a, b] = [lum(rgb(getComputedStyle(el).color)), lum(back)].sort((x, y) => y - x);
  return (a + .05) / (b + .05);
}"""


def _collection_of_thirty(browser, theme, width, height):
    ctx = browser.new_context(viewport={"width": width, "height": height})
    ctx.add_init_script(f"localStorage.setItem('dd-theme', '{theme}')")
    p = ctx.new_page()
    p.route("**/*", _fulfill)
    rows = [{**CARD, "status": "owned", "location": {"kind": "unassigned", "id": None, "name": "Unassigned"}}
            for _ in range(30)]
    rows[3] = {**rows[3], "status": "mixed", "location": MIXED}
    _rows(p, rows, total_qty=10704, total_value=6767.65)
    p.goto("https://collection.test/collection")
    p.locator("#vtbody .trow .nm").first.wait_for()
    return ctx, p


_ABOVE_FOLD = """() => [...document.querySelectorAll('#vtbody .trow')].filter(row =>
  row.getBoundingClientRect().top >= 0 && row.querySelector('.nm').getBoundingClientRect().bottom <= innerHeight).length"""


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_both_themes_are_readable_and_keep_the_list_above_the_fold(browser, theme):
    ctx, p = _collection_of_thirty(browser, theme, 1440, 813)
    html = p.locator("html")
    assert html.get_attribute("data-theme") == (theme if theme == "light" else None)
    background = p.evaluate("getComputedStyle(document.body).backgroundColor")
    assert (background == "rgb(15, 16, 18)") == (theme == "dark"), background
    assert p.locator("#vtbody .nm").first.evaluate(_CONTRAST) >= 4.5
    assert p.locator("#search-input").evaluate(_CONTRAST) >= 4.5

    assert p.evaluate(_ABOVE_FOLD) >= 12
    boxes = [el.bounding_box() for el in p.locator("#toolbar > :visible").all()]
    assert max(b["y"] for b in boxes) < min(b["y"] + b["height"] for b in boxes), "toolbar wraps"
    toolbar = p.locator("#toolbar").bounding_box()
    assert p.locator("#vtbody .trow").first.bounding_box()["y"] >= toolbar["y"] + toolbar["height"]
    ctx.close()

    ctx, p = _collection_of_thirty(browser, theme, 390, 780)
    assert p.evaluate(_ABOVE_FOLD) >= 8
    expect(p.locator("#status")).to_have_text("10,704 cards, $6,767.65")
    ctx.close()


def test_every_column_starts_where_its_header_does(page):
    plain = {**CARD, "status": "owned", "tcg_price": "1.00", "ck_price": "0.50",
             "location": {"kind": "unassigned", "id": None, "name": "Unassigned"}}
    long = {**plain, "name": "Asmoranomardicadaistinaculdacar, the Underworld Cookbook's Own Chef " * 2,
            "finish": "foil", "tcg_price": None, "ck_price": None}
    _rows(page, [plain, long])
    page.reload()
    expect(page.locator("#vtbody .trow")).to_have_count(2)
    lefts = "cells => cells.map(c => Math.round(c.getBoundingClientRect().left))"

    header = page.locator("#main .chead > span").evaluate_all(lefts)

    for row in page.locator("#vtbody .trow").all():
        assert row.locator(":scope > span").evaluate_all(lefts) == header


def test_a_phone_never_scrolls_sideways_holds_every_header_action_and_one_price(page, monkeypatch):
    monkeypatch.setitem(CARD, "tcg_price", "12.50")
    monkeypatch.setitem(CARD, "ck_price", "4.25")
    monkeypatch.setitem(CARD, "name", "Asmoranomardicadaistinaculdacar " * 3)
    _on_a_phone(page)

    for view in ("table", "compact", "grid"):
        page.locator(f"#view-{view}-btn").click()
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, view
        if view != "grid":
            row = page.locator("#vtbody .trow").first.inner_text()
            assert row.count("$") == 1, (view, row)

    page.locator("#view-table-btn").click()
    page.locator("#more-menu-btn").click()
    sheet = page.locator(".sheet")
    for item in ("Wishlist (0)", "Select cards", "Save Current Query as View"):
        expect(sheet.get_by_text(item)).to_be_visible()
    expect(sheet.get_by_role("group", name="Image display")).to_be_visible()
    expect(sheet.locator("#view-select")).to_be_visible()
    # The columns apply from a tablet up.
    expect(sheet.get_by_text("Columns")).to_have_count(0)


def _json(page, pattern, body):
    page.route(pattern, lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(body)))


def _copy_is(page, **change):
    _copies_are(page, {**COPY, **change})


def _copies_are(page, *copies):
    """What both reads of the copies answer: the page's own and the card modal's."""
    _json(page, "**/api/collection/copies?*", copies)
    _json(page, "**/api/card/page?*", card_page(CARD, copies, **{**CARD, **DETAIL}))


def _writes(page, pattern, answer=None):
    """Record every write to `pattern` as (method, path, body); reads pass through."""
    seen = []

    def handle(route):
        request = route.request
        if request.method == "GET":
            route.fallback()
            return
        url = urlparse(request.url)
        seen.append((request.method, url.path + (f"?{url.query}" if url.query else ""),
                     request.post_data_json))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answer or {}))

    page.route(pattern, handle)
    return seen


def test_a_listed_copy_can_still_be_put_in_a_binder(page):
    _copy_is(page, status="listed")
    _json(page, "**/api/binders", [{"id": 2, "name": "Rares"}])
    seen = _writes(page, "**/api/binders/2/cards")
    page.reload()
    _open_copy(page)

    page.locator('.copypanel [data-do="place"]').click()
    with page.expect_response("**/api/binders/2/cards"):
        page.locator('select[name="binder"]').select_option("2")

    assert seen == [("POST", "/api/binders/2/cards", {"collection_ids": [5]})]


@pytest.mark.parametrize("act, item, change, expected", [
    ("receive", None, {"status": "ordered"}, ("POST", "/api/collection/5/receive", None)),
    ("more", "Delete copy", {}, ("DELETE", "/api/collection/5?confirm=true", None)),
    ("more", "Refinish from photo", {"image_id": 7, "image_md5": "abc"},
     ("POST", "/api/ingest2/refinish", {"image_id": 7})),
    ("more", "Re-run recognition", {"image_id": 7, "image_md5": "abc"},
     ("POST", "/api/ingest2/reset", {"image_id": 7})),
], ids=["receive", "delete", "refinish", "reprocess"])
def test_the_copy_sheet_sends_what_each_copy_action_asks(page, act, item, change, expected):
    _copy_is(page, **change)
    seen = _writes(page, re.compile(r".*/api/(collection/5|ingest2/).*"), {"received": True})
    _open_copy(page)

    if item:
        _copy_menu(page, act).filter(has_text=item).click()
    else:
        page.locator(f'.copypanel [data-do="{act}"]').click()
    if item:
        _answer(page, "Delete" if "Delete" in item else "Take them out")
    page.wait_for_timeout(200)

    assert seen == [expected]


def test_a_sold_copy_is_not_offered_to_another_printing(page):
    _copy_is(page, status="sold", allowed_statuses=["owned"])
    _open_copy(page)

    assert "Change printing…" not in _copy_menu(page, "more").all_inner_texts()


def test_a_received_copy_still_links_its_order_and_says_what_it_sold_for(page):
    _copy_is(page, order_id=1, seller_name="Card Shop", order_number="A-1",
             order_date="May 1, 2026", sale_price=12, source={"kind": "order", "id": 1, "name": "Card Shop #A-1"})
    _open_copy(page)

    facts = page.locator(".copypanel .pfacts")
    assert facts.locator('a[href="/orders/1"]').inner_text() == "Card Shop #A-1"
    assert "$12.00" in facts.inner_text()


def test_a_wishlist_card_outside_the_result_opens_with_its_prices(page):
    _json(page, "**/api/wishlist?*", [{"id": 1, "name": "Elsewhere", "oracle_id": "other",
                                       "printing_id": "p-other", "set_code": "m10",
                                       "collector_number": "9"}])
    other = {**CARD, "printing_id": "p-other", "name": "Elsewhere", "oracle_id": "other",
             "collector_number": "9", "tcg_price": "3.50", "ck_price": "1.25"}
    _json(page, "**/api/card/p-other", {**other, **DETAIL})
    _json(page, "**/api/card/page?*", card_page(other, [], **{**other, **DETAIL}))
    page.reload()
    page.locator("#vtbody .trow .nm").first.wait_for()

    _more(page, re.compile("Wishlist"))
    page.locator(".wl-entry").click()

    expect(page.locator('.sheet [data-act="buy"]')).to_contain_text("$3.50")


def _many(page, n=4):
    _rows(page, [{**CARD, "printing_id": f"p-{i}", "name": f"Card {i}"} for i in range(n)])
    page.reload()
    page.locator(f"#vtbody .trow[data-i='{n - 1}'] .nm").wait_for()


def test_while_selecting_a_tap_toggles_the_row_and_shift_extends_the_range(page):
    _many(page)
    _more(page, "Select cards")
    row = lambda i: page.locator(f"#vtbody .trow[data-i='{i}']")

    row(0).locator(".nm").click()
    expect(page.locator("#sel-count")).to_have_text("1 selected")
    assert page.locator(".cardsheet").count() == 0
    row(2).locator(".nm").click(modifiers=["Shift"])
    expect(page.locator("#sel-count")).to_have_text("3 selected")
    row(1).locator(".nm").click()
    expect(page.locator("#sel-count")).to_have_text("2 selected")
    row(3).press("Enter")
    expect(page.locator("#sel-count")).to_have_text("3 selected")

    page.locator("#view-grid-btn").click()
    page.locator(".tiles .tile[data-i='1']").click()
    expect(page.locator("#sel-count")).to_have_text("4 selected")
    assert page.locator(".cardsheet").count() == 0


@pytest.mark.parametrize("key, sort", [("type", "type"), ("condition", "condition")])
def test_the_type_and_condition_headers_sort_by_their_own_values(page, key, sort):
    if key == "condition":
        _more_columns(page, "Cond.")

    with page.expect_request("**/api/collection?*") as asked:
        page.locator(f'#main .chead [data-sort="{key}"]').click()

    assert parse_qs(urlparse(asked.value.url).query)["sort"] == [sort]


@pytest.mark.parametrize("column, key, first", [
    ("Price", "price", "desc"), ("TCG $", "tcg", "desc"), ("CK Buy $", "ck", "desc"),
    ("Added", "added", "desc"), ("Qty", "qty", "desc"), ("Set", "set", None),
])
def test_the_first_click_on_a_figure_sorts_it_highest_first(page, column, key, first):
    if column not in ("Price", "Set"):
        _more_columns(page, column)
    header = page.locator(f'#main .chead [data-sort="{key}"]')

    with page.expect_request("**/api/collection?*") as asked:
        header.click()
    assert parse_qs(urlparse(asked.value.url).query).get("order", [None]) == [first]

    with page.expect_request("**/api/collection?*") as again:
        header.click()
    assert parse_qs(urlparse(again.value.url).query).get("order", [None]) == [None if first else "desc"]


def test_deleting_a_copy_and_clearing_the_wishlist_ask_in_a_sheet(page):
    dialogs = _no_browser_dialogs(page)
    _serve_json(page, "**/api/wishlist?*", [{"id": 1, "name": "Bolt", "oracle_id": "o", "printing_id": None}])
    seen = _writes(page, re.compile(r".*/api/(collection/5|wishlist/1).*"))
    page.reload()
    _open_copy(page)
    _copy_menu(page, "more").filter(has_text="Delete copy").click()
    _answer(page, "Cancel")
    assert seen == []
    page.keyboard.press("Escape")  # the panel
    page.keyboard.press("Escape")  # the card sheet

    _more(page, re.compile("Wishlist"))
    page.locator("#wl-clear-all").click()
    _answer(page, "Remove")
    expect(page.locator(".wl-entry")).to_have_count(0)

    assert seen == [("DELETE", "/api/wishlist/1", None)]
    assert dialogs == []


def test_a_new_deck_for_the_selection_is_named_in_a_sheet(page):
    dialogs = _no_browser_dialogs(page)
    seen = _writes(page, re.compile(r".*/api/decks(/9/cards)?$"), {"id": 9})
    _copy_is(page)
    _more(page, "Select cards")
    page.locator("#vtbody [data-pick]").check()
    page.locator("#sel-deck-btn").click()
    page.locator("#assign-deck-select").select_option("__new__")
    page.locator("#assign-add").click()

    with page.expect_response("**/api/decks/9/cards"):
        _answer(page, "Create", "Burn")

    assert seen[0] == ("POST", "/api/decks", {"name": "Burn"})
    assert dialogs == []


@pytest.mark.parametrize("item, status", [("Mark a copy listed", "listed"), ("Mark a copy sold", "sold")])
def test_marking_a_copy_listed_or_sold_asks_which_of_the_owned_copies(page, item, status):
    _copies_are(page, COPY, {**COPY, "id": 6, "binder_id": 2, "binder_name": "Rares"})
    seen = _writes(page, "**/api/collection/6/dispose")
    page.reload()
    _open_card(page)
    page.locator('.cardsheet [data-act="sell"]').click()
    page.get_by_role("menuitem", name=item).click()

    page.get_by_role("menuitem", name="Rares").click()
    _dispose_form(page).locator("[type=submit]").click()
    page.wait_for_timeout(200)

    assert seen == [("POST", "/api/collection/6/dispose", {"new_status": status})]


def test_a_search_link_in_the_card_sheet_searches_this_page_in_place(page):
    page.locator("#view-compact-btn").click()
    page.evaluate("window.stayed = true")
    _open_card(page)

    assert _asked_for(page, lambda: page.locator('.cardsheet a[title="Search s:m10"]').first.click()) == "s:m10"

    expect(page.locator(".scrim")).to_have_count(0)
    expect(page.locator("#search-input")).to_have_value("s:m10")
    assert page.evaluate("window.stayed")
    expect(page.locator("#view-compact-btn")).to_have_attribute("aria-pressed", "true")


def test_a_refusal_is_said_in_a_toast_not_a_browser_alert(page):
    dialogs = _no_browser_dialogs(page)
    _copy_is(page, status="ordered")
    page.route("**/api/collection/5/receive", lambda route: route.fulfill(
        status=400, content_type="application/json", body=json.dumps({"error": "no such order"})))
    _open_copy(page)

    page.locator('.copypanel [data-do="receive"]').click()

    expect(page.locator(".toast")).to_have_text("no such order")
    expect(page.locator(".copypanel [data-do=receive]")).to_be_enabled()
    assert dialogs == []


def test_another_printing_is_chosen_by_its_art(page):
    printing = {"set_code": "m11", "set_name": "Magic 2011", "collector_number": "149",
                "image_uri": "https://img.test/b.jpg", "owned_count": 0}
    _serve_json(page, "**/api/printings/by-oracle/*",
                [{**printing, "printing_id": COPY.get("printing_id", "p-bolt")}, {**printing, "printing_id": "p-new"}])
    seen = _writes(page, "**/api/collection/5")
    _open_copy(page)
    _copy_menu(page, "more").filter(has_text="Change printing").click()

    page.locator('.printings [data-printing="p-new"]').click()
    expect(page.locator(".printings")).to_have_count(0)

    assert seen == [("PUT", "/api/collection/5", {"printing_id": "p-new"})]


@pytest.mark.parametrize("cell, term", [(".c-set [data-q^='s:']", "s:m10"), (".c-set [data-q^='r:']", "r:")])
def test_a_tap_on_a_value_in_a_row_searches_for_it_without_opening_the_card(page, cell, term):
    asked = _asked_for(page, lambda: page.locator(f"#vtbody {cell}").first.click())

    assert asked.startswith(term)
    expect(page.locator("#search-input")).to_have_value(asked)
    assert page.locator(".cardsheet").count() == 0


def test_share_links_the_selected_printings_and_want_adds_only_the_unwanted(page):
    wanted = {**CARD, "printing_id": "p-0", "name": "Card 0", "collector_number": "1"}
    other = {**CARD, "printing_id": "p-1", "name": "Card 1", "collector_number": "2"}
    _serve_json(page, "**/api/wishlist?*", [{"id": 1, "name": "Card 0", "oracle_id": "x", "printing_id": "p-0"}])
    _serve_json(page, "**/api/shorten?*", {"short_url": "https://s.test/abc"})
    seen = _writes(page, "**/api/wishlist/bulk", {"added": [], "errors": []})
    _rows(page, [wanted, other])
    page.reload()
    page.locator("#vtbody .trow .nm").first.wait_for()
    _more(page, "Select cards")
    page.locator("[data-selall]").check()

    with page.expect_request("**/api/shorten?*") as shortened:
        page.locator("#sel-share-btn").click()
    expect(page.locator("#sel-share-result a")).to_have_attribute("href", "https://s.test/abc")
    url = parse_qs(urlparse(shortened.value.url).query)["url"][0]
    assert parse_qs(urlparse(url).query)["q"] == ["(s:m10 cn:1) or (s:m10 cn:2)"]

    with page.expect_response("**/api/wishlist/bulk"):
        page.locator("#sel-want-btn").click()
    assert seen == [("POST", "/api/wishlist/bulk",
                     {"cards": [{"name": "Card 1", "set_code": "m10", "collector_number": "2"}]})]


def test_enter_on_a_wishlist_row_opens_the_card(page):
    _serve_json(page, "**/api/wishlist?*", [{"id": 1, "name": "Bolt", "oracle_id": "x", "printing_id": "p-bolt"}])
    page.reload()
    page.locator("#vtbody .trow .nm").first.wait_for()
    _more(page, re.compile("Wishlist"))

    page.locator(".wl-entry").press("Enter")



def test_a_set_keyrune_has_no_symbol_for_borrows_its_parents(page):
    _json(page, "**/api/collection?*", {"rows": [{**CARD, "set_code": "tsb"}], "total": 1,
                                        "total_qty": 1, "total_value": 0})
    page.reload()
    page.locator("#vtbody .trow .nm").first.wait_for()

    assert page.locator("#vtbody .ss-tsp").count() == 2  # the set and price cells
    _open_card(page)
    assert page.locator(".sheet .ss-tsp").count() >= 1
    assert page.locator(".ss-tsb").count() == 0


def test_a_foil_only_printing_still_charts_its_prices(page):
    days = [{"date": "2026-01-01", "price": 2.0}, {"date": "2026-02-01", "price": 3.0}]
    _json(page, "**/api/price-history/**", {"tcgplayer_foil": days, "cardkingdom_buylist_foil": days})
    _copies_are(page, {**COPY, "finish": "foil"})
    _open_card(page)

    key = page.locator(".sheet .serieskey")
    expect(key).to_contain_text("TCGplayer foil")
    expect(key).to_contain_text("Card Kingdom buys foil at")
    assert page.locator(".sheet .chart path.line").count() == 2


def test_the_modal_charts_the_finish_you_own_from_the_stores_you_price_by(page):
    days = [{"date": "2026-01-01", "price": 2.0}, {"date": "2026-02-01", "price": 3.0}]
    _json(page, "**/api/price-history/**", {f"{store}_{finish}": days for finish in ("normal", "foil")
                                            for store in ("tcgplayer", "cardkingdom_buylist")})
    _json(page, "**/api/settings", {"price_sources": "ck"})
    _open_card(page)

    expect(page.locator(".sheet .serieskey > span:not(:last-child)")).to_have_text(["Card Kingdom buys at"])
    page.locator(".sheet").get_by_role("button", name="All prices").click()
    expect(page.locator(".sheet .chart path.line")).to_have_count(4)
    page.keyboard.press("Escape")
    _open_card(page)
    expect(page.locator(".sheet .chart path.line")).to_have_count(4)  # the choice lasts while the page is open


# -- the Review page: every photo not yet filed, and the printing to file it as ----------

_PHOTO = ('<svg xmlns="http://www.w3.org/2000/svg" width="630" height="880">'
          '<rect width="630" height="880" fill="navy"/></svg>')


def _candidate(printing_id, number, price="0.18", finishes=("nonfoil", "foil"), name="Eclipsed Merrow"):
    return {"printing_id": printing_id, "name": name, "set_code": "ecl", "set_name": "Lorwyn Eclipsed",
            "collector_number": number, "rarity": "uncommon", "image_uri": "https://img.test/c.jpg",
            "finishes": list(finishes), "price": price, "artist": "Chris Rahn", "border_color": "black",
            "frame_effects": [], "full_art": False, "promo": False}


MERROWS = [_candidate("p-221", "221"), _candidate("p-339", "339", "0.24")]


def _slot(state="chosen", picked_by="recognition", candidates=MERROWS, name="Eclipsed Merrow"):
    pick = candidates[0] if candidates and state in ("chosen", "filed") else None
    return {"claude_name": name, "name": name, "ocr_name": name, "confidence": 0.91, "notes": "",
            "crop": {"x": 0, "y": 0, "w": 630, "h": 880}, "state": state,
            "picked_by": picked_by if pick else None,
            "printing_id": pick and pick["printing_id"], "set_code": "ECL",
            "collector_number": pick["collector_number"] if pick else "", "finish": "nonfoil",
            "candidates": candidates}


class Ingest:
    """The ingest routes over photos held in memory, keeping what the page sent them."""

    def __init__(self, page):
        self.photos, self.sent, self.refuse, self.gets = {}, [], {}, []
        page.route("**/api/ingest2/**", self._answer)
        page.route("**/api/ingest/image/*", lambda r: r.fulfill(
            status=200, content_type="image/svg+xml", body=_PHOTO))
        page.route("**/api/decks", lambda r: r.fulfill(json=[{"id": 3, "name": "Counter Blitz"}]))
        page.route("**/api/binders", lambda r: r.fulfill(json=[{"id": 4, "name": "Trade binder"}]))

    def add(self, photo_id, card=None, status="done", error=None, no_card=False):
        self.photos[photo_id] = {
            "id": photo_id, "filename": f"IMG_{photo_id}.jpg", "border_status": status,
            "error_message": error, "no_card_found": no_card, "cards": [card] if card else [],
            "md5": f"md5-{photo_id}",
            "image_url": f"/api/ingest/image/{photo_id}.jpg"}
        return photo_id

    def _listed(self):
        return sorted(self.photos.values(), key=lambda p: -p["id"])

    def _answer(self, route):
        url = urlparse(route.request.url)
        step = url.path.removeprefix("/api/ingest2/")
        if step in self.refuse:
            route.fulfill(status=400, json={"error": self.refuse[step]})
            return
        if route.request.method == "GET":
            self.gets.append(route.request.url)
            if step == "recent":
                wanted = parse_qs(url.query).get("id")
                route.fulfill(json=[p for p in self._listed()
                                    if not wanted or p["id"] == int(wanted[0])])
            elif step == "usage-stats":
                route.fulfill(json={"usage": {"haiku": {"input": 900, "output": 100},
                                              "sonnet": {"input": 0, "output": 0},
                                              "opus": {"input": 0, "output": 0}},
                                    "estimated_cost_usd": 0.42})
            else:
                route.fulfill(json={"ocr_result": [{"text": "Merrow", "confidence": 0.9, "bbox": {}}],
                                    "agent_trace": ["looked it up"], "claude_result": []})
            return
        body = route.request.post_data_json
        if step == "search-card":
            self.sent.append((step, body))
            route.fulfill(json={"candidates": [_candidate("p-found", "7", name="Found Card")]})
            return
        self.sent.append((step, body))
        photo = self.photos.get(body.get("image_id"))
        if step in ("confirm", "correct"):
            card = photo["cards"][0] if photo["cards"] else _slot("pending", candidates=[], name="")
            found = [_candidate("p-found", "7", name="Found Card")]
            chosen = next(c for c in card["candidates"] + found if c["printing_id"] == body["printing_id"])
            card.update(state="chosen", picked_by="person", printing_id=chosen["printing_id"],
                        name=chosen["name"], collector_number=chosen["collector_number"],
                        finish=body["finish"])
            if chosen not in card["candidates"]:
                card["candidates"] = [chosen, *card["candidates"]]
            photo.update(cards=[card], border_status="done", error_message=None, no_card_found=False)
        elif step == "skip":
            card = photo["cards"][0] if photo["cards"] else _slot("pending", candidates=[], name="")
            card.update(state="skipped", picked_by=None, printing_id=None)
            photo.update(cards=[card], border_status="done", error_message=None, no_card_found=False)
        elif step == "reset":
            photo.update(cards=[], border_status="processing", error_message=None, no_card_found=False)
        elif step == "delete":
            del self.photos[body["image_id"]]
        elif step == "batch-ingest":
            filed = [i for i, p in self.photos.items() if p["cards"] and (
                p["cards"][0]["state"] == "already_ingested"
                or (p["cards"][0]["state"], p["cards"][0]["picked_by"]) == ("chosen", "person"))]
            for image_id in filed:
                del self.photos[image_id]
        route.fulfill(json={"ok": True, "count": 1})

    def posted(self, step):
        return [body for name, body in self.sent if name == step]


@pytest.fixture
def ingest(page):
    return Ingest(page)


def _review(page, path="/recent"):
    page.goto(f"https://collection.test{path}")
    page.wait_for_selector("#item > *")


def _queue(page):
    """{section heading: the names listed under it}."""
    return page.locator("#queue section").evaluate_all(
        "ss => Object.fromEntries(ss.map(s => [s.querySelector('h2').firstChild.textContent,"
        " [...s.querySelectorAll('.nm')].map(n => n.textContent)]))")


def _open(page, photo_id):
    page.locator(f'#queue [data-go="{photo_id}"]').click()


def _one_of_each(ingest):
    ingest.add(9, _slot())
    ingest.add(8, _slot("pending", candidates=[], name="Unmatched"), status="needs_disambiguation")
    ingest.add(7, _slot("chosen", "person", name="Person Pick"))
    ingest.add(6, _slot("already_ingested", candidates=[], name="Again"))
    ingest.add(5, _slot("skipped", name="Skipped One"))
    ingest.add(4, status="processing")
    ingest.add(3, status="recognition_off")
    ingest.add(2, status="needs_disambiguation", no_card=True)
    ingest.add(1, status="error", error="the reader broke")


@pytest.mark.parametrize("path", ["/recent", "/process", "/disambiguate"])
def test_every_old_address_serves_the_review_page(tmp_path, path):
    handler = partial(BoundCrackPackHandler, None, str(STATIC), str(tmp_path / "nodb.sqlite"))
    httpd = cps.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection(*httpd.server_address, timeout=60)
        conn.request("GET", path)
        body = conn.getresponse().read().decode()
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)

    assert "<title>deckdumpster — review</title>" in body


def test_review_lists_each_photo_under_what_it_needs(page, ingest):
    _one_of_each(ingest)
    _review(page)

    assert _queue(page) == {
        "To review": ["Eclipsed Merrow", "Unmatched"],
        "Ready to file": ["Person Pick", "Again"],
        "Skipped": ["Skipped One"],
        "Recognising": ["IMG_4.jpg", "IMG_3.jpg"],
        "Failed": ["IMG_2.jpg", "IMG_1.jpg"],
    }
    expect(page.locator("#file")).to_have_text("File 1 card…")
    expect(page.locator('#queue [data-go="6"] .sub')).to_have_text("Already ingested")
    expect(page.locator('#queue [data-go="3"] .sub')).to_have_text(
        "Recognition is off: no API key set")
    expect(page.locator('#queue [data-go="2"] .sub')).to_have_text("No card found in the photo")
    expect(page.locator('#queue [data-go="1"] .sub')).to_have_text("the reader broke")
    expect(page.locator('.cand[aria-checked="true"]')).to_contain_text("221")
    expect(page.locator(".item .crop svg")).to_be_visible()
    _open(page, 8)
    expect(page.locator(".cand")).to_have_count(0)
    expect(page.locator(".searchrow input")).to_be_visible()
    _open(page, 6)
    expect(page.locator(".item .how")).to_contain_text("Already ingested")
    expect(page.locator(".searchrow, .cand")).to_have_count(0)


def test_a_photo_being_read_moves_to_review_when_its_reading_ends(page, ingest):
    ingest.add(1, status="processing")
    page.clock.install()
    _review(page)
    assert _queue(page) == {"Recognising": ["IMG_1.jpg"]}

    ingest.add(1, _slot())
    page.clock.run_for(3100)

    expect(page.locator("#queue h2")).to_have_text("To review1")


def test_a_photo_the_server_stops_listing_leaves_the_queue_and_is_not_rechecked(page, ingest):
    ingest.add(1, status="processing")
    page.clock.install()
    _review(page)

    del ingest.photos[1]
    page.clock.run_for(3100)

    expect(page.get_by_text("Nothing to review.")).to_be_visible()
    expect(page.locator("#queue")).to_be_empty()
    expect(page.locator(".phead .stats")).to_have_text("0 to review")
    asked = len([u for u in ingest.gets if "recent?id=1" in u])
    page.clock.run_for(9000)
    assert len([u for u in ingest.gets if "recent?id=1" in u]) == asked


def test_a_photo_added_elsewhere_appears_without_a_reload(page, ingest):
    page.clock.install()
    _review(page)
    ingest.add(1, _slot())

    page.clock.run_for(20100)

    expect(page.locator("#queue .nm")).to_have_text("Eclipsed Merrow")


@pytest.mark.parametrize("photo_id", [9, 8, 7, 6, 5, 4, 3, 2, 1])
def test_every_item_offers_the_photo_the_trace_reading_again_and_delete(page, ingest, photo_id):
    _one_of_each(ingest)
    _review(page)
    _open(page, photo_id)

    page.get_by_role("button", name="More for this photo").click()

    expect(page.locator(".menu-list [role=menuitem]")).to_have_text(
        ["Show the trace", "Show the whole photo", "Read it again…", "Delete photo…"])


def test_the_trace_and_the_whole_photo_open(page, ingest):
    ingest.add(1, _slot())
    _review(page)

    page.get_by_role("button", name="More for this photo").click()
    page.get_by_role("menuitem", name="Show the trace").click()
    expect(page.locator(".trace")).to_contain_text("looked it up")

    page.get_by_role("button", name="Show the whole photo").click()
    expect(page.locator(".sheet svg.full rect.cardbox")).to_be_visible()


def _menu(page, item):
    page.get_by_role("button", name="More for this photo").click()
    page.get_by_role("menuitem", name=item).click()


def test_a_photo_being_read_can_be_read_again_or_deleted_and_has_no_search(page, ingest):
    ingest.add(1, status="processing")
    _review(page)
    expect(page.locator(".searchrow")).to_have_count(0)

    _menu(page, "Read it again…")
    page.get_by_role("button", name="Read again").click()
    expect(page.locator(".sheet")).to_have_count(0)
    _menu(page, "Delete photo…")
    with page.expect_response("**/api/ingest2/delete"):
        page.locator(".sheet").get_by_role("button", name="Delete photo").click()

    expect(page.get_by_text("Nothing to review.")).to_be_visible()
    assert ingest.posted("reset") == [{"image_id": 1}]
    assert ingest.posted("delete") == [{"image_id": 1}]


def _search(page, text):
    page.get_by_role("textbox", name="Search for another printing").fill(text)
    page.get_by_role("button", name="Search", exact=True).last.click()
    expect(page.locator(".cand", has_text="Found Card")).to_be_visible()


def _file(page, to=""):
    page.locator("#file").click()
    sheet = page.locator(".sheet")
    sheet.locator("select").select_option(to)
    with page.expect_response("**/api/ingest2/batch-ingest"):
        sheet.locator(".btn-primary").click()


@pytest.mark.parametrize("status,kwargs", [
    ("recognition_off", {}),
    ("needs_disambiguation", {"no_card": True}),
    ("error", {"error": "the reader broke"}),
])
def test_a_printing_found_by_search_readies_a_photo_with_no_card_and_it_files(
        page, ingest, status, kwargs):
    ingest.add(1, status=status, **kwargs)
    _review(page)

    _search(page, "ECL 7")
    page.get_by_role("button", name="Confirm").click()

    expect(page.locator("#queue h2")).to_have_text("Ready to file1")
    expect(page.locator("#file")).to_have_text("File 1 card…")
    assert ingest.posted("confirm") == [
        {"image_id": 1, "card_idx": 0, "printing_id": "p-found", "finish": "nonfoil"}]
    _file(page)
    expect(page.locator("#queue h2")).to_have_count(0)


def test_a_photo_with_recognition_off_is_not_rechecked_and_shows_the_refusal_to_read_again(
        page, ingest):
    ingest.add(1, status="recognition_off")
    page.clock.install()
    _review(page)
    page.clock.run_for(9000)
    assert not [u for u in ingest.gets if "recent?id=1" in u]
    ingest.refuse["reset"] = NO_KEY_MESSAGE

    _menu(page, "Read it again…")
    page.get_by_role("button", name="Read again").click()

    expect(page.get_by_text(NO_KEY_MESSAGE)).to_be_visible()


@pytest.mark.parametrize("kwargs,status", [
    ({"no_card": True}, "needs_disambiguation"), ({"error": "the reader broke"}, "error")])
def test_a_skipped_failed_photo_stays_skipped_after_a_reload(page, ingest, kwargs, status):
    ingest.add(1, status=status, **kwargs)
    _review(page)

    page.get_by_role("button", name="Skip", exact=True).click()
    expect(page.locator("#queue h2")).to_have_text("Skipped1")
    page.reload()

    expect(page.locator("#queue h2")).to_have_text("Skipped1")
    assert ingest.posted("skip") == [{"image_id": 1, "card_idx": 0}]


def test_confirm_stores_the_pick_and_finish_and_opens_the_next_card(page, ingest):
    ingest.add(2, _slot())
    ingest.add(1, _slot(name="Scythe Tiger"))
    _review(page)

    page.locator('.cand[data-pick="1"]').click()
    page.get_by_role("button", name="Foil", exact=True).click()
    page.get_by_role("button", name="Confirm").click()

    expect(page.locator(".read h2")).to_have_text("Scythe Tiger")
    assert ingest.posted("confirm") == [
        {"image_id": 2, "card_idx": 0, "printing_id": "p-339", "finish": "foil"}]
    _open(page, 2)
    page.locator('.cand[data-pick="0"]').click()
    with page.expect_response("**/api/ingest2/correct"):
        page.get_by_role("button", name="Save change").click()
    assert ingest.posted("correct")[0]["printing_id"] == "p-221"


def test_only_the_finishes_of_the_picked_printing_can_be_chosen(page, ingest):
    ingest.add(1, _slot(candidates=[_candidate("p-1", "1", finishes=["foil"])]))
    _review(page)

    expect(page.get_by_role("button", name="Foil", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("button", name="Non-foil")).to_be_disabled()
    expect(page.get_by_role("button", name="Etched")).to_be_disabled()


def test_skip_stores_the_skip_and_unskip_opens_the_card_again(page, ingest):
    ingest.add(2, _slot())
    ingest.add(1, _slot(name="Scythe Tiger"))
    _review(page)

    page.get_by_role("button", name="Skip", exact=True).click()
    expect(page.locator(".read h2")).to_have_text("Scythe Tiger")
    assert ingest.posted("skip") == [{"image_id": 2, "card_idx": 0}]
    _open(page, 2)
    expect(page.locator(".cand, .searchrow")).to_have_count(0)

    page.get_by_role("button", name="Unskip").click()
    expect(page.locator(".cand")).to_have_count(2)
    expect(page.locator(".searchrow")).to_be_visible()
    page.get_by_role("button", name="Confirm").click()

    expect(page.locator('#queue section:has(h2:text("Ready to file")) .nm')).to_have_text(
        "Eclipsed Merrow")


def test_the_keys_pick_finish_compare_confirm_skip_and_move(page, ingest):
    ingest.add(3, _slot())
    ingest.add(2, _slot(name="Scythe Tiger"))
    ingest.add(1, _slot(name="Nourish"))
    _review(page)
    title = page.locator(".read h2")
    checked = page.locator('.cand[aria-checked="true"]')

    page.keyboard.press("2")
    expect(checked).to_contain_text("339")
    page.keyboard.press("f")
    expect(page.get_by_role("button", name="Foil", exact=True)).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("z")
    expect(page.locator(".sheet .cmp")).to_be_visible()
    page.keyboard.press("Escape")
    page.keyboard.press("j")
    expect(title).to_have_text("Scythe Tiger")
    page.keyboard.press("k")
    expect(title).to_have_text("Eclipsed Merrow")
    page.keyboard.press("Enter")
    expect(title).to_have_text("Scythe Tiger")
    assert ingest.posted("confirm") == [
        {"image_id": 3, "card_idx": 0, "printing_id": "p-339", "finish": "foil"}]
    page.keyboard.press("s")
    expect(title).to_have_text("Nourish")
    assert ingest.posted("skip") == [{"image_id": 2, "card_idx": 0}]


def test_keys_typed_into_the_search_do_nothing_else(page, ingest):
    ingest.add(2, _slot())
    ingest.add(1, _slot(name="Scythe Tiger"))
    _review(page)
    field = page.get_by_role("textbox", name="Search for another printing")
    field.click()

    field.press_sequentially("2fzsjk")

    expect(field).to_have_value("2fzsjk")
    expect(page.locator(".read h2")).to_have_text("Eclipsed Merrow")
    expect(page.locator('.cand[aria-checked="true"]')).to_contain_text("221")
    expect(page.locator(".sheet")).to_have_count(0)
    # The field asks for suggestions as it is typed in; nothing is decided.
    assert {step for step, _ in ingest.sent} == {"search-card"}


def test_a_suggested_printing_becomes_the_candidate_and_outlasts_a_recheck(page, ingest):
    ingest.add(1, _slot())
    page.clock.install()
    _review(page)
    field = page.get_by_role("textbox", name="Search for another printing")
    field.click()
    field.press_sequentially("ECL 7")
    expect(page.locator(".ac-item")).to_have_count(1)

    page.clock.run_for(25_000)
    expect(page.locator(".ac-item")).to_have_count(1)
    page.locator(".ac-item").click()

    expect(page.locator('.cand[aria-checked="true"]')).to_have_count(1)
    page.get_by_role("button", name="Confirm").click()
    expect(page.locator("#queue h2")).to_have_text("Ready to file1")
    assert ingest.posted("confirm")[0]["printing_id"] == "p-found"


@pytest.mark.parametrize("to,sent", [
    ("", {}), ("deck:3", {"assign_target": "deck:3"}), ("binder:4", {"assign_target": "binder:4"})])
def test_filing_sends_the_choice_and_leaves_what_was_not_confirmed(page, ingest, to, sent):
    ingest.add(3, _slot("chosen", "person", name="Person Pick"))
    ingest.add(2, _slot(name="Unreviewed"))
    ingest.add(1, _slot("skipped", name="Skipped One"))
    _review(page)

    _file(page, to)

    expect(page.locator("#queue h2")).to_have_count(2)
    assert _queue(page) == {"To review": ["Unreviewed"], "Skipped": ["Skipped One"]}
    assert ingest.posted("batch-ingest") == [sent]
    page.reload()
    page.wait_for_selector("#queue h2")
    assert _queue(page) == {"To review": ["Unreviewed"], "Skipped": ["Skipped One"]}


_REFUSAL = "copy 5 is held by cube 'Keeper' (id 1); release it from the cube first"


@pytest.mark.parametrize("step", [
    "confirm", "correct", "skip", "reset", "delete", "search-card", "batch-ingest"])
def test_a_refusal_shows_the_servers_words_and_leaves_the_card_as_it_was(page, ingest, step):
    ingest.add(2, _slot("chosen", "person", name="Person Pick"))
    ingest.add(1, _slot())
    ingest.refuse[step] = _REFUSAL
    _review(page)
    _open(page, 2 if step in ("correct", "batch-ingest") else 1)
    before = _queue(page)

    if step == "confirm":
        page.get_by_role("button", name="Confirm").click()
    elif step == "correct":
        page.locator('.cand[data-pick="1"]').click()
        page.get_by_role("button", name="Save change").click()
    elif step == "skip":
        page.get_by_role("button", name="Skip", exact=True).click()
    elif step == "reset":
        _menu(page, "Read it again…")
        page.get_by_role("button", name="Read again").click()
    elif step == "delete":
        _menu(page, "Delete photo…")
        page.locator(".sheet").get_by_role("button", name="Delete photo").click()
    elif step == "search-card":
        page.get_by_role("textbox", name="Search for another printing").fill("bolt")
        page.get_by_role("button", name="Search", exact=True).last.click()
    else:
        _file(page)

    expect(page.locator(".toast")).to_have_text(_REFUSAL)
    assert _queue(page) == before


def test_the_header_menu_holds_the_pages_and_the_recognition_cost(page, ingest):
    ingest.add(1, _slot())
    _review(page)

    page.locator("#head").get_by_role("button", name="More").click()

    expect(page.locator(".menu-list [role=menuitem]")).to_have_text(
        ["Add photos…", "Add by corners…", "Batches", "Recognition cost: ~$0.4200"])


def test_the_header_menu_shows_no_recognition_cost_before_it_is_known(page, ingest):
    page.route("**/api/ingest2/usage-stats", lambda route: None)  # never answers
    ingest.add(1, _slot())
    _review(page)

    page.locator("#head").get_by_role("button", name="More").click()

    expect(page.locator(".menu-list [role=menuitem]")).to_have_text(
        ["Add photos…", "Add by corners…", "Batches"])


def test_on_a_phone_review_does_not_scroll_and_its_menu_and_compare_work_by_tap(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", _fulfill)
    ingest = Ingest(page)
    ingest.add(2, _slot())
    ingest.add(1, _slot("chosen", "person", name="A very long card name that goes on and on and on"))
    _review(page)

    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    row = page.locator('.cand[data-pick="0"]')
    assert row.inner_text().count("$") == 1
    expect(row.locator(".key")).to_be_hidden()
    row.locator(".zoom").tap()
    expect(page.locator(".sheet .cmp")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.keyboard.press("Escape")
    page.locator("#head").get_by_role("button", name="More").tap()
    expect(page.locator(".menu-list [role=menuitem]")).to_have_text(
        ["File 1 card…", "Add photos…", "Add by corners…", "Batches", "Recognition cost: ~$0.4200"])
    page.get_by_role("menuitem", name="File 1 card…").tap()
    expect(page.locator(".sheet h2")).to_have_text("File 1 card")

    assert not errors, errors
    ctx.close()


def test_a_recheck_leaves_the_caret_where_the_person_is_typing(page, ingest):
    ingest.add(2, _slot())
    ingest.add(1, status="processing")
    page.clock.install()
    _review(page)
    field = page.locator(".searchrow input")
    field.press_sequentially("Merow")
    field.press("ArrowLeft")
    field.press("ArrowLeft")

    ingest.photos[2]["cards"][0]["notes"] = "read again"
    page.clock.run_for(20100)
    expect(page.locator(".item .notes")).to_have_text("read again")
    page.keyboard.type("r")

    expect(field).to_have_value("Merrow")


def test_the_file_button_counts_one_copy_for_an_image_uploaded_twice(page, ingest):
    ingest.add(2, _slot("chosen", "person"))
    ingest.add(1, _slot("chosen", "person"))
    for photo in ingest.photos.values():
        photo["md5"] = "same-bytes"
    _review(page)

    expect(page.locator("#file")).to_have_text("File 1 card…")



def test_a_phone_steps_between_cards_with_previous_and_next_and_swipes_in_compare(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page = ctx.new_page()
    page.route("**/*", _fulfill)
    ingest = Ingest(page)
    ingest.add(2, _slot())
    ingest.add(1, _slot(name="Scythe Tiger"))
    _review(page)
    title, position = page.locator(".read h2"), page.locator(".pos")

    expect(position).to_contain_text("1 of 2")
    page.get_by_role("button", name="Next", exact=True).tap()
    expect(title).to_have_text("Scythe Tiger")
    expect(position).to_contain_text("2 of 2")
    page.get_by_role("button", name="Previous", exact=True).tap()
    expect(title).to_have_text("Eclipsed Merrow")

    page.locator('.cand[data-pick="0"] .zoom').tap()
    page.locator(".sheet .cmp").evaluate("""cmp => {
        const at = x => new Touch({identifier: 1, target: cmp, clientX: x, clientY: 100});
        cmp.dispatchEvent(new TouchEvent('touchstart', {bubbles: true, touches: [at(300)]}));
        cmp.dispatchEvent(new TouchEvent('touchend', {bubbles: true, changedTouches: [at(60)]}));
    }""")
    expect(page.locator(".cmpfoot .num")).to_have_text("2 of 2")
    ctx.close()


@pytest.mark.parametrize("how", ["buttons", "keys"])
def test_the_printing_stepped_to_in_compare_is_the_one_picked_and_confirmed(page, ingest, how):
    ingest.add(1, _slot())
    _review(page)
    page.keyboard.press("z")

    if how == "buttons":
        page.get_by_role("button", name="Next printing").click()
        page.get_by_role("button", name="Previous printing").click()
        page.get_by_role("button", name="Next printing").click()
        page.get_by_role("button", name="Pick this").click()
    else:
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Enter")
    expect(page.locator(".sheet")).to_have_count(0)
    expect(page.locator('.cand[aria-checked="true"]')).to_contain_text("339")
    with page.expect_response("**/api/ingest2/confirm"):
        page.get_by_role("button", name="Confirm").click()

    assert ingest.posted("confirm")[0]["printing_id"] == "p-339"


def test_candidates_that_are_not_the_card_read_offer_a_search_for_the_name_read(page, ingest):
    ingest.add(1, _slot(candidates=[_candidate("p-9", "9", name="Other Card")]))
    _review(page)
    expect(page.locator(".mismatch")).to_contain_text("Other Card")

    page.get_by_role("button", name="Search Eclipsed Merrow").click()

    expect(page.locator(".cand", has_text="Found Card")).to_be_visible()
    (body,) = ingest.posted("search-card")
    assert "Eclipsed Merrow" in body.values()


def test_a_foil_copy_shows_a_star_and_the_sheets_panel_opens_above_buy_and_closes(page, monkeypatch):
    monkeypatch.setitem(COPY, "finish", "foil")
    _open_card(page)
    assert "✦" in page.locator('.copyline[data-c="5"] .cond').inner_text()
    page.locator('.copyline[data-c="5"] .cond').click()
    panel = page.locator(".side .cap .copypanel")
    expect(panel).to_be_visible()
    assert panel.bounding_box()["y"] < page.locator(".buyrow").bounding_box()["y"]

    panel.get_by_role("button", name="Close").click()
    expect(page.locator(".copypanel")).to_have_count(0)
    page.locator('.copyline[data-c="5"] .cond').click()
    page.keyboard.press("Escape")
    expect(page.locator(".copypanel")).to_have_count(0)


def test_on_a_phone_the_sheets_panel_opens_under_the_tapped_row(page):
    page.set_viewport_size({"width": 390, "height": 844})
    _open_card(page)
    row = page.locator('.copyline[data-c="5"]')
    row.locator(".cond").click()
    panel = page.locator(".copypanel")
    expect(panel).to_be_visible()
    assert panel.bounding_box()["y"] >= row.bounding_box()["y"] + row.bounding_box()["height"] - 1
    assert page.locator(".copyline + .copypanel").count() == 1
