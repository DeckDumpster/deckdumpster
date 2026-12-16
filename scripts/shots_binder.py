"""The capture database for the binder page: the binder its mockup and issue images show.

`testenv shots` judges `/binders/2` against images of issue #852's `container.html`, which draw a
side-loading binder of the 67 Innistrad rares and mythics owned, filed by collector number nine to
a page with the last four in no pocket. tests/fixtures/shots-binder.json holds those cards. Every
figure on the page is still computed by the page's own reads from the rows written here.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mtg_collector.db.models import (
    Binder,
    BinderRepository,
    Box,
    BoxRepository,
    Card,
    CardRepository,
    CollectionEntry,
    CollectionRepository,
    Printing,
    PrintingRepository,
)

PATH = "/binders/2"
CARDS = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-binder.json"
LOOSE = 4
OBSERVED = "2026-12-15"


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture, which holds no copies, with the mockup's binder."""
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('price_sources', 'tcg,ck')")
    cards = json.loads(CARDS.read_text())["cards"]
    copies = []
    for c in cards:
        cn = c["collector_number"]
        CardRepository(conn).upsert(Card(
            oracle_id=f"shots-{cn}", name=c["name"], type_line=c["type_line"],
            mana_cost=c["mana_cost"], cmc=c["cmc"],
            colors=[x for x in "WUBRG" if x in (c["mana_cost"] or "")]))
        PrintingRepository(conn).upsert(Printing(
            printing_id=c["printing_id"], oracle_id=f"shots-{cn}", set_code="isd",
            collector_number=cn, rarity=c["rarity"], layout=c["layout"],
            finishes=c["finishes"], image_uri=c["image_uri"], border_color="black"))
        copies.append(CollectionRepository(conn).add(CollectionEntry(
            id=None, printing_id=c["printing_id"], finish=c["finish"])))
        price_type = "normal" if c["finish"] == "nonfoil" else "foil"
        for source, price in (("tcgplayer", c["tcg_price"]), ("cardkingdom", c["ck_price"])):
            if price is not None:
                conn.execute(
                    "INSERT INTO latest_prices (set_code, collector_number, source, price_type,"
                    " price, observed_at) VALUES ('isd', ?, ?, ?, ?, ?)",
                    (cn, source, price_type, float(price), OBSERVED))

    binders = BinderRepository(conn)
    binders.add(Binder(id=None, name="Trade binder"))
    rares = binders.add(Binder(
        id=None, name="Innistrad rares", binder_type="side-loading", slots_per_page=9,
        color="darkslategray", storage_location="Shelf, top",
        description="One of each rare and mythic, by number."))
    binders.add(Binder(id=None, name="Commander staples"))
    assert PATH == f"/binders/{rares}"
    for name in ("Bulk commons", "Jumpstart overflow", "Tokens and emblems"):
        BoxRepository(conn).add(Box(id=None, name=name))
    binders.add_cards(rares, copies)
    for i, copy_id in enumerate(copies[:-LOOSE]):
        binders.set_position(rares, copy_id, i // 9 + 1, i % 9 + 1)
