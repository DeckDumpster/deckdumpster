"""The capture database for `/crack` and `/sheets`: the booster the page's mockup shows.

`testenv shots` judges the page against images of issue #858's mockup, which draw one
Innistrad draft booster and its sheets. The test fixture has no Innistrad, so those
cards, weights, prices and counts are kept in tests/fixtures/shots-boosters.json and
written here as catalogue and collection rows; everything on the page is computed by
the page's own reads. The rows are in the order in which the server's generator draws
the mockup's pack from its seed.
"""

from __future__ import annotations

import datetime as dt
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
    Set,
    SetRepository,
)

PATHS = ("/crack", "/sheets")
DATA = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-boosters.json"


def fill(conn: sqlite3.Connection) -> None:
    """Add the mockup's booster to a copy of the test fixture."""
    data = json.loads(DATA.read_text())
    today = dt.datetime.now(dt.timezone.utc).date()
    now = f"{today}T00:00:00Z"
    code, product = data["set"]["code"], data["product"]
    pack = {(code, c["cn"]): c for c in data["pack"]}

    sets, cards, printings = SetRepository(conn), CardRepository(conn), PrintingRepository(conn)
    for set_code in sorted({p[0] for p in data["printings"]}):
        name = data["set"]["name"] if set_code == code else set_code.upper()
        sets.upsert(Set(set_code=set_code, set_name=name, cards_fetched_at=now))
    ids = {}
    for set_code, cn, name, rarity, pid in data["printings"]:
        drawn = pack.get((set_code, cn), {})
        oracle_id = f"shots-{set_code}-{cn}"
        cards.upsert(Card(oracle_id=oracle_id, name=name, type_line=drawn.get("type_line"),
                          mana_cost=drawn.get("mana_cost"), cmc=drawn.get("cmc")))
        printings.upsert(Printing(
            printing_id=pid, oracle_id=oracle_id, set_code=set_code, collector_number=cn,
            rarity=rarity, finishes=["nonfoil", "foil"],
            image_uri=f"https://cards.scryfall.io/normal/front/{pid[0]}/{pid[1]}/{pid}.jpg"))
        ids[set_code, cn] = pid
        conn.execute(
            "INSERT INTO mtgjson_printings (uuid, printing_id, name, set_code, number, rarity, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"shots-{pid}", pid, name, set_code, cn, rarity, now))

    conn.executemany(
        "INSERT INTO mtgjson_booster_configs"
        " (set_code, product, variant_index, variant_weight, sheet_name, card_count)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [(code, product, i, v["weight"], sheet, count)
         for i, v in enumerate(data["variants"]) for sheet, count in v["contents"].items()])

    prices, owned = {}, {}  # (set, cn, source, price_type) and (set, cn, finish)
    for sheet, body in data["sheets"].items():
        finish, price_type = ("foil", "foil") if body["foil"] else ("nonfoil", "normal")
        for set_code, cn, weight, tcg, held in body["cards"]:
            conn.execute(
                "INSERT INTO mtgjson_booster_sheets (set_code, product, sheet_name, is_foil, uuid, weight)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (code, product, sheet, body["foil"], f"shots-{ids[set_code, cn]}", weight))
            if tcg is not None:
                prices[set_code, cn, "tcgplayer", price_type] = float(tcg)
            owned[set_code, cn, finish] = held
    for (set_code, cn), card in pack.items():
        price_type = "foil" if card["foil"] else "normal"
        for source, key in (("tcgplayer", "tcg"), ("cardkingdom", "ck")):
            if card[key] is not None:
                prices[set_code, cn, source, price_type] = float(card[key])
        for finish, held in card["owned"].items():
            owned[set_code, cn, finish] = held

    for table in ("prices", "latest_prices"):
        conn.executemany(
            f"INSERT INTO {table} (set_code, collector_number, source, price_type, price, observed_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [(*key, price, str(today)) for key, price in prices.items()])
    conn.execute("INSERT INTO price_fetch_log (fetched_at) VALUES (?)", (now,))

    copies = CollectionRepository(conn)
    for (set_code, cn, finish), held in owned.items():
        for _ in range(held):
            copies.add(CollectionEntry(id=None, printing_id=ids[set_code, cn], finish=finish))
