"""Catalogue reads: sets, cards, printings, prices, sheets and pack generation.

The logic lives in plain functions returning a ``Json``; the native routes call
them. What the /mcp tools share is in ``services/card_reads.py``.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.db.card_entry import owned_copies, shown_printing
from mtg_collector.db.set_value import set_value_cards
from mtg_collector.native_reply import (
    Json,
    params,
    raw_path,
    request_tenant_id,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.services import friends_cards
from mtg_collector.services.card_reads import (
    NO_BOOSTER_DATA,
    SetNotCached,
    booster_pack,
    booster_sheets,
    card_detail,
    parse_set_browse_request,
    price_history,
    set_browse_page,
)
from mtg_collector.services.pack_generator import PackGenerator, UnknownSheet
from mtg_collector.services.page_params import PageParamError


def booster_set_list(generator: PackGenerator | None) -> Json:
    """Sets that have MTGJSON **booster data** — not every set that exists.

    `PackGenerator.list_sets()` reads `mtgjson_booster_configs`, so a set
    with no booster config is silently absent: Commander decks, Secret
    Lairs, Jumpstart-style products, most supplemental releases. That is
    correct for its caller, which needs a set you can open a pack from:
    `boosters.html` (/crack and /sheets). It would break on a rename,
    which is why this endpoint kept its path when `/api/sets/index` was added under it.

    For "every set the app has cards for", use `/api/sets/index` (whole
    rows, completion counts) or `/api/cached-sets` (code + name only).
    Neither goes through MTGJSON booster data.
    """
    if not generator:
        return Json({"error": NO_BOOSTER_DATA}, 503)
    return Json([{"code": code, "name": name} for code, name in generator.list_sets()])


def sets_index(get_conn) -> Json:
    """Every locally cached set with its completion counts, newest first.

    Backs the `/sets` page. Unpaginated: 993 sets qualify in prod and the
    set count is small and bounded, unlike collection rows.

    The population is `cards_fetched_at IS NOT NULL`, *not* `/api/sets` —
    that one is booster-data-only and drops any set without a booster
    config, which is most of what a binder holds.

    The query does no per-set work; see `db/set_index.py` for why that is
    load-bearing (21,460 ms as correlated subqueries, 39 ms aggregated
    once and joined).
    """
    from mtg_collector.db import set_index

    conn = get_conn()
    try:
        rows = set_index.set_index(conn)
    finally:
        conn.close()
    return Json(rows)


def cached_sets(get_conn) -> Json:
    """All sets whose card list has been fully cached."""
    conn = get_conn()
    cursor = conn.execute(
        "SELECT set_code, set_name FROM sets WHERE cards_fetched_at IS NOT NULL ORDER BY set_name"
    )
    result = [{"code": row["set_code"], "name": row["set_name"]} for row in cursor]
    conn.close()
    return Json(result)


def search_suggest(get_conn, params: dict, me: str | None = None) -> Json:
    """Return autocomplete suggestions for a search keyword's value.

    Restricted to the user's actual collection corpus — suggestions only
    include values present on printings the user owns. Free-text keys
    (oracle, flavor) aren't supported because suggesting substrings
    from those isn't useful.
    """
    key = params.get("key", [""])[0].lower().strip()
    prefix = params.get("prefix", [""])[0].strip()
    limit = 12

    conn = get_conn()
    suggestions: list = []

    if key == "friend":
        # "any" and the friends by name; nothing while there is no one to name.
        names = friends_cards.friend_names(me)
        for name, hint in ([("any", "Any friend")] if names else []) + [(n, "Friend") for n in names]:
            if name.casefold().startswith(prefix.casefold()):
                suggestions.append({"value": name, "label": name, "hint": hint})

    elif key == "added":
        aliases = [
            ("today",     "today",     "Today (local)"),
            ("yesterday", "yesterday", "Yesterday (local)"),
            ("7d",        "7d",        "7 days ago"),
            ("30d",       "30d",       "30 days ago"),
            ("90d",       "90d",       "90 days ago"),
            ("1y",        "1y",        "1 year ago"),
        ]
        plow = prefix.lower()
        for value, label, hint in aliases:
            if not prefix or value.startswith(plow):
                suggestions.append({"value": value, "label": label, "hint": hint})
        for row in conn.execute(
            "SELECT DISTINCT SUBSTR(acquired_at, 1, 4) AS y FROM collection "
            "WHERE acquired_at IS NOT NULL ORDER BY y DESC"
        ):
            y = row["y"]
            if y and (not prefix or y.startswith(prefix)):
                suggestions.append({"value": y, "label": y, "hint": "Year"})
        for row in conn.execute(
            "SELECT DISTINCT SUBSTR(acquired_at, 1, 7) AS ym FROM collection "
            "WHERE acquired_at IS NOT NULL ORDER BY ym DESC LIMIT 36"
        ):
            ym = row["ym"]
            if ym and (not prefix or ym.startswith(prefix)):
                suggestions.append({"value": ym, "label": ym, "hint": "Month"})

    elif key in ("artist", "a"):
        like = f"%{prefix}%"
        for row in conn.execute(
            "SELECT DISTINCT p.artist FROM printings p "
            "INNER JOIN collection c ON c.printing_id = p.printing_id "
            "WHERE p.artist IS NOT NULL AND p.artist LIKE ? COLLATE NOCASE "
            "ORDER BY p.artist LIMIT ?",
            (like, limit),
        ):
            artist = row[0]
            # Wrap in quotes if the artist name has whitespace.
            value = f'"{artist}"' if " " in artist else artist
            suggestions.append({"value": value, "label": artist, "hint": "Artist"})

    elif key in ("keyword", "kw"):
        like = f"%{prefix}%"
        for row in conn.execute(
            "SELECT DISTINCT je.value AS kw FROM cards card "
            "INNER JOIN printings p ON p.oracle_id = card.oracle_id "
            "INNER JOIN collection c ON c.printing_id = p.printing_id, "
            "json_each(card.keywords) je "
            "WHERE card.keywords IS NOT NULL AND card.keywords != '[]' "
            "AND je.value LIKE ? COLLATE NOCASE "
            "ORDER BY kw LIMIT ?",
            (like, limit),
        ):
            kw = row["kw"]
            value = f'"{kw}"' if " " in kw else kw
            suggestions.append({"value": value, "label": kw, "hint": "Keyword"})

    elif key == "set":
        like = f"%{prefix}%"
        plow = prefix.lower()
        for row in conn.execute(
            "SELECT DISTINCT p.set_code, s.set_name FROM printings p "
            "INNER JOIN collection c ON c.printing_id = p.printing_id "
            "LEFT JOIN sets s ON s.set_code = p.set_code "
            "WHERE p.set_code LIKE ? OR s.set_name LIKE ? COLLATE NOCASE "
            "ORDER BY s.set_name LIMIT ?",
            (like, like, limit),
        ):
            code = (row["set_code"] or "").lower()
            if not code or (prefix and not code.startswith(plow) and plow not in (row["set_name"] or "").lower()):
                continue
            suggestions.append({"value": code, "label": code.upper(),
                                "hint": row["set_name"] or ""})

    elif key == "deck":
        like = f"%{prefix}%"
        for row in conn.execute(
            "SELECT id, name FROM decks WHERE name LIKE ? COLLATE NOCASE "
            "ORDER BY name LIMIT ?",
            (like, limit),
        ):
            name = row["name"] or ""
            value = f'"{name}"' if " " in name else name
            suggestions.append({"value": value, "label": name, "hint": "Deck"})

    elif key == "binder":
        like = f"%{prefix}%"
        for row in conn.execute(
            "SELECT id, name FROM binders WHERE name LIKE ? COLLATE NOCASE "
            "ORDER BY name LIMIT ?",
            (like, limit),
        ):
            name = row["name"] or ""
            value = f'"{name}"' if " " in name else name
            suggestions.append({"value": value, "label": name, "hint": "Binder"})

    elif key == "box":
        for row in conn.execute(
            "SELECT id, name FROM boxes WHERE name LIKE ? COLLATE NOCASE "
            "ORDER BY name LIMIT ?",
            (f"%{prefix}%", limit),
        ):
            name = row["name"]
            value = f'"{name}"' if " " in name else name
            suggestions.append({"value": value, "label": name, "hint": "Box"})

    elif key == "cube":
        for row in conn.execute(
            "SELECT id, name FROM cubes WHERE name LIKE ? COLLATE NOCASE "
            "ORDER BY name LIMIT ?",
            (f"%{prefix}%", limit),
        ):
            name = row["name"]
            # A cube term reads a bare number as an id.
            value = f'"{name}"' if " " in name else name
            if name.isdecimal():
                value = str(row["id"])
            suggestions.append({"value": value, "label": name, "hint": "Cube"})

    conn.close()
    return Json(suggestions[:limit])


def sheets(get_conn, generator: PackGenerator | None, set_code: str, product: str,
           sheet: str | None, cards: bool) -> Json:
    if not generator:
        return Json({"error": NO_BOOSTER_DATA}, 503)
    if not set_code or not product:
        return Json({"error": "Missing 'set' or 'product' parameter"}, 400)
    conn = get_conn()
    try:
        result = booster_sheets(generator, conn, set_code, product,
                                sheet=sheet, cards=cards)
    except UnknownSheet as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()

    return Json(result)


def generate(get_conn, generator: PackGenerator | None, data: dict) -> Json:
    if not generator:
        return Json({"error": NO_BOOSTER_DATA}, 503)
    set_code = data.get("set_code", "")
    product = data.get("product", "")
    if not set_code or not product:
        return Json({"error": "Missing set_code or product"}, 400)
    seed = data.get("seed")
    if seed is not None:
        seed = int(seed)
    conn = get_conn()
    result = booster_pack(generator, conn, set_code, product, seed=seed)
    conn.close()

    return Json(result)


def set_value(get_conn, data: dict) -> Json:
    sets = data.get("sets", [])
    if not sets:
        return Json({"error": "Missing 'sets'"}, 400)
    conn = get_conn()
    result = set_value_cards(
        conn, sets, data.get("source", "tcgplayer"), data.get("price_type", "normal"))
    conn.close()
    return Json(result)


def card(get_conn, printing_id: str) -> Json:
    """Return full card data for a single printing by printing_id."""
    conn = get_conn()
    result = card_detail(conn, printing_id)
    conn.close()
    if result is None:
        return Json({"error": "Card not found"}, 404)
    return Json(result)


def card_by_set_cn(get_conn, params: dict) -> Json:
    """Return full card data for a printing looked up by set_code + collector_number."""
    set_code = params.get("set", [""])[0].lower()
    cn = params.get("cn", [""])[0]
    if not set_code or not cn:
        return Json({"error": "Missing set or cn parameter"}, 400)

    from mtg_collector.db.models import PrintingRepository

    conn = get_conn()
    printing = PrintingRepository(conn).get_by_set_cn(set_code, cn)
    result = None if printing is None else card_detail(conn, printing.printing_id)
    conn.close()
    if result is None:
        return Json({"error": "Card not found"}, 404)
    return Json(result)


def card_page_read(get_conn, params: dict) -> Json:
    """The card page's read, for the card a link names: ``set`` and ``cn`` for one
    printing of it, or ``name``. ``printing_id`` is the named printing's, else null.
    With ``friends=1``, ``friends`` says which friends have the card, if any do."""
    from mtg_collector.db.card_page import card_page, oracle_id_of_name
    from mtg_collector.db.models import PrintingRepository

    set_code = params.get("set", [""])[0].lower()
    cn = params.get("cn", [""])[0]
    name = params.get("name", [""])[0]
    if not name and not (set_code and cn):
        return Json({"error": "Missing set and cn, or name"}, 400)
    conn = get_conn()
    printing_id = oracle_id = None
    if name:
        oracle_id = oracle_id_of_name(conn, name)
    else:
        printing = PrintingRepository(conn).get_by_set_cn(set_code, cn)
        if printing is not None:
            printing_id, oracle_id = printing.printing_id, printing.oracle_id
    page = None if oracle_id is None else card_page(conn, oracle_id)
    if not page or not page["printings"]:
        conn.close()
        return Json({"error": "Card not found"}, 404)
    card = card_detail(conn, printing_id or page["printings"][0]["printing_id"])
    result = {"card": card, "printing_id": printing_id, **page, "oracle_id": oracle_id}
    if params.get("friends", [""])[0] == "1":
        friends_cards.mark(conn, request_tenant_id(), [result])
    del result["oracle_id"]
    conn.close()
    return Json(result)


def cards_search(get_conn, params: dict) -> Json:
    """Catalogue cards whose name contains every word of q, owned or not."""
    words = params.get("q", [""])[0].split()
    if not words:
        return Json({"error": "q parameter is required"}, 400)
    conn = get_conn()
    try:
        like = ["c.name LIKE ? ESCAPE '\\'"] * len(words)
        args = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                for w in words]
        rows = conn.execute(
            f"""SELECT c.oracle_id, c.name, c.mana_cost, c.type_line FROM cards c
                 WHERE {' AND '.join(like)}
                   AND EXISTS (SELECT 1 FROM printings p WHERE p.oracle_id = c.oracle_id)
                 ORDER BY c.name LIKE ? DESC, c.name LIMIT 20""",
            [*args, words[0] + "%"]).fetchall()
        owned = owned_copies(conn, [r["oracle_id"] for r in rows])
        found = []
        for r in rows:
            copies = owned[r["oracle_id"]]
            shown = shown_printing(conn, r["oracle_id"], copies)
            found.append({
                **dict(r),
                "printing_id": shown["printing_id"],
                "set_code": shown["set_code"],
                "collector_number": shown["collector_number"],
                "image_uri": shown["image_uri"],
                "owned": sum(copies.values()),
            })
    finally:
        conn.close()
    return Json(found)


def card_by_name(get_conn, params: dict) -> Json:
    """Look up card(s) by name. Searches both oracle and printing names."""
    from mtg_collector.services.card_lookup import cards_by_name

    name = params.get("name", [""])[0].strip()
    if not name:
        return Json({"error": "name parameter is required"}, 400)
    conn = get_conn()
    try:
        results = cards_by_name(conn, name)
    finally:
        conn.close()
    return Json(results)


def printings_by_oracle(get_conn, oracle_id: str) -> Json:
    """Return all printings for an oracle_id with set name and owned count."""
    conn = get_conn()
    # `+` keeps the status term off its index: see docs/agents/queries.md.
    rows = conn.execute(
        """SELECT p.printing_id, p.oracle_id, p.set_code,
                  p.collector_number, p.rarity, p.image_uri, p.finishes,
                  s.set_name,
                  (SELECT COUNT(*) FROM collection c
                   WHERE c.printing_id = p.printing_id
                   AND +c.status = 'owned') as owned_count
           FROM printings p
           JOIN sets s ON p.set_code = s.set_code
           WHERE p.oracle_id = ? AND s.digital = 0
           ORDER BY s.released_at DESC, p.collector_number""",
        (oracle_id,),
    ).fetchall()
    conn.close()
    return Json([dict(r) for r in rows])


def prices_status(get_conn) -> Json:
    conn = get_conn()
    log = conn.execute(
        "SELECT fetched_at FROM price_fetch_log ORDER BY id DESC LIMIT 1"
    ).fetchone()
    count = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
    conn.close()
    if log and count > 0:
        return Json({"available": True, "last_modified": log["fetched_at"]})
    else:
        return Json({"available": False, "last_modified": None})


def card_price_history(get_conn, set_code: str, collector_number: str) -> Json:
    """Return full price time series for a card."""
    conn = get_conn()
    history = price_history(conn, set_code, collector_number)
    conn.close()
    return Json(history)


def set_browse(get_conn, set_code: str, params: dict) -> Json:
    """One set as a binder page: every printing, owned counts, prices."""
    from mtg_collector.db.schema import init_db

    try:
        request = parse_set_browse_request(set_code, params)
    except PageParamError as e:
        return Json({"error": str(e)}, 400)

    conn = get_conn()
    try:
        init_db(conn)
        payload = set_browse_page(conn, *request)
    except SetNotCached as e:
        return Json({"error": str(e)}, 404)
    finally:
        conn.close()

    return Json(payload)


# ===== Native routes =====

def create_router(db_path: str, generator: PackGenerator | None) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    def tail(request: Request, prefix: str) -> str:
        # As sent, still percent-encoded: the lookup is on these characters.
        return raw_path(request)[len(prefix):]

    @router.get("/api/sets")
    def booster_sets(request: Request):
        return respond(request, booster_set_list(generator))

    @router.get("/api/sets/index")
    def index(request: Request):
        return respond(request, sets_index(get_conn))

    @router.get("/api/cached-sets")
    def cached(request: Request):
        return respond(request, cached_sets(get_conn))

    @router.get("/api/search-suggest")
    def suggest(request: Request):
        return respond(request, search_suggest(get_conn, params(request), request_tenant_id()))

    @router.get("/api/sheets")
    def booster_sheet_data(request: Request):
        query = params(request)
        # A blank `sheet=` names no sheet, so it must not read as absent.
        blanks = parse_qs(request.scope["query_string"].decode("latin-1"), keep_blank_values=True)
        return respond(request, sheets(
            get_conn, generator, query.get("set", [""])[0], query.get("product", [""])[0],
            blanks.get("sheet", [None])[0], query.get("cards", [""])[0] != "0"))

    @router.post("/api/generate")
    async def pack(request: Request):
        # No body at all is a 400 here, where ``parse_body`` raises.
        try:
            data = json.loads(await request.body())
        except json.JSONDecodeError:
            return respond(request, Json({"error": "Invalid JSON"}, 400))
        return respond(request, await run_in_threadpool(generate, get_conn, generator, data))

    @router.post("/api/set-value-data")
    async def set_value_data(request: Request):
        return await respond_to_body(request, lambda data: set_value(get_conn, data))

    @router.get("/api/cards/by-name")
    def by_name(request: Request):
        return respond(request, card_by_name(get_conn, params(request)))

    @router.get("/api/cards/search")
    def search_cards(request: Request):
        return respond(request, cards_search(get_conn, params(request)))

    @router.get("/api/card/by-set-cn")
    def by_set_cn(request: Request):
        return respond(request, card_by_set_cn(get_conn, params(request)))

    @router.get("/api/card/page")
    def page(request: Request):
        return respond(request, card_page_read(get_conn, params(request)))

    @router.get("/api/card/{printing_id:path}")
    def read_card(request: Request):
        return respond(request, card(get_conn, tail(request, "/api/card/")))

    @router.get("/api/set-browse/{set_code:path}")
    def browse(request: Request):
        return respond(request, set_browse(
            get_conn, tail(request, "/api/set-browse/"), params(request)))

    @router.get("/api/printings/by-oracle/{oracle_id:path}")
    def printings(request: Request):
        return respond(request, printings_by_oracle(
            get_conn, tail(request, "/api/printings/by-oracle/")))

    @router.get("/api/prices-status")
    def status(request: Request):
        return respond(request, prices_status(get_conn))

    @router.get("/api/price-history/{card:path}")
    def history(request: Request):
        parts = tail(request, "/api/price-history/").split("/", 1)
        if len(parts) != 2:
            return respond(request, Json(
                {"error": "Expected /api/price-history/{set_code}/{collector_number}"}, 400))
        return respond(request, card_price_history(get_conn, *parts))

    return router
