"""The capture database for `/set-value`: the two sets the set value mockup shows.

`testenv shots` judges the page against images of issue #851's mockup, which draw
Innistrad and Secrets of Strixhaven with their prices and the copies owned
(`/set-value?s=isd&s=sos`). The test fixture holds no card of either, so a capture
of this page alone is filled from tests/fixtures/shots-set-value.json, the rows the
mockup itself draws. Every figure on the page is still computed by the page's own
reads from the rows written here.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mtg_collector.db.models import (
    Card,
    CardRepository,
    CollectionEntry,
    CollectionRepository,
    Printing,
    PrintingRepository,
)

PATHS = ("/set-value",)
ROWS = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-set-value.json"
SEEN = "2026-12-15T00:00:00Z"


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture with the mockup's printings, prices and copies."""
    data = json.loads(ROWS.read_text())
    for code, name, set_type, released in data["sets"]:
        conn.execute(
            "INSERT INTO sets (set_code, set_name, set_type, released_at, cards_fetched_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (set_code) DO UPDATE SET"
            " set_name = excluded.set_name, set_type = excluded.set_type,"
            " released_at = excluded.released_at, cards_fetched_at = excluded.cards_fetched_at",
            (code, name, set_type, released, SEEN))
    cards, printings, copies = CardRepository(conn), PrintingRepository(conn), CollectionRepository(conn)
    for row in data["cards"]:
        card = dict(zip(data["columns"], row))
        code, number = card["set_code"], card["collector_number"]
        ref = f"{code}-{number}"
        cards.upsert(Card(oracle_id=ref, name=card["name"], colors=card["colors"]))
        printings.upsert(Printing(
            printing_id=ref, oracle_id=ref, set_code=code, collector_number=number,
            rarity=card["rarity"], finishes=card["finishes"], frame_effects=card["frame_effects"],
            border_color=card["border_color"], full_art=bool(card["full_art"]),
            promo=bool(card["promo"]), promo_types=card["promo_types"]))
        if card["price"] is not None:
            conn.execute(
                "INSERT INTO latest_prices (set_code, collector_number, source, price_type, price, observed_at)"
                " VALUES (?, ?, 'tcgplayer', 'normal', ?, ?)", (code, number, card["price"], SEEN))
        for _ in range(card["owned"]):
            copies.add(CollectionEntry(id=None, printing_id=ref, finish="nonfoil"))
