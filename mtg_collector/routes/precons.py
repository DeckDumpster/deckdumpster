"""The precon and jumpstart deck import picker: native FastAPI handlers."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request

from mtg_collector.native_reply import (
    Json,
    params,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.routes.decks import _resolve_state_id
from mtg_collector.services.sealed import JUMPSTART_TYPES

# Jumpstart decks go in their own kind because of the variant grouping;
# everything else (including types MTGJSON adds in the future) lives under
# "precon".  The precon predicate is the complement: type IS NULL OR type
# NOT IN JUMPSTART_TYPES.  type IS NULL is required because data_cmd.py
# writes deck.get("type"), which is None when the field is absent, and a
# bare NOT IN evaluates to NULL for those rows, silently dropping them.


def precon_kind_predicate(kind: str, col: str = "type") -> tuple:
    """Return (WHERE predicate SQL, bind params) for a deck-kind filter."""
    placeholders = ",".join("?" * len(JUMPSTART_TYPES))
    if kind == "jumpstart":
        return f"{col} IN ({placeholders})", JUMPSTART_TYPES
    return f"({col} IS NULL OR {col} NOT IN ({placeholders}))", JUMPSTART_TYPES


def precons_sets(get_conn, params: dict):
    """List sets that have decks of the requested kind, with deck counts.

    Query params: kind=jumpstart|precon (default: precon)
    """
    kind = params.get("kind", ["precon"])[0]
    predicate, bind_params = precon_kind_predicate(kind, col="d.type")
    conn = get_conn()
    rows = conn.execute(
        f"""SELECT d.set_code, COALESCE(s.set_name, d.set_code) AS set_name,
                   COUNT(*) AS deck_count
            FROM mtgjson_decks d
            LEFT JOIN sets s ON s.set_code = d.set_code
            WHERE {predicate}
            GROUP BY d.set_code
            ORDER BY MAX(d.release_date) DESC, set_name""",
        bind_params,
    ).fetchall()
    conn.close()
    return Json([dict(r) for r in rows])


def precons_decks(get_conn, params: dict):
    """List decks in a set, grouped by base_name for jumpstart.

    Query params: set_code=X (required), kind=jumpstart|precon (default: precon)

    For jumpstart groups with multiple variations, each variation carries a
    `distinct` list: the card names (or "N× Name" for quantity differences)
    that are present in this variation but absent from at least one sibling.
    """
    set_code = params.get("set_code", [None])[0]
    if not set_code:
        return Json({"error": "set_code is required"}, 400)
    kind = params.get("kind", ["precon"])[0]
    if kind == "jumpstart":
        from mtg_collector.services import sealed

        conn = get_conn()
        groups = sealed.jumpstart_themes(conn, set_code)
        conn.close()
        return Json(groups)
    predicate, bind_params = precon_kind_predicate(kind)
    conn = get_conn()
    rows = conn.execute(
        f"""SELECT name, base_name, variation, type, main_count, release_date,
                   deck_data
            FROM mtgjson_decks
            WHERE set_code = ? AND {predicate}
            ORDER BY base_name, variation, name""",
        (set_code.lower(), *bind_params),
    ).fetchall()

    conn.close()
    return Json([
        {
            "name": r["name"],
            "type": r["type"],
            "main_count": r["main_count"],
            "release_date": r["release_date"],
        }
        for r in rows
    ])


def precons_import(get_conn, data: dict):
    """Create a new deck from a known MTGJSON decklist.

    Body: {set_code, deck_name, custom_name?, sleeve_color?, deck_box?, storage_location?, state?}

    Always populates deck_expected_cards from the MTGJSON deck data.
    UUIDs that can't be resolved to a local printing are reported in
    the response under `unresolved` but do not abort the import — the
    user can populate those cards manually or run `mtg cache all`.
    """
    set_code = (data.get("set_code") or "").lower()
    deck_name = data.get("deck_name")
    if not set_code or not deck_name:
        return Json(
            {"error": "set_code and deck_name are required"}, 400)

    conn = get_conn()
    try:
        row = conn.execute(
            """SELECT set_code, name, base_name, variation, type, deck_data
               FROM mtgjson_decks WHERE set_code = ? AND name = ?""",
            (set_code, deck_name),
        ).fetchone()
        if not row:
            return Json(
                {"error": f"No MTGJSON deck '{deck_name}' in set {set_code}"},
                404)

        set_name_row = conn.execute(
            "SELECT set_name FROM sets WHERE set_code = ?", (set_code,)
        ).fetchone()
        set_name = set_name_row["set_name"] if set_name_row else set_code.upper()

        zones = json.loads(row["deck_data"])
        # Resolve each UUID through mtgjson_uuid_map → printings.
        # isFoil is carried so foil cards in precons acquire with the right finish.
        uuids = []
        for zone in ("mainBoard", "sideBoard", "commander"):
            for c in zones.get(zone, []):
                uuids.append((zone, c["uuid"], c.get("count", 1), c.get("isFoil", False)))

        if uuids:
            placeholders = ",".join("?" * len(uuids))
            resolved = conn.execute(
                f"""SELECT m.uuid, p.printing_id
                    FROM mtgjson_uuid_map m
                    JOIN printings p ON p.set_code = m.set_code
                                    AND p.collector_number = m.collector_number
                    WHERE m.uuid IN ({placeholders})""",
                [u[1] for u in uuids],
            ).fetchall()
            uuid_to_pid = {r["uuid"]: r["printing_id"] for r in resolved}
        else:
            uuid_to_pid = {}

        ZONE_MAP = {"mainBoard": "mainboard", "sideBoard": "sideboard",
                    "commander": "commander"}
        expected = []
        unresolved = []
        for zone, uuid, count, is_foil in uuids:
            pid = uuid_to_pid.get(uuid)
            if pid is None:
                unresolved.append({"zone": zone, "uuid": uuid, "count": count})
                continue
            entry = {
                "printing_id": pid,
                "zone": ZONE_MAP[zone],
                "quantity": count,
            }
            if is_foil:
                entry["finish"] = "foil"
            expected.append(entry)

        # Build deck record.
        from mtg_collector.db.models import Deck, DeckRepository
        repo = DeckRepository(conn)
        base_name = row["base_name"]
        variation = row["variation"]
        deck_type = row["type"] or ""
        is_jumpstart = "jumpstart" in deck_type.lower()
        default_label = f"{deck_name} ({set_name})"
        name = (data.get("custom_name") or "").strip() or default_label
        fmt = data.get("format")
        if not fmt and is_jumpstart:
            fmt = "jumpstart"
        elif not fmt and "commander" in deck_type.lower():
            fmt = "commander"
        deck = Deck(
            id=None,
            name=name,
            description=data.get("description") or deck_type or None,
            format=fmt,
            is_precon=True,
            sleeve_color=data.get("sleeve_color"),
            deck_box=data.get("deck_box"),
            storage_location=data.get("storage_location"),
            origin_set_code=set_code,
            origin_theme=base_name,
            origin_variation=variation,
            state_id=_resolve_state_id(data.get("state", "idea")),
        )
        deck_id = repo.add(deck)
        if expected:
            repo.set_expected_cards(deck_id, expected)
        # A list with no commander zone entry still names its commander.
        repo.record_commander(deck_id)
        conn.commit()
        created = repo.get(deck_id)
    finally:
        conn.close()

    return Json({
        "deck": created,
        "expected_count": len(expected),
        "unresolved": unresolved,
    }, 201)


# ===== Native routes =====

def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/precons/sets")
    def sets(request: Request):
        return respond(request, precons_sets(get_conn, params(request)))

    @router.get("/api/precons/decks")
    def decks(request: Request):
        return respond(request, precons_decks(get_conn, params(request)))

    @router.post("/api/precons/import")
    async def import_deck(request: Request):
        return await respond_to_body(request, lambda data: precons_import(get_conn, data))

    return router
