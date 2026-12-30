"""Boxes (multi-tenancy N3): native FastAPI handlers."""

from __future__ import annotations

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.cli.crack_pack_server import CrackPackHandler
from mtg_collector.db.card_rules import with_rules
from mtg_collector.db.models import Box, BoxNotFound, BoxRepository
from mtg_collector.native_reply import Json, params, parse_body, respond, tenant_opener

_METHODS = ["GET", "POST", "PUT", "DELETE"]


def boxes(get_conn, method: str, path: str, params: dict, read_body):
    """/api/boxes[/:id[/cards[/move]]] -- CRUDL plus the copies in a box.  A move
    targets the box named; POST /api/binders/:id/cards/move targets a binder.

    ``read_body()`` is the request body, a ``Json`` refusing it, or None once the
    caller has answered for itself; None is then returned.
    """
    parts = path[len("/api/boxes"):].strip("/").split("/")
    bid, rest = parts[0], tuple(parts[1:])
    if bid and not bid.isdigit() or rest not in ((), ("cards",), ("cards", "move")):
        return Json({"error": "Not found"}, 404)
    body = None
    if method in ("POST", "PUT") or (method == "DELETE" and rest):
        body = read_body()
        if body is None or isinstance(body, Json):
            return body
    conn = get_conn()
    try:
        try:
            status, out = _boxes_dispatch(
                BoxRepository(conn), method, int(bid) if bid else None, rest, body,
                params.get("q", [None])[0])
        except BoxNotFound:
            status, out = 404, {"error": "Box not found"}
        except ValueError as e:
            # A refused placement is a conflict; a refused field is a bad request.
            status, out = (409 if rest else 400), {"error": str(e)}
        if status < 300:
            conn.commit()
        else:
            conn.rollback()
    finally:
        conn.close()
    return Json(out, status)


def _boxes_dispatch(repo, method, bid, rest, body, q=None):
    not_allowed = (405, {"error": "Method not allowed"})
    if body is not None and not isinstance(body, dict):
        return 400, {"error": "the body must be a JSON object"}
    if bid is None:
        if method == "GET":
            return 200, repo.list_all(q)
        if method == "POST":
            new_id = repo.add(Box(id=None, name=body.get("name"),
                                  description=body.get("description")))
            return 201, repo.get(new_id)
        return not_allowed
    box = repo.get(bid)
    if box is None:
        raise BoxNotFound(bid)
    if not rest:
        if method == "GET":
            return 200, box
        if method == "PUT":
            repo.update(bid, body)
            return 200, repo.get(bid)
        if method == "DELETE":
            repo.delete(bid)
            return 200, {"ok": True}
        return not_allowed
    if method == "GET" and rest == ("cards",):
        return 200, CrackPackHandler._finish_deck_cards(with_rules(repo.conn, repo.get_cards(bid)))
    if method not in ("POST", "DELETE") or (method == "DELETE" and rest != ("cards",)):
        return not_allowed
    ids = body.get("collection_ids")
    if not isinstance(ids, list) or not ids or not all(
            isinstance(i, int) and not isinstance(i, bool) for i in ids):
        return 400, {"error": "collection_ids must be a list of copy ids"}
    if method == "DELETE":
        count = repo.remove_cards(bid, ids)
    elif rest == ("cards",):
        count = repo.add_cards(bid, ids)
    else:
        count = repo.move_cards(ids, bid)
    return 200, {"ok": True, "count": count}


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.api_route("/api/boxes", methods=_METHODS)
    @router.api_route("/api/boxes/{rest:path}", methods=_METHODS)
    async def boxes_routes(request: Request):
        raw = await request.body()
        result = await run_in_threadpool(
            boxes, get_conn, request.method, request.scope["raw_path"].decode("latin-1"),
            params(request), lambda: parse_body(raw))
        return respond(request, result)

    return router
