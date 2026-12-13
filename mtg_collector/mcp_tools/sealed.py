"""Sealed product tools."""

from __future__ import annotations

import contextlib

from mtg_collector.db.models import SealedCollectionRepository
from mtg_collector.mcp_server import (
    _ID,
    _NULLABLE_NUMBER,
    _NULLABLE_STRING,
    _STRING,
    Refusal,
    ToolSpec,
    _object,
    _patch,
    _refuse_unknown_keys,
    _Tenant,
)
from mtg_collector.services import sealed
from mtg_collector.utils import CONDITIONS


@contextlib.contextmanager
def _sealed_transaction(tenant: _Tenant):
    """The shared functions' and the repository's refusals are the tool's."""
    with tenant.transaction() as conn:
        try:
            yield conn
        except ValueError as e:
            raise Refusal(str(e)) from None


def _require_entry(conn, entry_id: int) -> dict:
    found = sealed.list_entries(conn, entry_id=entry_id)
    if not found:
        raise Refusal(f"not found: sealed entry {entry_id}")
    return found[0]


def _search_sealed_products(tenant: _Tenant, args: dict) -> dict:
    if not (args.get("q") or args.get("set_code")):
        raise Refusal("give q or set_code")
    with _sealed_transaction(tenant) as conn:
        return {"products": sealed.search_products(conn, **args)}


def _get_sealed_product(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        found = {"product": sealed.product_detail(conn, args["uuid"]),
                 "contents": sealed.product_contents(conn, args["uuid"])}
        if found["product"]["subtype"] == "jumpstart":
            found["jumpstart_themes"] = sealed.jumpstart_themes(
                conn, found["product"]["set_code"])
        return found


def _list_sealed(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        return {"entries": sealed.list_entries(conn, **args),
                "totals": SealedCollectionRepository(conn).stats()}


def _get_sealed(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        return {"entry": _require_entry(conn, int(args["id"]))}


def _add_sealed(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        added = sealed.add_entry(conn, args)
        return {"entry": _require_entry(conn, added["id"])}


def _prepare_update_sealed(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_sealed", ("id", *sealed.EDITABLE_FIELDS))


def _update_sealed(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with _sealed_transaction(tenant) as conn:
        _require_entry(conn, entry_id)
        sealed.update_entry(conn, entry_id, _patch(args))
        return {"entry": _require_entry(conn, entry_id)}


def _dispose_sealed(tenant: _Tenant, args: dict) -> dict:
    ids = [int(i) for i in args["ids"]]
    quantity = args.get("quantity")
    if quantity is not None and len(ids) > 1:
        raise Refusal("quantity splits one entry; give one id with it")
    with _sealed_transaction(tenant) as conn:
        repo = SealedCollectionRepository(conn)
        if len(ids) > 1:
            return repo.bulk_dispose(ids, args["status"], sale_price=args.get("sale_price"))
        _require_entry(conn, ids[0])
        repo.dispose(ids[0], args["status"], sale_price=args.get("sale_price"),
                     quantity=None if quantity is None else int(quantity))
        return {"disposed": ids, "skipped": []}


def _delete_sealed(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with _sealed_transaction(tenant) as conn:
        if not SealedCollectionRepository(conn).delete(entry_id):
            raise Refusal(f"not found: sealed entry {entry_id}")
    return {"deleted": entry_id}


def _open_sealed(tenant: _Tenant, args: dict) -> dict:
    action = sealed.crack_entry if "deck_name" in args else sealed.open_product
    with _sealed_transaction(tenant) as conn:
        return action(conn, args)


_SEALED_STATUSES = sorted(set().union(*SealedCollectionRepository.VALID_TRANSITIONS.values()))
_SEALED_STATUS_RULE = "; ".join(
    f"{source} to {', '.join(sorted(targets))}"
    for source, targets in SealedCollectionRepository.VALID_TRANSITIONS.items())
_SEALED_CONDITION = {**_STRING, "enum": list(CONDITIONS)}
_SEALED_QUANTITY = {"type": "integer", "minimum": 1, "maximum": 1000}
_SEALED_PURCHASE = {
    "quantity": _SEALED_QUANTITY, "condition": _SEALED_CONDITION,
    "purchase_price": _NULLABLE_NUMBER, "purchase_date": _NULLABLE_STRING,
    "source": _NULLABLE_STRING, "seller_name": _NULLABLE_STRING, "notes": _NULLABLE_STRING,
}


TOOLS = (
    ToolSpec(
        "search_sealed_products",
        "Sealed products (boxes, bundles, decks) in the catalogue, by words of the name (q) "
        "or else by set_code; one of the two is needed. category narrows either. Each has "
        "uuid, which add_sealed and open_sealed take, and has_contents.",
        _object({"q": _STRING, "set_code": _STRING, "category": _STRING,
                 "limit": {"type": "integer", "minimum": 1, "maximum": 500}}),
        _search_sealed_products),
    ToolSpec(
        "get_sealed_product",
        "One catalogue product by uuid, and under contents what opening it gives: cards, "
        "sealed_sub_products, other_items, and openable (false when no card is known). A "
        "Jumpstart product also has jumpstart_themes: each theme's variations, whose name "
        "open_sealed takes as deck_name.",
        _object({"uuid": _STRING}, ("uuid",)), _get_sealed_product),
    ToolSpec(
        "list_sealed",
        "The caller's sealed entries, newest first, with product details and latest prices. "
        "totals counts owned and listed entries (entries, quantity, cost, market value, "
        "gain_loss, and every status under by_status) and ignores the filters.",
        _object({"set_code": _STRING, "category": _STRING, "subtype": _STRING,
                 "status": _STRING}),
        _list_sealed),
    ToolSpec(
        "get_sealed", "One sealed entry by id, as list_sealed lists it.",
        _object({"id": _ID}, ("id",)), _get_sealed),
    ToolSpec(
        "add_sealed",
        "Add a catalogue product (sealed_product_uuid) to the caller's sealed collection, "
        "owned. quantity defaults to 1 and condition to Near Mint; purchase_price is per "
        "unit. Returns what get_sealed returns.",
        _object({"sealed_product_uuid": _STRING, **_SEALED_PURCHASE}, ("sealed_product_uuid",)),
        _add_sealed),
    ToolSpec(
        "update_sealed",
        "Change a sealed entry's fields. Partial: an absent key is left unchanged, and null "
        "clears purchase_price, purchase_date, source, seller_name or notes (an empty string "
        "too, for the text ones); quantity and condition cannot be cleared. Status changes "
        "only by dispose_sealed. Returns what get_sealed returns.",
        _object({"id": _ID, **_SEALED_PURCHASE}, ("id",)),
        _update_sealed, _prepare_update_sealed),
    ToolSpec(
        "dispose_sealed",
        f"Move sealed entries to a status. The moves allowed are: {_SEALED_STATUS_RULE}. "
        "With one id, a move not allowed is refused, and quantity below the entry's splits "
        "that many off into a new entry. With several, the entries that cannot move are "
        "passed over. Returns disposed and skipped ids.",
        _object({"ids": {"type": "array", "items": _ID, "minItems": 1},
                 "status": {**_STRING, "enum": _SEALED_STATUSES},
                 "sale_price": {"type": "number"}, "quantity": _SEALED_QUANTITY},
                ("ids", "status")),
        _dispose_sealed),
    ToolSpec(
        "delete_sealed",
        "Delete a sealed entry for good. To record that it was sold, traded or the like, use "
        "dispose_sealed. Cards from opening it stay.",
        _object({"id": _ID}, ("id",)), _delete_sealed),
    ToolSpec(
        "open_sealed",
        "Open one unit of a product: its known cards join the collection as owned copies and "
        "its sealed sub-products join the sealed collection. sealed_collection_id names the "
        "owned entry that is opened; without it, an owned entry of the product is used if "
        "there is one, and otherwise none is recorded unless track_in_sealed is true (then "
        "with purchase_price and purchase_date). condition is the cards', default Near Mint. "
        "Returns batch_id, cards_added, sealed_added and errors. A Jumpstart booster is "
        "opened by theme instead: give deck_name (from get_sealed_product) and "
        "sealed_collection_id; every card of the theme is added or none, and batch_id, "
        "cards_added, theme and variation are returned.",
        _object({"sealed_product_uuid": _STRING, "sealed_collection_id": _ID,
                 "condition": _SEALED_CONDITION, "track_in_sealed": {"type": "boolean"},
                 "purchase_price": {"type": "number"}, "purchase_date": _STRING,
                 "deck_name": _STRING},
                ("sealed_product_uuid",)),
        _open_sealed),
)
