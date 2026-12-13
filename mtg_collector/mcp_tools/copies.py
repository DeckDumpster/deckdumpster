"""Tools on the owned copies themselves."""

from __future__ import annotations

from mtg_collector.db.models import (
    CollectionEntry,
    CollectionRepository,
    DeckGroupRepository,
    DeckRepository,
)
from mtg_collector.mcp_server import (
    _ID,
    _STRING,
    Refusal,
    ToolSpec,
    _object,
    _offered_finish,
    _Tenant,
)
from mtg_collector.search.keywords import STATUS_ORDER
from mtg_collector.services.value import collection_value
from mtg_collector.utils import CONDITIONS

_STATUS_RULE = "; ".join(
    f"{source} to {', '.join(targets)}"
    for source, targets in CollectionRepository.VALID_TRANSITIONS.items())


def _copy_repo(conn, copy_id: int) -> tuple[CollectionRepository, CollectionEntry]:
    repo = CollectionRepository(conn)
    entry = repo.get(copy_id)
    if entry is None:
        raise Refusal("copy not found")
    return repo, entry


def _copy_of(repo: CollectionRepository, printing_id: str, copy_id: int) -> dict:
    """The copy as get_card lists it."""
    return next(c for c in repo.copies_of(printing_id) if c["copy_id"] == copy_id)


def _set_copy_status(tenant: _Tenant, args: dict) -> dict:
    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        repo, entry = _copy_repo(conn, copy_id)
        try:
            repo.change_status(
                copy_id, args["status"], sale_price=args.get("sale_price"),
                note=args.get("note", "set over /mcp"))
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"copy": _copy_of(repo, entry.printing_id, copy_id)}


def _update_copy(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import update_copy_entry

    copy_id = int(args["copy_id"])
    data = {key: value for key, value in args.items() if key != "copy_id"}
    with tenant.transaction() as conn:
        repo, entry = _copy_repo(conn, copy_id)
        try:
            update_copy_entry(conn, entry, data)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"copy": _copy_of(repo, entry.printing_id, copy_id)}


def _get_copy_history(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import copy_history

    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        _copy_repo(conn, copy_id)
        return copy_history(conn, copy_id)


def _receive_copy(tenant: _Tenant, args: dict) -> dict:
    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        repo, entry = _copy_repo(conn, copy_id)
        received = int(repo.receive_card(copy_id))
        return {"received": received, "copy": _copy_of(repo, entry.printing_id, copy_id)}


def _delete_copy(tenant: _Tenant, args: dict) -> dict:
    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        repo, _ = _copy_repo(conn, copy_id)
        try:
            repo.delete_with_lineage(copy_id)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"deleted": copy_id}


def _add_copy(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import add_copy_entry

    pid = args["printing_id"]
    with tenant.transaction() as conn:
        finish = _offered_finish(conn, pid, args.get("finish"))
        condition = args.get("condition", "Near Mint")
        new_ids = [
            add_copy_entry(conn, CollectionEntry(
                id=None, printing_id=pid, finish=finish, condition=condition,
                source="manual"))["id"]
            for _ in range(args.get("qty", 1))
        ]
        return {"copy_ids": new_ids,
                "copies": [c for c in CollectionRepository(conn).copies_of(pid)
                           if c["copy_id"] in new_ids]}


def _collection_summary(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        decks = DeckRepository(conn)
        counts = decks.copy_counts()
        return {
            "owned_copies": counts["owned"],
            "reserved_copies": counts["reserved"],
            "available_copies": counts["available"],
            "decks": len(decks.list_all()),
            "deck_groups": len(DeckGroupRepository(conn).list_all()),
            "total_value": collection_value(conn)["total_value"],
        }


TOOLS = (
    ToolSpec(
        "set_copy_status",
        "Set one copy's collection status (see get_card for copy_ids). The changes allowed "
        f"are: {_STATUS_RULE}. Setting the status a copy already has is accepted and logs "
        "nothing; any other change is refused. A copy that leaves owned drops out of "
        "search_cards' default view and is:unassigned, and shows under status:<new>. "
        "sale_price is stored on the copy and note is the history entry's note (\"set over "
        "/mcp\" without one). Every change is logged. A copy a deck or cube holds is refused, "
        "naming the holder, until it is released.",
        _object({"copy_id": _ID, "status": {**_STRING, "enum": list(STATUS_ORDER)},
                 "sale_price": {"type": "number"}, "note": _STRING},
                ("copy_id", "status")),
        _set_copy_status),
    ToolSpec(
        "update_copy",
        "Correct one copy, as the card page does: its printing_id, finish, condition and "
        "purchase_price. Partial: an absent key is left unchanged, and purchase_price null "
        "clears it. finish must be one the printing (the new one, when printing_id is also "
        "given) offers. A new printing_id with no finish gives the copy that printing's "
        "only finish, or keeps the copy's finish when the printing offers it, and is "
        "refused otherwise. Returns the copy as get_card lists it.",
        _object({"copy_id": _ID, "printing_id": _STRING, "finish": _STRING,
                 "condition": {**_STRING, "enum": list(CONDITIONS)},
                 "purchase_price": {"type": ["number", "null"]}},
                ("copy_id",)),
        _update_copy),
    ToolSpec(
        "get_copy_history",
        "One copy's history: status_history (each status change), movement_history (each "
        "move between decks, binders and boxes), and combined, the two in time order.",
        _object({"copy_id": _ID}, ("copy_id",)), _get_copy_history),
    ToolSpec(
        "receive_copy",
        "Mark one ordered copy as arrived: it becomes owned. A copy that is not ordered is "
        "left as it is. Returns received (1 or 0) and the copy as get_card lists it. To "
        "receive a whole order use receive_order.",
        _object({"copy_id": _ID}, ("copy_id",)), _receive_copy),
    ToolSpec(
        "delete_copy",
        "Delete one copy from the collection for good, with its ingest lineage, as the "
        "website's delete does. Only an owned or ordered copy that no deck or cube holds "
        "can be deleted, except that an ordered copy a cube holds can be (and leaves the "
        "cube); to record that a copy was sold, traded, lost or the like, use "
        "set_copy_status.",
        _object({"copy_id": _ID}, ("copy_id",)),
        _delete_copy),
    ToolSpec(
        "add_copy",
        "Add owned copies of a printing to the caller's collection, the way the website's "
        "add does. qty defaults to 1 and condition to Near Mint. finish defaults to the "
        "printing's only finish; a printing with several needs finish given, and a finish "
        "the printing lacks is refused with the finishes it has named. The new copies are "
        "owned and on no deck, binder or box, so search_cards is:unassigned finds them and "
        "set_deck_lines can reserve them. Returns copy_ids and the new copies; get_card "
        "lists them.",
        _object({"printing_id": _STRING, "finish": _STRING,
                 "condition": {**_STRING, "enum": list(CONDITIONS)},
                 "qty": {"type": "integer", "minimum": 1, "maximum": 1000}},
                ("printing_id",)),
        _add_copy),
    ToolSpec(
        "collection_summary",
        "How many copies are owned, reserved by decks and free to reserve, how many "
        "decks and deck groups there are, and the collection's total_value (market value, "
        "as get_value gives it).",
        _object(), _collection_summary),
)
