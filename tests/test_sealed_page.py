"""The sealed page: the real `sealed.html` / `sealed.js` in Chromium, with the API
answered by the real handler over a seeded database, so each action is checked by
what it leaves in the store.

To run: uv run pytest tests/test_sealed_page.py -v
"""

import json
import sqlite3

import pytest
from playwright.sync_api import expect

from mtg_collector.db.models import SealedCollectionEntry, SealedCollectionRepository
from tests.test_box_controls_page import ORIGIN, browser, page  # noqa: F401 -- fixtures
from tests.test_boxes import db_path, query  # noqa: F401
from tests.viewport import resize


@pytest.fixture(autouse=True)
def sealed(db_path):  # noqa: F811
    """A box holding two packs and one card, packs held in quantity, and one opened."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    contents = json.dumps({"card": [{"name": "Lightning Bolt"}]})
    for uuid, name, category, tcg, body in [
        ("kit", "Test Bundle", "bundle", "11", contents),
        ("pack", "Test Play Booster Pack", "booster_pack", "22", None),
    ]:
        conn.execute(
            "INSERT INTO sealed_products (uuid, name, set_code, category, tcgplayer_product_id,"
            " contents_json, imported_at) VALUES (?, ?, 'tst', ?, ?, ?, 'x')",
            (uuid, name, category, tcg, body))
    conn.execute("INSERT INTO sealed_product_cards (sealed_product_uuid, mtgjson_uuid, quantity,"
                 " source_type) VALUES ('kit', 'm1', 1, 'card')")
    conn.execute("INSERT INTO mtgjson_uuid_map (uuid, set_code, collector_number) VALUES ('m1', 'tst', '1')")
    for tcg, price in [("11", 40.0), ("22", 5.0)]:
        conn.execute("INSERT INTO sealed_prices (tcgplayer_product_id, market_price, low_price,"
                     " observed_at) VALUES (?, ?, 1, '2026-01-01')", (tcg, price))
    repo = SealedCollectionRepository(conn)
    for uuid, quantity, price, status in [
        ("kit", 2, 30.0, "owned"), ("pack", 12, 4.0, "owned"), ("pack", 1, 4.0, "opened"),
    ]:
        repo.add(SealedCollectionEntry(
            id=None, sealed_product_uuid=uuid, quantity=quantity, purchase_price=price, status=status))
    conn.commit()
    conn.close()


def entries(db_path):  # noqa: F811
    return [(r["sealed_product_uuid"], r["quantity"], r["status"]) for r in query(
        db_path, "SELECT * FROM sealed_collection ORDER BY id")]


def _open(page):  # noqa: F811
    page.goto(f"{ORIGIN}/sealed")
    page.wait_for_selector(".ctable .trow")


def _names(page):  # noqa: F811
    return page.locator(".ctable .trow .nm").all_inner_texts()


def _sheet(page, name):  # noqa: F811
    page.locator(".ctable .trow", has_text=name).first.locator(".c-name").click()
    page.wait_for_selector(".sheet .entry")


def _submit(page):  # noqa: F811
    page.locator(".sheet [type=submit]").click()
    expect(page.locator(".sheet")).to_have_count(0)


def test_the_header_totals_what_is_held_and_opened_products_start_folded(page):  # noqa: F811
    _open(page)
    stats = page.locator(".phead .stats > span").all_inner_texts()
    assert stats == ["14 items", "$108.00 paid", "$140.00 market", "+$32.00"]
    assert sorted(_names(page)) == ["Test Bundle", "Test Play Booster Pack"]
    page.get_by_role("button", name="Show 1").click()
    assert len(_names(page)) == 3


def test_with_nothing_held_the_page_offers_to_add(page, db_path):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM sealed_collection")
    conn.commit()
    conn.close()
    page.goto(f"{ORIGIN}/sealed")
    page.locator("main .empty button", has_text="Add sealed").click()
    expect(page.locator(".sheet")).to_contain_text("Add sealed")


def test_the_search_is_the_filter(page):  # noqa: F811
    _open(page)
    for query_text, names in [
        ("t:bundle", ["Test Bundle"]),
        ("s:tst -t:bundle is:owned", ["Test Play Booster Pack"]),
        ("is:opened", ["Test Play Booster Pack"]),
        ("is:sold", []),
        ("year:1999", []),
    ]:
        page.fill("#q", query_text)
        assert _names(page) == names, query_text
    page.get_by_role("button", name="Clear search").click()
    assert len(_names(page)) == 2
    assert page.locator("select").count() == 0


def test_the_grid_shows_a_tile_a_product_and_is_remembered(page):  # noqa: F811
    _open(page)
    page.get_by_role("button", name="Grid").click()
    expect(page.locator(".stile")).to_have_count(2)
    page.reload()
    expect(page.locator(".stile")).to_have_count(2)


def test_selling_some_of_an_entry_splits_it(page, db_path):  # noqa: F811
    _open(page)
    _sheet(page, "Booster Pack")
    page.locator('.sheet .entry [data-do="sold"]').click()
    page.fill('.sheet [name="quantity"]', "2")
    page.fill('.sheet [name="sale_price"]', "6")
    _submit(page)
    assert entries(db_path)[1:] == [("pack", 10, "owned"), ("pack", 1, "opened"), ("pack", 2, "sold")]


def test_opening_one_of_two_shows_what_is_added_and_splits_the_entry(page, db_path):  # noqa: F811
    _open(page)
    page.get_by_role("button", name="Open a product…").click()
    page.locator(".sheet .pick", has_text="Test Bundle").click()
    expect(page.locator(".sheet .cardlist")).to_contain_text("Lightning Bolt")
    _submit(page)
    assert ("kit", 1, "owned") in entries(db_path) and ("kit", 1, "opened") in entries(db_path)
    assert query(db_path, "SELECT COUNT(*) AS n FROM collection WHERE source = 'sealed_open'") == [{"n": 1}]


def test_a_product_with_no_card_list_is_only_marked_opened(page, db_path):  # noqa: F811
    _open(page)
    _sheet(page, "Booster Pack")
    page.locator('.sheet .entry [data-do="open"]').click()
    page.fill('.sheet [name="quantity"]', "3")
    _submit(page)
    assert entries(db_path)[-1] == ("pack", 3, "opened")


@pytest.mark.parametrize("keep,left", [
    (True, [("pack", 10, "owned"), ("pack", 1, "opened"), ("pack", 2, "opened")]),
    (False, [("pack", 10, "owned"), ("pack", 1, "opened")]),
])
def test_opened_units_stay_in_the_list_only_while_the_box_is_ticked(page, db_path, keep, left):  # noqa: F811
    _open(page)
    _sheet(page, "Booster Pack")
    page.locator('.sheet .entry [data-do="open"]').click()
    box = page.get_by_label("Keep it in sealed as opened")
    expect(box).to_be_checked()
    box.set_checked(keep)
    page.fill('.sheet [name="quantity"]', "2")
    _submit(page)
    assert entries(db_path)[1:] == left


def test_opening_the_last_unit_unticked_removes_the_entry_and_keeps_the_cards(page, db_path):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE sealed_collection SET quantity = 1 WHERE sealed_product_uuid = 'kit'")
    conn.commit()
    conn.close()
    _open(page)
    _sheet(page, "Test Bundle")
    page.locator('.sheet .entry [data-do="open"]').click()
    page.get_by_label("Keep it in sealed as opened").uncheck()
    _submit(page)
    assert [e for e in entries(db_path) if e[0] == "kit"] == []
    assert query(db_path, "SELECT COUNT(*) AS n FROM collection WHERE source = 'sealed_open'") == [{"n": 1}]
    # The sheet closes before the page has read the list again.
    expect(page.locator(".ctable .trow .nm", has_text="Test Bundle")).to_have_count(0)


def test_a_product_of_unknown_kind_reads_other(page, db_path):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE sealed_products SET category = 'unknown' WHERE uuid = 'kit'")
    conn.commit()
    conn.close()
    _open(page)
    expect(page.locator(".ctable .trow", has_text="Test Bundle")).to_contain_text("Other")


def test_add_edit_and_delete_an_entry(page, db_path):  # noqa: F811
    _open(page)
    page.get_by_role("button", name="Add sealed").click()
    page.fill("#psearch", "Bundle")
    page.locator(".sheet .pick").click()
    page.fill('.sheet [name="purchase_price"]', "0")
    _submit(page)
    assert entries(db_path)[-1] == ("kit", 1, "owned")

    _sheet(page, "Test Bundle")
    page.locator('.sheet .entry [data-do="edit"]').first.click()
    page.fill('.sheet [name="notes"]', "shelf")
    page.select_option('.sheet [name="standing"]', "listed")
    _submit(page)
    [added] = query(db_path, "SELECT purchase_price, notes, status FROM sealed_collection WHERE notes = 'shelf'")
    assert added == {"purchase_price": 0.0, "notes": "shelf", "status": "listed"}

    _sheet(page, "Test Bundle")
    page.locator(".sheet .entry", has_text="Listed").locator('[data-do="edit"]').click()
    page.get_by_role("button", name="Delete…").click()
    page.get_by_role("button", name="Delete entry").click()
    expect(page.locator(".sheet")).to_have_count(0)
    assert len(entries(db_path)) == 3


def test_marking_the_shown_asks_first_and_changes_only_what_is_shown(page, db_path):  # noqa: F811
    _open(page)
    page.fill("#q", "t:pack")
    page.get_by_role("button", name="More").click()
    page.get_by_role("menuitem", name="Mark the shown as sold…").click()
    expect(page.locator(".sheet h2")).to_have_text("Mark 12 items sold?")
    assert entries(db_path)[1] == ("pack", 12, "owned")
    _submit(page)
    assert entries(db_path) == [("kit", 2, "owned"), ("pack", 12, "sold"), ("pack", 1, "opened")]


def test_a_phone_has_every_action_in_the_menu_and_one_value_a_row(page):  # noqa: F811
    _open(page)
    resize(page, 390, 800)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    visible = page.locator(".ctable .trow").first.locator(":scope > span:visible")
    assert visible.count() == 2
    expect(page.get_by_role("button", name="Add sealed")).to_be_hidden()
    page.get_by_role("button", name="More").click()
    items = page.locator(".sheet [role=menuitem]").all_inner_texts()
    assert items == ["Add sealed", "Open a product…", "Mark the shown as opened…", "Mark the shown as sold…"]
