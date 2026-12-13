"""Card lookup by name: what ``GET /api/cards/by-name`` and ``find_cards_by_name`` serve."""

from __future__ import annotations


def cards_by_name(conn, name: str) -> list[dict]:
    """The card called ``name`` (oracle or printing name), else every card containing it."""
    def _attach_printing(oracle_id):
        """Find best printing (prefer owned) for an oracle_id."""
        p = conn.execute(
            """SELECT p.set_code, p.collector_number, p.printing_id,
                      p.flavor_name
               FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               WHERE p.oracle_id = ? AND col.status = 'owned'
               ORDER BY col.id DESC LIMIT 1""",
            (oracle_id,),
        ).fetchone()
        if not p:
            p = conn.execute(
                """SELECT p.set_code, p.collector_number, p.printing_id,
                          p.flavor_name
                   FROM printings p
                   JOIN sets s ON s.set_code = p.set_code
                   WHERE p.oracle_id = ? AND s.digital = 0
                   ORDER BY s.released_at DESC LIMIT 1""",
                (oracle_id,),
            ).fetchone()
        return p

    # Exact match — prefer cards with real printings over token-only
    row = conn.execute(
        """SELECT c.*,
                  (SELECT json_extract(p2.raw_json, '$.power')
                   FROM printings p2 WHERE p2.oracle_id = c.oracle_id
                   AND p2.raw_json IS NOT NULL LIMIT 1) as power,
                  (SELECT json_extract(p2.raw_json, '$.toughness')
                   FROM printings p2 WHERE p2.oracle_id = c.oracle_id
                   AND p2.raw_json IS NOT NULL LIMIT 1) as toughness
           FROM cards c
           WHERE c.name = ?
           ORDER BY CASE WHEN EXISTS (
               SELECT 1 FROM printings p
               JOIN sets s ON s.set_code = p.set_code
               WHERE p.oracle_id = c.oracle_id AND s.digital = 0
                 AND s.set_type NOT IN ('token', 'memorabilia')
           ) THEN 0 ELSE 1 END
           LIMIT 1""",
        (name,),
    ).fetchone()
    # Fallback: exact match on printing name (flavor_name)
    if not row:
        row = conn.execute(
            """SELECT c.oracle_id, c.name, c.mana_cost, c.type_line,
                      c.oracle_text, c.colors, c.color_identity, c.cmc
               FROM printings p
               JOIN cards c ON c.oracle_id = p.oracle_id
               WHERE p.flavor_name = ?
               LIMIT 1""",
            (name,),
        ).fetchone()
    if row:
        result = dict(row)
        printing = _attach_printing(row["oracle_id"])
        if printing:
            result["set_code"] = printing["set_code"]
            result["collector_number"] = printing["collector_number"]
            result["printing_id"] = printing["printing_id"]
            if printing["flavor_name"] and printing["flavor_name"] != result["name"]:
                result["printing_name"] = printing["flavor_name"]
        return [result]
    # LIKE fallback — search both oracle and printing names
    rows = conn.execute(
        """SELECT c.*,
                  (SELECT json_extract(p2.raw_json, '$.power')
                   FROM printings p2 WHERE p2.oracle_id = c.oracle_id
                   AND p2.raw_json IS NOT NULL LIMIT 1) as power,
                  (SELECT json_extract(p2.raw_json, '$.toughness')
                   FROM printings p2 WHERE p2.oracle_id = c.oracle_id
                   AND p2.raw_json IS NOT NULL LIMIT 1) as toughness
           FROM cards c
           LEFT JOIN printings p ON p.oracle_id = c.oracle_id
           LEFT JOIN sets s ON s.set_code = p.set_code
           WHERE (c.name LIKE ? OR p.flavor_name LIKE ?)
             AND (s.digital = 0 AND s.set_type NOT IN ('token', 'memorabilia'))
           GROUP BY c.oracle_id
           LIMIT 50""",
        (f"%{name}%", f"%{name}%"),
    ).fetchall()
    results = []
    for r in rows:
        card = dict(r)
        printing = _attach_printing(r["oracle_id"])
        if printing:
            card["set_code"] = printing["set_code"]
            card["collector_number"] = printing["collector_number"]
            card["printing_id"] = printing["printing_id"]
            if printing["flavor_name"] and printing["flavor_name"] != card["name"]:
                card["printing_name"] = printing["flavor_name"]
        results.append(card)
    return results
