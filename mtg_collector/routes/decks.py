"""Decks and deck groups: native FastAPI handlers.

The logic lives in plain functions of ``(get_conn, ...)`` returning a ``Json``;
the native routes call them.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.db.card_rules import with_rules
from mtg_collector.native_reply import (
    Json,
    params,
    parse_body,
    request_tenant_id,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.services.account_name import read_name
from mtg_collector.services.card_reads import finish_deck_cards
from mtg_collector.services.deck_text import play_deck, play_decks, table_facts

_METHODS = ["GET", "POST", "PUT", "DELETE"]


class DeckCreateRefused(ValueError):
    """A deck the caller has to describe differently."""


def _resolve_state_id(state_name: str) -> int:
    from mtg_collector.db.models import DECK_STATE_IDEA, STATE_NAME_TO_ID
    return STATE_NAME_TO_ID.get(state_name, DECK_STATE_IDEA)


def create_deck(conn, data: dict) -> dict:
    """Add the deck ``data`` describes; the caller commits."""
    from mtg_collector.db.models import Deck, DeckGroupRepository, DeckRepository

    name = data.get("name")
    if not name:
        raise DeckCreateRefused("name is required")
    repo = DeckRepository(conn)
    origin_var = data.get("origin_variation")
    if origin_var is not None:
        origin_var = int(origin_var)
    deck = Deck(
        id=None, name=name, description=data.get("description"),
        format=data.get("format"), is_precon=bool(data.get("is_precon")),
        sleeve_color=data.get("sleeve_color"), deck_box=data.get("deck_box"),
        storage_location=data.get("storage_location"),
        origin_set_code=data.get("origin_set_code"),
        origin_theme=data.get("origin_theme"),
        origin_variation=origin_var,
        state_id=_resolve_state_id(data.get("state", "idea")),
        deck_group=data.get("deck_group"),
    )
    if deck.deck_group is not None:
        try:
            DeckGroupRepository(conn).require(deck.deck_group)
        except ValueError as e:
            raise DeckCreateRefused(str(e)) from None
    return repo.get(repo.add(deck))


def decks_list(get_conn, params: dict | None = None):
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    decks = repo.list_all((params or {}).get("q", [None])[0])
    conn.close()
    return Json(decks)


def deck_by_origin(get_conn, params: dict):
    set_code = params.get("set_code", [None])[0]
    theme = params.get("theme", [None])[0]
    if not set_code or not theme:
        return Json({"error": "set_code and theme are required"}, 400)
    variation = params.get("variation", [None])[0]
    if variation is not None:
        variation = int(variation)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    deck = repo.find_by_origin(set_code, theme, variation)
    conn.close()
    return Json(deck)


def deck_get(get_conn, deck_id: int):
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    deck = repo.get(deck_id)
    conn.close()
    if deck is None:
        return Json({"error": "Deck not found"}, 404)
    return Json(deck)


def deck_play(get_conn, deck_id: int):
    conn = get_conn()
    result = play_deck(conn, deck_id)
    conn.close()
    if result is None:
        return Json({"error": "Deck not found"}, 404)
    return Json(result)


def table_decks(get_conn, tenant_id: str | None):
    conn = get_conn()
    decks = play_decks(conn)
    conn.close()
    return Json({"player": read_name(tenant_id)["name"], "decks": decks})


def table_deck(get_conn, deck_id: int):
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    deck = DeckRepository(conn).get(deck_id)
    result = deck and {"name": deck["name"], "list": play_deck(conn, deck_id)["list"],
                       **table_facts(deck)}
    conn.close()
    if result is None:
        return Json({"error": "Deck not found"}, 404)
    return Json(result)


def deck_create(get_conn, data: dict):
    conn = get_conn()
    try:
        try:
            result = create_deck(conn, data)
        except DeckCreateRefused as e:
            return Json({"error": str(e)}, 400)
        conn.commit()
    finally:
        conn.close()
    return Json(result, 201)


def deck_update(get_conn, deck_id: int, data: dict):
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        if not repo.get(deck_id):
            return Json({"error": "Deck not found"}, 404)
        if "state" in data:
            data["state_id"] = _resolve_state_id(data.pop("state"))
        try:
            repo.update(deck_id, data)
        except ValueError as e:
            return Json({"error": str(e)}, 400)
        conn.commit()
        result = repo.get(deck_id)
    finally:
        conn.close()
    return Json(result)


def deck_delete(get_conn, deck_id: int):
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        if not repo.delete(deck_id):
            return Json({"error": "Deck not found"}, 404)
        conn.commit()
    finally:
        conn.close()
    return Json({"ok": True})


def deck_cards(get_conn, deck_id: int, params: dict):
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    zone = params.get("zone", [None])[0]
    cards = finish_deck_cards(with_rules(conn, repo.get_cards_for_state(deck_id, zone=zone)))
    conn.close()
    return Json(cards)


def deck_add_cards(get_conn, deck_id: int, data: dict):
    collection_ids = data.get("collection_ids", [])
    zone = data.get("zone", "mainboard")
    if not collection_ids:
        return Json({"error": "collection_ids is required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    try:
        count = repo.add_cards(deck_id, collection_ids, zone=zone)
        conn.commit()
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True, "count": count})


def deck_add_card_by_name(get_conn, deck_id: int, data: dict):
    name = data.get("name", "").strip()
    if not name:
        return Json({"error": "name is required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    try:
        added = repo.add_card_by_name(deck_id, name)
        conn.commit()
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True, **added})


def deck_remove_cards(get_conn, deck_id: int, data: dict):
    collection_ids = data.get("collection_ids", [])
    if not collection_ids:
        return Json({"error": "collection_ids is required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    try:
        count = repo.remove_cards(deck_id, collection_ids)
        conn.commit()
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True, "count": count})


def deck_adjust_quantity(get_conn, deck_id: int, data: dict):
    """Adjust card quantity by +1 or -1. Works for all deck states."""
    printing_id = data.get("printing_id")
    zone = data.get("zone", "mainboard")
    delta = data.get("delta")
    if not printing_id or delta not in (1, -1):
        return Json({"error": "printing_id and delta (+1/-1) required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    try:
        result = repo.adjust_card_quantity(deck_id, printing_id, zone, delta)
        conn.commit()
    except (ValueError, Exception) as e:
        conn.close()
        code = 409 if isinstance(e, ValueError) else 500
        return Json({"error": str(e)}, code)
    conn.close()
    return Json(result)


def deck_move_cards(get_conn, deck_id: int, data: dict):
    collection_ids = data.get("collection_ids", [])
    zone = data.get("zone", "mainboard")
    if not collection_ids:
        return Json({"error": "collection_ids is required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    try:
        count = repo.move_cards(collection_ids, deck_id, zone=zone)
        conn.commit()
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True, "count": count})


def deck_swap_copy(get_conn, deck_id: int, data: dict):
    out_copy, in_copy = data.get("out_copy_id"), data.get("in_copy_id")
    if not isinstance(out_copy, int) or not isinstance(in_copy, int):
        return Json({"error": "out_copy_id and in_copy_id are required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    try:
        DeckRepository(conn).swap_copy(deck_id, out_copy, in_copy)
        conn.commit()
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True})


def deck_move_line(get_conn, deck_id: int, data: dict):
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository, LineMoveInvalid
    repo = DeckRepository(conn)
    try:
        moved = repo.move_line(
            deck_id, data.get("printing_id"), data.get("from_zone"), data.get("zone"),
            data.get("not_on_list", False))
        conn.commit()
    except LineMoveInvalid as e:
        return Json({"error": str(e)}, 400)
    except ValueError as e:
        return Json({"error": str(e)}, 409)
    finally:
        conn.close()
    return Json({"ok": True, **moved})


def deck_expected_get(get_conn, deck_id: int):
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    cards = repo.get_expected_cards(deck_id)
    conn.close()
    return Json(cards)


def deck_expected_set(get_conn, deck_id: int, data: dict):
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        if not repo.get(deck_id):
            return Json({"error": "Deck not found"}, 404)

        if "decklist" in data:
            # Parse the list or CSV and resolve to printing_ids
            from mtg_collector.db.models import CardRepository, PrintingRepository
            from mtg_collector.importers.decklist import parse_expected_list
            card_repo = CardRepository(conn)
            printing_repo = PrintingRepository(conn)
            rows, errors = parse_expected_list(data["decklist"])
            # A plan holds one line a printing and zone; the first row's finish stands.
            planned = {}
            for row in rows:
                i, name, cn = row["line"], row["name"], row["collector_number"]
                set_code = row["set_code"].lower()
                # Resolve card: try set+CN first, then name lookup
                printing_id = None
                if set_code and cn:
                    p = printing_repo.get_by_set_cn(set_code, cn)
                    if p:
                        printing_id = p.printing_id
                if not printing_id:
                    card = card_repo.get_by_name(name) or card_repo.search_by_name(name)
                    if card:
                        # Prefer owned printing, fallback to most recent non-digital
                        owned = conn.execute(
                            """SELECT p.printing_id FROM collection col
                               JOIN printings p ON col.printing_id = p.printing_id
                               JOIN sets s ON p.set_code = s.set_code
                               WHERE p.oracle_id = ? AND col.status = 'owned'
                               ORDER BY s.released_at DESC LIMIT 1""",
                            (card.oracle_id,),
                        ).fetchone()
                        if owned:
                            printing_id = owned[0]
                        else:
                            printings = printing_repo.get_by_oracle_id(card.oracle_id)
                            if printings:
                                printing_id = printings[0].printing_id
                if not printing_id:
                    errors.append(f"Line {i}: card not found: {name}")
                    continue
                try:
                    finish = repo._resolve_finish(printing_id, row["finish"])
                except ValueError as e:
                    errors.append(f"Line {i}: {e}")
                    continue
                line = planned.setdefault((printing_id, row["zone"]), {
                    "printing_id": printing_id, "zone": row["zone"],
                    "quantity": 0, "finish": finish,
                })
                line["quantity"] += row["quantity"]
            if errors:
                return Json({"error": "Some cards could not be resolved",
                                 "details": errors}, 400)
            count = repo.set_expected_cards(deck_id, list(planned.values()))
            # The list's commander is the deck's, whichever it recorded before.
            commanders = {
                (printing_repo.get(pid).oracle_id, pid)
                for pid, zone in planned if zone == "commander"}
            if len(commanders) == 1 and repo.get(deck_id)["format"] == "commander":
                oracle_id, printing_id = commanders.pop()
                repo.update(deck_id, {"commander_oracle_id": oracle_id,
                                      "commander_printing_id": printing_id})
        elif "cards" in data:
            count = repo.set_expected_cards(deck_id, data["cards"])
        else:
            return Json({"error": "Provide 'cards' or 'decklist'"}, 400)

        conn.commit()
        result = repo.get_expected_cards(deck_id)
    finally:
        conn.close()
    return Json({"ok": True, "count": count, "cards": result})


def deck_expected_add(get_conn, deck_id: int, data: dict):
    """Add cards to an idea/ready deck's expected list by printing_id."""
    printing_ids = data.get("printing_ids", [])
    zone = data.get("zone", "mainboard")
    if not printing_ids:
        return Json({"error": "printing_ids is required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    try:
        count = repo.add_expected_cards(deck_id, printing_ids, zone)
        conn.commit()
    finally:
        conn.close()
    return Json({"ok": True, "count": count})


def deck_expected_remove(get_conn, deck_id: int, data: dict):
    """Remove entries from a deck's expected list.

    Accepts either a specific printing_id, or an oracle_id + zone to
    drop every printing of that card in the given zone (used by the
    completeness UI, which groups by oracle_id).
    """
    printing_id = data.get("printing_id")
    oracle_id = data.get("oracle_id")
    zone = data.get("zone", "mainboard")
    if not printing_id and not oracle_id:
        return Json(
            {"error": "printing_id or oracle_id is required"}, 400)
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    try:
        if printing_id:
            count = repo.remove_expected_cards(deck_id, [printing_id])
        else:
            count = repo.remove_expected_cards_by_oracle(
                deck_id, oracle_id, zone)
        conn.commit()
    finally:
        conn.close()
    return Json({"ok": True, "removed": count})


def deck_expected_swap(get_conn, deck_id: int, data: dict):
    """Swap one printing for another in a deck's expected list."""
    old_pid = data.get("old_printing_id")
    new_pid = data.get("new_printing_id")
    if not old_pid or not new_pid:
        return Json(
            {"error": "old_printing_id and new_printing_id required"}, 400)
    conn = get_conn()
    try:
        old = conn.execute(
            "SELECT oracle_id FROM printings WHERE printing_id = ?",
            (old_pid,),
        ).fetchone()
        new = conn.execute(
            "SELECT oracle_id FROM printings WHERE printing_id = ?",
            (new_pid,),
        ).fetchone()
        if not old or not new:
            return Json({"error": "Printing not found"}, 404)
        if old["oracle_id"] != new["oracle_id"]:
            return Json(
                {"error": "Printings must be the same card"}, 400)
        # A printing planned in two finishes moves whole.
        row = conn.execute(
            "SELECT zone, SUM(quantity) AS quantity FROM deck_expected_cards "
            "WHERE deck_id = ? AND printing_id = ? GROUP BY zone ORDER BY MIN(id) LIMIT 1",
            (deck_id, old_pid),
        ).fetchone()
        if not row:
            return Json({"error": "Card not in expected list"}, 404)
        zone, quantity = row["zone"], row["quantity"]
        conn.execute(
            "DELETE FROM deck_expected_cards "
            "WHERE deck_id = ? AND printing_id = ?",
            (deck_id, old_pid),
        )
        conn.execute(
            "DELETE FROM deck_expected_cards "
            "WHERE deck_id = ? AND printing_id = ? AND zone = ?",
            (deck_id, new_pid, zone),
        )
        conn.execute(
            "INSERT INTO deck_expected_cards "
            "(deck_id, printing_id, zone, quantity) VALUES (?, ?, ?, ?)",
            (deck_id, new_pid, zone, quantity),
        )
        conn.execute(
            "DELETE FROM deck_cards "
            "WHERE deck_id = ? AND printing_id = ? "
            "AND collection_id IS NULL",
            (deck_id, old_pid),
        )
        conn.execute(
            "INSERT INTO deck_cards "
            "(deck_id, printing_id, collection_id, zone, quantity) "
            "VALUES (?, ?, NULL, ?, ?)",
            (deck_id, new_pid, zone, quantity),
        )
        if zone == "commander":
            from mtg_collector.db.models import DeckRepository
            DeckRepository(conn).record_commander(deck_id)
        conn.commit()
    finally:
        conn.close()
    return Json({"ok": True})


def deck_completeness(get_conn, deck_id: int):
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    if not repo.get(deck_id):
        conn.close()
        return Json({"error": "Deck not found"}, 404)
    result = repo.get_deck_completeness(deck_id)
    conn.close()
    return Json(result)


def deck_acquire_preview(get_conn, deck_id: int):
    """GET /api/decks/:id/acquire — return previous acquisitions without modifying anything."""
    conn = get_conn()
    from mtg_collector.db.models import DeckRepository
    repo = DeckRepository(conn)
    if not repo.get(deck_id):
        conn.close()
        return Json({"error": "Deck not found"}, 404)
    previous_rows = conn.execute(
        "SELECT id, created_at, card_count FROM batches "
        "WHERE batch_type = 'deck_acquire' AND deck_id = ? "
        "ORDER BY created_at DESC",
        (deck_id,),
    ).fetchall()
    conn.close()
    return Json({
        "previous": [
            {"batch_id": r["id"], "created_at": r["created_at"], "card_count": r["card_count"]}
            for r in previous_rows
        ]
    })


def deck_acquire(get_conn, deck_id: int):
    """POST /api/decks/:id/acquire — add expected cards to the collection."""
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        deck = repo.get(deck_id)
        if not deck:
            return Json({"error": "Deck not found"}, 404)
        if not repo.cards_to_acquire(deck_id):
            return Json({"error": "Deck has no expected cards"}, 400)
        try:
            result = repo.acquire_expected_cards(deck_id)
        except ValueError as e:
            return Json({"error": str(e)}, 409)
        conn.commit()
    finally:
        conn.close()
    return Json(result)


def deck_release(get_conn, deck_id: int):
    """POST /api/decks/:id/release — what the /mcp `release_deck` tool does."""
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        if not repo.get(deck_id):
            return Json({"error": "Deck not found"}, 404)
        released = repo.release(deck_id)
        conn.commit()
        deck = repo.get(deck_id)
    finally:
        conn.close()
    return Json({"released": released, "deck": deck})


def deck_validate(get_conn, deck_id: int):
    """GET /api/decks/:id/validate — what the /mcp `validate_deck` tool answers."""
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        result = DeckRepository(conn).validate(deck_id)
    finally:
        conn.close()
    if result is None:
        return Json({"error": "Deck not found"}, 404)
    return Json(result)


def deck_materialize(get_conn, deck_id: int, leave: tuple | list = ()):
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        deck = repo.get(deck_id)
        if not deck:
            return Json({"error": "Deck not found"}, 404)
        from mtg_collector.db.models import DECK_STATE_CONSTRUCTED
        if deck["state_id"] == DECK_STATE_CONSTRUCTED:
            return Json({"error": "Deck is already constructed"}, 400)
        try:
            result = repo.materialize_deck(deck_id, leave=leave)
        except ValueError as e:
            return Json({"error": str(e)}, 409)
        conn.commit()
    finally:
        conn.close()
    return Json(result)


def deck_reassemble(get_conn, deck_id: int, data: dict):
    collection_ids = data.get("collection_ids", [])
    if not collection_ids:
        return Json({"error": "collection_ids is required"}, 400)
    conn = get_conn()
    try:
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        if not repo.get(deck_id):
            return Json({"error": "Deck not found"}, 404)
        try:
            repo.refuse_draft(deck_id, "it is not built from the collection")
        except ValueError as e:
            return Json({"error": str(e)}, 409)
        count = repo.move_cards(collection_ids, deck_id, zone="mainboard")
        conn.commit()
        result = repo.get_deck_completeness(deck_id)
    finally:
        conn.close()
    return Json({"ok": True, "moved": count, "completeness": result})


def deck_groups(get_conn, method: str, path: str, params: dict, read_body):
    """/api/deck-groups[/:id[/release]] -- full CRUDL plus release-all.

    ``read_body()`` is the request body, a ``Json`` refusing it, or None once the
    caller has answered for itself; None is then returned.
    """
    rest = path[len("/api/deck-groups"):].strip("/")
    gid, _, action = rest.partition("/")
    if gid and not gid.isdigit() or action not in ("", "release"):
        return Json({"error": "Not found"}, 404)
    body = None
    if method in ("POST", "PUT"):
        body = read_body()
        if body is None or isinstance(body, Json):
            return body
    from mtg_collector.db.models import DeckGroupRepository
    conn = get_conn()
    try:
        repo = DeckGroupRepository(conn)
        try:
            status, out = _deck_groups_dispatch(
                repo, method, int(gid) if gid else None, action, body, params)
        except ValueError as e:
            conn.rollback()
            return Json({"error": str(e)}, 400)
        conn.commit()
    finally:
        conn.close()
    return Json(out, status)


def _deck_groups_dispatch(repo, method, gid, action, body, params):
    missing = (404, {"error": "Deck group not found"})
    if gid is None:
        if method == "GET":
            return 200, repo.list_all()
        if method == "POST":
            return 201, repo.get(repo.add(body))
        return 405, {"error": "Method not allowed"}
    if repo.get(gid) is None:
        return missing
    if action == "release":
        if method != "POST":
            return 405, {"error": "Method not allowed"}
        return 200, {"released": repo.release_all(gid), "group": repo.get(gid)}
    if method == "GET":
        return 200, {**repo.get(gid), "decks": repo.decks_of(gid)}
    if method == "PUT":
        repo.update(gid, body)
        return 200, repo.get(gid)
    if method == "DELETE":
        mode = params.get("decks", [None])[0]
        if mode is None:
            raise ValueError("decks=ungroup|delete_decks is required")
        return 200, repo.delete(gid, mode)
    return 405, {"error": "Method not allowed"}


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/decks")
    def listing(request: Request):
        return respond(request, decks_list(get_conn, params(request)))

    @router.get("/api/decks/by-origin")
    def by_origin(request: Request):
        return respond(request, deck_by_origin(get_conn, params(request)))

    @router.get("/api/decks/{deck_id:int}")
    def read(request: Request, deck_id: int):
        return respond(request, deck_get(get_conn, deck_id))

    @router.get("/api/decks/{deck_id:int}/cards")
    def cards(request: Request, deck_id: int):
        return respond(request, deck_cards(get_conn, deck_id, params(request)))

    @router.get("/api/decks/{deck_id:int}/play")
    def play(request: Request, deck_id: int):
        return respond(request, deck_play(get_conn, deck_id))

    # What the virtual table's own page reads (table_access.py).
    @router.get("/api/play/decks")
    def table_listing(request: Request):
        return respond(request, table_decks(get_conn, request_tenant_id()))

    @router.get("/api/play/decks/{deck_id:int}")
    def table_read(request: Request, deck_id: int):
        return respond(request, table_deck(get_conn, deck_id))

    @router.get("/api/decks/{deck_id:int}/expected")
    def expected(request: Request, deck_id: int):
        return respond(request, deck_expected_get(get_conn, deck_id))

    @router.get("/api/decks/{deck_id:int}/acquire")
    def acquired(request: Request, deck_id: int):
        return respond(request, deck_acquire_preview(get_conn, deck_id))

    @router.get("/api/decks/{deck_id:int}/completeness")
    def completeness(request: Request, deck_id: int):
        return respond(request, deck_completeness(get_conn, deck_id))

    @router.get("/api/decks/{deck_id:int}/validate")
    def validate(request: Request, deck_id: int):
        return respond(request, deck_validate(get_conn, deck_id))

    @router.post("/api/decks")
    async def create(request: Request):
        return await respond_to_body(request, lambda data: deck_create(get_conn, data))

    @router.post("/api/decks/{deck_id:int}/expected")
    async def expected_set(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_expected_set(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/expected-cards/add")
    async def expected_add(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_expected_add(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/expected-cards/remove")
    async def expected_remove(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_expected_remove(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/expected-cards/swap")
    async def expected_swap(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_expected_swap(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/cards")
    async def add_cards(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_add_cards(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/cards/by-name")
    async def add_by_name(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_add_card_by_name(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/cards/quantity")
    async def quantity(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_adjust_quantity(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/cards/move")
    async def move_cards(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_move_cards(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/cards/swap")
    async def swap_copy(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_swap_copy(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/lines/move")
    async def move_line(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_move_line(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/reassemble")
    async def reassemble(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_reassemble(get_conn, deck_id, data))

    @router.post("/api/decks/{deck_id:int}/acquire")
    def acquire(request: Request, deck_id: int):
        return respond(request, deck_acquire(get_conn, deck_id))

    @router.post("/api/decks/{deck_id:int}/release")
    def release(request: Request, deck_id: int):
        return respond(request, deck_release(get_conn, deck_id))

    @router.post("/api/decks/{deck_id:int}/materialize")
    async def materialize(request: Request, deck_id: int):
        # The body is optional: {"leave": [copy ids]} names free copies not to take.
        raw = await request.body()
        data = parse_body(raw) if raw else {}
        if isinstance(data, Json):
            return respond(request, data)
        return respond(request, await run_in_threadpool(
            deck_materialize, get_conn, deck_id, data.get("leave", [])))

    @router.put("/api/decks/{deck_id:int}")
    async def update(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_update(get_conn, deck_id, data))

    @router.delete("/api/decks/{deck_id:int}/cards")
    async def remove_cards(request: Request, deck_id: int):
        return await respond_to_body(request, lambda data: deck_remove_cards(get_conn, deck_id, data))

    @router.delete("/api/decks/{deck_id:int}")
    def delete(request: Request, deck_id: int):
        return respond(request, deck_delete(get_conn, deck_id))

    @router.api_route("/api/deck-groups", methods=_METHODS)
    @router.api_route("/api/deck-groups{rest:path}", methods=_METHODS)
    async def deck_groups_routes(request: Request):
        raw = await request.body()
        result = await run_in_threadpool(
            deck_groups, get_conn, request.method, request.scope["raw_path"].decode("latin-1"),
            params(request), lambda: parse_body(raw))
        return respond(request, result)

    return router
