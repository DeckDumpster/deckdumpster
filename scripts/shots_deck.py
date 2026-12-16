"""The capture database for `/decks/1`: the deck issue #845's mockup shows.

`testenv shots` judges the deck page against the mockup's images.  The rows written
here are the mockup's own deck (docs/design/system/data/deck-32.json on branch
design/system, kept as tests/fixtures/shots-deck.json); every figure on the page is
still computed by the page's own reads.  `?tab=stats` opens the Stats tab.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mtg_collector.db.models import (
    STATE_NAME_TO_ID,
    Card,
    CardRepository,
    CollectionEntry,
    CollectionRepository,
    Deck,
    DeckRepository,
    Printing,
    PrintingRepository,
    Set,
    SetRepository,
)

PATHS = ("/decks/1",)
DATA = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-deck.json"
PRICES = (("tcg_price", "tcgplayer", "normal"), ("ck_price", "cardkingdom", "normal"))


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture, which holds no copies and no decks."""
    data = json.loads(DATA.read_text())
    cards = CardRepository(conn)
    printings = PrintingRepository(conn)
    copies = CollectionRepository(conn)
    decks = DeckRepository(conn)
    deck = data["deck"]
    deck_id = decks.add(Deck(id=None, name=deck["name"], format=deck["format"],
                             is_precon=bool(deck["is_precon"]),
                             state_id=STATE_NAME_TO_ID[deck["state"]]))
    for line in data["lines"]:
        code, number = line["set_code"], line["collector_number"]
        if not conn.execute("SELECT 1 FROM sets WHERE set_code = ?", (code,)).fetchone():
            SetRepository(conn).upsert(Set(set_code=code, set_name=line["set_name"]))
        known = conn.execute("SELECT oracle_id FROM printings WHERE printing_id = ?",
                             (line["printing_id"],)).fetchone()
        oracle = known[0] if known else f"shots-{line['name']}"
        cards.upsert(Card(
            oracle_id=oracle, name=line["name"], type_line=line["type_line"],
            mana_cost=line["mana_cost"], cmc=line["cmc"], oracle_text=line["oracle_text"],
            colors=json.loads(line["colors"] or "[]"),
            color_identity=json.loads(line["color_identity"] or "[]"),
            keywords=line["keywords"] or [], legalities={"commander": "legal"}))
        printings.upsert(Printing(
            printing_id=line["printing_id"], oracle_id=oracle, set_code=code,
            collector_number=number, rarity=line["rarity"], border_color=line["border_color"],
            frame_effects=json.loads(line["frame_effects"] or "[]"),
            full_art=bool(line["full_art"]), promo=bool(line["promo"]),
            finishes=json.loads(line["finishes"]), layout=line["layout"],
            image_uri=line["image_uri"], artist=line["artist"],
            power=line["power"], toughness=line["toughness"]))
        for key, source, price_type in PRICES:
            for table in ("prices", "latest_prices"):
                conn.execute(f"DELETE FROM {table} WHERE set_code = ? AND collector_number = ?"
                             " AND source = ? AND price_type = ?",
                             (code, number, source, price_type))
                if line[key] is not None:
                    conn.execute(
                        f"INSERT INTO {table} (set_code, collector_number, source, price_type,"
                        " price, observed_at) VALUES (?, ?, ?, ?, ?, '2026-12-14')",
                        (code, number, source, price_type, float(line[key])))
        held = [copies.add(CollectionEntry(id=None, printing_id=line["printing_id"],
                                           finish=line["finish"]))
                for _ in range(line["qty"])]
        decks.add_cards(deck_id, held, zone=line["zone"])
