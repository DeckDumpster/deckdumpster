"""The capture database for `/`: the figures the home page's mockup shows.

`testenv shots` judges `/` against images of issue #842's mockup, which draw a value
line, orders on their way, batches and photos being read. The deck and cube the other
captures use reach none of those states, so a capture of `/` alone is filled from
the figures below instead. Every figure on the page is still computed by
the page's own reads from the rows written here.
"""

from __future__ import annotations

import datetime as dt
import sqlite3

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

PATHS = ("/",)

# The sample figures of issue #842's home.html (design/system, caaceff95), which its images show.
VALUE = 6802.95
LAST_30_DAYS = [
    6410.71, 6410.71, 6421.29, 6431.22, 6428.94, 6400.75, 6407.77, 6415.89,
    6434.5, 6407.15, 6407.15, 6357.94, 6400.38, 6314.24, 6293.83, 6343.6,
    6389.44, 6404.95, 6622.75, 6642.38, 6653.16, 6701.51, 6730.38, 6739.35,
    6722.72, 6735.03, 6754.22, 6760.41, 6767.65, 6767.65,
]
OWNED, IN_DECKS = 10684, 3238
DECKS, CUBES = 89, 2
SETS_CACHED, SETS_BEGUN, SETS_FINISHED = 1036, 145, 2
SEALED_QUANTITY, SEALED_VALUE = 157, 12179.06
ORDERS, AWAITING = 70, (3, 3, 3, 3, 3, 3, 2)  # copies on their way, by order
READING = 2
BATCHES = 138
NEWEST_BATCHES = [
    ("Final Fantasy: Through the Ages binder",
     0, "binder_click", "2026-12-11T16:31:02.013336Z"),
    ("Added: Clerics (2) (Foundations Jumpstart)",
     20, "deck_acquire", "2026-11-29T23:22:19.695969Z"),
    ("Added: Avarice",
     0, "deck_acquire", "2026-11-29T21:35:25.636502Z"),
    ("The Hobbit binder",
     30, "binder_click", "2026-11-28T06:12:04.213315Z"),
    ("The Hobbit binder",
     1, "binder_click", "2026-11-28T06:11:40.216132Z"),
]


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture, which holds no copies, with the mockup's figures."""
    today = dt.datetime.now(dt.timezone.utc).date()
    now = f"{today}T00:00:00Z"
    conn.executemany("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                     [("price_sources", "tcg"), ("image_display", "crop")])

    # Sets: the fixture's cached ones hold no copies; synthetic ones make up the count.
    cached = conn.execute("SELECT COUNT(*) FROM sets WHERE cards_fetched_at IS NOT NULL").fetchone()[0]
    codes = [f"q{i:04d}" for i in range(SETS_CACHED - cached)]
    conn.executemany(
        "INSERT INTO sets (set_code, set_name, cards_fetched_at) VALUES (?, ?, ?)",
        [(code, f"Sample Set {code}", now) for code in codes])
    CardRepository(conn).upsert(Card(oracle_id="shots-home", name="Sample Card"))
    printings = PrintingRepository(conn)
    held = []  # one owned printing for each set begun
    for i, code in enumerate(codes[: SETS_BEGUN]):
        # A finished set has one printing, owned; a begun one a second that is not.
        for number in range(1, 2 if i < SETS_FINISHED else 3):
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
    others = [add(held[1 + i % (len(held) - 1)]) for i in range(OWNED - 1)]
    days = [today - dt.timedelta(days=len(LAST_30_DAYS) - i) for i in range(len(LAST_30_DAYS))]
    conn.executemany(
        "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at)"
        " VALUES (?, '1', 'tcgplayer', 'normal', ?, ?)",
        [(codes[0], price, str(day)) for day, price in zip([*days, today], [*LAST_30_DAYS, VALUE])])

    conn.execute(
        "INSERT INTO latest_prices (set_code, collector_number, source, price_type, price, observed_at)"
        " VALUES (?, '1', 'tcgplayer', 'normal', ?, ?)", (codes[0], VALUE, str(today)))

    decks = DeckRepository(conn)
    in_decks, count = others[:IN_DECKS], DECKS
    for i in range(count):
        deck_id = decks.add(Deck(id=None, name=f"Sample Deck {i + 1}",
                                 state_id=STATE_NAME_TO_ID["constructed"]))
        decks.add_cards(deck_id, in_decks[i::count])
    cubes = CubeRepository(conn)
    for i in range(CUBES):
        cubes.add({"name": f"Sample Cube {i + 1}"})

    orders = OrderRepository(conn)
    for i in range(ORDERS):
        order_id = orders.add(Order(id=None, order_number=f"S-{i + 1}", seller_name="Sample Seller"))
        for _ in range(AWAITING[i] if i < len(AWAITING) else 0):
            add(held[1], status="ordered", order_id=order_id)

    # Sealed: all but one of the products at one price, the last making up the total.
    each = round(SEALED_VALUE / SEALED_QUANTITY, 2)
    for i, (held_count, price) in enumerate(
            [(SEALED_QUANTITY - 1, each),
             (1, round(SEALED_VALUE - each * (SEALED_QUANTITY - 1), 2))]):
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

    older = [("Sample Batch", 1, "manual_id", "2025-01-01T00:00:00Z")] * (BATCHES - len(NEWEST_BATCHES))
    conn.executemany(
        "INSERT INTO batches (batch_uuid, name, card_count, batch_type, created_at) VALUES (?, ?, ?, ?, ?)",
        [(f"shots-{i}", *batch) for i, batch in enumerate([*NEWEST_BATCHES, *older])])

    conn.executemany(
        "INSERT INTO ingest_images (filename, stored_name, md5, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'PROCESSING', ?, ?)",
        [(f"card{i}.jpg", f"card{i}.jpg", f"shots-{i}", now, now) for i in range(READING)])
