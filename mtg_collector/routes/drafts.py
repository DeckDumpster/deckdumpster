"""Saved drafts: what `/draft` previews and saves, and deleting one."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.access import drafts_enabled
from mtg_collector.db.models import DraftRepository
from mtg_collector.native_reply import Json, respond, tenant_opener
from mtg_collector.services.drafts import MAX_BYTES, DraftRefused, preview_draft, save_draft


def _write(get_conn, body: bytes, save: bool) -> Json:
    """POST /api/drafts/preview and /api/drafts: {"draft", "replace"?, "restore"?}."""
    if not drafts_enabled():
        return Json({"error": "Saving drafts is turned off on this site."}, 403)
    if len(body) > MAX_BYTES:
        return Json({"error": "This link is damaged: it is too long."}, 400)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or "draft" not in data:
        return Json({"error": "This link is damaged: it is not a draft."}, 400)
    conn = get_conn()
    try:
        if save:
            result = save_draft(conn, data["draft"], data.get("replace", []),
                                data.get("restore", []))
            conn.commit()
        else:
            result = preview_draft(conn, data["draft"])
    except DraftRefused as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json(result)


def draft_delete(get_conn, draft_id: int) -> Json:
    conn = get_conn()
    try:
        result = DraftRepository(conn).delete(draft_id)
        if result is None:
            return Json({"error": "Draft not found"}, 404)
        conn.commit()
    finally:
        conn.close()
    return Json(result)


def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.post("/api/drafts/preview")
    async def preview(request: Request):
        body = await request.body()
        return respond(request, await run_in_threadpool(_write, get_conn, body, False))

    @router.post("/api/drafts")
    async def save(request: Request):
        body = await request.body()
        return respond(request, await run_in_threadpool(_write, get_conn, body, True))

    @router.delete("/api/drafts/{draft_id:int}")
    def delete(request: Request, draft_id: int):
        return respond(request, draft_delete(get_conn, draft_id))

    return router
