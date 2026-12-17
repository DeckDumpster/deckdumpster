"""The capture database for the deck group page: a group of eight Jumpstart decks.

The shared seed holds no deck group, so `/deck-groups/1` would capture "Deck group not found".
The mockup (lists.html?k=group) draws a gauntlet of beginner decks; these are built from the
fixture's Foundations printings, and every figure on the page is computed by the page's own reads.
"""

from __future__ import annotations

import sqlite3

from mtg_collector.db.models import (
    STATE_NAME_TO_ID,
    CollectionEntry,
    CollectionRepository,
    Deck,
    DeckGroupRepository,
    DeckRepository,
)

PATHS = ("/deck-groups/1",)
NAME = "Jumpstart gauntlet"
DECKS = (("Angels", "W"), ("Pirates", "U"), ("Vampires", "B"), ("Goblins", "R"),
         ("Elves", "G"), ("Cats", "W"), ("Wizards", "U"), ("Dinosaurs", "G"))
CARDS = 20


def fill(conn: sqlite3.Connection) -> None:
    """Fill a copy of the test fixture, which holds no copies, with the mockup's group."""
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('price_sources', 'tcg,ck')")
    group = DeckGroupRepository(conn).add({
        "name": NAME, "format": "Jumpstart",
        "description": "Eight 20-card beginner decks to deal out two at a time."})
    assert PATHS == (f"/deck-groups/{group}",)
    copies, decks = CollectionRepository(conn), DeckRepository(conn)
    taken = dict.fromkeys("WUBRG", 0)
    for name, colour in DECKS:
        printings = [r[0] for r in conn.execute(
            "SELECT p.printing_id FROM printings p JOIN cards c ON c.oracle_id = p.oracle_id"
            " WHERE p.set_code = 'fdn' AND c.colors = ? ORDER BY p.number_sortable, p.printing_id"
            " LIMIT ? OFFSET ?", (f'["{colour}"]', CARDS, taken[colour]))]
        assert len(printings) == CARDS, (name, len(printings))
        taken[colour] += CARDS
        deck = decks.add(Deck(id=None, name=f"Beginner Box - {name}", format="jumpstart",
                              deck_group=NAME, state_id=STATE_NAME_TO_ID["constructed"]))
        decks.add_cards(deck, [copies.add(CollectionEntry(id=None, printing_id=p, finish="nonfoil"))
                               for p in printings])
