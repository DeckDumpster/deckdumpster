"""Commander deck building service using Command Zone 2025 template."""

import functools
import json
import re
import sqlite3

from mtg_collector.db.card_entry import owned_copies, shown_printing
from mtg_collector.db.enrich import enrich_columns, enrich_joins
from mtg_collector.db.models import (
    DECK_STATE_CONSTRUCTED,
    FREE_COPY_SQL,
    NOT_CUBE_HELD_SQL,
    STATE_NAME_TO_ID,
    Deck,
    DeckRepository,
    _empty_copies,
    _short_and_to_buy,
    _sorted_copies,
    touch_containers,
)
from mtg_collector.utils import now_iso


class RoleClassifier:
    """Classifies cards by role using oracle_text regex patterns."""

    # Priority order — first match wins for primary role
    ROLE_PATTERNS = [
        ("Ramp", [
            r"add \{",
            r"add .* mana",
            r"search your library for a.*land.*onto the battlefield",
        ]),
        ("Card Advantage", [
            r"draw a card",
            r"draw .* cards",
            r"draws a card",
            r"look at the top .* cards",
            r"exile .* you may play",
        ]),
        ("Targeted Disruption", [
            r"destroy target",
            r"exile target",
            r"deals? \d+ damage to (?:target|any)",
            r"return target .* to .* owner's hand",
            r"counter target",
        ]),
        ("Mass Disruption", [
            r"destroy all",
            r"exile all",
            r"all creatures get -",
            r"each creature gets -",
            r"each opponent.*sacrifice",
        ]),
    ]

    def classify(self, card: dict) -> list[str]:
        """Return all matching roles for a card. Lands detected by type_line."""
        return list(_roles(card.get("type_line") or "", card.get("oracle_text") or ""))

    def primary_role(self, card: dict) -> str:
        """Return the first (highest priority) matching role."""
        return self.classify(card)[0]


# Kept between reads: a deck's read classifies every card with a free copy.
@functools.lru_cache(maxsize=65536)
def _roles(type_line: str, oracle_text: str) -> tuple[str, ...]:
    roles = []
    type_line = type_line.lower()

    if "land" in type_line and "creature" not in type_line:
        roles.append("Lands")

    oracle = oracle_text.lower()
    for role_name, patterns in RoleClassifier.ROLE_PATTERNS:
        for pat in patterns:
            if re.search(pat, oracle):
                roles.append(role_name)
                break

    return tuple(roles) or ("Plan Cards",)


class DeckTemplate:
    """Command Zone 2025 template with target counts."""

    TARGETS = {
        "Lands": 38,
        "Ramp": 10,
        "Card Advantage": 12,
        "Targeted Disruption": 12,
        "Mass Disruption": 6,
        "Plan Cards": 30,
    }

    # Canonical display order
    ORDER = ["Lands", "Ramp", "Card Advantage", "Targeted Disruption",
             "Mass Disruption", "Plan Cards"]

    def compare(self, current: dict[str, int]) -> dict[str, dict]:
        """Compare current role counts against targets. Returns per-role status."""
        result = {}
        for role in self.ORDER:
            target = self.TARGETS[role]
            have = current.get(role, 0)
            gap = target - have
            if gap > 0:
                status = f"NEED {gap} MORE"
            elif gap == 0:
                status = "COMPLETE"
            else:
                status = f"{-gap} OVER"
            result[role] = {"have": have, "target": target, "gap": gap, "status": status}
        return result


class CardRefused(ValueError):
    """A card a commander deck will not take; ``refusal`` says why as data."""

    def __init__(self, message: str, kind: str, **facts):
        super().__init__(message)
        self.refusal = {"kind": kind, **facts}


DECK_SIZE = 100
#: A deck started from the collection: cards besides the commander and lands,
#: and how many of its Lands are nonbasic at most.
FILL_NONLAND = DECK_SIZE - 1 - DeckTemplate.TARGETS["Lands"]
FILL_NONBASIC_LANDS = 12
BASIC_BY_COLOR = {"W": "Plains", "U": "Island", "B": "Swamp", "R": "Mountain", "G": "Forest"}


def _colors(raw) -> list[str]:
    return json.loads(raw) if raw else []


def _apportion(total: int, weights: dict[str, float]) -> dict[str, int]:
    """``total`` split by ``weights``, summing to it exactly (largest remainder)."""
    scale = total / sum(weights.values())
    shares = {name: int(w * scale) for name, w in weights.items()}
    by_remainder = sorted(weights, key=lambda n: shares[n] - weights[n] * scale)
    for name in by_remainder[:total - sum(shares.values())]:
        shares[name] += 1
    return shares


def parse_basic_counts(data: dict) -> dict[str, int]:
    """``{"plains": N, ...}`` as ``add_basics`` takes it; zero and absent are dropped."""
    names = ("Plains", "Island", "Swamp", "Mountain", "Forest")
    counts = {name: int(data[name.lower()]) for name in names if data.get(name.lower())}
    counts = {name: n for name, n in counts.items() if n > 0}
    if not counts:
        raise ValueError("Specify at least one basic land count")
    return counts


def _is_land(type_line: str | None) -> bool:
    """A land the mana curve leaves out; a land creature is a spell."""
    words = (type_line or "").lower()
    return "land" in words and "creature" not in words


class DeckBuilderService:
    """Orchestrates commander deck building operations."""

    BASIC_LAND_NAMES = {"Plains", "Island", "Swamp", "Mountain", "Forest",
                        "Wastes", "Snow-Covered Plains", "Snow-Covered Island",
                        "Snow-Covered Swamp", "Snow-Covered Mountain",
                        "Snow-Covered Forest"}

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.repo = DeckRepository(conn)
        self.classifier = RoleClassifier()
        self.template = DeckTemplate()

    def find_commanders(self, query: str) -> list[dict]:
        """Autocomplete owned commanders by name; under two characters finds none."""
        q = query.strip()
        if len(q) < 2:
            return []
        rows = self.conn.execute(
            """SELECT DISTINCT c.oracle_id, c.name, c.mana_cost, c.color_identity,
                      p.printing_id, p.image_uri, p.set_code, p.collector_number
               FROM cards c
               JOIN printings p ON p.oracle_id = c.oracle_id
               JOIN collection col ON col.printing_id = p.printing_id
               WHERE ((c.type_line LIKE '%Legendary%' AND c.type_line LIKE '%Creature%')
                  OR c.oracle_text LIKE '%can be your commander%')
               AND c.name LIKE ?
               AND col.status = 'owned'
               ORDER BY c.name
               LIMIT 20""",
            (f"%{q}%",),
        ).fetchall()
        results = {}
        for r in rows:
            results.setdefault(r["oracle_id"], dict(r))
        owned = owned_copies(self.conn, list(results))
        for oracle_id, result in results.items():
            result["owned"] = sum(owned[oracle_id].values())
        return list(results.values())

    def create_deck(self, oracle_id: str, name: str | None = None,
                    printing_id: str | None = None, state: str = "idea",
                    start: str = "empty") -> dict:
        """Create a commander deck, empty or filled from the collection."""
        card = self.conn.execute(
            "SELECT oracle_id, name, color_identity FROM cards WHERE oracle_id = ?",
            (oracle_id,),
        ).fetchone()
        if not card:
            raise ValueError(f"Card not found: {oracle_id}")
        if state not in STATE_NAME_TO_ID:
            raise ValueError(f"Unknown state: {state}")
        if start not in ("empty", "collection"):
            raise ValueError(f"Unknown start: {start}; use empty or collection")
        if printing_id and not self.conn.execute(
                "SELECT 1 FROM printings WHERE printing_id = ? AND oracle_id = ?",
                (printing_id, oracle_id)).fetchone():
            raise ValueError(f"Printing {printing_id} is not a printing of {card['name']}")

        # Pre-populate template role categories
        template_categories = [
            {"name": role, "target": target, "cards": []}
            for role, target in DeckTemplate.TARGETS.items()
        ]
        deck = Deck(
            id=None,
            name=name or card["name"],
            format="commander",
            state_id=STATE_NAME_TO_ID[state],
            commander_oracle_id=oracle_id,
            commander_printing_id=printing_id,
            sub_plans=json.dumps(template_categories),
        )
        deck_id = self.repo.add(deck)
        copy = self.repo._free_copy(oracle_id, printing_id) if start == "collection" else None
        planned = self.repo.commander_printing(
            oracle_id, printing_id or (copy and copy["printing_id"]))
        self.repo.set_expected_cards(deck_id, [{
            "printing_id": planned, "zone": "commander", "quantity": 1,
            "finish": copy["finish"] if copy and copy["printing_id"] == planned else None}])
        if start == "collection":
            self._fill_from_collection(deck_id)
        if copy:
            self.hold_copy(deck_id, copy["id"], "commander")
        self.conn.commit()
        return {"deck_id": deck_id, "name": deck.name,
                "color_identity": card["color_identity"]}

    def _fill_from_collection(self, deck_id: int) -> None:
        """Free copies to each category's target in template order, up to
        FILL_NONLAND cards, then nonbasic lands, then basics, to the Lands target."""
        deck = self.repo.get(deck_id)
        found = self._suggestions(deck, self._deck_cards(deck_id), self._filed(deck))
        filed: dict[str, list[str]] = {role: [] for role in DeckTemplate.ORDER}

        def take(role, limit):
            for card in found[role][:max(0, limit)]:
                self.hold_copy(deck_id, card["collection_id"])
                filed[role].append(card["oracle_id"])

        nonland = 0
        for role in DeckTemplate.ORDER:
            if role == "Lands":
                continue
            take(role, min(DeckTemplate.TARGETS[role], FILL_NONLAND - nonland))
            nonland += len(filed[role])
        take("Lands", FILL_NONBASIC_LANDS)
        self._fill_basics(deck_id, DeckTemplate.TARGETS["Lands"] - len(filed["Lands"]), filed)
        self._file_cards(deck_id, filed)

    def _fill_basics(self, deck_id: int, need: int, filed: dict[str, list[str]]) -> None:
        """Basics in analyze_mana's split; a colour the collection runs out of is
        made up from the others."""
        colors = self._commander_colors(self.repo.get(deck_id)) or []
        names = [BASIC_BY_COLOR[c] for c in colors] or ["Wastes"]
        split = {name: entry["weight"]
                 for name, entry in self.mana_analysis(deck_id)["basics_split"].items()
                 if name in names}
        weights = split or {name: 1 for name in names}
        wanted = _apportion(need, weights)
        free = {name: self._free_copies(name, need) for name in names}
        take = {name: free[name][:wanted.get(name, 0)] for name in names}
        short = need - sum(len(t) for t in take.values())
        for name in sorted(names, key=lambda n: -weights.get(n, 0)):
            extra = free[name][len(take[name]):][:short]
            take[name] += extra
            short -= len(extra)
        for copies in take.values():
            for copy in copies:
                self.hold_copy(deck_id, copy["id"])
                filed["Lands"].append(copy["oracle_id"])

    def _free_copies(self, name: str, limit: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            f"""SELECT col.id, p.oracle_id FROM cards c
               JOIN printings p ON p.oracle_id = c.oracle_id
               JOIN collection col ON col.printing_id = p.printing_id
               WHERE c.name = ? AND {FREE_COPY_SQL}
               ORDER BY p.full_art DESC, col.id LIMIT ?""",
            (name, limit),
        ).fetchall()

    def save_plan(self, deck_id: int, plan: str) -> None:
        """Save the deck plan/theme."""
        self.repo.update(deck_id, {"plan": plan})
        self.conn.commit()

    def save_sub_plans(self, deck_id: int, sub_plans: list[dict]) -> None:
        """Save sub-plan categories. Each dict: {name, target, cards: []}.

        Merges with existing template role categories (Lands, Ramp, etc.)
        which are pre-populated at deck creation.
        """
        deck = self.repo.get(deck_id)
        existing = json.loads(deck["sub_plans"]) if deck and deck.get("sub_plans") else []

        # Keep existing template roles, replace custom sub-plans
        template_names = set(DeckTemplate.TARGETS.keys())
        template_entries = [e for e in existing if e["name"] in template_names]

        for sp in sub_plans:
            sp.setdefault("cards", [])

        merged = template_entries + sub_plans
        self.repo.update(deck_id, {"sub_plans": json.dumps(merged)})
        self.conn.commit()

    def assign_categories(self, deck_id: int, collection_id: int,
                          category_names: list[str]) -> list[str]:
        """Assign a card to template roles and/or sub-plan categories. Returns matched names."""
        oracle_id = self._cards_of_copies([collection_id]).get(collection_id)
        return self._file(deck_id, oracle_id, collection_id, category_names)

    def _file(self, deck_id: int, oracle_id: str, collection_id: int | None,
              category_names: list[str]) -> list[str]:
        """A template role is filed under the card, so it outlives the copy; a
        sub-plan under the copy, when there is one."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        sub_plans_raw = deck.get("sub_plans")
        if not sub_plans_raw:
            raise ValueError("No categories defined for this deck")

        sub_plans = json.loads(sub_plans_raw)
        matched = []
        for sp in sub_plans:
            if sp["name"] in category_names:
                by_card = sp["name"] in DeckTemplate.TARGETS or collection_id is None
                value = oracle_id if by_card else collection_id
                values = sp.setdefault("oracle_ids" if by_card else "cards", [])
                if value not in values:
                    values.append(value)
                matched.append(sp["name"])

        unknown = set(category_names) - set(matched)
        if unknown:
            raise ValueError(f"Unknown category(s): {', '.join(unknown)}")

        self.repo.update(deck_id, {"sub_plans": json.dumps(sub_plans)})
        self.conn.commit()
        return matched

    def _file_cards(self, deck_id: int, by_role: dict[str, list[str]]) -> None:
        sub_plans = json.loads(self.repo.get(deck_id)["sub_plans"])
        for sp in sub_plans:
            sp["oracle_ids"] = by_role.get(sp["name"], [])
        self.repo.update(deck_id, {"sub_plans": json.dumps(sub_plans)})

    def _filed(self, deck: dict) -> dict[str, str]:
        """The template category each filed card is in, by oracle id: the first in
        template order of those it was filed under, by copy or by card."""
        entries = {e["name"]: e for e in json.loads(deck.get("sub_plans") or "[]")}
        card_of = self._cards_of_copies(
            [i for role in DeckTemplate.ORDER if role in entries
             for i in entries[role].get("cards", [])])
        filed: dict[str, str] = {}
        for role in DeckTemplate.ORDER:
            entry = entries.get(role, {})
            copies = [card_of[i] for i in entry.get("cards", []) if i in card_of]
            for oracle_id in entry.get("oracle_ids", []) + copies:
                filed.setdefault(oracle_id, role)
        return filed

    def _cards_of_copies(self, copy_ids: list[int]) -> dict[int, str]:
        rows = self.conn.execute(
            """SELECT col.id, p.oracle_id FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               WHERE col.id IN (SELECT value FROM json_each(?))""",
            (json.dumps(copy_ids),),
        ).fetchall()
        return {r["id"]: r["oracle_id"] for r in rows}

    def _category(self, card: dict, filed: dict[str, str]) -> str:
        return filed.get(card["oracle_id"]) or self.classifier.primary_role(card)

    def set_category(self, deck_id: int, oracle_id: str, category: str | None) -> dict:
        """File a card of the deck under one template category; None clears it
        back to the classifier's."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        if category is not None and category not in DeckTemplate.ORDER:
            raise ValueError(f"Unknown category(s): {category}")
        cards = self._deck_cards(deck_id)
        if oracle_id not in cards:
            raise ValueError("The card is not in the deck")

        sub_plans = json.loads(deck.get("sub_plans") or "[]")
        present = {e["name"] for e in sub_plans}
        sub_plans += [{"name": role, "target": DeckTemplate.TARGETS[role], "cards": []}
                      for role in DeckTemplate.ORDER if role not in present]
        entries = [e for e in sub_plans if e["name"] in DeckTemplate.TARGETS]
        card_of = self._cards_of_copies([i for e in entries for i in e.get("cards", [])])
        for entry in entries:
            entry["cards"] = [i for i in entry.get("cards", []) if card_of.get(i) != oracle_id]
            entry["oracle_ids"] = [o for o in entry.get("oracle_ids", []) if o != oracle_id]
            if entry["name"] == category:
                entry["oracle_ids"].append(oracle_id)
        self.repo.update(deck_id, {"sub_plans": json.dumps(sub_plans)})
        self.conn.commit()

        deck = self.repo.get(deck_id)
        filed = self._filed(deck)
        return {"oracle_id": oracle_id,
                "category": self._category(cards[oracle_id], filed),
                "categories": self._category_counts(deck, cards, filed)}

    def _deck_cards(self, deck_id: int) -> dict[str, dict]:
        """Every card the deck plans or holds, by oracle id.

        ``planned`` and ``held`` count all zones, ``quantity`` (the larger of the
        two) leaves the sideboard out: a card both planned and held counts once.
        """
        rows = self.conn.execute(
            """SELECT p.oracle_id, c.name, c.type_line, c.oracle_text, x.planned,
                      MIN(p.printing_id) AS printing_id, SUM(x.quantity) AS total, SUM(x.main) AS main
               FROM (
                 SELECT printing_id, 1 AS planned, quantity,
                        CASE WHEN zone = 'sideboard' THEN 0 ELSE quantity END AS main
                   FROM deck_expected_cards WHERE deck_id = :deck
                 UNION ALL
                 SELECT printing_id, 0, 1, zone != 'sideboard'
                   FROM deck_cards WHERE deck_id = :deck AND collection_id IS NOT NULL
               ) x
               JOIN printings p ON p.printing_id = x.printing_id
               JOIN cards c ON c.oracle_id = p.oracle_id
               GROUP BY p.oracle_id, x.planned
               ORDER BY c.name""",
            {"deck": deck_id},
        ).fetchall()
        cards: dict[str, dict] = {}
        for r in rows:
            card = cards.setdefault(r["oracle_id"], {
                "oracle_id": r["oracle_id"], "name": r["name"], "type_line": r["type_line"],
                "oracle_text": r["oracle_text"], "printing_id": r["printing_id"],
                "planned": 0, "held": 0,
                "planned_main": 0, "held_main": 0})
            kind = "planned" if r["planned"] else "held"
            card[kind] = r["total"]
            card[f"{kind}_main"] = r["main"]
        for card in cards.values():
            card["quantity"] = max(card.pop("planned_main"), card.pop("held_main"))
        return cards

    def _category_counts(self, deck: dict, cards: dict, filed: dict) -> list[dict]:
        have = dict.fromkeys(DeckTemplate.ORDER, 0)
        # The template is the ninety-nine: the commander is not counted against it.
        for card in cards.values():
            if card["oracle_id"] == deck["commander_oracle_id"]:
                continue
            have[self._category(card, filed)] += card["quantity"]
        return [{"name": role, "target": DeckTemplate.TARGETS[role], "count": have[role],
                 "gap": DeckTemplate.TARGETS[role] - have[role]}
                for role in DeckTemplate.ORDER]

    def deck_read(self, deck_id: int) -> dict:
        """A commander deck by category: the cards with theirs, and each category's
        count, target, gap and, when short, the free copies that could fill it."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        cards = self._deck_cards(deck_id)
        filed = self._filed(deck)
        categories = self._category_counts(deck, cards, filed)
        found = self._suggestions(deck, cards, filed) \
            if any(c["gap"] > 0 for c in categories) else {}
        for c in categories:
            c["suggestions"] = found[c["name"]] if c["gap"] > 0 else []
        return {"categories": categories,
                "cards": [{"oracle_id": c["oracle_id"], "name": c["name"],
                           "quantity": c["quantity"], "category": self._category(c, filed)}
                          for c in cards.values()
                          if c["oracle_id"] != deck["commander_oracle_id"]]}

    def _suggestions(self, deck: dict, cards: dict, filed: dict) -> dict[str, list[dict]]:
        """One free owned copy of each card the deck could take, by category, the
        highest EDHREC inclusion rate first, then name."""
        cmd_colors = self._commander_colors(deck)
        within, args = "1", []
        if cmd_colors is not None:
            within = ("NOT EXISTS (SELECT 1 FROM json_each(c.color_identity) WHERE value"
                      f" NOT IN ({','.join('?' * len(cmd_colors))}))")
            args = cmd_colors
        # Copies are reduced to one per printing before any join, and the table is
        # read in order: an index here fetches its rows at random, at twice the cost.
        rows = self.conn.execute(
            f"""SELECT MIN(f.id) AS collection_id, f.printing_id, f.finish,
                       c.oracle_id, c.name, c.mana_cost, c.cmc, c.type_line,
                       c.oracle_text, c.color_identity,
                       p.set_code, p.collector_number, p.image_uri
               FROM (SELECT col.printing_id, MIN(col.id) AS id, col.finish
                       FROM collection col NOT INDEXED
                      WHERE {FREE_COPY_SQL}
                      GROUP BY col.printing_id) f
               JOIN printings p ON p.printing_id = f.printing_id
               JOIN cards c ON c.oracle_id = p.oracle_id
               WHERE {within}
               GROUP BY c.oracle_id""",
            args,
        ).fetchall()
        rates = self._edhrec_rates(deck["commander_oracle_id"])
        skip = set(cards) | {deck["commander_oracle_id"]}
        found: dict[str, list[dict]] = {role: [] for role in DeckTemplate.ORDER}
        for r in rows:
            if r["oracle_id"] in skip or r["name"] in self.BASIC_LAND_NAMES:
                continue
            card = dict(r)
            oracle_text = card.pop("oracle_text")
            card["edhrec_rate"] = rates.get(r["oracle_id"], {}).get("inclusion_rate")
            role = self._category({**card, "oracle_text": oracle_text}, filed)
            found[role].append(card)
        for listed in found.values():
            listed.sort(key=lambda c: (c["edhrec_rate"] is None, -(c["edhrec_rate"] or 0),
                                       c["name"]))
        return found

    def _check_new_card(self, deck: dict, card: dict, zone: str, *, copy: bool) -> None:
        """Refuse a card the deck will not take: a second copy, one outside the
        commander's colours, or one past the hundredth.  ``copy`` is whether a
        copy is being held, rather than the plan raised."""
        cards = self._deck_cards(deck["id"])
        have = cards.get(card["oracle_id"], {"planned": 0, "held": 0, "quantity": 0})
        is_commander = card["oracle_id"] == deck["commander_oracle_id"]
        if card["name"] not in self.BASIC_LAND_NAMES:
            # A plan that names a card more than once takes a copy for each.
            present = (have["held"] >= max(have["planned"], 1) if copy
                       else have["held"] or have["planned"] or is_commander)
            if present:
                raise CardRefused(
                    f"Singleton violation: {card['name']} is already in the deck",
                    "second_copy", card=card["name"])

        cmd_colors = self._commander_colors(deck)
        card_ci = _colors(card["color_identity"])
        outside = [c for c in card_ci if cmd_colors is not None and c not in cmd_colors]
        if outside:
            commander = self.conn.execute(
                "SELECT name FROM cards WHERE oracle_id = ?",
                (deck["commander_oracle_id"],)).fetchone()["name"]
            raise CardRefused(
                f"Color identity violation: {card['name']} ({card_ci}) "
                f"not within commander identity ({cmd_colors})",
                "outside_colors", card=card["name"], colors_outside=outside,
                commander=commander, commander_colors=cmd_colors)

        if deck["format"] != "commander" or zone == "sideboard" or is_commander:
            return
        # A copy that fills a planned line adds nothing to the count.
        if copy and have["held"] < have["quantity"]:
            return
        count = bool(deck["commander_oracle_id"]) + sum(
            c["quantity"] for o, c in cards.items() if o != deck["commander_oracle_id"])
        if count >= DECK_SIZE:
            raise CardRefused(f"The deck is full: it has {count} cards", "deck_full", count=count)

    def _get_cards_with_text(self, deck_id: int) -> list[dict]:
        """The cards the audit and mana analysis count, each with a ``quantity``.

        A constructed deck counts the rows of what it holds, any other deck the
        lines of its planned list.
        """
        deck = self.repo.get(deck_id)
        if deck and deck["state_id"] != DECK_STATE_CONSTRUCTED:
            rows = self.conn.execute(
                """SELECT NULL as id, e.printing_id, 'nonfoil' as finish, e.zone AS deck_zone,
                          p.set_code, p.collector_number, p.rarity, p.image_uri,
                          c.name, c.type_line, c.mana_cost, c.cmc,
                          c.colors, c.color_identity, c.oracle_text, p.oracle_id,
                          e.quantity
                   FROM deck_expected_cards e
                   JOIN printings p ON e.printing_id = p.printing_id
                   JOIN cards c ON p.oracle_id = c.oracle_id
                   WHERE e.deck_id = ?
                     AND NOT (e.zone = 'commander' AND p.oracle_id IS ?)
                   ORDER BY c.name""",
                (deck_id, deck["commander_oracle_id"]),
            ).fetchall()
            return [dict(r) for r in rows]
        rows = self.conn.execute(
            """SELECT col.id, dc.printing_id, col.finish, dc.zone AS deck_zone,
                      p.set_code, p.collector_number, p.rarity, p.image_uri,
                      c.name, c.type_line, c.mana_cost, c.cmc,
                      c.colors, c.color_identity, c.oracle_text, p.oracle_id,
                      1 AS quantity
               FROM deck_cards dc
               JOIN printings p ON dc.printing_id = p.printing_id
               JOIN cards c ON p.oracle_id = c.oracle_id
               LEFT JOIN collection col ON dc.collection_id = col.id
               WHERE dc.deck_id = ?
               ORDER BY c.name""",
            (deck_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def audit(self, deck_id: int) -> dict:
        """Full deck audit: role distribution, mana curve, EDHREC recs."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")

        cards = self._get_cards_with_text(deck_id)

        # Commander info
        cmd_name = None
        cmd_ci = []
        if deck["commander_oracle_id"]:
            cmd_row = self.conn.execute(
                "SELECT name, color_identity FROM cards WHERE oracle_id = ?",
                (deck["commander_oracle_id"],),
            ).fetchone()
            if cmd_row:
                cmd_name = cmd_row["name"]
                ci_raw = cmd_row["color_identity"]
                cmd_ci = json.loads(ci_raw) if isinstance(ci_raw, str) and ci_raw else []

        # Count nonland cards and build mana curve
        nonland_count = 0
        curve: dict[int, int] = {}
        for card in cards:
            if _is_land(card.get("type_line")):
                continue
            nonland_count += card["quantity"]
            cmc = int(card.get("cmc") or 0)
            bucket = min(cmc, 7)  # 7+ grouped
            curve[bucket] = curve.get(bucket, 0) + card["quantity"]

        # EDHREC recommendations (if table exists)
        edhrec_recs = []
        if deck["commander_oracle_id"]:
            edhrec_recs = self._get_edhrec_recs(deck_id, deck["commander_oracle_id"])

        # Category tracking (template roles + sub-plans, all explicit assignments)
        template_status = {}
        sub_plan_status = []
        # Filings name copies or cards, and count the held copies they name.
        held_by_id = {c["id"]: c for c in self.repo.get_cards(deck_id) if c["id"] is not None}
        sub_plans_raw = deck.get("sub_plans")
        template_names = set(DeckTemplate.TARGETS.keys())

        if sub_plans_raw:
            all_categories = json.loads(sub_plans_raw)
            for cat in all_categories:
                copy_ids = set(cat.get("cards", []))
                oracle_ids = set(cat.get("oracle_ids", []))
                matched_names = [c["name"] for cid, c in held_by_id.items()
                                 if cid in copy_ids or c["oracle_id"] in oracle_ids]
                count = len(matched_names)
                target = cat.get("target", 0)
                gap = target - count
                if gap > 0:
                    status = f"NEED {gap} MORE"
                elif gap == 0:
                    status = "COMPLETE"
                else:
                    status = f"{-gap} OVER"
                entry = {
                    "name": cat["name"],
                    "target": target,
                    "have": count,
                    "gap": gap,
                    "status": status,
                    "matched": matched_names,
                }
                if cat["name"] in template_names:
                    template_status[cat["name"]] = entry
                else:
                    sub_plan_status.append(entry)

        # Ensure all template roles appear even if not in sub_plans
        for role in DeckTemplate.ORDER:
            if role not in template_status:
                target = DeckTemplate.TARGETS[role]
                template_status[role] = {
                    "name": role, "target": target, "have": 0,
                    "gap": target, "status": f"NEED {target} MORE",
                    "matched": [],
                }

        # Ordered template comparison
        template_comparison = {role: template_status[role] for role in DeckTemplate.ORDER}

        # Find biggest gap for next priority (non-land roles only —
        # lands use a separate workflow via mana-analysis + add-basics)
        biggest_gap_role = None
        biggest_gap = 0
        non_land_roles = [r for r in DeckTemplate.ORDER if r != "Lands"]
        for role in non_land_roles:
            info = template_comparison[role]
            if info["gap"] > biggest_gap:
                biggest_gap = info["gap"]
                biggest_gap_role = role

        return {
            "deck_id": deck_id,
            "name": deck.get("name"),
            "plan": deck.get("plan"),
            "commander": cmd_name,
            "color_identity": cmd_ci,
            "card_count": sum(c["quantity"] for c in cards),
            "nonland_count": nonland_count,
            "template": template_comparison,
            "sub_plans": sub_plan_status,
            "curve": curve,
            "edhrec": edhrec_recs,
            "next_priority": biggest_gap_role,
            "next_priority_gap": biggest_gap,
        }

    def _get_edhrec_recs(self, deck_id: int, commander_oracle_id: str) -> list[dict]:
        """Get EDHREC recommendations that are owned but not in this deck."""
        in_deck_oracle = {c["oracle_id"] for c in self.repo.get_cards(deck_id)
                          if c.get("oracle_id")}

        rows = self.conn.execute(
            """SELECT er.card_oracle_id, er.inclusion_rate, er.synergy_score, er.rank,
                      c.name, col.id as collection_id
               FROM edhrec_recommendations er
               JOIN cards c ON er.card_oracle_id = c.oracle_id
               JOIN printings p ON p.oracle_id = c.oracle_id
               JOIN collection col ON col.printing_id = p.printing_id
               WHERE er.commander_oracle_id = ?
                 AND col.status = 'owned'
               ORDER BY er.inclusion_rate DESC
               LIMIT 50""",
            (commander_oracle_id,),
        ).fetchall()

        results = []
        seen = set()
        for r in rows:
            oid = r["card_oracle_id"]
            if oid in in_deck_oracle or oid in seen:
                continue
            seen.add(oid)
            results.append(dict(r))
            if len(results) >= 20:
                break
        return results

    def find_basic_land(self, deck_id: int, name: str) -> int | None:
        """Find an unassigned basic land by exact name. Returns collection_id or None."""
        row = self.conn.execute(
            f"""SELECT col.id FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               JOIN cards c ON p.oracle_id = c.oracle_id
               LEFT JOIN deck_cards dc ON dc.collection_id = col.id
               WHERE c.name = ? AND col.status = 'owned' AND dc.id IS NULL
                 AND {NOT_CUBE_HELD_SQL}
               LIMIT 1""",
            (name,),
        ).fetchone()
        return row["id"] if row else None

    def hold_copy(self, deck_id: int, collection_id: int,
                  zone: str = "mainboard") -> int:
        """Put a copy in the deck; a deck that is not constructed also plans it.

        Returns how many copies were added. The caller commits.
        """
        added = self.repo.add_cards(deck_id, [collection_id], zone)
        if added:
            self._drop_placeholder(deck_id, collection_id, zone)
        if added and self.repo.get(deck_id)["state_id"] != DECK_STATE_CONSTRUCTED:
            self._plan_held_card(deck_id, collection_id, zone)
        return added

    def _drop_placeholder(self, deck_id: int, collection_id: int, zone: str) -> None:
        """A copy takes the place of a row that names its card but no copy, as
        choosing another printing leaves."""
        self.conn.execute(
            """DELETE FROM deck_cards WHERE id = (
                 SELECT dc.id FROM deck_cards dc
                 JOIN printings p ON p.printing_id = dc.printing_id
                 WHERE dc.deck_id = ? AND dc.collection_id IS NULL AND dc.zone = ?
                   AND p.oracle_id = (SELECT p2.oracle_id FROM collection col
                                      JOIN printings p2 ON p2.printing_id = col.printing_id
                                      WHERE col.id = ?)
                 LIMIT 1)""",
            (deck_id, zone, collection_id))

    def _plan_held_card(self, deck_id: int, collection_id: int, zone: str) -> None:
        """Raise the plan until it lists every copy of this card the deck holds."""
        copy = self.conn.execute(
            """SELECT col.printing_id, col.finish, p.oracle_id
               FROM collection col JOIN printings p ON col.printing_id = p.printing_id
               WHERE col.id = ?""",
            (collection_id,),
        ).fetchone()
        short = self.conn.execute(
            """SELECT
                 (SELECT COUNT(*) FROM deck_cards dc
                  JOIN printings p ON dc.printing_id = p.printing_id
                  WHERE dc.deck_id = :deck AND p.oracle_id = :oracle
                    AND dc.collection_id IS NOT NULL)
               - (SELECT COALESCE(SUM(e.quantity), 0) FROM deck_expected_cards e
                  JOIN printings p ON e.printing_id = p.printing_id
                  WHERE e.deck_id = :deck AND p.oracle_id = :oracle)""",
            {"deck": deck_id, "oracle": copy["oracle_id"]},
        ).fetchone()[0]
        if short <= 0:
            return
        # A printing has one line per zone, so a line in another finish takes it.
        self.conn.execute(
            """INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, finish)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (deck_id, printing_id, zone)
               DO UPDATE SET quantity = quantity + excluded.quantity""",
            (deck_id, copy["printing_id"], zone, short, copy["finish"]),
        )

    def add_card(self, deck_id: int, collection_id: int,
                 categories: list[str] | None = None, zone: str = "mainboard",
                 new: bool = False) -> dict:
        """Put a copy in the deck, unless the deck refuses the card.

        ``new`` adds a card to the deck rather than a copy to one of its lines, so a
        card the deck already lists is a second copy even with no copy held."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")

        # Get the card info
        card_row = self.conn.execute(
            """SELECT col.id, p.set_code, p.collector_number,
                      c.name, c.type_line, c.oracle_id, c.color_identity, c.oracle_text
               FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               JOIN cards c ON p.oracle_id = c.oracle_id
               WHERE col.id = ?""",
            (collection_id,),
        ).fetchone()
        if not card_row:
            raise ValueError(f"Collection entry not found: {collection_id}")

        card = dict(card_row)
        # Before the copy moves: assigning afterwards would refuse with it already in.
        self._check_categories(deck, categories)
        self._check_new_card(deck, card, zone, copy=not new)

        self.hold_copy(deck_id, collection_id, zone)
        self.conn.commit()

        # Assign to categories (template roles and/or sub-plans)
        assigned_categories = []
        if categories:
            assigned_categories = self.assign_categories(
                deck_id, collection_id, categories)

        return self._added(deck_id, card, {"collection_id": collection_id},
                           assigned_categories)

    def add_planned(self, deck_id: int, printing_id: str,
                    categories: list[str] | None = None) -> dict:
        """Put a card on a commander deck's plan without a copy."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        if deck["format"] != "commander":
            raise ValueError("Only a commander deck's plan takes a card without a copy")
        card_row = self.conn.execute(
            """SELECT c.name, c.type_line, c.oracle_id, c.color_identity, c.oracle_text
               FROM printings p JOIN cards c ON p.oracle_id = c.oracle_id
               WHERE p.printing_id = ?""",
            (printing_id,),
        ).fetchone()
        if not card_row:
            raise ValueError(f"Printing not found: {printing_id}")
        card = dict(card_row)
        self._check_categories(deck, categories)
        self._check_new_card(deck, card, "mainboard", copy=False)

        self.conn.execute(
            """INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, finish)
               VALUES (?, ?, 'mainboard', 1, ?)
               ON CONFLICT (deck_id, printing_id, zone)
               DO UPDATE SET quantity = quantity + 1""",
            (deck_id, printing_id, self.repo._resolve_finish(printing_id, None)),
        )
        self.repo.update(deck_id, {})
        self.conn.commit()

        assigned = []
        if categories:
            assigned = self._file(deck_id, card["oracle_id"], None, categories)
        return self._added(deck_id, card, {"printing_id": printing_id}, assigned)

    def _check_categories(self, deck: dict, categories: list[str] | None) -> None:
        if categories:
            known = {sp["name"] for sp in json.loads(deck.get("sub_plans") or "[]")}
            unknown = set(categories) - known
            if unknown:
                raise ValueError(f"Unknown category(s): {', '.join(sorted(unknown))}")

    def _added(self, deck_id: int, card: dict, what: dict, categories: list[str]) -> dict:
        # Get updated count
        count = self.conn.execute(
            "SELECT COUNT(*) FROM deck_cards WHERE deck_id = ?", (deck_id,)
        ).fetchone()[0]

        roles = self.classifier.classify(card)

        # Run abbreviated audit for immediate feedback
        audit = self.audit(deck_id)

        return {
            "name": card["name"],
            **what,
            "roles": roles,
            "primary_role": roles[0],
            "deck_card_count": count,
            "categories": categories,
            "audit": audit,
        }

    def browse_commanders(self, filters: dict) -> list[dict]:
        """Browse owned legendary creatures with rich filtering.

        Filters: colors, colors_min, colors_max, cmc_max, set_before, set_after,
                 type, text, name, sort (name|cmc|set-date|colors|recent), limit.
        """
        conditions = [
            "col.status = 'owned'",
            "((c.type_line LIKE '%Legendary%' AND c.type_line LIKE '%Creature%')"
            " OR c.oracle_text LIKE '%can be your commander%')",
        ]
        params = []

        if filters.get("colors"):
            # The same colours in any order; C, like any other letter, names none.
            target = sorted(set(filters["colors"].upper()) & set("WUBRG"))
            conditions.append(
                "json_array_length(c.color_identity) = ? AND NOT EXISTS (SELECT 1"
                " FROM json_each(c.color_identity) WHERE value NOT IN"
                f" ({','.join('?' * len(target))}))")
            params += [len(target), *target]

        if filters.get("colors_min") is not None:
            conditions.append("json_array_length(c.color_identity) >= ?")
            params.append(int(filters["colors_min"]))

        if filters.get("colors_max") is not None:
            conditions.append("json_array_length(c.color_identity) <= ?")
            params.append(int(filters["colors_max"]))

        if filters.get("cmc_max") is not None:
            conditions.append("c.cmc <= ?")
            params.append(int(filters["cmc_max"]))

        if filters.get("set_before"):
            conditions.append("s.released_at < ?")
            params.append(f"{filters['set_before']}-01-01")

        if filters.get("set_after"):
            conditions.append("s.released_at >= ?")
            params.append(f"{filters['set_after']}-01-01")

        if filters.get("type"):
            conditions.append("c.type_line LIKE ?")
            params.append(f"%{filters['type']}%")

        if filters.get("text"):
            conditions.append("c.oracle_text LIKE ?")
            params.append(f"%{filters['text']}%")

        if filters.get("name"):
            conditions.append("c.name LIKE ?")
            params.append(f"%{filters['name']}%")

        sort_map = {
            "name": "c.name",
            "cmc": "c.cmc, c.name",
            "set-date": "MIN(s.released_at), c.name",
            "colors": "json_array_length(c.color_identity) DESC, c.name",
            "recent": "MAX(col.acquired_at) DESC, c.name",
        }
        order_by = sort_map.get(filters.get("sort", "name"), "c.name")
        limit = int(filters.get("limit", 25))

        where = " AND ".join(conditions)
        sql = f"""
            SELECT c.oracle_id, c.name, c.mana_cost, c.color_identity,
                   c.oracle_text, c.type_line, c.cmc,
                   MIN(s.released_at) AS first_printed,
                   MIN(s.set_name) AS first_set,
                   GROUP_CONCAT(DISTINCT s.set_name) AS all_sets,
                   COUNT(DISTINCT col.id) AS copies
            FROM cards c
            JOIN printings p ON p.oracle_id = c.oracle_id
            JOIN collection col ON col.printing_id = p.printing_id
            JOIN sets s ON s.set_code = p.set_code
            WHERE {where}
            GROUP BY c.oracle_id
            ORDER BY {order_by}
            LIMIT ?
        """
        params.append(limit)

        results = [dict(r) for r in self.conn.execute(sql, params).fetchall()]
        owned = owned_copies(self.conn, [r["oracle_id"] for r in results])
        for result in results:
            shown = shown_printing(self.conn, result["oracle_id"], owned[result["oracle_id"]])
            result.update(dict(shown))
        return results

    # ===== The builder page =====

    #: How many free copies the page offers for a category that is short.
    SUGGESTIONS_SHOWN = 3

    def build_view(self, deck_id: int) -> dict:
        """What the builder page draws: the commander, one line per card with where its
        copy stands, and each template category's count with free copies for a gap.

        A line that is ``short`` can be filled by copies on order (``ordered`` of
        them), then by free ones (``free``: all of them, each with its ``set_code`` and
        ``collector_number``, those of a printing in ``planned_printing_ids`` first),
        then by ones a deck, cube, binder or box holds; ``to_buy`` is what no owned copy can fill.  Its ``status`` is the
        first of those that applies: ``free``, ``order``, ``away`` (``place`` says
        which) or ``buy``; a line with nothing short is ``in``.  ``ordered_ids`` are the
        copies on order the deck holds, ``other_ids`` the held copies, up to the planned
        number, of a printing its plan does not name.  The commander is not
        a line.  Reading moves no copy."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        cards = self._deck_cards(deck_id)
        filed = self._filed(deck)
        commander_id = deck["commander_oracle_id"]
        wanted = set(cards) | ({commander_id} if commander_id else set())
        by_card, _ = _sorted_copies(
            self.conn,
            "p.oracle_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(wanted)),),
            lambda r: r["deck_id"] == deck_id,
            lambda r: {"zone": r["deck_zone"]})

        planned: dict[str, list] = {}
        for row in self.repo.get_expected_cards(deck_id):
            planned.setdefault(row["oracle_id"], []).append(row)

        has_plan = self.repo.has_plan(deck_id)
        lines = []
        for oracle_id, card in cards.items():
            if oracle_id == commander_id:
                continue
            copies = by_card.get(oracle_id) or _empty_copies()
            held = copies["held"]
            plan_rows = planned.get(oracle_id, [])
            # A card planned or held only in the sideboard is listed and not counted.
            quantity = card["quantity"]
            asked = quantity or card["planned"] or card["held"]
            on_order = len(copies["held_on_order"]) + len(copies["on_order"])
            short, to_buy = _short_and_to_buy(
                asked, len(held), on_order + len(copies["free"]) + len(copies["elsewhere"]))
            ordered = min(short, on_order)
            printing_ids = [row["printing_id"] for row in plan_rows]
            free = sorted(copies["free"], key=lambda c: c["printing_id"] not in printing_ids)
            line = {"oracle_id": oracle_id, "name": card["name"], "quantity": quantity,
                    "sideboard": not quantity, "category": self._category(card, filed),
                    "basic": card["name"] in self.BASIC_LAND_NAMES,
                    "land": _is_land(card["type_line"]),
                    "planned": card["planned"], "held": len(held),
                    "held_ids": [c["copy_id"] for c in held], "short": short,
                    "ordered": ordered, "to_buy": to_buy,
                    "off_plan": has_plan and len(held) > card["planned"],
                    "free": free, "planned_printing_ids": printing_ids,
                    "ordered_ids": [c["copy_id"] for c in copies["held_on_order"]],
                    # A copy past the plan's number fills nothing (plan_status).
                    "other_ids": [c["copy_id"] for c in held[:card["planned"]]
                                  if c["printing_id"] not in printing_ids],
                    "place": None, "status": "in"}
            if short:
                if free and short > ordered:
                    line["status"] = "free"
                elif ordered:
                    line["status"] = "order"
                elif copies["elsewhere"]:
                    line["status"], line["place"] = "away", self._place(copies["elsewhere"])
                else:
                    line["status"] = "buy"
            shown = plan_rows[0] if plan_rows else None
            own = held or copies["held_on_order"] or copies["free"]
            line["_shown"] = ((shown["printing_id"], shown["finish"]) if shown
                              else (own[0]["printing_id"], own[0]["finish"]) if own
                              else (card["printing_id"], "nonfoil"))
            lines.append(line)

        commander = None
        if commander_id:
            copies = by_card.get(commander_id) or _empty_copies()
            printing_id = deck["commander_printing_id"] or shown_printing(
                self.conn, commander_id,
                owned_copies(self.conn, [commander_id])[commander_id])["printing_id"]
            commander = {"oracle_id": commander_id, "assigned": bool(copies["held"]),
                         "_shown": (printing_id, copies["held"][0]["finish"]
                                    if copies["held"] else "nonfoil")}

        self._describe(lines + ([commander] if commander else []))

        categories = [
            {**c, "suggestions": []} for c in self._category_counts(deck, cards, filed)]
        if any(c["gap"] > 0 for c in categories):
            found = self._suggestions(deck, cards, filed)
            for c in categories:
                if c["gap"] > 0:
                    c["suggestions"] = found[c["name"]][:self.SUGGESTIONS_SHOWN]
        return {"deck": deck, "commander": commander,
                "color_identity": self._commander_colors(deck),
                "has_plan": has_plan, "lines": lines, "categories": categories}

    @staticmethod
    def _place(elsewhere: list[dict]) -> dict:
        """The one place to take a short line's copy from: a binder or box before a
        deck, and a cube, which gives none up, last."""
        def kind(holder):
            return "cube" if holder.get("cube_id") else holder["kind"]

        rank = {"binder": 0, "box": 0, "deck": 1, "cube": 2}
        copy = min(elsewhere, key=lambda c: (rank[kind(c["holder"])], c["copy_id"]))
        holder = copy["holder"]
        return {"kind": kind(holder), "copy_id": copy["copy_id"],
                "name": holder["cube_name"] if holder.get("cube_id") else holder["name"]}

    def _describe(self, rows: list[dict]) -> None:
        """Give each row with a ``_shown`` (printing, finish) what a card list draws:
        the card's facts, the printing's, and its prices in that finish."""
        shown = [row.pop("_shown") for row in rows]
        foil = "json_extract(j.value, '$[1]') IN ('foil', 'etched')"
        found = self.conn.execute(
            f"""SELECT j.key AS at, p.printing_id, c.name, c.type_line, c.mana_cost, c.cmc,
                       c.color_identity, c.oracle_text, p.set_code, s.set_name,
                       p.collector_number, p.rarity, p.image_uri, p.layout, p.artist, p.finishes,
                       p.border_color, p.frame_effects, p.full_art, p.promo,
                       {enrich_columns(foil)}
               FROM json_each(?) j
               JOIN printings p ON p.printing_id = json_extract(j.value, '$[0]')
               JOIN cards c ON c.oracle_id = p.oracle_id
               JOIN sets s ON s.set_code = p.set_code
               {' '.join(enrich_joins(foil))}""",
            (json.dumps(shown),),
        ).fetchall()
        for facts in found:
            row = rows[facts["at"]]
            row.update({k: facts[k] for k in facts.keys() if k != "at"})
            row["color_identity"] = _colors(row["color_identity"])

    def owned_by_name(self, deck_id: int, query: str) -> list[dict]:
        """Cards the caller owns whose name holds ``query``, each with a free copy's id
        where there is one, those first.  The deck's colours do not narrow them: the
        add says why it refuses one."""
        if not self.repo.get(deck_id):
            raise ValueError(f"Deck not found: {deck_id}")
        free = f"MIN(CASE WHEN {FREE_COPY_SQL} THEN col.id END)"
        rows = self.conn.execute(
            f"""SELECT c.oracle_id, c.name, c.type_line, c.mana_cost, c.color_identity,
                       {free} AS collection_id, MIN(col.id) AS any_copy
               FROM cards c
               JOIN printings p ON p.oracle_id = c.oracle_id
               JOIN collection col ON col.printing_id = p.printing_id
               WHERE c.name LIKE ? ESCAPE '\\' AND col.status = 'owned'
               GROUP BY c.oracle_id
               ORDER BY collection_id IS NULL, c.name
               LIMIT 6""",
            ("%" + re.sub(r"([\\%_])", r"\\\1", query) + "%",),
        ).fetchall()
        results = []
        for r in rows:
            card = dict(r)
            copy = card["collection_id"] or card["any_copy"]
            del card["any_copy"]
            card.update(self.conn.execute(
                "SELECT p.printing_id, p.image_uri FROM collection col"
                " JOIN printings p ON p.printing_id = col.printing_id WHERE col.id = ?",
                (copy,)).fetchone())
            card["color_identity"] = _colors(card["color_identity"])
            results.append(card)
        return results

    def cut(self, deck_id: int, oracle_id: str) -> int:
        """Take a card off the deck: its planned lines and the copies it holds, which
        are free again.  Returns how many copies were released."""
        if not self.repo.get(deck_id):
            raise ValueError(f"Deck not found: {deck_id}")
        held = [r["collection_id"] for r in self.conn.execute(
            """SELECT dc.collection_id FROM deck_cards dc
               JOIN printings p ON p.printing_id = dc.printing_id
               WHERE dc.deck_id = ? AND p.oracle_id = ? AND dc.collection_id IS NOT NULL""",
            (deck_id, oracle_id)).fetchall()]
        for zone in ("mainboard", "sideboard", "commander"):
            self.repo.remove_expected_cards_by_oracle(deck_id, oracle_id, zone)
        released = self.repo.remove_cards(deck_id, held)
        self.conn.execute(
            """DELETE FROM deck_cards WHERE deck_id = ? AND collection_id IS NULL
               AND printing_id IN (SELECT printing_id FROM printings WHERE oracle_id = ?)""",
            (deck_id, oracle_id))
        self.repo.update(deck_id, {})
        self.conn.commit()
        return released

    def set_basics(self, deck_id: int, counts: dict[str, int],
                   plan_shortfall: bool = False) -> dict[str, int]:
        """Make the deck's mainboard hold each named basic land ``counts`` times.

        Copies past the count are released; a higher count takes free copies, and
        what none can fill stays on the plan.  A constructed deck with no plan gets
        copies only, and the answer is how many of each it holds that came out short.

        With ``plan_shortfall`` (the deck page's split) every count named is applied,
        even one the deck already totals; only a constructed deck takes copies (surplus
        held ones are still released in every state); and a
        shortfall on a deck with no plan starts one: what it holds, plus what it lacks.
        Raises ``CardRefused`` when the deck would pass 100 cards."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        unknown = set(counts) - self.BASIC_LAND_NAMES
        if unknown or any(n < 0 for n in counts.values()):
            raise ValueError(f"Counts are of basic lands, none negative: {counts}")
        cards = self._deck_cards(deck_id)
        named = {name: self.conn.execute(
            "SELECT oracle_id FROM cards WHERE name = ?", (name,)).fetchone() for name in counts}
        total = bool(deck["commander_oracle_id"]) + sum(
            c["quantity"] for o, c in cards.items() if o != deck["commander_oracle_id"])
        unchanged = set()
        for name, n in counts.items():
            have = cards.get(named[name]["oracle_id"], {}).get("quantity", 0) if named[name] else 0
            total += n - have
            if n == have:
                unchanged.add(name)
        if deck["format"] == "commander" and total > DECK_SIZE:
            raise CardRefused(f"The deck would have {total} cards", "deck_full", count=total)

        plans = (deck["state_id"] != DECK_STATE_CONSTRUCTED
                 or self.repo.has_plan(deck_id))
        short = {}
        # A count left alone leaves that land's printings and copies as they are.
        for name, n in counts.items():
            if name in unchanged and not plan_shortfall:
                continue
            if not named[name]:
                if n:
                    raise ValueError(f"Card not found: {name}")
                continue
            oracle_id = named[name]["oracle_id"]
            held = [r["collection_id"] for r in self.conn.execute(
                """SELECT dc.collection_id FROM deck_cards dc
                   JOIN printings p ON p.printing_id = dc.printing_id
                   WHERE dc.deck_id = ? AND p.oracle_id = ? AND dc.zone = 'mainboard'
                     AND dc.collection_id IS NOT NULL ORDER BY dc.id""",
                (deck_id, oracle_id)).fetchall()]
            self.repo.remove_cards(deck_id, held[n:])
            takes = deck["state_id"] == DECK_STATE_CONSTRUCTED or not plan_shortfall
            free = [r["id"] for r in self._free_copies(name, max(0, n - len(held)))] if takes else []
            self.repo.add_cards(deck_id, free)
            if plans:
                self._plan_basic(deck_id, oracle_id, n)
            elif len(held[:n]) + len(free) < n:
                short[name] = len(held[:n]) + len(free)
        if plan_shortfall and short:
            self._plan_held(deck_id)
            for name in short:
                self._plan_basic(deck_id, named[name]["oracle_id"], counts[name])
        self.repo.update(deck_id, {})
        self.conn.commit()
        return short

    def _plan_held(self, deck_id: int) -> None:
        """Give a deck with no plan one that lists exactly the copies it holds."""
        held = self.conn.execute(
            """SELECT dc.printing_id, dc.zone, COUNT(*) AS quantity, MIN(col.finish) AS finish
               FROM deck_cards dc JOIN collection col ON col.id = dc.collection_id
               WHERE dc.deck_id = ? GROUP BY dc.printing_id, dc.zone""",
            (deck_id,)).fetchall()
        self.repo.set_expected_cards(deck_id, [dict(line) for line in held])

    def _plan_basic(self, deck_id: int, oracle_id: str, quantity: int) -> None:
        """Make the mainboard plan ``quantity`` of a basic land.

        Planned lines keep their printings: more goes on the first of them, fewer
        comes off the last.  With none yet, the line is in a printing the deck holds,
        else one the caller owns, else the newest."""
        planned = self.conn.execute(
            """SELECT e.id, e.quantity FROM deck_expected_cards e
               JOIN printings p ON p.printing_id = e.printing_id
               WHERE e.deck_id = ? AND p.oracle_id = ? AND e.zone = 'mainboard'
               ORDER BY e.id""",
            (deck_id, oracle_id)).fetchall()
        if planned:
            more = quantity - sum(line["quantity"] for line in planned)
            if more > 0:
                planned = [planned[0]]
            for line in reversed(planned):
                new = max(0, line["quantity"] + more)
                more -= new - line["quantity"]
                if new:
                    self.conn.execute("UPDATE deck_expected_cards SET quantity = ? WHERE id = ?",
                                      (new, line["id"]))
                else:
                    self.conn.execute("DELETE FROM deck_expected_cards WHERE id = ?", (line["id"],))
            return
        if not quantity:
            return
        held = {r["printing_id"] for r in self.conn.execute(
            """SELECT dc.printing_id FROM deck_cards dc
               JOIN printings p ON p.printing_id = dc.printing_id
               WHERE dc.deck_id = ? AND p.oracle_id = ?""",
            (deck_id, oracle_id))}
        pick = shown_printing(
            self.conn, oracle_id, held or owned_copies(self.conn, [oracle_id])[oracle_id])
        self.repo.add_expected_cards(deck_id, [pick["printing_id"]])
        self.conn.execute(
            "UPDATE deck_expected_cards SET quantity = ? WHERE deck_id = ?"
            " AND printing_id = ? AND zone = 'mainboard'",
            (quantity, deck_id, pick["printing_id"]))

    def _commander_colors(self, deck: dict) -> list[str] | None:
        """The commander's colour identity, which bounds the deck; None with no
        commander, and an empty list for a colourless one."""
        if not deck["commander_oracle_id"]:
            return None
        row = self.conn.execute(
            "SELECT color_identity FROM cards WHERE oracle_id = ?",
            (deck["commander_oracle_id"],),
        ).fetchone()
        return None if row is None else _colors(row["color_identity"])

    def _held_oracle_ids(self, deck_id: int) -> set[str]:
        return {c["oracle_id"] for c in self.repo.get_cards(deck_id) if c["id"] is not None}

    def _edhrec_rates(self, commander_oracle_id: str | None) -> dict[str, dict]:
        """EDHREC inclusion and synergy by card oracle_id, when the data is there."""
        rows = self.conn.execute(
            "SELECT card_oracle_id, inclusion_rate, synergy_score"
            " FROM edhrec_recommendations WHERE commander_oracle_id = ?",
            (commander_oracle_id,),
        ).fetchall()
        return {r["card_oracle_id"]: dict(r) for r in rows}

    def search_context(self, deck_id: int) -> dict:
        """What narrows a search for one commander deck: the commander's colour
        identity, the cards the deck holds, and EDHREC's figures for the commander."""
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        return {
            "color_identity": self._commander_colors(deck) or [],
            "held_oracle_ids": sorted(self._held_oracle_ids(deck_id)),
            "edhrec": self._edhrec_rates(deck["commander_oracle_id"]),
        }

    def sql_search(self, deck_id: int, where_clause: str) -> list[dict]:
        """Search owned cards using a raw SQL WHERE clause.

        Validates safety (no semicolons, no ATTACH/DETACH/PRAGMA).
        Filters by commander color identity, excludes cards already in deck,
        deduplicates by oracle_id (basics exempt), attaches role + EDHREC data.
        """
        if ";" in where_clause:
            raise ValueError("Semicolons are not allowed in WHERE clauses.")
        if re.search(r"\b(ATTACH|DETACH|PRAGMA)\b", where_clause, re.IGNORECASE):
            raise ValueError("Only read-only WHERE clauses are allowed.")

        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")

        cmd_colors = self._commander_colors(deck)

        # Cards already in deck
        in_deck_oracle = self._held_oracle_ids(deck_id)

        edhrec_map = self._edhrec_rates(deck["commander_oracle_id"])

        sql = f"""SELECT col.id, col.printing_id, col.finish, col.condition,
                         p.set_code, p.collector_number, p.rarity, p.image_uri,
                         p.frame_effects, p.border_color, p.full_art, p.promo, p.promo_types,
                         c.name, c.type_line, c.mana_cost, c.cmc,
                         c.color_identity, c.oracle_id, c.oracle_text
                  FROM collection col
                  JOIN printings p ON col.printing_id = p.printing_id
                  JOIN cards c ON p.oracle_id = c.oracle_id
                  WHERE col.status = 'owned'
                    AND ({where_clause})
                  ORDER BY c.cmc, c.name
                  LIMIT 200"""

        rows = self.conn.execute(sql).fetchall()

        results = []
        seen_oracle = set()
        for r in rows:
            card = dict(r)
            oid = card["oracle_id"]
            is_basic = card.get("name", "") in self.BASIC_LAND_NAMES

            if oid in in_deck_oracle and not is_basic:
                continue
            if oid in seen_oracle and not is_basic:
                continue

            card_ci = json.loads(card["color_identity"]) if isinstance(card["color_identity"], str) and card["color_identity"] else []
            if cmd_colors is not None and not set(card_ci) <= set(cmd_colors):
                continue

            card["roles"] = self.classifier.classify(card)
            erec = edhrec_map.get(oid)
            if erec:
                card["edhrec_rate"] = erec.get("inclusion_rate")
                card["edhrec_synergy"] = erec.get("synergy_score")

            seen_oracle.add(oid)
            results.append(card)
            if len(results) >= 50:
                break

        return results

    def add_basics(self, deck_id: int, counts: dict[str, int]) -> dict:
        """Add basic lands to a deck.

        counts: {"Plains": N, "Island": N, ...}
        Returns summary of what was added.
        """
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")
        if "Lands" not in {sp["name"] for sp in json.loads(deck.get("sub_plans") or "[]")}:
            raise ValueError("Deck has no Lands category; add one as a sub-plan first")

        preferred_set = deck.get("origin_set_code")
        existing = {r["collection_id"] for r in self.conn.execute(
            "SELECT collection_id FROM deck_cards WHERE deck_id = ? AND collection_id IS NOT NULL",
            (deck_id,)).fetchall()}

        results = {}
        total_added = 0

        for name, count in counts.items():
            rows = self.conn.execute(f"""
                SELECT col.id, p.set_code, p.full_art
                FROM collection col
                JOIN printings p ON col.printing_id = p.printing_id
                JOIN cards c ON p.oracle_id = c.oracle_id
                LEFT JOIN deck_cards dc ON dc.collection_id = col.id
                WHERE c.name = ? AND col.status = 'owned'
                  AND dc.id IS NULL AND {NOT_CUBE_HELD_SQL}
                ORDER BY
                  p.full_art DESC,
                  CASE WHEN p.set_code = ? THEN 0 ELSE 1 END,
                  col.id
            """, (name, preferred_set)).fetchall()

            added = 0
            full_art_count = 0
            for row in rows:
                if added >= count:
                    break
                if row["id"] in existing:
                    continue
                try:
                    self.add_card(deck_id, row["id"], ["Lands"])
                    existing.add(row["id"])
                    added += 1
                    if row["full_art"]:
                        full_art_count += 1
                except CardRefused as e:
                    if e.refusal["kind"] == "deck_full":
                        break
                except ValueError:
                    continue

            total_added += added
            results[name] = {"requested": count, "added": added,
                             "full_art": full_art_count}

        card_count = self.conn.execute(
            "SELECT COUNT(*) FROM deck_cards WHERE deck_id = ?", (deck_id,)
        ).fetchone()[0]

        return {"basics": results, "total_added": total_added,
                "deck_card_count": card_count}

    def bling_upgrade(self, deck_id: int, dry_run: bool = False) -> dict:
        """Upgrade deck cards to blingiest printings owned.

        Returns list of swaps (applied unless dry_run=True).
        """
        deck_cards = self.conn.execute("""
            SELECT col.id as collection_id, dc.printing_id, col.finish,
                   c.oracle_id, c.name,
                   p.frame_effects, p.promo_types, p.border_color,
                   p.full_art, p.promo, p.set_code, p.collector_number
            FROM deck_cards dc
            JOIN printings p ON dc.printing_id = p.printing_id
            JOIN cards c ON p.oracle_id = c.oracle_id
            LEFT JOIN collection col ON dc.collection_id = col.id
            WHERE dc.deck_id = ?
        """, (deck_id,)).fetchall()

        if not deck_cards:
            return {"swaps": [], "applied": False}

        deck = self.repo.get(deck_id)
        sub_plans = json.loads(deck["sub_plans"]) if deck and deck.get("sub_plans") else []

        def _bling_score(row):
            frame_effects = json.loads(row["frame_effects"]) if row["frame_effects"] else []
            promo_types = json.loads(row["promo_types"]) if row["promo_types"] else []
            score = 0
            if row["border_color"] == "borderless":
                score += 100
            if row["full_art"]:
                score += 80
            if "showcase" in frame_effects:
                score += 60
            if "extendedart" in frame_effects:
                score += 40
            if "serialized" in promo_types:
                score += 200
            if "doublerainbow" in promo_types:
                score += 150
            if row["finish"] == "foil":
                score += 20
            if row["promo"]:
                score += 10
            return score

        def _bling_tags(row):
            tags = []
            frame_effects = json.loads(row["frame_effects"]) if row["frame_effects"] else []
            promo_types = json.loads(row["promo_types"]) if row["promo_types"] else []
            if row["border_color"] == "borderless":
                tags.append("Borderless")
            if row["full_art"]:
                tags.append("Full Art")
            if "showcase" in frame_effects:
                tags.append("Showcase")
            if "extendedart" in frame_effects:
                tags.append("Extended Art")
            if "serialized" in promo_types:
                tags.append("Serialized")
            if "doublerainbow" in promo_types:
                tags.append("Double Rainbow")
            if row["finish"] == "foil":
                tags.append("Foil")
            if row["promo"]:
                tags.append("Promo")
            return tags

        swaps = []
        claimed_ids = {card["collection_id"] for card in deck_cards}

        for card in deck_cards:
            current_score = _bling_score(card)
            oracle_id = card["oracle_id"]

            candidates = self.conn.execute(f"""
                SELECT col.id as collection_id, col.printing_id, col.finish,
                       p.frame_effects, p.promo_types, p.border_color,
                       p.full_art, p.promo, p.set_code, p.collector_number
                FROM collection col
                JOIN printings p ON col.printing_id = p.printing_id
                LEFT JOIN deck_cards dc2 ON dc2.collection_id = col.id
                WHERE p.oracle_id = ? AND col.status = 'owned'
                  AND col.id != ?
                  AND dc2.id IS NULL AND {NOT_CUBE_HELD_SQL} AND col.binder_id IS NULL
                  AND col.box_id IS NULL
            """, (oracle_id, card["collection_id"])).fetchall()

            candidates = [c for c in candidates if c["collection_id"] not in claimed_ids]
            if not candidates:
                continue

            best = max(candidates, key=lambda r: (_bling_score(r), r["collection_id"]))
            best_score = _bling_score(best)

            if best_score > current_score:
                claimed_ids.add(best["collection_id"])
                claimed_ids.discard(card["collection_id"])
                swaps.append({
                    "name": card["name"],
                    "old_id": card["collection_id"],
                    "new_id": best["collection_id"],
                    "old_set": f"{card['set_code']}/{card['collector_number']}",
                    "new_set": f"{best['set_code']}/{best['collector_number']}",
                    "old_score": current_score,
                    "new_score": best_score,
                    "old_finish": card["finish"],
                    "new_finish": best["finish"],
                    "bling_tags": _bling_tags(best),
                })

        if not swaps or dry_run:
            return {"swaps": swaps, "applied": False}

        # Apply swaps — update deck_cards to point to new collection entry
        for s in swaps:
            # Get printing_id for the new card
            new_printing = self.conn.execute(
                "SELECT printing_id FROM collection WHERE id = ?", (s["new_id"],)
            ).fetchone()
            self.conn.execute(
                "UPDATE deck_cards SET collection_id = ?, printing_id = ? "
                "WHERE deck_id = ? AND collection_id = ?",
                (s["new_id"], new_printing["printing_id"], deck_id, s["old_id"]))
            for sp in sub_plans:
                cards = sp.get("cards", [])
                if s["old_id"] in cards:
                    cards[cards.index(s["old_id"])] = s["new_id"]

        if sub_plans:
            self.conn.execute(
                "UPDATE decks SET sub_plans = ? WHERE id = ?",
                (json.dumps(sub_plans), deck_id))

        touch_containers(self.conn, now_iso(), decks=[deck_id])
        self.conn.commit()
        return {"swaps": swaps, "applied": True}

    def mana_analysis(self, deck_id: int) -> dict:
        """Analyze mana requirements for a commander deck.

        Returns pip counts, color weights, mana curve, and land recommendations.
        """
        deck = self.repo.get(deck_id)
        if not deck:
            raise ValueError(f"Deck not found: {deck_id}")

        # Commander color identity
        cmd_ci = []
        cmd_cmc = 0
        if deck["commander_oracle_id"]:
            row = self.conn.execute(
                "SELECT color_identity, cmc FROM cards WHERE oracle_id = ?",
                (deck["commander_oracle_id"],),
            ).fetchone()
            if row:
                cmd_ci = json.loads(row["color_identity"]) if isinstance(row["color_identity"], str) else row["color_identity"]
                cmd_cmc = int(row["cmc"] or 0)

        cards = self._get_cards_with_text(deck_id)

        color_symbols = {"W": "White", "U": "Blue", "B": "Black", "R": "Red", "G": "Green"}
        pip_counts = {c: 0 for c in color_symbols}
        generic_total = 0
        spell_count = 0
        land_count = 0
        nonbasic_count = 0
        curve = {}

        for card in cards:
            quantity = card["quantity"]
            if _is_land(card["type_line"]):
                land_count += quantity
                if card["name"] not in self.BASIC_LAND_NAMES:
                    nonbasic_count += quantity
                continue

            spell_count += quantity
            mana_cost = card["mana_cost"] or ""
            cmc = int(card["cmc"] or 0)
            bucket = min(cmc, 7)
            curve[bucket] = curve.get(bucket, 0) + quantity

            symbols = re.findall(r"\{([^}]+)\}", mana_cost)
            for sym in symbols:
                if sym in color_symbols:
                    pip_counts[sym] += quantity
                elif "/" in sym:
                    for part in sym.split("/"):
                        if part in color_symbols:
                            pip_counts[part] += quantity
                elif sym == "X":
                    pass
                elif sym.isdigit():
                    generic_total += int(sym) * quantity

        total_colored_pips = sum(pip_counts.values())
        active_colors = {c: n for c, n in pip_counts.items() if n > 0}

        # Typical curve for comparison
        typical_curve = {0: 2, 1: 8, 2: 16, 3: 15, 4: 10, 5: 6, 6: 3, 7: 2}
        typical_total = sum(typical_curve.values())

        scaled_typical = {}
        for cmc_val in range(8):
            scaled_typical[cmc_val] = round(
                typical_curve.get(cmc_val, 0) * spell_count / typical_total
            ) if spell_count else 0

        avg_cmc = sum(cmc * count for cmc, count in curve.items()) / spell_count if spell_count else 0

        # Warnings
        warnings = []
        if avg_cmc > 3.5:
            warnings.append("HIGH avg CMC (>3.5) — deck may be too slow")
        elif avg_cmc < 2.0:
            warnings.append("VERY LOW avg CMC (<2.0) — may run out of gas")
        low_drops = curve.get(1, 0) + curve.get(2, 0)
        if spell_count and low_drops < spell_count * 0.3:
            warnings.append(f"Few 1-2 drops ({low_drops}/{spell_count})")
        high_drops = sum(curve.get(c, 0) for c in range(6, 8))
        if spell_count and high_drops > spell_count * 0.15:
            warnings.append(f"Heavy top end ({high_drops} cards at CMC 6+)")

        # Land recommendations
        recommended_lands = 38
        basics_split = {}
        if active_colors:
            nonbasic_estimate = min(nonbasic_count, recommended_lands // 3)
            basics_budget = recommended_lands - nonbasic_estimate
            for color, count in sorted(active_colors.items(), key=lambda x: -x[1]):
                weight = count / total_colored_pips if total_colored_pips else 0
                basics_split[BASIC_BY_COLOR[color]] = {
                    "count": round(basics_budget * weight),
                    "weight": weight,
                }

        return {
            "deck_name": deck.get("name"),
            "commander_cmc": cmd_cmc,
            "commander_colors": cmd_ci,
            "spell_count": spell_count,
            "land_count": land_count,
            "pip_counts": {c: {"count": n, "name": color_symbols[c],
                               "pct": n / total_colored_pips if total_colored_pips else 0}
                           for c, n in pip_counts.items() if n > 0 or c in cmd_ci},
            "total_colored_pips": total_colored_pips,
            "generic_total": generic_total,
            "avg_cmc": avg_cmc,
            "curve": curve,
            "typical_curve": scaled_typical,
            "warnings": warnings,
            "recommended_lands": recommended_lands,
            "lands_to_add": max(0, recommended_lands - land_count),
            "basics_split": basics_split,
        }
