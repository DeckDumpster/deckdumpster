"""Binder and box tools."""

from __future__ import annotations

import contextlib

from mtg_collector.db.models import (
    Binder,
    BinderNotFound,
    BinderRepository,
    Box,
    BoxNotFound,
    BoxRepository,
    move_copies,
)
from mtg_collector.mcp_server import (
    _DECK_ID,
    _ID,
    _NULLABLE_STRING,
    _STRING,
    Refusal,
    ToolSpec,
    _object,
    _patch,
    _refuse_unknown_keys,
    _Tenant,
)

_BINDER_TEXT_FIELDS = ("name", "description", "color", "binder_type", "storage_location")
_BINDER_FIELDS = (*_BINDER_TEXT_FIELDS, "slots_per_page")
_BINDER_PROPERTIES = {
    "name": _STRING,
    **{name: {"type": ["string", "null"]} for name in _BINDER_TEXT_FIELDS if name != "name"},
    "slots_per_page": {"type": "integer", "minimum": 1},
}
_POSITION = {"type": ["integer", "null"], "minimum": 1}
_BINDER_COPIES = _object(
    {"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
    ("id", "copy_ids"))


@contextlib.contextmanager
def _binder_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield BinderRepository(conn)
        except (BinderNotFound, ValueError) as e:
            raise Refusal(str(e)) from None


def _binder_document(repo: BinderRepository, binder_id: int) -> dict:
    """The binder and its copies, as the Binders page shows them."""
    binder = repo.get(binder_id)
    if binder is None:
        raise BinderNotFound()
    copies = [{"copy_id": c.pop("id"), **c} for c in repo.get_cards(binder_id)]
    return {"binder": binder, "copies": copies}


def _list_binders(tenant: _Tenant, args: dict) -> dict:
    with _binder_transaction(tenant) as repo:
        return {"binders": repo.list_all(args.get("q"))}


def _get_binder(tenant: _Tenant, args: dict) -> dict:
    with _binder_transaction(tenant) as repo:
        return _binder_document(repo, int(args["id"]))


def _create_binder(tenant: _Tenant, args: dict) -> dict:
    with _binder_transaction(tenant) as repo:
        binder = Binder(id=None, **{k: args.get(k) for k in _BINDER_FIELDS})
        return _binder_document(repo, repo.add(binder))


def _prepare_update_binder(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_binder", ("id", *_BINDER_FIELDS))


def _update_binder(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.update(binder_id, _patch(args))
        return _binder_document(repo, binder_id)


def _delete_binder(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        if not repo.delete(binder_id):
            raise BinderNotFound()
        return {"deleted": binder_id}


def _set_binder_position(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.set_position(binder_id, int(args["copy_id"]), args["page"], args["slot"])
        return _binder_document(repo, binder_id)


def _add_binder_copies(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.add_cards(binder_id, args["copy_ids"])
        return _binder_document(repo, binder_id)


def _remove_binder_copies(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.remove_cards(binder_id, args["copy_ids"])
        return _binder_document(repo, binder_id)


def _move_binder_copies(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.move_cards(args["copy_ids"], binder_id, binder_copies_only=True)
        return _binder_document(repo, binder_id)


_BOX_COPY_FIELDS = (
    "printing_id", "name", "set_code", "set_name", "collector_number", "finish",
    "condition", "status",
)


@contextlib.contextmanager
def _box_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield BoxRepository(conn)
        except BoxNotFound as e:
            raise Refusal(f"not found: {e}") from None
        except ValueError as e:
            raise Refusal(str(e)) from None


def _box_document(repo: BoxRepository, box_id: int) -> dict:
    box = repo.get(box_id)
    if box is None:
        raise BoxNotFound(box_id)
    copies = [{"copy_id": c["id"], **{k: c[k] for k in _BOX_COPY_FIELDS}}
              for c in repo.get_cards(box_id)]
    return {"box": box, "copies": copies}


def _list_boxes(tenant: _Tenant, args: dict) -> dict:
    with _box_transaction(tenant) as repo:
        return {"boxes": repo.list_all(args.get("q"))}


def _get_box(tenant: _Tenant, args: dict) -> dict:
    with _box_transaction(tenant) as repo:
        return _box_document(repo, int(args["id"]))


def _create_box(tenant: _Tenant, args: dict) -> dict:
    with _box_transaction(tenant) as repo:
        box_id = repo.add(Box(id=None, name=args["name"],
                              description=args.get("description")))
        return _box_document(repo, box_id)


def _prepare_update_box(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_box", ("id", "name", "description"))


def _update_box(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        if not repo.update(box_id, _patch(args)):
            raise BoxNotFound(box_id)
        return _box_document(repo, box_id)


def _delete_box(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        if not repo.delete(box_id):
            raise BoxNotFound(box_id)
        return {"deleted": box_id}


def _add_box_copies(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        repo.add_cards(box_id, [int(i) for i in args["copy_ids"]])
        return _box_document(repo, box_id)


def _remove_box_copies(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        repo.remove_cards(box_id, [int(i) for i in args["copy_ids"]])
        return _box_document(repo, box_id)


def _move_box_copies(tenant: _Tenant, args: dict) -> dict:
    targets = {k: int(args[k]) for k in ("box_id", "binder_id") if k in args}
    if len(targets) != 1:
        raise Refusal("give exactly one of box_id or binder_id")
    with tenant.transaction() as conn:
        try:
            moved = move_copies(conn, [int(i) for i in args["copy_ids"]], **targets)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"moved": moved, **targets}


TOOLS = (
    ToolSpec(
        "list_binders",
        "Every binder by name, as the Binders page lists them: its fields, card_count and "
        "total_value. q searches them: space-separated terms, case-insensitive, every one "
        "to match; \"a quoted run\" is one term and a leading - negates. A plain term is "
        "looked for in name, description and storage_location. type: (binder_type contains "
        "it), color: (color contains it). Any other key: or is: is a plain term.",
        _object({"q": _STRING}), _list_binders),
    ToolSpec(
        "get_binder",
        "One binder: its fields, card_count and total_value under binder, and under copies "
        "every copy in it in page and slot order (copies with no position last), each with "
        "copy_id, page, slot, finish, condition and the printing and card data.",
        _object({"id": _ID}, ("id",)), _get_binder),
    ToolSpec(
        "create_binder",
        "Create an empty binder. slots_per_page is how many pockets a page has. Returns "
        "what get_binder returns.",
        _object(_BINDER_PROPERTIES, ("name",)), _create_binder),
    ToolSpec(
        "update_binder",
        "Rename a binder or change its description, color, binder_type, "
        "storage_location or slots_per_page. Partial: an absent key is left unchanged, and "
        "null (or an empty string) clears any text field but name. Its copies are "
        "untouched; slots_per_page cannot go below a slot a copy is in. Returns what "
        "get_binder returns.",
        _object({"id": _ID, **_BINDER_PROPERTIES}, ("id",)),
        _update_binder, _prepare_update_binder),
    ToolSpec(
        "delete_binder",
        "Delete a binder. Its copies stay in the collection, in no binder.",
        _object({"id": _ID}, ("id",)), _delete_binder),
    ToolSpec(
        "set_binder_position",
        "Set the page and slot of one copy in the binder id, or clear both with null. "
        "slot is 1 to the binder's slots_per_page; several copies may share one. A copy "
        "that leaves the binder loses its position. Returns what get_binder returns.",
        _object({"id": _ID, "copy_id": _ID, "page": _POSITION, "slot": _POSITION},
                ("id", "copy_id", "page", "slot")),
        _set_binder_position),
    ToolSpec(
        "add_binder_copies",
        "Put copies into a binder, by copy id (get_card lists them). Each must be in no "
        "binder or box and held by no deck or cube; otherwise the whole call is refused and "
        "nothing changes. To move a copy from another binder use move_binder_copies, and "
        "one from a box move_box_copies with binder_id. "
        "Returns what get_binder returns.",
        _BINDER_COPIES, _add_binder_copies),
    ToolSpec(
        "remove_binder_copies",
        "Take copies out of a binder, by copy id; they stay in the collection. Each must "
        "be in this binder, else the whole call is refused. Returns what get_binder "
        "returns.",
        _BINDER_COPIES, _remove_binder_copies),
    ToolSpec(
        "move_binder_copies",
        "Move copies from the binders they are in to the binder id, in one call. Each must "
        "be in a binder (add_binder_copies takes one that is in no binder or box; "
        "move_box_copies with binder_id takes a boxed one), else the whole call is "
        "refused. Deck and cube membership is unchanged. Returns what get_binder returns "
        "for the target.",
        _BINDER_COPIES, _move_binder_copies),
    ToolSpec(
        "list_boxes",
        "The user's boxes, each with its description, card_count and total_value. A copy "
        "is in at most one binder or box. q searches the boxes: space-separated terms, "
        "case-insensitive, every one to match; \"a quoted run\" is one term and a leading "
        "- negates. Each term is looked for in name and description; there are no key: or "
        "is: terms.",
        _object({"q": _STRING}), _list_boxes),
    ToolSpec(
        "get_box",
        "One box and the copies in it, each with copy_id, "
        f"{', '.join(_BOX_COPY_FIELDS)}.",
        _DECK_ID, _get_box),
    ToolSpec(
        "create_box", "Create an empty box. Returns what get_box returns.",
        _object({"name": _STRING, "description": _STRING}, ("name",)), _create_box),
    ToolSpec(
        "update_box",
        "Rename a box or change its description. Partial: an absent key is left "
        "unchanged, and null (or an empty string) clears the description. A box keeps a "
        "name. Returns what get_box returns.",
        _object({"id": _ID, "name": _STRING, "description": _NULLABLE_STRING}, ("id",)),
        _update_box, _prepare_update_box),
    ToolSpec(
        "delete_box", "Delete a box. Its copies stay in the collection, in no box.",
        _DECK_ID, _delete_box),
    ToolSpec(
        "add_box_copies",
        "Put copies in a box, by copy id (get_card lists them). Each must be in no deck, "
        "cube, binder or box; otherwise the whole call is refused and nothing changes "
        "(move_box_copies takes a copy from where it is). Returns what get_box returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _add_box_copies),
    ToolSpec(
        "remove_box_copies",
        "Take copies out of a box, by copy id; they stay in the collection. Each must be "
        "in this box, else the whole call is refused. Returns what get_box returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _remove_box_copies),
    ToolSpec(
        "move_box_copies",
        "Move copies, by copy id, into a box or a binder (give exactly one of box_id and "
        "binder_id), out of whatever deck, binder or box they are in. A copy a cube holds "
        "refuses the whole call. Returns moved, the number of copies, and the target.",
        _object({"copy_ids": {"type": "array", "items": _ID, "minItems": 1},
                 "box_id": _ID, "binder_id": _ID}, ("copy_ids",)),
        _move_box_copies),
)
