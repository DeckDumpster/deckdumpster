"""Wishlist: native FastAPI handlers.

The logic lives in plain functions returning a ``Json``; the native routes call
them. The writes the /mcp tools
share are in ``db/wishlist_writes.py``.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.db.models import WishlistRepository
from mtg_collector.db.schema import init_db
from mtg_collector.db.wishlist_writes import WishlistRefused, add_entry, update_entry
from mtg_collector.native_reply import (
    Json,
    params,
    respond,
    respond_to_body,
    tenant_opener,
)


def wishlist_list(get_conn, query: dict) -> Json:
    """List wishlist entries."""
    conn = get_conn()
    init_db(conn)

    repo = WishlistRepository(conn)
    fulfilled_param = query.get("fulfilled", [""])[0]
    fulfilled = None
    if fulfilled_param == "true":
        fulfilled = True
    elif fulfilled_param == "false":
        fulfilled = False

    name = query.get("name", [""])[0] or None
    limit_str = query.get("limit", [""])[0]
    limit = int(limit_str) if limit_str else None

    entries = repo.list_all(fulfilled=fulfilled, name=name, limit=limit)
    conn.close()
    return Json(entries)


def wishlist_get(get_conn, wid: int) -> Json:
    """One wishlist entry."""
    conn = get_conn()
    try:
        init_db(conn)
        entry = WishlistRepository(conn).view(wid)
    finally:
        conn.close()

    if entry is None:
        return Json({"error": "Not found"}, 404)
    return Json(entry)


def wishlist_add(get_conn, data: dict) -> Json:
    """Add a wishlist entry."""
    conn = get_conn()
    try:
        init_db(conn)
        entry = add_entry(conn, data, "server")
        conn.commit()
    except WishlistRefused as e:
        return Json({"error": str(e)}, e.status)
    finally:
        conn.close()
    return Json(entry)


def wishlist_bulk_add(get_conn, data: dict) -> Json:
    """Bulk-add cards to the wishlist."""
    cards = data.get("cards", [])
    if not cards:
        return Json({"added": [], "errors": []})

    conn = get_conn()
    try:
        init_db(conn)

        added = []
        errors = []

        for item in cards:
            name = (item.get("name") or "").strip()
            try:
                added.append(add_entry(conn, item, "server"))
            except Exception as exc:
                errors.append({"name": name, "error": str(exc)})

        conn.commit()
    finally:
        conn.close()
    return Json({"added": added, "errors": errors})


def wishlist_update(get_conn, wid: int, data: dict) -> Json:
    """Change a wishlist entry (partial update)."""
    conn = get_conn()
    try:
        init_db(conn)
        entry = update_entry(conn, wid, data)
        conn.commit()
    except WishlistRefused as e:
        return Json({"error": str(e)}, e.status)
    finally:
        conn.close()

    if entry is None:
        return Json({"error": "Not found"}, 404)
    return Json(entry)


def wishlist_delete(get_conn, wid: int) -> Json:
    """Delete a wishlist entry."""
    conn = get_conn()
    try:
        init_db(conn)
        deleted = WishlistRepository(conn).delete(wid)
        conn.commit()
    finally:
        conn.close()

    if deleted:
        return Json({"ok": True})
    return Json({"error": "Not found"}, 404)


def wishlist_fulfill(get_conn, wid: int) -> Json:
    """Mark a wishlist entry as fulfilled."""
    conn = get_conn()
    try:
        init_db(conn)
        fulfilled = WishlistRepository(conn).fulfill(wid)
        conn.commit()
    finally:
        conn.close()

    if fulfilled:
        return Json({"ok": True})
    return Json({"error": "Not found"}, 404)


# ===== Native routes =====

async def _respond_to_add(request: Request, act):
    """The two adds answer 400 to no body at all, where ``parse_body`` raises."""
    try:
        data = json.loads(await request.body())
    except json.JSONDecodeError:
        return respond(request, Json({"error": "Invalid JSON"}, 400))
    return respond(request, await run_in_threadpool(act, data))


def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/wishlist")
    def listed(request: Request):
        return respond(request, wishlist_list(get_conn, params(request)))

    @router.post("/api/wishlist")
    async def add(request: Request):
        return await _respond_to_add(request, lambda data: wishlist_add(get_conn, data))

    @router.post("/api/wishlist/bulk")
    async def bulk_add(request: Request):
        return await _respond_to_add(request, lambda data: wishlist_bulk_add(get_conn, data))

    @router.get("/api/wishlist/{wid:int}")
    def get(request: Request, wid: int):
        return respond(request, wishlist_get(get_conn, wid))

    @router.put("/api/wishlist/{wid:int}")
    async def update(request: Request, wid: int):
        return await respond_to_body(
            request, lambda data: wishlist_update(get_conn, wid, data))

    # Where a route takes the segment as text, int() of it refuses a non-number (500).
    @router.delete("/api/wishlist/{wid:path}")
    def delete(request: Request, wid: str):
        return respond(request, wishlist_delete(get_conn, int(wid)))

    @router.post("/api/wishlist/fulfill")
    @router.post("/api/wishlist/{wid:path}/fulfill")
    def fulfill(request: Request):
        wid = request.path_params.get("wid", "")
        return respond(request, wishlist_fulfill(get_conn, int(wid)))

    return router
