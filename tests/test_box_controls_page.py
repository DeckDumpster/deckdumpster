"""The box controls on the pages: both places a copy is filed, and the two pickers that skip boxed copies.

The real pages in Chromium, with their API answered by the real handler over a
seeded database, so each control is checked by what it leaves in the store.

To run: uv run pytest tests/test_box_controls_page.py -v
"""

import json
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.models import DECK_STATE_CONSTRUCTED
from mtg_collector.tenancy import SingleTenantResolver, bind
from tests.test_boxes import call, db_path, make, places, query  # noqa: F401

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
ORIGIN = "https://boxes.test"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser, db_path):  # noqa: F811
    def fulfill(route):
        req = route.request
        url = urlparse(req.url)
        if url.path.startswith("/api/"):
            target = f"{url.path}?{url.query}" if url.query else url.path
            body = json.loads(req.post_data) if req.post_data else None
            # A route callback runs outside the test's context: bind as the server would.
            with bind(SingleTenantResolver().resolve(None)):
                status, out = call(db_path, req.method, target, body)
            if isinstance(out, bytes):
                route.fulfill(status=status, content_type="application/json", body=out)
            else:
                route.fulfill(status=status, content_type="application/json", body=json.dumps(out))
            return
        if url.path.startswith("/static/"):
            file = STATIC / url.path.removeprefix("/static/")
        elif url.path.startswith("/card/"):
            file = STATIC / "card_detail.html"
        elif url.path.startswith("/decks/"):
            file = STATIC / "deck_builder.html"
        elif url.path.startswith("/binders/"):
            file = STATIC / "binder.html"
        elif url.path.startswith("/boxes/"):
            file = STATIC / "box.html"
        else:
            file = STATIC / f"{url.path.strip('/')}.html"
        if file.is_file():
            route.fulfill(status=200, body=file.read_bytes(),
                          content_type=_CONTENT_TYPES.get(file.suffix, "application/octet-stream"))
            return
        route.fulfill(status=404, body="")

    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    ctx.route("**/*", fulfill)
    yield p
    assert not errors, errors
    ctx.close()


def _open_card_copy(page):
    """Card detail with copy 1's sheet up."""
    page.goto(f"{ORIGIN}/card/tst/1")
    page.click('#copies .copyrow[data-c="1"]')
    page.wait_for_selector(".sheet .copysheet")


def _open_collection_copy(page):
    """The copy sheet of copy 1, and its "Put in…" sheet."""
    page.goto(f"{ORIGIN}/collection")
    page.locator("#vtbody .trow .nm").first.click()
    page.locator('.copyrow[data-c="1"]').click()
    page.locator('.copysheet [data-act="move"]').click()
    page.wait_for_selector("select.copy-add-to-box")


def _collection_shows(page, where):
    """Each change closes the move sheet: once the copy sheet says where, open it again."""
    expect(page.locator(".copysheet .facts")).to_contain_text(where)
    page.locator('.copysheet [data-act="move"]').click()


def _copy_one(page, selector):
    return page.locator(f'{selector}[data-copy-id="1"]')


def _until_place(page, db_path, selector, place):  # noqa: F811
    """The control shows only once the page has re-read the copy the server moved."""
    _copy_one(page, selector).wait_for()
    assert places(db_path)[1] == place


def test_a_copy_modal_boxes_a_copy_moves_it_and_takes_it_out(page, db_path):  # noqa: F811
    binder = make(db_path, "binders", "Rares")
    page.on("dialog", lambda d: d.accept("Shoebox") if d.type == "prompt" else d.accept())
    _open_collection_copy(page)
    show = _collection_shows

    _copy_one(page, "select.copy-add-to-box").select_option("__new__")
    if open_controls is _open_collection_copy:
        # The collection page names a new container in its own sheet.
        page.locator("#ask-field").fill("Shoebox")
        page.get_by_role("button", name="Create", exact=True).click()
    show(page, "Shoebox")
    _copy_one(page, ".copy-remove-box").wait_for()
    [box] = query(db_path, "SELECT id, name FROM boxes")
    assert box["name"] == "Shoebox"
    assert places(db_path)[1] == (None, box["id"])
    assert "Shoebox" in _copy_one(page, ".copy-remove-box").locator("..").inner_text()

    _copy_one(page, "select.copy-move-to-binder").select_option(str(binder))
    show(page, "Rares")
    _until_place(page, db_path, ".copy-remove-binder", (binder, None))

    _copy_one(page, "select.copy-move-to-box").select_option(str(box["id"]))
    show(page, "Shoebox")
    _until_place(page, db_path, ".copy-remove-box", (None, box["id"]))

    _copy_one(page, ".copy-remove-box").click()
    show(page, "Free")
    _until_place(page, db_path, "select.copy-add-to-box", (None, None))


def test_card_detail_boxes_a_copy_moves_it_and_takes_it_out(page, db_path):  # noqa: F811
    binder = make(db_path, "binders", "Rares")
    page.on("dialog", lambda d: d.accept("Shoebox"))
    _open_card_copy(page)
    where = page.locator(".sheet .facts")

    page.get_by_role("button", name="Put in…").click()
    page.select_option('select[name="box"]', "__new__")
    where.get_by_role("link", name="Shoebox").wait_for()
    [box] = query(db_path, "SELECT id, name FROM boxes")
    assert places(db_path)[1] == (None, box["id"])

    page.get_by_role("button", name="Move to…").click()
    page.select_option('select[name="binder"]', str(binder))
    where.get_by_role("link", name="Rares").wait_for()
    assert places(db_path)[1] == (binder, None)

    page.get_by_role("button", name="Move to…").click()
    page.get_by_role("button", name="Remove from binder").click()
    page.get_by_role("button", name="Put in…").wait_for()
    assert places(db_path)[1] == (None, None)


def test_a_copy_history_says_each_move_in_and_out_of_a_box(page, db_path):  # noqa: F811
    box = make(db_path, "boxes", "Shoebox")
    other = make(db_path, "boxes", "Closet")
    binder = make(db_path, "binders", "Rares")
    for url in (f"/api/boxes/{box}/cards", f"/api/boxes/{other}/cards/move",
                f"/api/binders/{binder}/cards/move", f"/api/boxes/{box}/cards/move"):
        status, out = call(db_path, "POST", url, {"collection_ids": [1]})
        assert status == 200, out
    status, out = call(db_path, "DELETE", f"/api/boxes/{box}/cards", {"collection_ids": [1]})
    assert status == 200, out
    _open_card_copy(page)

    page.get_by_role("button", name="History").click()
    page.wait_for_selector(".sheet .history .movement")

    lines = page.locator(".sheet .history .movement").evaluate_all(
        "rows => rows.map(r => r.lastChild.textContent)")
    assert sorted(line.split(" \u2014 ")[0] for line in lines) == sorted([
        "Added to box: Shoebox",
        "Moved from box Shoebox to box Closet",
        "Moved from box Closet to binder Rares",
        "Moved from binder Rares to box Shoebox",
        "Removed from box: Shoebox",
    ])


def test_the_completeness_panel_names_a_boxed_copy_and_leaves_it_boxed(page, db_path):  # noqa: F811
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [2]})
    deck = make(db_path, "decks", "Burn")
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE decks SET state_id = ? WHERE id = ?", (DECK_STATE_CONSTRUCTED, deck))
    conn.execute("INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity) "
                 "VALUES (?, 'p1', 'mainboard', 3)", (deck,))
    conn.commit()
    conn.close()
    page.goto(f"{ORIGIN}/decks/{deck}")
    page.wait_for_selector("#btn-reassemble-all", state="attached")

    assert page.locator('.location-tag[data-cid="2"]').text_content() == "Box: Bulk"
    assert page.locator("#btn-reassemble-all").text_content() == "Reassemble 2 Unassigned Cards"
    with page.expect_response(lambda r: r.url.endswith("/reassemble")):
        page.locator("#btn-reassemble-all").dispatch_event("click")

    assert places(db_path)[2] == (None, box)
    assert query(db_path, "SELECT collection_id FROM deck_cards ORDER BY 1") == [
        {"collection_id": 1}, {"collection_id": 3}]


def test_the_collection_bulk_assign_passes_over_boxed_copies(page, db_path):  # noqa: F811
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [2]})
    page.goto(f"{ORIGIN}/collection")
    page.wait_for_selector("#vtbody .trow .nm")

    ids = page.evaluate("() => { selectedCards = new Set([0]); return getSelectedCollectionIds(); }")

    assert sorted(ids) == [1, 3]


def test_the_deck_picker_offers_no_boxed_copy(page, db_path):  # noqa: F811
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [2]})
    deck = make(db_path, "decks", "Burn")
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE decks SET state_id = ? WHERE id = ?", (DECK_STATE_CONSTRUCTED, deck))
    conn.commit()
    conn.close()
    page.goto(f"{ORIGIN}/decks/{deck}")
    page.click("#add-card-btn")

    page.fill("#picker-search", "bolt")
    page.wait_for_selector("#picker-cards .picker-card")

    offered = page.locator("#picker-cards .picker-card").evaluate_all(
        "rows => rows.map(r => r.dataset.key)")
    assert sorted(offered) == ["1", "3"]


def test_card_detail_does_not_pass_off_an_unread_box_list_as_no_boxes(page):
    """A second tab on the same fake server, with the box list failing: the page says so."""
    other = page.context.new_page()
    other.route("**/api/boxes", lambda route: route.fulfill(status=500, body="boom"))

    other.goto(f"{ORIGIN}/card/tst/1")

    other.get_by_text("/api/boxes: HTTP 500").wait_for()
