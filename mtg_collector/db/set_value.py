"""Every printing of some sets with its price: what the Set value page charts.

`POST /api/set-value-data` and the `get_set_values` tool both answer from here.
"""


def set_value_cards(conn, sets: list[str], source: str = "tcgplayer",
                    price_type: str = "normal") -> list[dict]:
    """One row per printing of `sets`, by set and then by price, dearest first.

    `price` is the latest `price_type` (normal | foil) price from `source`
    (tcgplayer | cardkingdom), or None; `owned` counts the printing's copies.
    """
    # CK prices are stored as buylist_normal/buylist_foil
    db_price_type = f"buylist_{price_type}" if source == "cardkingdom" else price_type
    placeholders = ",".join("?" for _ in sets)
    params = [source, db_price_type] + [s.lower() for s in sets]
    rows = conn.execute(
        f"""SELECT c.name, p.layout, p.set_code, s.set_name, p.collector_number,
                   p.rarity, c.colors, lp.price,
                   p.finishes, p.frame_effects, p.border_color,
                   p.full_art, p.promo, p.promo_types, p.image_uri,
                   (SELECT COUNT(*) FROM collection col
                    WHERE col.printing_id = p.printing_id) AS owned
            FROM printings p
            JOIN cards c ON p.oracle_id = c.oracle_id
            JOIN sets s ON p.set_code = s.set_code
            LEFT JOIN latest_prices lp
                ON lp.set_code = p.set_code
                AND lp.collector_number = p.collector_number
                AND lp.source = ? AND lp.price_type = ?
            WHERE p.set_code IN ({placeholders})
            ORDER BY p.set_code, lp.price DESC""",
        params,
    ).fetchall()
    return [
        {**dict(r), "price": float(r["price"]) if r["price"] is not None else None}
        for r in rows
    ]
