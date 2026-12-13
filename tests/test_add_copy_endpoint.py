"""POST /api/collection adds exactly the copy that was chosen, or refuses.

The finish rule and its words are the /mcp `add_copy` tool's.

To run: uv run pytest tests/test_add_copy_endpoint.py -v
"""

import sqlite3

import pytest

from mtg_collector.db.schema import init_db
from mtg_collector.mcp_tools.copies import TOOLS
from mtg_collector.routes.collection import MAX_ADD_QTY
from tests.legacy_handler import bare_handler

NOW = "2025-01-01T00:00:00.000Z"
TWO = "print-two"
FOIL_ONLY = "print-foil"


@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "collection.sqlite")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute(
        "INSERT INTO sets (set_code, set_name, released_at, cards_fetched_at)"
        " VALUES ('tst', 'Test Set', '2025-01-01', ?)", (NOW,))
    conn.execute(
        "INSERT INTO cards (oracle_id, name, type_line) VALUES ('oracle-1', 'Card 1', 'Creature')")
    for number, (printing_id, finishes) in enumerate(
            [(TWO, '["nonfoil", "foil"]'), (FOIL_ONLY, '["foil"]')], start=1):
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
            " rarity, finishes) VALUES (?, 'oracle-1', 'tst', ?, 'R', ?)",
            (printing_id, str(number), finishes))
    conn.commit()
    conn.close()
    return path


def _add(db_path, **body):
    handler = bare_handler()
    handler.db_path = db_path
    responses = []
    handler._send_json = lambda obj, status=200: responses.append((status, obj))
    handler._api_collection_add(body)
    return responses[-1]


def _rows(db_path, sql):
    conn = sqlite3.connect(db_path)
    rows = conn.execute(sql).fetchall()
    conn.close()
    return rows


def _copies(db_path):
    return _rows(db_path, "SELECT finish, condition FROM collection ORDER BY id")


def test_no_finish_on_a_printing_with_several_is_refused(db_path):
    status, body = _add(db_path, printing_id=TWO)

    assert status == 400
    assert body["error"] == (
        "printing 'print-two' offers several finishes; say which with finish: "
        "['nonfoil', 'foil']")
    assert _copies(db_path) == []


def test_a_finish_the_printing_does_not_offer_is_refused(db_path):
    status, body = _add(db_path, printing_id=TWO, finish="etched")

    assert status == 400
    assert body["error"] == (
        "finish 'etched' is not offered by printing 'print-two'; "
        "available: ['nonfoil', 'foil']")
    assert _copies(db_path) == []


def test_no_finish_on_a_printing_with_one_adds_that_one(db_path):
    status, body = _add(db_path, printing_id=FOIL_ONLY)

    assert status == 200, body
    assert _copies(db_path) == [("foil", "Near Mint")]


def test_the_quantity_chosen_is_the_number_of_copies_and_of_batch_slots(db_path):
    status, body = _add(
        db_path, printing_id=TWO, finish="foil", condition="Damaged", qty=3,
        batch={"batch_uuid": "u-1", "batch_type": "binder_click"})

    assert status == 200, body
    assert _copies(db_path) == [("foil", "Damaged")] * 3
    assert _rows(db_path, "SELECT card_count FROM batches") == [(3,)]


def test_every_wishlist_row_the_copies_fulfil_is_reported(db_path):
    conn = sqlite3.connect(db_path)
    conn.executemany(
        "INSERT INTO wishlist (oracle_id, printing_id, added_at) VALUES ('oracle-1', ?, ?)",
        [(TWO, NOW), (None, NOW)])
    conn.commit()
    conn.close()

    status, body = _add(db_path, printing_id=TWO, finish="foil", qty=2)

    assert status == 200, body
    assert body["fulfilled_wishlist_ids"] == [1, 2]
    assert _rows(db_path, "SELECT COUNT(*) FROM wishlist WHERE fulfilled_at IS NULL") == [(0,)]


def test_the_page_and_the_tool_allow_the_same_quantity():
    (tool,) = [t for t in TOOLS if t.name == "add_copy"]

    assert tool.input_schema["properties"]["qty"]["maximum"] == MAX_ADD_QTY


@pytest.mark.parametrize("qty", [0, 1001, 1.5, "2", True])
def test_a_quantity_that_is_not_a_count_is_refused(db_path, qty):
    status, body = _add(db_path, printing_id=TWO, finish="foil", qty=qty)

    assert status == 400, body
    assert _copies(db_path) == []
