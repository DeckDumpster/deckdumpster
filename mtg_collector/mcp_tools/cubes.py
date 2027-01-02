"""Cube tools."""

from __future__ import annotations

import contextlib

from mtg_collector.db.models import (
    CUBE_ORDERS,
    CUBE_PACK_MODES,
    CubeRepository,
)
from mtg_collector.mcp_server import (
    _DECK_ID,
    _ID,
    _NULLABLE_ID,
    _NULLABLE_STRING,
    _STRING,
    Refusal,
    ToolSpec,
    _object,
    _patch,
    _refuse_unknown_keys,
    _Tenant,
    _unknown_cube,
)


@contextlib.contextmanager
def _cube_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield CubeRepository(conn)
        except ValueError as e:
            raise Refusal(str(e)) from None


def _cube_document(repo: CubeRepository, cube_id: int) -> dict:
    document = repo.document(cube_id)
    if document is None:
        raise _unknown_cube(cube_id)
    return {"cube": document}


def _prepare_metadata(args: dict) -> dict:
    """A bad ``metadata`` is refused by the repository's rule, which names the key;
    the schema would speak first and name none."""
    if "metadata" in args:
        try:
            CubeRepository.metadata_rows(args["metadata"])
        except ValueError as e:
            raise Refusal(str(e)) from None
    return args


def _list_cubes(tenant: _Tenant, args: dict) -> dict:
    with _cube_transaction(tenant) as repo:
        return {"cubes": repo.list_all(args.get("metadata"), args.get("q"))}


def _get_cube(tenant: _Tenant, args: dict) -> dict:
    with _cube_transaction(tenant) as repo:
        return _cube_document(repo, int(args["id"]))


def _create_cube(tenant: _Tenant, args: dict) -> dict:
    with _cube_transaction(tenant) as repo:
        return _cube_document(repo, repo.add(args))


def _prepare_update_cube(args: dict) -> dict:
    return _prepare_metadata(_refuse_unknown_keys(
        args, "update_cube", ("id", "name", "description", "storage_location", "metadata", "order")))


def _update_cube(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if not repo.update(cube_id, _patch(args)):
            raise _unknown_cube(cube_id)
        return _cube_document(repo, cube_id)


def _prepare_delete_cube(args: dict) -> dict:
    if args.get("packs") not in CUBE_PACK_MODES:
        raise Refusal(
            '\'packs\' is required: "detach" keeps the decks as standalone decks with '
            'their copies, "delete" deletes them and frees their copies')
    return _refuse_unknown_keys(args, "delete_cube", ("id", "packs"))


def _delete_cube(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if not repo.delete(cube_id, args["packs"]):
            raise _unknown_cube(cube_id)
        return {"deleted": cube_id}


def _set_cube_list(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.set_list(cube_id, args["lines"])
        return _cube_document(repo, cube_id)


def _set_cube_line(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.set_line(cube_id, args["oracle_id"], args["qty"], args.get("printing_id"))
        return repo.changed(cube_id, [args["oracle_id"]])


def _hold_cube_copies(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.hold_copies(cube_id, args["copy_ids"])
        return repo.changed(cube_id, repo.oracle_ids_of(args["copy_ids"]))


def _release_cube_copies(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.release_copies(cube_id, args["copy_ids"])
        return repo.changed(cube_id, repo.oracle_ids_of(args["copy_ids"]))


def _swap_cube_copies(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.swap_copies(cube_id, args["swaps"])
        return repo.changed(cube_id, repo.oracle_ids_of(
            [c for swap in args["swaps"] for c in swap.values() if c is not None]))


def _add_cube_packs(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.add_packs(cube_id, args["deck_ids"])
        return _cube_document(repo, cube_id)


def _remove_cube_packs(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.remove_packs(cube_id, args["deck_ids"])
        return _cube_document(repo, cube_id)


def _build_cube_list(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.build_from_rule(cube_id, args["set_code"], args["no_basics"], args["qty"])
        return _cube_document(repo, cube_id)


_CUBE_LINE = _object(
    {"oracle_id": _STRING, "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
     "printing_id": _NULLABLE_STRING},
    ("oracle_id", "qty"),
)


#: What a write to a few cards of a cube answers, for its tool's description.
_ANSWERS_CHANGED = (
    "Returns only what changed: cube (id, name and its totals held, on_order and to_buy, as "
    "list_cubes counts them), and the lines and not_on_list entries of the cards named, as "
    "get_cube gives them; get_cube returns everything.")


_METADATA = {"type": "object", "propertyNames": {"minLength": 1},
             "additionalProperties": {"type": ["string", "number", "boolean"]}}


TOOLS = (
    ToolSpec(
        "list_cubes",
        "The user's cubes by name, each with its description, storage_location, metadata, "
        "source rule (null unless its list was generated by build_cube_list), number of "
        "lines and number of cards, and three totals over its lines, as get_cube counts them: "
        "held (owned copies the cube or its packs hold), on_order (ordered copies the cube or "
        "its packs hold, get_cube's held_on_order) and to_buy (copies still to buy), and its "
        "packs (deck id, name, card count and colour identity). A cube holds copies only through hold_cube_copies. "
        "metadata is a flat map set by create_cube and update_cube; the server does not "
        "interpret it. The optional metadata argument keeps only the cubes whose metadata "
        "holds every given key with an equal value of the same JSON type (2 does not match "
        '"2", true does not match 1); absent or {} keeps every cube. q searches the cubes, '
        "and with metadata both must hold: space-separated terms, case-insensitive, every "
        'one to match; "a quoted run" is one term and a leading - negates. A plain term is '
        "looked for in name and description. s: (the source rule's set_code equals it), "
        "is:rule (has a source rule), is:packs (packs is not empty), is:short (to_buy or "
        "on_order above 0). Any other key: or is: is a plain term.",
        _object({"metadata": _METADATA, "q": _STRING}), _list_cubes, _prepare_metadata),
    ToolSpec(
        "get_cube",
        "One cube: its description, storage_location, metadata (a flat map its owner's "
        "clients set, which the server does not interpret; list_cubes filters by it), "
        "source rule (with its set_name), its lines (card oracle_id and name, oracle_text "
        "(every face's), qty, "
        "preferred printing_id or null; and per line where the copies that could fill it "
        "stand, any printing filling it: held, held_on_order, on_order, free and elsewhere "
        "(copy lists; held_on_order is ordered copies the cube or its packs hold, on_order "
        "ordered copies nothing holds; each held, held_on_order, on_order and free copy has its printing's "
        "set_code and collector_number; each held_on_order and on_order copy has its "
        "order_id; elsewhere has each copy's holder deck, cube, binder "
        "or box) and counts {held, held_on_order, on_order, free, elsewhere, short, to_buy}), "
        "not_on_list (held copies filling no line: cards "
        "off the list and copies past a line's qty, each with its oracle_text), buy_list (lines with to_buy > 0 "
        "with qty to buy and preferred printing_id or null), its packs (deck id, name, card count), the copies it "
        "holds (copy_id, printing_id, finish, the list line it fills or null, and pack_id: "
        "the pack deck holding it, null for a copy the cube holds directly; a pack's "
        "copies are included) and its change log (one entry per line added, cut "
        "or changed, with time and before and after).",
        _DECK_ID, _get_cube),
    ToolSpec(
        "create_cube",
        "Create a cube with an empty list. Names are unique. metadata is an optional flat "
        "map of non-empty string keys to strings, numbers or booleans, {} when absent; the "
        "server does not interpret it, and list_cubes filters by it.",
        _object({"name": _STRING, "description": _STRING, "storage_location": _STRING,
                 "metadata": _METADATA}, ("name",)), _create_cube, _prepare_metadata),
    ToolSpec(
        "update_cube",
        "Rename a cube or change its description, storage_location (where it is "
        "kept, free text), metadata or order: the order its cards are kept in, which a "
        "draft's pull list goes by (\"name\", a new cube's, or \"rarity\": commons, "
        "uncommons, rares, mythics, each by collector number). Partial: an absent key is left unchanged, and null "
        "(or an empty string) clears the description or storage_location. metadata, when "
        "given, replaces the whole map ({} clears it); the server does not interpret it. "
        "The list is untouched. Returns what get_cube returns.",
        _object({"id": _ID, "name": _STRING, "description": _NULLABLE_STRING,
                 "storage_location": _NULLABLE_STRING, "metadata": _METADATA,
                 "order": {**_STRING, "enum": list(CUBE_ORDERS)}}, ("id",)),
        _update_cube, _prepare_update_cube),
    ToolSpec(
        "delete_cube",
        "Delete a cube with its list and change log, releasing the copies it holds. packs "
        'chooses what happens to its packs: "detach" keeps the decks as standalone decks '
        'with their copies, "delete" deletes them and frees their copies.',
        _object({"id": _ID, "packs": {**_STRING, "enum": list(CUBE_PACK_MODES)}},
                ("id", "packs")),
        _delete_cube, _prepare_delete_cube),
    ToolSpec(
        "add_cube_packs",
        "Make existing decks packs of a cube, by deck id. A deck is a pack of at most one "
        "cube: if any deck is already a pack of another cube, or does not exist, the whole "
        "call is refused and nothing changes. A deck in a deck group can be a pack too. "
        "The copies a pack holds count as held by the cube. Returns what get_cube returns.",
        _object({"id": _ID, "deck_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "deck_ids")),
        _add_cube_packs),
    ToolSpec(
        "remove_cube_packs",
        "Take decks out of a cube's packs, by deck id; each must be a pack of this cube, "
        "else the whole call is refused. The decks stay, with their copies. Returns what "
        "get_cube returns.",
        _object({"id": _ID, "deck_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "deck_ids")),
        _remove_cube_packs),
    ToolSpec(
        "set_cube_list",
        "Replace a cube's whole list. Each line is a card (oracle_id), a qty of at least 1 "
        "and optionally the preferred printing_id, which must be a printing of that card. "
        "One line per card. All or nothing: any bad line refuses the call and changes "
        "nothing. The cube's source rule, if any, is kept. Returns what get_cube returns.",
        _object({"id": _ID, "lines": {"type": "array", "items": _CUBE_LINE}}, ("id", "lines")),
        _set_cube_list),
    ToolSpec(
        "set_cube_line",
        "Set one card's line: qty and preferred printing_id (absent or null: no "
        "preference). Adds the line when the card is not on the list; qty 0 cuts it. "
        + _ANSWERS_CHANGED,
        _object({"id": _ID, "oracle_id": _STRING,
                 "qty": {"type": "integer", "minimum": 0, "maximum": 1000},
                 "printing_id": _NULLABLE_STRING}, ("id", "oracle_id", "qty")),
        _set_cube_line),
    ToolSpec(
        "build_cube_list",
        "Generate a cube's list once from a set rule, replacing the list and keeping the "
        "rule as the cube's source: one line per card with a printing in set_code, at the "
        "qty of its rarity (0 leaves a rarity out), preferring its printing in that set. "
        "no_basics leaves out basic lands. After that the list is edited like any other.",
        _object({"id": _ID, "set_code": _STRING, "no_basics": {"type": "boolean"},
                 "qty": _object({r: {"type": "integer", "minimum": 0, "maximum": 1000}
                                 for r in ("common", "uncommon", "rare", "mythic")},
                                ("common", "uncommon", "rare", "mythic"))},
                ("id", "set_code", "no_basics", "qty")),
        _build_cube_list),
    ToolSpec(
        "hold_cube_copies",
        "Take copies for a cube, by copy id. Each must be owned or ordered, in no binder or "
        "box and held by no deck or cube; otherwise the whole call is refused, naming each copy "
        "and why, and nothing changes. A held copy is reserved: no deck can take it. "
        "Editing the cube's list never moves a copy. Receiving an ordered copy keeps it in the "
        "cube. " + _ANSWERS_CHANGED,
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _hold_cube_copies),
    ToolSpec(
        "release_cube_copies",
        "Give copies back from a cube, by copy id. Each must be held by this cube directly, not "
        "by one of its packs, else the whole call is refused and nothing changes. "
        + _ANSWERS_CHANGED,
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _release_cube_copies),
    ToolSpec(
        "swap_cube_copies",
        "Replace copies a cube holds with others, by copy id, in one step. In each swap the "
        "copy out leaves the cube and the copy in joins it; null out only takes a copy, null "
        "in only gives one back. out must be held by this cube directly, not by one of its "
        "packs; in must be owned or ordered, in no binder or box and held by no deck or cube. "
        "No copy may be named twice. All or nothing: any refusal names each copy at fault and "
        "why, and nothing changes. A copy on order that is given back stays on its order. The "
        "server does not judge which copy is better. The same call with in and out exchanged "
        "undoes it. " + _ANSWERS_CHANGED,
        _object({"id": _ID, "swaps": {"type": "array", "minItems": 1, "items": _object(
            {"out": _NULLABLE_ID, "in": _NULLABLE_ID}, ("out", "in"))}}, ("id", "swaps")),
        _swap_cube_copies),
)
