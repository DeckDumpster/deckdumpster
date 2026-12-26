"""The box page: a box's copies on the shared container page, as a binder's are.

The real `box.html` / `box.js` / `container-page.js` in Chromium, with the API
answered by the real handler over a seeded database (`test_box_controls_page.py`),
so a row shows what the store holds and a control is checked by what it leaves there.

To run: uv run pytest tests/test_box_page.py -v
"""

import re
import sqlite3

import pytest
from playwright.sync_api import expect

from tests.test_box_controls_page import ORIGIN, browser, page  # noqa: F401 -- fixtures
from tests.test_boxes import call, db_path, make, places, query  # noqa: F401
from tests.test_page_header import _get, server  # noqa: F401 -- the real page handler


@pytest.fixture
def box(db_path):  # noqa: F811
    """A box of three copies worth $2.50 each: one a deck also holds, one a cube
    also holds, one still in the mail."""
    bid = make(db_path, "boxes", "Shoebox")
    status, out = call(db_path, "POST", f"/api/boxes/{bid}/cards", {"collection_ids": [1, 2, 3]})
    assert status == 200, out
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO latest_prices (set_code, collector_number, source, price_type, price,"
                 " observed_at) VALUES ('tst', '1', 'tcgplayer', 'normal', 2.5, '2026-01-01')")
    # No action files a held copy into a box; a move keeps a hold an older row has.
    conn.execute("INSERT INTO decks (id, name, created_at, updated_at) VALUES (4, 'Burn', 'x', 'x')")
    conn.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) VALUES (4, 'p1', 1)")
    conn.execute("INSERT INTO cubes (id, name, created_at, updated_at) VALUES (6, 'Vintage', 'x', 'x')")
    conn.execute("INSERT INTO cube_copies (collection_id, cube_id) VALUES (2, 6)")
    conn.execute("UPDATE collection SET status = 'ordered' WHERE id = 3")
    conn.commit()
    conn.close()
    return bid


def _open(page, path, ready=".ctable .trow"):  # noqa: F811
    page.goto(f"{ORIGIN}{path}")
    page.wait_for_selector(ready)


def _row(page, name_or_index):  # noqa: F811
    return page.locator(".ctable .trow").nth(name_or_index)


def _select_and_move(page, copy_id, group, name):  # noqa: F811
    if page.locator("#selbar").is_hidden():
        page.click("#selbtn")
    rows = page.locator(".ctable .trow").count()
    _pick(page, copy_id).check()
    option = page.locator(f'#move-target optgroup[label="{group}"] option', has_text=name)
    page.select_option("#move-target", element=option.element_handle())
    if page.locator("#move-go").count():
        page.click("#move-go")
    expect(page.locator(".ctable .trow")).to_have_count(rows - 1)


def _pick(page, copy_id):  # noqa: F811
    """The checkbox of a copy, found by its place in the list: the seeded copies are in id order."""
    held = page.evaluate("""async () => (await (await fetch(
        '/api' + location.pathname + '/cards')).json()).map(c => c.id)""")
    return page.locator(f'.ctable [data-pick="{held.index(copy_id)}"]')


def test_the_sheet_of_each_copy_shows_its_status_and_holder_under_the_boxs_total(page, db_path, box):  # noqa: F811
    _, served = call(db_path, "GET", f"/api/boxes/{box}")
    _, cards = call(db_path, "GET", f"/api/boxes/{box}/cards")
    assert served["total_value"] == 7.5
    assert [(c["id"], c["status"], c["deck_name"], c["cube_name"], c["price"]) for c in cards] == [
        (1, "owned", "Burn", None, 2.5), (2, "owned", None, "Vintage", 2.5),
        (3, "ordered", None, None, 2.5)]

    _open(page, f"/boxes/{box}")

    assert page.locator("#box-name").inner_text() == "Shoebox"
    assert page.locator("#box-value").inner_text() == "$7.50"
    assert page.locator(".ctable .c-price a:not(.ck)").all_inner_texts() == ["$2.50"] * 3
    _row(page, 0).locator(".c-name").click()
    copies = page.locator(".sheet .here .copyline[data-c]")
    expect(copies).to_have_count(3)
    # Each copy's panel says what else holds it.
    for copy_id, part in ((1, "Burn"), (2, "Vintage")):
        if not page.locator(f'.copypanel[data-copy="{copy_id}"]').count():
            page.locator(f'.copyline[data-c="{copy_id}"] .cond').click()
        expect(page.locator(".copypanel .pfacts")).to_contain_text(part)
    # A box has no pages: the modal offers no pocket.
    assert page.locator('.sheet [data-act="pocket"]').count() == 0


def test_copies_move_from_a_box_to_another_box_and_to_a_binder(page, db_path, box):  # noqa: F811
    closet = make(db_path, "boxes", "Closet")
    binder = make(db_path, "binders", "Rares")
    _open(page, f"/boxes/{box}")
    page.click("#selbtn")
    assert page.locator('#move-target optgroup[label="Boxes"] option').all_inner_texts() == ["Closet"]

    _select_and_move(page, 3, "Boxes", "Closet")
    _select_and_move(page, 2, "Binders", "Rares")

    assert places(db_path) == {1: (None, box), 2: (binder, None), 3: (None, closet)}


def test_a_binders_page_moves_a_copy_into_a_box(page, db_path):  # noqa: F811
    binder = make(db_path, "binders", "Rares")
    shoebox = make(db_path, "boxes", "Shoebox")
    call(db_path, "POST", f"/api/binders/{binder}/cards", {"collection_ids": [1, 2]})
    _open(page, f"/binders/{binder}", ".loose .tile")
    page.click("#view-list-btn")

    _select_and_move(page, 1, "Boxes", "Shoebox")

    assert places(db_path)[1] == (None, shoebox)


def test_add_cards_on_a_box_lists_the_free_copies_before_anything_is_typed(page, db_path):  # noqa: F811
    shoebox = make(db_path, "boxes", "Shoebox")
    _open(page, f"/boxes/{shoebox}", ".empty")

    page.locator(".empty button").click()

    expect(page.locator("#picker-search")).to_be_focused()
    bolts = page.locator("#picker-cards .picker-card", has_text="Bolt")
    expect(bolts.locator(".own")).to_have_text("3 free")


def test_copies_are_added_to_a_box_and_removed_from_it(page, db_path):  # noqa: F811
    shoebox = make(db_path, "boxes", "Shoebox")
    _open(page, f"/boxes/{shoebox}", ".empty")
    page.locator(".empty button").click()
    page.fill("#picker-search", "bolt")
    page.click("#picker-cards .picker-card")
    expect(page.locator("#add-picked")).to_have_text("Add 3 cards")
    page.click("#add-picked")
    page.wait_for_selector(".ctable .trow")
    assert places(db_path) == {i: (None, shoebox) for i in (1, 2, 3)}

    page.click("#selbtn")
    _pick(page, 2).check()
    page.click("#remove-selected")
    expect(page.locator(".ctable .trow")).to_have_count(2)

    assert places(db_path)[2] == (None, None)


def test_a_box_is_edited_and_deleted_from_its_page(page, db_path, box):  # noqa: F811
    _open(page, f"/boxes/{box}")
    page.get_by_role("button", name="Edit", exact=True).click()
    page.fill("#f-name", "Bulk commons")
    page.fill("#f-description", "under the bed")
    page.click("#save-box")
    page.wait_for_selector('#box-name:text-is("Bulk commons")')
    assert page.locator("#notes").inner_text() == "under the bed"

    page.get_by_role("button", name="More").click()
    page.get_by_role("menuitem", name="Delete box").click()
    page.route(f"{ORIGIN}/boxes", lambda route: route.fulfill(status=200, body="gone"))
    page.click("#delete-box")
    page.wait_for_url(f"{ORIGIN}/boxes")

    assert query(db_path, "SELECT id FROM boxes") == []
    assert places(db_path) == {i: (None, None) for i in (1, 2, 3)}


@pytest.mark.parametrize("view,items", [("compact", ".crow"), ("list", ".ctable .trow"),
                                        ("grid", ".tiles .tile")])
def test_the_search_narrows_every_view_of_a_box(page, db_path, box, view, items):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE collection SET finish = 'foil' WHERE id = 2")
    conn.commit()
    conn.close()
    _open(page, f"/boxes/{box}")
    page.click(f"#view-{view}-btn")
    expect(page.locator(items)).to_have_count(3)

    page.fill("#q", "is:foil")
    expect(page.locator(items)).to_have_count(1)

    page.fill("#q", "no-such-card")

    expect(page.locator(items)).to_have_count(0)
    assert page.locator("select:visible").count() == 0


def test_cards_a_row_sort_and_group_are_remembered_for_boxes(page, db_path, box):  # noqa: F811
    _open(page, f"/boxes/{box}")
    page.click("#view-grid-btn")
    page.locator('#gridsize [aria-label="More a row"]').click()
    for choice in ("Price", "Type"):  # "Type" is first a group, "Price" only a sort
        page.click("#viewmore")
        page.get_by_role("menuitemradio", name=choice).first.click()

    _open(page, f"/boxes/{box}", ".tiles-wrap")

    assert page.evaluate("""() => ['dd-gcols', 'boxSort', 'boxGroup', 'binderSort']
        .map(k => localStorage.getItem(k))""") == ["7", "price", "type", None]
    assert page.locator(".tiles-wrap .tiles").first.evaluate("t => t.style.getPropertyValue('--gcols')") == "7"

    # The count is every list's: a binder's Grid has it too.
    binder = make(db_path, "binders", "Rares")
    status, out = call(db_path, "POST", f"/api/binders/{binder}/cards/move", {"collection_ids": [1]})
    assert status == 200, out
    _open(page, f"/binders/{binder}", ".loose .tile")
    page.click("#view-grid-btn")
    assert page.locator(".tiles-wrap .tiles").first.evaluate("t => t.style.getPropertyValue('--gcols')") == "7"


def test_the_finish_header_sorts_a_boxs_list(page, db_path, box):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE collection SET finish = 'foil' WHERE id = 2")
    conn.execute("UPDATE collection SET finish = 'etched' WHERE id = 3")
    conn.commit()
    conn.close()
    _open(page, f"/boxes/{box}")
    header = page.locator('.chead [data-sort="fin"]')
    finishes = page.locator(".ctable .trow .c-fin")

    header.click()
    expect(finishes).to_have_text(["Etched", "Foil", "Non-foil"])
    header.click()
    expect(finishes).to_have_text(["Non-foil", "Foil", "Etched"])


@pytest.mark.parametrize("view", ["compact", "list", "grid"])
def test_the_box_page_fits_a_phone(page, db_path, box, view):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    make(db_path, "boxes", "A box with a very long name indeed " * 3)
    _open(page, f"/boxes/{box}")
    page.click(f"#view-{view}-btn")

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="More").click()
    for name in ("Add cards", "Edit", "Delete box…"):
        expect(page.get_by_role("menuitem", name=name, exact=True)).to_be_visible()
    if view == "list":
        assert _row(page, 0).locator(".c-price a:visible").count() == 1


@pytest.mark.parametrize("path", ["/binders/1", "/boxes/1"])
def test_the_page_is_built_from_the_shared_parts(server, path):  # noqa: F811
    status, html = _get(server, path)
    assert status == 200

    def assets(suffix):
        return {name for name in re.findall(rf'/static/([\w/-]+)(?:\.[0-9a-f]{{8,}})?\.{suffix}"', html)}

    styles, scripts = assets("css"), assets("js")
    assert {"tokens", "components"} <= styles
    assert {"card-parts", "card-table", "card-columns"} <= scripts


def test_the_box_term_suggests_box_names_quoted_where_they_need_it(db_path):  # noqa: F811
    make(db_path, "boxes", "Shoebox")
    make(db_path, "boxes", "Old shoes")

    status, out = call(db_path, "GET", "/api/search-suggest?key=box&prefix=shoe")

    assert status == 200
    assert [(s["label"], s["value"]) for s in out] == [("Old shoes", '"Old shoes"'), ("Shoebox", "Shoebox")]
