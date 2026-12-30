"""Crack-a-pack web server: mtg crack-pack-server --port 8080"""

import gzip
import json
import os
import re
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, unquote, urlparse

from mtg_collector.access import multitenant_enabled
from mtg_collector.cli.page_routes import PageRoute, match_page_route
from mtg_collector.db.browse_cards import attach_browse_fields
from mtg_collector.db.card_entry import owned_copies, shown_printing
from mtg_collector.db.card_rules import card_rules, with_rules
from mtg_collector.db.connection import get_db_path, open_catalog_connection
from mtg_collector.db.enrich import (
    CK_PRICE_SQL,
    ROW_IS_FOIL,
    TCG_PRICE_SQL,
    enrich_columns,
    enrich_joins,
    enrich_price_joins,
    first_price_source,
    price_sql,
)
from mtg_collector.db.mtgjson_faces import front_face_bulk_sql
from mtg_collector.db.set_value import set_value_cards
from mtg_collector.http_cache import (
    CACHE_API,
    CACHE_DOCUMENT,
    CACHE_HASHED_ASSET,
    CACHE_IMAGE_REDIRECT,
    RangeNotSatisfiable,
    compute_etag,
    etag_matches,
    negotiate_gzip,
    parse_range,
)
from mtg_collector.native_reply import request_tenant_id
from mtg_collector.search.keywords import load_keywords
from mtg_collector.services import ingest
from mtg_collector.services.pack_generator import PackGenerator, UnknownSheet, ck_url_of

# The photo steps live in services; these names are still found here by the
# server's startup, demo setup and the suites written against this module.
from mtg_collector.services.photo_ingest import (  # noqa: F401
    _batch_ingest_query,
    _refinish_ingest_image,
    _reset_ingest_image,
    recent_ingest_images,
)
from mtg_collector.services.recognition import (  # noqa: F401
    _process_image_background,
    _recover_pending_images,
)
from mtg_collector.static_assets import hasher_for
from mtg_collector.tenancy import paths as tenant_paths
from mtg_collector.tenancy.connection import tenant_connection
from mtg_collector.tenancy.fairpool import FairPool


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


# ── Background ingest worker ──
_ingest_executor: FairPool | None = None
_background_db_path: str | None = None
_shared_db_path: str | None = None


#: Stand-in for "the card name", substituted per template in _api_collection.
#: The name is denormalised onto both `printings` and `collection` so that
#: whichever table a template drives from carries its own sort key; which of
#: the two copies a query reads is a property of the template, not of the sort.
_NAME = "<card_name>"


# /api/collection prices and Card Kingdom link, folded into the main query.
# The joins themselves live in mtg_collector/db/enrich.py, because the deck
# page and the binder-page view render the same three values and used to each
# carry their own copy of the logic; see that module for why every join binds
# zero parameters and matches at most one row.
# This endpoint lists *copies*, so it prices each one in the finish it was
# recorded in, and a row with no copy (is:unowned) as its printing is. The Card Kingdom link resolves to the front face's uuid
# (mtgjson_faces, via enrich.py) so this page, /card/:set/:cn, the binder grid
# and the deck page cannot drift into linking one card to two products.
_ENRICH_JOINS = enrich_joins(ROW_IS_FOIL)

# The price joins alone -- every _ENRICH_JOINS entry that a display price can be
# built from, without the ck_url lookup.  The totals scan the whole result, so
# they take this rather than the full set.
_ENRICH_PRICE_JOINS = enrich_price_joins(ROW_IS_FOIL)

_ENRICH_COLUMNS = enrich_columns(ROW_IS_FOIL)


# The one price the client renders, and the joins that expression is built from.
# The `price_sources` setting picks it: the first entry is the column the table
# shows, so it is also what `sort=price` orders by, what the status-line totals
# are summed from, and what the `price:` search keyword filters on.  One number
# on screen, one number every control acts on.
_CK_PRICE_SQL = CK_PRICE_SQL
_TCG_PRICE_SQL = TCG_PRICE_SQL
_CK_PRICE_JOINS = _ENRICH_JOINS[:2]
_TCG_PRICE_JOINS = _ENRICH_JOINS[2:3]


def _display_price(conn) -> tuple[str, str, list[str]]:
    """(first source, the price expression, the joins that expression needs)."""
    first_source = first_price_source(conn)
    joins = _CK_PRICE_JOINS if first_source == "ck" else _TCG_PRICE_JOINS
    return first_source, price_sql(first_source), list(joins)


#: The count body's whole SELECT list.  It reads no column, which is why the
#: count can drop more joins than the totals can.
_COUNT_SELECT = "1"


def _keep_join(alias: str, join_sql: str) -> str:
    """Every join, unconditionally -- what the page and the totals bodies take."""
    return join_sql


# `total`, `total_qty` and `total_value` are produced by aggregating over a
# body whose SELECT list reads almost nothing -- the literal 1 for the count,
# a qty expression and a price for the totals.  Every join that list does not
# reach, and that the WHERE and the conditional joins do not reach either, is
# one the body walks 110,018 times for columns nothing reads.  Measured
# in-process on a 110,018-printing catalogue with 15,045 owned copies and
# 440,072 price rows, no ANALYZE, changing only this code: `is:unowned`'s first
# paint 1,602 ms -> 183 ms, the owned page's 472 ms -> 319 ms (de-5l08).
#
# Most of that is one plan change rather than the seeks themselves.  The count
# body scans idx_printings_card_name, and reading `p.oracle_id` for the `cards`
# join is what stops that scan being a *covering* one -- the count alone
# measured 1,004 ms with cards/sets/orders and 65 ms without.
#
# Three separate arguments say a dropped join cannot change the answer, and
# each join is dropped on the strength of exactly one of them:
#
#   `orders`, `decks`, `binders` -- joined on an INTEGER PRIMARY KEY, so each
#   matches at most one row, and each is a LEFT JOIN, so each matches at least
#   one.  Row count is unchanged whatever the data holds.
#
#   `cards`, `sets` -- joined on the other table's PRIMARY KEY, so at most one
#   row again; INNER, so dropping them can only change the answer if a printing
#   exists whose oracle_id or set_code has no parent row.  It cannot:
#   `PrintingRepository.upsert` is the only INSERT INTO printings in this
#   codebase, both columns are NOT NULL REFERENCES, and every path that writes
#   printings opens its connection through
#   `get_connection(get_shared_write_path(...))` -- which is the branch that
#   sets `PRAGMA foreign_keys = ON`, in split-DB mode and monolithic mode
#   alike, so SQLite rejects the orphan at INSERT.  The 110,018-printing
#   production catalogue holds zero of them in either direction.
#
#   `deck_cards` -- the one join here that can fan a row out, so it is dropped
#   only on a template that GROUPs, where the key names no dc column and the
#   duplicates collapse back into the same groups.  `expand=copies` has no
#   GROUP BY and pages those duplicates, so it passes `groups=False` and keeps
#   the join.
#
# None of this applies to the page body, whose SELECT list renders columns from
# all of them.
def _aggregate_body_joins(*fragments: str, groups: bool):
    """Return `keep(alias, join_sql)` for one aggregate body: the SQL, or "".

    `fragments` is every piece of SQL that body will carry apart from the joins
    themselves -- its SELECT list, its WHERE, and its conditional-join block.
    An alias can be needed by any of the three: `is:wanted`'s wishlist join
    reads `card.oracle_id`, and the totals' SELECT list reads whichever price
    the `price_sources` setting picked.  Passing the real strings rather than
    trusting a comment is what makes a later edit to any of them keep its join.
    """
    def reads(alias: str) -> bool:
        # Anchored on the left so the `s.` in `printings.set_code` is not read
        # as a reference to the `sets` alias.
        pattern = re.compile(rf"(?<![\w.]){re.escape(alias)}\.")
        return any(pattern.search(f) for f in fragments)

    def keep(alias: str, join_sql: str) -> str:
        if alias == "dc" and (not groups or reads("d")):
            # `decks` is joined through `deck_cards`, so the two go together.
            return join_sql
        return join_sql if reads(alias) else ""

    return keep


# Page bounds for /api/collection. Measured on the real payload (108,630 rows
# for is:unowned): a 250-row page is 212 KB raw / 28 KB gzipped and 434 round
# trips to walk the catalog; 1000 is 855 KB / 103 KB and 108 trips. There is no
# unbounded escape hatch and no sentinel — every caller takes these semantics.
COLLECTION_LIMIT_DEFAULT = 250
COLLECTION_LIMIT_MAX = 1000


def _normalize_page_path(path: str) -> str:
    """Drop a trailing slash from a page path: `/sets/` is `/sets`.

    Every page route here is a pair -- an exact match for the parent (`/sets`,
    `/decks`, `/orders`) and a prefix match for the child (`/sets/:code`,
    `/decks/:id`) -- and a trailing slash falls to the child with an empty
    name.  `/sets/` served the binder grid for a set whose code was `""`, which
    rendered as a set you own nothing from.  A trailing slash is not a request
    for a child called nothing, so it is stripped once here rather than guarded
    at each of the pairs.

    API paths are left exactly as they arrive.  They are built by our own JS
    rather than typed, and `/api/set-browse/` has to keep reaching its handler
    so the answer is a 400 naming the empty code -- normalising it away would
    turn that into a bare 404.
    """
    if path.startswith("/api/"):
        return path
    return path.rstrip("/") or "/"


class PageParamError(ValueError):
    """A limit/offset the caller must fix. Surfaced as a 400, never clamped."""


def _parse_page_params(params: dict) -> tuple[int, int]:
    """Return (limit, offset) from query params, or raise PageParamError."""
    limit = _page_int(params, "limit", COLLECTION_LIMIT_DEFAULT)
    offset = _page_int(params, "offset", 0)
    if not 1 <= limit <= COLLECTION_LIMIT_MAX:
        raise PageParamError(f"limit must be between 1 and {COLLECTION_LIMIT_MAX}")
    if offset < 0:
        raise PageParamError("offset must be 0 or greater")
    return limit, offset


def _parse_known_total(params: dict) -> int | None:
    """Return the whole-result count the caller already holds, or None.

    `total` describes the result, not the window, so a client walking a result
    it is holding on screen receives the same number over and over -- and every
    window after the first re-derives it by walking the entire grouped body.
    Measured on 110,018 printings, one window at offset=50000 of an is:unowned
    result: 2251 ms for the page, 929 ms to count what the client already had
    (de-j9b).

    A caller that has the number says so and is given it back. Absent, the
    server counts as it always did -- a caller that opens a window cold has no
    number to echo, and taking `total` off later windows entirely would leave
    it no way to get one.
    """
    if not params.get("known_total", [""])[0].strip():
        return None
    total = _page_int(params, "known_total", 0)
    if total < 0:
        raise PageParamError("known_total must be 0 or greater")
    return total


def _page_int(params: dict, name: str, default: int) -> int:
    raw = params.get(name, [""])[0].strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise PageParamError(f"{name} must be an integer") from None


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


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class CrackPackHandler(BaseHTTPRequestHandler):
    """HTTP handler for crack-a-pack web UI."""

    @property
    def tenant_id(self):
        """The requesting tenant's database_id; None is single-tenant mode.

        Read from the tenant the front door bound for this request, never stored
        on the handler: the only thing image paths and OCR jobs are keyed on, and
        a value nobody had to remember to set cannot be left at None in multi mode
        (it was, and every image path fell through to the global directory).
        """
        return request_tenant_id()

    # HTTP/1.1 keep-alive: reuses one TCP+TLS connection for the whole page's
    # assets instead of a fresh handshake per request. Requires Content-Length
    # on every response that has a body -- `_respond` sets it, and the 304 and
    # 416 paths deliberately do not, because neither carries one.
    protocol_version = "HTTP/1.1"

    def __init__(self, generator: PackGenerator, static_dir: Path, db_path: str, *args, **kwargs):
        self.generator = generator
        self.static_dir = static_dir
        self.db_path = db_path
        # Process-wide, not per-handler: a handler is constructed per request,
        # so a cache living here would re-hash every asset on every page load.
        self.assets = hasher_for(static_dir)
        super().__init__(*args, **kwargs)

    def _get_conn(self):
        """Get a DB connection, optionally ATTACHing a shared reference DB."""
        return tenant_connection(self.db_path, _shared_db_path)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = _normalize_page_path(parsed.path)
        params = parse_qs(parsed.query)

        page = match_page_route(path)
        if page is not None:
            self._serve_page(page)
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("GET", path, params)
        elif path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("GET", path, params)
        elif path.startswith("/api/cubes"):
            self._cubes_route("GET", path, params)
        elif path == "/api/sets":
            self._api_sets()
        elif path == "/api/sets/index":
            self._api_sets_index()
        elif path == "/api/cached-sets":
            self._api_cached_sets()
        elif path == "/api/search-suggest":
            self._api_search_suggest(params)
        elif path == "/api/products":
            set_code = params.get("set", [""])[0]
            self._api_products(set_code)
        elif path == "/api/sheets":
            set_code = params.get("set", [""])[0]
            product = params.get("product", [""])[0]
            # A blank `sheet=` names no sheet, so it must not read as absent.
            sheet = parse_qs(parsed.query, keep_blank_values=True).get("sheet", [None])[0]
            cards = params.get("cards", [""])[0] != "0"
            self._api_sheets(set_code, product, sheet, cards)
        elif path.startswith("/api/collection/") and path.endswith("/history"):
            cid = path[len("/api/collection/"):-len("/history")]
            if cid.isdigit():
                self._api_collection_history(int(cid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path == "/api/collection/copies":
            self._api_collection_copies(params)
        elif path == "/api/collection/growth":
            self._api_collection_growth(params)
        elif path == "/api/collection":
            self._api_collection(params)
        elif path == "/api/search":
            # Legacy alias for /api/collection, kept for external callers since
            # 24fc389. Not a redirect and not a second implementation: the same
            # handler runs, so both routes take the same params, the same page
            # bounds and the same response shape, and neither can drift from the
            # other. tests/integration/test_search_alias.py pins that. Anything
            # /api/search should do differently belongs in _api_collection.
            self._api_collection(params)
        elif path == "/api/wishlist":
            self._api_wishlist_list(params)
        elif path.startswith("/api/wishlist/") and path[len("/api/wishlist/"):].isdigit():
            self._api_wishlist_get(int(path[len("/api/wishlist/"):]))
        elif path == "/api/cards/by-name":
            self._api_card_by_name(params)
        elif path == "/api/cards/search":
            self._api_cards_search(params)
        elif path == "/api/card/by-set-cn":
            self._api_card_by_set_cn(params)
        elif path == "/api/card/page":
            self._api_card_page(params)
        elif path.startswith("/api/card/"):
            printing_id = path[len("/api/card/"):]
            self._api_card(printing_id)
        elif path.startswith("/api/set-browse/"):
            set_code = path[len("/api/set-browse/"):]
            self._api_set_browse(set_code, params)
        elif path in ("/api/batches", "/api/corner-batches"):
            self._api_batches_list(params)
        elif (path.startswith("/api/batches/") or path.startswith("/api/corner-batches/")) and path.endswith("/cards"):
            prefix = "/api/batches/" if path.startswith("/api/batches/") else "/api/corner-batches/"
            bid = path[len(prefix):-len("/cards")]
            if bid.isdigit():
                self._api_batch_cards(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path == "/api/orders":
            self._api_orders_list(params)
        elif path.startswith("/api/orders/") and path.endswith("/cards"):
            oid = path[len("/api/orders/"):-len("/cards")]
            self._api_order_cards(int(oid))
        elif path.startswith("/api/orders/"):
            oid = path[len("/api/orders/"):]
            if oid.isdigit():
                self._api_order_get(int(oid))
        elif path == "/api/settings":
            self._api_get_settings()
        elif path == "/api/prices-status":
            self._api_prices_status()
        elif path.startswith("/api/price-history/"):
            parts = path[len("/api/price-history/"):].split("/", 1)
            if len(parts) == 2:
                self._api_price_history(parts[0], parts[1])
            else:
                self._send_json({"error": "Expected /api/price-history/{set_code}/{collector_number}"}, 400)
        elif path == "/api/shorten":
            self._api_shorten(params)
        # Ingest2 API routes
        elif path == "/api/ingest2/images":
            self._api_ingest2_images(params)
        elif path == "/api/ingest2/counts":
            self._api_ingest2_counts()
        elif path == "/api/ingest2/usage-stats":
            self._api_ingest2_usage_stats(params)
        elif path == "/api/ingest2/recent":
            self._api_ingest2_recent(params)
        elif path == "/api/ingest2/pending-disambiguation":
            self._api_ingest2_pending_disambiguation()
        elif path.startswith("/api/ingest2/images/"):
            image_id = path[len("/api/ingest2/images/"):]
            self._api_ingest2_image_detail(int(image_id))
        elif path.startswith("/api/ingest2/process/"):
            image_id = path[len("/api/ingest2/process/"):]
            self._api_ingest2_process_sse(int(image_id))
        elif path == "/api/ingest2/next-card":
            image_id = params.get("image_id", [""])[0]
            self._api_ingest2_next_card(int(image_id) if image_id else None)
        elif path.startswith("/api/ingest/image/"):
            filename = unquote(path[len("/api/ingest/image/"):])
            self._api_serve_image("ingest", filename)
        elif path.startswith("/api/source-image/"):
            self._api_serve_image("source", unquote(path[len("/api/source-image/"):]))
        # Sealed product API routes
        elif path == "/api/sealed/products/sets":
            self._api_sealed_products_sets()
        elif path.startswith("/api/sealed/products/") and path.endswith("/contents"):
            uuid = path[len("/api/sealed/products/"):-len("/contents")]
            self._api_sealed_product_contents(uuid)
        elif path.startswith("/api/sealed/products/"):
            uuid = path[len("/api/sealed/products/"):]
            self._api_sealed_product_detail(uuid)
        elif path == "/api/sealed/products":
            self._api_sealed_products(params)
        elif path == "/api/sealed/prices-status":
            self._api_sealed_prices_status()
        elif path.startswith("/api/sealed/prices/"):
            tcg_id = path[len("/api/sealed/prices/"):]
            self._api_sealed_price_history(tcg_id)
        elif path == "/api/sealed/collection/stats":
            self._api_sealed_collection_stats()
        elif path == "/api/sealed/collection":
            self._api_sealed_collection_list(params)
        # Deck Builder API routes
        elif path == "/api/deck-builder/commanders":
            self._api_builder_commanders(params)
        elif path == "/api/deck-builder/commanders/browse":
            self._api_builder_browse_commanders(params)
        elif path.startswith("/api/deck-builder/") and path.endswith("/search"):
            did = path[len("/api/deck-builder/"):-len("/search")]
            if did.isdigit():
                self._api_builder_search(int(did), params)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith(("/build", "/owned")):
            did, _, what = path[len("/api/deck-builder/"):].rpartition("/")
            if did.isdigit():
                self._api_builder_page_read(int(did), what, params)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/mana-analysis"):
            did = path[len("/api/deck-builder/"):-len("/mana-analysis")]
            if did.isdigit():
                self._api_builder_mana_analysis(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and not path.endswith("/cards"):
            did = path[len("/api/deck-builder/"):]
            if did.isdigit():
                self._api_builder_get(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        # Printing API routes
        elif path.startswith("/api/printings/by-oracle/"):
            oracle_id = path[len("/api/printings/by-oracle/"):]
            self._api_printings_by_oracle(oracle_id)
        # Deck API routes
        elif path == "/api/decks/by-origin":
            self._api_deck_by_origin(params)
        elif path == "/api/decks":
            self._api_decks_list(params)
        elif path.startswith("/api/decks/") and path.endswith("/expected"):
            did = path[len("/api/decks/"):-len("/expected")]
            if did.isdigit():
                self._api_deck_expected_get(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/acquire"):
            did = path[len("/api/decks/"):-len("/acquire")]
            if did.isdigit():
                self._api_deck_acquire_preview(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/completeness"):
            did = path[len("/api/decks/"):-len("/completeness")]
            if did.isdigit():
                self._api_deck_completeness(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/validate"):
            did = path[len("/api/decks/"):-len("/validate")]
            if did.isdigit():
                self._api_deck_validate(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards"):
            did = path[len("/api/decks/"):-len("/cards")]
            if did.isdigit():
                self._api_deck_cards(int(did), params)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/"):
            did = path[len("/api/decks/"):]
            if did.isdigit():
                self._api_deck_get(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        # Precon / Jumpstart import picker
        elif path == "/api/precons/sets":
            self._api_precons_sets(params)
        elif path == "/api/precons/decks":
            self._api_precons_decks(params)
        # Binder API routes
        elif path == "/api/binders":
            self._api_binders_list(params)
        elif path.startswith("/api/binders/") and path.endswith("/cards"):
            bid = path[len("/api/binders/"):-len("/cards")]
            if bid.isdigit():
                self._api_binder_cards(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/"):
            bid = path[len("/api/binders/"):]
            if bid.isdigit():
                self._api_binder_get(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        # Collection view API routes
        elif path == "/api/views":
            self._api_views_list()
        elif path.startswith("/api/views/"):
            vid = path[len("/api/views/"):]
            if vid.isdigit():
                self._api_view_get(int(vid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/generate":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_generate(data)
        elif path == "/api/ingest2/upload":
            self._api_ingest2_upload()
        elif path == "/api/ingest2/set-params":
            self._api_ingest2_set_params()
        elif path == "/api/ingest2/confirm":
            self._api_ingest2_confirm()
        elif path == "/api/ingest2/skip":
            self._api_ingest2_skip()
        elif path == "/api/ingest2/correct":
            self._api_ingest2_correct()
        elif path == "/api/ingest2/search-card":
            self._api_ingest2_search_card()
        elif path == "/api/ingest2/update-cards":
            self._api_ingest2_update_cards()
        elif path == "/api/ingest2/add-card":
            self._api_ingest2_add_card()
        elif path == "/api/ingest2/remove-card":
            self._api_ingest2_remove_card()
        elif path == "/api/ingest2/delete":
            self._api_ingest2_delete()
        elif path == "/api/ingest2/reset":
            self._api_ingest2_reset()
        elif path == "/api/ingest2/refinish":
            self._api_ingest2_refinish()
        elif path == "/api/ingest2/batch-ingest":
            self._api_ingest2_batch_ingest()
        elif path == "/api/wishlist":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_wishlist_add(data)
        elif path == "/api/wishlist/bulk":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_wishlist_bulk_add(data)
        elif path == "/api/corners/detect":
            self._api_corners_detect()
        elif path == "/api/corners/commit":
            self._api_corners_commit()
        elif (path.startswith("/api/batches/") or path.startswith("/api/corner-batches/")) and path.endswith("/assign-deck"):
            prefix = "/api/batches/" if path.startswith("/api/batches/") else "/api/corner-batches/"
            bid = path[len(prefix):-len("/assign-deck")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_batch_assign_deck(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/batches/") and path.endswith("/update"):
            bid = path[len("/api/batches/"):-len("/update")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_batch_update(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path == "/api/ingest-ids/resolve":
            self._api_ingest_ids_resolve()
        elif path == "/api/ingest-ids/commit":
            self._api_ingest_ids_commit()
        elif path == "/api/order/parse":
            self._api_order_parse()
        elif path == "/api/order/resolve":
            self._api_order_resolve()
        elif path == "/api/order/commit":
            self._api_order_commit()
        elif path == "/api/orders":
            self._api_order_create()
        elif path.startswith("/api/collection/") and path.endswith("/receive"):
            cid = path[len("/api/collection/"):-len("/receive")]
            self._api_collection_receive(int(cid))
        elif path.startswith("/api/orders/") and path.endswith("/receive"):
            oid = path[len("/api/orders/"):-len("/receive")]
            self._api_order_receive(int(oid))
        elif path.startswith("/api/orders/") and path.endswith("/add-card"):
            oid = path[len("/api/orders/"):-len("/add-card")]
            self._api_order_add_card(int(oid))
        elif path.startswith("/api/wishlist/") and path.endswith("/fulfill"):
            wid = path[len("/api/wishlist/"):-len("/fulfill")]
            self._api_wishlist_fulfill(int(wid))
        elif path == "/api/collection":
            data = self._read_json_body()
            if data is None:
                return
            self._api_collection_add(data)
        elif path == "/api/collection/bulk-delete":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_collection_bulk_delete(data)
        elif path.startswith("/api/collection/") and path.endswith("/dispose"):
            entry_id = path[len("/api/collection/"):-len("/dispose")]
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_collection_dispose(int(entry_id), data)
        elif path == "/api/import/parse":
            self._api_import_parse()
        elif path == "/api/import/resolve":
            self._api_import_resolve()
        elif path == "/api/import/commit":
            self._api_import_commit()
        # Sealed price fetch + TCGPlayer lookup
        elif path == "/api/sealed/from-tcgplayer":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_from_tcgplayer(data)
        # Sealed collection POST routes
        elif path == "/api/sealed/collection":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_add(data)
        elif path == "/api/sealed/open":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_open(data)
        elif path == "/api/sealed/jumpstart-crack":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_jumpstart_crack(data)
        elif path == "/api/sealed/collection/bulk-dispose":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_bulk_dispose(data)
        elif path.startswith("/api/sealed/collection/") and path.endswith("/dispose"):
            entry_id = path[len("/api/sealed/collection/"):-len("/dispose")]
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_dispose(int(entry_id), data)
        # Deck Builder POST routes
        elif path == "/api/deck-builder":
            data = self._read_json_body()
            if data is None:
                return
            self._api_builder_create(data)
        elif path.startswith("/api/deck-builder/") and path.endswith("/cards"):
            did = path[len("/api/deck-builder/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_add_card(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/sql-search"):
            did = path[len("/api/deck-builder/"):-len("/sql-search")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_sql_search(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/add-basics"):
            did = path[len("/api/deck-builder/"):-len("/add-basics")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_add_basics(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/bling"):
            did = path[len("/api/deck-builder/"):-len("/bling")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_bling(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        # Deck POST routes
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("POST", path, {})
        elif path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("POST", path)
        elif path.startswith("/api/cubes"):
            self._cubes_route("POST", path)
        elif path == "/api/decks":
            data = self._read_json_body()
            if data is None:
                return
            self._api_deck_create(data)
        elif path == "/api/precons/import":
            data = self._read_json_body()
            if data is None:
                return
            self._api_precons_import(data)
        elif path.startswith("/api/decks/") and path.endswith("/expected"):
            did = path[len("/api/decks/"):-len("/expected")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_set(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/acquire"):
            did = path[len("/api/decks/"):-len("/acquire")]
            if did.isdigit():
                self._api_deck_acquire(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/release"):
            did = path[len("/api/decks/"):-len("/release")]
            if did.isdigit():
                self._api_deck_release(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/materialize"):
            did = path[len("/api/decks/"):-len("/materialize")]
            if did.isdigit():
                # The body is optional: {"leave": [copy ids]} names free copies not to take.
                data = {}
                if int(self.headers.get("Content-Length", 0)):
                    data = self._read_json_body()
                    if data is None:
                        return
                self._api_deck_materialize(int(did), data.get("leave", []))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/reassemble"):
            did = path[len("/api/decks/"):-len("/reassemble")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_reassemble(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/expected-cards/add"):
            did = path[len("/api/decks/"):-len("/expected-cards/add")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_add(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/expected-cards/remove"):
            did = path[len("/api/decks/"):-len("/expected-cards/remove")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_remove(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/quantity"):
            did = path[len("/api/decks/"):-len("/cards/quantity")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_adjust_quantity(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/expected-cards/swap"):
            did = path[len("/api/decks/"):-len("/expected-cards/swap")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_swap(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/lines/move"):
            did = path[len("/api/decks/"):-len("/lines/move")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_move_line(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/move"):
            did = path[len("/api/decks/"):-len("/cards/move")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_move_cards(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/swap"):
            did = path[len("/api/decks/"):-len("/cards/swap")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_swap_copy(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/by-name"):
            did = path[len("/api/decks/"):-len("/cards/by-name")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_add_card_by_name(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards"):
            did = path[len("/api/decks/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_add_cards(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        # Binder POST routes
        elif path == "/api/binders":
            data = self._read_json_body()
            if data is None:
                return
            self._api_binder_create(data)
        elif path.startswith("/api/binders/") and path.endswith("/cards/move"):
            bid = path[len("/api/binders/"):-len("/cards/move")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_move_cards(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/") and path.endswith("/cards"):
            bid = path[len("/api/binders/"):-len("/cards")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_add_cards(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        # Collection view POST routes
        elif path == "/api/views":
            data = self._read_json_body()
            if data is None:
                return
            self._api_view_create(data)
        elif path == "/api/set-value-data":
            data = self._read_json_body()
            if data is None:
                return
            self._api_set_value_data(data)
        # Jumpstart API routes
        elif path == "/api/jumpstart/find-card":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_find_card(data)
        elif path == "/api/jumpstart/insert-deck":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_insert_deck(data)
        elif path == "/api/jumpstart/printings-by-name":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_printings_by_name(data)
        elif path == "/api/jumpstart/sql-search":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_sql_search(data)
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/settings":
            self._api_put_settings()
        elif path.startswith("/api/wishlist/") and path[len("/api/wishlist/"):].isdigit():
            data = self._read_json_body()
            if data is None:
                return
            self._api_wishlist_update(int(path[len("/api/wishlist/"):]), data)
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("PUT", path, {})
        elif path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("PUT", path)
        elif path.startswith("/api/cubes"):
            self._cubes_route("PUT", path)
        elif path.startswith("/api/deck-builder/") and path.endswith("/basics"):
            did = path[len("/api/deck-builder/"):-len("/basics")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_set_basics(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/category"):
            did = path[len("/api/deck-builder/"):-len("/category")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_set_category(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/plan"):
            did = path[len("/api/deck-builder/"):-len("/plan")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_save_plan(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/sealed/collection/"):
            entry_id = path[len("/api/sealed/collection/"):]
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_update(int(entry_id), data)
        elif path.startswith("/api/orders/"):
            oid = path[len("/api/orders/"):]
            if oid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_order_update(int(oid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/collection/"):
            entry_id = path[len("/api/collection/"):]
            if entry_id.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_collection_update(int(entry_id), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/"):
            did = path[len("/api/decks/"):]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_update(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/"):
            bid, _, rest = path[len("/api/binders/"):].partition("/")
            copy_id = rest[len("cards/"):] if rest.startswith("cards/") else ""
            if bid.isdigit() and not rest:
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_update(int(bid), data)
            elif bid.isdigit() and copy_id.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_set_position(int(bid), int(copy_id), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/views/"):
            vid = path[len("/api/views/"):]
            if vid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_view_update(int(vid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("DELETE", path)
        elif path.startswith("/api/cubes"):
            self._cubes_route("DELETE", path, params)
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("DELETE", path, params)
        elif path.startswith("/api/sealed/collection/"):
            entry_id = path[len("/api/sealed/collection/"):]
            confirm = params.get("confirm", [""])[0]
            if confirm != "true":
                self._send_json({"error": "Must pass ?confirm=true"}, 400)
                return
            self._api_sealed_collection_delete(int(entry_id))
        elif path.startswith("/api/collection/") and not path.startswith("/api/collection/bulk"):
            entry_id = path[len("/api/collection/"):]
            confirm = params.get("confirm", [""])[0]
            if confirm != "true":
                self._send_json({"error": "Must pass ?confirm=true"}, 400)
                return
            self._api_collection_delete(int(entry_id))
        elif path.startswith("/api/wishlist/"):
            wid = path[len("/api/wishlist/"):]
            self._api_wishlist_delete(int(wid))
        elif path.startswith("/api/orders/"):
            oid = path[len("/api/orders/"):]
            if oid.isdigit():
                self._api_order_delete(int(oid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/cards"):
            did = path[len("/api/deck-builder/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_remove_card(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards"):
            did = path[len("/api/decks/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_remove_cards(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/"):
            did = path[len("/api/decks/"):]
            if did.isdigit():
                self._api_deck_delete(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/") and path.endswith("/cards"):
            bid = path[len("/api/binders/"):-len("/cards")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_remove_cards(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/"):
            bid = path[len("/api/binders/"):]
            if bid.isdigit():
                self._api_binder_delete(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/views/"):
            vid = path[len("/api/views/"):]
            if vid.isdigit():
                self._api_view_delete(int(vid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/batches/"):
            bid = path[len("/api/batches/"):]
            if bid.isdigit():
                self._api_batch_delete(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json({"error": "Not found"}, 404)

    _CONTENT_TYPES = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".ico": "image/x-icon",
        ".jpeg": "image/jpeg",
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".ttf": "font/ttf",
        ".eot": "application/vnd.ms-fontobject",
        ".svg": "image/svg+xml",
    }

    def _serve_page(self, route: PageRoute):
        """Serve one page from the route table (see cli/page_routes.py)."""
        if route.init_data is None:
            self._serve_static(route.template)
        else:
            self._serve_static_with_data(route.template, getattr(self, route.init_data))

    def _respond(self, body: bytes, content_type: str, cache_control: str, *,
                 status: int = 200, ranges: bool = False):
        """The one way a body leaves this server (de-dai).

        Every caller names what the response IS -- a document, a
        content-addressed asset, an API payload -- and the caching rules follow
        from that.  Nobody passes a Cache-Control string any more, because the
        bug this replaces was a correct-looking string at the wrong call site.

        Handles, in order: conditional revalidation (If-None-Match -> 304), byte
        ranges, then content encoding.  A Range request forces identity so the
        range is always a range of the representation whose ETag we quote.
        """
        # A Range request forces identity: the range must be a range of the
        # representation whose ETag we quote, and the compressed one has a
        # different ETag by construction.
        ranging = status == 200 and ranges and bool(self.headers.get("Range"))
        encoding = None
        if not ranging and negotiate_gzip(
                self.headers.get("Accept-Encoding"), content_type, len(body)):
            encoding = "gzip"

        etag = compute_etag(body, encoding=encoding) if status == 200 else None

        def _common_headers():
            self.send_header("Cache-Control", cache_control)
            self.send_header("Vary", "Accept-Encoding")
            if etag:
                self.send_header("ETag", etag)

        if etag and etag_matches(self.headers.get("If-None-Match"), etag):
            # No body, and no Content-Length: a 304 describes a response the
            # client already holds, so quoting a length here would describe
            # bytes that are not on the wire.
            self.send_response(304)
            _common_headers()
            self.end_headers()
            return

        if encoding == "gzip":
            body = gzip.compress(body)

        if ranging:
            try:
                span = parse_range(self.headers.get("Range"), len(body))
            except RangeNotSatisfiable:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(body)}")
                self.send_header("Content-Length", "0")
                _common_headers()
                self.end_headers()
                return
            if span:
                start, end = span
                chunk = body[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Accept-Ranges", "bytes")
                _common_headers()
                self.end_headers()
                self.wfile.write(chunk)
                return

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if encoding:
            self.send_header("Content-Encoding", encoding)
        elif ranges:
            # Advertised only on identity responses.  A client that ranged a
            # gzipped representation would be quoting an ETag we never minted.
            self.send_header("Accept-Ranges", "bytes")
        _common_headers()
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, filename: str):
        """Serve one file out of the static directory (de-l23 for the digest).

        `resolve` decides which file a URL names and whether the URL earned a
        promise; it answers None for a name that is not on disk *and* for a
        hashed URL whose digest no longer matches, both of which are the same
        404 to a client. Documents are rewritten on the way out so their asset
        references carry digests — see `static_assets.rewrite`.
        """
        asset = self.assets.resolve(filename)
        if asset is None:
            self._send_json({"error": "Not found"}, 404)
            return
        content = asset.path.read_bytes()
        content_type = self._CONTENT_TYPES.get(asset.path.suffix, "application/octet-stream")
        if content_type == "text/html; charset=utf-8":
            content = self.assets.rewrite(content)
        policy = CACHE_HASHED_ASSET if asset.content_addressed else CACHE_DOCUMENT
        self._respond(content, content_type, policy, ranges=True)

    def _serve_static_with_data(self, filename: str, data_fn):
        """Serve a static HTML file with /*INIT_DATA*/ replaced by JSON."""
        import json as _json
        filepath = self.static_dir / filename
        if not filepath.resolve().is_relative_to(self.static_dir.resolve()):
            self._send_json({"error": "Not found"}, 404)
            return
        if not filepath.is_file():
            self._send_json({"error": "Not found"}, 404)
            return
        html = filepath.read_text(encoding="utf-8")
        html = html.replace("/*INIT_DATA*/", _json.dumps(data_fn()))
        body = self.assets.rewrite(html.encode("utf-8"))
        self._respond(body, "text/html; charset=utf-8", CACHE_DOCUMENT)

    def _search_help_init_data(self):
        """The search registry `query_help` answers with, read as the page is served."""
        return load_keywords()

    def _api_sets(self):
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
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        sets = self.generator.list_sets()
        self._send_json([{"code": code, "name": name} for code, name in sets])

    def _api_sets_index(self):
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

        conn = self._get_conn()
        try:
            rows = set_index.set_index(conn)
        finally:
            conn.close()
        self._send_json(rows)

    def _api_cached_sets(self):
        """Return all sets whose card list has been fully cached."""
        conn = self._get_conn()
        cursor = conn.execute(
            "SELECT set_code, set_name FROM sets WHERE cards_fetched_at IS NOT NULL ORDER BY set_name"
        )
        result = [{"code": row["set_code"], "name": row["set_name"]} for row in cursor]
        conn.close()
        self._send_json(result)

    def _api_search_suggest(self, params: dict):
        """Return autocomplete suggestions for a search keyword's value.

        Restricted to the user's actual collection corpus — suggestions only
        include values present on printings the user owns. Free-text keys
        (oracle, flavor) aren't supported because suggesting substrings
        from those isn't useful.
        """
        key = params.get("key", [""])[0].lower().strip()
        prefix = params.get("prefix", [""])[0].strip()
        limit = 12

        conn = self._get_conn()
        suggestions: list = []

        if key == "added":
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
        self._send_json(suggestions[:limit])

    def _api_products(self, set_code: str):
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        if not set_code:
            self._send_json({"error": "Missing 'set' parameter"}, 400)
            return
        products = self.generator.list_products(set_code)
        self._send_json(products)

    def _api_sheets(self, set_code: str, product: str, sheet: str | None = None,
                    cards: bool = True):
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        if not set_code or not product:
            self._send_json({"error": "Missing 'set' or 'product' parameter"}, 400)
            return
        conn = self._get_conn()
        try:
            result = booster_sheets(self.generator, conn, set_code, product,
                                    sheet=sheet, cards=cards)
        except UnknownSheet as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()

        self._send_json(result)

    def _api_generate(self, data: dict):
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        set_code = data.get("set_code", "")
        product = data.get("product", "")
        if not set_code or not product:
            self._send_json({"error": "Missing set_code or product"}, 400)
            return
        seed = data.get("seed")
        if seed is not None:
            seed = int(seed)
        conn = self._get_conn()
        result = booster_pack(self.generator, conn, set_code, product, seed=seed)
        conn.close()

        self._send_json(result)

    def _api_collection(self, params: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_list(self._get_conn, params))

    def _api_card(self, printing_id: str):
        """Return full card data for a single printing by printing_id."""
        conn = self._get_conn()
        result = card_detail(conn, printing_id)
        conn.close()
        if result is None:
            self._send_json({"error": "Card not found"}, 404)
            return
        self._send_json(result)

    def _api_card_by_set_cn(self, params):
        """Return full card data for a printing looked up by set_code + collector_number."""
        set_code = params.get("set", [""])[0].lower()
        cn = params.get("cn", [""])[0]
        if not set_code or not cn:
            self._send_json({"error": "Missing set or cn parameter"}, 400)
            return

        from mtg_collector.db.models import PrintingRepository

        conn = self._get_conn()
        printing = PrintingRepository(conn).get_by_set_cn(set_code, cn)
        result = None if printing is None else card_detail(conn, printing.printing_id)
        conn.close()
        if result is None:
            self._send_json({"error": "Card not found"}, 404)
            return
        self._send_json(result)

    def _api_card_page(self, params):
        """The card page's read, for the card a link names: ``set`` and ``cn`` for one
        printing of it, or ``name``. ``printing_id`` is the named printing's, else null."""
        from mtg_collector.db.card_page import card_page, oracle_id_of_name
        from mtg_collector.db.models import PrintingRepository

        set_code = params.get("set", [""])[0].lower()
        cn = params.get("cn", [""])[0]
        name = params.get("name", [""])[0]
        if not name and not (set_code and cn):
            self._send_json({"error": "Missing set and cn, or name"}, 400)
            return
        conn = self._get_conn()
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
            self._send_json({"error": "Card not found"}, 404)
            return
        card = card_detail(conn, printing_id or page["printings"][0]["printing_id"])
        conn.close()
        self._send_json({"card": card, "printing_id": printing_id, **page})

    def _api_prices_status(self):
        conn = self._get_conn()
        log = conn.execute(
            "SELECT fetched_at FROM price_fetch_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
        count = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        conn.close()
        if log and count > 0:
            self._send_json({"available": True, "last_modified": log["fetched_at"]})
        else:
            self._send_json({"available": False, "last_modified": None})

    def _api_collection_growth(self, params: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_growth(self._get_conn, params))

    def _api_price_history(self, set_code: str, collector_number: str):
        """Return full price time series for a card."""
        conn = self._get_conn()
        history = price_history(conn, set_code, collector_number)
        conn.close()
        self._send_json(history)

    def _api_get_settings(self):
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        conn.close()
        self._send_json({row["key"]: row["value"] for row in rows})

    def _api_put_settings(self):
        from mtg_collector.db.schema import init_db
        data = self._read_json_body()
        if data is None:
            return
        conn = self._get_conn()
        try:
            init_db(conn)
            for key, value in data.items():
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (str(key), str(value)),
                )
            conn.commit()
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        finally:
            conn.close()
        self._send_json({row["key"]: row["value"] for row in rows})

    # ── Ingest2 API endpoints (DB-backed) ──

    def _api_ingest2_counts(self):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_counts(self._get_conn))

    def _api_ingest2_recent(self, params):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_recent(self._get_conn, self.tenant_id, params))

    def _api_ingest2_usage_stats(self, params):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_usage_stats(self._get_conn))

    def _api_ingest2_pending_disambiguation(self):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_pending_disambiguation(self._get_conn))

    def _api_ingest2_images(self, params):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_images(self._get_conn, params))

    def _api_ingest2_image_detail(self, image_id):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_image_detail(self._get_conn, image_id))

    def _api_ingest2_upload(self):
        from mtg_collector.routes import ingest as route

        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._send_result(route.ingest2_upload(
            self._get_conn, self.db_path, self.tenant_id,
            self.headers.get("Content-Type", ""), body))

    def _api_ingest2_set_params(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_set_params(self._get_conn, data))

    def _api_ingest2_process_sse(self, image_id):
        from mtg_collector.routes import ingest as route

        def open_stream():
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            def write(payload):
                try:
                    self.wfile.write(payload)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            return write

        refusal = route.ingest2_process(self._get_conn, self.tenant_id, image_id, open_stream)
        if refusal is not None:
            self._send_result(refusal)

    def _api_ingest2_next_card(self, image_id):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_next_card(self._get_conn, image_id))

    def _api_ingest2_confirm(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_confirm(self._get_conn, data))

    def _api_ingest2_add_card(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_add_card(self._get_conn, data))

    def _api_ingest2_remove_card(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_remove_card(self._get_conn, data))

    def _api_ingest2_skip(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_skip(self._get_conn, data))

    def _api_ingest2_correct(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_correct(self._get_conn, data))

    def _api_ingest2_search_card(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_search_card(self._get_conn, data))

    def _api_ingest2_update_cards(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_update_cards(self._get_conn, data))

    def _api_ingest2_reset(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_reset(self._get_conn, self.db_path, self.tenant_id, data))

    def _api_ingest2_refinish(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_refinish(self._get_conn, data))

    def _api_ingest2_batch_ingest(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_batch_ingest(self._get_conn, data))

    def _api_ingest2_delete(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest2_delete(self._get_conn, self.tenant_id, data))

    def _api_serve_image(self, kind, name):
        from mtg_collector.routes import ingest as route

        result = route.image_link(self._get_conn, self.tenant_id, kind, name)
        if not isinstance(result, str):
            self._send_result(result)
            return
        self.send_response(302)
        self.send_header("Location", result)
        self.send_header("Cache-Control", CACHE_IMAGE_REDIRECT)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ── Order API endpoints ──

    def _api_orders_list(self, params: dict):
        """List orders with card counts: all, or those the query's filters keep."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        repo = OrderRepository(conn)
        numbers = [n for v in params.get("order_numbers", []) for n in v.split(",") if n]
        try:
            orders = repo.list_all(
                source=params.get("source", [None])[0],
                order_numbers=numbers or None,
                pending=params.get("pending", [""])[0].lower() in ("1", "true"),
                since=params.get("since", [None])[0])
        except ValueError:
            self._send_json({"error": "since must be an ISO date, YYYY-MM-DD"}, 400)
            return
        finally:
            conn.close()
        self._send_json(orders)

    def _api_order_cards(self, order_id: int):
        """Get cards in an order."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        repo = OrderRepository(conn)
        cards = with_rules(conn, repo.get_order_cards(order_id))
        conn.close()
        self._send_json(cards)

    def _api_order_get(self, order_id: int):
        """Get a single order by ID."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        repo = OrderRepository(conn)
        order = repo.get(order_id)
        conn.close()
        if order is None:
            self._send_json({"error": "Not found"}, 404)
            return
        from dataclasses import asdict
        self._send_json(asdict(order))

    def _api_order_update(self, order_id: int, data: dict):
        """Update order metadata (partial update)."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        try:
            init_db(conn)
            try:
                updated = OrderRepository(conn).update_fields(order_id, data)
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
                return
            if not updated:
                self._send_json({"error": "Not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_collection_update(self, entry_id: int, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_update(self._get_conn, entry_id, data))

    def _api_order_delete(self, order_id: int):
        """Delete an order under the rule the /mcp `delete_order` tool follows."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        try:
            init_db(conn)
            try:
                deleted = OrderRepository(conn).delete(order_id)
            except ValueError as e:
                self._send_json({"error": str(e)}, 409)
                return
            if not deleted:
                self._send_json({"error": "order not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"deleted": order_id})

    def _api_order_add_card(self, order_id: int):
        """Add a new card to an existing order."""
        from mtg_collector.db.models import OrderRepository, PrintingRepository
        from mtg_collector.db.schema import init_db
        data = self._read_json_body()
        if data is None:
            return
        printing_id = data.get("printing_id")
        if not printing_id:
            self._send_json({"error": "printing_id is required"}, 400)
            return
        conn = self._get_conn()
        try:
            init_db(conn)
            try:
                finish = data.get("finish")
                if finish is None:
                    # Non-foil unless the printing comes only otherwise; an unknown
                    # printing is add_card's to refuse.
                    printing = PrintingRepository(conn).get(printing_id)
                    finishes = printing.finishes if printing else []
                    finish = finishes[0] if finishes and "nonfoil" not in finishes else "nonfoil"
                new_id = OrderRepository(conn).add_card(
                    order_id, printing_id, finish,
                    data.get("condition", "Near Mint"), data.get("purchase_price"))
            except LookupError as e:
                self._send_json({"error": str(e)}, 404)
                return
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"id": new_id})

    def _api_order_parse(self):
        """Parse order text into structured data."""
        data = self._read_json_body()
        if data is None:
            return
        self._send_json(ingest.parse_orders(data))

    def _api_order_resolve(self):
        """Resolve parsed orders against local card database."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(
            ingest.resolve_order_data, data.get("orders", []), data.get("corrections", []))

    def _api_order_commit(self):
        """Commit resolved orders to the database."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.commit_order_data, data)

    def _api_order_create(self):
        """Record an order typed by hand on the Orders page."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.create_hand_order, data)

    def _ingest_step(self, step, *args, answer=lambda result: result):
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest_step(self._get_conn, step, *args, answer=answer))

    def _api_collection_history(self, collection_id: int):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_history(self._get_conn, collection_id))


    def _api_collection_receive(self, collection_id: int):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_receive(self._get_conn, collection_id))

    def _api_order_receive(self, order_id: int):
        """Mark ordered cards in an order as owned. Accepts optional card_ids in JSON body."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        data = self._read_json_body()  # None when no body — backward-compatible
        card_ids = data.get("card_ids") if data else None
        conn = self._get_conn()
        try:
            init_db(conn)
            repo = OrderRepository(conn)
            count = repo.receive_order(order_id, card_ids=card_ids)
            conn.commit()
        finally:
            conn.close()
        self._send_json({"received": count})

    # ── Corner Ingest API endpoints ──

    def _api_corners_detect(self):
        from mtg_collector.routes import ingest as route

        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._send_result(route.corners_detect(
            self._get_conn, self.tenant_id, self.headers.get("Content-Type", ""), body))

    def _api_corners_commit(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.corners_commit(self._get_conn, self.tenant_id, data))

    # ── Batch API endpoints ──

    def _api_batches_list(self, params=None):
        from mtg_collector.routes import batches as route

        self._send_result(route.batches_list(self._get_conn, params))

    def _api_batch_cards(self, batch_id: int):
        from mtg_collector.routes import batches as route

        self._send_result(route.batch_cards(self._get_conn, self.tenant_id, batch_id))

    def _api_batch_delete(self, batch_id: int):
        from mtg_collector.routes import batches as route

        self._send_result(route.batch_delete(self._get_conn, batch_id))

    def _api_batch_assign_deck(self, batch_id: int, data: dict):
        from mtg_collector.routes import batches as route

        self._send_result(route.batch_assign_deck(self._get_conn, batch_id, data))

    def _api_batch_update(self, batch_id: int, data: dict):
        from mtg_collector.routes import batches as route

        self._send_result(route.batch_update(self._get_conn, batch_id, data))

    # ── Manual ID Ingest API endpoints ──

    def _api_ingest_ids_resolve(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest_ids_resolve(self._get_conn, data))

    def _api_ingest_ids_commit(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.ingest_ids_commit(self._get_conn, data))

    # ── CSV Import API endpoints ──

    def _api_import_parse(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.import_parse(data))

    def _api_import_resolve(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.import_resolve(self._get_conn, data))

    def _api_import_commit(self):
        data = self._read_json_body()
        if data is None:
            return
        from mtg_collector.routes import ingest as route

        self._send_result(route.import_commit(self._get_conn, data))

    def _api_set_value_data(self, data):
        sets = data.get("sets", [])
        if not sets:
            self._send_json({"error": "Missing 'sets'"}, 400)
            return
        conn = self._get_conn()
        result = set_value_cards(
            conn, sets, data.get("source", "tcgplayer"), data.get("price_type", "normal"))
        conn.close()
        self._send_json(result)

    def _read_json_body(self):
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            return None
        body = self.rfile.read(content_length)
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON"}, 400)
            return None

    # ===== Deck API handlers =====

    def _api_decks_list(self, params: dict | None = None):
        from mtg_collector.routes import decks as route

        self._send_result(route.decks_list(self._get_conn, params))

    def _cubes_route(self, method: str, path: str, params: dict | None = None):
        from mtg_collector.routes import cubes as route

        result = route.cubes(self._get_conn, method, path, params or {}, self._read_json_body)
        if result is not None:
            self._send_result(result)

    def _deck_groups_route(self, method: str, path: str, params: dict):
        from mtg_collector.routes import decks as route

        result = route.deck_groups(self._get_conn, method, path, params or {}, self._read_json_body)
        if result is not None:
            self._send_result(result)

    def _api_deck_by_origin(self, params: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_by_origin(self._get_conn, params))

    # ---------- Precon / Jumpstart import picker ----------

    def _precon_kind_predicate(self, kind: str, col: str = "type") -> tuple:
        from mtg_collector.routes import precons as route

        return route.precon_kind_predicate(kind, col)

    def _api_precons_sets(self, params: dict):
        from mtg_collector.routes import precons as route

        self._send_result(route.precons_sets(self._get_conn, params))

    def _api_precons_decks(self, params: dict):
        from mtg_collector.routes import precons as route

        self._send_result(route.precons_decks(self._get_conn, params))

    def _api_precons_import(self, data: dict):
        from mtg_collector.routes import precons as route

        self._send_result(route.precons_import(self._get_conn, data))

    def _api_deck_get(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_get(self._get_conn, deck_id))

    def _api_deck_create(self, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_create(self._get_conn, data))

    def _api_deck_update(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_update(self._get_conn, deck_id, data))

    def _api_deck_delete(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_delete(self._get_conn, deck_id))

    @staticmethod
    def _finish_deck_cards(cards: list) -> list:
        """Normalise the rows both deck endpoints send.

        Prices and ck_url arrive on the row from the query's enrichment joins
        (mtg_collector/db/enrich.py).  They used to be two follow-up passes in
        _api_deck_cards, whose `IN (...)` clauses were sized by the deck; that
        shape is gone from /api/collection and from here for the same reason,
        and the ck_url the joins resolve is the one the collection list and the
        card detail page show for the same double-faced card.  As on
        /api/collection, the payload carries prices as strings.
        """
        for card in cards:
            card["layout"] = card.get("layout") or "normal"
            card["tcg_price"] = None if card["tcg_price"] is None else str(card["tcg_price"])
            card["ck_price"] = None if card["ck_price"] is None else str(card["ck_price"])
        return cards

    def _api_deck_cards(self, deck_id: int, params: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_cards(self._get_conn, deck_id, params))

    def _api_deck_add_cards(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_add_cards(self._get_conn, deck_id, data))

    def _api_deck_add_card_by_name(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_add_card_by_name(self._get_conn, deck_id, data))

    def _api_deck_remove_cards(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_remove_cards(self._get_conn, deck_id, data))

    def _api_deck_adjust_quantity(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_adjust_quantity(self._get_conn, deck_id, data))

    def _api_deck_move_cards(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_move_cards(self._get_conn, deck_id, data))

    def _api_deck_swap_copy(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_swap_copy(self._get_conn, deck_id, data))

    def _api_deck_move_line(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_move_line(self._get_conn, deck_id, data))

    def _api_deck_expected_get(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_expected_get(self._get_conn, deck_id))

    def _api_deck_expected_set(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_expected_set(self._get_conn, deck_id, data))

    def _api_deck_expected_add(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_expected_add(self._get_conn, deck_id, data))

    def _api_deck_expected_remove(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_expected_remove(self._get_conn, deck_id, data))

    def _api_printings_by_oracle(self, oracle_id: str):
        """Return all printings for an oracle_id with set name and owned count."""
        conn = self._get_conn()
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
        self._send_json([dict(r) for r in rows])

    def _api_deck_expected_swap(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_expected_swap(self._get_conn, deck_id, data))

    def _api_deck_completeness(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_completeness(self._get_conn, deck_id))

    def _api_deck_acquire_preview(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_acquire_preview(self._get_conn, deck_id))

    def _api_deck_acquire(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_acquire(self._get_conn, deck_id))

    def _api_deck_release(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_release(self._get_conn, deck_id))

    def _api_deck_validate(self, deck_id: int):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_validate(self._get_conn, deck_id))

    def _api_deck_materialize(self, deck_id: int, leave: tuple | list = ()):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_materialize(self._get_conn, deck_id, leave))

    def _api_deck_reassemble(self, deck_id: int, data: dict):
        from mtg_collector.routes import decks as route

        self._send_result(route.deck_reassemble(self._get_conn, deck_id, data))

    # ===== Deck Builder API handlers =====

    def _api_builder_commanders(self, params: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_commanders(self._get_conn, params))

    def _api_builder_create(self, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_create(self._get_conn, data))

    def _api_builder_get(self, deck_id: int):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_get(self._get_conn, deck_id))

    def _api_builder_search(self, deck_id: int, params: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_search(self._get_conn, deck_id, params))

    def _api_builder_add_card(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_add_card(self._get_conn, deck_id, data))

    def _api_builder_set_category(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_set_category(self._get_conn, deck_id, data))

    def _api_builder_page_read(self, deck_id: int, what: str, params: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_page_read(self._get_conn, deck_id, what, params))

    def _api_builder_set_basics(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_set_basics(self._get_conn, deck_id, data))

    def _api_builder_remove_card(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_remove_card(self._get_conn, deck_id, data))

    def _api_builder_browse_commanders(self, params: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_browse_commanders(self._get_conn, params))

    def _api_builder_save_plan(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_save_plan(self._get_conn, deck_id, data))

    def _api_builder_sql_search(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_sql_search(self._get_conn, deck_id, data))

    def _api_builder_add_basics(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_add_basics(self._get_conn, deck_id, data))

    def _api_builder_bling(self, deck_id: int, data: dict):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_bling(self._get_conn, deck_id, data))

    def _api_builder_mana_analysis(self, deck_id: int):
        from mtg_collector.routes import deck_builder as route

        self._send_result(route.builder_mana_analysis(self._get_conn, deck_id))

    # ===== Card lookup API handlers =====

    def _api_cards_search(self, params: dict):
        """Catalogue cards whose name contains every word of q, owned or not."""
        words = params.get("q", [""])[0].split()
        if not words:
            self._send_json({"error": "q parameter is required"}, 400)
            return
        conn = self._get_conn()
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
        self._send_json(found)

    def _api_card_by_name(self, params: dict):
        """Look up card(s) by name. Searches both oracle and printing names."""
        from mtg_collector.services.card_lookup import cards_by_name

        name = params.get("name", [""])[0].strip()
        if not name:
            self._send_json({"error": "name parameter is required"}, 400)
            return
        conn = self._get_conn()
        try:
            results = cards_by_name(conn, name)
        finally:
            conn.close()
        self._send_json(results)

    # ===== Jumpstart API handlers =====

    def _api_jumpstart_find_card(self, data: dict):
        from mtg_collector.routes import jumpstart as route

        self._send_result(route.jumpstart_find_card(self._get_conn, data))

    def _api_jumpstart_printings_by_name(self, data: dict):
        from mtg_collector.routes import jumpstart as route

        self._send_result(route.jumpstart_printings_by_name(self._get_conn, data))

    def _api_jumpstart_sql_search(self, data: dict):
        from mtg_collector.routes import jumpstart as route

        self._send_result(route.jumpstart_sql_search(self._get_conn, data))

    def _api_jumpstart_insert_deck(self, data: dict):
        from mtg_collector.routes import jumpstart as route

        self._send_result(route.jumpstart_insert_deck(self._get_conn, data))

    # ===== Binder API handlers =====

    def _api_binders_list(self, params: dict | None = None):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        self._send_json(repo.list_all((params or {}).get("q", [None])[0]))
        conn.close()

    def _api_binder_get(self, binder_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        binder = repo.get(binder_id)
        conn.close()
        if binder is None:
            self._send_json({"error": "Binder not found"}, 404)
            return
        self._send_json(binder)

    def _api_binder_create(self, data: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import Binder, BinderRepository
        repo = BinderRepository(conn)
        binder = Binder(
            id=None, name=data.get("name"), description=data.get("description"),
            color=data.get("color"), binder_type=data.get("binder_type"),
            storage_location=data.get("storage_location"),
            slots_per_page=data.get("slots_per_page"),
        )
        try:
            binder_id = repo.add(binder)
            conn.commit()
            result = repo.get(binder_id)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json(result, 201)

    def _api_binder_update(self, binder_id: int, data: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        try:
            if not repo.get(binder_id):
                self._send_json({"error": "Binder not found"}, 404)
                return
            repo.update(binder_id, data)
            conn.commit()
            result = repo.get(binder_id)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json(result)

    def _api_binder_delete(self, binder_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        try:
            if not repo.delete(binder_id):
                self._send_json({"error": "Binder not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_binder_cards(self, binder_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        cards = self._finish_deck_cards(with_rules(conn, repo.get_cards(binder_id)))
        conn.close()
        self._send_json(cards)

    def _api_binder_set_position(self, binder_id: int, collection_id: int, data: dict):
        if "page" not in data or "slot" not in data:
            self._send_json({"error": "page and slot are required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import BinderNotFound, BinderRepository
        try:
            BinderRepository(conn).set_position(binder_id, collection_id,
                                                data["page"], data["slot"])
            conn.commit()
        except BinderNotFound as e:
            self._send_json({"error": str(e)}, 404)
            return
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _binder_copy_call(self, data: dict, act):
        """Run ``act(repo, collection_ids)`` and answer with the number it changed."""
        collection_ids = data.get("collection_ids", [])
        if not collection_ids:
            self._send_json({"error": "collection_ids is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import BinderNotFound, BinderRepository
        try:
            count = act(BinderRepository(conn), collection_ids)
            conn.commit()
        except BinderNotFound as e:
            self._send_json({"error": str(e)}, 404)
            return
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "count": count})

    def _api_binder_add_cards(self, binder_id: int, data: dict):
        self._binder_copy_call(data, lambda repo, ids: repo.add_cards(binder_id, ids))

    def _api_binder_remove_cards(self, binder_id: int, data: dict):
        self._binder_copy_call(data, lambda repo, ids: repo.remove_cards(binder_id, ids))

    def _api_binder_move_cards(self, binder_id: int, data: dict):
        self._binder_copy_call(data, lambda repo, ids: repo.move_cards(ids, binder_id))

    # ===== Box API handlers =====

    def _boxes_route(self, method: str, path: str, params: dict | None = None):
        """/api/boxes[/:id[/cards[/move]]] -- CRUDL plus the copies in a box.  A move
        targets the box named; POST /api/binders/:id/cards/move targets a binder."""
        parts = path[len("/api/boxes"):].strip("/").split("/")
        bid, rest = parts[0], tuple(parts[1:])
        if bid and not bid.isdigit() or rest not in ((), ("cards",), ("cards", "move")):
            self._send_json({"error": "Not found"}, 404)
            return
        body = None
        if method in ("POST", "PUT") or (method == "DELETE" and rest):
            body = self._read_json_body()
            if body is None:
                return
        from mtg_collector.db.models import BoxNotFound, BoxRepository
        conn = self._get_conn()
        try:
            try:
                status, out = self._boxes_dispatch(
                    BoxRepository(conn), method, int(bid) if bid else None, rest, body,
                    (params or {}).get("q", [None])[0])
            except BoxNotFound:
                status, out = 404, {"error": "Box not found"}
            except ValueError as e:
                # A refused placement is a conflict; a refused field is a bad request.
                status, out = (409 if rest else 400), {"error": str(e)}
            if status < 300:
                conn.commit()
            else:
                conn.rollback()
        finally:
            conn.close()
        self._send_json(out, status)

    @staticmethod
    def _boxes_dispatch(repo, method, bid, rest, body, q=None):
        from mtg_collector.db.models import Box, BoxNotFound

        not_allowed = (405, {"error": "Method not allowed"})
        if body is not None and not isinstance(body, dict):
            return 400, {"error": "the body must be a JSON object"}
        if bid is None:
            if method == "GET":
                return 200, repo.list_all(q)
            if method == "POST":
                new_id = repo.add(Box(id=None, name=body.get("name"),
                                      description=body.get("description")))
                return 201, repo.get(new_id)
            return not_allowed
        box = repo.get(bid)
        if box is None:
            raise BoxNotFound(bid)
        if not rest:
            if method == "GET":
                return 200, box
            if method == "PUT":
                repo.update(bid, body)
                return 200, repo.get(bid)
            if method == "DELETE":
                repo.delete(bid)
                return 200, {"ok": True}
            return not_allowed
        if method == "GET" and rest == ("cards",):
            return 200, CrackPackHandler._finish_deck_cards(with_rules(repo.conn, repo.get_cards(bid)))
        if method not in ("POST", "DELETE") or (method == "DELETE" and rest != ("cards",)):
            return not_allowed
        ids = body.get("collection_ids")
        if not isinstance(ids, list) or not ids or not all(
                isinstance(i, int) and not isinstance(i, bool) for i in ids):
            return 400, {"error": "collection_ids must be a list of copy ids"}
        if method == "DELETE":
            count = repo.remove_cards(bid, ids)
        elif rest == ("cards",):
            count = repo.add_cards(bid, ids)
        else:
            count = repo.move_cards(ids, bid)
        return 200, {"ok": True, "count": count}

    # ===== Collection View API handlers =====

    def _api_views_list(self):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        self._send_json(repo.list_all())
        conn.close()

    def _api_view_get(self, view_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        view = repo.get(view_id)
        conn.close()
        if view is None:
            self._send_json({"error": "View not found"}, 404)
            return
        self._send_json(view)

    def _api_view_create(self, data: dict):
        name = data.get("name")
        filters_json = data.get("filters_json")
        if not name:
            self._send_json({"error": "name is required"}, 400)
            return
        if filters_json is None:
            self._send_json({"error": "filters_json is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionView, CollectionViewRepository
        repo = CollectionViewRepository(conn)
        if isinstance(filters_json, dict):
            filters_json = json.dumps(filters_json)
        view = CollectionView(
            id=None, name=name, description=data.get("description"),
            filters_json=filters_json,
        )
        try:
            view_id = repo.add(view)
            conn.commit()
            result = repo.get(view_id)
        finally:
            conn.close()
        self._send_json(result, 201)

    def _api_view_update(self, view_id: int, data: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        try:
            if not repo.get(view_id):
                self._send_json({"error": "View not found"}, 404)
                return
            if "filters_json" in data and isinstance(data["filters_json"], dict):
                data["filters_json"] = json.dumps(data["filters_json"])
            repo.update(view_id, data)
            conn.commit()
            result = repo.get(view_id)
        finally:
            conn.close()
        self._send_json(result)

    def _api_view_delete(self, view_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        try:
            if not repo.delete(view_id):
                self._send_json({"error": "View not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_shorten(self, params):
        import requests

        url = params.get("url", [""])[0]
        shorteners = [
            ("https://da.gd/s", {"url": url}),
            ("https://is.gd/create.php", {"format": "simple", "url": url}),
        ]
        for base, qs in shorteners:
            try:
                resp = requests.get(base, params=qs, timeout=5)
                short = resp.text.strip()
                if resp.ok and short.startswith("http"):
                    self._send_json({"short_url": short})
                    return
            except Exception:
                continue
        self._send_json({"error": "Shortening failed"}, 502)

    def _api_wishlist_list(self, params: dict):
        """List wishlist entries."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)

        repo = WishlistRepository(conn)
        fulfilled_param = params.get("fulfilled", [""])[0]
        fulfilled = None
        if fulfilled_param == "true":
            fulfilled = True
        elif fulfilled_param == "false":
            fulfilled = False

        name = params.get("name", [""])[0] or None
        limit_str = params.get("limit", [""])[0]
        limit = int(limit_str) if limit_str else None

        entries = repo.list_all(fulfilled=fulfilled, name=name, limit=limit)
        conn.close()
        self._send_json(entries)

    def _api_wishlist_get(self, wid: int):
        """One wishlist entry."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)
            entry = WishlistRepository(conn).view(wid)
        finally:
            conn.close()

        if entry is None:
            self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json(entry)

    def _api_wishlist_add(self, data: dict):
        """Add a wishlist entry."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.db.wishlist_writes import WishlistRefused, add_entry

        conn = self._get_conn()
        try:
            init_db(conn)
            entry = add_entry(conn, data, "server")
            conn.commit()
        except WishlistRefused as e:
            self._send_json({"error": str(e)}, e.status)
            return
        finally:
            conn.close()

        self._send_json(entry)

    def _api_wishlist_bulk_add(self, data: dict):
        """Bulk-add cards to the wishlist."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.db.wishlist_writes import add_entry

        cards = data.get("cards", [])
        if not cards:
            self._send_json({"added": [], "errors": []})
            return

        conn = self._get_conn()
        try:
            init_db(conn)

            added = []
            errors = []

            for item in cards:
                name = (item.get("name") or "").strip()
                try:
                    added.append(add_entry(conn, item, "server"))
                except Exception as exc:
                    errors.append({"name": name, "error": str(exc)})

            conn.commit()
        finally:
            conn.close()
        self._send_json({"added": added, "errors": errors})

    def _api_wishlist_update(self, wid: int, data: dict):
        """Change a wishlist entry (partial update)."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.db.wishlist_writes import WishlistRefused, update_entry

        conn = self._get_conn()
        try:
            init_db(conn)
            entry = update_entry(conn, wid, data)
            conn.commit()
        except WishlistRefused as e:
            self._send_json({"error": str(e)}, e.status)
            return
        finally:
            conn.close()

        if entry is None:
            self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json(entry)

    def _api_wishlist_delete(self, wid: int):
        """Delete a wishlist entry."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = WishlistRepository(conn)
            deleted = repo.delete(wid)
            conn.commit()
        finally:
            conn.close()

        if deleted:
            self._send_json({"ok": True})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _api_wishlist_fulfill(self, wid: int):
        """Mark a wishlist entry as fulfilled."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)

            repo = WishlistRepository(conn)
            fulfilled = repo.fulfill(wid)
            conn.commit()
        finally:
            conn.close()

        if fulfilled:
            self._send_json({"ok": True})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _api_set_browse(self, set_code: str, params: dict):
        """One set as a binder page: every printing, owned counts, prices."""
        from mtg_collector.db.schema import init_db

        try:
            request = parse_set_browse_request(set_code, params)
        except PageParamError as e:
            self._send_json({"error": str(e)}, 400)
            return

        conn = self._get_conn()
        try:
            init_db(conn)
            payload = set_browse_page(conn, *request)
        except SetNotCached as e:
            self._send_json({"error": str(e)}, 404)
            return
        finally:
            conn.close()

        self._send_json(payload)

    def _api_collection_add(self, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_add(self._get_conn, data))

    def _api_collection_copies(self, params: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_copies(self._get_conn, params))

    def _api_collection_dispose(self, entry_id: int, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_dispose(self._get_conn, entry_id, data))

    def _api_collection_delete(self, entry_id: int):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_delete(self._get_conn, entry_id))

    def _api_collection_bulk_delete(self, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_bulk_delete(self._get_conn, data))

    # ── Sealed product API handlers ─────────────────────────────────

    def _api_sealed_products(self, params: dict):
        """Search/list sealed products (reference data)."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.services import sealed

        limit = int(params.get("limit", ["50"])[0])
        conn = self._get_conn()
        init_db(conn)
        result = sealed.search_products(
            conn,
            q=params.get("q", [""])[0],
            set_code=params.get("set_code", [""])[0],
            category=params.get("category", [""])[0],
            limit=limit,
        )
        conn.close()
        self._send_json(result)

    def _api_sealed_products_sets(self):
        """List sets that have sealed products."""
        from mtg_collector.db.models import SealedProductRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)
        repo = SealedProductRepository(conn)
        sets = repo.list_sets_with_products()
        conn.close()
        self._send_json(sets)

    def _api_sealed_product_detail(self, uuid: str):
        """Get a single sealed product by UUID."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.product_detail(conn, uuid))

    def _api_sealed_product_contents(self, uuid: str):
        """Preview the card contents of a sealed product."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.product_contents(conn, uuid))

    def _api_sealed_open(self, data: dict):
        """Open a sealed product: add its cards to the collection."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.open_product(conn, data))

    def _send_sealed(self, action):
        """Answer with ``action(conn)``, committed, or with its refusal."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.services.sealed import SealedRefused

        conn = self._get_conn()
        try:
            init_db(conn)
            result = action(conn)
            conn.commit()
        except SealedRefused as e:
            self._send_json({"error": str(e), **e.extra}, e.status)
            return
        finally:
            conn.close()
        self._send_json(result)

    def _api_sealed_jumpstart_crack(self, data: dict):
        """Crack a Jumpstart booster: name the theme, add its cards, mark the entry opened.

        Body: {sealed_collection_id, deck_name, set_code, condition?}
        """
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.crack_jumpstart(conn, data))

    def _api_sealed_price_history(self, tcgplayer_product_id: str):
        """Return price time series for a sealed product."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT low_price, mid_price, high_price, market_price, direct_low_price, observed_at "
            "FROM sealed_prices WHERE tcgplayer_product_id = ? ORDER BY observed_at",
            (tcgplayer_product_id,),
        ).fetchall()
        conn.close()
        self._send_json([dict(r) for r in rows])

    def _api_sealed_prices_status(self):
        """Return info about cached sealed prices."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT MAX(observed_at) as last_date, COUNT(DISTINCT tcgplayer_product_id) as product_count "
            "FROM sealed_prices"
        ).fetchone()
        conn.close()
        self._send_json({
            "available": row["last_date"] is not None,
            "last_date": row["last_date"],
            "product_count": row["product_count"],
        })

    def _api_sealed_collection_list(self, params: dict):
        """List user's sealed collection with filters."""
        from mtg_collector.services import sealed

        filters = {
            name: params.get(name, [""])[0] or None
            for name in ("set_code", "category", "subtype", "status")
        }
        self._send_sealed(lambda conn: sealed.list_entries(conn, **filters))

    def _api_sealed_collection_stats(self):
        """Get sealed collection statistics."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)
        repo = SealedCollectionRepository(conn)
        stats = repo.stats()
        conn.close()
        self._send_json(stats)

    def _api_sealed_collection_add(self, data: dict):
        """Add a sealed product to the collection."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.add_entry(conn, data))

    def _api_sealed_collection_update(self, entry_id: int, data: dict):
        """Update a sealed collection entry."""
        from mtg_collector.services import sealed

        def update(conn):
            sealed.update_entry(conn, entry_id, data)
            return {"ok": True}

        self._send_sealed(update)

    def _api_sealed_collection_dispose(self, entry_id: int, data: dict):
        """Transition a sealed collection entry's status."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        new_status = data.get("new_status")
        if not new_status:
            self._send_json({"error": "new_status required"}, 400)
            return

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = SealedCollectionRepository(conn)

            qty = data.get("quantity")
            if qty is not None:
                qty = int(qty)
            repo.dispose(
                entry_id, new_status,
                sale_price=data.get("sale_price"),
                quantity=qty,
            )
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_sealed_collection_bulk_dispose(self, data: dict):
        """Bulk-transition sealed collection entries' status."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        ids = data.get("ids", [])
        if not ids:
            self._send_json({"error": "ids array required"}, 400)
            return
        new_status = data.get("new_status")
        if not new_status:
            self._send_json({"error": "new_status required"}, 400)
            return

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = SealedCollectionRepository(conn)
            result = repo.bulk_dispose(ids, new_status, sale_price=data.get("sale_price"))
            conn.commit()
        finally:
            conn.close()
        self._send_json({
            "disposed": len(result["disposed"]),
            "skipped": len(result["skipped"]),
            "disposed_ids": result["disposed"],
            "skipped_ids": result["skipped"],
        })

    def _api_sealed_collection_delete(self, entry_id: int):
        """Delete a sealed collection entry."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = SealedCollectionRepository(conn)
            deleted = repo.delete(entry_id)
            conn.commit()
        finally:
            conn.close()
        if deleted:
            self._send_json({"ok": True})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _api_sealed_from_tcgplayer(self, data: dict):
        """Look up a sealed product by TCGPlayer product ID or URL."""
        from mtg_collector.db.models import SealedProductRepository
        from mtg_collector.db.schema import init_db
        from mtg_collector.services.sealed import image_url

        raw = data.get("product_id") or data.get("url") or ""
        # Extract numeric product ID from URL or raw input
        # URL format: https://www.tcgplayer.com/product/529964/...
        import re
        match = re.search(r"(?:product/)?(\d+)", str(raw))
        if not match:
            self._send_json({"error": "Could not extract product ID"}, 400)
            return

        tcg_id = match.group(1)

        conn = self._get_conn()
        init_db(conn)
        repo = SealedProductRepository(conn)
        product = repo.get_by_tcgplayer_id(tcg_id)

        if not product:
            conn.close()
            self._send_json({"error": f"No sealed product with TCGPlayer ID {tcg_id}"}, 404)
            return

        set_name = None
        row = conn.execute("SELECT set_name FROM sets WHERE set_code = ?", (product.set_code,)).fetchone()
        if row:
            set_name = row["set_name"]
        conn.close()

        self._send_json({
            "uuid": product.uuid,
            "name": product.name,
            "set_code": product.set_code,
            "set_name": set_name,
            "category": product.category,
            "subtype": product.subtype,
            "tcgplayer_product_id": product.tcgplayer_product_id,
            "card_count": product.card_count,
            "release_date": product.release_date,
            "image_url": image_url(product.tcgplayer_product_id),
            "purchase_url_tcgplayer": product.purchase_url_tcgplayer,
            "purchase_url_cardkingdom": product.purchase_url_cardkingdom,
        })

    def _send_result(self, result):
        self._send_json(result.obj, result.status)

    def _send_json(self, obj, status=200):
        self._respond(json.dumps(obj).encode(), "application/json", CACHE_API,
                      status=status)

    def log_message(self, format, *args):
        # Quieter logging — just method and path
        sys.stderr.write(f"{args[0]}\n")


def register(subparsers):
    """Register the crack-pack-server subcommand."""
    parser = subparsers.add_parser(
        "crack-pack-server",
        help="Start the crack-a-pack web UI",
        description="Start a local web server for the crack-a-pack visual UI.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to serve on (default: 8080)",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to collection SQLite database (default: ~/.mtgc/collection.sqlite)",
    )
    parser.add_argument(
        "--https",
        action="store_true",
        help="Serve over HTTPS with a self-signed certificate (enables camera on mobile)",
    )
    parser.set_defaults(func=run)


def _resolve_http_port():
    """Resolve the optional second, plain-HTTP listener's port from the environment.

    Presence of ``MTGC_HTTP_PORT`` is the switch for the listener, and a blank
    value is absence: ``MTGC_HTTP_PORT=`` means unset, the same rule
    ``MTGC_TLS_CERT`` / ``MTGC_TLS_KEY`` already read themselves by, and the same
    rule ``setup.sh``'s ``record`` writes by — it deletes a key rather than
    writing an empty one. Blanking a line is how operators disable a setting, so
    two switches introduced in the same epic must not disagree about what one
    means; here it used to raise out of ``int('')`` and crash-loop the instance.

    A non-empty value that is not an integer is still a hard failure. There is no
    fallback to one listener for a typo'd port.
    """
    raw = os.environ.get("MTGC_HTTP_PORT", "").strip()
    if not raw:
        return None
    return int(raw)


def _resolve_external_tls_paths():
    """Resolve an operator-supplied certificate pair from the environment.

    Returns ``(cert_path, key_path)`` when both ``MTGC_TLS_CERT`` and
    ``MTGC_TLS_KEY`` are set, or ``None`` when neither is (the zero-config
    self-signed default). Raises when exactly one is set, or when either points
    at something that is not a readable file — a deployer who believes they are
    serving a trusted certificate must never be silently downgraded to the
    self-signed one.
    """
    cert = os.environ.get("MTGC_TLS_CERT", "").strip()
    key = os.environ.get("MTGC_TLS_KEY", "").strip()

    if not cert and not key:
        return None

    if not cert or not key:
        set_var, unset_var = ("MTGC_TLS_KEY", "MTGC_TLS_CERT") if not cert else ("MTGC_TLS_CERT", "MTGC_TLS_KEY")
        raise ValueError(
            f"{set_var} is set but {unset_var} is not. "
            "Set both to serve an externally-provided certificate, or neither to auto-generate a self-signed one."
        )

    paths = {"MTGC_TLS_CERT": Path(cert), "MTGC_TLS_KEY": Path(key)}
    for var, path in paths.items():
        if not path.is_file():
            raise ValueError(f"{var}={path} is not a readable file.")
        with open(path, "rb"):
            pass

    return paths["MTGC_TLS_CERT"], paths["MTGC_TLS_KEY"]


def _generate_self_signed(cert_file, key_file):
    """Write a self-signed certificate/key pair to the given paths."""
    import socket
    import subprocess

    print("Generating self-signed certificate...")
    san = "DNS:localhost,IP:127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        san += f",IP:{local_ip}"
    except Exception:
        pass
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key_file), "-out", str(cert_file),
            "-days", "3650", "-nodes",
            "-subj", "/CN=mtgc-local",
            "-addext", f"subjectAltName={san}",
        ],
        check=True,
    )


def _tls_cert_paths(cert_dir):
    """The certificate pair to serve: the operator's, else a generated one."""
    external = _resolve_external_tls_paths()
    if external is not None:
        cert_file, key_file = external
        print(f"[startup] Using externally-provided certificate: {cert_file}", flush=True)
    else:
        cert_file = cert_dir / "server.pem"
        key_file = cert_dir / "server-key.pem"
        if not cert_file.exists() or not key_file.exists():
            _generate_self_signed(cert_file, key_file)
    return cert_file, key_file


def _build_tls_context(cert_dir):
    """Build an SSL context for the certificate pair ``_tls_cert_paths`` picks."""
    import ssl

    cert_file, key_file = _tls_cert_paths(cert_dir)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_file), str(key_file))
    return ctx


def _new_listener(app, port, tls_paths=None, host="0.0.0.0"):
    """One uvicorn listener for the ASGI app; TLS when ``tls_paths`` is given."""
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        ssl_certfile=str(tls_paths[0]) if tls_paths else None,
        ssl_keyfile=str(tls_paths[1]) if tls_paths else None,
        # The MCP session manager runs under it, once per listener's event loop.
        lifespan="on",
        access_log=False,
        log_level="warning",
        timeout_keep_alive=30,
    )
    return uvicorn.Server(config)


def _build_oidc():
    """The native sign-in when MTGC_OIDC_* is set, None when it is not; partial is fatal."""
    from mtg_collector import oidc

    cfg = oidc.load_config()
    if cfg is None:
        return None
    return oidc.Oidc(cfg)


def run(args):
    """Run the crack-pack-server command."""
    from mtg_collector import access

    # Fatal before anything else starts: multi mode without Access, or any
    # partial Access configuration, must not serve.
    if multitenant_enabled():
        access.require_config()
    else:
        access.load_config()

    db_path = get_db_path(getattr(args, "db", None))

    global _ingest_executor, _background_db_path, _shared_db_path
    if multitenant_enabled():
        # A tenant file holds no catalogue: every connection to one, startup
        # recovery included, must ATTACH $MTGC_HOME/shared.sqlite. Pinned in the
        # environment so open_catalog_connection and every other reader agree.
        shared = tenant_paths.shared_file()
        if not shared.exists():
            raise SystemExit(f"multi-tenant mode needs the shared catalogue at {shared}")
        os.environ["MTGC_SHARED_DB"] = str(shared)
    _shared_db_path = os.environ.get("MTGC_SHARED_DB")
    if _shared_db_path:
        print(f"[startup] Shared reference DB: {_shared_db_path}", flush=True)
        from mtg_collector.db.connection import require_catalogue_current

        require_catalogue_current(_shared_db_path)
    # Presence of MTGC_HTTP_PORT is the switch for the second, plain-HTTP
    # listener; blank is absence. A non-empty non-integer raises and the process
    # exits non-zero.
    http_port = _resolve_http_port()
    _background_db_path = db_path
    _ingest_executor = FairPool(max_workers=4)
    _recover_pending_images(db_path)

    # The web process never writes the catalogue (N8): an empty MTGJSON table is
    # filled by `mtg data refresh-catalog` (daily timer), not here.
    _conn = open_catalog_connection(db_path) if multitenant_enabled() else sqlite3.connect(db_path)
    _has_data = _conn.execute("SELECT COUNT(*) FROM mtgjson_booster_configs").fetchone()[0]
    _conn.close()
    if not _has_data:
        print("[startup] WARNING: MTGJSON tables empty. Crack-a-Pack set search will not work. "
              "Run: mtg data refresh-catalog", flush=True)

    gen = PackGenerator(db_path)

    static_dir = Path(__file__).resolve().parent.parent / "static"

    from mtg_collector.asgi_app import create_app

    multi = multitenant_enabled()
    if multi:
        # Fatal before anything binds: multi mode without Access, or with it
        # half-configured, must not serve.
        from mtg_collector.tenancy import MultiTenantResolver

        oidc = _build_oidc()
        verifier = access.AccessVerifier(access.require_config())
        app = create_app(gen, static_dir, db_path,
                         resolver=MultiTenantResolver(verifier, oidc=oidc),
                         multi=True, oidc=oidc)
        if http_port is None:
            raise SystemExit(
                "MTGC_MULTITENANT needs MTGC_HTTP_PORT: the loopback listener is "
                "the only one multi-tenant mode serves (N5)"
            )
        # N5: 8081 bypasses Access, so it is not bound at all. The one listener
        # binds the container's interface: in the container, loopback is the
        # container's own and a published port could never reach it (sp-7mib1t).
        # Exposure is the Quadlet's decision (PublishPort=127.0.0.1:...), and
        # every request still needs an Access token.
        print(f"[startup] multi-tenant: listener http://0.0.0.0:{http_port}; "
              f"port {args.port} is not served", flush=True)
        plain = _new_listener(app, http_port)
        try:
            plain.run()
        finally:
            print("\nShutting down.")
            _ingest_executor.shutdown(wait=False)
        return

    oidc = _build_oidc()
    app = create_app(gen, static_dir, db_path, oidc=oidc)

    tls_paths = None
    if args.https:
        cert_dir = Path(os.environ.get("MTGC_HOME", Path.home() / ".mtgc"))
        tls_paths = _tls_cert_paths(cert_dir)
        scheme = "https"
    else:
        scheme = "http"

    server = _new_listener(app, args.port, tls_paths)
    plain_server = _new_listener(app, http_port) if http_port is not None else None

    print(f"Server running at {scheme}://localhost:{args.port}")
    print(f"Crack-a-Pack: {scheme}://localhost:{args.port}/crack")
    print(f"Explore Sheets: {scheme}://localhost:{args.port}/sheets")
    print(f"Collection: {scheme}://localhost:{args.port}/collection")
    print(f"Upload: {scheme}://localhost:{args.port}/upload")
    print(f"Review: {scheme}://localhost:{args.port}/recent")
    print(f"Ingestor (Manual ID): {scheme}://localhost:{args.port}/import?k=ids")
    print(f"Ingestor (Orders): {scheme}://localhost:{args.port}/import?k=order")
    if plain_server is not None:
        print(f"Plain HTTP listener: http://localhost:{http_port}")
    print("Press Ctrl+C to stop.")

    if plain_server is not None:
        # Not the main thread, so uvicorn installs no signal handlers on it;
        # the primary's Ctrl+C handling stops both below.
        threading.Thread(target=plain_server.run, daemon=True).start()

    try:
        server.run()
    finally:
        print("\nShutting down.")
        _ingest_executor.shutdown(wait=False)
        if plain_server is not None:
            plain_server.should_exit = True
