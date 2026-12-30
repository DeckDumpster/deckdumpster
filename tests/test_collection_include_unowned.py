"""The person's "include cards I don't own" setting on /api/collection.

The Collection page sends `include_unowned=setting`. With the setting on, a
search about cards returns the owned rows as before plus one row for each other
matching printing, owned rows first when `owned_first=1`.

To run: uv run pytest tests/test_collection_include_unowned.py -v
"""

import sqlite3

import pytest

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


def test_owned_first_needs_the_setting(db):
    _turn(db, "0")
    query = {**PAGE, "q": "is:unowned or r:rare", "sort": "cmc"}
    assert _rows(db, **query, owned_first="1") == _rows(db, **query)
    _turn(db, "1")
    flags = [r["status"] in ("owned", "ordered", "mixed") for r in _rows(db, **query, owned_first="1")]
    assert flags == sorted(flags, reverse=True) and set(flags) == {True, False}
