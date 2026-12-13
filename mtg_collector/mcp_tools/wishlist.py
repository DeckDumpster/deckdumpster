"""Wishlist tools."""

from __future__ import annotations

from mtg_collector.db.models import WishlistRepository
from mtg_collector.mcp_server import (
    _ID,
    _NULLABLE_NUMBER,
    _NULLABLE_STRING,
    _SQLITE_INT_MAX,
    _STRING,
    MAX_CARD_BATCH,
    Refusal,
    ToolSpec,
    _object,
    _refuse_unknown_keys,
    _Tenant,
)


def _unknown_wish() -> Refusal:
    return Refusal("wishlist entry not found")


def _wishlist(conn):
    return WishlistRepository(conn)


def _require_wish(repo, entry_id: int) -> dict:
    entry = repo.view(entry_id)
    if entry is None:
        raise _unknown_wish()
    return entry


def _list_wishlist(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return {"entries": _wishlist(conn).list_all(
            fulfilled=args.get("fulfilled"), name=args.get("name"), limit=args.get("limit"))}


def _get_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return {"entry": _require_wish(_wishlist(conn), int(args["id"]))}


def _add_wishlist(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.db.wishlist_writes import WishlistRefused, add_entry

    added = []
    with tenant.transaction() as conn:
        for number, entry in enumerate(args["entries"], 1):
            try:
                added.append(add_entry(conn, entry, "mcp"))
            except WishlistRefused as e:
                raise Refusal(f"nothing added: entry {number}: {e}") from None
    return {"entries": added}


def _prepare_update_wishlist_entry(args: dict) -> dict:
    from mtg_collector.db.wishlist_writes import UPDATABLE_FIELDS

    return _refuse_unknown_keys(args, "update_wishlist_entry", ("id", *UPDATABLE_FIELDS))


def _update_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.db.wishlist_writes import WishlistRefused, update_entry

    changes = {key: value for key, value in args.items() if key != "id"}
    with tenant.transaction() as conn:
        try:
            entry = update_entry(conn, int(args["id"]), changes)
        except WishlistRefused as e:
            raise Refusal(str(e)) from None
        if entry is None:
            raise _unknown_wish()
        return {"entry": entry}


def _fulfill_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = _wishlist(conn)
        if not repo.fulfill(entry_id):
            raise _unknown_wish()
        return {"entry": repo.view(entry_id)}


def _delete_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with tenant.transaction() as conn:
        if not _wishlist(conn).delete(entry_id):
            raise _unknown_wish()
    return {"deleted": entry_id}


TOOLS = (
    ToolSpec(
        "list_wishlist",
        "The cards the user wants, as the Collection page's wishlist panel lists them, "
        "highest priority then newest first: id, oracle_id, name, type_line, mana_cost, "
        "printing_id, set_code, collector_number and image_uri (null when any printing "
        "will do), max_price, priority, notes, added_at, source and fulfilled_at. The "
        "panel shows only unfulfilled entries (fulfilled false); without fulfilled both "
        "are listed. name matches part of a card name.",
        _object({"fulfilled": {"type": "boolean"}, "name": _STRING,
                 "limit": {"type": "integer", "minimum": 1, "maximum": _SQLITE_INT_MAX}}),
        _list_wishlist),
    ToolSpec(
        "get_wishlist_entry", "One wishlist entry, with the fields list_wishlist gives.",
        _object({"id": _ID}, ("id",)), _get_wishlist_entry),
    ToolSpec(
        "add_wishlist",
        "Want one or several cards. Each entry names a card (name, or a double-faced "
        "card's front face). set_code, with collector_number if needed, asks for one "
        "printing; without them any printing will do. priority (default 0) sorts higher "
        "first. A card or printing that is not found refuses the whole call and nothing "
        "is added. Returns entries, the new ones.",
        _object({"entries": {"type": "array", "minItems": 1, "maxItems": MAX_CARD_BATCH,
                             "items": _object(
                                 {
                                     "name": _STRING,
                                     "set_code": _STRING,
                                     "collector_number": _STRING,
                                     "max_price": _NULLABLE_NUMBER,
                                     "priority": {"type": "integer"},
                                     "notes": _NULLABLE_STRING,
                                 },
                                 ("name",),
                             )}},
                ("entries",)),
        _add_wishlist),
    ToolSpec(
        "update_wishlist_entry",
        "Correct a wishlist entry. Partial: an absent key is left unchanged. printing_id "
        "must be a printing of the same card, and null asks for any printing; null (or "
        "an empty string for notes) clears max_price or notes. To want another card, "
        "delete the entry and add one.",
        _object({"id": _ID, "printing_id": _NULLABLE_STRING,
                 "max_price": _NULLABLE_NUMBER, "priority": {"type": "integer"},
                 "notes": _NULLABLE_STRING}, ("id",)),
        _update_wishlist_entry, _prepare_update_wishlist_entry),
    ToolSpec(
        "fulfill_wishlist_entry",
        "Mark a wishlist entry as got: it leaves the wishlist panel and stays listed with "
        "fulfilled_at. add_copy does this by itself for a matching entry.",
        _object({"id": _ID}, ("id",)), _fulfill_wishlist_entry),
    ToolSpec(
        "delete_wishlist_entry", "Delete a wishlist entry for good.",
        _object({"id": _ID}, ("id",)), _delete_wishlist_entry),
)
