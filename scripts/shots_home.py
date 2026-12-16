"""The capture database for `/`: the figures the home page's mockup shows.

`testenv shots` judges `/` against images of issue #842's mockup, which draw a value
line, orders on their way, batches and photos being read. The deck and cube the other
captures use reach none of those states, so a capture of `/` alone is filled from
tests/fixtures/shots-home.json instead. Every figure on the page is still computed by
the page's own reads from the rows written here.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from mtg_collector.db.models import (
    STATE_NAME_TO_ID,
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

FIGURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-home.json"


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture, which holds no copies, with the mockup's figures."""
    figures = json.loads(FIGURES.read_text())
    today = dt.datetime.now(dt.timezone.utc).date()
    now = f"{today}T00:00:00Z"
    conn.executemany("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                     [("price_sources", "tcg"), ("image_display", "crop")])

    # Sets: the fixture's cached ones hold no copies; synthetic ones make up the count.
    sets = figures["sets"]
    cached = conn.execute("SELECT COUNT(*) FROM sets WHERE cards_fetched_at IS NOT NULL").fetchone()[0]
    codes = [f"q{i:04d}" for i in range(sets["cached"] - cached)]
    conn.executemany(
        "INSERT INTO sets (set_code, set_name, cards_fetched_at) VALUES (?, ?, ?)",
        [(code, f"Sample Set {code}", now) for code in codes])
    CardRepository(conn).upsert(Card(oracle_id="shots-home", name="Sample Card"))
    printings = PrintingRepository(conn)
    held = []  # one owned printing for each set begun
    for i, code in enumerate(codes[: sets["begun"]]):
        # A finished set has one printing, owned; a begun one a second that is not.
        for number in range(1, 2 if i < sets["finished"] else 3):
            printings.upsert(Printing(
                printing_id=f"{code}-{number}", oracle_id="shots-home",
                set_code=code, collector_number=str(number), finishes=["nonfoil"]))
        held.append(f"{code}-1")

    # Copies. Only the first is priced, so the collection's value on a day is its price.
    copies = CollectionRepository(conn)
    acquired = f"{today - dt.timedelta(days=60)}T00:00:00Z"

    def add(printing_id: str, **kwargs) -> int:
        return copies.add(CollectionEntry(
            id=None, printing_id=printing_id, finish="nonfoil", acquired_at=acquired, **kwargs))

    add(held[0])
    others = [add(held[1 + i % (len(held) - 1)]) for i in range(figures["cards"]["owned"] - 1)]
    history = figures["last_30_days"]
    days = [today - dt.timedelta(days=len(history) - i) for i in range(len(history))]
    conn.executemany(
        "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at)"
        " VALUES (?, '1', 'tcgplayer', 'normal', ?, ?)",
        [(codes[0], price, str(day)) for day, price in zip([*days, today], [*history, figures["value"]])])

    conn.execute(
        "INSERT INTO latest_prices (set_code, collector_number, source, price_type, price, observed_at)"
        " VALUES (?, '1', 'tcgplayer', 'normal', ?, ?)", (codes[0], figures["value"], str(today)))

    decks = DeckRepository(conn)
    in_decks, count = others[: figures["cards"]["in_decks"]], figures["decks"]
    for i in range(count):
        deck_id = decks.add(Deck(id=None, name=f"Sample Deck {i + 1}",
                                 state_id=STATE_NAME_TO_ID["constructed"]))
        decks.add_cards(deck_id, in_decks[i::count])
    cubes = CubeRepository(conn)
    for i in range(figures["cubes"]):
        cubes.add({"name": f"Sample Cube {i + 1}"})

    orders = OrderRepository(conn)
    awaiting = figures["orders"]["awaiting"]
    for i in range(figures["orders"]["total"]):
        order_id = orders.add(Order(id=None, order_number=f"S-{i + 1}", seller_name="Sample Seller"))
        for _ in range(awaiting[i] if i < len(awaiting) else 0):
            add(held[1], status="ordered", order_id=order_id)

    # Sealed: all but one of the products at one price, the last making up the total.
    quantity, value = figures["sealed"]["quantity"], figures["sealed"]["market_value"]
    each = round(value / quantity, 2)
    for i, (held_count, price) in enumerate(
            [(quantity - 1, each), (1, round(value - each * (quantity - 1), 2))]):
        conn.execute(
            "INSERT INTO sealed_products (uuid, name, set_code, category, tcgplayer_product_id, imported_at)"
            " VALUES (?, 'Sample Box', ?, 'booster_box', ?, ?)",
            (f"shots-{i}", codes[0], f"shots-{i}", now))
        conn.execute(
            "INSERT INTO sealed_collection (sealed_product_uuid, quantity, added_at) VALUES (?, ?, ?)",
            (f"shots-{i}", held_count, now))
        conn.execute(
            "INSERT INTO sealed_prices (tcgplayer_product_id, market_price, observed_at) VALUES (?, ?, ?)",
            (f"shots-{i}", price, str(today)))

    newest = figures["batches"]["newest"]
    older = [{"name": "Sample Batch", "card_count": 1, "batch_type": "manual_id",
              "created_at": "2025-01-01T00:00:00Z"}] * (figures["batches"]["total"] - len(newest))
    conn.executemany(
        "INSERT INTO batches (batch_uuid, name, card_count, batch_type, created_at) VALUES (?, ?, ?, ?, ?)",
        [(f"shots-{i}", b["name"], b["card_count"], b["batch_type"], b["created_at"])
         for i, b in enumerate([*newest, *older])])

    conn.executemany(
        "INSERT INTO ingest_images (filename, stored_name, md5, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'PROCESSING', ?, ?)",
        [(f"card{i}.jpg", f"card{i}.jpg", f"shots-{i}", now, now) for i in range(figures["reading"])])
