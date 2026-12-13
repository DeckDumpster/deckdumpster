"""The booster endpoints say how many copies of each printing the caller owns.

Crack-a-pack and Explore sheets are pages that show cards you may not own, so
`POST /api/generate` and `GET /api/sheets` carry `owned_qty` per printing.

To run: uv run pytest tests/test_booster_owned_counts.py -v
"""

import json
import sqlite3
from contextlib import closing

import pytest

from mtg_collector.services.pack_generator import PackGenerator
from tests.fixture_db import relax_durability
from tests.legacy_handler import bare_handler

SET, PRODUCT, SEED = "fdn", "play", 7


@pytest.fixture
def db_path(tmp_path, migrated_fixture_db, db_pool):
    path = db_pool.copy(migrated_fixture_db, tmp_path / "collection.sqlite")
    yield str(path)
    db_pool.release(path)


def _own(db_path, printing_id):
    """Two owned copies (one foil) and one sold, which is not owned."""
    with closing(sqlite3.connect(db_path)) as conn:
        relax_durability(conn)
        for finish, status in (("nonfoil", "owned"), ("foil", "owned"), ("nonfoil", "sold")):
            conn.execute(
                "INSERT INTO collection (printing_id, finish, status, acquired_at, source)"
                " VALUES (?, ?, ?, '2026-01-01T00:00:00Z', 'test')",
                (printing_id, finish, status))
        conn.commit()


def _call(db_path, method, *args):
    handler = bare_handler()
    handler.db_path = db_path
    handler.generator = PackGenerator(db_path)
    out = []
    handler._send_json = lambda obj, status=200: out.append((status, obj))
    getattr(handler, method)(*args)
    status, body = out[-1]
    assert status == 200, body
    return body


def _generate(db_path):
    return _call(db_path, "_api_generate", {"set_code": SET, "product": PRODUCT, "seed": SEED})["cards"]


def _sheet_cards(db_path):
    body = _call(db_path, "_api_sheets", SET, PRODUCT)
    return [c for sheet in body["sheets"].values() for c in sheet["cards"]]


@pytest.mark.parametrize("cards_of", [_generate, _sheet_cards], ids=["generate", "sheets"])
def test_every_card_carries_the_callers_owned_qty_of_that_printing(db_path, cards_of):
    owned = cards_of(db_path)[0]["printing_id"]
    _own(db_path, owned)

    cards = cards_of(db_path)

    assert {c["owned_qty"] for c in cards if c["printing_id"] == owned} == {2}
    assert {c["owned_qty"] for c in cards if c["printing_id"] != owned} == {0}


@pytest.mark.parametrize("cards_of", [_generate, _sheet_cards], ids=["generate", "sheets"])
def test_every_card_carries_a_pip_per_finish_as_set_browse_does(db_path, cards_of):
    owned = cards_of(db_path)[0]["printing_id"]
    _own(db_path, owned)

    cards = cards_of(db_path)

    for card in cards:
        held = {o["finish"]: o["qty"] for o in card["owned"]}
        assert set(json.loads(card["finishes"])) <= set(held)
        expected = {"nonfoil": 1, "foil": 1} if card["printing_id"] == owned else {}
        assert {f: q for f, q in held.items() if q} == expected


@pytest.mark.parametrize("cards_of", [_generate, _sheet_cards], ids=["generate", "sheets"])
def test_every_card_carries_what_the_add_control_and_the_modal_need(db_path, cards_of):
    cards = cards_of(db_path)

    assert all(c["finishes"] and c["type_line"] and c["set_name"] and c["layout"] for c in cards)
