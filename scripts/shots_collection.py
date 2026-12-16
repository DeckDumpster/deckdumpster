"""The capture database for `/collection`: the rows and totals the collection mockup shows.

`testenv shots` judges `/collection` against images of issue #843's mockup, which draw
the first page of a large collection by name under its whole-result count and value. The
deck and cube the other captures use reach neither, so a capture of `/collection` alone
is filled from shots_collection.json: the first rows of the mockup's own data
(design/system, caaceff95), with sample copies, named to sort after them, making up the
total. Every figure on the page is still computed by the page's own reads.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mtg_collector.db.models import (
    STATE_NAME_TO_ID,
    BinderRepository,
    Card,
    CardRepository,
    CollectionEntry,
    CollectionRepository,
    CubeRepository,
    Deck,
    DeckRepository,
    Order,
    OrderRepository,
    Printing,
    PrintingRepository,
)

PATHS = ("/collection",)
ROWS = Path(__file__).resolve().parent / "shots_collection.json"
CARDS, VALUE = 10704, 6767.65


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture, which holds no copies, with the mockup's rows."""
    # As a served database is. Left in another mode, the page's first two requests race
    # to switch it, one is refused as locked, and the capture is of a page still loading.
    conn.commit()
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executemany("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                     [("price_sources", "tcg,ck"), ("image_display", "crop")])
    cards, printings = CardRepository(conn), PrintingRepository(conn)
    copies, decks, cubes = CollectionRepository(conn), DeckRepository(conn), CubeRepository(conn)
    binders = BinderRepository(conn)

    def price(set_code: str, number: str, source: str, finish: str, value: float) -> None:
        kind = "normal" if finish == "nonfoil" else "foil"
        for table in ("prices", "latest_prices"):
            if table == "latest_prices":
                conn.execute("DELETE FROM latest_prices WHERE set_code=? AND collector_number=?"
                             " AND source=? AND price_type=?", (set_code, number, source, kind))
            conn.execute(
                f"INSERT OR REPLACE INTO {table}"
                " (set_code, collector_number, source, price_type, price, observed_at)"
                " VALUES (?, ?, ?, ?, ?, date('now'))", (set_code, number, source, kind, value))

    def printing(row: dict) -> None:
        conn.execute("INSERT OR IGNORE INTO sets (set_code, set_name) VALUES (?, ?)",
                     (row["set_code"], row["set_name"]))
        cards.upsert(Card(oracle_id=row["oracle_id"], name=row["name"], type_line=row["type_line"],
                          mana_cost=row["mana_cost"], cmc=row["cmc"]))
        printings.upsert(Printing(
            printing_id=row["printing_id"], oracle_id=row["oracle_id"], set_code=row["set_code"],
            collector_number=row["collector_number"], rarity=row["rarity"], image_uri=row["image_uri"],
            artist=row["artist"], layout=row["layout"], border_color=row["border_color"],
            full_art=row["full_art"], promo=row["promo"],
            frame_effects=json.loads(row["frame_effects"] or "[]"),
            finishes=json.loads(row["finishes"])))

    holders: dict[tuple[str, str], int] = {}

    def holder(kind: str, name: str) -> int:
        if (kind, name) not in holders:
            if kind == "deck":
                holders[kind, name] = decks.add(
                    Deck(id=None, name=name, state_id=STATE_NAME_TO_ID["constructed"]))
            elif kind == "cube":
                holders[kind, name] = cubes.add({"name": name})
            else:
                holders[kind, name] = binders.add({"name": name})
        return holders[kind, name]

    # The mockup draws some printings twice: a second row is a second purchase's copies.
    orders = OrderRepository(conn)
    seen: set[tuple] = set()
    total = 0.0
    count = 0
    for row in json.loads(ROWS.read_text()):
        printing(row)
        for source, key in (("tcgplayer", "tcg_price"), ("cardkingdom", "ck_price")):
            if row[key] is not None:
                price(row["set_code"], row["collector_number"], source, row["finish"], float(row[key]))
        total += row["qty"] * float(row["tcg_price"] or 0)
        same = (row["printing_id"], row["finish"], row["condition"])
        order_id = orders.add(Order(id=None, order_number=f"S-{count}", seller_name="Sample Seller")) if same in seen else None
        seen.add(same)
        for kind, name, held in row["places"]:
            ids = [copies.add(CollectionEntry(
                id=None, printing_id=row["printing_id"], finish=row["finish"],
                condition=row["condition"], order_id=order_id)) for _ in range(held)]
            count += held
            if kind == "deck":
                decks.add_cards(holder(kind, name), ids)
            elif kind == "cube":
                cubes.hold_copies(holder(kind, name), ids)
            elif kind == "binder":
                binders.add_cards(holder(kind, name), ids)

    # The rest of the collection: one copy worth what the total still lacks, the others unpriced.
    for number, held in (("1", 1), ("2", CARDS - count - 1)):
        row = {"oracle_id": "shots-collection", "name": "Zz Sample Card", "type_line": "Artifact",
               "mana_cost": None, "cmc": 0, "set_code": "zzs", "set_name": "Sample Set",
               "collector_number": number, "rarity": "common", "printing_id": f"shots-zz-{number}",
               "image_uri": None, "artist": None, "layout": "normal", "border_color": "black",
               "full_art": False, "promo": False, "frame_effects": None, "finishes": '["nonfoil"]'}
        printing(row)
        for _ in range(held):
            copies.add(CollectionEntry(id=None, printing_id=row["printing_id"], finish="nonfoil"))
    price("zzs", "1", "tcgplayer", "nonfoil", round(VALUE - total, 2))
