"""Saving a finished draft as decks (`/draft`, `/api/drafts`).

The draft is the link's JSON, "The draft, to deckdumpster" in DeckDumpster/remote-magic
`docs/drafting.md`. Each player's deck is an ordinary `ready` deck of planned cards, so
saving assigns, moves and releases no copy. `preview_draft` says what `save_draft` would
do and writes nothing; both check the whole draft first and refuse all of it.
"""

from __future__ import annotations

import json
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
from mtg_collector.services.table_cubes import deals_of
from mtg_collector.utils import now_iso

#: The link's JSON is never longer than this (four card drafts are about 12 KB).
MAX_BYTES = 100_000
#: PUT /api/play/drafts/{id} JSON body limit (a 16-seat 3-round draft is ~70 KB).
MAX_TABLE_DRAFT_BYTES = 262_144

DRAFT_STATES = ("under_way", "over", "abandoned")
PACK_STATES = ("sealed", "drafted", "unused")



def _kind_name(kind: str) -> str:
    """A kind as it is said: its own word, "pick2" as "pick-2"."""
    return f"{re.sub(r'(?<=[a-z])(?=[0-9])', '-', kind)} draft"

class DraftRefused(ValueError):
    """The draft is not saved, and this is why."""


class DraftNotFound(DraftRefused):
    """The cube the draft names does not belong to this account."""


class DraftConflict(DraftRefused):
    """The update disagrees with the draft already kept."""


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
    if saved is None or (saved["deck_id"] is None and record.get("group_id") is None):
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


# ===== Drafts sent by the virtual table (PUT /api/play/drafts/{table_id}) =====

def _tkeys(value, keys: str, msg: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise DraftRefused(msg)
    return value


def _twhole(value, low: int, high: int, msg: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise DraftRefused(msg)
    return value


def _ttext(value, length: int, msg: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > length:
        raise DraftRefused(msg)
    return value.strip()


def parse_table_draft(table_id: str, data) -> dict:
    """Validate the pure structure of a PUT /api/play/drafts/{table_id} body.

    Never echoes card names, printing ids or secrets in any refusal.
    """
    tid = _ttext(table_id, 100, "draft id is invalid")
    if "/" in tid:
        raise DraftRefused("draft id is invalid")
    if not isinstance(data, dict):
        raise DraftRefused("invalid draft payload")
    if type(data.get("v")) is not int or data["v"] != 1:
        raise DraftRefused("unsupported draft version")
    _tkeys(data, "v rev owner cube kind made state players packs half_decks",
           "draft payload keys do not match")

    rev = _twhole(data["rev"], 1, 2**63 - 1, "rev must be a positive whole number")
    owner = _ttext(data["owner"], 200, "owner must be a non-empty string")
    cube_id = _twhole(data["cube"], 1, 2**63 - 1, "cube must be a positive whole number")
    kind = data["kind"]
    if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9]{0,19}", kind):
        raise DraftRefused("kind must be one lowercase word")
    made = data["made"]
    try:
        if not isinstance(made, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", made):
            raise ValueError
        date.fromisoformat(made)
    except ValueError:
        raise DraftRefused("made must be a YYYY-MM-DD date") from None
    state = data["state"]
    if state not in DRAFT_STATES:
        raise DraftRefused("state must be under_way, over, or abandoned")

    raw_players = data["players"]
    if not isinstance(raw_players, list) or not 1 <= len(raw_players) <= 16:
        raise DraftRefused("players must be a list of 1 to 16 players")
    seats, players = set(), []
    for p in raw_players:
        _tkeys(p, "seat name bot", "player keys do not match")
        seat = _twhole(p["seat"], 0, 15, "player seat must be a whole number from 0 to 15")
        if seat in seats:
            raise DraftRefused("duplicate player seat")
        seats.add(seat)
        name = _ttext(p["name"], 60, "player name must be 1 to 60 characters")
        if type(p["bot"]) is not bool:
            raise DraftRefused("player bot must be a boolean")
        players.append({"seat": seat, "name": name, "bot": p["bot"]})

    raw_packs = data["packs"]
    raw_half_decks = data["half_decks"]
    if not isinstance(raw_packs, list) or len(raw_packs) > 100:
        raise DraftRefused("packs must be a list of at most 100 packs")
    if not isinstance(raw_half_decks, list) or len(raw_half_decks) > 100:
        raise DraftRefused("half_decks must be a list of at most 100 half-decks")

    allowed_pack_states = {
        "under_way": ("sealed", "unused"),
        "over": ("drafted", "unused"),
        "abandoned": ("unused",),
    }[state]

    packs, half_decks = [], []
    if kind == "packs":
        if raw_packs:
            raise DraftRefused("a pack draft has no packs")
        if not raw_half_decks:
            raise DraftRefused("half_decks must be a list of 1 to 100 half-decks")
        seen_decks = set()
        for hd in raw_half_decks:
            _tkeys(hd, "deck_id taken_by", "half_deck keys do not match")
            deck_id = _twhole(hd["deck_id"], 1, 2**63 - 1,
                              "half_deck deck_id must be a positive whole number")
            if deck_id in seen_decks:
                raise DraftRefused("duplicate half_deck")
            seen_decks.add(deck_id)
            taken_by = hd["taken_by"]
            if taken_by is not None and (type(taken_by) is not int or taken_by not in seats):
                raise DraftRefused("half_deck taken_by must be null or a player seat")
            half_decks.append({"deck_id": deck_id, "taken_by": taken_by})
    else:
        if raw_half_decks:
            raise DraftRefused("only a pack draft has half_decks")
        if state == "under_way" and not raw_packs:
            raise DraftRefused("an under_way card draft must have at least one pack")
        seen_numbers = set()
        for pk in raw_packs:
            _tkeys(pk, "number round seat state cards", "pack keys do not match")
            number = _twhole(pk["number"], 1, 100,
                             "pack number must be a whole number from 1 to 100")
            if number in seen_numbers:
                raise DraftRefused("duplicate pack number")
            seen_numbers.add(number)
            rnd = _twhole(pk["round"], 1, 50, "pack round must be a whole number from 1 to 50")
            seat = pk["seat"]
            if seat is not None and (type(seat) is not int or seat not in seats):
                raise DraftRefused("pack seat must be null or a player seat")
            pstate = pk["state"]
            if pstate not in allowed_pack_states:
                raise DraftRefused("pack state is not valid for this draft state")
            raw_cards = pk["cards"]
            if not isinstance(raw_cards, list) or not 1 <= len(raw_cards) <= 100:
                raise DraftRefused("pack cards must be a list of 1 to 100 cards")
            cards = []
            for card in raw_cards:
                _tkeys(card, "printing finish taken_by pick", "pack card keys do not match")
                printing_id = _ttext(card["printing"], 100,
                                     "pack card printing must be a non-empty string")
                finish = _ttext(card["finish"], 40,
                                "pack card finish must be a non-empty string")
                taken_by = card["taken_by"]
                if taken_by is not None and (type(taken_by) is not int or taken_by not in seats):
                    raise DraftRefused("pack card taken_by must be null or a player seat")
                pick = card["pick"]
                if pick is not None:
                    pick = _twhole(pick, 1, 100,
                                   "pack card pick must be null or a whole number from 1 to 100")
                if (taken_by is None) != (pick is None):
                    raise DraftRefused("pack card taken_by and pick must be set together")
                if pstate == "unused" and taken_by is not None:
                    raise DraftRefused("an unused pack cannot have taken cards")
                cards.append({"printing_id": printing_id, "finish": finish,
                              "taken_by": taken_by, "pick": pick})
            packs.append({"number": number, "round": rnd, "seat": seat,
                          "state": pstate, "cards": cards})

    return {
        "table_id": tid, "rev": rev, "owner": owner, "cube_id": cube_id,
        "kind": kind, "made": made, "state": state,
        "players": players, "packs": packs, "half_decks": half_decks,
    }


def _check_pack_printings(conn, packs: list[dict]) -> None:
    """Verify every printing and finish in ``packs`` exists locally; never names one."""
    if not packs:
        return
    decks = DeckRepository(conn)
    checked: set[tuple[str, str]] = set()
    known_printings: set[str] = set()
    for pack in packs:
        for card in pack["cards"]:
            key = (card["printing_id"], card["finish"])
            if key in checked:
                continue
            pid, finish = key
            if pid not in known_printings:
                if PrintingRepository(conn).get(pid) is None or _card(conn, pid) is None:
                    raise DraftRefused("a pack has a printing this site does not know")
                known_printings.add(pid)
            try:
                decks._resolve_finish(pid, finish)
            except ValueError:
                raise DraftRefused("a pack has a finish that printing does not have") from None
            checked.add(key)


def put_table_draft(conn, parsed: dict) -> dict:
    """Store or update a draft sent by the virtual table.

    Caller commits; on refusal (DraftRefused / DraftNotFound / DraftConflict) nothing
    is written. Never holds, assigns or moves a collection copy.
    """
    # Take the write lock first so concurrent puts serialize cleanly.
    conn.execute("UPDATE drafts SET id = id WHERE 0")

    _check_pack_printings(conn, parsed["packs"])

    existing = conn.execute(
        "SELECT id, cube_id, kind, made, name, group_id, state, rev "
        "FROM drafts WHERE table_id = ?", (parsed["table_id"],)).fetchone()

    if existing is not None and parsed["rev"] <= existing["rev"]:
        return {"draft_id": existing["id"], "rev": existing["rev"], "changed": False}

    cubes = CubeRepository(conn)
    kind = parsed["kind"]
    cube_id = parsed["cube_id"]
    state = parsed["state"]
    rev = parsed["rev"]
    made = parsed["made"]

    half_deck_rows: list[tuple] = []

    if existing is None:
        cube = cubes.get(cube_id)
        if cube is None:
            raise DraftNotFound("cube not found")
        if kind != "packs":
            deals = deals_of(cubes.owned_by_printing(cube_id), cube["source_rule"])
            dealt: Counter = Counter()
            for pack in parsed["packs"]:
                for card in pack["cards"]:
                    dealt[(card["printing_id"], card["finish"])] += 1
            for key, count in dealt.items():
                if count > deals.get(key, 0):
                    raise DraftRefused(
                        "the packs deal more copies of a card than the cube may deal")
        else:
            pack_names = {p["id"]: p["name"] for p in cubes.pack_names(cube_id)}
            for pos, hd in enumerate(parsed["half_decks"]):
                did = hd["deck_id"]
                if did not in pack_names:
                    raise DraftRefused("a half-deck in this draft is not one of this cube's")
                half_deck_rows.append((pos, did, did, pack_names[did], hd["taken_by"]))

        day = date.fromisoformat(made)
        name = f"{cube['name']} {_kind_name(kind)}, {day.day} {day:%b %Y}"
        draft_id = conn.execute(
            "INSERT INTO drafts (table_id, cube_id, kind, made, name, state, rev, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (parsed["table_id"], cube_id, kind, made, name, state, rev, now_iso())).lastrowid
    else:
        if existing["kind"] != kind:
            raise DraftConflict("draft kind does not match existing draft")
        if existing["cube_id"] is not None and existing["cube_id"] != cube_id:
            raise DraftConflict("draft cube does not match existing draft")
        if existing["state"] == "over" and state != "over":
            raise DraftConflict("a finished draft cannot go back to under way")
        if existing["state"] == "abandoned" and state != "abandoned":
            raise DraftConflict("an abandoned draft cannot change state")

        draft_id = existing["id"]
        if kind == "packs":
            prev_names = {
                r["source_deck_id"]: r["name"] for r in conn.execute(
                    "SELECT source_deck_id, name FROM draft_half_decks WHERE draft_id = ?",
                    (draft_id,))
            }
            for r in conn.execute(
                    "SELECT pack_names FROM draft_players WHERE draft_id = ?", (draft_id,)):
                for k, v in json.loads(r["pack_names"]).items():
                    prev_names.setdefault(int(k), v)
            decks_repo = DeckRepository(conn)
            for pos, hd in enumerate(parsed["half_decks"]):
                did = hd["deck_id"]
                deck = decks_repo.get(did)
                if deck is not None:
                    half_deck_rows.append((pos, did, did, deck["name"], hd["taken_by"]))
                elif did in prev_names:
                    half_deck_rows.append((pos, None, did, prev_names[did], hd["taken_by"]))
                else:
                    raise DraftRefused("a half-deck in this draft was not found")

        conn.execute(
            "UPDATE drafts SET state = ?, rev = ?, made = ? WHERE id = ?",
            (state, rev, made, draft_id))

    # Upsert players, preserving any existing deck_id / drafted_lands / pack_names
    # (e.g. a draft previously saved from the /draft#... link).
    packs_by_seat: dict[int, list[int]] = {}
    pack_names_by_seat: dict[int, dict[str, str]] = {}
    if kind == "packs":
        for _, _, source_id, hd_name, taken_by in half_deck_rows:
            if taken_by is not None:
                packs_by_seat.setdefault(taken_by, []).append(source_id)
                pack_names_by_seat.setdefault(taken_by, {})[str(source_id)] = hd_name

    existing_players = {
        r["seat"]: dict(r) for r in conn.execute(
            "SELECT seat, packs, deck_id, drafted_lands, pack_names "
            "FROM draft_players WHERE draft_id = ?", (draft_id,))
    }
    incoming_seats = set()
    for p in parsed["players"]:
        seat = p["seat"]
        incoming_seats.add(seat)
        prev = existing_players.get(seat)
        if kind == "packs":
            seat_packs = json.dumps(packs_by_seat.get(seat, []))
            merged_names = json.loads(prev["pack_names"]) if prev else {}
            merged_names.update(pack_names_by_seat.get(seat, {}))
            seat_pack_names = json.dumps(merged_names)
        else:
            seat_packs = prev["packs"] if prev else "[]"
            seat_pack_names = prev["pack_names"] if prev else "{}"
        conn.execute(
            "INSERT INTO draft_players "
            "(draft_id, seat, name, packs, deck_id, drafted_lands, pack_names, is_bot) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (draft_id, seat) DO UPDATE SET "
            "name = excluded.name, packs = excluded.packs, pack_names = excluded.pack_names, "
            "is_bot = excluded.is_bot",
            (draft_id, seat, p["name"], seat_packs,
             prev["deck_id"] if prev else None,
             prev["drafted_lands"] if prev else "{}",
             seat_pack_names, 1 if p["bot"] else 0))

    for seat, prev in existing_players.items():
        if seat not in incoming_seats and prev["deck_id"] is None:
            conn.execute(
                "DELETE FROM draft_players WHERE draft_id = ? AND seat = ?",
                (draft_id, seat))

    # Replace packs or half-decks for this draft.
    conn.execute(
        "DELETE FROM draft_pack_cards "
        "WHERE pack_id IN (SELECT id FROM draft_packs WHERE draft_id = ?)", (draft_id,))
    conn.execute("DELETE FROM draft_packs WHERE draft_id = ?", (draft_id,))
    conn.execute("DELETE FROM draft_half_decks WHERE draft_id = ?", (draft_id,))

    if kind == "packs":
        conn.executemany(
            "INSERT INTO draft_half_decks "
            "(draft_id, position, deck_id, source_deck_id, name, taken_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(draft_id, *row) for row in half_deck_rows])
    else:
        for pack in parsed["packs"]:
            pack_id = conn.execute(
                "INSERT INTO draft_packs (draft_id, number, round, seat, state) "
                "VALUES (?, ?, ?, ?, ?)",
                (draft_id, pack["number"], pack["round"], pack["seat"], pack["state"])).lastrowid
            conn.executemany(
                "INSERT INTO draft_pack_cards "
                "(pack_id, position, printing_id, finish, taken_by, pick) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(pack_id, pos, c["printing_id"], c["finish"], c["taken_by"], c["pick"])
                 for pos, c in enumerate(pack["cards"])])

    return {"draft_id": draft_id, "rev": rev, "changed": True}
