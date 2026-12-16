"""The capture database for the deck builder's paths: the sample its mockup shows.

`testenv shots` judges `/deck-builder` (starting a deck) and `/deck-builder/1` (planning
one) against images of issue #846's mockup.  The rows written here come from
tests/fixtures/shots-builder.json and reproduce the mockup's own choices of which card is
planned, free, in another deck or to buy.  Every figure on the page is still computed by
the page's own reads.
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
)
from mtg_collector.services.deck_builder import DeckTemplate

DATA = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-builder.json"
ROLES = dict(zip(("lands", "ramp", "draw", "removal", "mass", "plan"), DeckTemplate.ORDER))
PATHS = ("/deck-builder", "/deck-builder/1")
PRICES = (("tcg", "tcgplayer", "normal"), ("ck", "cardkingdom", "buylist_normal"))


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture, which holds no copies and no decks."""
    data = json.loads(DATA.read_text())
    sample = data["deck"]
    cards = CardRepository(conn)
    printings = PrintingRepository(conn)
    copies = CollectionRepository(conn)
    decks = DeckRepository(conn)

    def card(row: dict) -> str:
        """The card and its Innistrad printing; returns the printing's id."""
        oracle = f"shots-{row['pid']}"
        cards.upsert(Card(oracle_id=oracle, name=row["name"], type_line=row["type_line"],
                          mana_cost=row.get("mana_cost"), cmc=row.get("cmc", 0),
                          colors=row.get("ci", []), color_identity=row.get("ci", [])))
        pid = row["pid"]
        printings.upsert(Printing(
            printing_id=pid, oracle_id=oracle, set_code="isd", collector_number=row["cn"],
            rarity=row.get("rarity", "common"), finishes=["nonfoil"],
            image_uri=f"https://cards.scryfall.io/normal/front/{pid[0]}/{pid[1]}/{pid}.jpg"))
        for key, source, price_type in PRICES:
            if row.get(key) is not None:
                for table in ("prices", "latest_prices"):
                    conn.execute(
                        f"INSERT INTO {table} (set_code, collector_number, source, price_type,"
                        " price, observed_at) VALUES ('isd', ?, ?, ?, ?, '2026-12-15')",
                        (row["cn"], source, price_type, row[key]))
        return pid

    def own(printing_id: str, acquired: str = "2026-10-01T00:00:00Z") -> int:
        return copies.add(CollectionEntry(
            id=None, printing_id=printing_id, finish="nonfoil", acquired_at=acquired))

    missing = {row["pid"] for row in data["missing"]}
    spells = [c for c in data["cards"] if c["pid"] != data["commander"] and c["pid"] not in missing]
    by_cat = {cat: [c for c in spells if c["cat"] == cat] for cat in ROLES}
    # Five removal and two card-advantage spells stay out, so the gaps have something to offer.
    out = {c["pid"] for c in by_cat["removal"][12:] + by_cat["draw"][5:]}
    plan = ([c for c in spells if c["cat"] != "plan" and c["pid"] not in out]
            + by_cat["plan"][:30])
    planned = {c["pid"] for c in plan}

    deck_id = decks.add(Deck(id=None, name=sample["name"], format="commander",
                             state_id=STATE_NAME_TO_ID[sample["state"]]))
    other_id = decks.add(Deck(id=None, name=sample["other_deck"],
                              state_id=STATE_NAME_TO_ID["constructed"]))

    # The commanders, the newest acquired first in the grid.
    for i, row in enumerate(data["commanders"]):
        pid = card({**row, "cmc": 4, "rarity": "mythic"} if i else
                   next(c for c in data["cards"] if c["pid"] == row["pid"]))
        copy = own(pid, f"2026-12-{14 - i:02d}T00:00:00Z")
        if not i:
            decks.add_cards(deck_id, [copy], zone="commander")
            decks.update(deck_id, {"commander_oracle_id": f"shots-{pid}",
                                   "commander_printing_id": pid})

    lines, held, away = [], [], []
    for j, row in enumerate(plan):
        pid = card(row)
        copy = own(pid)
        if j == 20:
            away.append(copy)
        elif j % 11 != 4:  # every eleventh line's copy is left free
            held.append(copy)
        lines.append({"printing_id": pid, "quantity": 1, "finish": "nonfoil"})
    lines += [{"printing_id": card(row), "quantity": 1, "finish": "nonfoil"}
              for row in data["missing"]]
    for number, (name, count) in enumerate(sample["basics"].items(), start=900):
        pid = card({"name": name, "pid": f"ba51c000-{number}", "cn": str(number),
                    "type_line": f"Basic Land — {name}", "cmc": 0})
        held += [own(pid) for _ in range(count)]
        lines.append({"printing_id": pid, "quantity": count, "finish": "nonfoil"})
    for row in spells:
        if row["pid"] not in planned and row["qty"]:
            own(card(row))
    decks.add_cards(deck_id, held)
    decks.add_cards(other_id, away)
    decks.set_expected_cards(deck_id, lines)

    # Each card is filed where the mockup counts it.
    filed = {role: [] for role in DeckTemplate.ORDER}
    for row in spells + data["missing"]:
        filed[ROLES[row["cat"]]].append(f"shots-{row['pid']}")
    decks.update(deck_id, {"sub_plans": json.dumps(
        [{"name": role, "target": DeckTemplate.TARGETS[role], "cards": [], "oracle_ids": ids}
         for role, ids in filed.items()])})
