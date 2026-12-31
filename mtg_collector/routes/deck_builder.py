"""The deck builder: native FastAPI handlers."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request

from mtg_collector.db.card_rules import with_rules
from mtg_collector.native_reply import (
    Json,
    params,
    request_tenant_id,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.services import friends_cards
from mtg_collector.services.card_reads import finish_deck_cards


def categorize_card_type(type_line: str) -> str:
    """Categorize a card by its type line, priority order."""
    if not type_line:
        return "Other"
    tl = type_line.lower()
    if "creature" in tl:
        return "Creatures"
    if "planeswalker" in tl:
        return "Planeswalkers"
    if "instant" in tl:
        return "Instants"
    if "sorcery" in tl:
        return "Sorceries"
    if "enchantment" in tl:
        return "Enchantments"
    if "artifact" in tl:
        return "Artifacts"
    if "land" in tl:
        return "Lands"
    return "Other"


def builder_commanders(get_conn, params: dict):
    """Autocomplete legendary creatures from collection."""
    from mtg_collector.services.deck_builder import DeckBuilderService

    conn = get_conn()
    try:
        results = DeckBuilderService(conn).find_commanders(params.get("q", [""])[0])
    finally:
        conn.close()
    return Json(results)


def builder_create(get_conn, data: dict):
    """Create a new commander deck."""
    from mtg_collector.services.deck_builder import DeckBuilderService

    commander_oracle_id = data.get("commander_oracle_id")
    if not commander_oracle_id:
        return Json({"error": "commander_oracle_id is required"}, 400)
    conn = get_conn()
    try:
        if not conn.execute("SELECT 1 FROM cards WHERE oracle_id = ?",
                            (commander_oracle_id,)).fetchone():
            return Json({"error": "Commander not found"}, 404)
        try:
            result = DeckBuilderService(conn).create_deck(
                commander_oracle_id, data.get("name"), data.get("commander_printing_id"),
                data.get("state", "idea"), data.get("start", "empty"))
        except ValueError as e:
            return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json(result, 201)


def builder_get(get_conn, deck_id: int):
    """Get deck data with commander info and type-grouped cards."""
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    deck = repo.get(deck_id)
    if not deck:
        conn.close()
        return Json({"error": "Deck not found"}, 404)
    # Get commander info
    commander = None
    commander_pid = deck.get("commander_printing_id")
    commander_oid = deck.get("commander_oracle_id")
    if commander_pid:
        row = conn.execute(
            """SELECT c.oracle_id, c.name, c.mana_cost, c.color_identity, c.type_line,
                      p.printing_id, p.image_uri, p.set_code, p.collector_number
               FROM printings p
               JOIN cards c ON c.oracle_id = p.oracle_id
               WHERE p.printing_id = ?""",
            (commander_pid,),
        ).fetchone()
        if row:
            commander = dict(row)
    elif commander_oid:
        row = conn.execute(
            """SELECT c.oracle_id, c.name, c.mana_cost, c.color_identity, c.type_line,
                      p.printing_id, p.image_uri, p.set_code, p.collector_number
               FROM cards c
               JOIN printings p ON p.oracle_id = c.oracle_id
               WHERE c.oracle_id = ?
               LIMIT 1""",
            (commander_oid,),
        ).fetchone()
        if row:
            commander = dict(row)
    # Get deck cards grouped by type, collapsed by printing_id
    cards = finish_deck_cards(repo.get_cards_for_state(deck_id))
    groups = {}
    type_order = ["Creatures", "Planeswalkers", "Instants", "Sorceries",
                  "Enchantments", "Artifacts", "Lands", "Other"]
    for c in cards:
        cat = categorize_card_type(c.get("type_line", ""))
        group = groups.setdefault(cat, {})
        pid = c.get("printing_id", c["id"])
        if pid in group:
            group[pid]["quantity"] += 1
            group[pid]["collection_ids"].append(c["id"])
        else:
            entry = dict(c)
            entry["quantity"] = c.get("quantity") or 1
            entry["collection_ids"] = [c["id"]]
            group[pid] = entry
    ordered_groups = {}
    for t in type_order:
        if t in groups:
            ordered_groups[t] = list(groups[t].values())
    plan = repo.plan_status(deck_id)
    by_category = {}
    if deck["format"] == "commander":
        from mtg_collector.services.deck_builder import DeckBuilderService
        by_category = DeckBuilderService(conn).deck_read(deck_id)
    conn.close()
    return Json({
        "deck": deck,
        "commander": commander,
        "groups": ordered_groups,
        "plan": plan,
        **by_category,
    })


def builder_search(get_conn, deck_id: int, params: dict):
    """Search owned cards filtered by commander color identity."""
    q = params.get("q", [""])[0].strip()
    if len(q) < 2:
        return Json([])
    conn = get_conn()
    deck = conn.execute("SELECT commander_oracle_id, state_id FROM decks WHERE id = ?",
                        (deck_id,)).fetchone()
    if not deck:
        conn.close()
        return Json({"error": "Deck not found"}, 404)
    # Get commander color identity for filtering
    cmd_colors = None
    if deck["commander_oracle_id"]:
        row = conn.execute("SELECT color_identity FROM cards WHERE oracle_id = ?",
                           (deck["commander_oracle_id"],)).fetchone()
        if row and row["color_identity"]:
            cmd_colors = json.loads(row["color_identity"]) if isinstance(row["color_identity"], str) else row["color_identity"]
    # Get IDs already in this deck
    from mtg_collector.db.models import DECK_STATE_CONSTRUCTED, FREE_COPY_SQL
    if deck["state_id"] != DECK_STATE_CONSTRUCTED:
        in_deck = {r["printing_id"] for r in conn.execute(
            "SELECT printing_id FROM deck_expected_cards WHERE deck_id = ?", (deck_id,)
        ).fetchall()}
    else:
        in_deck = {r["printing_id"] for r in conn.execute(
            "SELECT printing_id FROM deck_cards WHERE deck_id = ?", (deck_id,)
        ).fetchall()}
    # Search owned cards matching color identity
    search = f"%{q}%"
    if deck["state_id"] != DECK_STATE_CONSTRUCTED:
        # Idea/Ready: search all owned cards regardless of deck assignment
        rows = conn.execute(
            """SELECT col.id, col.printing_id, col.finish, col.condition,
                      p.set_code, p.collector_number, p.rarity, p.image_uri,
                      c.name, c.type_line, c.mana_cost, c.cmc,
                      c.color_identity, c.oracle_id
               FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               JOIN cards c ON p.oracle_id = c.oracle_id
               WHERE col.status = 'owned'
                 AND (c.name LIKE ? OR c.type_line LIKE ? OR c.oracle_text LIKE ?)
               ORDER BY c.name
               LIMIT 50""",
            (search, search, search),
        ).fetchall()
    else:
        # Physical: only cards not already in a constructed deck, binder or box
        rows = conn.execute(
            f"""SELECT col.id, col.printing_id, col.finish, col.condition,
                      p.set_code, p.collector_number, p.rarity, p.image_uri,
                      c.name, c.type_line, c.mana_cost, c.cmc,
                      c.color_identity, c.oracle_id
               FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               JOIN cards c ON p.oracle_id = c.oracle_id
               WHERE {FREE_COPY_SQL}
                 AND (c.name LIKE ? OR c.type_line LIKE ? OR c.oracle_text LIKE ?)
               ORDER BY c.name
               LIMIT 50""",
            (search, search, search),
        ).fetchall()
    conn.close()
    # Filter by color identity subset and exclude already-in-deck
    results = []
    for r in rows:
        if r["printing_id"] in in_deck:
            continue
        card_ci = json.loads(r["color_identity"]) if isinstance(r["color_identity"], str) and r["color_identity"] else []
        # Colorless cards always pass; otherwise check subset
        if cmd_colors is not None and not set(card_ci) <= set(cmd_colors):
            continue
        results.append(dict(r))
        if len(results) >= 30:
            break
    return Json(results)


def builder_add_card(get_conn, deck_id: int, data: dict):
    """Add a copy to the deck, or a card to its plan. Categories are optional."""
    from mtg_collector.services.deck_builder import CardRefused, DeckBuilderService

    collection_id = data.get("collection_id")
    printing_id = data.get("printing_id")
    zone = data.get("zone", "mainboard")
    categories = data.get("categories")
    new = bool(data.get("new"))
    if bool(collection_id) == bool(printing_id):
        return Json({"error": "collection_id or printing_id is required"}, 400)
    conn = get_conn()
    try:
        svc = DeckBuilderService(conn)
        deck = conn.execute("SELECT format FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if not deck:
            return Json({"error": "Deck not found"}, 404)
        try:
            if printing_id:
                result = svc.add_planned(deck_id, printing_id, categories)
            elif categories:
                result = svc.add_card(deck_id, collection_id, categories, zone, new=new)
            elif new or deck["format"] == "commander":
                svc.add_card(deck_id, collection_id, zone=zone, new=new)
                result = {"ok": True, "added": 1}
            else:
                result = {"ok": True,
                          "added": svc.hold_copy(deck_id, collection_id, zone)}
                conn.commit()
        except CardRefused as e:
            return Json({"error": str(e), "refusal": e.refusal}, 409)
        except ValueError as e:
            return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json(result)


def builder_set_category(get_conn, deck_id: int, data: dict):
    """Set a card's template category in a deck, or clear it."""
    from mtg_collector.services.deck_builder import DeckBuilderService

    oracle_id = data.get("oracle_id")
    if not oracle_id:
        return Json({"error": "oracle_id is required"}, 400)
    conn = get_conn()
    try:
        result = DeckBuilderService(conn).set_category(
            deck_id, oracle_id, data.get("category"))
    except ValueError as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json(result)


def builder_page_read(get_conn, deck_id: int, what: str, params: dict):
    """The builder page's two reads: the deck as it draws it, and owned cards by name."""
    from mtg_collector.services.deck_builder import DeckBuilderService

    conn = get_conn()
    try:
        svc = DeckBuilderService(conn)
        result = (svc.build_view(deck_id) if what == "build"
                  else svc.owned_by_name(deck_id, params.get("q", [""])[0].strip()))
        if what == "build":
            rows = result["lines"] + ([result["commander"]] if result["commander"] else [])
            with_rules(conn, rows)
            # A basic land is a count under the table, with no line to say it on.
            shown = [r for r in rows if not r.get("basic")]
            held = friends_cards.holders(
                conn, request_tenant_id(), [r["oracle_id"] for r in shown])
            for r in shown:
                r["friends"] = held.get(r["oracle_id"], [])
    except ValueError as e:
        return Json({"error": str(e)}, 404)
    finally:
        conn.close()
    return Json(result)


def builder_set_basics(get_conn, deck_id: int, data: dict):
    """Set how many of each basic land the deck has: ``{name: count}``, and
    optionally ``plan_shortfall`` (see ``set_basics``)."""
    from mtg_collector.services.deck_builder import CardRefused, DeckBuilderService

    conn = get_conn()
    try:
        plan_shortfall = bool(data.pop("plan_shortfall", False))
        short = DeckBuilderService(conn).set_basics(
            deck_id, {name: int(n) for name, n in data.items()}, plan_shortfall)
    except CardRefused as e:
        return Json({"error": str(e), "refusal": e.refusal}, 409)
    except ValueError as e:
        return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json({"ok": True, "short": short})


def builder_remove_card(get_conn, deck_id: int, data: dict):
    """Remove a copy from the deck, or a card with its planned lines."""
    oracle_id = data.get("oracle_id")
    if oracle_id:
        from mtg_collector.services.deck_builder import DeckBuilderService

        conn = get_conn()
        try:
            removed = DeckBuilderService(conn).cut(deck_id, oracle_id)
        except ValueError as e:
            return Json({"error": str(e)}, 409)
        finally:
            conn.close()
        return Json({"ok": True, "removed": removed})
    collection_id = data.get("collection_id")
    if not collection_id:
        return Json({"error": "collection_id is required"}, 400)
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        count = repo.remove_cards(deck_id, [collection_id])
        conn.commit()
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True, "removed": count})


def builder_browse_commanders(get_conn, params: dict):
    """Browse owned legendary creatures with filters."""
    filters = {}
    for key in ("colors", "colors_min", "colors_max", "cmc_max",
                 "set_before", "set_after", "type", "text", "name",
                 "sort", "limit"):
        val = params.get(key, [""])[0]
        if val:
            filters[key] = val
    conn = get_conn()
    from mtg_collector.services.deck_builder import DeckBuilderService
    svc = DeckBuilderService(conn)
    results = svc.browse_commanders(filters)
    conn.close()
    return Json(results)


def builder_save_plan(get_conn, deck_id: int, data: dict):
    """Save deck plan and optional sub-plans."""
    plan = data.get("plan")
    sub_plans = data.get("sub_plans")
    conn = get_conn()
    from mtg_collector.services.deck_builder import DeckBuilderService
    svc = DeckBuilderService(conn)
    if plan is not None:
        svc.save_plan(deck_id, plan)
    if sub_plans is not None:
        svc.save_sub_plans(deck_id, sub_plans)
    conn.close()
    return Json({"ok": True})


def builder_sql_search(get_conn, deck_id: int, data: dict):
    """Search owned cards using a SQL WHERE clause."""
    where_clause = data.get("where_clause", "")
    if not where_clause:
        return Json({"error": "where_clause is required"}, 400)
    conn = get_conn()
    from mtg_collector.services.deck_builder import DeckBuilderService
    svc = DeckBuilderService(conn)
    try:
        results = svc.sql_search(deck_id, where_clause)
    except ValueError as e:
        conn.close()
        return Json({"error": str(e)}, 400)
    except Exception as e:
        conn.close()
        return Json({"error": f"SQL error: {e}"}, 400)
    conn.close()
    return Json(results)


def builder_add_basics(get_conn, deck_id: int, data: dict):
    """Add basic lands to a deck."""
    from mtg_collector.services.deck_builder import (
        DeckBuilderService,
        parse_basic_counts,
    )

    try:
        counts = parse_basic_counts(data)
    except ValueError as e:
        return Json({"error": str(e)}, 400)
    conn = get_conn()
    svc = DeckBuilderService(conn)
    try:
        result = svc.add_basics(deck_id, counts)
    except ValueError as e:
        conn.close()
        return Json({"error": str(e)}, 400)
    conn.close()
    return Json(result)


def builder_bling(get_conn, deck_id: int, data: dict):
    """Upgrade deck cards to blingiest printings."""
    dry_run = bool(data.get("dry_run", False))
    conn = get_conn()
    from mtg_collector.services.deck_builder import DeckBuilderService
    svc = DeckBuilderService(conn)
    result = svc.bling_upgrade(deck_id, dry_run=dry_run)
    conn.close()
    return Json(result)


def builder_mana_analysis(get_conn, deck_id: int):
    """Analyze mana requirements for a deck."""
    conn = get_conn()
    from mtg_collector.services.deck_builder import DeckBuilderService
    svc = DeckBuilderService(conn)
    try:
        result = svc.mana_analysis(deck_id)
    except ValueError as e:
        conn.close()
        return Json({"error": str(e)}, 404)
    conn.close()
    return Json(result)


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/deck-builder/commanders")
    def commanders(request: Request):
        return respond(request, builder_commanders(get_conn, params(request)))

    @router.get("/api/deck-builder/commanders/browse")
    def browse(request: Request):
        return respond(request, builder_browse_commanders(get_conn, params(request)))

    @router.get("/api/deck-builder/{deck_id:int}")
    def read(request: Request, deck_id: int):
        return respond(request, builder_get(get_conn, deck_id))

    @router.get("/api/deck-builder/{deck_id:int}/search")
    def search(request: Request, deck_id: int):
        return respond(request, builder_search(get_conn, deck_id, params(request)))

    @router.get("/api/deck-builder/{deck_id:int}/build")
    def build(request: Request, deck_id: int):
        return respond(request, builder_page_read(get_conn, deck_id, "build", params(request)))

    @router.get("/api/deck-builder/{deck_id:int}/owned")
    def owned(request: Request, deck_id: int):
        return respond(request, builder_page_read(get_conn, deck_id, "owned", params(request)))

    @router.get("/api/deck-builder/{deck_id:int}/mana-analysis")
    def mana_analysis(request: Request, deck_id: int):
        return respond(request, builder_mana_analysis(get_conn, deck_id))

    @router.post("/api/deck-builder")
    async def create(request: Request):
        return await respond_to_body(request, lambda data: builder_create(get_conn, data))

    @router.post("/api/deck-builder/{deck_id:int}/cards")
    async def add_card(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_add_card(get_conn, deck_id, data))

    @router.post("/api/deck-builder/{deck_id:int}/sql-search")
    async def sql_search(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_sql_search(get_conn, deck_id, data))

    @router.post("/api/deck-builder/{deck_id:int}/add-basics")
    async def add_basics(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_add_basics(get_conn, deck_id, data))

    @router.post("/api/deck-builder/{deck_id:int}/bling")
    async def bling(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_bling(get_conn, deck_id, data))

    @router.put("/api/deck-builder/{deck_id:int}/basics")
    async def set_basics(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_set_basics(get_conn, deck_id, data))

    @router.put("/api/deck-builder/{deck_id:int}/category")
    async def set_category(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_set_category(get_conn, deck_id, data))

    @router.put("/api/deck-builder/{deck_id:int}/plan")
    async def save_plan(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_save_plan(get_conn, deck_id, data))

    @router.delete("/api/deck-builder/{deck_id:int}/cards")
    async def remove_card(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: builder_remove_card(get_conn, deck_id, data))

    return router
