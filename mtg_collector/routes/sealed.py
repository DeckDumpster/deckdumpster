"""Sealed products: native FastAPI handlers.

``/api/sealed*`` and ``/api/products``, a set's booster products. The logic lives
in plain functions returning a ``Json``; the native routes call them. The steps the /mcp tools share are in
``services/sealed.py``.
"""

from __future__ import annotations

import contextlib
import re

from fastapi import APIRouter, Request

from mtg_collector.db.models import (
    SealedCollectionRepository,
    SealedProductRepository,
)
from mtg_collector.db.schema import init_db
from mtg_collector.native_reply import (
    Json,
    params,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.services import sealed
from mtg_collector.services.card_reads import NO_BOOSTER_DATA
from mtg_collector.services.pack_generator import PackGenerator


def booster_products(generator: PackGenerator | None, set_code: str) -> Json:
    """The booster products a set has."""
    if not generator:
        return Json({"error": NO_BOOSTER_DATA}, 503)
    if not set_code:
        return Json({"error": "Missing 'set' parameter"}, 400)
    return Json(generator.list_products(set_code))


def _answer(get_conn, action) -> Json:
    """``action(conn)``, committed, or its refusal."""
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        try:
            result = action(conn)
            conn.commit()
        except sealed.SealedRefused as e:
            return Json({"error": str(e), **e.extra}, e.status)
    return Json(result)


# ── Products (reference data) ──


def products_search(get_conn, query: dict) -> Json:
    """Search/list sealed products."""
    limit = int(query.get("limit", ["50"])[0])
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        return Json(sealed.search_products(
            conn,
            q=query.get("q", [""])[0],
            set_code=query.get("set_code", [""])[0],
            category=query.get("category", [""])[0],
            limit=limit,
        ))


def product_sets(get_conn) -> Json:
    """List sets that have sealed products."""
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        return Json(SealedProductRepository(conn).list_sets_with_products())


def product_detail(get_conn, uuid: str) -> Json:
    return _answer(get_conn, lambda conn: sealed.product_detail(conn, uuid))


def product_contents(get_conn, uuid: str) -> Json:
    """Preview the card contents of a sealed product."""
    return _answer(get_conn, lambda conn: sealed.product_contents(conn, uuid))


def from_tcgplayer(get_conn, data: dict) -> Json:
    """Look up a sealed product by TCGPlayer product ID or URL."""
    raw = data.get("product_id") or data.get("url") or ""
    # Extract numeric product ID from URL or raw input
    # URL format: https://www.tcgplayer.com/product/529964/...
    match = re.search(r"(?:product/)?(\d+)", str(raw))
    if not match:
        return Json({"error": "Could not extract product ID"}, 400)

    tcg_id = match.group(1)
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        product = SealedProductRepository(conn).get_by_tcgplayer_id(tcg_id)
        if not product:
            return Json({"error": f"No sealed product with TCGPlayer ID {tcg_id}"}, 404)
        row = conn.execute(
            "SELECT set_name FROM sets WHERE set_code = ?", (product.set_code,)).fetchone()
        set_name = row["set_name"] if row else None

    return Json({
        "uuid": product.uuid,
        "name": product.name,
        "set_code": product.set_code,
        "set_name": set_name,
        "category": product.category,
        "subtype": product.subtype,
        "tcgplayer_product_id": product.tcgplayer_product_id,
        "card_count": product.card_count,
        "release_date": product.release_date,
        "image_url": sealed.image_url(product.tcgplayer_product_id),
        "purchase_url_tcgplayer": product.purchase_url_tcgplayer,
        "purchase_url_cardkingdom": product.purchase_url_cardkingdom,
    })


# ── Prices ──


def price_history(get_conn, tcgplayer_product_id: str) -> Json:
    """Price time series for a sealed product."""
    with contextlib.closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT low_price, mid_price, high_price, market_price, direct_low_price, observed_at "
            "FROM sealed_prices WHERE tcgplayer_product_id = ? ORDER BY observed_at",
            (tcgplayer_product_id,),
        ).fetchall()
    return Json([dict(r) for r in rows])


def prices_status(get_conn) -> Json:
    """Info about cached sealed prices."""
    with contextlib.closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT MAX(observed_at) as last_date, COUNT(DISTINCT tcgplayer_product_id) as product_count "
            "FROM sealed_prices"
        ).fetchone()
    return Json({
        "available": row["last_date"] is not None,
        "last_date": row["last_date"],
        "product_count": row["product_count"],
    })


# ── The sealed collection ──


def collection_list(get_conn, query: dict) -> Json:
    filters = {
        name: query.get(name, [""])[0] or None
        for name in ("set_code", "category", "subtype", "status")
    }
    return _answer(get_conn, lambda conn: sealed.list_entries(conn, **filters))


def collection_stats(get_conn) -> Json:
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        return Json(SealedCollectionRepository(conn).stats())


def collection_add(get_conn, data: dict) -> Json:
    return _answer(get_conn, lambda conn: sealed.add_entry(conn, data))


def collection_update(get_conn, entry_id: int, data: dict) -> Json:
    def update(conn):
        sealed.update_entry(conn, entry_id, data)
        return {"ok": True}

    return _answer(get_conn, update)


def collection_dispose(get_conn, entry_id: int, data: dict) -> Json:
    """Transition a sealed collection entry's status."""
    new_status = data.get("new_status")
    if not new_status:
        return Json({"error": "new_status required"}, 400)

    with contextlib.closing(get_conn()) as conn:
        try:
            init_db(conn)
            repo = SealedCollectionRepository(conn)

            qty = data.get("quantity")
            if qty is not None:
                qty = int(qty)
            repo.dispose(
                entry_id, new_status,
                sale_price=data.get("sale_price"),
                quantity=qty,
            )
            conn.commit()
        except ValueError as e:
            return Json({"error": str(e)}, 400)
    return Json({"ok": True})


def collection_bulk_dispose(get_conn, data: dict) -> Json:
    """Bulk-transition sealed collection entries' status."""
    ids = data.get("ids", [])
    if not ids:
        return Json({"error": "ids array required"}, 400)
    new_status = data.get("new_status")
    if not new_status:
        return Json({"error": "new_status required"}, 400)

    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        repo = SealedCollectionRepository(conn)
        result = repo.bulk_dispose(ids, new_status, sale_price=data.get("sale_price"))
        conn.commit()
    return Json({
        "disposed": len(result["disposed"]),
        "skipped": len(result["skipped"]),
        "disposed_ids": result["disposed"],
        "skipped_ids": result["skipped"],
    })


def collection_delete(get_conn, entry_id: int) -> Json:
    with contextlib.closing(get_conn()) as conn:
        init_db(conn)
        deleted = SealedCollectionRepository(conn).delete(entry_id)
        conn.commit()
    if deleted:
        return Json({"ok": True})
    return Json({"error": "Not found"}, 404)


def open_product(get_conn, data: dict) -> Json:
    """Open a sealed product: add its cards to the collection."""
    return _answer(get_conn, lambda conn: sealed.open_product(conn, data))


def jumpstart_crack(get_conn, data: dict) -> Json:
    """Crack a Jumpstart booster: name the theme, add its cards, mark the entry opened.

    Body: {sealed_collection_id, deck_name, set_code, condition?}
    """
    return _answer(get_conn, lambda conn: sealed.crack_jumpstart(conn, data))


# ===== Native routes =====

def create_router(db_path: str, generator: PackGenerator | None) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/products")
    def booster(request: Request):
        set_code = params(request).get("set", [""])[0]
        return respond(request, booster_products(generator, set_code))

    @router.get("/api/sealed/products")
    def search(request: Request):
        return respond(request, products_search(get_conn, params(request)))

    @router.get("/api/sealed/products/sets")
    def sets(request: Request):
        return respond(request, product_sets(get_conn))

    @router.get("/api/sealed/products/{uuid:path}/contents")
    def contents(request: Request, uuid: str):
        return respond(request, product_contents(get_conn, uuid))

    @router.get("/api/sealed/products/{uuid:path}")
    def detail(request: Request, uuid: str):
        return respond(request, product_detail(get_conn, uuid))

    @router.post("/api/sealed/from-tcgplayer")
    async def lookup(request: Request):
        return await respond_to_body(request, lambda data: from_tcgplayer(get_conn, data))

    @router.get("/api/sealed/prices-status")
    def status(request: Request):
        return respond(request, prices_status(get_conn))

    @router.get("/api/sealed/prices/{tcgplayer_product_id:path}")
    def prices(request: Request, tcgplayer_product_id: str):
        return respond(request, price_history(get_conn, tcgplayer_product_id))

    @router.get("/api/sealed/collection")
    def entries(request: Request):
        return respond(request, collection_list(get_conn, params(request)))

    @router.get("/api/sealed/collection/stats")
    def stats(request: Request):
        return respond(request, collection_stats(get_conn))

    @router.post("/api/sealed/collection")
    async def add(request: Request):
        return await respond_to_body(request, lambda data: collection_add(get_conn, data))

    @router.post("/api/sealed/collection/bulk-dispose")
    async def bulk_dispose(request: Request):
        return await respond_to_body(
            request, lambda data: collection_bulk_dispose(get_conn, data))

    # int() of the segment refuses a non-number (500), after the body or ?confirm.
    @router.post("/api/sealed/collection/dispose")
    @router.post("/api/sealed/collection/{entry_id:path}/dispose")
    async def dispose(request: Request):
        entry_id = request.path_params.get("entry_id", "")
        return await respond_to_body(
            request, lambda data: collection_dispose(get_conn, int(entry_id), data))

    @router.put("/api/sealed/collection/{entry_id:path}")
    async def update(request: Request, entry_id: str):
        return await respond_to_body(
            request, lambda data: collection_update(get_conn, int(entry_id), data))

    @router.delete("/api/sealed/collection/{entry_id:path}")
    def delete(request: Request, entry_id: str):
        if params(request).get("confirm", [""])[0] != "true":
            return respond(request, Json({"error": "Must pass ?confirm=true"}, 400))
        return respond(request, collection_delete(get_conn, int(entry_id)))

    @router.post("/api/sealed/open")
    async def opened(request: Request):
        return await respond_to_body(request, lambda data: open_product(get_conn, data))

    @router.post("/api/sealed/jumpstart-crack")
    async def crack(request: Request):
        return await respond_to_body(request, lambda data: jumpstart_crack(get_conn, data))

    return router
