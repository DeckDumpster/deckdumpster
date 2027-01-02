"""Deck and deck group tools."""

from __future__ import annotations

import contextlib

from mtg_collector.db.models import (
    DeckGroupRepository,
    DeckRepository,
    PrintingRepository,
    line_move_problem,
)
from mtg_collector.mcp_digest import (
    DIGEST_CARD_FIELDS,
    lines_digest,
)
from mtg_collector.mcp_server import (
    _DECK_ID,
    _ID,
    _NULLABLE_STRING,
    _STRING,
    ZONES,
    Refusal,
    ToolSpec,
    _cards,
    _deck_view,
    _object,
    _patch,
    _refuse_unknown_keys,
    _require_deck,
    _Tenant,
)
from mtg_collector.services.deck_text import play_deck

#: The tool's ``decks`` values, and the repository's name for each.
_GROUP_DELETE_MODES = {"ungroup": "ungroup", "delete": "delete_decks"}


def _list_decks(tenant: _Tenant, args: dict) -> dict:
    group = args.get("group")
    with tenant.transaction() as conn:
        decks = DeckRepository(conn).list_all(args.get("q"))
    if group is not None:
        decks = [d for d in decks if d["deck_group"] == group]
    return {"decks": decks}


def _deck_document(conn, deck_id: int) -> dict:
    """The deck view with every line's card and the digest of the two."""
    view = _deck_view(DeckRepository(conn), deck_id)
    ids = list(dict.fromkeys(line["printing_id"] for line in view["lines"]))
    cards = _cards(conn, ids)["cards"]
    return {**view, "cards": cards, "lines_digest": lines_digest(view["lines"], cards)}


def _get_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return _deck_document(conn, int(args["id"]))


def _play_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        result = play_deck(conn, int(args["id"]))
    if result is None:
        raise Refusal("deck not found")
    return result


def _create_deck(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.decks import DeckCreateRefused, create_deck

    with tenant.transaction() as conn:
        try:
            deck = create_deck(conn, args)
        except DeckCreateRefused as e:
            raise Refusal(str(e)) from None
        return _deck_document(conn, deck["id"])


def _prepare_update_deck(args: dict) -> dict:
    return _refuse_unknown_keys(
        args, "update_deck",
        ("id", "name", "description", "format", "deck_group", "commander_printing_id"))


def _commander_oracle_id(conn, deck_id: int, printing_id: str) -> str:
    """The oracle id of a printing whose card is on one of the deck's lines."""
    printings = PrintingRepository(conn)
    printing = printings.get(printing_id)
    if printing is not None:
        for line in _deck_view(DeckRepository(conn), deck_id)["lines"]:
            if printings.get(line["printing_id"]).oracle_id == printing.oracle_id:
                return printing.oracle_id
    raise Refusal(f"commander_printing_id {printing_id} is not a card in this deck")


def _update_deck(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    data = _patch(args)
    if "name" in data and not (data["name"] or "").strip():
        raise Refusal("name is required")
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        if "commander_printing_id" in data:
            printing_id = data["commander_printing_id"]
            data["commander_oracle_id"] = (
                None if printing_id is None
                else _commander_oracle_id(conn, deck_id, printing_id))
        try:
            repo.update(deck_id, data)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return _deck_document(conn, deck_id)


def _set_deck_lines(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    cards = [
        {
            "printing_id": line["printing_id"],
            "quantity": int(line["qty"]),
            "zone": line.get("zone", "mainboard"),
            "finish": line.get("finish"),
        }
        for line in args["lines"]
    ]
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        printings = PrintingRepository(conn)
        seen = set()
        for card in cards:
            if printings.get(card["printing_id"]) is None:
                raise Refusal(f"unknown printing_id {card['printing_id']!r}")
            try:
                card["finish"] = repo._resolve_finish(card["printing_id"], card["finish"])
            except ValueError as e:
                raise Refusal(str(e)) from None
            key = (card["printing_id"], card["zone"], card["finish"])
            if key in seen:
                raise Refusal(
                    f"more than one line for printing_id {card['printing_id']!r} "
                    f"in zone {card['zone']} and finish {card['finish']}")
            seen.add(key)
        try:
            missing = repo.assign_copies(deck_id, cards)["missing"]
        except ValueError as e:
            raise Refusal(str(e)) from None
        if missing:
            short = "\n".join(
                f"- {m['name']} (printing_id {m['printing_id']}, {m['zone']}): "
                f"expected {m['expected']}, found {m['found']}, short {m['short']}"
                for m in missing
            )
            raise Refusal(
                f"nothing changed: not enough free owned copies for these lines\n{short}")
        return _deck_view(repo, deck_id)


def _swap_deck_copy(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        try:
            repo.swap_copy(deck_id, int(args["out_copy_id"]), int(args["in_copy_id"]))
        except ValueError as e:
            raise Refusal(str(e)) from None
        return _deck_view(repo, deck_id)


@contextlib.contextmanager
def _deck_transaction(tenant: _Tenant, deck_id: int):
    """A transaction on a deck that exists; the repository's refusals are the tool's."""
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        try:
            yield repo
        except ValueError as e:
            raise Refusal(str(e)) from None


def _add_deck_copies(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        repo.add_cards(deck_id, [int(i) for i in args["copy_ids"]],
                       zone=args.get("zone", "mainboard"))
        return _deck_view(repo, deck_id)


def _add_deck_card(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        added = repo.add_card_by_name(deck_id, args["name"])
        return {**added, **_deck_view(repo, deck_id)}


def _remove_deck_copies(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        removed = repo.remove_cards(deck_id, [int(i) for i in args["copy_ids"]])
        return {"removed": removed, **_deck_view(repo, deck_id)}


def _move_deck_copies(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        repo.move_cards([int(i) for i in args["copy_ids"]], deck_id,
                        zone=args.get("zone", "mainboard"))
        return _deck_view(repo, deck_id)


def _prepare_move_deck_line(args: dict) -> dict:
    problem = line_move_problem(args.get("printing_id"), args.get("from_zone"),
                                args.get("zone"), args.get("not_on_list", False))
    if problem:
        raise Refusal(problem)
    return args


def _move_deck_line(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        repo.move_line(deck_id, args["printing_id"], args["from_zone"], args["zone"],
                       args.get("not_on_list", False))
        return _deck_view(repo, deck_id)


def _release_deck(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        released = repo.release(deck_id)
        return {"released": released, "deck": repo.get(deck_id)}


def _delete_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        if not DeckRepository(conn).delete(int(args["id"])):
            raise Refusal("deck not found")
    return {"ok": True}


def _validate_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        result = DeckRepository(conn).validate(int(args["id"]))
    if result is None:
        raise Refusal("deck not found")
    return result


def _unknown_group(group) -> Refusal:
    return Refusal(f"not found: deck group {group}")


def _group_view(repo: DeckGroupRepository, group_id: int) -> dict:
    group = repo.get(group_id)
    if group is None:
        raise _unknown_group(group_id)
    return {"group": group, "decks": repo.decks_of(group_id)}


@contextlib.contextmanager
def _group_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield DeckGroupRepository(conn)
        except ValueError as e:
            raise Refusal(str(e)) from None


def _list_groups(tenant: _Tenant, args: dict) -> dict:
    with _group_transaction(tenant) as repo:
        return {"groups": repo.list_all()}


def _get_group(tenant: _Tenant, args: dict) -> dict:
    if not {"id", "name"} & set(args):
        raise Refusal("give the group's 'id' or 'name'")
    with _group_transaction(tenant) as repo:
        if "id" in args:
            return _group_view(repo, int(args["id"]))
        for group in repo.list_all():
            if group["name"] == args["name"]:
                return _group_view(repo, group["id"])
        raise _unknown_group(args["name"])


def _create_group(tenant: _Tenant, args: dict) -> dict:
    with _group_transaction(tenant) as repo:
        return _group_view(repo, repo.add(args))


def _prepare_update_group(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_group", ("id", "name", "description", "format"))


def _update_group(tenant: _Tenant, args: dict) -> dict:
    group_id = int(args["id"])
    data = _patch(args)
    with _group_transaction(tenant) as repo:
        if repo.get(group_id) is None:
            raise _unknown_group(group_id)
        repo.update(group_id, data)
        return _group_view(repo, group_id)


def _prepare_delete_group(args: dict) -> dict:
    if args.get("decks") not in tuple(_GROUP_DELETE_MODES):
        raise Refusal(
            '\'decks\' is required: "ungroup" keeps the decks, '
            '"delete" deletes them with the group')
    return args


def _delete_group(tenant: _Tenant, args: dict) -> dict:
    group_id = int(args["id"])
    with _group_transaction(tenant) as repo:
        done = repo.delete(group_id, _GROUP_DELETE_MODES[args["decks"]])
        if done is None:
            raise _unknown_group(group_id)
        return {"deleted": group_id, **done}


_LINE = _object(
    {
        "printing_id": _STRING,
        "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
        "zone": {"type": "string", "enum": ZONES, "default": "mainboard"},
        "finish": _STRING,
    },
    ("printing_id", "qty"),
)
_COPY_IDS = {"type": "array", "items": _ID, "minItems": 1}
_ZONE = {"type": "string", "enum": ZONES, "default": "mainboard"}


TOOLS = (
    ToolSpec(
        "list_decks",
        "Every deck in the collection, or with group only the decks of the group of that "
        "exact name. q searches them, and with group both must hold: space-separated terms, "
        "case-insensitive, every one to match; \"a quoted run\" is one term and a leading - "
        "negates. A plain term is looked for in name, description and origin_theme. "
        "f: or format: (format starts with it; f:none is no format), state: (starts with "
        "it), c: (all these colour letters are among the main colours, those with a sixth "
        "or more of the pips in deck_colors; c:c is no main colour), group: (deck_group "
        "contains it), cube: (cube_name contains it), s: (origin_set_code equals it), "
        "is:precon, is:custom (not precon), is:grouped (in a deck group or cube), "
        "is:empty (card_count 0), is:idea, is:ready, is:constructed. Any other key: or is: "
        "is a plain term.",
        _object({"group": _STRING, "q": _STRING}), _list_decks),
    ToolSpec(
        "get_deck",
        "One deck: its lines, the copies each line has reserved, and under cards the full "
        "card object of every line keyed by its printing_id (get_card's card object, without copies), so "
        "the result is a self-contained pack document. On a constructed deck the lines are "
        "its assigned copies, one per printing, finish and zone, with reserved equal to "
        "qty; on any other deck they are its planned cards, with nothing reserved. "
        "lines_digest is the SHA-256 "
        "(lowercase hex) of the lines and their card objects in canonical form: one row "
        "per line, sorted, of printing_id<TAB>qty<TAB>reserved then the card's "
        f"{', '.join(DIGEST_CARD_FIELDS)} as compact JSON, each value as the card "
        "object serves it (colors and color_identity are strings, digested as strings), "
        "absent as null, any array sorted, each row ending in LF (zone is not included, nor prices or images); a client recomputes "
        "it and refuses a file whose lines or cards were altered in copying. A multi-face "
        "card's oracle_text is its faces' texts joined by a line holding //.",
        _DECK_ID, _get_deck),
    ToolSpec(
        "play_deck",
        "One deck as a text list and as CSV, and the link that opens it at the virtual table. list has "
        "the headings Commander, Deck and Sideboard, each only where it has cards, over lines "
        "of count, card name, (SET) and collector number. A constructed deck gives its "
        "assigned copies, any other deck its planned cards; the commander is under Commander "
        "only. csv is what the deck page's Download CSV gives: a row for each printing, finish and "
        "zone under Count, Name, Edition, Collector Number, Foil and Zone; empty for an empty "
        "deck. link is what the deck page's Play this deck button opens, and null when the "
        "deck is empty or the site names no table. Give the link to the person to open.",
        _DECK_ID, _play_deck),
    ToolSpec(
        "create_deck", "Create an empty deck. deck_group names an existing group.",
        _object(
            {"name": _STRING, "format": _STRING, "description": _STRING,
             "deck_group": _STRING},
            ("name",)),
        _create_deck),
    ToolSpec(
        "update_deck",
        "Rename a deck, change its description or format, move it to another group "
        "(deck_group names an existing group, as in create_deck), or set its commander. "
        "commander_printing_id must be a printing of a card in the deck, on any line; "
        "the deck records it and the card's oracle id. Partial: an absent key "
        "is left unchanged, and null (or an empty string) clears description, format or "
        "the commander, or takes the deck out of its group. Its lines and reserved copies "
        "are untouched. Returns what get_deck returns.",
        _object(
            {"id": _ID, "name": _STRING, "description": _NULLABLE_STRING,
             "format": _NULLABLE_STRING, "deck_group": _NULLABLE_STRING,
             "commander_printing_id": _NULLABLE_STRING},
            ("id",)),
        _update_deck, _prepare_update_deck),
    ToolSpec(
        "set_deck_lines",
        "Set which owned copies a deck holds: one per card the lines ask for. Refused for "
        "a deck from a saved draft. Copies the "
        "deck already holds are kept where a line still names them, and the rest are "
        "released. If any line is short the whole call is refused, nothing changes, and "
        "the short lines are named. Any printing of the card in the line's finish may "
        "fill it; the line's own printing is preferred, and a line filled by another "
        "printing comes back from get_deck under the printing that filled it.",
        _object({"id": _ID, "lines": {"type": "array", "items": _LINE}}, ("id", "lines")),
        _set_deck_lines),
    ToolSpec(
        "swap_deck_copy",
        "Exchange one copy a deck holds for another copy of the same card (get_card lists "
        "copy ids), in one call: in_copy_id takes out_copy_id's place, in the same zone. "
        "When another deck held in_copy_id, that deck gets out_copy_id in its place; "
        "otherwise out_copy_id is freed. A copy in a binder or box leaves it. Refused, "
        "changing nothing, when a copy is unknown, the copies are different cards, "
        "out_copy_id is not in the deck, or in_copy_id is not owned or already in the deck. "
        "Returns what get_deck returns; the line comes back under in_copy_id's printing "
        "and finish.",
        _object({"id": _ID, "out_copy_id": _ID, "in_copy_id": _ID},
                ("id", "out_copy_id", "in_copy_id")),
        _swap_deck_copy),
    ToolSpec(
        "add_deck_copies",
        "Put named copies (get_card lists copy ids) in a deck, in zone (default "
        "mainboard). All or nothing: refused when a copy is unknown, held by a cube, "
        "already in a deck, binder or box (move_deck_copies takes it from any of them). "
        "Returns what get_deck returns, without the card objects.",
        _object({"id": _ID, "copy_ids": _COPY_IDS, "zone": _ZONE}, ("id", "copy_ids")),
        _add_deck_copies),
    ToolSpec(
        "add_deck_card",
        "Put one more of a card in a deck's mainboard, by name (or set code and collector "
        "number). A constructed deck takes a free owned copy; with none, and on an idea or "
        "ready deck, the card is planned. A constructed deck's plan is kept to cover what "
        "it holds. Refused when the text names no card or several. "
        "Returns name, copy_id (null when planned), to_buy, and the deck with its lines.",
        _object({"id": _ID, "name": _STRING}, ("id", "name")),
        _add_deck_card),
    ToolSpec(
        "remove_deck_copies",
        "Take named copies out of a deck; they stay in the collection. A copy that is not "
        "in this deck is passed over. Returns removed, the number taken out, and the deck "
        "with its lines.",
        _object({"id": _ID, "copy_ids": _COPY_IDS}, ("id", "copy_ids")),
        _remove_deck_copies),
    ToolSpec(
        "move_deck_copies",
        "Move named copies into the deck id, in zone (default mainboard), out of "
        "whatever deck, binder or box holds each. All or nothing: refused when a copy is "
        "unknown or held by a cube. Returns the deck with its lines.",
        _object({"id": _ID, "copy_ids": _COPY_IDS, "zone": _ZONE}, ("id", "copy_ids")),
        _move_deck_copies),
    ToolSpec(
        "move_deck_line",
        "Move one line of a deck, in any state, from from_zone to zone, as the deck page "
        "draws it: printing_id's line there, or with not_on_list true its \"not on list\" "
        "line. The line's copies and its own part of the plan move together; the card's "
        "other lines stay. A \"not on list\" line moves its copies only. On a constructed "
        "deck a planned quantity that several lines share splits between them, and what no "
        "copy fills goes with one line; on any other deck a planned line moves its whole "
        "row and the held copies that fill it. A zone that already plans the printing "
        "gets the two quantities added. All or nothing: refused when the deck has no such "
        "line, or the two zones plan a moved printing in different finishes (remove one "
        "of those lines, then move the other). A recorded commander does not change; a "
        "commander deck with none records the card moved to its commander zone. Returns the deck with its lines.",
        _object(
            {"id": _ID, "printing_id": _STRING, "from_zone": {"type": "string", "enum": ZONES},
             "zone": {"type": "string", "enum": ZONES},
             "not_on_list": {"type": "boolean", "default": False}},
            ("id", "printing_id", "from_zone", "zone")),
        _move_deck_line, _prepare_move_deck_line),
    ToolSpec(
        "release_deck",
        "Return a deck's reserved copies to the collection; the deck stays. Its lines are "
        "then its planned cards, if it has any.",
        _DECK_ID, _release_deck),
    ToolSpec(
        "delete_deck", "Delete a deck. Its copies stay in the collection.",
        _DECK_ID, _delete_deck),
    ToolSpec(
        "validate_deck",
        "Check each line's card is legal in the deck's format, when the card data knows "
        "that format. Deck size and copy limits are not checked.",
        _DECK_ID, _validate_deck),
    ToolSpec(
        "list_groups",
        "The user's deck groups (a cube, a set of packs), each with its description, "
        "format label, deck count and the cards its decks hold. A deck belongs to at most "
        "one group; list_decks takes the group's name to list its decks.",
        _object(), _list_groups),
    ToolSpec(
        "get_group", "One deck group and its decks, by id or exact name.",
        _object({"id": _ID, "name": {**_STRING, "description": "Exact group name, instead of id"}}),
        _get_group),
    ToolSpec(
        "create_group",
        "Create a deck group. Names are unique. create_deck's deck_group then takes its "
        "name.",
        _object(
            {"name": _STRING, "description": _STRING,
             "format": {**_STRING, "description": "Free-text format label"}},
            ("name",)),
        _create_group),
    ToolSpec(
        "update_group",
        "Rename a deck group or change its description or format label; a rename moves "
        "its decks with it. Partial: an absent key is left unchanged, and null (or an "
        "empty string) clears description or format.",
        _object(
            {"id": _ID, "name": _STRING, "description": _NULLABLE_STRING,
             "format": _NULLABLE_STRING},
            ("id",)),
        _update_group, _prepare_update_group),
    ToolSpec(
        "delete_group",
        'Delete a deck group. decks chooses what happens to its decks: "ungroup" keeps '
        'them without a group, "delete" deletes them with it (their cards return to the '
        "collection).",
        _object(
            {"id": _ID, "decks": {**_STRING, "enum": list(_GROUP_DELETE_MODES)}},
            ("id", "decks")),
        _delete_group, _prepare_delete_group),
)
