"""Saving a finished draft as decks (`/draft`, `/api/drafts`).

The draft is the link's JSON, "The draft, to deckdumpster" in DeckDumpster/remote-magic
`docs/drafting.md`. Each player's deck is an ordinary `ready` deck of planned cards, so
saving assigns, moves and releases no copy. `preview_draft` says what `save_draft` would
do and writes nothing; both check the whole draft first and refuse all of it.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date

from mtg_collector.db.card_entry import owned_copies, shown_printing
from mtg_collector.db.models import (
    DECK_STATE_READY,
    CubeRepository,
    Deck,
    DeckGroupRepository,
    DeckRepository,
    DraftRepository,
    PrintingRepository,
)
from mtg_collector.services.deck_builder import BASIC_BY_COLOR

#: The link's JSON is never longer than this (four card drafts are about 12 KB).
MAX_BYTES = 100_000



def _kind_name(kind: str) -> str:
    """A kind as it is said: its own word, "pick2" as "pick-2"."""
    return f"{re.sub(r'(?<=[a-z])(?=[0-9])', '-', kind)} draft"

class DraftRefused(ValueError):
    """The draft is not saved, and this is why."""


def _damaged(what: str) -> DraftRefused:
    return DraftRefused(f"This link is damaged: {what}.")


def _keys(value, keys: str, what: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise _damaged(f"{what} needs exactly {', '.join(keys.split())}")
    return value


def _whole(value, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise _damaged(f"{what} is not a whole number from {low} to {high}")
    return value


def _text(value, length: int, what: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > length:
        raise _damaged(f"{what} is not a text of 1 to {length} characters")
    return value.strip()


def _list(value, length: int, what: str) -> list:
    if not isinstance(value, list) or len(value) > length:
        raise _damaged(f"{what} is not a list of at most {length}")
    return value


def _card(conn, printing_id: str) -> str | None:
    """The name of the card a printing is of, or None for no such printing."""
    row = conn.execute(
        "SELECT c.name FROM printings p JOIN cards c ON c.oracle_id = p.oracle_id "
        "WHERE p.printing_id = ?", (printing_id,)).fetchone()
    return row and row["name"]


def _drafted_lines(conn, entries, zone: str, what: str) -> list[dict]:
    """The lines of a `main` or `side` list of [printing, finish, count]."""
    decks, lines = DeckRepository(conn), []
    for entry in _list(entries, 500, what):
        if (not isinstance(entry, list) or len(entry) != 3
                or not isinstance(entry[0], str) or not isinstance(entry[1], str)):
            raise _damaged(f"a card of {what} is not [printing, finish, count]")
        printing_id, finish, count = entry
        quantity = _whole(count, 1, 100, f"a count in {what}")
        name = PrintingRepository(conn).get(printing_id) and _card(conn, printing_id)
        if not name:
            raise _damaged(f"{what} has a printing this site does not know")
        try:
            decks._resolve_finish(printing_id, finish)
        except ValueError:
            raise _damaged(f"{name} is not made in the finish {what} names") from None
        lines.append({"printing_id": printing_id, "finish": finish, "zone": zone,
                      "quantity": quantity, "name": name})
    return lines


def _basic_lines(conn, basics) -> list[dict]:
    """The basic lands, each in a printing the caller owns, else the newest."""
    if not isinstance(basics, dict) or set(basics) - set(BASIC_BY_COLOR):
        raise _damaged(f"basics are counts of {', '.join(BASIC_BY_COLOR)}")
    lines = []
    for letter, name in BASIC_BY_COLOR.items():
        quantity = _whole(basics.get(letter, 0), 0, 100, f"the count of {name}")
        if not quantity:
            continue
        row = conn.execute("SELECT oracle_id FROM cards WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise DraftRefused(f"This site has no card named {name}.")
        oracle_id = row["oracle_id"]
        printing_id = shown_printing(
            conn, oracle_id, owned_copies(conn, [oracle_id])[oracle_id])["printing_id"]
        lines.append({"printing_id": printing_id,
                      "finish": DeckRepository(conn)._resolve_finish(printing_id, None),
                      "zone": "mainboard", "quantity": quantity, "name": name})
    return lines


def _merged(lines: list[dict]) -> list[dict]:
    merged: dict[tuple, dict] = {}
    for line in lines:
        key = (line["printing_id"], line["zone"], line["finish"])
        if key in merged:
            merged[key]["quantity"] += line["quantity"]
        else:
            merged[key] = dict(line)
    return list(merged.values())


def _lands(drafted: list[dict]) -> Counter:
    """{name: how many} of the basic lands among the cards drafted into the main deck."""
    lands = Counter()
    for line in drafted:
        if line["zone"] == "mainboard" and line["name"] in BASIC_BY_COLOR.values():
            lands[line["name"]] += line["quantity"]
    return lands


def _read(conn, data) -> dict:
    """The checked draft: its cube, and each player with the lines of their deck."""
    if not isinstance(data, dict):
        raise _damaged("it is not a draft")
    if type(data.get("v")) is not int or data["v"] != 1:
        raise DraftRefused("This link is from another version of the table, "
                           "so it can’t be saved here.")
    _keys(data, "v draft cube kind made players", "the draft")
    table_id = _text(data["draft"], 100, "the draft's id")
    kind = data["kind"]
    # Only "packs" is drafted differently; any other word is a card draft.
    if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9]{0,19}", kind):
        raise _damaged("its kind of draft is not one word")
    made = data["made"]
    try:
        if not isinstance(made, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", made):
            raise ValueError
        date.fromisoformat(made)
    except ValueError:
        raise _damaged("its date is not a date") from None

    cubes = CubeRepository(conn)
    cube_id = _whole(data["cube"], 1, 2**63 - 1, "the cube")
    cube = cubes.get(cube_id)
    if cube is None:
        raise DraftRefused("That cube isn’t one of yours.")

    held = cubes.owned_by_printing(cube_id)
    pack_names = {p["id"]: p["name"] for p in cubes.pack_names(cube_id)}
    players = _list(data["players"], 4, "the players")
    if not players:
        raise _damaged("it has no players")
    seats, taken, out = set(), set(), []
    for player in players:
        _keys(player, "seat name packs main side basics", "a player")
        seat = _whole(player["seat"], 0, 3, "a seat")
        if seat in seats:
            raise _damaged("two players have one seat")
        seats.add(seat)
        name = _text(player["name"], 60, "a player's name")
        packs = _list(player["packs"], 20, "a player's packs")
        for pack in packs:
            if type(pack) is not int or pack not in pack_names:
                raise DraftRefused("A pack in this draft isn’t one of this cube’s.")
            if pack in taken:
                raise _damaged("one pack is in the draft twice")
            taken.add(pack)
        if kind == "packs":
            if not packs or player["main"] != [] or player["side"] != [] or player["basics"] != {}:
                raise _damaged("a packs draft gives each player packs, and no cards")
            lines = [{"printing_id": r["printing_id"], "finish": r["finish"], "zone": "mainboard",
                      "quantity": r["count"], "name": r["name"]}
                     for r in held if r["pack_id"] in packs]
        else:
            if packs or not player["main"]:
                raise _damaged("a card draft gives each player cards, and no packs")
            lines = (_drafted_lines(conn, player["main"], "mainboard", "main")
                     + _drafted_lines(conn, player["side"], "sideboard", "side"))
        drafted = [line for line in lines if kind != "packs"]
        lines = _merged(lines + _basic_lines(conn, player["basics"]))
        out.append({
            "seat": seat, "name": name, "packs": packs,
            "pack_names": [pack_names[p] for p in packs], "lines": lines,
            "drafted": sum(line["quantity"] for line in drafted if line["zone"] == "mainboard"),
            "left_out": sum(line["quantity"] for line in drafted if line["zone"] == "sideboard"),
            "size": sum(line["quantity"] for line in lines if line["zone"] == "mainboard"),
            "cards": drafted,
            "drafted_lands": _lands(drafted),
            "pack_name_of": {p: pack_names[p] for p in packs},
        })

    # A card the cube no longer holds is saved all the same, and said.
    have, wanted, names = Counter(), Counter(), {}
    for row in held:
        have[row["printing_id"], row["finish"]] += row["count"]
    for player in out:
        for line in player["cards"]:
            key = (line["printing_id"], line["finish"])
            wanted[key] += line["quantity"]
            names[key] = line["name"]
    gone = Counter()
    for key, n in wanted.items():
        if n > have[key]:
            gone[names[key]] += n - have[key]

    record = DraftRepository(conn).find(table_id)
    if record and (record["cube_id"], record["kind"]) != (cube_id, kind):
        raise _damaged("it does not match the draft already saved")
    day = date.fromisoformat(made)
    return {"table_id": table_id, "cube_id": cube_id, "kind": kind, "made": made,
            "name": record["name"] if record else
            f"{cube['name']} {_kind_name(kind)}, {day.day} {day:%b %Y}",
            "record": record, "players": out,
            "gone": [{"name": name, "count": n} for name, n in sorted(gone.items())]}


def _shape(lines: list[dict]) -> Counter:
    """What makes two decks the same: basic lands by name, whatever their printing."""
    shape = Counter()
    for line in lines:
        basic = line["zone"] == "mainboard" and line["name"] in BASIC_BY_COLOR.values()
        key = line["name"] if basic else (line["printing_id"], line["finish"], line["zone"])
        shape[key] += line["quantity"]
    return shape


def _status(repo: DeckRepository, record: dict | None, player: dict) -> tuple:
    """(new | same | differs | deleted, the deck saved for the seat)."""
    saved = next((p for p in (record or {}).get("players", ()) if p["seat"] == player["seat"]),
                 None)
    if saved is None:
        return "new", None
    if saved["deck_id"] is None:
        return "deleted", None
    planned = [{**line, "finish": repo._resolve_finish(line["printing_id"], line["finish"])}
               for line in repo.get_expected_cards(saved["deck_id"])]
    return ("same" if _shape(planned) == _shape(player["lines"]) else "differs"), saved["deck_id"]


def preview_draft(conn, data) -> dict:
    """What saving the draft would do. Writes nothing."""
    draft = _read(conn, data)
    repo, record = DeckRepository(conn), draft["record"]
    players = []
    for player in draft["players"]:
        status, deck_id = _status(repo, record, player)
        players.append({"seat": player["seat"], "name": player["name"],
                        "packs": player["pack_names"], "drafted": player["drafted"],
                        "left_out": player["left_out"], "size": player["size"],
                        "status": status, "deck_id": deck_id})
    return {"name": draft["name"], "kind": draft["kind"],
            "group_id": record and record["group_id"], "players": players,
            "gone": draft["gone"]}


def _new_group(conn, name: str) -> dict:
    groups = DeckGroupRepository(conn)
    taken = {g["name"] for g in groups.list_all()}
    free, n = name, 1
    while free in taken:
        n += 1
        free = f"{name} ({n})"
    return groups.get(groups.add({"name": free}))


def save_draft(conn, data, replace=(), restore=()) -> dict:
    """Add the decks not there yet, replace those named in ``replace`` that differ, and
    bring back those named in ``restore`` that were deleted (both by seat).  The caller
    commits; on a refusal (DraftRefused) nothing has been written."""
    for seats in (replace, restore):
        if not isinstance(seats, (list, tuple)) or any(type(s) is not int for s in seats):
            raise DraftRefused("replace and restore are lists of seats.")
    # Takes the write lock: what is read next is what is written over.
    conn.execute("UPDATE decks SET id = id WHERE 0")
    draft = _read(conn, data)
    repo, drafts, record = DeckRepository(conn), DraftRepository(conn), draft["record"]
    plans = []
    for player in draft["players"]:
        status, deck_id = _status(repo, record, player)
        if (status == "new" or status == "deleted" and player["seat"] in restore
                or status == "differs" and player["seat"] in replace):
            plans.append((player, deck_id))
    draft_id = record["id"] if record else drafts.add(
        draft["table_id"], draft["cube_id"], draft["kind"], draft["made"], draft["name"])
    group_id = record and record["group_id"]
    group = None
    for player, deck_id in plans:
        if deck_id is None:
            if group is None:
                group = (DeckGroupRepository(conn).get(group_id) if group_id is not None
                         else _new_group(conn, draft["name"]))
                group_id = group["id"]
                drafts.set_group(draft_id, group_id)
            deck_id = repo.add(Deck(id=None, name=f"{player['name']}'s deck",
                                    state_id=DECK_STATE_READY, deck_group=group["name"]))
        else:
            repo.update(deck_id, {})
        repo.set_expected_cards(deck_id, player["lines"])
        drafts.set_player(draft_id, player["seat"], player["name"], player["packs"], deck_id,
                          player["drafted_lands"], player["pack_name_of"])
    return {"draft_id": draft_id, "group_id": group_id,
            "saved": [player["seat"] for player, _ in plans]}
