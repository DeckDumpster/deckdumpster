"""The collection page opens a card in the shared card modal, not a modal of its own.

Tier 1 -- the served page is read through the real handler, and the page's
script runs in Chromium with its API answered by `page.route`, as
`test_cube_page.py` does.

To run: uv run pytest tests/test_collection_page_modal.py -v
"""

import contextlib
import http.client
import json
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


def test_the_served_collection_page_uses_the_shared_modal_and_has_none_of_its_own(tmp_path):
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

    assert "shared-card-modal" in body and ".js" in body
    assert 'src="/static/shared-card-modal' in body
    assert 'id="card-modal-overlay"' not in body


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
    elif path == "/api/settings":
        out = {}
    elif path == "/api/ingest2/search-card":
        out = {"candidates": [{**CARD, "finishes": ["nonfoil", "foil"], "owned": 2}]}
    elif path == "/api/cubes":
        out = CUBES
    elif path == "/api/ingest2/usage-stats":
        out = {"usage": {m: {"input": 0, "output": 0} for m in ("haiku", "sonnet", "opus")},
               "estimated_cost_usd": 0}
    elif path.startswith("/api/") and path != "/api/price-history":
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
    elif path == "/ingest-corners":
        file = STATIC / "ingest_corners.html"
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
    p.route("**/*", _fulfill)
    p.goto("https://collection.test/collection")
    p.wait_for_selector(".collection-table tbody tr .card-name")
    yield p
    assert not errors, errors
    ctx.close()


def test_opening_a_collection_card_shows_the_shared_modal_with_its_collection_controls(page):
    page.locator(".collection-table tbody tr .card-name").first.click()

    page.wait_for_selector(".card-modal-overlay.active")
    overlay = page.locator(".card-modal-overlay")
    assert overlay.count() == 1
    assert overlay.locator('[data-filter-type="set"]').count() == 1
    assert overlay.locator("#modal-want-btn").count() == 1
    assert overlay.locator("#modal-add-btn").count() == 1
    page.wait_for_selector(".card-modal-overlay.active #copies-container .copy-section")


def test_the_close_button_escape_and_the_backdrop_each_close_the_modal(page):
    for close in (
        lambda: page.locator(".card-modal-close").click(),
        lambda: page.keyboard.press("Escape"),
        lambda: page.locator(".card-modal-overlay").click(position={"x": 5, "y": 5}),
    ):
        page.locator(".collection-table tbody tr .card-name").first.click()
        page.wait_for_selector(".card-modal-overlay.active")
        close()
        page.wait_for_selector(".card-modal-overlay.active", state="detached")


def test_clicking_the_set_in_the_modal_closes_it_and_filters_the_search(page):
    page.locator(".collection-table tbody tr .card-name").first.click()
    page.wait_for_selector(".card-modal-overlay.active")

    page.locator('.card-modal-overlay [data-filter-type="set"]').click()

    page.wait_for_selector(".card-modal-overlay.active", state="detached")
    assert page.locator("#search-input").input_value() == "s:m10"


def _offered(page):
    select = page.locator(".card-modal-overlay.active #copies-container .dispose-select")
    select.wait_for()
    return select.locator("option").evaluate_all(
        "opts => opts.map(o => o.value).filter(Boolean)")


def test_a_sold_copy_offers_going_back_to_owned_in_the_card_modal(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "sold")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned"])
    monkeypatch.setitem(COPY, "status_allows_delete", False)

    page.locator(".collection-table tbody tr .card-name").first.click()

    assert _offered(page) == ["owned"]
    assert page.locator(".card-modal-overlay.active .delete-copy-btn").count() == 0


def test_the_card_modal_offers_exactly_what_the_server_says_a_copy_may_become(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "listed")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned", "sold"])
    monkeypatch.setitem(COPY, "status_allows_delete", False)

    page.locator(".collection-table tbody tr .card-name").first.click()

    assert _offered(page) == ["owned", "sold"]


def test_card_detail_offers_a_removed_copy_back_and_shows_the_servers_refusal(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "removed")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned"])
    monkeypatch.setitem(COPY, "status_allows_delete", False)
    alerts = []

    def refuse(route):
        route.fulfill(status=400, content_type="application/json", body=json.dumps(
            {"error": "copy 5 is reserved by deck 'Burn' (id 1); release it from the deck first"}))

    def dismiss(dialog):
        alerts.append(dialog.message)
        dialog.dismiss()

    page.route("**/api/collection/5/dispose", refuse)
    page.on("dialog", dismiss)
    page.goto("https://collection.test/card/m10/146")
    select = page.locator("#copies-container .dispose-select")
    select.wait_for()
    assert select.locator("option").evaluate_all(
        "opts => opts.map(o => o.value).filter(Boolean)") == ["owned"]

    select.select_option("owned")
    with page.expect_event("dialog"):
        page.locator("#copies-container .dispose-btn").click()

    assert "reserved by deck 'Burn'" in alerts[0]


def test_the_card_modals_copy_summary_names_a_sold_copys_status(page, monkeypatch):
    monkeypatch.setitem(COPY, "status", "sold")
    monkeypatch.setitem(COPY, "allowed_statuses", ["owned"])

    page.locator(".collection-table tbody tr .card-name").first.click()

    status = page.locator(".card-modal-overlay.active #modal-copies-container .copy-status")
    status.wait_for()
    assert status.inner_text() == "Sold"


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
    page.locator(".collection-table tbody tr .card-name").first.click()
    copies = page.locator(".card-modal-overlay.active #copies-container")
    copies.locator(".copy-section").wait_for()

    link = copies.locator('a[href="/cubes/7"]')
    assert link.inner_text() == "Vintage <Cube>"
    assert copies.locator(".copy-add-to-deck, .copy-add-to-binder").count() == 0

    with page.expect_response("**/api/cubes/7/release"):
        copies.locator(".copy-release-cube").click()

    assert posts == [("https://collection.test/api/cubes/7/release", {"copy_ids": [5]})]


def test_card_detail_names_the_holding_cube_and_releases_from_it(page, monkeypatch):
    _hold(monkeypatch)
    posts = []

    def release(route):
        posts.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route("**/api/cubes/7/release", release)
    page.goto("https://collection.test/card/m10/146")
    copies = page.locator("#copies-container")
    copies.locator('a[href="/cubes/7"]').wait_for()

    assert copies.locator('a[href="/cubes/7"]').inner_text() == "Vintage <Cube>"
    assert copies.locator(".copy-add-to-deck, .copy-add-to-binder").count() == 0
    with page.expect_response("**/api/cubes/7/release"):
        copies.locator(".copy-release-cube").click()
    assert posts == [{"copy_ids": [5]}]


def test_a_collection_row_names_and_links_its_cube(page, monkeypatch):
    _hold(monkeypatch)
    page.goto("https://collection.test/collection")

    link = page.locator('.collection-table tbody tr a[href="/cubes/7"]')
    link.wait_for()

    assert link.inner_text() == "Vintage <Cube>"


def _cube_select(page):
    select = page.locator("#cube-filter")
    select.locator('option[value="8"]').wait_for(state="attached")
    return select


def _asked_for(page, act):
    """The `q` of the /api/collection request that ``act`` sets off."""
    with page.expect_request("**/api/collection?*") as asked:
        act()
    return parse_qs(urlparse(asked.value.url).query).get("q", [""])[0]


def test_choosing_a_cube_writes_its_term_into_the_query_and_the_url(page):
    select = _cube_select(page)
    bar = page.locator("#search-input")

    assert _asked_for(page, lambda: select.select_option("8")) == "cube:8"
    assert bar.input_value() == "cube:8"
    page.wait_for_function("() => new URLSearchParams(location.search).get('q') === 'cube:8'")

    page.reload()
    page.wait_for_function("() => document.getElementById('cube-filter').value === '8'")
    assert ASKED[-1]["q"] == ["cube:8"]

    assert _asked_for(page, lambda: _cube_select(page).select_option("*")) == "is:cubed"
    assert _asked_for(page, lambda: page.locator("#cube-filter").select_option("")) == ""
    assert bar.input_value() == ""


@pytest.mark.parametrize("typed,chosen", [
    ('t:instant o:"deals (3) damage"', 't:instant o:"deals (3) damage" cube:8'),
    ("t:instant cube:7", "t:instant cube:8"),
    ('cube="Vintage cube" t:instant', "t:instant cube:8"),
    ("t:elf or t:goblin", "(t:elf or t:goblin) cube:8"),
])
def test_choosing_a_cube_keeps_the_rest_of_the_typed_query(page, typed, chosen):
    select = _cube_select(page)
    _asked_for(page, lambda: page.locator("#search-input").fill(typed))

    assert _asked_for(page, lambda: select.select_option("8")) == chosen


def test_the_cube_select_shows_the_cube_term_typed_into_the_query(page):
    select = _cube_select(page)
    bar = page.locator("#search-input")

    for typed, shown in (("cube:8 t:elf", "8"), ("is:cubed", "*"), ("-is:cubed", ""),
                         ('cube:"Vintage <Cube>"', "7"), ("cube:paup", "8"), ("cube=Pauper", "8"),
                         ("cube:*", "*"), ("cube:8 or t:elf", ""), ("t:elf", "")):
        _asked_for(page, lambda: bar.fill(typed))
        assert select.input_value() == shown, typed


def test_a_cube_name_that_picks_out_no_one_cube_can_still_be_cleared(page):
    select = _cube_select(page)
    _asked_for(page, lambda: page.locator("#search-input").fill("t:elf cube:u"))

    assert select.input_value() == ""
    assert _asked_for(page, lambda: select.select_option("")) == "t:elf"


def test_a_value_no_suggestion_matches_is_typed_without_a_page_error(page):
    bar = page.locator("#search-input")
    bar.fill("deck:zzz")
    # Coming back to the bar asks for the same token's suggestions again.
    bar.blur()
    bar.focus()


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
    page.locator("#more-menu-btn").click()
    page.locator("#toggle-multiselect-btn").click()
    page.locator(".collection-table tbody tr .row-sel-cb").check()
    page.locator("#sel-deck-btn").click()
    page.locator("#assign-deck-select").select_option("3")
    with page.expect_response("**/api/decks/3/cards"):
        page.evaluate("assignSelectedToDeck()")

    assert posted[0]["collection_ids"] == [6]


def test_a_saved_view_keeps_the_chosen_cube_and_applying_it_filters_again(page):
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
    page.on("dialog", lambda dialog: dialog.accept("Pauper only"))
    select = page.locator("#cube-filter")
    select.locator('option[value="8"]').wait_for(state="attached")
    select.select_option("8")

    page.locator("#more-menu-btn").click()
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/views")):
        page.locator("text=Save Current Query as View").click()
    page.locator('#view-select option[value="1"]').wait_for(state="attached")
    assert json.loads(saved[0]["filters_json"]) == {"q": "cube:8"}

    _asked_for(page, lambda: select.select_option(""))

    assert _asked_for(page, lambda: page.locator("#view-select").select_option("1")) == "cube:8"
    assert select.input_value() == "8"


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
        page.locator("#add-btn").click()
    else:
        # The rows were fetched before the test set the card's finishes.
        page.reload()
        page.locator(".collection-table tbody tr .card-name").first.click()
        page.locator("#modal-add-btn").click()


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
    _open_add_form(page, "collection")
    count = page.locator("#wishlist-toggle-btn")
    assert count.text_content() == "Wishlist (2)"

    page.locator("#add-confirm-btn").click()
    page.wait_for_selector(".add-collection-form", state="detached")

    assert count.text_content() == "Wishlist (0)"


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
    page.locator("#cols-btn").click()
    for key in keys:
        page.locator(f'label[for="cc-{key}"]').click()
    # The drawer's backdrop, away from the drawer on the right, closes it.
    page.locator("#col-drawer-backdrop").click(position={"x": 5, "y": 5})


def test_the_column_picker_offers_status_and_location_on_by_default(page):
    page.locator("#cols-btn").click()

    for key, label in (("status", "Status"), ("location", "Location")):
        assert page.locator(f'label[for="cc-{key}"]').inner_text() == label
        assert page.locator(f"#cc-{key}").is_checked()


def test_a_column_choice_saved_before_status_and_location_existed_gains_them_once(page):
    page.evaluate("""localStorage.clear();
        localStorage.setItem('collectionCols', JSON.stringify(['name', 'price']))""")
    page.reload()
    page.wait_for_selector(".collection-table tbody tr .card-name")
    headers = page.locator(".collection-table thead th[data-col]")
    assert [h.get_attribute("data-col") for h in headers.all()] == ["name", "price", "status", "location"]

    _toggle(page, "location")
    page.reload()
    page.wait_for_selector(".collection-table tbody tr .card-name")

    assert [h.get_attribute("data-col") for h in headers.all()] == ["name", "price", "status"]


def _on_a_phone(page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.wait_for_selector(".collection-table tbody tr .card-name")


def test_a_phone_shows_status_and_location_under_the_card_name(page, monkeypatch):
    monkeypatch.setitem(CARD, "location", {"kind": "binder", "id": 2, "name": "Trade binder"})
    monkeypatch.setitem(CARD, "status", "owned")
    _on_a_phone(page)

    line = page.locator('#vtbody td[data-col="name"] .card-where')
    assert line.inner_text() == "Owned \u00b7 Trade binder"
    box = line.bounding_box()
    assert box["x"] + box["width"] <= 390
    assert line.locator("a").get_attribute("href") == "/binders/2"

    _toggle(page, "status", "location")

    assert page.locator("#vtbody .card-where").count() == 0


def test_a_phone_drops_the_two_columns_it_already_says_under_the_name(page, monkeypatch):
    monkeypatch.setitem(CARD, "location", {"kind": "binder", "id": 2, "name": "x" * 60})
    monkeypatch.setitem(CARD, "status", "owned")
    _on_a_phone(page)
    width = "document.documentElement.scrollWidth"

    for key in ("status", "location"):
        assert not page.locator(f'.collection-table th[data-col="{key}"]').is_visible()
        assert not page.locator(f'#vtbody td[data-col="{key}"]').is_visible()
    with_them = page.evaluate(width)
    _toggle(page, "status", "location")

    assert with_them <= page.evaluate(width)


def test_a_phone_says_mixed_once_when_status_and_location_both_differ(page, monkeypatch):
    monkeypatch.setitem(CARD, "location", {"kind": "mixed", "id": None, "name": "mixed"})
    monkeypatch.setitem(CARD, "status", "mixed")
    _on_a_phone(page)

    assert page.locator("#vtbody .card-where").inner_text() == "mixed"


def test_a_wide_screen_leaves_status_and_location_to_their_columns(page, monkeypatch):
    monkeypatch.setitem(CARD, "location", {"kind": "deck", "id": 3, "name": "Burn"})
    monkeypatch.setitem(CARD, "status", "owned")
    page.reload()
    page.wait_for_selector(".collection-table tbody tr .card-name")

    assert not page.locator("#vtbody .card-where").is_visible()


@pytest.mark.parametrize("location, href", [
    ({"kind": "deck", "id": 3, "name": "Burn"}, "/decks/3"),
    ({"kind": "cube", "id": 7, "name": "Vintage <Cube>"}, "/cubes/7"),
    ({"kind": "binder", "id": 2, "name": 'The "Good" Binder'}, "/binders/2"),
    ({"kind": "box", "id": 5, "name": "Shoebox"}, "/boxes/5"),
    ({"kind": "order", "id": 1, "name": "Card Shop #A-1"}, "/orders/1"),
    ({"kind": "unassigned", "id": None, "name": "Unassigned"}, None),
    ({"kind": "mixed", "id": None, "name": "mixed"}, None),
], ids=lambda v: v["kind"] if isinstance(v, dict) else "")
def test_a_location_cell_links_to_the_holder(page, monkeypatch, location, href):
    monkeypatch.setitem(CARD, "location", location)
    monkeypatch.setitem(CARD, "status", "owned")
    page.reload()

    cell = page.locator('#vtbody td[data-col="location"]')
    assert cell.inner_text() == location["name"]
    assert page.locator('#vtbody td[data-col="status"]').inner_text() == "Owned"
    links = cell.locator("a")
    assert [a.get_attribute("href") for a in links.all()] == ([href] if href else [])


def test_choosing_the_location_header_sorts_on_the_server(page):
    ASKED.clear()

    with page.expect_response(lambda r: "sort=location" in r.url):
        page.locator('.collection-table th[data-col="location"]').click()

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
    page.wait_for_selector(".collection-table tbody tr .card-name")
    # Past the first window, so the row on screen came from a later one.
    page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.6)")
    page.wait_for_function(
        "() => [...document.querySelectorAll('#vtbody tr[data-idx]:not([data-pending])')]"
        ".some(tr => +tr.dataset.idx > 300)")
    page.locator('#vtbody tr[data-idx="360"] .card-name').click()
    select = page.locator(".card-modal-overlay.active #copies-container .dispose-select")
    select.select_option("listed")
    before = page.evaluate("window.scrollY")
    placed.update(name="Trade binder", kind="binder", id=2)

    page.locator(".card-modal-overlay.active #copies-container .dispose-btn").click()

    page.wait_for_function(
        "() => document.querySelector('#vtbody tr[data-idx=\"360\"] td[data-col=\"location\"]')"
        "?.innerText === 'Trade binder'")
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
    page.locator("#vtbody tr[data-idx='0'] .card-name").click()

    page.locator(".card-modal-overlay.active .copy-add-to-binder").select_option("2")

    page.wait_for_function(
        """() => document.querySelector('#vtbody td[data-col="location"]')"""
        "?.innerText === 'Trade binder'")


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
    page.wait_for_selector("#vgrid [data-idx='0']")
    page.evaluate("window.scrollTo(0, 3000)")
    page.wait_for_function("() => !document.querySelector(\"#vgrid [data-idx='0']\")")
    page.evaluate(
        "[...document.querySelectorAll('#vgrid [data-idx]')]"
        ".find(el => el.getBoundingClientRect().top > 200).click()")
    page.locator(".card-modal-overlay.active #copies-container .dispose-select").select_option("listed")
    before = page.evaluate("window.scrollY")
    held["image_uri"] = "https://img.test/relisted.jpg"

    page.locator(".card-modal-overlay.active #copies-container .dispose-btn").click()

    page.wait_for_selector("#vgrid img[src*='relisted']", state="attached")
    assert page.evaluate("window.scrollY") == before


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
    page.locator("#more-menu-btn").click()
    page.locator("#toggle-multiselect-btn").click()
    page.wait_for_selector("#vtbody tr[data-idx='4'] .card-name")
    page.locator(".sel-all-cb").check()
    page.locator("#vtbody tr[data-idx='4'] .card-name").click()
    page.locator(".card-modal-overlay.active #copies-container .dispose-select").select_option("sold")
    held["total"] = 4

    page.locator(".card-modal-overlay.active #copies-container .dispose-btn").click()

    page.wait_for_selector("#vtbody tr[data-idx='4']", state="detached")
    assert page.locator("#vtbody tr[data-idx]").count() == 4
    assert page.locator("#vtbody tr[data-pending]").count() == 0
    assert not page.locator(".sel-all-cb").is_checked()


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
    assert ingest.sent == []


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


# -- add by corners ----------------------------------------------------------------------

DECKS = [{"id": 3, "name": "Bolt Tribal", "format": "modern", "cube_id": None},
         {"id": 4, "name": "Pack 1", "format": None, "cube_id": 7},
         {"id": 9, "name": "Clerics <J25>", "format": None, "cube_id": None}]


def _read_card(printing_id, name, cn, corner_idx=0, **over):
    return {"printing_id": printing_id, "name": name, "set_code": "fin", "collector_number": cn,
            "rarity": "common", "foil": False, "condition": "Near Mint",
            "image_uri": f"https://img.test/{printing_id}.jpg", "corner_idx": corner_idx,
            "box": [0, 0, 1, 1], **over}


ALPHA = _read_card("p-alpha", "Alpha Card", "1")
BETA = _read_card("p-beta", "Beta Card", "2", 1, rarity="rare", foil=True)
GAMMA = _read_card("p-gamma", "Gamma Card", "3", 2)
FOUND = {"printing_id": "p-delta", "name": "Delta Card", "set_code": "fin",
         "collector_number": "182", "rarity": "uncommon", "finishes": ["nonfoil", "foil"],
         "image_uri": "https://img.test/delta.jpg", "owned": 0}


def _reading(cards=(ALPHA, BETA, GAMMA), image_key="corners_1.jpg", unresolved=(), errors=(),
             **over):
    return {"cards": list(cards), "skipped": [], "unresolved": list(unresolved),
            "errors": list(errors), "image_key": image_key, **over}


def _unread(reason, rarity, cn, set_code, corner_idx=5, foil=False):
    return {"corner_idx": corner_idx, "box": [0, 0, 1, 1], "rarity": rarity,
            "collector_number": cn, "set": set_code, "foil": foil, "reason": reason}


def _json(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


class Corners:
    """The add-by-corners page with its API answered here, and what it sent."""

    def __init__(self, page, *readings, commit=None, origin=None):
        self.page = page
        self.readings, self.refusal, self.origin = list(readings) or [_reading()], commit, origin
        self.decks = list(DECKS)
        self.detects, self.commits, self.created, self.searched = [], [], [], []
        page.route("**/api/corners/detect", self._detect)
        page.route("**/api/corners/commit", self._commit)
        page.route("**/api/decks", self._decks)
        page.route("**/api/decks/by-origin?*", lambda r: _json(r, self.origin))
        page.route("**/api/ingest2/search-card", self._search)
        page.goto("https://collection.test/ingest-corners")

    def _detect(self, route):
        reply = self.readings[min(len(self.detects), len(self.readings) - 1)]
        self.detects.append(route.request.post_data_buffer)
        _json(route, *(reply if isinstance(reply, tuple) else (reply,)))

    def _commit(self, route):
        sent = route.request.post_data_json
        self.commits.append(sent)
        if self.refusal:
            _json(route, self.refusal, 400)
            return
        added = [{"entry_id": i, "name": "x", "printing_id": c["printing_id"]}
                 for i, c in enumerate(sent["cards"])]
        _json(route, {"added": added, "batch_id": 21})

    def _decks(self, route):
        if route.request.method != "POST":
            _json(route, self.decks)
            return
        sent = route.request.post_data_json
        self.created.append(sent)
        deck = {"id": 50, "name": sent["name"], "format": sent.get("format"), "cube_id": None}
        self.decks.append(deck)
        _json(route, deck, 201)

    def _search(self, route):
        self.searched.append(route.request.post_data_json["query"])
        _json(route, {"candidates": [FOUND]})

    def photo(self):
        self.page.locator("#file-input").set_input_files(
            files=[{"name": "corners.jpg", "mimeType": "image/jpeg", "buffer": b"x"}])

    def read(self):
        sent = len(self.detects)
        with self.page.expect_response("**/api/corners/detect"):
            self.photo()
        assert len(self.detects) == sent + 1

    def rows(self):
        return self.page.locator(".rrow")

    def add(self):
        with self.page.expect_response("**/api/corners/commit"):
            self.page.locator('[data-act="commit"]').click()

    def pick(self):
        self.page.locator(".found .cand").click()

    def menu(self, button, item):
        button.click()
        self.page.get_by_role("menuitem", name=item, exact=True).click()


def test_a_photos_cards_are_checked_edited_and_added_as_they_stand(page):
    corners = Corners(page)
    corners.read()

    expect(corners.rows()).to_have_count(3)
    beta = corners.rows().nth(1)
    expect(beta.locator(".nm")).to_have_text("Beta Card")
    expect(beta.locator(".thumb img")).to_have_attribute("src", "https://img.test/p-beta.jpg")
    expect(beta.locator(".setmark")).to_have_text("FIN 2")
    expect(beta.locator(".setmark")).to_have_attribute("title", "rare")
    expect(beta.get_by_role("button", name="Foil", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(beta.locator("select")).to_have_value("Near Mint")

    corners.rows().nth(0).get_by_role("button", name="Wrong card?").click()
    expect(page.locator(".findform .field")).to_have_value("FIN 1")
    corners.pick()
    expect(corners.rows().nth(0).locator(".nm")).to_have_text("Delta Card")
    expect(page.locator(".rrow.fixed")).to_have_count(1)

    page.get_by_role("button", name="Remove Gamma Card").click()
    expect(corners.rows()).to_have_count(2)

    corners.menu(page.get_by_role("button", name="Finish ▾"), "All foil")
    corners.menu(page.get_by_role("button", name="Condition ▾"), "All Lightly Played")
    corners.rows().nth(1).get_by_role("button", name="Non-foil").click()
    corners.rows().nth(1).locator("select").select_option("Damaged")

    expect(page.locator('#dest option[value="4"]')).to_have_count(0)
    page.locator("#dest").select_option("3")
    page.get_by_role("button", name="Side", exact=True).click()
    corners.add()

    (sent,) = corners.commits
    batch = sent.pop("batch_uuid")
    assert len(batch) == 36
    assert sent == {
        "image_key": "corners_1.jpg", "deck_id": 3, "deck_zone": "sideboard",
        "cards": [{"printing_id": "p-delta", "foil": True, "condition": "Lightly Played"},
                  {"printing_id": "p-beta", "foil": False, "condition": "Damaged"}]}
    expect(page.locator(".session li")).to_contain_text("2 cards → Bolt Tribal · sideboard")
    expect(page.locator(".phead .stats")).to_contain_text("2 added this session, from 1 photo")
    expect(page.get_by_role("link", name="Open the batch →")).to_have_attribute("href", "/batches/21")
    expect(corners.rows()).to_have_count(0)


def test_a_second_photo_joins_the_batch_and_a_new_session_starts_another(page):
    corners = Corners(page)
    for _ in range(2):
        corners.read()
        corners.add()
    expect(page.locator(".session li")).to_have_count(2)

    page.get_by_role("button", name="New session").click()

    expect(page.locator(".session")).to_have_count(0)
    corners.read()
    corners.add()
    first, second, third = [c["batch_uuid"] for c in corners.commits]
    assert first == second and third != first


def test_a_new_photo_replaces_the_cards_not_yet_added_and_says_how_many(page):
    corners = Corners(page, _reading(), _reading([ALPHA], "corners_2.jpg"))
    corners.read()
    corners.read()

    expect(corners.rows()).to_have_count(1)
    expect(page.locator(".toast")).to_contain_text("3 cards not yet added were replaced")


def test_corners_read_but_not_found_are_shown_to_find_add_or_dismiss(page):
    unread = [_unread("card_not_found", "U", "0412", "FIN", 3),
              _unread("incomplete", "R", None, None, 4)]
    corners = Corners(page, _reading([ALPHA], unresolved=unread))
    corners.read()
    notes = page.locator(".note.bad")

    expect(notes).to_have_count(2)
    expect(notes.nth(0)).to_contain_text("Read U 0412 FIN but no such card was found.")
    expect(notes.nth(1)).to_contain_text("1 corner read without a set or number: R ·")

    page.get_by_role("button", name="Find it…").click()
    expect(page.locator(".findform .field")).to_have_value("FIN 0412 U")
    corners.pick()
    expect(corners.rows()).to_have_count(2)
    expect(notes).to_have_count(1)

    page.get_by_role("button", name="Add by hand…").click()
    expect(page.locator(".findform .field")).to_have_value("")
    page.locator(".findform .field").fill("FIN 182")
    page.locator(".findform .field").press("Enter")
    corners.pick()
    expect(corners.rows()).to_have_count(3)
    expect(notes).to_have_count(0)
    assert corners.searched == ["FIN 0412 U", "FIN 182"]

    corners.readings = [_reading([ALPHA], unresolved=unread)]
    corners.read()
    page.locator("[data-dropnf]").click()
    page.locator('[data-act="dropskip"]').click()
    expect(notes).to_have_count(0)
    expect(corners.rows()).to_have_count(1)


@pytest.mark.parametrize("existing,made,says", [
    ({"id": 9}, False, "Its deck is chosen below."),
    (None, True, "A new deck was made for it below."),
])
def test_a_jumpstart_face_card_chooses_its_themes_deck(page, existing, made, says):
    face = {"set_code": "j25", "theme": "Clerics", "product_name": "Jumpstart 2025"}
    corners = Corners(page, _reading(jumpstart=face), origin=existing)
    corners.read()

    expect(page.locator(".note.js")).to_contain_text(f"Jumpstart face card: Clerics (J25). {says}")
    expect(page.locator("#dest")).to_have_value("50" if made else "9")
    assert corners.created == ([{"name": "Clerics (Jumpstart 2025)", "origin_set_code": "j25",
                                 "origin_theme": "Clerics", "is_precon": True}] if made else [])


def test_a_refused_commit_names_and_marks_the_card_and_keeps_the_edits(page):
    refusal = {"error": "unknown printing_id 'p-beta' at card_index 1", "card_index": 1,
               "printing_id": "p-beta"}
    corners = Corners(page, commit=refusal)
    corners.read()
    corners.rows().nth(1).locator("select").select_option("Heavily Played")
    corners.add()

    expect(page.locator(".note.bad")).to_contain_text("Card 2, Beta Card, was refused")
    expect(page.locator(".note.bad")).to_contain_text(refusal["error"])
    expect(page.locator(".rrow.refused .nm")).to_have_text("Beta Card")
    expect(corners.rows()).to_have_count(3)
    expect(corners.rows().nth(1).locator("select")).to_have_value("Heavily Played")
    expect(page.locator('[data-act="commit"]')).to_be_enabled()


@pytest.mark.parametrize("reply,says", [
    (({"error": NO_KEY_MESSAGE}, 503), NO_KEY_MESSAGE),
    (_reading([], errors=["No card corners detected"]), "No card corners detected"),
])
def test_a_reading_with_nothing_to_add_says_why(page, reply, says):
    Corners(page, reply).read()

    expect(page.locator(".note.bad")).to_contain_text(says)


def test_a_new_deck_made_on_the_page_takes_the_next_commit(page):
    corners = Corners(page)
    corners.read()
    page.locator("#dest").select_option("new")
    page.locator('.newdeck [name="name"]').fill("Fresh")
    page.locator('.newdeck [name="format"]').select_option("modern")
    page.get_by_role("button", name="Create").click()

    expect(page.locator("#dest")).to_have_value("50")
    corners.add()
    assert corners.created == [{"name": "Fresh", "format": "modern"}]
    assert (corners.commits[0]["deck_id"], corners.commits[0]["deck_zone"]) == (50, "mainboard")


def test_discard_clears_the_cards_and_commits_nothing(page):
    corners = Corners(page)
    corners.read()
    page.get_by_role("button", name="Discard").click()

    expect(corners.rows()).to_have_count(0)
    expect(page.locator(".drop")).to_be_visible()
    assert corners.commits == []


_STAND_IN_CAMERA = """
navigator.mediaDevices.getUserMedia = async () => {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 32;
  const pen = canvas.getContext('2d');
  setInterval(() => pen.fillRect(0, 0, 32, 32), 20);
  return canvas.captureStream();
};
"""


def test_the_camera_stays_open_and_counts_each_capture(page):
    page.add_init_script(_STAND_IN_CAMERA)
    corners = Corners(page)
    page.get_by_role("button", name="Use camera").click()

    for _ in range(2):
        page.wait_for_function("document.querySelector('.shotimg video')?.videoWidth > 0")
        with page.expect_response("**/api/corners/detect"):
            page.get_by_role("button", name="Capture").click()

    expect(page.locator(".shotimg .badge")).to_have_text("2 captured")
    expect(page.locator(".shotimg video")).to_be_visible()
    assert len(corners.detects) == 2


def _unanswered(page, url):
    """Leaves requests to `url` unanswered; the returned function waits for the nth one."""
    held = []
    page.route(url, lambda route: held.append(route))

    def nth(n):
        while len(held) < n:
            page.wait_for_timeout(10)  # hands control to Playwright, which runs the route
        return held[n - 1]

    return nth


def test_nothing_can_replace_or_discard_the_cards_while_they_are_being_added(page):
    corners = Corners(page)
    corners.read()
    held = _unanswered(page, "**/api/corners/commit")
    page.locator('[data-act="commit"]').click()
    commit = held(1)

    expect(page.get_by_role("button", name="Discard")).to_be_disabled()
    corners.photo()
    expect(page.locator(".toast")).to_contain_text("still being added")
    _json(commit, {"error": "the database is locked"}, 500)

    expect(page.locator(".note.bad")).to_contain_text("the database is locked")
    expect(corners.rows()).to_have_count(3)
    assert len(corners.detects) == 1


def test_an_earlier_photo_answering_late_says_its_cards_were_replaced(page):
    corners = Corners(page)
    held = _unanswered(page, "**/api/corners/detect")
    corners.photo()
    first = held(1)
    corners.photo()

    _json(held(2), _reading([ALPHA], "corners_2.jpg"))
    page.wait_for_function("S.applied === 2")
    _json(first, _reading())

    expect(page.locator(".toast")).to_contain_text("3 cards not yet added were replaced")
    expect(corners.rows()).to_have_count(1)


def test_cards_cannot_be_added_while_another_photo_is_being_read(page):
    page.add_init_script(_STAND_IN_CAMERA)
    corners = Corners(page)
    page.get_by_role("button", name="Use camera").click()
    page.wait_for_function("document.querySelector('.shotimg video')?.videoWidth > 0")
    with page.expect_response("**/api/corners/detect"):
        page.get_by_role("button", name="Capture").click()
    expect(corners.rows()).to_have_count(3)

    held = _unanswered(page, "**/api/corners/detect")
    page.get_by_role("button", name="Capture").click()
    reading = held(1)

    expect(page.locator('[data-act="commit"]')).to_be_disabled()
    _json(reading, _reading([ALPHA]))
    expect(page.locator('[data-act="commit"]')).to_be_enabled()


@pytest.mark.parametrize("face", [None, {"set_code": "j25", "theme": "Clerics"}])
def test_a_deck_that_cannot_be_made_shows_the_servers_words(page, face):
    corners = Corners(page, _reading(jumpstart=face) if face else _reading())
    page.route("**/api/decks", lambda r: _json(r, {"error": "that name is taken"}, 409)
               if r.request.method == "POST" else r.fallback())
    corners.read()
    if not face:
        page.locator("#dest").select_option("new")
        page.locator('.newdeck [name="name"]').fill("Fresh")
        page.get_by_role("button", name="Create").click()

    expect(page.locator(".note.bad")).to_contain_text("that name is taken")


def test_a_dropped_photo_is_read(page):
    corners = Corners(page)
    with page.expect_response("**/api/corners/detect"):
        page.evaluate("""() => {
            const files = new DataTransfer();
            files.items.add(new File(['x'], 'dropped.jpg', { type: 'image/jpeg' }));
            document.querySelector('.drop').dispatchEvent(
                new DragEvent('drop', { dataTransfer: files, bubbles: true, cancelable: true }));
        }""")

    expect(corners.rows()).to_have_count(3)


def test_a_device_with_no_live_camera_opens_its_camera_app(page):
    page.add_init_script("Object.defineProperty(navigator, 'mediaDevices', { value: undefined });")
    corners = Corners(page)
    with page.expect_file_chooser() as chooser:
        page.get_by_role("button", name="Use camera").click()
    assert chooser.value.element.get_attribute("capture") == "environment"
    with page.expect_response("**/api/corners/detect"):
        chooser.value.set_files(files=[{"name": "c.jpg", "mimeType": "image/jpeg", "buffer": b"x"}])

    expect(corners.rows()).to_have_count(3)


def test_a_new_session_clears_the_cards_notes_deck_and_photo_count(page):
    page.add_init_script(_STAND_IN_CAMERA)
    corners = Corners(page, _reading(unresolved=[_unread("incomplete", "R", None, None)]))
    page.get_by_role("button", name="Use camera").click()
    page.wait_for_function("document.querySelector('.shotimg video')?.videoWidth > 0")
    with page.expect_response("**/api/corners/detect"):
        page.get_by_role("button", name="Capture").click()
    page.locator("#dest").select_option("3")

    page.get_by_role("button", name="New session").click()

    expect(corners.rows()).to_have_count(0)
    expect(page.locator(".note")).to_have_count(0)
    expect(page.locator(".shotimg .badge")).to_have_text("0 captured")
    corners.read()
    expect(page.locator("#dest")).to_have_value("")


def test_a_new_session_waits_for_the_cards_being_added(page):
    corners = Corners(page)
    corners.read()
    held = _unanswered(page, "**/api/corners/commit")
    page.locator('[data-act="commit"]').click()
    commit = held(1)

    page.get_by_role("button", name="New session").click()
    expect(page.locator(".toast")).to_contain_text("still being added")
    _json(commit, {"error": "the database is locked"}, 500)

    expect(page.locator(".note.bad")).to_contain_text("the database is locked")
    expect(corners.rows()).to_have_count(3)


def test_cards_cannot_be_added_until_the_jumpstart_deck_is_chosen(page):
    corners = Corners(page, _reading(jumpstart={"set_code": "j25", "theme": "Clerics"}))
    held = _unanswered(page, "**/api/decks/by-origin?*")
    corners.read()
    lookup = held(1)

    expect(corners.rows()).to_have_count(3)
    expect(page.locator('[data-act="commit"]')).to_be_disabled()
    _json(lookup, {"id": 9})

    expect(page.locator('[data-act="commit"]')).to_be_enabled()
    expect(page.locator("#dest")).to_have_value("9")


def test_space_and_enter_capture_and_closing_the_camera_stops_it(page):
    page.add_init_script(_STAND_IN_CAMERA)
    corners = Corners(page)
    page.get_by_role("button", name="Use camera").click()
    page.wait_for_function("document.querySelector('.shotimg video')?.videoWidth > 0")

    for key in ("Space", "Enter"):
        page.evaluate("document.activeElement.blur()")
        with page.expect_response("**/api/corners/detect"):
            page.keyboard.press(key)
    expect(page.locator(".shotimg .badge")).to_have_text("2 captured")
    page.locator("#dest").focus()
    page.keyboard.press("Space")
    page.keyboard.press("Escape")
    expect(page.locator(".shotimg .badge")).to_have_text("2 captured")

    page.evaluate("window.tracks = S.stream.getTracks()")
    page.get_by_role("button", name="Close camera").click()

    expect(page.locator(".shotimg video")).to_have_count(0)
    assert page.evaluate("window.tracks.map(t => t.readyState)") == ["ended"]


def test_on_a_phone_the_page_fits_and_its_menu_holds_every_header_action(page):
    page.set_viewport_size({"width": 390, "height": 844})
    corners = Corners(page, _reading([ALPHA, _read_card("p-long", "Long " * 30, "4", 1)]))
    corners.read()
    expect(corners.rows()).to_have_count(2)

    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.get_by_role("button", name="More").click()
    assert page.get_by_role("menuitem").all_inner_texts() == [
        "New session", "Add photos", "Review", "Batches", "Discard 2 cards"]


def test_a_rows_controls_do_not_move_with_the_cards_name(page):
    corners = Corners(page, _reading([_read_card("p-a", "Ox", "1"),
                                      _read_card("p-b", "Very long name " * 12, "2", 1)]))
    corners.read()
    expect(corners.rows()).to_have_count(2)

    for control in (".seg", "select", ".x"):
        lefts = {corners.rows().nth(i).locator(control).bounding_box()["x"] for i in range(2)}
        assert len(lefts) == 1, control


def test_text_from_a_reading_is_shown_as_text(page):
    mark = "<img src=x onerror=window.ran=1>"
    corners = Corners(page, _reading([_read_card("p-a", mark, "1")],
                                     unresolved=[_unread("unknown_set", "C", mark, "ZZZ")]))
    corners.read()

    expect(corners.rows().locator(".nm")).to_have_text(mark)
    expect(page.locator(".note.bad")).to_contain_text(mark)
    assert page.evaluate("window.ran") is None
