"""Order tools."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date

from mtg_collector.db.models import (
    CubeRepository,
    Order,
    OrderRepository,
)
from mtg_collector.db.order_fields import SHIPPING_STATUSES
from mtg_collector.mcp_server import (
    _ID,
    _NULLABLE_NUMBER,
    _NULLABLE_STRING,
    _STRING,
    _STRING_LIST,
    Refusal,
    ToolSpec,
    _object,
    _offered_finish,
    _patch,
    _refuse_unknown_keys,
    _Tenant,
    _unknown_cube,
)
from mtg_collector.utils import CONDITIONS

_ORDER_COPY_FIELDS = (
    "printing_id", "name", "set_code", "set_name", "collector_number", "rarity",
    "image_uri", "finish", "condition", "status", "purchase_price", "acquired_at",
)


def _require_order(repo: OrderRepository, order_id: int) -> None:
    if repo.get(order_id) is None:
        raise Refusal("order not found")


def _order_document(repo: OrderRepository, order_id: int) -> dict:
    """The order and its copies, as the Order detail page shows them."""
    order = repo.get(order_id)
    if order is None:
        raise Refusal("order not found")
    return {
        "order": asdict(order),
        "copies": [
            {"copy_id": c["id"], **{k: c[k] for k in _ORDER_COPY_FIELDS}}
            for c in repo.get_order_cards(order_id)
        ],
    }


def _add_lines(conn, order_id: int, args: dict) -> None:
    """Add the call's lines as ordered copies, held by its cube_id where it names one."""
    cube_id = args.get("cube_id")
    cubes = CubeRepository(conn)
    if cube_id is not None and cubes.get(int(cube_id)) is None:
        raise _unknown_cube(cube_id)
    repo = OrderRepository(conn)
    copy_ids = []
    for line in args["lines"]:
        finish = _offered_finish(conn, line["printing_id"], line.get("finish"))
        for _ in range(int(line.get("qty", 1))):
            copy_ids.append(repo.add_card(
                order_id, line["printing_id"], finish,
                line.get("condition", "Near Mint"), line.get("price")))
    if cube_id is not None:
        cubes.hold_copies(int(cube_id), copy_ids)


def _list_orders(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        try:
            orders = OrderRepository(conn).list_all(
                source=args.get("source"), order_numbers=args.get("order_numbers"),
                pending=bool(args.get("pending")), since=args.get("since"))
        except ValueError:
            raise Refusal("since must be an ISO date, YYYY-MM-DD") from None
        return {"orders": orders}


def _get_order(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return _order_document(OrderRepository(conn), int(args["id"]))


def _create_order(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        order = Order(id=None, **{k: args.get(k) for k in OrderRepository.EDITABLE_FIELDS})
        existing = repo.find(order.order_number, order.seller_name)
        if existing is not None:
            raise Refusal(
                f"order number {order.order_number!r} from this seller is already order "
                f"{existing.id}; add copies to it with add_order_copies")
        try:
            order_id = repo.create(order)
        except ValueError as e:
            raise Refusal(str(e)) from None
        _add_lines(conn, order_id, args)
        return _order_document(repo, order_id)


def _prepare_update_order(args: dict) -> dict:
    _refuse_unknown_keys(args, "update_order", ("id", *OrderRepository.EDITABLE_FIELDS))
    delivery = args.get("estimated_delivery")
    if delivery:
        try:
            date.fromisoformat(delivery)
        except (TypeError, ValueError):
            raise Refusal("estimated_delivery must be an ISO date, YYYY-MM-DD, or empty") from None
    return args


def _update_order(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        _require_order(repo, order_id)
        try:
            repo.update_fields(order_id, _patch(args))
        except ValueError as e:
            raise Refusal(str(e)) from None
        return _order_document(repo, order_id)


def _add_order_copies(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        _require_order(repo, order_id)
        _add_lines(conn, order_id, args)
        return _order_document(repo, order_id)


def _receive_order(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    copy_ids = args.get("copy_ids")
    if copy_ids is not None:
        copy_ids = [int(i) for i in copy_ids]
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        _require_order(repo, order_id)
        received = repo.receive_order(order_id, card_ids=copy_ids)
        return {"received": received, **_order_document(repo, order_id)}


def _delete_order(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    with tenant.transaction() as conn:
        try:
            if not OrderRepository(conn).delete(order_id):
                raise Refusal("order not found")
        except ValueError as e:
            raise Refusal(str(e)) from None
    return {"deleted": order_id}


_ORDER_PROPERTIES = {
    **{name: _NULLABLE_STRING for name in OrderRepository.EDITABLE_FIELDS},
    **{name: _NULLABLE_NUMBER for name in ("subtotal", "shipping", "tax", "total")},
    "shipping_status": {"type": ["string", "null"], "enum": [*SHIPPING_STATUSES, None]},
}
_ORDER_LINES = {
    "type": "array",
    "minItems": 1,
    "items": _object(
        {
            "printing_id": _STRING,
            "finish": _STRING,
            "condition": {**_STRING, "enum": list(CONDITIONS)},
            "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
            "price": _NULLABLE_NUMBER,
        },
        ("printing_id",),
    ),
}
_ORDER_LINES_HELP = (
    "Each line adds qty (default 1) ordered copies of a printing_id, at price each "
    "(stored as the purchase price); condition defaults to Near Mint, and finish to the "
    "printing's only finish (a printing with several needs finish given). Any bad line "
    "refuses the whole call and nothing is added."
)
_ORDER_CUBE_HELP = (
    "With cube_id, that cube holds every copy this call creates from the start, on order "
    "(as hold_cube_copies would), and keeps it when received; an unknown cube refuses the "
    "whole call. Without it, the new copies are held by nothing."
)


TOOLS = (
    ToolSpec(
        "list_orders",
        "Orders, newest first, as the Orders page lists them: its fields, card_count "
        "and ordered_count (how many of its copies have not arrived). With no filters, "
        "every order; filters given together all apply.",
        _object({
            "source": _STRING,
            "order_numbers": _STRING_LIST,
            "pending": {"type": "boolean"},
            "since": {**_STRING, "description": "ISO date; orders dated on or after it"},
        }), _list_orders),
    ToolSpec(
        "get_order",
        "One order: its fields under order, and under copies every copy on it, each with "
        f"copy_id, {', '.join(_ORDER_COPY_FIELDS)}.",
        _object({"id": _ID}, ("id",)), _get_order),
    ToolSpec(
        "create_order",
        "Record an order and its copies, which are ordered until receive_order. "
        f"{_ORDER_LINES_HELP} {_ORDER_CUBE_HELP} An order_number already recorded for the "
        "same seller_name is refused. Returns what get_order returns.",
        _object({**_ORDER_PROPERTIES, "lines": _ORDER_LINES, "cube_id": _ID}, ("lines",)),
        _create_order),
    ToolSpec(
        "update_order",
        "Change an order's fields. Partial: an absent key is left unchanged, and null (or "
        "an empty string, for a text field) clears it. shipping_status is not_confirmed, "
        "shipped or canceled; tracking_number and tracking_url are separate fields (\"Shipped "
        "With Tracking: AC092646\" is shipped with tracking_number AC092646); "
        "estimated_delivery is an ISO date. The copies are untouched, except that "
        "shipping_status canceled cancels the order: its copies still on order are released "
        "(received copies stay) and the order is kept. Returns what get_order returns.",
        _object({"id": _ID, **_ORDER_PROPERTIES}, ("id",)),
        _update_order, _prepare_update_order),
    ToolSpec(
        "add_order_copies",
        f"Add copies to an order. {_ORDER_LINES_HELP} {_ORDER_CUBE_HELP} Returns what "
        "get_order returns.",
        _object({"id": _ID, "lines": _ORDER_LINES, "cube_id": _ID}, ("id", "lines")),
        _add_order_copies),
    ToolSpec(
        "receive_order",
        "Mark an order's ordered copies as arrived: they become owned. Without copy_ids, "
        "all of them; with copy_ids, only those (an id that is not an ordered copy of "
        "this order is passed over). Returns received, the number that changed, and what "
        "get_order returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id",)),
        _receive_order),
    ToolSpec(
        "delete_order",
        "Delete an order. Refused, naming the count, while any of its copies is still "
        "ordered: receive_order or delete_copy them first. Copies that have arrived stay "
        "in the collection, no longer under an order.",
        _object({"id": _ID}, ("id",)), _delete_order),
)
