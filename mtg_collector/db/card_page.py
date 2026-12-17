"""The card page's one read (``GET /api/card/page``): every printing of a card with its
prices, the caller's copies under each, and the cubes that call for the card.
"""

from __future__ import annotations

import json

from mtg_collector.db.enrich import (
    COPY_IS_FOIL,
    PRINTING_IS_FOIL,
    TCG_PRICE_SQL,
    enrich_columns,
    enrich_joins,
    enrich_price_joins,
)
from mtg_collector.db.models import CollectionRepository, CubeRepository


def oracle_id_of_name(conn, name: str) -> str | None:
    """The card of that name. Where several share it (a token and a card), the one
    with the most copies, then the most printings."""
    row = conn.execute(
        """
        SELECT card.oracle_id FROM cards card
        WHERE card.name = ? COLLATE NOCASE
        ORDER BY (SELECT COUNT(*) FROM collection c JOIN printings p USING (printing_id)
                   WHERE p.oracle_id = card.oracle_id) DESC,
                 (SELECT COUNT(*) FROM printings p WHERE p.oracle_id = card.oracle_id) DESC,
                 card.oracle_id
        LIMIT 1
        """,
        (name,),
    ).fetchone()
    return None if row is None else row["oracle_id"]


def printings_of(conn, oracle_id: str) -> list[dict]:
    """Every printing of the card, newest first, each priced as that printing and
    carrying ``copies``: the caller's copy rows, each with its ``value`` in its own
    finish."""
    rows = conn.execute(
        f"""
        SELECT p.printing_id, p.set_code, s.set_name, p.collector_number, p.rarity,
               p.artist, p.finishes, p.frame_effects, p.border_color, p.full_art,
               p.promo, p.image_uri, p.layout, p.flavor_name, p.flavor_text,
               {enrich_columns(PRINTING_IS_FOIL)}
        FROM printings p
        JOIN sets s ON s.set_code = p.set_code
        {" ".join(enrich_joins(PRINTING_IS_FOIL))}
        WHERE p.oracle_id = ?
        ORDER BY s.released_at DESC, p.set_code, p.number_sortable, p.printing_id
        """,
        (oracle_id,),
    ).fetchall()
    values = {
        r["id"]: r["value"]
        for r in conn.execute(
            f"""
            SELECT c.id, {TCG_PRICE_SQL} AS value
            FROM collection c
            JOIN printings p ON p.printing_id = c.printing_id
            {" ".join(enrich_price_joins(COPY_IS_FOIL))}
            WHERE p.oracle_id = ?
            """,
            (oracle_id,),
        )
    }
    held = {
        r["printing_id"]
        for r in conn.execute(
            "SELECT DISTINCT c.printing_id FROM collection c "
            "JOIN printings p ON p.printing_id = c.printing_id WHERE p.oracle_id = ?",
            (oracle_id,),
        )
    }
    repo = CollectionRepository(conn)
    printings = []
    for row in rows:
        printing = dict(row)
        printing["finishes"] = json.loads(printing["finishes"] or "[]")
        printing["full_art"] = bool(printing["full_art"])
        printing["promo"] = bool(printing["promo"])
        printing["copies"] = [
            {**copy, "value": values[copy["id"]]}
            for copy in (repo.get_copies(row["printing_id"]) if row["printing_id"] in held else [])
        ]
        printings.append(printing)
    return printings


def card_page(conn, oracle_id: str) -> dict:
    return {
        "printings": printings_of(conn, oracle_id),
        "cubes": CubeRepository(conn).calling_for(oracle_id),
    }
