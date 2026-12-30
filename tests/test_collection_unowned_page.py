"""Searches that include unowned cards answer in two statements.

The first finds the page's printings, joining only what the search and the sort
read; the second makes every lookup a row shows, for those printings alone. The
answers have to be those of the one statement that did both: the second
statement without its restriction to the page, ordered by every sort key.

To run: uv run pytest tests/test_collection_unowned_page.py -v
"""

import json
import re
import sqlite3

import pytest

from mtg_collector.routes.collection import collection_list
from tests.test_collection_cursor import SORTS, tied_db  # noqa: F401 -- a fixture
from tests.test_collection_sort_plan import _RecordingConnection

_PAGE_ONLY = " AND p.printing_id IN (SELECT value FROM json_each(?))"

# A search of each shape, and shared-link card lists: cards owned (with several
# copies, in both finishes) and not.
_LIST = ",".join(f"{s}:{n}" for s in ("aaa", "bbb") for n in (1, 2, 3, 4, 6, 8))
QUERIES = [
    {"q": "is:unowned"},
    {"q": "card is:unowned"},
    {"q": "t:instant is:unowned"},
    {"q": "s:BBB is:unowned"},
    {"q": "is:unowned or r:rare"},
    {"cards": _LIST},
    {"cards": _LIST, "q": "t:artifact"},
]


def _ask(db, **params):
    """(body, [(sql, params)] of the statements that read printings)."""
    conn = _RecordingConnection(db)
    reply = collection_list(lambda: conn, {k: [str(v)] for k, v in params.items()})
    conn.really_close()
    assert reply.status == 200, reply.obj
    return reply.obj, [s for s in conn.statements if "FROM printings p" in s[0]]


def _in_one_statement(db, statement, params, order):
    """Every row of the result, joined and sorted whole."""
    assert _PAGE_ONLY in statement
    keys = sorted(set(re.findall(r"AS (_k\d+)", statement)), key=lambda k: int(k[2:]))
    direction = "DESC" if order == "desc" else "ASC"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        statement.replace(_PAGE_ONLY, "")
        + " ORDER BY " + ", ".join(f"{k} {direction}" for k in keys),
        params[:-1],
    ).fetchall()
    conn.close()
    return rows


def _shown(row):
    """The columns of a row that the copies and the price joins decide."""
    price = row["tcg_price"]
    return (row["printing_id"], row["finish"], row["condition"], row["qty"],
            None if price is None else str(price))


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", SORTS)
@pytest.mark.parametrize("query", QUERIES, ids=str)
def test_rows_order_totals_and_next_page_are_the_one_statement_answers(tied_db, query, sort, order):  # noqa: F811
    ask = {**query, "sort": sort, "order": order, "limit": 3}
    first, statements = _ask(tied_db, **ask)
    # The row statement runs after the one that finds the page.
    whole = _in_one_statement(tied_db, *statements[1], order)

    assert [_shown(r) for r in first["rows"]] == [_shown(r) for r in whole[:3]]
    assert first["total"] == len(whole)
    assert first["total_qty"] == sum(r["qty"] for r in whole)
    assert first["total_value"] == pytest.approx(
        sum(float(r["tcg_price"] or 0) * r["qty"] for r in whole))

    by_offset, _ = _ask(tied_db, **ask, offset=3)
    assert [_shown(r) for r in by_offset["rows"]] == [_shown(r) for r in whole[3:6]]
    # Only where no row has a copy: a cursor's seek on a copy's column can leave
    # an owned row some of its copies, which an offset does not.
    if first["next_cursor"] and not any(r["qty"] for r in whole):
        by_cursor, _ = _ask(tied_db, **ask, cursor=first["next_cursor"])
        assert by_cursor["rows"] == by_offset["rows"]


def _joined(sql):
    return set(re.findall(r"(?:FROM|JOIN) (\w+) ", sql.split("WHERE ", 1)[0]))


@pytest.mark.parametrize("q,sort,read", [
    ("is:unowned", "date_added", set()),
    ("is:unowned", "name", set()),
    ("is:unowned", "location", set()),
    ("is:unowned", "cmc", {"cards"}),
    ("is:unowned", "price", {"latest_prices"}),
    ("t:instant is:unowned", "date_added", {"cards"}),
    ("s:bbb is:unowned", "price", {"latest_prices"}),
])
def test_only_the_returned_rows_get_lookups_the_search_and_sort_do_not_need(tied_db, q, sort, read):  # noqa: F811
    body, statements = _ask(tied_db, q=q, sort=sort, limit=2)
    (find, _), (show, show_params) = statements[:2]
    assert _joined(find) == {"printings", "collection"} | read, find
    assert " LIMIT ? OFFSET ?" in find
    assert _PAGE_ONLY in show
    assert json.loads(show_params[-1]) == [r["printing_id"] for r in body["rows"]]


def test_a_name_search_does_not_read_every_printing(tied_db):  # noqa: F811
    _, statements = _ask(tied_db, q="card is:unowned", sort="date_added", limit=2)
    conn = sqlite3.connect(tied_db)
    for sql, params in statements:
        plan = [r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
        assert not [s for s in plan if re.match(r"SCAN (p|printings)\b", s)], plan
    conn.close()
