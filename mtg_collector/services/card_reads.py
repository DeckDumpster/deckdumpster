"""Card, price, booster and set-page reads shared by the routes and the /mcp tools."""

from __future__ import annotations

import json
import re

from mtg_collector.db.browse_cards import attach_browse_fields
from mtg_collector.db.card_rules import card_rules
from mtg_collector.db.mtgjson_faces import front_face_bulk_sql
from mtg_collector.services.pack_generator import PackGenerator, ck_url_of
from mtg_collector.services.page_params import PageParamError, _parse_page_params


def price_history(conn, set_code: str, collector_number: str) -> dict[str, list]:
    """A printing's price series, oldest first, under one "<source>_<type>" key each.

    Shared by GET /api/price-history/<set>/<cn> and the /mcp `get_price_history` tool.
    """
    rows = conn.execute(
        "SELECT source, price_type, price, observed_at FROM prices "
        "WHERE set_code = ? AND collector_number = ? ORDER BY observed_at",
        (set_code.lower(), collector_number),
    ).fetchall()
    result: dict[str, list] = {}
    for row in rows:
        key = f"{row['source']}_{row['price_type']}"
        result.setdefault(key, []).append({
            "date": row["observed_at"],
            "price": row["price"],
        })
    return result


def card_detail(conn, printing_id: str) -> dict | None:
    """Full card data for one printing: what /api/card and the MCP get_card serve."""
    return card_details(conn, [printing_id]).get(printing_id)


def card_details(conn, printing_ids: list[str]) -> dict[str, dict]:
    """``card_detail`` of each of these that is a printing, in the same few statements
    however many there are."""
    wanted = (json.dumps(printing_ids),)
    rows = conn.execute(
        """
        SELECT
            card.oracle_id, card.name, card.type_line, card.mana_cost, card.cmc,
            card.colors, card.color_identity,
            p.set_code, s.set_name, p.collector_number, p.rarity,
            p.printing_id, p.image_uri, p.artist,
            p.frame_effects, p.border_color, p.full_art, p.promo,
            p.promo_types, p.finishes,
            p.flavor_name,
            p.layout,
            p.face0_mana_cost as face0_mana,
            p.face1_mana_cost as face1_mana
        FROM printings p
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
        WHERE p.printing_id IN (SELECT value FROM json_each(?))
        """,
        wanted,
    ).fetchall()
    ids = [row["printing_id"] for row in rows]
    rules = card_rules(conn, ids)
    prices = {
        (r["printing_id"], r["source"], r["price_type"]): str(r["price"])
        for r in conn.execute(
            """SELECT p.printing_id, lp.source, lp.price_type, lp.price
                 FROM json_each(?) want
                CROSS JOIN printings p ON p.printing_id = want.value
                CROSS JOIN latest_prices lp ON lp.set_code = lower(p.set_code)
                                           AND lp.collector_number = p.collector_number""", wanted)
    }
    urls = {
        r["printing_id"]: r for r in conn.execute(
            front_face_bulk_sql("mp.printing_id, mp.ck_url, mp.ck_url_foil", "SELECT value FROM json_each(?)"), wanted)
    }
    return {row["printing_id"]: _card_detail(row, rules[row["printing_id"]], prices, urls.get(row["printing_id"])) for row in rows}


def _card_detail(row, rules: dict, prices: dict, url) -> dict:
    mana_cost = row["mana_cost"]
    if not mana_cost:
        face0 = row["face0_mana"] or ""
        face1 = row["face1_mana"] or ""
        if face0 or face1:
            mana_cost = " // ".join(p for p in [face0, face1] if p)

    result = {
        "oracle_id": row["oracle_id"],
        "name": row["flavor_name"] or row["name"],
        "oracle_name": row["name"] if row["flavor_name"] and row["flavor_name"] != row["name"] else None,
        "type_line": row["type_line"],
        "mana_cost": mana_cost,
        "cmc": row["cmc"],
        "colors": row["colors"],
        "color_identity": row["color_identity"],
        "set_code": row["set_code"],
        "set_name": row["set_name"],
        "collector_number": row["collector_number"],
        "rarity": row["rarity"],
        "printing_id": row["printing_id"],
        "image_uri": row["image_uri"],
        "artist": row["artist"],
        "frame_effects": row["frame_effects"],
        "border_color": row["border_color"],
        "full_art": bool(row["full_art"]),
        "promo": bool(row["promo"]),
        "promo_types": row["promo_types"],
        "finishes": row["finishes"],
        "layout": row["layout"] or "normal",
        **rules,
    }

    printing_id = row["printing_id"]
    finishes = json.loads(row["finishes"]) if row["finishes"] else []
    foil_only = "nonfoil" not in finishes
    price_type = "foil" if foil_only else "normal"
    result["ck_price"] = (prices.get((printing_id, "cardkingdom", f"buylist_{price_type}"))
                          or prices.get((printing_id, "cardkingdom", price_type)))
    result["tcg_price"] = prices.get((printing_id, "tcgplayer", price_type))
    result["ck_url"] = ck_url_of(url, foil_only)
    return result


#: Distinct (set_code, collector_number) pairs looked up per price statement.
#: Each pair binds two parameters, so a statement holds at most 1,000 of them
#: however many cards were asked for -- the point of the constant, and the whole
#: point of the batching.  Statements sized by the caller's result set are the
#: defect de-ckq removed from /api/collection, where 112,809 rows built one
#: statement with 225,618 bound parameters against a SQLITE_MAX_VARIABLE_NUMBER
#: of 250,000.  The callers left here are nowhere near that -- the largest real
#: booster product measured 779 distinct cards -- so this is the pattern being
#: closed, not a live overflow being averted.
_PRICE_LOOKUP_BATCH = 500


def _bulk_attach_prices(conn, cards: list[dict]) -> None:
    """Batch-attach tcg_price and ck_price to a list of card dicts.

    Uses batched SQL queries instead of per-card connections.
    Each card dict must have set_code, collector_number, and foil (bool).
    """
    if not cards:
        return
    unique_pairs = list({(c.get("set_code", "").lower(), c.get("collector_number", "")) for c in cards})
    if not unique_pairs:
        return
    price_map: dict[tuple, str] = {}
    for start in range(0, len(unique_pairs), _PRICE_LOOKUP_BATCH):
        batch = unique_pairs[start:start + _PRICE_LOOKUP_BATCH]
        ph = ",".join("(?,?)" for _ in batch)
        params = [v for pair in batch for v in pair]
        for r in conn.execute(
            f"SELECT set_code, collector_number, source, price_type, price "
            f"FROM latest_prices WHERE (set_code, collector_number) IN ({ph})",
            params,
        ).fetchall():
            price_map[(r["set_code"], r["collector_number"], r["source"], r["price_type"])] = str(r["price"])
    for card in cards:
        sc = card.get("set_code", "").lower()
        cn = card.get("collector_number", "")
        pt = "foil" if card.get("foil") else "normal"
        card["tcg_price"] = price_map.get((sc, cn, "tcgplayer", pt))
        card["ck_price"] = price_map.get((sc, cn, "cardkingdom", f"buylist_{pt}")) or price_map.get((sc, cn, "cardkingdom", pt))


#: A set code as Scryfall and MTGJSON both write it: lowercase alphanumeric.
#: Length is deliberately unbounded -- codes have grown from three characters
#: to six and a cap here would reject a real set as malformed.
_SET_CODE_RE = re.compile(r"[a-z0-9]+")


def _parse_set_code(raw: str) -> str:
    """Return the canonical set code, or raise PageParamError.

    "Not cached (run `mtg cache all` to populate)" is the right answer only for
    a code that could name a set and does not.  `/sets/` asked for the empty
    code and got that message, which names a plausible wrong cause: it sends
    the reader to the catalogue -- a fetch, an import, a backfill -- while the
    fault is entirely in the URL.  An error that is trusted and wrong costs
    more than a generic one, so a code that cannot name a set is a 400 about
    the code and says nothing about the cache.
    """
    code = raw.strip().lower()
    if not _SET_CODE_RE.fullmatch(code):
        raise PageParamError(
            f"set code must be a non-empty alphanumeric code, got {raw!r}"
        )
    return code


def _parse_set_browse_params(params: dict):
    """Return the /api/set-browse view params, or raise PageParamError.

    Every unknown value is a 400 rather than a fallback to the default. A view
    that quietly ignored `sort=collector` would hand back a grid in the wrong
    order and look like the endpoint was broken; the caller can fix a typo, and
    cannot fix a silent one.
    """
    from mtg_collector.db.set_browse import (
        DEFAULT_SECTIONS,
        FILTERS,
        SECTIONS,
        SORT_KEYS,
        BrowseParams,
    )

    def _one(name: str, default: str, allowed) -> str:
        value = params.get(name, [""])[0].strip() or default
        if value not in allowed:
            raise PageParamError(f"{name} must be one of {', '.join(allowed)}")
        return value

    raw_sections = params.get("sections", [""])[0].strip()
    if raw_sections:
        sections = tuple(s.strip() for s in raw_sections.split(",") if s.strip())
        unknown = [s for s in sections if s not in SECTIONS]
        if unknown or not sections:
            raise PageParamError(f"sections must be a comma-separated subset of {', '.join(SECTIONS)}")
    else:
        sections = DEFAULT_SECTIONS

    return BrowseParams(
        sort=_one("sort", "number", SORT_KEYS),
        order=_one("order", "asc", ("asc", "desc")),
        filter=_one("filter", "all", FILTERS),
        sections=sections,
        q=params.get("q", [""])[0].strip(),
    )


class SetNotCached(LookupError):
    """A set with no cached card list, so no binder to show."""


def parse_set_browse_request(raw_set_code: str, params: dict) -> tuple:
    """(set_code, limit, offset, view) for set_browse_page, or PageParamError.

    ``params`` is the query string as ``parse_qs`` reads it. Apart from the
    read so that a bad request is refused without opening a database.
    """
    return (_parse_set_code(raw_set_code), *_parse_page_params(params),
            _parse_set_browse_params(params))


def set_browse_page(conn, set_code: str, limit: int, offset: int, view) -> dict:
    """What /api/set-browse and the MCP get_set_cards serve, or SetNotCached."""
    from mtg_collector.db.models import SetRepository
    from mtg_collector.db.set_browse import browse_set

    # A set with no cached card list has no binder to render, and inventing an
    # empty one would read as a set you own none of.
    if not SetRepository(conn).is_cards_cached(set_code):
        raise SetNotCached(f"Set '{set_code}' not cached (run `mtg cache all` to populate)")

    row = conn.execute("SELECT value FROM settings WHERE key = 'price_sources'").fetchone()
    first_source = (row["value"] if row else "tcg,ck").split(",")[0]
    return browse_set(conn, set_code, view, limit=limit, offset=offset,
                      display_source=first_source)


NO_BOOSTER_DATA = "AllPrintings.json not loaded — run: mtg data fetch"


def booster_pack(generator: PackGenerator, conn, set_code: str, product: str,
                 seed: int | None = None) -> dict:
    """What /api/generate and the MCP generate_booster serve."""
    result = generator.generate_pack(set_code, product, seed=seed)
    _bulk_attach_prices(conn, result["cards"])
    attach_browse_fields(conn, result["cards"])
    return result


def booster_sheets(generator: PackGenerator, conn, set_code: str, product: str,
                   sheet: str | None = None, cards: bool = True) -> dict:
    """What /api/sheets and the MCP get_booster_sheets serve."""
    result = generator.get_sheet_data(set_code, product, sheet=sheet, cards=cards)
    if cards:
        found = [c for entry in result["sheets"].values() for c in entry["cards"]]
        _bulk_attach_prices(conn, found)
        attach_browse_fields(conn, found)
    return result


def finish_deck_cards(cards: list) -> list:
    """Normalise the rows a deck, binder or box sends.

    Prices and ck_url arrive on the row from the query's enrichment joins
    (mtg_collector/db/enrich.py), which the collection list and the card detail
    page also use, so all link a double-faced card to the same product. As on
    /api/collection, the payload carries prices as strings.
    """
    for card in cards:
        card["layout"] = card.get("layout") or "normal"
        card["tcg_price"] = None if card["tcg_price"] is None else str(card["tcg_price"])
        card["ck_price"] = None if card["ck_price"] is None else str(card["ck_price"])
    return cards
