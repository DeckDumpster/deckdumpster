"""The person's "include cards I don't own" setting on /api/collection.

The Collection page sends `include_unowned=setting`. With the setting on, a
search about cards returns the owned rows as before plus one row for each other
matching printing, owned rows first when `owned_first=1`.

To run: uv run pytest tests/test_collection_include_unowned.py -v
"""

import re
import sqlite3
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

import mtg_collector
from tests.live_server import serving
from tests.test_collection_cursor import SORTS, _walk, tied_db  # noqa: F401 -- a fixture
from tests.test_collection_totals import _call

PAGE = {"include_unowned": "setting"}


def _sql(db, statement, *params):
    conn = sqlite3.connect(db)
    conn.execute(statement, params)
    conn.commit()
    conn.close()


@pytest.fixture
def db(tied_db):  # noqa: F811
    """tied_db with a sold copy of a printing nobody else holds (p4)."""
    _sql(tied_db, "INSERT INTO collection (printing_id, finish, condition, acquired_at, source, status, card_name) "
                  "VALUES ('p4', 'nonfoil', 'Near Mint', '2025-01-02', 'manual', 'sold', 'Card 0')")
    _sql(tied_db, "UPDATE collection SET status = 'ordered' WHERE printing_id = 'p5'")
    return tied_db


def _turn(db, value):
    _sql(db, "INSERT OR REPLACE INTO settings (key, value) VALUES ('include_unowned', ?)", value)


def _rows(db, **params):
    return _call(db, {"limit": 500, **params})["rows"]


def _ident(row):
    return (row["printing_id"], row.get("collection_id"), row["finish"], row["condition"], row["status"])


@pytest.mark.parametrize("extra", [{}, {"expand": "copies"}], ids=["grouped", "copies"])
def test_a_search_adds_one_row_for_each_printing_not_owned(db, extra):
    query = {**PAGE, **extra, "q": "card"}
    _turn(db, "0")
    off = _call(db, {**query, "limit": 500})
    _turn(db, "1")
    on = _call(db, {**query, "limit": 500})

    owned = [r for r in on["rows"] if r["owned"]]
    others = [r for r in on["rows"] if not r["owned"]]
    # The owned rows are the same rows, with every key they had.
    key = lambda r: str(_ident(r))  # noqa: E731
    assert sorted(({**r, "owned": True} for r in off["rows"]), key=key) == sorted(owned, key=key)
    everything = {f"p{n}" for n in range(1, 17)}
    assert sorted(r["printing_id"] for r in others) == sorted(
        everything - {r["printing_id"] for r in off["rows"]})
    # Only a sold copy: not owned.
    (sold,) = [r for r in others if r["printing_id"] == "p4"]
    assert (sold["qty"], sold["status"], sold["location"]) == (0, None, None)

    assert on["total"] == len(on["rows"])
    assert on["total_owned"] == len(owned)
    assert (on["total_qty"], on["total_value"]) == (off["total_qty"], off["total_value"])
    assert "total_owned" not in off

    # Counted the same when the first page is not the whole result.
    first = _call(db, {**query, "limit": 3})
    assert [first[k] for k in ("total", "total_owned", "total_qty", "total_value")] == [
        on[k] for k in ("total", "total_owned", "total_qty", "total_value")]


@pytest.mark.parametrize("params", [
    {},
    {"q": "order:cmc direction:desc"},
    {"q": "status:sold"},
    {"q": "card status:owned"},
    {"q": "deck!=*"},
    {"q": "-binder:x"},
    {"q": "is:unassigned"},
    {"q": "added>=2025-01-02"},
    {"q": "card is:owned"},
    {"q": "is:unowned"},
    {"cards": "aaa:1,aaa:4,bbb:2", "owned_first": "1"},
], ids=str)
def test_the_setting_leaves_these_as_they_were(db, params):
    _turn(db, "0")
    off = _call(db, {**PAGE, **params, "limit": 500})
    _turn(db, "1")
    on = _call(db, {**PAGE, **params, "limit": 500})
    on.pop("total_owned", None)
    assert on == off


def test_a_caller_that_does_not_ask_gets_owned_cards_only(db):
    _turn(db, "0")
    off = _call(db, {"q": "card"})
    _turn(db, "1")
    assert _call(db, {"q": "card"}) == off


def test_price_is_about_the_card(db):
    _turn(db, "1")
    rows = _rows(db, **PAGE, q="price>=0")
    assert {r["owned"] for r in rows} == {True, False}


@pytest.mark.parametrize("setting", ["0", "1"])
def test_is_owned_is_the_owned_and_ordered_copies(db, setting):
    _turn(db, setting)
    got = _rows(db, **PAGE, q="card is:owned")
    assert {r["status"] for r in got} == {"owned", "ordered"}
    assert sorted(map(_ident, got)) == sorted(map(_ident, _rows(db, q="card")))


@pytest.mark.parametrize("first", ["1", ""], ids=["owned-first", "mixed"])
@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", SORTS)
def test_paging_holds_the_one_order(db, sort, order, first):
    _turn(db, "1")
    query = {**PAGE, "q": "card", "sort": sort, "order": order, "owned_first": first}
    whole = _rows(db, **query)
    # Counted without the rows in hand.
    assert _call(db, {**query, "limit": 3})["total"] == len(whole)

    flags = [r["owned"] for r in whole]
    if first:
        assert flags == sorted(flags, reverse=True)
        # Each part is in the chosen order, which is the unparted list's.
        mixed = _rows(db, **{**query, "owned_first": ""})
        assert whole == sorted(mixed, key=lambda r: not r["owned"])

    by_offset = [r for offset in range(0, len(whole), 3)
                 for r in _call(db, {**query, "limit": 3, "offset": offset})["rows"]]
    assert list(map(_ident, by_offset)) == list(map(_ident, whole))
    walked, _ = _walk(db, 3, **query)
    assert list(map(_ident, walked)) == list(map(_ident, whole))


@pytest.mark.parametrize("extra", [{}, {"expand": "copies"}], ids=["grouped", "copies"])
@pytest.mark.parametrize("q", ["t:instant", "r:rare", "s:bbb", "c:r or r:common", "price>=1", "is:wanted"])
def test_the_total_is_the_number_of_rows(db, q, extra):
    _turn(db, "1")
    _sql(db, "INSERT INTO wishlist (oracle_id, added_at) VALUES ('o1', '2025-01-01'), ('o1', '2025-01-02')")
    query = {**PAGE, **extra, "q": q}
    whole = _rows(db, **query)
    assert whole and _call(db, {**query, "limit": 1})["total"] == len(whole)


def test_owned_first_needs_the_setting(db):
    _turn(db, "0")
    query = {**PAGE, "q": "is:unowned or r:rare", "sort": "cmc"}
    assert _rows(db, **query, owned_first="1") == _rows(db, **query)
    _turn(db, "1")
    flags = [r["status"] in ("owned", "ordered", "mixed") for r in _rows(db, **query, owned_first="1")]
    assert flags == sorted(flags, reverse=True) and set(flags) == {True, False}


def test_the_user_path_in_the_browser(db):
    """Turn the setting on at Home, search, part and unpart the owned, narrow, clear."""
    static = Path(mtg_collector.__file__).parent / "static"
    with serving(static, db) as server, sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        base = "http://%s:%d" % server.server_address
        rows, line = page.locator("#vtbody .trow[data-i]"), page.locator("#status")
        unowned, sortbtn = page.locator("#vtbody .trow.unowned"), page.locator("#sortbtn")
        owned_first = page.get_by_role("menuitemradio", name="Owned first")

        page.goto(base + "/collection")
        rows.first.wait_for()
        expect(sortbtn).to_be_hidden()

        page.goto(base + "/")
        on = page.locator("#include-unowned [data-v='1']")
        expect(on).to_have_attribute("aria-pressed", "false")
        on.click()
        page.locator(".toast").wait_for()

        page.goto(base + "/collection")
        rows.first.wait_for()
        expect(unowned).to_have_count(0)  # nothing typed: the collection
        page.locator("#search-input").fill("card")
        expect(line).to_have_text(re.compile(r"^\d+ results, \d+ owned"))
        # The table draws only the rows in view, so the order is read off the result.
        flags = "allCards.map(c => c.owned)"
        parted = page.evaluate(flags)
        assert parted == sorted(parted, reverse=True) and set(parted) == {True, False}

        sortbtn.click()
        expect(owned_first).to_have_attribute("aria-checked", "true")
        owned_first.click()
        page.wait_for_function(
            "() => { const f = allCards.map(c => c?.owned);"
            " return f.indexOf(false) >= 0 && f.indexOf(false) < f.lastIndexOf(true); }")
        page.reload()  # remembered
        rows.first.wait_for()
        sortbtn.click()
        expect(owned_first).to_have_attribute("aria-checked", "false")
        page.keyboard.press("Escape")

        page.locator("#search-input").fill("is:owned card")
        expect(line).to_have_text(re.compile(r"^\d+ cards"))
        expect(unowned).to_have_count(0)
        page.locator("#search-clear").click()
        expect(line).to_have_text(re.compile(r"^\d+ cards"))
        expect(unowned).to_have_count(0)
        assert not errors, errors
        browser.close()
