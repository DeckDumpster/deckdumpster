"""Cubes: native FastAPI handlers."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.native_reply import Json, params, parse_body, respond, tenant_opener
from mtg_collector.services.card_reads import card_details
from mtg_collector.services.table_cubes import table_cube, table_cubes

_METHODS = ["GET", "POST", "PUT", "DELETE"]


def cube_page(repo, cube_id: int) -> dict:
    """The cube's document, and ``printings``: ``card_detail`` of each printing its lines and
    loose copies show and of each you have a copy of among its cards, with those ``copies``.
    So the page's card modal opens whole. The page alone reads them; the /mcp cube tools
    answer the document without."""
    from mtg_collector.db.models import CollectionRepository

    cube = repo.document(cube_id)
    entries = cube["lines"] + cube["not_on_list"]
    shown = sorted({(e["set_code"], e["collector_number"]) for e in entries if e["set_code"]})
    cards = sorted({e["oracle_id"] for e in entries})
    ids = [row["printing_id"] for row in repo.conn.execute(
        """SELECT p.printing_id FROM json_each(?) want
             JOIN printings p ON p.set_code = want.value ->> 0
                             AND p.collector_number = want.value ->> 1
           UNION
           SELECT p.printing_id FROM json_each(?) card
             JOIN printings p ON p.oracle_id = card.value
             JOIN collection c ON c.printing_id = p.printing_id
            WHERE c.status IN ('owned', 'ordered', 'listed')
            ORDER BY 1""",
        (json.dumps(shown), json.dumps(cards)))]
    cards, copies = card_details(repo.conn, ids), CollectionRepository(repo.conn).copies_by_printing(ids)
    return {**cube, "printings": [{**cards[i], "copies": copies[i]} for i in ids]}


def cubes(get_conn, method: str, path: str, params: dict, read_body):
    """/api/cubes[/:id[/list | /paste | /build | /hold | /release | /swap | /add-packs
    | /remove-packs | /lines/:oracle_id]] -- CRUDL plus the list ops.  DELETE takes packs=detach|delete.

    ``read_body()`` is the request body, a ``Json`` refusing it, or None once the
    caller has answered for itself; None is then returned.
    """
    parts = path[len("/api/cubes"):].strip("/").split("/") if path != "/api/cubes" else [""]
    cid = parts[0]
    action = parts[1] if len(parts) > 1 else ""
    oracle_id = parts[2] if len(parts) > 2 else ""
    shape = (action, bool(oracle_id))
    if cid and not cid.isdigit() or len(parts) > 3 or shape not in (
            ("", False), ("list", False), ("build", False), ("hold", False),
            ("release", False), ("swap", False), ("add-packs", False), ("remove-packs", False),
            ("paste", False), ("lines", True)):
        return Json({"error": "Not found"}, 404)
    body = None
    if method in ("POST", "PUT"):
        body = read_body()
        if body is None or isinstance(body, Json):
            return body
    from mtg_collector.db.models import CubePasteError, CubeRepository
    conn = get_conn()
    try:
        repo = CubeRepository(conn)
        try:
            status, out = _cubes_dispatch(
                repo, method, int(cid) if cid else None, action, oracle_id, body,
                (params or {}).get("packs", [None])[0],
                (params or {}).get("q", [None])[0])
        except CubePasteError as e:
            conn.rollback()
            return Json({"error": "Some lines could not be resolved",
                         "details": e.details}, 400)
        except ValueError as e:
            conn.rollback()
            return Json({"error": str(e)}, 400)
        conn.commit()
    finally:
        conn.close()
    return Json(out, status)


def _cubes_dispatch(repo, method, cid, action, oracle_id, body, packs=None, q=None):
    not_allowed = (405, {"error": "Method not allowed"})
    if method in ("POST", "PUT") and not isinstance(body, dict):
        raise ValueError("the body must be a JSON object")
    if cid is None:
        if method == "GET":
            return 200, repo.list_all(q=q)
        if method == "POST":
            return 201, cube_page(repo, repo.add(body))
        return not_allowed
    if repo.get(cid) is None:
        return 404, {"error": "Cube not found"}
    if action == "list":
        if method != "PUT" or not isinstance(body.get("lines"), list):
            return (400, {"error": "PUT {lines: [...]} sets the whole list"}) \
                if method == "PUT" else not_allowed
        repo.set_list(cid, body["lines"])
    elif action == "paste":
        if method != "POST":
            return not_allowed
        if not isinstance(body.get("decklist"), str):
            raise ValueError("decklist is required")
        repo.set_list_from_text(cid, body["decklist"])
    elif action == "build":
        if method != "POST":
            return not_allowed
        for key in ("set_code", "no_basics", "qty"):
            if key not in body:
                raise ValueError(f"{key} is required")
        repo.build_from_rule(cid, body["set_code"], body["no_basics"], body["qty"])
    elif action in ("hold", "release"):
        ids = body.get("copy_ids")
        if method != "POST":
            return not_allowed
        if not isinstance(ids, list) or not all(
                isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise ValueError("copy_ids must be a list of copy ids")
        (repo.hold_copies if action == "hold" else repo.release_copies)(cid, ids)
    elif action == "swap":
        if method != "POST":
            return not_allowed
        repo.swap_copies(cid, body.get("swaps"))
    elif action in ("add-packs", "remove-packs"):
        ids = body.get("deck_ids")
        if method != "POST":
            return not_allowed
        if not isinstance(ids, list) or not ids or not all(
                isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise ValueError("deck_ids must be a list of deck ids")
        (repo.add_packs if action == "add-packs" else repo.remove_packs)(cid, ids)
    elif action == "lines":
        if method != "PUT":
            return not_allowed
        if not isinstance(body.get("qty"), int):
            raise ValueError("qty is required")
        repo.set_line(cid, oracle_id, body["qty"], body.get("printing_id"))
    elif method == "GET":
        return 200, cube_page(repo, cid)
    elif method == "PUT":
        repo.update(cid, body)
    elif method == "DELETE":
        if packs is None:
            raise ValueError("packs=detach|delete is required")
        repo.delete(cid, packs)
        return 200, {"deleted": cid}
    else:
        return not_allowed
    return 200, cube_page(repo, cid)


def table_listing(get_conn):
    conn = get_conn()
    cubes = table_cubes(conn)
    conn.close()
    return Json(cubes)


def table_read(get_conn, cube_id: int):
    conn = get_conn()
    cube = table_cube(conn, cube_id)
    conn.close()
    if cube is None:
        return Json({"error": "Cube not found"}, 404)
    return Json(cube)


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    # What the virtual table's own page reads (table_access.py).
    @router.get("/api/play/cubes")
    def play_listing(request: Request):
        return respond(request, table_listing(get_conn))

    @router.get("/api/play/cubes/{cube_id:int}")
    def play_read(request: Request, cube_id: int):
        return respond(request, table_read(get_conn, cube_id))

    @router.api_route("/api/cubes", methods=_METHODS)
    @router.api_route("/api/cubes{rest:path}", methods=_METHODS)
    async def cubes_routes(request: Request):
        raw = await request.body()
        result = await run_in_threadpool(
            cubes, get_conn, request.method, request.scope["raw_path"].decode("latin-1"),
            params(request), lambda: parse_body(raw))
        return respond(request, result)

    return router
