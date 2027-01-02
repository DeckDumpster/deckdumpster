"""A deck as the usual text list and as CSV, and the link that opens it at the virtual table.

The deck page (Play this deck, Copy list, Download CSV) and the `play_deck` tool
both call `play_deck`; the table's own page reads `play_decks` and `play_deck`
(`/api/play/decks`).
"""

from __future__ import annotations

import csv
import io
import os
from collections import Counter
from urllib.parse import quote

from mtg_collector.db.models import (
    DECK_STATE_CONSTRUCTED,
    CardRepository,
    DeckRepository,
    PrintingRepository,
)
from mtg_collector.importers.decklist import DECK_CSV_HEADERS, ZONE_HEADINGS

#: The virtual table's address, one for the whole site. Unset: there is no link.
ENV_TABLE_URL = "MTGC_TABLE_URL"


def _zones(repo: DeckRepository, deck: dict) -> dict[str, Counter]:
    """{zone: {(name, set code, number, printing id, oracle id, finish): quantity}}.

    A constructed deck's cards are its assigned copies, any other deck's its
    planned cards. A commander, in the commander zone or only recorded on the
    deck, is one card there and none in the mainboard.
    """
    cards = repo.get_cards_for_state(deck["id"])
    if deck["state_id"] == DECK_STATE_CONSTRUCTED:
        cards = [c for c in cards if c["id"] is not None]  # the copy was deleted
    zones = {zone: Counter() for zone, _ in ZONE_HEADINGS}
    for c in cards:
        key = (c["name"], c["set_code"].upper(), c["collector_number"],
               c["printing_id"], c["oracle_id"],
               c["finish"] or repo._resolve_finish(c["printing_id"], None))
        zones[c["deck_zone"]][key] += c["quantity"]

    recorded = repo._commander(deck["id"])
    commanders = {key[4] for key in zones["commander"]}
    if recorded:
        commanders.add(recorded["commander_oracle_id"])
    chosen = recorded["commander_printing_id"] if recorded else None
    for oracle_id in commanders:
        # Its own line: the commander zone's first, and the recorded printing's first.
        own = min(((at, key[3] != chosen, key, zone)
                   for at, (zone, _) in enumerate(ZONE_HEADINGS)
                   for key in zones[zone] if key[4] == oracle_id), default=None)
        if own is None:
            printing = PrintingRepository(repo.conn).get(
                repo.commander_printing(oracle_id, chosen))
            key = (CardRepository(repo.conn).get(oracle_id).name, printing.set_code.upper(),
                   printing.collector_number, printing.printing_id, oracle_id,
                   repo._resolve_finish(printing.printing_id, None))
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
    for zone, heading in ZONE_HEADINGS:
        printings = Counter()
        for key, n in zones[zone].items():
            printings[key[:5]] += n  # a printing is one line, whatever its finishes
        held = sorted((key, n) for key, n in printings.items() if n)
        if held:
            lines.append(heading)
            lines += [f"{n} {name} ({code}) {number}" for (name, code, number, *_), n in held]
    return "\n".join(lines)


def _csv(zones: dict[str, Counter]) -> str:
    """One row a printing, finish and zone; "" for a deck with no card."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(DECK_CSV_HEADERS)
    rows = [(n, name, code, number, "" if finish == "nonfoil" else finish, zone)
            for zone, _ in ZONE_HEADINGS
            for (name, code, number, _, _, finish), n in sorted(zones[zone].items()) if n]
    writer.writerows(rows)
    return out.getvalue() if rows else ""


def table_url() -> str:
    """The virtual table's address without a trailing slash; "" when there is none."""
    return os.environ.get(ENV_TABLE_URL, "").strip().rstrip("/")


def is_half(deck: dict) -> bool:
    """Whether the deck is a half: shuffled together with another before it is played.

    A jumpstart deck, or a Beginner Box precon, which MTGJSON types "Box Set"
    and so has no format. The number of cards does not count.
    """
    return deck["format"] == "jumpstart" or bool(
        deck["is_precon"] and (deck["origin_theme"] or "").startswith("Beginner Box"))


def table_facts(deck: dict) -> dict:
    """What the table is told about a deck beside its cards: {"format", "half"}.

    ``format`` is as stored, None when the deck has none.
    """
    return {"format": deck["format"] or None, "half": is_half(deck)}


def play_decks(conn) -> list[dict]:
    """[{"id", "name", "commander", "cards", "format", "half"}] of the decks whose list has a card, by name.
    A draft's decks are left out: the table has its own way to its drafts.

    ``commander`` is the first name under Commander, or None; ``cards`` counts
    the whole list.
    """
    repo = DeckRepository(conn)
    decks = []
    for deck in repo.list_all():
        if deck["draft_id"] is not None:
            continue
        zones = _zones(repo, deck)
        cards = sum(sum(held.values()) for held in zones.values())
        if cards:
            commander = min((key for key, n in zones["commander"].items() if n), default=None)
            decks.append({"id": deck["id"], "name": deck["name"],
                          "commander": commander[0] if commander else None, "cards": cards,
                          **table_facts(deck)})
    return decks


def play_deck(conn, deck_id: int) -> dict | None:
    """{"list", "csv", "link"} of a deck, or None when there is no such deck.

    ``link`` is None when the site names no table or the list is empty. Both
    values ride after the "#", so a browser sends neither to any server. Then
    come ``&format=`` for a deck with a format and ``&half=1`` for a half.
    """
    repo = DeckRepository(conn)
    deck = repo.get(deck_id)
    if deck is None:
        return None
    zones = _zones(repo, deck)
    text = _text(zones)
    table = table_url()
    link = None
    if table and text:
        link = f"{table}/deck#name={quote(deck['name'], safe='')}&list={quote(text, safe='')}"
        facts = table_facts(deck)
        if facts["format"]:
            link += f"&format={quote(facts['format'], safe='')}"
        if facts["half"]:
            link += "&half=1"
    return {"list": text, "csv": _csv(zones), "link": link}
