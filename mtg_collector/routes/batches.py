"""Batches (multi-tenancy N3): native FastAPI handlers.

``/api/batches*`` and ``/api/corner-batches*``, its alias for listing, reading
and assigning. The logic lives in plain functions of ``(get_conn, ...)``
returning a ``Json``; the native routes call them, and so does what is left of
``CrackPackHandler``.
"""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Request

from mtg_collector.db.card_rules import with_rules
from mtg_collector.db.schema import init_db
from mtg_collector.native_reply import (
    Json,
    params,
    request_tenant_id,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.routes.ingest import ingest_step
from mtg_collector.services import ingest


def batches_list(get_conn, query: dict | None) -> Json:
    """List all batches with optional type filter."""
    from mtg_collector.db.models import BatchRepository

    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        batch_type = query["type"][0] if query and "type" in query else None
        return Json(BatchRepository(conn).list_all(batch_type=batch_type))


def batch_cards(get_conn, tenant_id, batch_id: int) -> Json:
    """Get cards in a batch."""
    from mtg_collector.db.models import BatchRepository

    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        repo = BatchRepository(conn)
        batch = repo.get(batch_id)
        if not batch:
            return Json({"error": "Batch not found"}, 404)
        cards = with_rules(conn, repo.get_cards(batch_id))
        for card in cards:
            # As the deck, binder and box card lists send them: prices as strings.
            card["tcg_price"] = None if card["tcg_price"] is None else str(card["tcg_price"])
            card["ck_price"] = None if card["ck_price"] is None else str(card["ck_price"])
        photos = ingest.batch_photos(conn, tenant_id, batch_id)
    return Json({"batch": batch, "cards": cards, "photos": photos})


def batch_delete(get_conn, batch_id: int) -> Json:
    """Delete a batch and the cards it added.

    404 for an unknown batch, 409 once any of its cards or packs has moved.
    """
    return ingest_step(get_conn, ingest.delete_batch, batch_id)


def batch_assign_deck(get_conn, batch_id: int, data: dict) -> Json:
    """Retroactively assign a batch's cards to a deck."""
    return ingest_step(
        get_conn, ingest.assign_batch_to_deck, batch_id, data.get("deck_id"),
        data.get("deck_zone", "mainboard"),
        answer=lambda assigned: {"ok": True, "assigned": assigned})


def batch_update(get_conn, batch_id: int, data: dict) -> Json:
    """Update batch metadata (name, product_type, set_code, notes)."""
    return ingest_step(get_conn, ingest.update_batch, batch_id, data,
                       answer=lambda updated: {"ok": True, "updated": updated})


def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/batches")
    @router.get("/api/corner-batches")
    def listing(request: Request):
        return respond(request, batches_list(get_conn, params(request)))

    @router.get("/api/batches/{batch_id:int}/cards")
    @router.get("/api/corner-batches/{batch_id:int}/cards")
    def cards(request: Request, batch_id: int):
        return respond(request, batch_cards(get_conn, request_tenant_id(), batch_id))

    @router.post("/api/batches/{batch_id:int}/assign-deck")
    @router.post("/api/corner-batches/{batch_id:int}/assign-deck")
    async def assign_deck(request: Request, batch_id: int):
        return await respond_to_body(
            request, lambda data: batch_assign_deck(get_conn, batch_id, data))

    @router.post("/api/batches/{batch_id:int}/update")
    async def update(request: Request, batch_id: int):
        return await respond_to_body(
            request, lambda data: batch_update(get_conn, batch_id, data))

    @router.delete("/api/batches/{batch_id:int}")
    def delete(request: Request, batch_id: int):
        return respond(request, batch_delete(get_conn, batch_id))

    return router
