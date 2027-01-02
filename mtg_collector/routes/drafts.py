"""Drafts: reading drafts and packs, receiving drafts from the virtual table,
what `/draft` previews and saves, deleting one, and its pull list."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.access import drafts_enabled
from mtg_collector.db.models import DraftRepository
from mtg_collector.native_reply import Json, params, respond, tenant_opener
from mtg_collector.services.drafts import (
    MAX_BYTES,
    MAX_TABLE_DRAFT_BYTES,
    DraftConflict,
    DraftNotFound,
    DraftRefused,
    parse_table_draft,
    preview_draft,
    put_table_draft,
    save_draft,
)
from mtg_collector.services.pull_list import pull_list, tick
from mtg_collector.tenancy import Forbidden, SingleTenantResolver, bind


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


def draft_list(get_conn, query: dict) -> Json:
    """GET /api/drafts[?cube_id=<id>]."""
    raw = (query.get("cube_id") or [None])[0]
    cube_id = None
    if raw is not None:
        if not raw.isdigit() or int(raw) < 1:
            return Json({"error": "cube_id must be a positive integer"}, 400)
        cube_id = int(raw)
    conn = get_conn()
    try:
        return Json(DraftRepository(conn).list_all(cube_id=cube_id))
    finally:
        conn.close()


def draft_get(get_conn, draft_id: int) -> Json:
    """GET /api/drafts/<id>."""
    conn = get_conn()
    try:
        draft = DraftRepository(conn).get(draft_id)
    finally:
        conn.close()
    if draft is None:
        return Json({"error": "Draft not found"}, 404)
    return Json(draft)


def _table_put(get_conn, resolver, table_id: str, body: bytes) -> Json:
    """PUT /api/play/drafts/<table_id>: validate, resolve owner, upsert draft and packs."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError, UnicodeDecodeError):
        return Json({"error": "invalid draft payload"}, 400)
    try:
        parsed = parse_table_draft(table_id, data)
    except DraftRefused as e:
        return Json({"error": str(e)}, 400)
    try:
        tenant = resolver.resolve_owner(parsed["owner"])
    except Forbidden as e:
        return Json({"error": str(e)}, 403)
    with bind(tenant):
        conn = get_conn()
        try:
            result = put_table_draft(conn, parsed)
            conn.commit()
        except DraftNotFound as e:
            conn.rollback()
            return Json({"error": str(e)}, 404)
        except DraftConflict as e:
            conn.rollback()
            return Json({"error": str(e)}, 409)
        except DraftRefused as e:
            conn.rollback()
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


def create_router(db_path: str, resolver=None) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)
    owner_resolver = resolver or SingleTenantResolver()

    @router.get("/api/drafts")
    def list_drafts(request: Request):
        return respond(request, draft_list(get_conn, params(request)))

    @router.get("/api/drafts/{draft_id:int}")
    def get_draft(request: Request, draft_id: int):
        return respond(request, draft_get(get_conn, draft_id))

    @router.put("/api/play/drafts/{table_id}")
    async def play_put(request: Request, table_id: str):
        if not request.scope.get("mtgc.table_writer"):
            return respond(request, Json({"error": "unauthorized"}, 401))
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_TABLE_DRAFT_BYTES:
                return respond(request, Json({"error": "request body is too large"}, 413))
            chunks.append(chunk)
        body = b"".join(chunks)
        return respond(request, await run_in_threadpool(
            _table_put, get_conn, owner_resolver, table_id, body))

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
