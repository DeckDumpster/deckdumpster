"""The jumpstart builder's calls: native FastAPI handlers."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request

from mtg_collector.native_reply import Json, respond_to_body, tenant_opener


def jumpstart_find_card(get_conn, data: dict):
    """Search cards with jumpstart-style filters."""
    from mtg_collector.services.jumpstart import find_cards

    conn = get_conn()
    try:
        results = find_cards(conn, data)
    finally:
        conn.close()
    return Json(results)


def jumpstart_printings_by_name(get_conn, data: dict):
    """Resolve card names to owned printing set_code/collector_number."""
    from mtg_collector.services.jumpstart import printings_by_name

    names = data.get("names", [])
    if not names:
        return Json({"error": "names array is required"}, 400)
    conn = get_conn()
    try:
        results = printings_by_name(conn, names)
    finally:
        conn.close()
    return Json(results)


def jumpstart_sql_search(get_conn, data: dict):
    """Search owned cards using a SQL WHERE clause for jumpstart building."""
    where_clause = data.get("where_clause", "")
    if not where_clause:
        return Json({"error": "where_clause is required"}, 400)
    if ";" in where_clause:
        return Json({"error": "Semicolons are not allowed in WHERE clauses."}, 400)
    if re.search(r"\b(ATTACH|DETACH|PRAGMA)\b", where_clause, re.IGNORECASE):
        return Json({"error": "Only read-only WHERE clauses are allowed."}, 400)

    conn = get_conn()

    where = f"({where_clause})"
    params = []
    sql = f"""SELECT col.id, col.printing_id, col.finish, col.condition,
                     p.set_code, p.collector_number, p.rarity, p.image_uri,
                     c.name, c.type_line, c.mana_cost, c.cmc,
                     c.oracle_id, c.oracle_text,
                     (SELECT MIN(CASE p2.rarity
                        WHEN 'common' THEN 1 WHEN 'uncommon' THEN 2
                        WHEN 'rare' THEN 3 WHEN 'mythic' THEN 4 ELSE 5 END)
                      FROM printings p2 WHERE p2.oracle_id = c.oracle_id) AS min_rarity_rank
              FROM collection col
              JOIN printings p ON col.printing_id = p.printing_id
              JOIN cards c ON p.oracle_id = c.oracle_id
              WHERE col.status = 'owned'
                AND {where}
              ORDER BY c.cmc, c.name
              LIMIT 200"""

    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception as e:
        conn.close()
        return Json({"error": f"SQL error: {e}"}, 400)

    # Dedup by oracle_id; override rarity with lowest across all printings
    rank_to_rarity = {1: "common", 2: "uncommon", 3: "rare", 4: "mythic"}
    seen = set()
    results = []
    for row in rows:
        oid = row["oracle_id"]
        if oid in seen:
            continue
        seen.add(oid)
        d = dict(row)
        rank = d.pop("min_rarity_rank", None)
        if rank and rank in rank_to_rarity:
            d["rarity"] = rank_to_rarity[rank]
        results.append(d)
        if len(results) >= 50:
            break

    conn.close()
    return Json(results)


def jumpstart_insert_deck(get_conn, data: dict):
    """Create a Jumpstart idea deck with expected cards."""
    from mtg_collector.services.jumpstart import JumpstartRefused, insert_deck

    conn = get_conn()
    try:
        result = insert_deck(conn, data)
        conn.commit()
    except JumpstartRefused as e:
        return Json({"error": str(e)}, e.status)
    finally:
        conn.close()
    return Json(result, 201)


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.post("/api/jumpstart/find-card")
    async def find_card(request: Request):
        return await respond_to_body(request, lambda data: jumpstart_find_card(get_conn, data))

    @router.post("/api/jumpstart/printings-by-name")
    async def printings_by_name(request: Request):
        return await respond_to_body(request, lambda data: jumpstart_printings_by_name(get_conn, data))

    @router.post("/api/jumpstart/sql-search")
    async def sql_search(request: Request):
        return await respond_to_body(request, lambda data: jumpstart_sql_search(get_conn, data))

    @router.post("/api/jumpstart/insert-deck")
    async def insert_deck(request: Request):
        return await respond_to_body(request, lambda data: jumpstart_insert_deck(get_conn, data))

    return router
