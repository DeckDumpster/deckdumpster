"""The capture database for `/orders/118`: the order issue #853's images show.

`testenv shots` judges the order page against images of the issue's mockup, which draw
one order of four Innistrad cards on their way. The test fixture holds neither the set
nor an order, so a capture of this path alone is filled from tests/fixtures/shots-order.json.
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
    Order,
    OrderRepository,
    Printing,
    PrintingRepository,
    Set,
    SetRepository,
)

PATHS = ("/orders/118",)
DATA = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-order.json"


def fill(conn: sqlite3.Connection) -> None:
    """Add the order, its cards, their printings and their prices to a copy of the fixture."""
    data = json.loads(DATA.read_text())
    order = data["order"]
    orders = OrderRepository(conn)
    orders.add(Order(**{**order, "id": None}))
    conn.execute("UPDATE orders SET id = ? WHERE order_number = ?", (order["id"], order["order_number"]))
    observed = order["order_date"]
    for c in data["copies"]:
        SetRepository(conn).upsert(Set(set_code=c["set_code"], set_name=c["set_name"]))
        CardRepository(conn).upsert(Card(
            oracle_id=c["printing_id"], name=c["name"], type_line=c["type_line"],
            mana_cost=c["mana_cost"], cmc=c["cmc"]))
        PrintingRepository(conn).upsert(Printing(
            printing_id=c["printing_id"], oracle_id=c["printing_id"], set_code=c["set_code"],
            collector_number=c["collector_number"], rarity=c["rarity"], image_uri=c["image_uri"],
            finishes=["nonfoil"]))
        CollectionRepository(conn).add(CollectionEntry(
            id=None, printing_id=c["printing_id"], finish=c["finish"], condition=c["condition"],
            status=c["status"], purchase_price=c["purchase_price"], order_id=order["id"]))
        conn.executemany(
            "INSERT OR REPLACE INTO latest_prices"
            " (set_code, collector_number, source, price_type, price, observed_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [(c["set_code"], c["collector_number"], source, price_type, price, observed)
             for source, price_type, price in (("tcgplayer", "normal", c["tcg"]),
                                               ("cardkingdom", "buylist_normal", c["ck"]))])
