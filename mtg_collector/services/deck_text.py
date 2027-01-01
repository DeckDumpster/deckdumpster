"""A deck as the usual text list, and the link that opens it at the virtual table.

The deck page and the `play_deck` tool both call `play_deck`.
"""

from __future__ import annotations

import os
from collections import Counter
from urllib.parse import quote

from mtg_collector.db.models import (
    DECK_STATE_CONSTRUCTED,
    CardRepository,
    DeckRepository,
    PrintingRepository,
)

#: The virtual table's address, one for the whole site. Unset: there is no link.
ENV_TABLE_URL = "MTGC_TABLE_URL"

_HEADINGS = (("commander", "Commander"), ("mainboard", "Deck"), ("sideboard", "Sideboard"))


def _zones(repo: DeckRepository, deck: dict) -> dict[str, Counter]:
    """{zone: {(name, set code, number, printing id, oracle id): quantity}}.

    A constructed deck's cards are its assigned copies, any other deck's its
    planned cards. A commander, in the commander zone or only recorded on the
    deck, is one card there and none in the mainboard.
    """
    cards = repo.get_cards_for_state(deck["id"])
    if deck["state_id"] == DECK_STATE_CONSTRUCTED:
        cards = [c for c in cards if c["id"] is not None]  # the copy was deleted
    zones = {zone: Counter() for zone, _ in _HEADINGS}
    for c in cards:
        key = (c["name"], c["set_code"].upper(), c["collector_number"],
               c["printing_id"], c["oracle_id"])
        zones[c["deck_zone"]][key] += c["quantity"]

    recorded = repo._commander(deck["id"])
    commanders = {key[4] for key in zones["commander"]}
    if recorded:
        commanders.add(recorded["commander_oracle_id"])
    chosen = recorded["commander_printing_id"] if recorded else None
    for oracle_id in commanders:
        # Its own line: the commander zone's first, and the recorded printing's first.
        own = min(((at, key[3] != chosen, key, zone)
                   for at, (zone, _) in enumerate(_HEADINGS)
                   for key in zones[zone] if key[4] == oracle_id), default=None)
        if own is None:
            printing = PrintingRepository(repo.conn).get(
                repo.commander_printing(oracle_id, chosen))
            key = (CardRepository(repo.conn).get(oracle_id).name, printing.set_code.upper(),
                   printing.collector_number, printing.printing_id, oracle_id)
        else:
            key, zone = own[2], own[3]
            if zone == "sideboard":
                zones[zone][key] -= 1
        for zone in ("commander", "mainboard"):
            for other in [k for k in zones[zone] if k[4] == oracle_id]:
                del zones[zone][other]
        zones["commander"][key] = 1
    return zones


def _text(zones: dict[str, Counter]) -> str:
    lines = []
    for zone, heading in _HEADINGS:
        held = sorted((key, n) for key, n in zones[zone].items() if n)
        if held:
            lines.append(heading)
            lines += [f"{n} {name} ({code}) {number}" for (name, code, number, *_), n in held]
    return "\n".join(lines)


def play_deck(conn, deck_id: int) -> dict | None:
    """{"list", "link"} of a deck, or None when there is no such deck.

    ``link`` is None when the site names no table or the list is empty. Both
    values ride after the "#", so a browser sends neither to any server.
    """
    repo = DeckRepository(conn)
    deck = repo.get(deck_id)
    if deck is None:
        return None
    text = _text(_zones(repo, deck))
    table = os.environ.get(ENV_TABLE_URL, "").strip().rstrip("/")
    link = None
    if table and text:
        link = f"{table}/deck#name={quote(deck['name'], safe='')}&list={quote(text, safe='')}"
    return {"list": text, "link": link}
