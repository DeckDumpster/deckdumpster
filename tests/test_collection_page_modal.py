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
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.tenancy.apikey import NO_KEY_MESSAGE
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
        "condition": "Near Mint", "source": "manual",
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
    assert not {n for n, _ in loaded} & {"shared-card-modal", "shared-card-table"}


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
        out = {"id": 1}
    elif path == "/api/orders/1/cards":
        out = [{**CARD, "id": 5, "status": "owned", "condition": "Near Mint"}]
    elif path == "/api/card/by-set-cn":
        out = CARD
    elif path == "/api/card/page":
        printing = {**CARD, "finishes": json.loads(CARD["finishes"]), "tcg_price": None, "ck_price": None,
                    "copies": [{**COPY, "status_history": [], "value": None}]}
        out = {"card": CARD, "printing_id": "p-bolt", "printings": [printing], "cubes": []}
    elif path == "/api/card/p-bolt":
        out = {**CARD, **DETAIL}
    elif path.startswith("/api/price-history/"):
        out = {}
    elif path == "/api/settings":
        out = {}
    elif path == "/api/ingest2/search-card":
        out = {"candidates": [{**CARD, "finishes": ["nonfoil", "foil"], "owned": 2}]}
    elif path == "/api/ingest2/pending-disambiguation":
        out = [{"image_id": 7, "card_idx": 0, "image_filename": "x.jpg", "card_info": {},
                "candidates": []}]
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
        file = STATIC / "recent.html"
    elif path == "/disambiguate":
        file = STATIC / "disambiguate.html"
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
    """The copy sheet of one copy under "Your copies"."""
    _open_card(page, row)
    page.locator(f'.copyrow[data-c="{copy}"]').click()
    page.locator(".copysheet").wait_for()


def _copy_menu(page, button):
    """Open the copy sheet's menu under `button` and return its items."""
    page.locator(f'.copysheet [data-act="{button}"]').click()
    items = page.locator('[role="menu"] [role="menuitem"]')
    items.first.wait_for()
    return items


def _serve_json(page, pattern, body):
    page.route(pattern, lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(body)))


def _copy_is(page, **change):
    _serve_json(page, "**/api/collection/copies?*", [{**COPY, **change}])


def _dispose(page, label):
    _copy_menu(page, "status").filter(has_text=label).click()
    page.locator(".dispose-btn").click()


def test_opening_a_collection_card_shows_the_card_sheet_and_a_copy_opens_the_copy_sheet(page):
    _open_card(page)

    sheet = page.locator(".sheet")
    assert sheet.count() == 1
    expect(sheet.locator('a[title="Search s:m10"]').first).to_be_visible()
    expect(sheet.locator('[data-act="want-one"]')).to_be_visible()
    expect(sheet.locator('[data-act="add-one"]').first).to_be_visible()
    sheet.locator('.copyrow[data-c="5"]').click()
    for act in ("status", "edit", "copymore", "move"):
        expect(page.locator(f'.copysheet [data-act="{act}"]')).to_be_visible()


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
    assert "Delete copy…" not in _copy_menu(page, "copymore").all_inner_texts()


def test_the_copy_sheet_offers_exactly_what_the_server_says_a_copy_may_become(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "listed")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned", "sold"])
    monkeypatch.setitem(COPY, "status_allows_delete", False)
    _open_copy(page)

    assert _copy_menu(page, "status").all_inner_texts() == ["Unlist", "Sold"]


def _open_detail_copy(page):
    page.goto("https://collection.test/card/m10/146")
    page.locator('#copies .copyrow[data-c="5"] .cid').click()
    return page.locator(".sheet")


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


def test_the_card_sheets_copy_row_names_a_sold_copys_status(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "sold")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned"])
    _open_card(page)

    assert "sold" in page.locator('.copyrow[data-c="5"]').inner_text().lower()


def test_removing_a_held_card_from_an_order_shows_the_servers_refusal(page):
    refusal = "copy 5 is held by cube 'Keeper' (id 1); release it from the cube first"
    page.route("**/api/collection/5*", lambda route: route.fulfill(
        status=400, content_type="application/json", body=json.dumps({"error": refusal})))
    page.on("dialog", lambda dialog: dialog.accept())
    page.goto("https://collection.test/orders/1")
    page.locator(".ctable .trow .nm").click()

    page.locator(".sheet button", has_text="Remove from order").click()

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
    assert page.locator(".copysheet a[data-go]").inner_text() == "Vintage <Cube>"
    page.locator('.copysheet [data-act="move"]').click()

    assert page.locator(".copy-add-to-deck, .copy-add-to-binder, .copy-add-to-box").count() == 0
    with page.expect_response("**/api/cubes/7/release"):
        page.locator(".copy-release-cube").click()
    assert posts == [("https://collection.test/api/cubes/7/release", {"copy_ids": [5]})]


def test_card_detail_names_the_holding_cube_and_releases_from_it(page, monkeypatch):
    _hold(monkeypatch)
    posts = []

    def release(route):
        posts.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("**/api/cubes/7/release", release)
    sheet = _open_detail_copy(page)

    assert sheet.locator(".facts a[data-go]").inner_text() == "Vintage <Cube>"
    with page.expect_response("**/api/cubes/7/release"):
        sheet.get_by_role("button", name="Release from cube").click()
    assert posts == [{"copy_ids": [5]}]


def test_a_collection_row_names_and_links_its_cube(page, monkeypatch):
    _hold(monkeypatch)
    monkeypatch.setitem(CARD, "location", {"kind": "cube", "id": 7, "name": "Vintage <Cube>"})
    page.reload()

    for where in (".c-location a", ".c-name a.tag.cube"):
        link = page.locator(f'#vtbody {where}[href="/cubes/7"]')
        link.wait_for()
        assert link.inner_text() == "Vintage <Cube>"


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


@pytest.mark.parametrize("action,endpoint", [
    ("accReprocess(7)", "reset"),
    ("accDeleteCard(7, 'p-bolt')", "remove-card"),
])
def test_recent_shows_the_servers_refusal_of_an_ingest_correction(page, action, endpoint):
    refusal = "copy 5 is reserved by deck 'Burn' (id 1); release it from the deck first"
    alerts = []

    def answer(dialog):
        if dialog.type == "alert":
            alerts.append(dialog.message)
        dialog.accept()

    page.route(f"**/api/ingest2/{endpoint}", lambda route: route.fulfill(
        status=400, content_type="application/json", body=json.dumps({"error": refusal})))
    page.on("dialog", answer)
    page.goto("https://collection.test/recent")

    with page.expect_event("dialog", lambda d: d.type == "alert"):
        page.evaluate(f"void {action}")

    assert alerts == [refusal]


def test_upload_shows_the_servers_refusal_where_the_thumbnails_would_go(page):
    page.route("**/api/ingest2/upload", lambda route: route.fulfill(
        status=503, content_type="application/json", body=json.dumps({"error": NO_KEY_MESSAGE})))
    page.goto("https://collection.test/upload")

    page.locator("#file-input").set_input_files(
        files=[{"name": "card.jpg", "mimeType": "image/jpeg", "buffer": b"x"}])

    expect(page.get_by_text(NO_KEY_MESSAGE)).to_be_visible()
    assert page.locator(".image-card").count() == 0
    assert not page.get_by_text("View Recent Images").is_visible()


def test_upload_shows_the_accepted_photos_and_names_the_collisions(page):
    reply = {"uploaded": [{"id": 7, "filename": "card.jpg", "stored_name": "card.jpg"}],
             "collisions": ["held.jpg"]}
    page.route("**/api/ingest2/upload", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(reply)))
    page.goto("https://collection.test/upload")

    page.locator("#file-input").set_input_files(
        files=[{"name": "card.jpg", "mimeType": "image/jpeg", "buffer": b"x"}])

    expect(page.get_by_text("Already exists: held.jpg")).to_be_visible()
    expect(page.locator(".image-card")).to_have_count(1)
    expect(page.get_by_text("View Recent Images")).to_be_visible()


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
    if where == "card detail":
        page.goto("https://collection.test/card/m10/146")
        page.locator("#add").click()
    else:
        # The rows were fetched before the test set the card's finishes.
        page.reload()
        _open_card(page)
        page.locator('.sheet [data-act="add-one"]').last.click()


ADD_FORMS = ["card detail", "collection"]


@pytest.mark.parametrize("where", ADD_FORMS)
def test_an_add_posts_the_finish_condition_and_quantity_chosen(page, monkeypatch, where):
    monkeypatch.setitem(CARD, "finishes", '["nonfoil", "foil"]')
    posted = _capture_adds(page)
    _open_add_form(page, where)

    assert page.locator("#add-finish").input_value() == ""
    page.locator("#add-finish").select_option("foil")
    page.locator("#add-condition").select_option("Lightly Played")
    page.locator("#add-qty").fill("2")
    page.locator("#add-confirm-btn").click()
    page.wait_for_selector(".add-collection-form", state="detached")

    (body,) = posted
    assert (body["finish"], body["condition"], body["qty"]) == ("foil", "Lightly Played", 2)


@pytest.mark.parametrize("where", ADD_FORMS)
def test_a_one_finish_printing_is_preselected_with_near_mint(page, monkeypatch, where):
    monkeypatch.setitem(CARD, "finishes", '["etched"]')
    posted = _capture_adds(page)
    _open_add_form(page, where)

    page.locator("#add-confirm-btn").click()
    page.wait_for_selector(".add-collection-form", state="detached")

    (body,) = posted
    assert (body["finish"], body["condition"], body["qty"]) == ("etched", "Near Mint", 1)


def test_an_add_takes_every_wishlist_entry_it_fulfilled_off_the_collection_page(page):
    wishlist = [
        {"id": 1, "oracle_id": "bolt", "printing_id": "p-bolt", "name": "Lightning Bolt"},
        {"id": 2, "oracle_id": "bolt", "printing_id": None, "name": "Lightning Bolt"},
    ]
    page.route("**/api/wishlist*", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(wishlist)))
    page.route("**/api/collection", lambda route: route.fallback()
               if route.request.method != "POST" else route.fulfill(
                   status=200, content_type="application/json", body=json.dumps(
                       {"id": 9, "fulfilled_wishlist_id": 1, "fulfilled_wishlist_ids": [1, 2]})))

    def count():
        page.locator("#more-menu-btn").click()
        label = page.get_by_role("menuitem", name="Wishlist").text_content()
        page.keyboard.press("Escape")
        return label

    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()
    assert count() == "Wishlist (2)"
    _open_card(page)
    page.locator('.sheet [data-act="add-one"]').last.click()

    page.locator("#add-confirm-btn").click()
    page.wait_for_selector(".add-collection-form", state="detached")
    page.keyboard.press("Escape")

    assert count() == "Wishlist (0)"


_BADGE = """() => {
  document.getElementById('grid').innerHTML = '<div class="img-card done">'
    + '<span class="finish-badge" data-img-id="7" data-scryfall-id="p-bolt" data-finish="foil">F</span></div>';
  document.querySelector('#grid .finish-badge').click();
}"""

_SEARCH_PICK = """async () => {
  document.body.insertAdjacentHTML('beforeend',
    '<input id="acc-search-input-7" value="bolt"><div id="acc-candidates-7"></div>');
  await accSearchCard(7);
  document.querySelector('#acc-candidates-7 .acc-candidate').click();
}"""


@pytest.mark.parametrize("script", [_BADGE, _SEARCH_PICK], ids=["finish-badge", "search-pick"])
def test_recent_shows_the_servers_refusal_of_a_card_correction(page, script):
    refusal = "copy 5 is held by cube 'Keeper' (id 1); release it from the cube first"
    alerts = []

    def answer(dialog):
        alerts.append(dialog.message)
        dialog.accept()

    page.route("**/api/ingest2/search-card", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"candidates": [CARD]})))
    page.route("**/api/ingest2/correct", lambda route: route.fulfill(
        status=400, content_type="application/json", body=json.dumps({"error": refusal})))
    page.on("dialog", answer)
    page.goto("https://collection.test/recent")

    with page.expect_event("dialog"):
        page.evaluate(script)

    assert alerts == [refusal]


def _recent_lists(page, *statuses):
    """Load /recent over one waiting photo per border_status, numbered from 7."""
    photos = [{"id": 7 + i, "filename": f"{i}.jpg", "stored_name": f"{i}.jpg",
               "status": "READY_FOR_OCR", "border_status": status, "error_message": None,
               "cards": [], "crop": None} for i, status in enumerate(statuses)]
    page.route("**/api/ingest2/recent", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(photos)))
    page.goto("https://collection.test/recent")


def test_recent_says_recognition_is_off_instead_of_processing(page):
    _recent_lists(page, "recognition_off")
    note = page.get_by_text("Recognition is off: no API key set")

    expect(note).to_be_visible()
    expect(page.locator("#summary")).to_have_text("1 image(s): 1 recognition off")
    page.locator("#view-toggle").click()  # table view hides the grid overlays
    expect(note).to_be_visible()
    note.click()  # its detail panel: nothing has looked for cards in it
    expect(page.locator("#accordion-panel .card-title")).to_have_text(
        "Recognition is off: no API key set")


def test_recent_polls_a_processing_photo_and_not_one_with_recognition_off(page):
    _recent_lists(page, "recognition_off", "processing")

    expect(page.locator("#summary")).to_have_text("2 image(s): 1 processing, 1 recognition off")
    assert page.evaluate("[...activePolls.keys()]") == [8]


def test_recent_confirms_the_printing_and_finish_picked_from_the_card_field(page):
    sent = []

    def confirm(route):
        sent.append(json.loads(route.request.post_data))
        route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    page.route("**/api/ingest2/correct", confirm)
    page.goto("https://collection.test/recent")
    page.evaluate("""() => {
      document.body.insertAdjacentHTML('afterbegin',
        '<input id="acc-search-input-7"><input id="acc-set-input-7">');
      accWireSearch(7);
    }""")
    page.locator("#acc-search-input-7").fill("bolt")

    # The response, not the request: `confirm` has run only once there is one.
    with page.expect_response("**/api/ingest2/correct"):
        page.locator(".ac-item", has_text="foil").last.click()

    assert (sent[0]["printing_id"], sent[0]["finish"]) == ("p-bolt", "foil")


def test_tabbing_through_recents_prefilled_replace_field_picks_nothing(page):
    """A pick there replaces the filed copy, so a name the page filled in opens nothing."""
    sent = []
    page.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
    page.goto("https://collection.test/recent")
    page.evaluate("""() => {
      document.body.insertAdjacentHTML('afterbegin',
        '<input id="acc-search-input-7" value="bolt"><input id="acc-set-input-7">');
      accWireSearch(7);
    }""")
    page.locator("#acc-search-input-7").focus()
    page.wait_for_timeout(200)

    page.keyboard.press("Tab")

    assert sent == []


def test_disambiguate_selects_the_printing_picked_from_the_card_field(page):
    page.goto("https://collection.test/disambiguate")
    page.locator(".search-input").fill("bolt")

    page.locator(".ac-item", has_text="Lightning Bolt").click()

    assert page.locator('.candidate-row.selected[data-printing-id="p-bolt"]').count() == 1
    assert page.locator(".confirm-btn").is_enabled()


def _search_requests(page):
    sent = []
    page.on("request", lambda r: sent.append(json.loads(r.post_data))
            if r.url.endswith("/api/ingest2/search-card") else None)
    return sent


@pytest.mark.parametrize("act", ["button", "enter"])
def test_disambiguates_listing_search_keeps_its_matches_on_that_image(page, act):
    page.goto("https://collection.test/disambiguate")
    sent = _search_requests(page)
    field = page.locator(".search-input")
    field.fill("bolt")
    expect(page.locator(".ac-item")).to_have_count(1)
    sent.clear()

    with page.expect_response("**/api/ingest2/search-card"):
        if act == "enter":
            field.press("Enter")
        else:
            page.locator(".search-btn").click()

    assert sent == [{"query": "bolt", "image_id": 7, "card_idx": 0}]
    expect(page.locator(".candidate-row")).to_have_count(1)


def test_enter_on_a_highlighted_row_picks_it_and_runs_no_listing_search(page):
    page.goto("https://collection.test/disambiguate")
    sent = _search_requests(page)
    field = page.locator(".search-input")
    field.fill("bolt")
    expect(page.locator(".ac-item")).to_have_count(1)
    sent.clear()

    field.press("ArrowDown")
    field.press("Enter")

    expect(page.locator(".candidate-row.selected")).to_have_count(1)
    assert sent == []


def test_disambiguates_dropdown_is_not_cut_off_by_a_card_with_no_candidates(page):
    many = [{**CARD, "printing_id": f"p-{i}", "finishes": ["nonfoil"], "owned": 0} for i in range(5)]
    page.route("**/api/ingest2/search-card", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"candidates": many})))
    page.goto("https://collection.test/disambiguate")
    expect(page.locator(".candidates-list")).to_contain_text("No candidates found")
    page.locator(".search-input").fill("bolt")
    # The third row lies below the card block; a scroll-into-view would hide the clipping.
    row = page.locator(".ac-item").nth(2)
    box = row.bounding_box()

    # The bottom edge of the row is painted and hittable, not clipped by the card block.
    hit = page.evaluate("([x, y]) => !!document.elementFromPoint(x, y)?.closest('.ac-item')",
                        [box["x"] + 5, box["y"] + box["height"] - 2])

    assert hit


def test_disambiguates_listing_search_reports_a_refusal_and_can_be_retried(page):
    page.goto("https://collection.test/disambiguate")
    page.route("**/api/ingest2/search-card", lambda route: route.fulfill(
        status=500, content_type="application/json", body='{"error": "database is locked"}'))
    alerts = []
    page.on("dialog", lambda d: (alerts.append(d.message), d.accept()))
    page.locator(".search-input").fill("bolt")

    with page.expect_event("dialog"):
        page.locator(".search-btn").click()

    assert alerts == ["Search failed: database is locked"]
    expect(page.locator(".search-btn")).to_be_enabled()


def test_recents_listing_search_reports_a_refusal(page):
    page.route("**/api/ingest2/search-card", lambda route: route.fulfill(
        status=500, content_type="application/json", body='{"error": "database is locked"}'))
    alerts = []
    page.on("dialog", lambda d: (alerts.append(d.message), d.accept()))
    page.goto("https://collection.test/recent")
    page.evaluate("""() => {
      document.body.insertAdjacentHTML('afterbegin',
        '<input id="acc-search-input-7" value="bolt"><input id="acc-set-input-7">');
      accWireSearch(7);
    }""")

    with page.expect_event("dialog"):
        page.locator("#acc-search-input-7").press("Enter")

    assert alerts == ["Search failed: database is locked"]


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


def test_the_column_picker_offers_status_and_location_on_by_default(page):
    page.locator("#cols-btn").click()

    for key, label in (("status", "Status"), ("location", "Location")):
        chip = page.locator(f'.chip[data-col="{key}"]')
        assert chip.inner_text() == label
        assert chip.get_attribute("aria-pressed") == "true"


def test_a_column_choice_saved_before_status_and_location_existed_gains_them_once(page):
    page.evaluate("""localStorage.clear();
        localStorage.setItem('collectionCols', JSON.stringify(['name', 'price']))""")
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()
    headers = page.locator("#main .chead [data-sort]")
    assert [h.get_attribute("data-sort") for h in headers.all()] == ["name", "price", "status", "location"]

    _toggle(page, "location")
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()

    assert [h.get_attribute("data-sort") for h in headers.all()] == ["name", "price", "status"]


def _on_a_phone(page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.locator("#vtbody .trow .nm").wait_for()


def test_a_phone_shows_status_and_location_under_the_card_name(page, monkeypatch):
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


def test_a_phone_drops_the_two_columns_it_already_says_under_the_name(page, monkeypatch):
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
        page.locator(".dispose-price").fill("4.50")
    page.locator(".dispose-note").fill("at the shop")
    with page.expect_response("**/api/collection/5/dispose"):
        page.locator(".dispose-btn").click()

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
        page.locator(".dispose-btn").click()

    assert writes == [("POST", "/api/collection/5/dispose", {"new_status": status})]


def test_want_adds_the_printing_once_and_it_can_be_taken_off(page):
    writes = _sent(page)
    _open_card(page)
    with page.expect_response("**/api/wishlist"):
        page.locator('[data-act="want-one"]').click()
    remove = page.locator('[data-act="wl-remove"]')
    remove.wait_for()
    page.locator('.cardsheet [data-act="buy"]').click()
    page.get_by_role("menuitem", name="Add to wishlist").click()
    with page.expect_response("**/api/wishlist/9"):
        remove.click()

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
    monkeypatch.setitem(CARD, "location", MIXED)
    monkeypatch.setitem(CARD, "status", "mixed")
    _on_a_phone(page)

    assert page.locator("#vtbody .under.u-tablet").inner_text() == "Mixed \u00b7 2 places"


def test_a_wide_screen_leaves_status_and_location_to_their_columns(page, monkeypatch):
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
    ASKED.clear()

    with page.expect_response(lambda r: "sort=location" in r.url):
        page.locator('#main .chead [data-sort="location"]').click()

    assert ASKED[-1]["sort"] == ["location"]


def test_a_change_in_the_modal_updates_the_row_where_the_reader_is(page):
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

    page.locator(".dispose-btn").click()

    expect(page.locator('#vtbody .trow[data-i="360"] > .c-location')).to_have_text("Trade binder")
    assert page.evaluate("window.scrollY") == before


def test_assigning_a_copy_to_a_binder_in_the_modal_updates_its_row(page):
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
    page.locator('.copysheet [data-act="move"]').click()

    page.locator(".copy-add-to-binder").select_option("2")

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
    page.locator('.copyrow[data-c="5"]').click()
    _copy_menu(page, "status").filter(has_text="Listed").click()
    before = page.evaluate("window.scrollY")
    held["image_uri"] = "https://img.test/relisted.jpg"

    page.locator(".dispose-btn").click()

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
    page.locator('.copyrow[data-c="5"]').click()
    _copy_menu(page, "status").filter(has_text="Sold").click()
    held["total"] = 4

    page.locator(".dispose-btn").click()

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

    expect(page.locator(".cardsheet")).to_be_visible()


def test_the_card_sheet_shows_the_printings_rules_and_flavor_from_the_card_read(page):
    assert not set(DETAIL) & set(CARD)

    _open_card(page)

    assert page.locator(".cardsheet .rules").inner_text() == DETAIL["oracle_text"]
    assert page.locator(".cardsheet .flavor").inner_text() == DETAIL["flavor_text"]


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
    _json(page, "**/api/collection/copies?*", [{**COPY, **change}])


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

    page.locator('.copysheet [data-act="move"]').click()
    page.locator("select.copy-add-to-binder").select_option("2")
    expect(page.locator("select.copy-add-to-binder")).to_have_count(0)

    assert seen == [("POST", "/api/binders/2/cards", {"collection_ids": [5]})]


@pytest.mark.parametrize("act, item, change, expected", [
    ("receive", None, {"status": "ordered"}, ("POST", "/api/collection/5/receive", None)),
    ("copymore", "Delete copy", {}, ("DELETE", "/api/collection/5?confirm=true", None)),
    ("copymore", "Refinish from photo", {"image_id": 7, "image_md5": "abc"},
     ("POST", "/api/ingest2/refinish", {"image_id": 7})),
    ("copymore", "Re-run recognition", {"image_id": 7, "image_md5": "abc"},
     ("POST", "/api/ingest2/reset", {"image_id": 7})),
], ids=["receive", "delete", "refinish", "reprocess"])
def test_the_copy_sheet_sends_what_each_copy_action_asks(page, act, item, change, expected):
    _copy_is(page, **change)
    seen = _writes(page, re.compile(r".*/api/(collection/5|ingest2/).*"), {"received": True})
    _open_copy(page)

    if item:
        _copy_menu(page, act).filter(has_text=item).click()
    else:
        page.locator(f'.copysheet [data-act="{act}"]').click()
    if item:
        _answer(page, "Delete" if "Delete" in item else "Remove")
    page.wait_for_timeout(200)

    assert seen == [expected]


def test_a_sold_copy_is_not_offered_to_another_printing(page):
    _copy_is(page, status="sold", allowed_statuses=["owned"])
    _open_copy(page)

    _copy_menu(page, "copymore").filter(has_text="Change printing").click()

    expect(page.get_by_text("A sold copy can't change printing")).to_be_visible()
    assert page.locator(".printings").count() == 0


def test_a_received_copy_still_links_its_order_and_says_what_it_sold_for(page):
    _copy_is(page, order_id=1, seller_name="Card Shop", order_number="A-1",
             order_date="May 1, 2026", sale_price=12)
    _open_copy(page)

    facts = page.locator(".copysheet .facts")
    assert facts.locator('a[href="/orders/1"]').inner_text() == "Card Shop #A-1 (May 1, 2026)"
    assert "$12.00" in facts.inner_text()


def test_a_wishlist_card_outside_the_result_opens_with_its_prices(page):
    _json(page, "**/api/wishlist?*", [{"id": 1, "name": "Elsewhere", "oracle_id": "other",
                                       "printing_id": "p-other", "set_code": "m10",
                                       "collector_number": "9"}])
    _json(page, "**/api/card/p-other", {**CARD, **DETAIL, "printing_id": "p-other", "name": "Elsewhere",
                                        "oracle_id": "other", "tcg_price": "3.50", "ck_price": "1.25"})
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
    _copy_menu(page, "copymore").filter(has_text="Delete copy").click()
    _answer(page, "Cancel")
    assert seen == []
    page.keyboard.press("Escape")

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
    _serve_json(page, "**/api/collection/copies?*", [COPY, {**COPY, "id": 6}])
    seen = _writes(page, "**/api/collection/6/dispose")
    page.reload()
    _open_card(page)
    page.locator('.cardsheet [data-act="sell"]').click()
    page.get_by_role("menuitem", name=item).click()

    page.locator('.sheet .copy-pick[data-c="6"]').click()
    page.locator(".dispose-btn").click()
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

    with page.expect_event("pageerror"):
        page.locator('.copysheet [data-act="receive"]').click()

    expect(page.locator(".toast")).to_have_text("no such order")
    assert dialogs == []
    # The refusal still stops the action loudly, as it did behind the alert.
    assert page.errors == ["/api/collection/5/receive: HTTP 400"]
    page.errors.clear()


def test_another_printing_is_chosen_by_its_art(page):
    printing = {"set_code": "m11", "set_name": "Magic 2011", "collector_number": "149",
                "image_uri": "https://img.test/b.jpg", "owned_count": 0}
    _serve_json(page, "**/api/printings/by-oracle/*",
                [{**printing, "printing_id": COPY.get("printing_id", "p-bolt")}, {**printing, "printing_id": "p-new"}])
    seen = _writes(page, "**/api/collection/5")
    _open_copy(page)
    _copy_menu(page, "copymore").filter(has_text="Change printing").click()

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

    expect(page.locator(".cardsheet")).to_be_visible()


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
    _open_card(page)

    key = page.locator(".sheet .serieskey")
    expect(key).to_contain_text("TCGplayer foil")
    expect(key).to_contain_text("Card Kingdom buys foil at")
    assert page.locator(".sheet .chart path.line").count() == 2
