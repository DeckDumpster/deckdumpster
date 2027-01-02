"""A saved draft's pull list (`/drafts/<id>`, `/api/drafts/<id>/pull`): what to take out of
the cube for its decks, and afterwards to put back.

A card draft has a line a card, over all its decks, and the basic lands that are not from the
cube apart; a pack draft a line a pack.  A line names what the cube holds now.  Ticks are the
only thing written: nothing here moves, assigns or releases a copy.

A view is ``back`` (Put back), ``seat`` (one player's deck, else every deck), ``left_out``
(with the sideboards) and ``by_name`` (else as the cube is kept).
"""

from __future__ import annotations

from collections import Counter

from mtg_collector.db.models import CubeRepository, DeckRepository, DraftRepository
from mtg_collector.services.deck_builder import BASIC_BY_COLOR
from mtg_collector.services.table_cubes import deals_of

_HEADINGS = {"common": "Commons", "uncommon": "Uncommons", "rare": "Rares", "mythic": "Mythics"}
_RARITIES = tuple(_HEADINGS)


class _Cube:
    """What the cube holds now: read once for every draft of it."""

    def __init__(self, conn, cube_id: int | None):
        repo = CubeRepository(conn)
        cube = cube_id and repo.get(cube_id)
        self.id = cube_id if cube else None
        self.name = cube["name"] if cube else None
        self.order = cube["order"] if cube else "name"
        rows = repo.owned_by_printing(cube_id) if cube else []
        #: {oracle id: its held copies, a dict a printing and finish}
        self.cards: dict[str, dict[tuple, dict]] = {}
        #: {pack id: its held copies' rows}, for the packs still the cube's
        self.packs = {p["id"]: [] for p in repo.pack_names(cube_id)} if cube else {}
        for row in rows:
            printings = self.cards.setdefault(row["oracle_id"], {})
            key = (row["printing_id"], row["finish"])
            held = printings.setdefault(key, {**dict(row), "count": 0})
            held["count"] += row["count"]
            if row["pack_id"] is not None:
                self.packs[row["pack_id"]].append(row)
        # A double-faced card held twice, sleeved opposite ways: its rule deals the two once,
        # and a deck's one of it is both of them.
        deals = deals_of(rows, cube["source_rule"]) if cube else {}
        loose, dealt = Counter(), Counter()
        for row in rows:
            if row["pack_id"] is None and row["back"] is not None:
                loose[row["oracle_id"]] += row["count"]
                dealt[row["oracle_id"]] += deals[row["printing_id"], row["finish"]]
        self.paired = {oracle for oracle, n in loose.items() if n >= 2 and dealt[oracle] == 1}

    def held(self, oracle_id: str) -> int:
        return sum(h["count"] for h in self.cards.get(oracle_id, {}).values())


class _Draft:
    """A draft's lines before any view: what each seat's deck asks of each."""

    def __init__(self, conn, draft: dict, cube: _Cube):
        repo, decks = DraftRepository(conn), DeckRepository(conn)
        self.record, self.cube = draft, cube
        self.packs = draft["kind"] == "packs"
        self.ticks = repo.ticks(draft["id"])
        # A player whose deck was deleted has nothing to pull.
        self.players = [p for p in draft["players"] if p["deck_id"] is not None]
        kept = repo.kept(draft["id"])
        #: {line key: {"main": {seat: copies}, "side": {...}, ...}}, in the order first met
        self.lines: dict[str, dict] = {}
        #: {seat: {basic land name: how many are not from the cube}}
        self.lands: dict[int, Counter] = {}
        if self.packs:
            self._read_packs(decks, kept)
        else:
            self._read_cards(repo, kept)

    def _line(self, key: str, **facts) -> dict:
        return self.lines.setdefault(key, {"main": Counter(), "side": Counter(), **facts})

    def _read_packs(self, decks, kept) -> None:
        for player in self.players:
            seat = player["seat"]
            for pack_id in player["packs"]:
                deck = decks.get(pack_id)
                name = deck["name"] if deck else kept[seat]["packs"].get(pack_id, "A deleted pack")
                self._line(f"pack:{pack_id}", pack=pack_id, name=name)["main"][seat] = 1

    def _read_cards(self, repo, kept) -> None:
        for player in self.players:
            seat = player["seat"]
            drafted = Counter(kept[seat]["lands"])
            lands = self.lands[seat] = Counter()
            for row in repo.planned(player["deck_id"]):
                zone = "side" if row["zone"] == "sideboard" else "main"
                n = row["quantity"]
                if zone == "main" and row["name"] in BASIC_BY_COLOR.values():
                    from_cube = min(n, drafted[row["name"]])
                    drafted[row["name"]] -= from_cube
                    lands[row["name"]] += n - from_cube
                    n = from_cube
                if not n:
                    continue
                line = self._line(row["oracle_id"], oracle=row["oracle_id"], planned=[])
                line["planned"].append(row)
                line[zone][seat] += n * (2 if row["oracle_id"] in self.cube.paired else 1)

    def have(self, line: dict) -> int:
        """How many of a line's copies the cube can give."""
        if self.packs:
            return 1 if self.cube.packs.get(line["pack"]) else 0
        return self.cube.held(line["oracle"])

    def wants(self, key: str, back: bool, left_out: bool) -> dict[int, int]:
        """{seat: copies} a line asks for.  Put back asks for the main deck's and for the
        cards left out that were ticked in Pull."""
        line = self.lines[key]
        main, side = line["main"], line["side"]
        pulled = self.ticks.get((False, key), {})
        wants = {}
        for player in self.players:
            seat = player["seat"]
            every = main[seat] + side[seat]
            n = (max(main[seat], min(pulled.get(seat, 0), every)) if back
                 else every if left_out else main[seat])
            if n:
                wants[seat] = n
        return wants

    def covered(self, key: str, back: bool, wants: dict[int, int]) -> int:
        ticked = self.ticks.get((back, key), {})
        return sum(min(ticked.get(seat, 0), n) for seat, n in wants.items())

    def is_ticked(self, key: str, back: bool, wants: dict[int, int], have: int) -> bool:
        can = min(sum(wants.values()), have)
        return can > 0 and self.covered(key, back, wants) >= can

    @property
    def put_back(self) -> bool:
        """Every line of Put back that can be ticked is ticked, over every player."""
        done = []
        for key, line in self.lines.items():
            wants, have = self.wants(key, True, False), self.have(line)
            if wants and have:
                done.append(self.is_ticked(key, True, wants, have))
        return bool(done) and all(done)

    def outstanding(self, key: str) -> int:
        """A line's copies out of the cube: ticked in Pull and not since in Put back."""
        line = self.lines[key]
        pulled, returned = self.ticks.get((False, key), {}), self.ticks.get((True, key), {})
        n = 0
        for seat in set(line["main"]) | set(line["side"]):
            every = line["main"][seat] + line["side"][seat]
            n += max(0, min(pulled.get(seat, 0), every) - min(returned.get(seat, 0), every))
        return min(n, self.have(line))

    def out(self) -> Counter:
        """{oracle id: copies} the draft has out of the cube."""
        out = Counter()
        if self.put_back:
            return out
        for key, line in self.lines.items():
            n = self.outstanding(key)
            if not n:
                continue
            if self.packs:
                for row in self.cube.packs[line["pack"]]:
                    out[row["oracle_id"]] += row["count"]
            else:
                out[line["oracle"]] += n
        return out


def _others(conn, draft: _Draft) -> list[tuple[str, _Draft, Counter]]:
    """(name, draft, copies out) of each other draft of the cube with cards out."""
    if draft.cube.id is None:
        return []
    found = []
    for record in DraftRepository(conn).of_cube(draft.cube.id):
        if record["id"] == draft.record["id"] or record.get("state") == "under_way":
            continue
        other = _Draft(conn, record, draft.cube)
        out = other.out()
        if out:
            found.append((record["name"], other, out))
    return found


def _claimed_by(draft: _Draft, line: dict, asked: int, others) -> list[str]:
    """The drafts that have copies this line needs: the cube holds too few for both."""
    if draft.packs:
        need = Counter()
        for row in draft.cube.packs.get(line["pack"], []):
            need[row["oracle_id"]] += row["count"]
    else:
        need = Counter({line["oracle"]: min(asked, draft.have(line))})
    taken = Counter()
    for _, _, out in others:
        taken.update(out)
    short = {oracle for oracle, n in need.items()
             if n and taken[oracle] and n + taken[oracle] > draft.cube.held(oracle)}
    pack = f"pack:{line['pack']}" if draft.packs else None
    return [name for name, other, out in others
            if any(out[oracle] for oracle in short)
            or pack and other.packs and pack in other.lines and other.outstanding(pack)]


def _named(cube: _Cube, line: dict, copies: int) -> list[dict]:
    """The held printings a line takes, the planned ones first; with none held, the
    planned printing, with a count of 0."""
    planned = {(row["printing_id"], row["finish"]) for row in line["planned"]}
    printings = {row["printing_id"] for row in line["planned"]}
    held = sorted(cube.cards.get(line["oracle"], {}).values(), key=lambda h: (
        (h["printing_id"], h["finish"]) not in planned, h["printing_id"] not in printings,
        h["set_code"], h["number_sortable"], h["finish"]))
    named = []
    for row in held:
        n = min(copies, row["count"])
        if n:
            named.append((row, n))
            copies -= n
    return [{"set": row["set_code"].upper(), "number": row["collector_number"],
             "number_sortable": row["number_sortable"], "finish": row["finish"],
             "rarity": row["rarity"], "picture": row["image_uri"], "count": n}
            for row, n in named or [(line["planned"][0], 0)]]


def _kept_key(line: dict) -> tuple:
    rarity = line["rarity"]
    rank = _RARITIES.index(rarity) if rarity in _RARITIES else len(_RARITIES)
    return (rank, rarity, line["number_sortable"], line["set"], line["number"],
            line["name"].casefold())


def _face(rows) -> str | None:
    """A pack's picture: its rarest card's, the first by name among equals."""
    def rank(row):
        rarity = row["rarity"]
        return -(_RARITIES.index(rarity) if rarity in _RARITIES else len(_RARITIES)), row["name"]
    return min(rows, key=rank)["image_uri"] if rows else None


def pull_list(conn, draft_id: int, *, back: bool = False, seat: int | None = None,
              left_out: bool = False, by_name: bool = False) -> dict | None:
    """The list as viewed, or None for no such draft.  ``ticked`` of ``total`` count copies
    (a pack draft's, packs) the cube can give; lands and what it does not hold are not in
    them."""
    record = DraftRepository(conn).get(draft_id)
    if record is None:
        return None
    if record.get("state") == "under_way":
        raise ValueError("This draft is still under way.")
    cube = _Cube(conn, record["cube_id"])
    draft = _Draft(conn, record, cube)
    if seat is not None and seat not in {p["seat"] for p in draft.players}:
        raise ValueError(f"This draft has no deck in seat {seat}.")
    others = _others(conn, draft)
    lines, ticked, total = [], 0, 0
    for key, line in draft.lines.items():
        every = draft.wants(key, back, left_out)
        wants = {s: n for s, n in every.items() if seat in (None, s)}
        if not wants:
            continue
        need, have = sum(wants.values()), draft.have(line)
        can = min(need, have)
        ticked += min(draft.covered(key, back, wants), can)
        total += can
        shown = {"key": key, "need": need, "have": can,
                 "ticked": draft.is_ticked(key, back, wants, have),
                 "claimed_by": _claimed_by(draft, line, need, others)}
        if draft.packs:
            rows = cube.packs.get(line["pack"], [])
            shown.update(name=line["name"], cards=sum(r["count"] for r in rows),
                         picture=_face(rows),
                         players=[{"seat": s, "count": n} for s, n in wants.items()])
        else:
            each = 2 if line["oracle"] in cube.paired else 1
            printings = _named(cube, line, can)
            first = line["planned"][0]
            shown.update(
                name=first["name"], layout=first["layout"], type_line=first["type_line"],
                both_copies=each == 2, printings=printings,
                **{k: printings[0][k] for k in
                   ("set", "number", "number_sortable", "rarity", "picture", "finish")},
                players=[{"seat": s, "count": n // each} for s, n in wants.items()])
        lines.append(shown)

    order = None if draft.packs else "name" if by_name else cube.order
    if order == "name":
        lines.sort(key=lambda line: (line["name"].casefold(), line["key"]))
    elif order == "rarity":
        lines.sort(key=_kept_key)
        for line in lines:
            rarity = line["rarity"] or "other"
            line["heading"] = _HEADINGS.get(rarity, rarity.capitalize())

    lands = []
    if not back:
        for player in draft.players:
            s = player["seat"]
            counts = draft.lands.get(s)
            if seat not in (None, s) or not counts or not sum(counts.values()):
                continue
            key = f"lands:{s}"
            wants = {s: sum(counts.values())}
            lands.append({"key": key, "seat": s, "ticked": draft.is_ticked(key, False, wants, wants[s]),
                          "lands": [{"name": name, "count": counts[name]}
                                    for name in BASIC_BY_COLOR.values() if counts[name]]})

    out = bool(draft.out())
    return {"id": record["id"], "name": record["name"], "kind": record["kind"],
            "group_id": record["group_id"], "cube_id": cube.id, "cube_name": cube.name,
            "cube_order": cube.order, "order": order, "back": back, "seat": seat,
            "left_out": left_out,
            "players": [{"seat": p["seat"], "name": p["name"]} for p in draft.players],
            "lines": lines, "lands": lands, "ticked": ticked, "total": total,
            "cards_out": out, "put_back": draft.put_back}


def tick(conn, draft_id: int, line: str, ticked: bool, *, back: bool = False,
         seat: int | None = None, left_out: bool = False, by_name: bool = False) -> dict | None:
    """Tick or untick a line as the view shows it, and answer the view.  A tick covers the
    copies the line shows; ticking a line in Pull unticks it in Put back.  The caller commits;
    on a refusal (ValueError) nothing has been written."""
    # Takes the write lock: what is read next is what is written over.
    conn.execute("UPDATE drafts SET id = id WHERE 0")
    repo = DraftRepository(conn)
    record = repo.get(draft_id)
    if record is None:
        return None
    if record.get("state") == "under_way":
        raise ValueError("This draft is still under way.")
    draft = _Draft(conn, record, _Cube(conn, record["cube_id"]))
    wants, have = {}, 0
    if line.startswith("lands:") and not back:
        wants = {s: sum(counts.values()) for s, counts in draft.lands.items()
                 if line == f"lands:{s}" and sum(counts.values())}
        have = sum(wants.values())
    elif line in draft.lines:
        wants, have = draft.wants(line, back, left_out), draft.have(draft.lines[line])
    wants = {s: n for s, n in wants.items() if seat in (None, s)}
    if not wants:
        raise ValueError("That line is not on this list.")
    if not have:
        raise ValueError("The cube does not hold that, so it can't be ticked.")
    if ticked:
        repo.tick(draft_id, back, line, wants)
        if not back:
            repo.untick(draft_id, True, line, wants)
    else:
        repo.untick(draft_id, back, line, wants)
    return pull_list(conn, draft_id, back=back, seat=seat, left_out=left_out, by_name=by_name)
