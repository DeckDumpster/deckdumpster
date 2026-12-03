"""`BatchRepository.source_images`: the distinct photo names of a batch's cards, in card order (sp-temy10)."""

import sqlite3

from mtg_collector.db.models import BatchRepository
from mtg_collector.db.schema import init_db


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    conn.execute("INSERT INTO batches (batch_uuid, name, batch_type, created_at) VALUES ('b', 'b', 'corner', 'x')")
    for n, name in ((1, "Alpha"), (2, "Beta"), (3, "Gamma"), (4, "Delta")):
        conn.execute("INSERT INTO cards (oracle_id, name, type_line) VALUES (?, ?, 'Creature')", (f"o{n}", name))
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes)"
            " VALUES (?, ?, 'tst', ?, 'R', '[\"nonfoil\"]')", (f"p{n}", f"o{n}", str(n)))
    return conn


def _own(conn, printing, photo, batch=1):
    conn.execute(
        "INSERT INTO collection (printing_id, card_name, finish, condition, status, source_image, batch_id, acquired_at, source)"
        " VALUES (?, (SELECT card_name FROM printings WHERE printing_id = ?), 'nonfoil', 'Near Mint', 'owned', ?, ?, 'x', 'test')",
        (printing, printing, photo, batch))


def test_source_images_are_distinct_in_card_order_and_skip_null():
    conn = _conn()
    # Card order is by name: Alpha(b.jpg), Beta(a.jpg), Delta(none), Gamma(b.jpg)
    _own(conn, "p3", "b.jpg")
    _own(conn, "p1", "b.jpg")
    _own(conn, "p2", "a.jpg")
    _own(conn, "p4", None)
    assert BatchRepository(conn).source_images(1) == ["b.jpg", "a.jpg"]


def test_source_images_ignore_other_batches():
    conn = _conn()
    _own(conn, "p1", "mine.jpg")
    _own(conn, "p2", "theirs.jpg", batch=None)
    assert BatchRepository(conn).source_images(1) == ["mine.jpg"]
