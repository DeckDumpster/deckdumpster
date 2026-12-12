"""What the binder page reads: /api/binders, through the handler's own methods.

A row carries the copy's status, price and holder, and the binder's total is the
sum of the prices its rows show (in the source `price_sources` names), counting
only copies you still have.
"""

import sqlite3
import tempfile
from os import unlink

import pytest

from mtg_collector.db.models import CollectionRepository
from mtg_collector.db.schema import init_db
from tests.legacy_handler import bare_handler

NOW = "2025-01-01T00:00:00.000Z"

# (collection_id, printing, finish, status)
COPIES = [
    (1, "p1", "nonfoil", "owned"),   # held by a deck
    (2, "p2", "foil", "ordered"),    # held by a cube
    (3, "p1", "nonfoil", "sold"),    # gone, so not part of the value
    (4, "p3", "nonfoil", "owned"),   # held by nothing, and no price
]


@pytest.fixture
def db_path():
    path = tempfile.mkstemp(suffix=".sqlite")[1]
    conn = sqlite3.connect(path)
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    for n in (1, 2, 3):
        conn.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES (?, ?, 'Creature')",
                     (f"o{n}", f"Card {n}"))
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity,"
            " finishes) VALUES (?, ?, 'tst', ?, 'rare', '[\"nonfoil\", \"foil\"]')",
            (f"p{n}", f"o{n}", str(n)))
    for source, price_type, cn, price in [
        ("tcgplayer", "normal", "1", 1.5), ("cardkingdom", "normal", "1", 2.0),
        ("tcgplayer", "foil", "2", 7.25), ("cardkingdom", "foil", "2", 9.0),
    ]:
        conn.execute(
            "INSERT INTO latest_prices (set_code, collector_number, source, price_type, price,"
            " observed_at) VALUES ('tst', ?, ?, ?, ?, ?)", (cn, source, price_type, price, NOW))
    conn.execute("INSERT INTO binders (id, name, created_at, updated_at) VALUES (1, 'B', ?, ?)",
                 (NOW, NOW))
    for cid, pid, finish, status in COPIES:
        conn.execute(
            "INSERT INTO collection (id, printing_id, finish, status, binder_id, acquired_at,"
            " source, purchase_price) VALUES (?, ?, ?, ?, 1, ?, 'manual', 100)",
            (cid, pid, finish, status, NOW))
    conn.execute("INSERT INTO decks (id, name, created_at, updated_at) VALUES (5, 'Burn', ?, ?)",
                 (NOW, NOW))
    conn.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) VALUES (5, 'p1', 1)")
    conn.execute("INSERT INTO cubes (id, name, created_at, updated_at) VALUES (6, 'Box', ?, ?)",
                 (NOW, NOW))
    conn.execute("INSERT INTO cube_copies (collection_id, cube_id) VALUES (2, 6)")
    conn.commit()
    conn.close()
    yield path
    unlink(path)


def get(db_path, method, *args):
    handler = bare_handler()
    handler.db_path = db_path
    out = []
    handler._send_json = lambda obj, status=200: out.append((status, obj))
    getattr(handler, method)(*args)
    status, body = out[-1]
    assert status == 200, body
    return body


def _use_source(db_path, value):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('price_sources', ?)",
                 (value,))
    conn.commit()
    conn.close()


def test_each_copy_carries_its_status_holder_and_price(db_path):
    rows = {r["id"]: r for r in get(db_path, "_api_binder_cards", 1)}

    held = {cid: (r["status"], r["deck_id"], r["deck_name"], r["cube_id"], r["cube_name"],
                  r["price"]) for cid, r in rows.items()}
    assert held == {
        1: ("owned", 5, "Burn", None, None, 1.5),
        2: ("ordered", None, None, 6, "Box", 7.25),
        3: ("sold", None, None, None, None, 1.5),
        4: ("owned", None, None, None, None, None),
    }


@pytest.mark.parametrize("sources,prices,total", [
    ("tcg,ck", {1: 1.5, 2: 7.25}, 8.75),
    ("ck,tcg", {1: 2.0, 2: 9.0}, 11.0),
])
def test_the_total_is_the_shown_prices_of_the_copies_you_still_have(db_path, sources, prices,
                                                                    total):
    _use_source(db_path, sources)

    rows = {r["id"]: r for r in get(db_path, "_api_binder_cards", 1)}

    assert {cid: rows[cid]["price"] for cid in prices} == prices
    assert get(db_path, "_api_binder_get", 1)["total_value"] == total
    assert get(db_path, "_api_binders_list")[0]["total_value"] == total


def test_a_binder_that_has_held_cards_can_be_deleted(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO movement_log (collection_id, to_binder_id, changed_at)"
                 " VALUES (4, 1, ?)", (NOW,))
    conn.commit()
    conn.close()

    assert get(db_path, "_api_binder_delete", 1) == {"ok": True}
    assert get(db_path, "_api_binders_list") == []


def test_a_copy_a_cube_holds_names_it_to_the_picker(db_path):
    """The picker leaves held copies out; without the holder a cube's copy
    would be filed and the whole add refused."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    copies = {c["id"]: c["cube_id"] for c in CollectionRepository(conn).get_copies("p2")}
    conn.close()

    assert copies == {2: 6}
