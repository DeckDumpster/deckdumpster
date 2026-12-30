"""Orders: native FastAPI handlers.

``/api/orders*`` and the three order import steps under ``/api/order``. The logic
lives in plain functions returning a ``Json``; the native routes call them. The steps the /mcp tools share are in
``services/ingest.py``.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import asdict

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.db.card_rules import with_rules
from mtg_collector.db.models import OrderRepository, PrintingRepository
from mtg_collector.db.schema import init_db
from mtg_collector.native_reply import (
    Json,
    params,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.routes.ingest import ingest_step
from mtg_collector.services import ingest


def orders_list(get_conn, query: dict) -> Json:
    """List orders with card counts: all, or those the query's filters keep."""
    numbers = [n for v in query.get("order_numbers", []) for n in v.split(",") if n]
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        try:
            orders = OrderRepository(conn).list_all(
                source=query.get("source", [None])[0],
                order_numbers=numbers or None,
                pending=query.get("pending", [""])[0].lower() in ("1", "true"),
                since=query.get("since", [None])[0])
        except ValueError:
            return Json({"error": "since must be an ISO date, YYYY-MM-DD"}, 400)
    return Json(orders)


def order_cards(get_conn, order_id: int) -> Json:
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        return Json(with_rules(conn, OrderRepository(conn).get_order_cards(order_id)))


def order_get(get_conn, order_id: int) -> Json:
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        order = OrderRepository(conn).get(order_id)
    if order is None:
        return Json({"error": "Not found"}, 404)
    return Json(asdict(order))


def order_update(get_conn, order_id: int, data: dict) -> Json:
    """Update order metadata (partial update)."""
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        try:
            updated = OrderRepository(conn).update_fields(order_id, data)
        except ValueError as e:
            return Json({"error": str(e)}, 400)
        if not updated:
            return Json({"error": "Not found"}, 404)
        conn.commit()
    return Json({"ok": True})


def order_delete(get_conn, order_id: int) -> Json:
    """Delete an order under the rule the /mcp `delete_order` tool follows."""
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        try:
            deleted = OrderRepository(conn).delete(order_id)
        except ValueError as e:
            return Json({"error": str(e)}, 409)
        if not deleted:
            return Json({"error": "order not found"}, 404)
        conn.commit()
    return Json({"deleted": order_id})


def order_add_card(get_conn, order_id: int, data: dict) -> Json:
    """Add a new card to an existing order."""
    printing_id = data.get("printing_id")
    if not printing_id:
        return Json({"error": "printing_id is required"}, 400)
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        try:
            finish = data.get("finish")
            if finish is None:
                # Non-foil unless the printing comes only otherwise; an unknown
                # printing is add_card's to refuse.
                printing = PrintingRepository(conn).get(printing_id)
                finishes = printing.finishes if printing else []
                finish = finishes[0] if finishes and "nonfoil" not in finishes else "nonfoil"
            new_id = OrderRepository(conn).add_card(
                order_id, printing_id, finish,
                data.get("condition", "Near Mint"), data.get("purchase_price"))
        except LookupError as e:
            return Json({"error": str(e)}, 404)
        except ValueError as e:
            return Json({"error": str(e)}, 400)
        conn.commit()
    return Json({"id": new_id})


def order_receive(get_conn, order_id: int, data: dict | None) -> Json:
    """Mark an order's ordered cards as owned: all, or the body's ``card_ids``."""
    card_ids = data.get("card_ids") if data else None
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        count = OrderRepository(conn).receive_order(order_id, card_ids=card_ids)
        conn.commit()
    return Json({"received": count})


def order_parse(data: dict) -> Json:
    """Parse order text into structured data."""
    return Json(ingest.parse_orders(data))


def order_resolve(get_conn, data: dict) -> Json:
    """Resolve parsed orders against the local card database."""
    return ingest_step(
        get_conn, ingest.resolve_order_data,
        data.get("orders", []), data.get("corrections", []))


def order_commit(get_conn, data: dict) -> Json:
    """Commit resolved orders to the database."""
    return ingest_step(get_conn, ingest.commit_order_data, data)


def order_create(get_conn, data: dict) -> Json:
    """Record an order typed by hand on the Orders page."""
    return ingest_step(get_conn, ingest.create_hand_order, data)


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/orders")
    def listed(request: Request):
        return respond(request, orders_list(get_conn, params(request)))

    @router.post("/api/orders")
    async def create(request: Request):
        return await respond_to_body(request, lambda data: order_create(get_conn, data))

    @router.put("/api/orders/{order_id:int}")
    async def update(request: Request, order_id: int):
        return await respond_to_body(
            request, lambda data: order_update(get_conn, order_id, data))

    @router.delete("/api/orders/{order_id:int}")
    def delete(request: Request, order_id: int):
        return respond(request, order_delete(get_conn, order_id))

    # Where a route takes the segment as text, int() of it refuses a non-number (500).
    @router.get("/api/orders/{order_id:path}/cards")
    def cards(request: Request, order_id: str):
        return respond(request, order_cards(get_conn, int(order_id)))

    @router.get("/api/orders/{order_id:path}")
    def get(request: Request, order_id: str):
        if not order_id.isdigit():
            raise ValueError(f"not an order id: {order_id!r}")
        return respond(request, order_get(get_conn, int(order_id)))

    # The bare path is the empty segment, refused the same way.
    @router.post("/api/orders/add-card")
    @router.post("/api/orders/{order_id:path}/add-card")
    async def add_card(request: Request):
        number = int(request.path_params.get("order_id", ""))
        return await respond_to_body(
            request, lambda data: order_add_card(get_conn, number, data))

    @router.post("/api/orders/receive")
    @router.post("/api/orders/{order_id:path}/receive")
    async def receive(request: Request):
        number = int(request.path_params.get("order_id", ""))
        # The body is optional.
        raw = await request.body()
        data = None
        if raw:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                return respond(request, Json({"error": "Invalid JSON"}, 400))
        return respond(request, await run_in_threadpool(order_receive, get_conn, number, data))

    @router.post("/api/order/parse")
    async def parse(request: Request):
        return await respond_to_body(request, order_parse)

    @router.post("/api/order/resolve")
    async def resolve(request: Request):
        return await respond_to_body(request, lambda data: order_resolve(get_conn, data))

    @router.post("/api/order/commit")
    async def commit(request: Request):
        return await respond_to_body(request, lambda data: order_commit(get_conn, data))

    return router
