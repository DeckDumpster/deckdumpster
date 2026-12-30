"""Binders (multi-tenancy N3): native FastAPI handlers.

The logic lives in plain functions returning a ``Json``; the native routes call
them, and so does what is left of ``CrackPackHandler``.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from mtg_collector.cli.crack_pack_server import CrackPackHandler
from mtg_collector.db.card_rules import with_rules
from mtg_collector.db.models import Binder, BinderNotFound, BinderRepository
from mtg_collector.native_reply import (
    Json,
    params,
    respond,
    respond_to_body,
    tenant_opener,
)


def binders_list(get_conn, query: dict) -> Json:
    conn = get_conn()
    repo = BinderRepository(conn)
    result = Json(repo.list_all(query.get("q", [None])[0]))
    conn.close()
    return result


def binder_get(get_conn, binder_id: int) -> Json:
    conn = get_conn()
    binder = BinderRepository(conn).get(binder_id)
    conn.close()
    if binder is None:
        return Json({"error": "Binder not found"}, 404)
    return Json(binder)


def binder_create(get_conn, data: dict) -> Json:
    conn = get_conn()
    repo = BinderRepository(conn)
    binder = Binder(
        id=None, name=data.get("name"), description=data.get("description"),
        color=data.get("color"), binder_type=data.get("binder_type"),
        storage_location=data.get("storage_location"),
        slots_per_page=data.get("slots_per_page"),
    )
    try:
        binder_id = repo.add(binder)
        conn.commit()
        result = repo.get(binder_id)
    except ValueError as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json(result, 201)


def binder_update(get_conn, binder_id: int, data: dict) -> Json:
    conn = get_conn()
    repo = BinderRepository(conn)
    try:
        if not repo.get(binder_id):
            return Json({"error": "Binder not found"}, 404)
        repo.update(binder_id, data)
        conn.commit()
        result = repo.get(binder_id)
    except ValueError as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json(result)


def binder_delete(get_conn, binder_id: int) -> Json:
    conn = get_conn()
    repo = BinderRepository(conn)
    try:
        if not repo.delete(binder_id):
            return Json({"error": "Binder not found"}, 404)
        conn.commit()
    finally:
        conn.close()
    return Json({"ok": True})


def binder_cards(get_conn, binder_id: int) -> Json:
    conn = get_conn()
    repo = BinderRepository(conn)
    cards = CrackPackHandler._finish_deck_cards(with_rules(conn, repo.get_cards(binder_id)))
    conn.close()
    return Json(cards)


def binder_set_position(get_conn, binder_id: int, collection_id: int, data: dict) -> Json:
    if "page" not in data or "slot" not in data:
        return Json({"error": "page and slot are required"}, 400)
    conn = get_conn()
    try:
        BinderRepository(conn).set_position(binder_id, collection_id,
                                            data["page"], data["slot"])
        conn.commit()
    except BinderNotFound as e:
        return Json({"error": str(e)}, 404)
    except ValueError as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json({"ok": True})


def _copy_call(get_conn, data: dict, act) -> Json:
    """Run ``act(repo, collection_ids)`` and answer with the number it changed."""
    collection_ids = data.get("collection_ids", [])
    if not collection_ids:
        return Json({"error": "collection_ids is required"}, 400)
    conn = get_conn()
    try:
        count = act(BinderRepository(conn), collection_ids)
        conn.commit()
    except BinderNotFound as e:
        return Json({"error": str(e)}, 404)
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True, "count": count})


def binder_add_cards(get_conn, binder_id: int, data: dict) -> Json:
    return _copy_call(get_conn, data, lambda repo, ids: repo.add_cards(binder_id, ids))


def binder_remove_cards(get_conn, binder_id: int, data: dict) -> Json:
    return _copy_call(get_conn, data, lambda repo, ids: repo.remove_cards(binder_id, ids))


def binder_move_cards(get_conn, binder_id: int, data: dict) -> Json:
    return _copy_call(get_conn, data, lambda repo, ids: repo.move_cards(ids, binder_id))


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/binders")
    def listed(request: Request):
        return respond(request, binders_list(get_conn, params(request)))

    @router.post("/api/binders")
    async def create(request: Request):
        return await respond_to_body(request, lambda data: binder_create(get_conn, data))

    @router.get("/api/binders/{binder_id:int}")
    def get(request: Request, binder_id: int):
        return respond(request, binder_get(get_conn, binder_id))

    @router.put("/api/binders/{binder_id:int}")
    async def update(request: Request, binder_id: int):
        return await respond_to_body(
            request, lambda data: binder_update(get_conn, binder_id, data))

    @router.delete("/api/binders/{binder_id:int}")
    def delete(request: Request, binder_id: int):
        return respond(request, binder_delete(get_conn, binder_id))

    @router.get("/api/binders/{binder_id:int}/cards")
    def cards(request: Request, binder_id: int):
        return respond(request, binder_cards(get_conn, binder_id))

    @router.post("/api/binders/{binder_id:int}/cards")
    async def add_cards(request: Request, binder_id: int):
        return await respond_to_body(
            request, lambda data: binder_add_cards(get_conn, binder_id, data))

    @router.delete("/api/binders/{binder_id:int}/cards")
    async def remove_cards(request: Request, binder_id: int):
        return await respond_to_body(
            request, lambda data: binder_remove_cards(get_conn, binder_id, data))

    @router.post("/api/binders/{binder_id:int}/cards/move")
    async def move_cards(request: Request, binder_id: int):
        return await respond_to_body(
            request, lambda data: binder_move_cards(get_conn, binder_id, data))

    @router.put("/api/binders/{binder_id:int}/cards/{collection_id:int}")
    async def set_position(request: Request, binder_id: int, collection_id: int):
        return await respond_to_body(
            request,
            lambda data: binder_set_position(get_conn, binder_id, collection_id, data))

    return router
