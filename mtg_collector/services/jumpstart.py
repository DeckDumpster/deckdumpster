"""Jumpstart pack building: what the ``/api/jumpstart/*`` routes and the MCP tools serve."""

from __future__ import annotations

from mtg_collector.utils import now_iso


class JumpstartRefused(ValueError):
    """A request that cannot be done, and the HTTP status that says so."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def find_cards(conn, data: dict) -> list[dict]:
    """One row per card matching the shape filters in ``data``."""
    conditions = ["s.digital = 0", "s.set_type NOT IN ('token', 'memorabilia')"]
    params = []
    owned = data.get("owned", False)

    if data.get("rarity"):
        conditions.append("p.rarity = ?")
        params.append(data["rarity"].lower())

    if data.get("type"):
        type_map = {
            "creature": "Creature", "instant": "Instant",
            "sorcery": "Sorcery", "enchantment": "Enchantment",
            "artifact": "Artifact", "planeswalker": "Planeswalker",
        }
        card_type = type_map.get(data["type"].lower(), data["type"])
        conditions.append(
            "(c.type_line LIKE ? AND c.type_line NOT LIKE '%//%' || ? || '%')"
        )
        params.append(f"%{card_type}%")
        params.append(card_type)

    if data.get("cmc") is not None:
        conditions.append("c.cmc = ?")
        params.append(float(data["cmc"]))

    if data.get("mv_min") is not None:
        conditions.append("c.cmc >= ?")
        params.append(float(data["mv_min"]))

    if data.get("mv_max") is not None:
        conditions.append("c.cmc <= ?")
        params.append(float(data["mv_max"]))

    if data.get("color"):
        color = data["color"].upper()
        if data.get("type") and data["type"].lower() == "artifact":
            conditions.append(
                "(c.colors = ? OR c.colors = '[]' OR c.colors IS NULL)"
            )
            params.append(f'["{color}"]')
        else:
            conditions.append("c.colors = ?")
            params.append(f'["{color}"]')

    if data.get("theme"):
        theme_pat = f"%{data['theme']}%"
        conditions.append(
            "(c.oracle_text LIKE ? OR c.type_line LIKE ? OR c.name LIKE ?"
            " OR p.flavor_name LIKE ?)"
        )
        params.extend([theme_pat] * 4)

    # When owned, join through collection to ensure printing info
    # comes from an owned printing (not an arbitrary one)
    collection_join = ""
    if owned:
        collection_join = (
            "JOIN collection col ON col.printing_id = p.printing_id"
            " AND col.status = 'owned'"
        )

    where = " AND ".join(conditions)
    limit = int(data.get("limit", 50))

    query = f"""
        SELECT c.name as oracle_name, c.mana_cost, c.type_line, c.cmc,
               p.rarity, c.oracle_text, c.oracle_id, c.colors, c.color_identity,
               COALESCE(p.flavor_name, c.name) as name,
               p.set_code, p.collector_number,
               json_extract(p.raw_json, '$.power') as power,
               json_extract(p.raw_json, '$.toughness') as toughness,
               lp.price as price
        FROM cards c
        JOIN printings p ON p.oracle_id = c.oracle_id
        JOIN sets s ON s.set_code = p.set_code
        {collection_join}
        LEFT JOIN latest_prices lp ON lp.set_code = p.set_code
            AND lp.collector_number = p.collector_number
            AND lp.price_type = 'normal'
        WHERE {where}
        GROUP BY c.oracle_id
        ORDER BY name
        LIMIT ?
    """
    params.append(limit)

    rows = conn.execute(query, params).fetchall()
    results = []
    for r in rows:
        row = dict(r)
        if row["oracle_name"] == row["name"]:
            row.pop("oracle_name")
        results.append(row)
    return results


def printings_by_name(conn, names: list[str]) -> dict:
    """Each name's set_code and collector_number, an owned printing first."""
    results = {}
    for name in names:
        # Prefer owned printing — try oracle name then printing name
        row = conn.execute("""
            SELECT p.set_code, p.collector_number
            FROM collection col
            JOIN printings p ON p.printing_id = col.printing_id
            JOIN cards c ON c.oracle_id = p.oracle_id
            WHERE (c.name = ? OR p.flavor_name = ?)
                AND col.status = 'owned'
            LIMIT 1
        """, (name, name)).fetchone()
        if not row:
            row = conn.execute("""
                SELECT p.set_code, p.collector_number
                FROM printings p
                JOIN cards c ON c.oracle_id = p.oracle_id
                JOIN sets s ON s.set_code = p.set_code
                WHERE (c.name = ? OR p.flavor_name = ?)
                    AND s.digital = 0
                ORDER BY s.released_at DESC LIMIT 1
            """, (name, name)).fetchone()
        if row:
            results[name] = {"set_code": row["set_code"],
                             "collector_number": row["collector_number"]}
    return results


def insert_deck(conn, data: dict) -> dict:
    """Create a Jumpstart idea deck with its planned cards; the caller commits."""
    color = data.get("color")
    theme = data.get("theme")
    description = data.get("description", "")
    card_names = data.get("cards", [])
    basics_count = int(data.get("basics", 7))

    if not color or not theme or not card_names:
        raise JumpstartRefused("color, theme, and cards are required")

    thriving_names = {"W": "Thriving Heath", "U": "Thriving Isle",
                      "B": "Thriving Moor", "R": "Thriving Bluff",
                      "G": "Thriving Grove"}
    basic_names = {"W": "Plains", "U": "Island", "B": "Swamp",
                   "R": "Mountain", "G": "Forest"}

    # Check for duplicate deck name
    deck_name = f"{theme} (Jumpstart)"
    existing = conn.execute(
        "SELECT id FROM decks WHERE name = ?", (deck_name,)
    ).fetchone()
    if existing:
        raise JumpstartRefused(
            f"Deck '{deck_name}' already exists (id={existing[0]})", 409)

    # Resolve all card names to printing_ids
    def _resolve_printing(name):
        # Go straight through printings — owned copy preferred
        # Match by oracle name OR printing name (flavor_name)
        row = conn.execute(
            """SELECT p.printing_id FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               JOIN cards c ON p.oracle_id = c.oracle_id
               JOIN sets s ON p.set_code = s.set_code
               WHERE (c.name = ?
                      OR p.flavor_name = ?)
                 AND col.status = 'owned'
                 AND s.set_type NOT IN ('token', 'memorabilia')
               ORDER BY s.released_at DESC LIMIT 1""",
            (name, name),
        ).fetchone()
        if row:
            return row[0], None
        # Fall back to any real printing
        row = conn.execute(
            """SELECT p.printing_id FROM printings p
               JOIN cards c ON p.oracle_id = c.oracle_id
               JOIN sets s ON p.set_code = s.set_code
               WHERE (c.name = ?
                      OR p.flavor_name = ?)
                 AND s.digital = 0
                 AND s.set_type NOT IN ('token', 'memorabilia')
               ORDER BY s.released_at DESC LIMIT 1""",
            (name, name),
        ).fetchone()
        if row:
            return row[0], None
        return None, f"No non-digital printing for: {name}"

    def _ensure_in_collection(name):
        oracle = conn.execute(
            "SELECT oracle_id FROM cards WHERE name = ?", (name,)
        ).fetchone()
        if not oracle:
            oracle = conn.execute(
                """SELECT c.oracle_id FROM printings p
                   JOIN cards c ON c.oracle_id = p.oracle_id
                   WHERE p.flavor_name = ?
                   LIMIT 1""",
                (name,),
            ).fetchone()
        if not oracle:
            return
        oid = oracle[0]
        existing = conn.execute(
            """SELECT col.id FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               WHERE p.oracle_id = ? AND col.status = 'owned' LIMIT 1""",
            (oid,),
        ).fetchone()
        if existing:
            return
        printing = conn.execute(
            """SELECT p.printing_id FROM printings p
               JOIN sets s ON s.set_code = p.set_code
               WHERE p.oracle_id = ? AND s.digital = 0
               ORDER BY s.released_at DESC LIMIT 1""",
            (oid,),
        ).fetchone()
        if printing:
            conn.execute(
                """INSERT INTO collection (printing_id, finish, status, source,
                                           acquired_at, card_name)
                   VALUES (?, 'nonfoil', 'owned', 'manual', ?,
                           (SELECT card_name FROM printings WHERE printing_id = ?))""",
                (printing[0], now_iso(), printing[0]),
            )

    expected_cards = []
    for name in card_names:
        pid, err = _resolve_printing(name)
        if err:
            raise JumpstartRefused(err)
        expected_cards.append({"printing_id": pid, "zone": "mainboard",
                               "quantity": 1, "name": name})

    # Ensure thriving land in collection and resolve
    if color == "C":
        pass  # Colorless decks have no thriving/basic lands
    elif len(color) == 1:
        thriving_name = thriving_names.get(color)
        basic_name = basic_names.get(color)
        if not thriving_name:
            raise JumpstartRefused(f"Invalid color: {color}")
        _ensure_in_collection(thriving_name)
        thriving_pid, err = _resolve_printing(thriving_name)
        if err:
            raise JumpstartRefused(err)
        basic_pid, err = _resolve_printing(basic_name)
        if err:
            raise JumpstartRefused(err)

        expected_cards.append({"printing_id": thriving_pid, "zone": "mainboard",
                               "quantity": 1, "name": thriving_name})
        expected_cards.append({"printing_id": basic_pid, "zone": "mainboard",
                               "quantity": basics_count, "name": basic_name})
    else:
        # Multicolor: one thriving land for the first color,
        # split basics evenly between colors
        colors = list(color)
        first_color = colors[0]
        thriving_name = thriving_names.get(first_color)
        if not thriving_name:
            raise JumpstartRefused(f"Invalid color: {color}")
        _ensure_in_collection(thriving_name)
        thriving_pid, err = _resolve_printing(thriving_name)
        if err:
            raise JumpstartRefused(err)
        expected_cards.append({"printing_id": thriving_pid, "zone": "mainboard",
                               "quantity": 1, "name": thriving_name})
        # Split basics: e.g. 7 basics across 2 colors → 4 + 3
        per_color = basics_count // len(colors)
        remainder = basics_count % len(colors)
        for i, c in enumerate(colors):
            bname = basic_names.get(c)
            if not bname:
                raise JumpstartRefused(f"Invalid color in pair: {c}")
            qty = per_color + (1 if i < remainder else 0)
            if qty > 0:
                bpid, err = _resolve_printing(bname)
                if err:
                    raise JumpstartRefused(err)
                expected_cards.append({"printing_id": bpid, "zone": "mainboard",
                                       "quantity": qty, "name": bname})

    # Dedup by (printing_id, zone) — card list may already contain
    # a land that was also auto-appended above
    deduped = {}
    for card in expected_cards:
        key = (card["printing_id"], card["zone"])
        if key in deduped:
            deduped[key]["quantity"] += card["quantity"]
        else:
            deduped[key] = dict(card)
    expected_cards = list(deduped.values())

    # Create deck
    ts = now_iso()
    conn.execute(
        """INSERT INTO decks (name, description, format, state_id,
           origin_set_code, origin_theme, is_precon, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (deck_name, description, "jumpstart", 1, "J25", theme, 0, ts, ts),
    )
    deck_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    for card in expected_cards:
        conn.execute(
            """INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity)
               VALUES (?, ?, ?, ?)""",
            (deck_id, card["printing_id"], card["zone"], card["quantity"]),
        )

    return {
        "deck_id": deck_id,
        "name": deck_name,
        "cards": expected_cards,
    }
