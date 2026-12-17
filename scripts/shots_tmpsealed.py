import json
from pathlib import Path

PATHS = ["/sealed"]


def fill(conn):
    data = json.loads((Path(__file__).parent / "tmp-sealed.json").read_text())
    conn.execute("DELETE FROM sealed_collection")
    conn.execute("DELETE FROM sealed_prices")
    seen = set()
    for e in data["entries"]:
        u = e["sealed_product_uuid"]
        if u not in seen:
            seen.add(u)
            conn.execute("INSERT OR IGNORE INTO sets (set_code, set_name) VALUES (?, ?)", (e["set_code"], e["set_name"]))
            conn.execute("UPDATE sets SET set_name = ? WHERE set_code = ?", (e["set_name"], e["set_code"]))
            conn.execute("INSERT OR REPLACE INTO sealed_products (uuid, name, set_code, category, subtype, tcgplayer_product_id,"
                         " card_count, release_date, purchase_url_tcgplayer, contents_json, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,'x')",
                         (u, e["name"], e["set_code"], e["category"], e["subtype"], e["tcgplayer_product_id"], e["card_count"],
                          e["release_date"], e["purchase_url_tcgplayer"], e["contents_json"]))
            if e["market_price"] is not None:
                conn.execute("INSERT OR REPLACE INTO sealed_prices (tcgplayer_product_id, market_price, low_price, mid_price, high_price, observed_at)"
                             " VALUES (?,?,?,?,?,'2026-12-15')",
                             (e["tcgplayer_product_id"], e["market_price"], e["low_price"], e["mid_price"], e["high_price"]))
        cols = ["sealed_product_uuid", "quantity", "condition", "purchase_price", "purchase_date", "source", "seller_name", "notes", "status", "sale_price", "added_at"]
        conn.execute(f"INSERT INTO sealed_collection ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [e[c] for c in cols])
