"""The settings of one person, their name, and the link shortener."""

from __future__ import annotations

from fastapi import APIRouter, Request

from mtg_collector.db import registry
from mtg_collector.native_reply import (
    Json,
    params,
    request_tenant_id,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.services.account_name import read_name, write_name


def get_settings(get_conn) -> Json:
    from mtg_collector.db.schema import init_db
    conn = get_conn()
    init_db(conn)
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return Json({row["key"]: row["value"] for row in rows})


def put_settings(get_conn, data: dict) -> Json:
    from mtg_collector.db.schema import init_db
    conn = get_conn()
    try:
        init_db(conn)
        for key, value in data.items():
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (str(key), str(value)),
            )
        conn.commit()
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    finally:
        conn.close()
    return Json({row["key"]: row["value"] for row in rows})


def put_name(tenant_id: str | None, data: dict) -> Json:
    if tenant_id is None:
        return Json({"error": "this site has no accounts"}, 404)
    name = data.get("name")
    if not isinstance(name, str):
        return Json({"error": "name is required"}, 400)
    try:
        return Json(write_name(tenant_id, name))
    except registry.NameNotAllowed as e:
        return Json({"error": str(e)}, 400)
    except registry.NameTaken as e:
        return Json({"error": str(e)}, 409)


def shorten(params: dict) -> Json:
    import requests

    url = params.get("url", [""])[0]
    shorteners = [
        ("https://da.gd/s", {"url": url}),
        ("https://is.gd/create.php", {"format": "simple", "url": url}),
    ]
    for base, qs in shorteners:
        try:
            resp = requests.get(base, params=qs, timeout=5)
            short = resp.text.strip()
            if resp.ok and short.startswith("http"):
                return Json({"short_url": short})
        except Exception:
            continue
    return Json({"error": "Shortening failed"}, 502)


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/settings")
    def read(request: Request):
        return respond(request, get_settings(get_conn))

    @router.put("/api/settings")
    async def write(request: Request):
        return await respond_to_body(request, lambda data: put_settings(get_conn, data))

    @router.get("/api/name")
    def read_own_name(request: Request):
        return respond(request, Json(read_name(request_tenant_id())))

    @router.put("/api/name")
    async def write_own_name(request: Request):
        tenant_id = request_tenant_id()
        return await respond_to_body(request, lambda data: put_name(tenant_id, data))

    @router.post("/api/shorten")
    def short(request: Request):
        return respond(request, shorten(params(request)))

    return router
