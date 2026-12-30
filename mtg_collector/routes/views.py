"""Saved collection views (multi-tenancy N3): native FastAPI handlers.

The logic lives in plain functions returning a ``Json``; the native routes call
them, and so does what is left of ``CrackPackHandler``.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request

from mtg_collector.db.models import CollectionView, CollectionViewRepository
from mtg_collector.native_reply import Json, respond, respond_to_body, tenant_opener


def views_list(get_conn) -> Json:
    conn = get_conn()
    result = Json(CollectionViewRepository(conn).list_all())
    conn.close()
    return result


def view_get(get_conn, view_id: int) -> Json:
    conn = get_conn()
    view = CollectionViewRepository(conn).get(view_id)
    conn.close()
    if view is None:
        return Json({"error": "View not found"}, 404)
    return Json(view)


def view_create(get_conn, data: dict) -> Json:
    name = data.get("name")
    filters_json = data.get("filters_json")
    if not name:
        return Json({"error": "name is required"}, 400)
    if filters_json is None:
        return Json({"error": "filters_json is required"}, 400)
    conn = get_conn()
    repo = CollectionViewRepository(conn)
    if isinstance(filters_json, dict):
        filters_json = json.dumps(filters_json)
    view = CollectionView(
        id=None, name=name, description=data.get("description"),
        filters_json=filters_json,
    )
    try:
        view_id = repo.add(view)
        conn.commit()
        result = repo.get(view_id)
    finally:
        conn.close()
    return Json(result, 201)


def view_update(get_conn, view_id: int, data: dict) -> Json:
    conn = get_conn()
    repo = CollectionViewRepository(conn)
    try:
        if not repo.get(view_id):
            return Json({"error": "View not found"}, 404)
        if "filters_json" in data and isinstance(data["filters_json"], dict):
            data["filters_json"] = json.dumps(data["filters_json"])
        repo.update(view_id, data)
        conn.commit()
        result = repo.get(view_id)
    finally:
        conn.close()
    return Json(result)


def view_delete(get_conn, view_id: int) -> Json:
    conn = get_conn()
    repo = CollectionViewRepository(conn)
    try:
        if not repo.delete(view_id):
            return Json({"error": "View not found"}, 404)
        conn.commit()
    finally:
        conn.close()
    return Json({"ok": True})


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/views")
    def listed(request: Request):
        return respond(request, views_list(get_conn))

    @router.post("/api/views")
    async def create(request: Request):
        return await respond_to_body(request, lambda data: view_create(get_conn, data))

    @router.get("/api/views/{view_id:int}")
    def get(request: Request, view_id: int):
        return respond(request, view_get(get_conn, view_id))

    @router.put("/api/views/{view_id:int}")
    async def update(request: Request, view_id: int):
        return await respond_to_body(
            request, lambda data: view_update(get_conn, view_id, data))

    @router.delete("/api/views/{view_id:int}")
    def delete(request: Request, view_id: int):
        return respond(request, view_delete(get_conn, view_id))

    return router
