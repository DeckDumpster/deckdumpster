"""Deck building tools: commander and Jumpstart."""

from __future__ import annotations

import contextlib

from mtg_collector.db.models import DeckRepository
from mtg_collector.mcp_server import (
    _DECK_ID,
    _ID,
    _STRING,
    _STRING_LIST,
    Refusal,
    ToolSpec,
    _deck_view,
    _object,
    _require_deck,
    _Tenant,
)
from mtg_collector.services import friends_cards

_BASIC_COUNT = {"type": "integer", "minimum": 0, "maximum": 1000}
_BASIC_NAMES = ("plains", "island", "swamp", "mountain", "forest", "wastes")


@contextlib.contextmanager
def _deck_builder(tenant: _Tenant):
    """The commander deck service; its refusals are the tool's."""
    from mtg_collector.services.deck_builder import CardRefused, DeckBuilderService

    with tenant.transaction() as conn:
        try:
            yield DeckBuilderService(conn)
        except CardRefused as e:
            raise Refusal(str(e), {"error": str(e), "refusal": e.refusal}) from None
        except ValueError as e:
            raise Refusal(str(e)) from None


def _find_commanders(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return {"commanders": svc.find_commanders(args["q"])}


def _browse_commanders(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return {"commanders": svc.browse_commanders(args)}


def _start_commander_deck(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return svc.create_deck(
            args["commander_oracle_id"], args.get("name"), args.get("commander_printing_id"),
            args.get("state", "idea"), args.get("start", "empty"))


def _get_commander_deck(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        deck_id = int(args["id"])
        context = svc.search_context(deck_id)
        deck = svc.repo.get(deck_id)
        if deck["format"] == "commander":
            context.update(svc.deck_read(deck_id))
            # The builder page's lines that say it: the commander and all but basic lands.
            commander = deck["commander_oracle_id"]
            lines = [c for c in context["cards"] if c["name"] not in svc.BASIC_LAND_NAMES]
            held = friends_cards.holders(
                svc.conn, tenant.tenant_id,
                [c["oracle_id"] for c in lines] + ([commander] if commander else []))
            for c in lines:
                c["friends"] = held.get(c["oracle_id"], [])
            context["commander_friends"] = held.get(commander, [])
        return context


def _set_card_category(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return svc.set_category(int(args["id"]), args["oracle_id"], args.get("category"))


def _save_deck_plan(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_builder(tenant) as svc:
        _require_deck(svc.repo, deck_id)
        if "plan" in args:
            svc.save_plan(deck_id, args["plan"])
        if "sub_plans" in args:
            svc.save_sub_plans(deck_id, args["sub_plans"])
        return {"ok": True}


def _add_commander_card(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        if "printing_id" in args:
            return svc.add_planned(int(args["id"]), args["printing_id"], args.get("categories"))
        return svc.add_card(int(args["id"]), int(args["collection_id"]), args.get("categories"))


def _one_card_named(args: dict) -> str | None:
    if ("collection_id" in args) == ("printing_id" in args):
        return "give collection_id (a copy) or printing_id (the plan, no copy), not both"
    return None


def _add_basic_lands(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.deck_builder import parse_basic_counts

    with _deck_builder(tenant) as svc:
        return svc.add_basics(int(args["id"]), parse_basic_counts(args))


def _set_basic_lands(tenant: _Tenant, args: dict) -> dict:
    counts = {name.title(): int(args[name]) for name in _BASIC_NAMES if name in args}
    if not counts:
        raise Refusal("Specify at least one basic land count")
    with _deck_builder(tenant) as svc:
        return {"ok": True,
                "short": svc.set_basics(int(args["id"]), counts, plan_shortfall=True)}


def _bling_deck(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_builder(tenant) as svc:
        _require_deck(svc.repo, deck_id)
        return svc.bling_upgrade(deck_id, dry_run=args.get("dry_run", False))


def _analyze_mana(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return svc.mana_analysis(int(args["id"]))


def _find_cards_by_name(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.card_lookup import cards_by_name

    name = args["name"].strip()
    if not name:
        raise Refusal("name is required")
    with tenant.transaction() as conn:
        return {"cards": cards_by_name(conn, name)}


def _find_jumpstart_cards(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.jumpstart import find_cards

    with tenant.transaction() as conn:
        return {"cards": find_cards(conn, args)}


def _find_printings_by_name(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.jumpstart import printings_by_name

    with tenant.transaction() as conn:
        return {"printings": printings_by_name(conn, args["names"])}


def _insert_jumpstart_deck(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.jumpstart import JumpstartRefused, insert_deck

    with tenant.transaction() as conn:
        try:
            return insert_deck(conn, args)
        except JumpstartRefused as e:
            raise Refusal(str(e)) from None


def _remove_planned_cards(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        removed = repo.remove_expected_cards(deck_id, args["printing_ids"])
        return {"removed": removed, **_deck_view(repo, deck_id)}


TOOLS = (
    ToolSpec(
        "find_commanders",
        "Autocomplete the caller's owned legendary creatures (and cards that can be a "
        "commander) by part of a name, at most 20, one per card; under two characters "
        "finds none.",
        _object({"q": _STRING}, ("q",)), _find_commanders),
    ToolSpec(
        "browse_commanders",
        "Browse owned commanders with filters. colors is an exact color identity (WUB); "
        "set_before and set_after are years; sort is name (default), cmc, set-date or "
        "colors; limit defaults to 25.",
        _object({
            "colors": _STRING,
            "colors_min": {"type": "integer"},
            "colors_max": {"type": "integer"},
            "cmc_max": {"type": "integer"},
            "set_before": {"type": "integer"},
            "set_after": {"type": "integer"},
            "type": _STRING,
            "text": _STRING,
            "name": _STRING,
            "sort": {**_STRING, "enum": ["name", "cmc", "set-date", "colors"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
        }),
        _browse_commanders),
    ToolSpec(
        "start_commander_deck",
        "Create a Commander deck for a commander (oracle_id, see find_commanders), with the "
        "Command Zone template categories. name defaults to the commander's; state is idea "
        "(default), ready or constructed; start is empty (default) or collection, which "
        "fills it with free owned copies up to each category's target, 38 lands and 100 "
        "cards at most.",
        _object({"commander_oracle_id": _STRING, "name": _STRING,
                 "commander_printing_id": _STRING,
                 "state": {**_STRING, "enum": ["idea", "ready", "constructed"]},
                 "start": {**_STRING, "enum": ["empty", "collection"]}},
                ("commander_oracle_id",)),
        _start_commander_deck),
    ToolSpec(
        "get_commander_deck",
        "What narrows a card search for a commander deck: color_identity (the "
        "commander's), held_oracle_ids (the cards the deck holds) and edhrec "
        "(inclusion_rate and synergy_score by oracle_id, when the data exists). For a "
        "commander deck also categories (each with count, target, gap and, when short, "
        "suggestions: free copies that could fill it) and cards (each planned or held "
        "card with its one category). Each of those cards but a basic land carries friends, "
        "and commander_friends is the commander's: the friends who have that card in any "
        "printing, each with id, name, count and free; empty when none or sharing is off.",
        _DECK_ID, _get_commander_deck),
    ToolSpec(
        "set_card_category",
        "Put a card a commander deck plans or holds (oracle_id) in one template category; "
        "without category, clear it back to the category its rules text gives. Returns the "
        "card's category and the deck's category counts.",
        _object({"id": _ID, "oracle_id": _STRING, "category": _STRING}, ("id", "oracle_id")),
        _set_card_category),
    ToolSpec(
        "save_deck_plan",
        "Save a commander deck's plan text and its sub-plan categories (each with name, "
        "target and optionally search_hint). Sub-plans given replace the earlier ones; "
        "the template categories stay.",
        _object({
            "id": _ID,
            "plan": _STRING,
            "sub_plans": {"type": "array", "items": _object(
                {"name": _STRING, "target": {"type": "integer"}, "search_hint": _STRING},
                ("name", "target"))},
        }, ("id",)),
        _save_deck_plan),
    ToolSpec(
        "add_commander_card",
        "Put one copy (collection_id: a copy_id from get_card) in a commander deck, or with "
        "printing_id instead put a card on its plan without a copy, and file it under "
        "categories, template roles or sub-plan names. Refused for a second copy of a "
        "card (basic lands exempt), a card outside the commander's color identity or a "
        "101st card, each with structured refusal.kind (second_copy, outside_colors, "
        "deck_full); also for a copy already placed or an unknown category. Returns the "
        "card's roles, the deck's card count and its audit.",
        _object({"id": _ID, "collection_id": _ID, "printing_id": _STRING,
                 "categories": _STRING_LIST}, ("id",)),
        _add_commander_card, check=_one_card_named),
    ToolSpec(
        "add_basic_lands",
        "Fill a deck with owned basic lands that no deck or cube holds, full art first, "
        "under the Lands category. Returns how many of each were added.",
        _object({"id": _ID, **{name: _BASIC_COUNT for name in
                               ("plains", "island", "swamp", "mountain", "forest")}},
                ("id",)),
        _add_basic_lands),
    ToolSpec(
        "set_basic_lands",
        "Make a deck's mainboard hold exactly this many of each basic land named; a basic "
        "not named is left as it is. Copies a deck holds past the count are released. A "
        "constructed deck takes free owned copies for more; any other deck takes none. "
        "A shortfall stays on the plan as cards to buy.",
        _object({"id": _ID, **{name: _BASIC_COUNT for name in _BASIC_NAMES}}, ("id",)),
        _set_basic_lands),
    ToolSpec(
        "bling_deck",
        "Swap each card in a deck for the blingiest free owned printing of the same "
        "card (borderless, full art, showcase, extended art, serialized, foil, promo). "
        "dry_run lists the swaps without making them.",
        _object({"id": _ID, "dry_run": {"type": "boolean"}}, ("id",)), _bling_deck),
    ToolSpec(
        "analyze_mana",
        "A commander deck's colored pip counts and weights, mana curve, warnings, "
        "recommended land count and basic land split.",
        _DECK_ID, _analyze_mana),
    ToolSpec(
        "find_cards_by_name",
        "Card rules by name: the card called name (oracle or printing name), else every "
        "card whose name contains it, owned or not, each with a preferred printing.",
        _object({"name": _STRING}, ("name",)), _find_cards_by_name),
    ToolSpec(
        "find_jumpstart_cards",
        "One row per card matching a Jumpstart slot: mana value, color (exactly one), "
        "rarity of the printing, card type, and a theme word matched in rules text, type "
        "line or name. owned keeps to the collection. limit defaults to 50.",
        _object({
            "cmc": {"type": "number"},
            "mv_min": {"type": "number"},
            "mv_max": {"type": "number"},
            "color": _STRING,
            "rarity": _STRING,
            "type": _STRING,
            "theme": _STRING,
            "owned": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
        }),
        _find_jumpstart_cards),
    ToolSpec(
        "find_printings_by_name",
        "Each card name's set_code and collector_number, an owned printing first; names "
        "that match no card are left out.",
        _object({"names": _STRING_LIST}, ("names",)), _find_printings_by_name),
    ToolSpec(
        "insert_jumpstart_deck",
        "Create an idea Jumpstart deck named '<theme> (Jumpstart)' planning the named "
        "cards, one Thriving land and basics for color (W, U, B, R, G, C for no lands, "
        "or a pair such as WU). A Thriving land the collection lacks is added to it. "
        "Refused when the deck name is taken or a card has no printing.",
        _object({
            "color": _STRING,
            "theme": _STRING,
            "description": _STRING,
            "cards": _STRING_LIST,
            "basics": {"type": "integer", "minimum": 0, "maximum": 1000},
        }, ("color", "theme", "cards")),
        _insert_jumpstart_deck),
    ToolSpec(
        "remove_planned_cards",
        "Drop printings from an idea deck's planned cards (get_deck lists them). Held "
        "copies are untouched. Returns removed, the number of planned lines dropped, "
        "and what get_deck returns without the card objects.",
        _object({"id": _ID, "printing_ids": _STRING_LIST}, ("id", "printing_ids")),
        _remove_planned_cards),
)
