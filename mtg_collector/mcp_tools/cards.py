"""Card search and card detail tools."""

from __future__ import annotations

from mtg_collector.access import sharing_enabled
from mtg_collector.db.card_rules import card_rules
from mtg_collector.db.models import (
    CollectionRepository,
    PrintingRepository,
)
from mtg_collector.mcp_server import (
    _STRING,
    MAX_CARD_BATCH,
    Refusal,
    ToolSpec,
    _cards,
    _object,
    _Tenant,
)
from mtg_collector.search.keywords import offered_keywords
from mtg_collector.services import friends_cards

_SEARCH_EXAMPLES = (
    "t:creature c:g mv<=3 (green creatures with mana value 3 or less)",
    'o:"draw a card" r>=rare (rare or better cards that draw a card)',
)
_RULES_FIELDS = (
    "oracle_text; power, toughness, loyalty and defense of the front face and face1_power, "
    "face1_toughness, face1_loyalty and face1_defense of the back face (each absent when "
    "that face has none); faces, for a card that prints two spells on one face (an "
    "adventure, omen, prepared spell or split card): the name, mana_cost, type_line and "
    "oracle_text of each; keywords; and "
    "min_rarity (the lowest rarity of any printing of the card, common < uncommon < rare "
    "< mythic; special or bonus only when it has no other)"
)
_FLAVOR_FIELD = "flavor_text (the printing's flavor text, null when it has none)"
_FRIENDS_FIELD = (
    "the friends who let you see their cards and have this card, in any printing, finish or "
    "condition, each with id, name, count and free (owned, not listed, in no deck, cube, "
    "binder or box). Absent when none has it or sharing is off; a friend whose cards are "
    "still being copied is left out."
)


def _search_description() -> str:
    entries = offered_keywords()
    operators = dict.fromkeys(op for e in entries for op in e["operators"])
    lines = [
        "Search the caller's card collection with Scryfall-style query syntax. Bare words "
        "search the card name. Without status:, only owned and ordered cards match; "
        "is:unowned also searches cards not in the collection; is:owned keeps to owned and "
        "ordered ones.",
        "",
        f"Operators: {' '.join(operators)}",
        "",
        "Terms:",
    ]
    for e in entries:
        lines.append(
            f"- {e['canonical']} ({', '.join(e['aliases'])}; {' '.join(e['operators'])}): "
            f"{e['help']}"
        )
    lines += ["", "Examples:", *(f"- {example}" for example in _SEARCH_EXAMPLES)]
    lines += ["", "Call query_help for the vocabulary as data."]
    lines += [
        "",
        "A row counts every copy of one printing, finish, condition and status. Its "
        "deck_id, deck_name, deck_zone, binder_id, binder_name, box_id, box_name, cube_id and cube_name "
        "appear only when they hold for every copy in the row, so a row without them may "
        "still hold placed "
        "copies: is:unassigned counts the free ones (held by no deck or cube, in no binder or box), and get_card lists each copy's deck and cube.",
        "order_id, order_seller, order_number, order_date and purchase_price appear only when "
        "every copy in the row came from the same order; a mixed location's places name the "
        "orders still in the mail.",
        "A row's location is the deck, cube, binder, box or order (while in the mail) that "
        "holds its copies, as {kind, id, name}: kind unassigned when nothing holds them, "
        "mixed when they are not all in one place, and null when there is no copy. A mixed "
        "location also has places: one {kind, id, name, count} per place, count being how "
        "many of the row's copies it holds, largest first. Its status is mixed when the "
        "copies' statuses differ.",
    ]
    if sharing_enabled():
        lines += [
            "",
            "include:friends and friend: search the caller's cards and their friends' alone. A "
            "row a friend holds (with those words, or in any result that lists cards the caller "
            "does not own) has friends: one {name, count, free} per friend, count being their "
            "copies of the printing and free those in no deck, cube, binder or box and not listed. "
            "A row with owned false and friends is a card only friends have; the caller cannot "
            "edit it or put it in a deck.",
        ]
    lines += ["", f"Each result also carries the card's rules fields: {_RULES_FIELDS}."]
    lines += [f"It carries {_FLAVOR_FIELD} too."]
    return "\n".join(lines)


def _search_cards(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import collection_list

    params = {key: [str(args[key])] for key in ("q", "cursor", "limit") if key in args}
    opened = []

    def get_conn():
        opened.append(tenant.database())
        return opened[-1]

    try:
        found = collection_list(get_conn, params, tenant.tenant_id)
        if found.status == 200:
            rows = found.obj["rows"]
            # Added here, not in collection_list: the web payload carries only flavor_text.
            rules = card_rules(
                get_conn(), dict.fromkeys(row["printing_id"] for row in rows))
            rows = [{**row, **rules[row["printing_id"]]} for row in rows]
    finally:
        for conn in opened:
            conn.close()
    if found.status == 400:
        position = found.obj.get("position")
        where = "" if position is None else f" (position {position})"
        raise Refusal(f"{found.obj['error']}{where}")
    if found.status != 200:
        raise RuntimeError(f"collection search answered {found.status}: {found.obj}")
    return {"results": rows, "next_cursor": found.obj["next_cursor"]}


def _query_help(tenant: _Tenant, args: dict) -> dict:
    return {"terms": offered_keywords()}


def _get_card(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.card_reads import card_detail

    with tenant.transaction() as conn:
        printing_id = args.get("printing_id")
        if printing_id is None:
            printing = PrintingRepository(conn).get_by_set_cn(
                args["set"].lower(), args["collector_number"])
            printing_id = None if printing is None else printing.printing_id
        card = None if printing_id is None else card_detail(conn, printing_id)
        if card is None:
            raise Refusal("card not found")
        card = {**card, "copies": CollectionRepository(conn).copies_of(printing_id)}
        friends_cards.mark(conn, tenant.tenant_id, [card])
        return card


def _check_get_card(args: dict) -> str | None:
    """One way of naming the card. Kept out of the schema: a tool schema cannot
    carry a top-level oneOf."""
    by_number = {"set", "collector_number"} & set(args)
    if "printing_id" in args and not by_number:
        return None
    if "printing_id" not in args and len(by_number) == 2:
        return None
    return "give either printing_id, or set and collector_number"


def _prepare_get_cards(args: dict) -> dict:
    """Drop repeated ids, then hold what is left to the batch limit."""
    ids = args.get("ids")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return args  # the schema says what is wrong
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_CARD_BATCH:
        raise Refusal(f"get_cards takes at most {MAX_CARD_BATCH} ids; got {len(ids)}")
    return {**args, "ids": ids}


def _get_cards(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return _cards(conn, args["ids"])


TOOLS = (
    ToolSpec(
        "search_cards", _search_description(),
        _object(
            {"q": _STRING, "cursor": _STRING, "limit": {"type": "integer"}}, ("q",)),
        _search_cards),
    ToolSpec(
        "get_card",
        "One printing's card data and prices, named either by printing_id or by set and "
        f"collector_number together. The card's rules fields are {_RULES_FIELDS}. It carries "
        f"{_FLAVOR_FIELD}. Also "
        "copies: the caller's copies of this printing, each with copy_id, finish, "
        "condition, status, purchase_price, deck_id and deck_name (null when on no deck), binder_id and "
        "binder_name (null when in no binder), box_id and box_name (null when in no box), "
        "cube_id and cube_name (null when no cube "
        "holds it), reserved (true when a constructed deck or a cube holds it), landed_at "
        "(when it first became owned; null while on order) and source (the order or import "
        "batch it came from, as {kind: order|batch, id, name}; null when neither). "
        f"friends: {_FRIENDS_FIELD}",
        _object({"printing_id": _STRING, "set": _STRING, "collector_number": _STRING}),
        _get_card,
        check=_check_get_card),
    ToolSpec(
        "query_help", "Every search_cards term with its aliases, operators and help.",
        _object(), _query_help),
    ToolSpec(
        "get_cards",
        "Many cards at once: each entry is get_card's card object for that "
        "printing_id, without copies, keyed by the id as given; ids that are not cards are listed under "
        f"missing. At most {MAX_CARD_BATCH} ids per call. Use it instead of get_card "
        "whenever more than a few cards are needed.",
        _object(
            {"ids": {"type": "array", "items": _STRING, "maxItems": MAX_CARD_BATCH}},
            ("ids",)),
        _get_cards, _prepare_get_cards),
)
