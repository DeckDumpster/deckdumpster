"""Saved drafts: what `/draft` previews and saves, deleting one, and its pull list."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.access import drafts_enabled
from mtg_collector.db.models import DraftRepository
from mtg_collector.native_reply import Json, params, respond, tenant_opener
from mtg_collector.services.drafts import MAX_BYTES, DraftRefused, preview_draft, save_draft
from mtg_collector.services.pull_list import pull_list, tick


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


def _view(query: dict) -> dict:
    """The view a pull list's address asks for: ?back=1&seat=0&left_out=1&sort=name."""
    one = {key: values[0] for key, values in query.items()}
    if "seat" in one and not one["seat"].isdigit():
        raise ValueError("seat is a player's seat number")
    return {"back": one.get("back") == "1", "left_out": one.get("left_out") == "1",
            "seat": int(one["seat"]) if "seat" in one else None,
            "by_name": one.get("sort") == "name"}


def draft_pull(get_conn, draft_id: int, query: dict, body: bytes | None) -> Json:
    """GET /api/drafts/<id>/pull reads the list; POST {"line", "ticked"} ticks one line of
    it.  The address says the view either way."""
    conn = get_conn()
    try:
        view = _view(query)
        if body is None:
            result = pull_list(conn, draft_id, **view)
        else:
            data = json.loads(body)
            if (not isinstance(data, dict) or not isinstance(data.get("line"), str)
                    or not isinstance(data.get("ticked"), bool)):
                raise ValueError("line and ticked are required")
            result = tick(conn, draft_id, data["line"], data["ticked"], **view)
            conn.commit()
    except ValueError as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    if result is None:
        return Json({"error": "Draft not found"}, 404)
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

    @router.get("/api/drafts/{draft_id:int}/pull")
    def read_pull(request: Request, draft_id: int):
        return respond(request, draft_pull(get_conn, draft_id, params(request), None))

    @router.post("/api/drafts/{draft_id:int}/pull")
    async def tick_pull(request: Request, draft_id: int):
        body = await request.body()
        return respond(request, await run_in_threadpool(
            draft_pull, get_conn, draft_id, params(request), body))

    @router.delete("/api/drafts/{draft_id:int}")
    def delete(request: Request, draft_id: int):
        return respond(request, draft_delete(get_conn, draft_id))

    return router
