"""Database models and repositories."""

import json
import math
import re
import sqlite3
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Tuple

from mtg_collector.db import order_fields
from mtg_collector.db.card_entry import owned_copies, shown_printing
from mtg_collector.db.card_rules import card_texts
from mtg_collector.db.collector_number import number_sortable
from mtg_collector.db.container_search import BINDERS, BOXES, CUBES, DECKS, search
from mtg_collector.db.enrich import (
    COPY_IS_FOIL,
    PRINTING_IS_FOIL,
    display_price_sql,
    enrich_columns,
    enrich_joins,
)
from mtg_collector.db.natural_sort import natural_key, sort_by_name
from mtg_collector.db.schema import refresh_printing_prices
from mtg_collector.db.value import value_sql
from mtg_collector.utils import now_iso, parse_json_array, to_json_array

# Prices and the Card Kingdom link, rendered by the deck page beside the
# collection page's copies of the same cards.  Laid out to sit inside the
# queries below; see mtg_collector/db/enrich.py for the two finish rules.
_JOIN_SEP = "\n            "
_COPY_ENRICH_JOINS = _JOIN_SEP.join(enrich_joins(COPY_IS_FOIL))
_COPY_ENRICH_COLUMNS = enrich_columns(COPY_IS_FOIL)
_PRINTING_ENRICH_JOINS = _JOIN_SEP.join(enrich_joins(PRINTING_IS_FOIL))
_PRINTING_ENRICH_COLUMNS = enrich_columns(PRINTING_IS_FOIL)


@dataclass
class Card:
    """Abstract card (oracle-level)."""
    oracle_id: str
    name: str
    type_line: Optional[str] = None
    mana_cost: Optional[str] = None
    cmc: Optional[float] = None
    oracle_text: Optional[str] = None
    colors: List[str] = field(default_factory=list)
    color_identity: List[str] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)
    legalities: Optional[Dict] = None


@dataclass
class Set:
    """MTG set information."""
    set_code: str
    set_name: str
    set_type: Optional[str] = None
    released_at: Optional[str] = None
    digital: int = 0  # 1 if MTGO/Arena-only set
    cards_fetched_at: Optional[str] = None  # When full card list was cached
    # Both nullable and permanently so for a set no source reports a size for.
    base_set_size: Optional[int] = None   # MTGJSON baseSetSize: last base-set number
    total_set_size: Optional[int] = None  # Scryfall card_count: printings in the set


@dataclass
class Printing:
    """Specific card printing."""
    printing_id: str
    oracle_id: str
    set_code: str
    collector_number: str
    rarity: Optional[str] = None
    frame_effects: List[str] = field(default_factory=list)
    border_color: Optional[str] = None
    full_art: bool = False
    promo: bool = False
    promo_types: List[str] = field(default_factory=list)
    finishes: List[str] = field(default_factory=list)
    artist: Optional[str] = None
    image_uri: Optional[str] = None
    raw_json: Optional[str] = None  # Full card data as JSON string (cached from bulk import)
    power: Optional[str] = None
    toughness: Optional[str] = None
    loyalty: Optional[str] = None
    layout: Optional[str] = None
    flavor_text: Optional[str] = None
    flavor_name: Optional[str] = None
    watermark: Optional[str] = None
    digital: bool = False
    reserved: bool = False
    reprint: bool = False
    produced_mana: List[str] = field(default_factory=list)
    games: List[str] = field(default_factory=list)
    face0_mana_cost: Optional[str] = None
    face1_mana_cost: Optional[str] = None
    defense: Optional[str] = None
    face1_power: Optional[str] = None
    face1_toughness: Optional[str] = None
    face1_loyalty: Optional[str] = None
    face1_defense: Optional[str] = None

    def get_card_data(self) -> Optional[Dict]:
        """Parse and return the full card data as a dict."""
        if self.raw_json:
            import json
            return json.loads(self.raw_json)
        return None


@dataclass
class Order:
    """An order from a card vendor."""
    id: Optional[int]
    order_number: Optional[str] = None
    source: Optional[str] = None  # 'tcgplayer', 'cardkingdom', 'other'
    seller_name: Optional[str] = None
    order_date: Optional[str] = None
    subtotal: Optional[float] = None
    shipping: Optional[float] = None
    tax: Optional[float] = None
    total: Optional[float] = None
    shipping_status: Optional[str] = None  # 'not_confirmed' | 'shipped' | 'canceled'
    estimated_delivery: Optional[str] = None  # ISO date
    notes: Optional[str] = None
    created_at: Optional[str] = None
    tracking_number: Optional[str] = None
    tracking_url: Optional[str] = None
    #: The order on the seller's site; worked out from source and number, never stored.
    seller_url: Optional[str] = None


@dataclass
class CollectionEntry:
    """A physical card in the user's collection."""
    id: Optional[int]
    printing_id: str
    finish: str
    condition: str = "Near Mint"
    language: str = "English"
    purchase_price: Optional[float] = None
    acquired_at: Optional[str] = None
    source: str = "manual"
    source_image: Optional[str] = None
    notes: Optional[str] = None
    tags: Optional[str] = None
    tradelist: bool = False
    alter: bool = False
    proxy: bool = False
    signed: bool = False
    misprint: bool = False
    status: str = "owned"
    sale_price: Optional[float] = None
    order_id: Optional[int] = None
    binder_id: Optional[int] = None
    batch_id: Optional[int] = None


#: The zones a deck has, which a CHECK on deck_cards holds.
DECK_ZONES = ("mainboard", "sideboard", "commander")


DECK_STATE_IDEA = 1
DECK_STATE_READY = 2
DECK_STATE_CONSTRUCTED = 3

STATE_NAME_TO_ID = {"idea": DECK_STATE_IDEA, "ready": DECK_STATE_READY, "constructed": DECK_STATE_CONSTRUCTED}


@dataclass
class Deck:
    """A deck grouping — idea, ready, or constructed."""
    id: Optional[int]
    name: str
    description: Optional[str] = None
    format: Optional[str] = None
    is_precon: bool = False
    sleeve_color: Optional[str] = None
    deck_box: Optional[str] = None
    storage_location: Optional[str] = None
    origin_set_code: Optional[str] = None
    origin_theme: Optional[str] = None
    origin_variation: Optional[int] = None
    state_id: int = DECK_STATE_IDEA
    commander_oracle_id: Optional[str] = None
    commander_printing_id: Optional[str] = None
    plan: Optional[str] = None
    sub_plans: Optional[str] = None
    deck_group: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class Binder:
    """A physical binder grouping."""
    id: Optional[int]
    name: str
    description: Optional[str] = None
    color: Optional[str] = None
    binder_type: Optional[str] = None
    storage_location: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    slots_per_page: Optional[int] = None  # None: the schema's default


@dataclass
class Box:
    """A physical box of copies."""
    id: Optional[int]
    name: str
    description: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class CollectionView:
    """A saved collection filter view."""
    id: Optional[int]
    name: str
    description: Optional[str] = None
    filters_json: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class Batch:
    """A batch grouping cards from any ingestion flow."""
    id: Optional[int]
    batch_uuid: str
    name: Optional[str] = None
    deck_id: Optional[int] = None
    deck_zone: Optional[str] = None
    card_count: int = 0
    batch_type: str = "corner"
    product_type: Optional[str] = None
    set_code: Optional[str] = None
    notes: Optional[str] = None
    order_id: Optional[int] = None
    opened_sealed: Optional[str] = None
    created_at: Optional[str] = None
    completed_at: Optional[str] = None


# Backward-compatible alias
CornerBatch = Batch


@dataclass
class SealedProduct:
    """A sealed MTG product (booster box, bundle, deck, etc.)."""
    uuid: str
    name: str
    set_code: str
    category: str
    subtype: Optional[str] = None
    tcgplayer_product_id: Optional[str] = None
    card_count: Optional[int] = None
    product_size: Optional[int] = None
    release_date: Optional[str] = None
    purchase_url_tcgplayer: Optional[str] = None
    purchase_url_cardkingdom: Optional[str] = None
    contents_json: Optional[str] = None
    imported_at: Optional[str] = None
    source: str = "mtgjson"


@dataclass
class SealedCollectionEntry:
    """A sealed product in the user's collection."""
    id: Optional[int]
    sealed_product_uuid: str
    quantity: int = 1
    condition: str = "Near Mint"
    purchase_price: Optional[float] = None
    purchase_date: Optional[str] = None
    source: Optional[str] = None
    seller_name: Optional[str] = None
    notes: Optional[str] = None
    status: str = "owned"
    sale_price: Optional[float] = None
    added_at: Optional[str] = None


@dataclass
class WishlistEntry:
    """A card the user wants to acquire."""
    id: Optional[int]
    oracle_id: str
    printing_id: Optional[str] = None
    max_price: Optional[float] = None
    priority: int = 0
    notes: Optional[str] = None
    added_at: Optional[str] = None
    source: str = "manual"
    fulfilled_at: Optional[str] = None


class CardRepository:
    """CRUD operations for cards table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def upsert(self, card: Card) -> None:
        """Insert or update a card."""
        legalities_json = None
        if card.legalities is not None:
            legalities_json = json.dumps(card.legalities) if isinstance(card.legalities, dict) else card.legalities
        self.conn.execute(
            """
            INSERT INTO cards
            (oracle_id, name, type_line, mana_cost, cmc, oracle_text, colors, color_identity,
             keywords, legalities)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(oracle_id) DO UPDATE SET
                name = excluded.name,
                type_line = excluded.type_line,
                mana_cost = excluded.mana_cost,
                cmc = excluded.cmc,
                oracle_text = excluded.oracle_text,
                colors = excluded.colors,
                color_identity = excluded.color_identity,
                keywords = excluded.keywords,
                legalities = excluded.legalities
            """,
            (
                card.oracle_id,
                card.name,
                card.type_line,
                card.mana_cost,
                card.cmc,
                card.oracle_text,
                to_json_array(card.colors),
                to_json_array(card.color_identity),
                to_json_array(card.keywords),
                legalities_json,
            ),
        )

    def _row_to_card(self, row) -> Card:
        """Convert a database row to a Card object."""
        legalities = None
        leg_raw = row["legalities"] if "legalities" in row.keys() else None
        if leg_raw:
            legalities = json.loads(leg_raw) if isinstance(leg_raw, str) else leg_raw
        return Card(
            oracle_id=row["oracle_id"],
            name=row["name"],
            type_line=row["type_line"],
            mana_cost=row["mana_cost"],
            cmc=row["cmc"],
            oracle_text=row["oracle_text"],
            colors=parse_json_array(row["colors"]),
            color_identity=parse_json_array(row["color_identity"]),
            keywords=parse_json_array(row["keywords"] if "keywords" in row.keys() else None),
            legalities=legalities,
        )

    def get(self, oracle_id: str) -> Optional[Card]:
        """Get a card by oracle_id."""
        cursor = self.conn.execute(
            "SELECT * FROM cards WHERE oracle_id = ?", (oracle_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_card(row)

    def get_by_name(self, name: str) -> Optional[Card]:
        """Get a card by exact name."""
        cursor = self.conn.execute(
            "SELECT * FROM cards WHERE name = ?", (name,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_card(row)

    def search_by_name(self, name: str) -> Optional[Card]:
        """Search for a card by name (case-insensitive, handles DFCs).

        Handles double-faced cards where the DB stores "Front // Back"
        but the search term is just "Front".
        """
        # Try case-insensitive exact match first
        cursor = self.conn.execute(
            "SELECT * FROM cards WHERE name COLLATE NOCASE = ?", (name,)
        )
        row = cursor.fetchone()
        if row:
            return self._row_to_card(row)

        # Try matching front face of double-faced cards ("Name // ...")
        cursor = self.conn.execute(
            "SELECT * FROM cards WHERE name LIKE ? LIMIT 1",
            (name + " // %",),
        )
        row = cursor.fetchone()
        if row:
            return self._row_to_card(row)

        return None

    def candidates_by_name(self, name: str) -> List[Card]:
        """Every card a name can denote: exact-name cards first, then each
        double-faced card whose front face is the name."""
        exact = self.conn.execute(
            "SELECT * FROM cards WHERE name COLLATE NOCASE = ? ORDER BY name",
            (name,),
        ).fetchall()
        faces = self.conn.execute(
            "SELECT * FROM cards WHERE name LIKE ? ESCAPE '\\' ORDER BY name",
            (name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + " // %",),
        ).fetchall()
        return [self._row_to_card(r) for r in list(exact) + list(faces)]

    def search_cards_by_name(self, name: str, limit: int = 20) -> List[Card]:
        """Search for cards by name, returning multiple results.

        Case-insensitive exact match first, then DFC front-face match,
        then partial LIKE match.
        """
        results = []
        seen = set()

        # Exact case-insensitive match
        for row in self.conn.execute(
            "SELECT * FROM cards WHERE name COLLATE NOCASE = ?", (name,)
        ):
            results.append(self._row_to_card(row))
            seen.add(row["oracle_id"])

        # DFC front-face match
        if seen:
            placeholders = ",".join("?" * len(seen))
            query = f"SELECT * FROM cards WHERE name LIKE ? COLLATE NOCASE AND oracle_id NOT IN ({placeholders})"
            params = (name + " // %", *seen)
        else:
            query = "SELECT * FROM cards WHERE name LIKE ? COLLATE NOCASE"
            params = (name + " // %",)
        for row in self.conn.execute(query, params):
            results.append(self._row_to_card(row))
            seen.add(row["oracle_id"])

        if len(results) >= limit:
            return results[:limit]

        # Partial match (substring)
        exclude = f"AND oracle_id NOT IN ({','.join('?' * len(seen))})" if seen else ""
        for row in self.conn.execute(
            f"SELECT * FROM cards WHERE name LIKE ? COLLATE NOCASE {exclude} LIMIT ?",
            (f"%{name}%", *seen, limit - len(results)),
        ):
            results.append(self._row_to_card(row))

        return results


class SetRepository:
    """CRUD operations for sets table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def upsert(self, s: Set) -> None:
        """Insert or update a set.

        The sizes COALESCE the way cards_fetched_at does, because the two
        sources fill different columns: a Scryfall upsert knows total_set_size
        and nothing about base_set_size, and `mtg data import` is the reverse.
        Assigning excluded directly would have each ingest path blank the
        other's column on every run.
        """
        self.conn.execute(
            """
            INSERT INTO sets (set_code, set_name, set_type, released_at, digital,
                              cards_fetched_at, base_set_size, total_set_size)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(set_code) DO UPDATE SET
                set_name = excluded.set_name,
                set_type = excluded.set_type,
                released_at = excluded.released_at,
                digital = excluded.digital,
                cards_fetched_at = COALESCE(excluded.cards_fetched_at, sets.cards_fetched_at),
                base_set_size = COALESCE(excluded.base_set_size, sets.base_set_size),
                total_set_size = COALESCE(excluded.total_set_size, sets.total_set_size)
            """,
            (s.set_code, s.set_name, s.set_type, s.released_at, s.digital,
             s.cards_fetched_at, s.base_set_size, s.total_set_size),
        )

    def get(self, set_code: str) -> Optional[Set]:
        """Get a set by code."""
        cursor = self.conn.execute(
            "SELECT * FROM sets WHERE set_code = ?", (set_code,)
        )
        row = cursor.fetchone()
        if row is None:
            return None

        return Set(
            set_code=row["set_code"],
            set_name=row["set_name"],
            set_type=row["set_type"],
            released_at=row["released_at"],
            digital=row["digital"] if "digital" in row.keys() else 0,
            cards_fetched_at=row["cards_fetched_at"],
            base_set_size=row["base_set_size"],
            total_set_size=row["total_set_size"],
        )

    def get_by_name(self, name: str) -> Optional[Set]:
        """Find a set by name (case-insensitive, with partial match fallback)."""
        name_lower = name.lower()

        # Try exact case-insensitive match
        cursor = self.conn.execute(
            "SELECT * FROM sets WHERE set_name COLLATE NOCASE = ?", (name,)
        )
        row = cursor.fetchone()
        if row:
            return self._row_to_set(row)

        # Try partial match (set name contains the search term)
        cursor = self.conn.execute(
            "SELECT * FROM sets WHERE LOWER(set_name) LIKE ? LIMIT 1",
            (f"%{name_lower}%",),
        )
        row = cursor.fetchone()
        if row:
            return self._row_to_set(row)

        return None

    def _row_to_set(self, row) -> Set:
        return Set(
            set_code=row["set_code"],
            set_name=row["set_name"],
            set_type=row["set_type"],
            released_at=row["released_at"],
            digital=row["digital"] if "digital" in row.keys() else 0,
            cards_fetched_at=row["cards_fetched_at"],
            base_set_size=row["base_set_size"],
            total_set_size=row["total_set_size"],
        )

    def exists(self, set_code: str) -> bool:
        """Check if a set exists."""
        cursor = self.conn.execute(
            "SELECT 1 FROM sets WHERE set_code = ?", (set_code,)
        )
        return cursor.fetchone() is not None

    def is_cards_cached(self, set_code: str) -> bool:
        """Check if a set's card list has been fully cached."""
        cursor = self.conn.execute(
            "SELECT cards_fetched_at FROM sets WHERE set_code = ?", (set_code,)
        )
        row = cursor.fetchone()
        return row is not None and row["cards_fetched_at"] is not None

    def mark_cards_cached(self, set_code: str) -> None:
        """Mark a set's card list as fully cached."""
        from mtg_collector.utils import now_iso
        self.conn.execute(
            "UPDATE sets SET cards_fetched_at = ? WHERE set_code = ?",
            (now_iso(), set_code),
        )

    def normalize_code(self, raw: str) -> Optional[str]:
        """Normalize a set code or name to a valid set code using the local DB.

        Tries exact code match, then case-insensitive code, then name match.
        Returns lowercase set code, or None if not found.
        """
        raw = raw.strip()
        raw_lower = raw.lower()

        # Exact code match
        s = self.get(raw_lower)
        if s:
            return s.set_code

        # Case-insensitive code match (try as-is in case DB has different casing)
        cursor = self.conn.execute(
            "SELECT set_code FROM sets WHERE set_code COLLATE NOCASE = ? LIMIT 1",
            (raw,),
        )
        row = cursor.fetchone()
        if row:
            return row["set_code"]

        # Name match (exact then partial)
        s = self.get_by_name(raw)
        if s:
            return s.set_code

        return None


class PrintingRepository:
    """CRUD operations for printings table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def upsert(self, p: Printing) -> None:
        """Insert or update a printing.

        card_name is denormalised from cards so the collection's default sort
        can be served by idx_printings_card_name; it is filled here rather than
        by the caller because this is the only writer of printings.  A printing
        cached before its card leaves it NULL until the next
        rebuild_card_names(), which `mtg cache` runs at the end of every pass.

        number_sortable is filled here for the same reason and no other: the
        binder grid orders a set by it, and ingest is the only moment it may
        cost anything.  Unlike card_name it can never go stale — it reads
        collector_number, which is half of UNIQUE(set_code, collector_number)
        and so cannot change under a row.
        """
        self.conn.execute(
            """
            INSERT INTO printings
            (printing_id, oracle_id, set_code, collector_number, rarity,
             frame_effects, border_color, full_art, promo, promo_types,
             finishes, artist, image_uri, raw_json,
             power, toughness, loyalty, layout, flavor_text, flavor_name,
             watermark, digital, reserved, reprint, produced_mana, games,
             face0_mana_cost, face1_mana_cost, number_sortable,
             defense, face1_power, face1_toughness, face1_loyalty, face1_defense,
             card_name)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    (SELECT name FROM cards WHERE oracle_id = ?))
            ON CONFLICT(set_code, collector_number) DO UPDATE SET
                printing_id = excluded.printing_id,
                oracle_id = excluded.oracle_id,
                card_name = excluded.card_name,
                rarity = excluded.rarity,
                frame_effects = excluded.frame_effects,
                border_color = excluded.border_color,
                full_art = excluded.full_art,
                promo = excluded.promo,
                promo_types = excluded.promo_types,
                finishes = excluded.finishes,
                artist = excluded.artist,
                image_uri = excluded.image_uri,
                raw_json = excluded.raw_json,
                power = excluded.power,
                toughness = excluded.toughness,
                loyalty = excluded.loyalty,
                layout = excluded.layout,
                flavor_text = excluded.flavor_text,
                flavor_name = excluded.flavor_name,
                watermark = excluded.watermark,
                digital = excluded.digital,
                reserved = excluded.reserved,
                reprint = excluded.reprint,
                produced_mana = excluded.produced_mana,
                games = excluded.games,
                face0_mana_cost = excluded.face0_mana_cost,
                face1_mana_cost = excluded.face1_mana_cost,
                number_sortable = excluded.number_sortable,
                defense = excluded.defense,
                face1_power = excluded.face1_power,
                face1_toughness = excluded.face1_toughness,
                face1_loyalty = excluded.face1_loyalty,
                face1_defense = excluded.face1_defense
            """,
            (
                p.printing_id,
                p.oracle_id,
                p.set_code,
                p.collector_number,
                p.rarity,
                to_json_array(p.frame_effects),
                p.border_color,
                1 if p.full_art else 0,
                1 if p.promo else 0,
                to_json_array(p.promo_types),
                to_json_array(p.finishes),
                p.artist,
                p.image_uri,
                p.raw_json,
                p.power,
                p.toughness,
                p.loyalty,
                p.layout,
                p.flavor_text,
                p.flavor_name,
                p.watermark,
                1 if p.digital else 0,
                1 if p.reserved else 0,
                1 if p.reprint else 0,
                to_json_array(p.produced_mana),
                to_json_array(p.games),
                p.face0_mana_cost,
                p.face1_mana_cost,
                number_sortable(p.collector_number),
                p.defense,
                p.face1_power,
                p.face1_toughness,
                p.face1_loyalty,
                p.face1_defense,
                p.oracle_id,
            ),
        )
        refresh_printing_prices(self.conn, p.printing_id)

    def get(self, printing_id: str) -> Optional[Printing]:
        """Get a printing by printing_id."""
        cursor = self.conn.execute(
            "SELECT * FROM printings WHERE printing_id = ?", (printing_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None

        return self._row_to_printing(row)

    def get_by_set_cn(self, set_code: str, collector_number: str) -> Optional[Printing]:
        """Get a printing by set code and collector number."""
        cursor = self.conn.execute(
            "SELECT * FROM printings WHERE set_code = ? AND collector_number = ?",
            (set_code, collector_number),
        )
        row = cursor.fetchone()
        if row is None:
            return None

        return self._row_to_printing(row)

    def get_by_oracle_id(self, oracle_id: str) -> List[Printing]:
        """Get all printings for a card."""
        cursor = self.conn.execute(
            "SELECT * FROM printings WHERE oracle_id = ? ORDER BY set_code, collector_number",
            (oracle_id,),
        )
        return [self._row_to_printing(row) for row in cursor]

    def get_by_flavor_name(self, name: str, set_code: Optional[str] = None) -> Optional[Printing]:
        """Find a printing by flavor_name (UB/crossover cards with alternate names)."""
        if set_code:
            cursor = self.conn.execute(
                "SELECT * FROM printings"
                " WHERE set_code = ? AND flavor_name = ? COLLATE NOCASE",
                (set_code, name),
            )
        else:
            cursor = self.conn.execute(
                "SELECT * FROM printings"
                " WHERE flavor_name = ? COLLATE NOCASE"
                " LIMIT 1",
                (name,),
            )
        row = cursor.fetchone()
        return self._row_to_printing(row) if row else None

    def exists(self, printing_id: str) -> bool:
        """Check if a printing exists."""
        cursor = self.conn.execute(
            "SELECT 1 FROM printings WHERE printing_id = ?", (printing_id,)
        )
        return cursor.fetchone() is not None

    def _row_to_printing(self, row: sqlite3.Row) -> Printing:
        keys = row.keys()

        def _get(key, default=None):
            return row[key] if key in keys else default

        return Printing(
            printing_id=row["printing_id"],
            oracle_id=row["oracle_id"],
            set_code=row["set_code"],
            collector_number=row["collector_number"],
            rarity=row["rarity"],
            frame_effects=parse_json_array(row["frame_effects"]),
            border_color=row["border_color"],
            full_art=bool(row["full_art"]),
            promo=bool(row["promo"]),
            promo_types=parse_json_array(row["promo_types"]),
            finishes=parse_json_array(row["finishes"]),
            artist=row["artist"],
            image_uri=row["image_uri"],
            raw_json=_get("raw_json"),
            power=_get("power"),
            toughness=_get("toughness"),
            loyalty=_get("loyalty"),
            layout=_get("layout"),
            flavor_text=_get("flavor_text"),
            flavor_name=_get("flavor_name"),
            watermark=_get("watermark"),
            digital=bool(_get("digital", 0)),
            reserved=bool(_get("reserved", 0)),
            reprint=bool(_get("reprint", 0)),
            produced_mana=parse_json_array(_get("produced_mana")),
            games=parse_json_array(_get("games")),
        )


def _release_batch_slot(conn: sqlite3.Connection, entry_id: int) -> None:
    """Give a deleted copy's slot back to its batch, if it was in one.

    `batches.card_count` is a stored counter, incremented by every path that
    files a copy under a batch; nothing decremented it before, because nothing
    routinely deleted a batch-filed copy.  The binder grid's modal does -- its
    `-` step is how a mis-click is taken back -- and the batch is what makes an
    optimistic add safe, so a counter that only ever went up would leave the
    review page overstating a pass it exists to be trusted about.

    The subquery reads `batch_id` off the row about to go, so a copy in no
    batch matches no batch and this is a no-op.  Call it BEFORE the DELETE.
    """
    conn.execute(
        "UPDATE batches SET card_count = card_count - 1"
        " WHERE id = (SELECT batch_id FROM collection WHERE id = ?)",
        (entry_id,),
    )


def touch_containers(conn: sqlite3.Connection, ts: str, *, decks=(), binders=()) -> None:
    """Move Last changed on the decks and binders whose copies a write changed.

    A None id stands for "no container" and is skipped.
    """
    for table, ids in (("decks", decks), ("binders", binders)):
        for container_id in set(ids) - {None}:
            conn.execute(f"UPDATE {table} SET updated_at = ? WHERE id = ?", (ts, container_id))


class CollectionRepository:
    """CRUD operations for collection table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def add(self, entry: CollectionEntry) -> int:
        """Add a new collection entry. Returns the new ID."""
        if entry.acquired_at is None:
            entry.acquired_at = now_iso()

        cursor = self.conn.execute(
            """
            INSERT INTO collection
            (printing_id, finish, condition, language, purchase_price,
             acquired_at, source, source_image, notes, tags, tradelist,
             is_alter, proxy, signed, misprint, status, sale_price, order_id,
             batch_id, card_name)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    (SELECT card_name FROM printings WHERE printing_id = ?))
            """,
            (
                entry.printing_id,
                entry.finish,
                entry.condition,
                entry.language,
                entry.purchase_price,
                entry.acquired_at,
                entry.source,
                entry.source_image,
                entry.notes,
                entry.tags,
                1 if entry.tradelist else 0,
                1 if entry.alter else 0,
                1 if entry.proxy else 0,
                1 if entry.signed else 0,
                1 if entry.misprint else 0,
                entry.status,
                entry.sale_price,
                entry.order_id,
                entry.batch_id,
                # card_name is denormalised from printings so the default
                # collection sort can be index-served -- see
                # idx_collection_card_name.  Read in SQL rather than passed in:
                # every caller already has the printing_id and none of them has
                # the name, and this way the copy cannot disagree with the row
                # it was copied from at the moment it is written.
                entry.printing_id,
            ),
        )
        new_id = cursor.lastrowid
        # Log the initial status
        self.conn.execute(
            "INSERT INTO status_log (collection_id, from_status, to_status, changed_at) VALUES (?, NULL, ?, ?)",
            (new_id, entry.status, entry.acquired_at),
        )
        return new_id

    def get(self, entry_id: int) -> Optional[CollectionEntry]:
        """Get a collection entry by ID."""
        cursor = self.conn.execute(
            "SELECT * FROM collection WHERE id = ?", (entry_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None

        return self._row_to_entry(row)

    def update(self, entry: CollectionEntry, status_note: Optional[str] = None) -> bool:
        """Update a collection entry. Returns True if updated."""
        if entry.id is None:
            return False

        # Check if status changed for logging
        old = self.get(entry.id)
        old_status = old.status if old else None

        cursor = self.conn.execute(
            """
            UPDATE collection SET
                printing_id = ?,
                finish = ?,
                condition = ?,
                language = ?,
                purchase_price = ?,
                acquired_at = ?,
                source = ?,
                source_image = ?,
                notes = ?,
                tags = ?,
                tradelist = ?,
                is_alter = ?,
                proxy = ?,
                signed = ?,
                misprint = ?,
                status = ?,
                sale_price = ?,
                order_id = ?,
                batch_id = ?,
                card_name = (SELECT card_name FROM printings WHERE printing_id = ?)
            WHERE id = ?
            """,
            (
                entry.printing_id,
                entry.finish,
                entry.condition,
                entry.language,
                entry.purchase_price,
                entry.acquired_at,
                entry.source,
                entry.source_image,
                entry.notes,
                entry.tags,
                1 if entry.tradelist else 0,
                1 if entry.alter else 0,
                1 if entry.proxy else 0,
                1 if entry.signed else 0,
                1 if entry.misprint else 0,
                entry.status,
                entry.sale_price,
                entry.order_id,
                entry.batch_id,
                # Re-read alongside printing_id: this statement can repoint a
                # copy at a different printing, and the sort key has to follow.
                entry.printing_id,
                entry.id,
            ),
        )
        updated = cursor.rowcount > 0

        # A deck row repeats the copy's printing, and decks are read by it.
        if updated and old.printing_id != entry.printing_id:
            self.conn.execute(
                "UPDATE deck_cards SET printing_id = ? WHERE collection_id = ?",
                (entry.printing_id, entry.id),
            )

        # Log status change
        if updated and old_status and old_status != entry.status:
            self.conn.execute(
                "INSERT INTO status_log (collection_id, from_status, to_status, changed_at, note) VALUES (?, ?, ?, ?, ?)",
                (entry.id, old_status, entry.status, now_iso(), status_note),
            )

        return updated

    def delete(self, entry_id: int) -> bool:
        """Delete a collection entry. Returns True if deleted."""
        cursor = self.conn.execute(
            "DELETE FROM collection WHERE id = ?", (entry_id,)
        )
        return cursor.rowcount > 0

    def list_all(
        self,
        set_code: Optional[str] = None,
        name: Optional[str] = None,
        foil: Optional[bool] = None,
        condition: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        List collection entries with optional filters.
        Returns joined data with card/printing info.
        """
        query = """
            SELECT
                c.id, c.printing_id, c.finish, c.condition, c.language,
                c.purchase_price, c.acquired_at, c.source, c.notes, c.tags,
                c.tradelist, c.is_alter, c.proxy, c.signed, c.misprint,
                c.status, c.sale_price,
                p.set_code, p.collector_number, p.rarity, p.artist,
                card.name, card.type_line, card.mana_cost,
                s.set_name
            FROM collection c
            JOIN printings p ON c.printing_id = p.printing_id
            JOIN cards card ON p.oracle_id = card.oracle_id
            JOIN sets s ON p.set_code = s.set_code
            WHERE 1=1
        """
        params = []

        if set_code:
            query += " AND p.set_code = ?"
            params.append(set_code.lower())

        if name:
            query += " AND card.name LIKE ?"
            params.append(f"%{name}%")

        if foil is not None:
            if foil:
                query += " AND c.finish IN ('foil', 'etched')"
            else:
                query += " AND c.finish = 'nonfoil'"

        if condition:
            query += " AND c.condition = ?"
            params.append(condition)

        if source:
            query += " AND c.source = ?"
            params.append(source)

        if status:
            query += " AND c.status = ?"
            params.append(status)

        query += " ORDER BY c.acquired_at DESC"

        if limit:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])

        cursor = self.conn.execute(query, params)
        return [dict(row) for row in cursor]

    def receive_card(self, collection_id: int) -> bool:
        """Receive a single ordered card (flip ordered -> owned). Returns True if updated."""
        entry = self.get(collection_id)
        if entry is None or entry.status != "ordered":
            return False
        entry.status = "owned"
        return self.update(entry, status_note="card received")

    def count(self, status: Optional[str] = None) -> int:
        """Get total number of entries in collection."""
        if status:
            cursor = self.conn.execute(
                "SELECT COUNT(*) FROM collection WHERE status = ?", (status,)
            )
        else:
            cursor = self.conn.execute("SELECT COUNT(*) FROM collection")
        return cursor.fetchone()[0]

    def stats(self) -> Dict[str, Any]:
        """Get collection statistics."""
        stats = {}

        # Total count
        stats["total_cards"] = self.count()

        # By status
        cursor = self.conn.execute(
            "SELECT status, COUNT(*) as cnt FROM collection GROUP BY status"
        )
        stats["by_status"] = {row["status"]: row["cnt"] for row in cursor}

        # By finish
        cursor = self.conn.execute(
            "SELECT finish, COUNT(*) as cnt FROM collection GROUP BY finish"
        )
        stats["by_finish"] = {row["finish"]: row["cnt"] for row in cursor}

        # By condition
        cursor = self.conn.execute(
            "SELECT condition, COUNT(*) as cnt FROM collection GROUP BY condition"
        )
        stats["by_condition"] = {row["condition"]: row["cnt"] for row in cursor}

        # By source
        cursor = self.conn.execute(
            "SELECT source, COUNT(*) as cnt FROM collection GROUP BY source"
        )
        stats["by_source"] = {row["source"]: row["cnt"] for row in cursor}

        # Unique printings
        cursor = self.conn.execute(
            "SELECT COUNT(DISTINCT printing_id) FROM collection"
        )
        stats["unique_printings"] = cursor.fetchone()[0]

        # Unique cards (oracle_id)
        cursor = self.conn.execute(
            """
            SELECT COUNT(DISTINCT p.oracle_id)
            FROM collection c
            JOIN printings p ON c.printing_id = p.printing_id
            """
        )
        stats["unique_cards"] = cursor.fetchone()[0]

        # Total value
        stats["total_value"] = self.conn.execute(
            f"SELECT {value_sql(self.conn)}").fetchone()[0]

        return stats

    def get_status_history(self, collection_id: int) -> List[Dict[str, Any]]:
        """Get status transition history for a collection entry."""
        cursor = self.conn.execute(
            """
            SELECT from_status, to_status, changed_at, note
            FROM status_log
            WHERE collection_id = ?
            ORDER BY changed_at ASC
            """,
            (collection_id,),
        )
        return [dict(row) for row in cursor]

    # The one rule for a copy's status changes and deletion: what each status
    # may change to, in the order a page offers them. Every path that changes or
    # deletes a copy on a caller's behalf decides by this, and pages are told the
    # answer with each copy (get_copies) rather than holding their own.
    VALID_TRANSITIONS = {
        'owned': ('listed', 'sold', 'traded', 'gifted', 'lost', 'removed', 'ordered'),
        'ordered': ('owned',),
        'listed': ('owned', 'sold'),
        'sold': ('owned',),
        'traded': ('owned',),
        'gifted': ('owned',),
        'lost': ('owned',),
        'removed': ('owned',),
    }
    DELETABLE_STATUSES = ('owned', 'ordered')

    def _holder_refusal(self, copy_id: int) -> Optional[str]:
        """Why the deck or cube holding a copy forbids touching it, or None."""
        decks = DeckRepository(self.conn)
        deck = decks.holder_of(copy_id)
        if deck is not None:
            return (f"copy {copy_id} is reserved by deck {deck['name']!r} (id {deck['id']}); "
                    "release it from the deck first")
        cube = decks.cube_holder_of(copy_id)
        if cube is not None:
            return (f"copy {copy_id} is held by cube {cube['name']!r} (id {cube['id']}); "
                    "release it from the cube first")
        return None

    def _delete_refusal(self, entry: CollectionEntry) -> Optional[str]:
        """Why a copy may not be deleted, or None.

        An ordered copy only a cube holds may go: an ordered copy has no other
        status to say it will never arrive, so deleting it is that record."""
        lost_in_the_mail = (entry.status == "ordered"
                            and DeckRepository(self.conn).holder_of(entry.id) is None)
        held = None if lost_in_the_mail else self._holder_refusal(entry.id)
        if held is not None:
            return held
        if entry.status not in self.DELETABLE_STATUSES:
            return (f"Cannot delete entry with status '{entry.status}' — "
                    "only 'owned' or 'ordered' entries can be deleted")
        return None

    def origin_of(self, copy_id: int) -> Dict[str, Any]:
        """``origins_of`` one copy."""
        return self.origins_of([copy_id])[copy_id]

    def origins_of(self, copy_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        """{copy id: when it landed in the collection and where it came from}.

        ``landed_at`` is the first time it became owned (``acquired_at`` when the log
        has no such change), None while on order. ``source`` is its order, else its
        batch, as {kind, id, name}, else None.
        """
        rows = self.conn.execute(
            """SELECT c.id, c.status, c.acquired_at, c.order_id, c.batch_id, bat.name AS batch_name,
                      (SELECT changed_at FROM status_log
                        WHERE collection_id = c.id AND to_status = 'owned'
                        ORDER BY changed_at, id LIMIT 1) AS owned_at
               FROM collection c
               LEFT JOIN batches bat ON bat.id = c.batch_id
               WHERE c.id IN (SELECT value FROM json_each(?))""",
            (json.dumps(copy_ids),),
        )
        origins = {}
        for row in rows:
            source = None
            if row["order_id"] is not None:
                source = {"kind": "order", "id": row["order_id"], "name": f"Order #{row['order_id']}"}
            elif row["batch_id"] is not None:
                source = {"kind": "batch", "id": row["batch_id"],
                          "name": row["batch_name"] or f"Batch #{row['batch_id']}"}
            landed_at = None if row["status"] == "ordered" else row["owned_at"] or row["acquired_at"]
            origins[row["id"]] = {"landed_at": landed_at, "source": source}
        return origins

    def get_copies(
        self,
        printing_id: str,
        finish: Optional[str] = None,
        condition: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return individual collection rows for a card, joined with order and lineage info."""
        return self.copies_by_printing([printing_id], finish, condition, status)[printing_id]

    def copies_by_printing(
        self,
        printing_ids: List[str],
        finish: Optional[str] = None,
        condition: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """``get_copies`` of each printing, in the same few statements however many there are."""
        query = """
            SELECT
                c.id, c.printing_id, c.finish, c.condition, c.language,
                c.purchase_price, c.acquired_at, c.source AS added_via, c.source_image,
                c.notes, c.tags, c.status, c.sale_price, c.order_id,
                dc.deck_id, c.binder_id, dc.zone AS deck_zone,
                d.name AS deck_name,
                b.name AS binder_name,
                c.box_id, bx.name AS box_name,
                cu.id AS cube_id, cu.name AS cube_name,
                o.order_number, o.source AS order_source, o.seller_name,
                o.order_date,
                il.image_md5, il.image_path, il.card_index,
                ii.id AS image_id,
                p.finishes AS available_finishes
            FROM collection c
            LEFT JOIN orders o ON c.order_id = o.id
            LEFT JOIN deck_cards dc ON dc.collection_id = c.id
            LEFT JOIN decks d ON dc.deck_id = d.id
            LEFT JOIN binders b ON c.binder_id = b.id
            LEFT JOIN boxes bx ON c.box_id = bx.id
            LEFT JOIN cube_copies cc ON cc.collection_id = c.id
            LEFT JOIN cubes cu ON cu.id = cc.cube_id
            LEFT JOIN ingest_lineage il ON il.collection_id = c.id
            LEFT JOIN ingest_images ii ON il.image_md5 = ii.md5
            LEFT JOIN printings p ON c.printing_id = p.printing_id
            WHERE c.printing_id IN (SELECT value FROM json_each(?))
        """
        params: List[Any] = [json.dumps(printing_ids)]

        if finish:
            query += " AND c.finish = ?"
            params.append(finish)
        if condition:
            query += " AND c.condition = ?"
            params.append(condition)
        if status:
            query += " AND c.status = ?"
            params.append(status)

        query += " ORDER BY c.acquired_at DESC"
        rows = self.conn.execute(query, params).fetchall()
        ids = [row["id"] for row in rows]
        history: Dict[int, List[Dict[str, Any]]] = {i: [] for i in ids}
        for change in self.conn.execute(
                "SELECT collection_id, from_status, to_status, changed_at, note FROM status_log "
                "WHERE collection_id IN (SELECT value FROM json_each(?)) ORDER BY changed_at, id",
                (json.dumps(ids),)):
            entry = dict(change)
            history[entry.pop("collection_id")].append(entry)
        origins = self.origins_of(ids)
        found: Dict[str, List[Dict[str, Any]]] = {i: [] for i in printing_ids}
        for row in rows:
            copy = dict(row)
            copy['status_history'] = history[copy['id']]
            copy.update(origins[copy['id']])
            copy['allowed_statuses'] = list(self.VALID_TRANSITIONS[copy['status']])
            copy['status_allows_delete'] = copy['status'] in self.DELETABLE_STATUSES
            found[copy['printing_id']].append(copy)
        return found

    def copies_of(self, printing_id: str) -> List[Dict[str, Any]]:
        """One row per copy of a printing, by id: where it is and whether a
        deck holds it.  A copy has at most one deck_cards row, so the deck is
        that row's deck."""
        rows = self.conn.execute(
            f"""SELECT col.id AS copy_id, col.finish, col.condition, col.status,
                       col.purchase_price, col.binder_id, b.name AS binder_name,
                       col.box_id, bx.name AS box_name,
                       ({_RESERVED_COPY_SQL}) AS reserved,
                       (SELECT dc.deck_id FROM deck_cards dc JOIN decks d ON dc.deck_id = d.id
                         WHERE dc.collection_id = col.id
                         ORDER BY dc.id LIMIT 1) AS deck_id,
                       cu.id AS cube_id, cu.name AS cube_name
                FROM collection col
                LEFT JOIN binders b ON col.binder_id = b.id
                LEFT JOIN boxes bx ON col.box_id = bx.id
                LEFT JOIN cube_copies cc ON cc.collection_id = col.id
                LEFT JOIN cubes cu ON cu.id = cc.cube_id
                WHERE col.printing_id = ?
                ORDER BY col.id""",
            (printing_id,),
        ).fetchall()
        names = {}
        copies = []
        for row in rows:
            copy = dict(row)
            copy["reserved"] = bool(copy["reserved"])
            deck_id = copy["deck_id"]
            if deck_id is not None and deck_id not in names:
                names[deck_id] = self.conn.execute(
                    "SELECT name FROM decks WHERE id = ?", (deck_id,)).fetchone()["name"]
            copy["deck_name"] = None if deck_id is None else names[deck_id]
            copy.update(self.origin_of(copy["copy_id"]))
            copies.append(copy)
        return copies

    def change_status(
        self,
        entry_id: int,
        new_status: str,
        sale_price: Optional[float] = None,
        note: Optional[str] = None,
    ) -> bool:
        """Change a copy's status, as VALID_TRANSITIONS and its holder allow.

        The status it already has is accepted and logs nothing. ``note`` is the
        status_log entry's note. Raises ValueError with the refusal.
        """
        entry = self.get(entry_id)
        if not entry:
            raise ValueError(f"Collection entry {entry_id} not found")

        if new_status != entry.status:
            held = self._holder_refusal(entry_id)
            if held is not None:
                raise ValueError(held)
            if new_status not in self.VALID_TRANSITIONS[entry.status]:
                raise ValueError(
                    f"Cannot transition from '{entry.status}' to '{new_status}'"
                )

        entry.status = new_status
        if sale_price is not None:
            entry.sale_price = sale_price
        return self.update(entry, status_note=note)

    def check_deletable(self, entry_id: int) -> None:
        """Raise ValueError with the refusal if a copy may not be deleted."""
        entry = self.get(entry_id)
        if not entry:
            raise ValueError(f"Collection entry {entry_id} not found")
        refusal = self._delete_refusal(entry)
        if refusal is not None:
            raise ValueError(refusal)

    def delete_with_lineage(self, entry_id: int) -> bool:
        """Delete a collection entry and its ingest_lineage rows.

        Raises ValueError with the refusal if the delete rule forbids it.
        """
        self.check_deletable(entry_id)
        return self._erase(entry_id, now_iso())

    def _erase(self, entry_id: int, ts: str) -> bool:
        """Delete a copy the delete rule already allowed, stamping its binder."""
        binder_id = self.get(entry_id).binder_id
        self.conn.execute(
            "DELETE FROM ingest_lineage WHERE collection_id = ?", (entry_id,)
        )
        _release_batch_slot(self.conn, entry_id)
        deleted = self.delete(entry_id)
        touch_containers(self.conn, ts, binders=[binder_id])
        return deleted

    def erase_on_order(self, order_id: int) -> int:
        """Delete an order's copies that are still ``ordered``, and with them any
        deck or cube hold on them (the store drops those with the copy). Received
        copies stay. Returns how many went."""
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM collection WHERE order_id = ? AND status = 'ordered'",
            (order_id,))]
        ts = now_iso()
        for entry_id in ids:
            self._erase(entry_id, ts)
        return len(ids)

    def delete_all_with_lineage(self, ids: List[int]) -> int:
        """Delete every one of these copies, or none. Returns how many.

        Raises ValueError with the first refusal before anything is written.
        """
        for entry_id in ids:
            self.check_deletable(entry_id)
        ts = now_iso()
        for entry_id in ids:
            self.check_deletable(entry_id)
            self._erase(entry_id, ts)
        return len(ids)

    def bulk_delete(self, ids: List[int]) -> Dict[str, List[int]]:
        """Delete multiple collection entries with lineage cleanup.

        Skips each one the delete rule forbids. Returns dict with 'deleted' and
        'skipped' ID lists.
        """
        deleted = []
        skipped = []
        ts = now_iso()
        for entry_id in ids:
            entry = self.get(entry_id)
            if not entry or self._delete_refusal(entry) is not None:
                skipped.append(entry_id)
                continue
            self._erase(entry_id, ts)
            deleted.append(entry_id)
        return {"deleted": deleted, "skipped": skipped}

    def _row_to_entry(self, row: sqlite3.Row) -> CollectionEntry:
        # Handle optional columns that might not exist in older databases
        source_image = None
        try:
            source_image = row["source_image"]
        except (IndexError, KeyError):
            pass

        status = "owned"
        try:
            status = row["status"]
        except (IndexError, KeyError):
            pass

        sale_price = None
        try:
            sale_price = row["sale_price"]
        except (IndexError, KeyError):
            pass

        order_id = None
        try:
            order_id = row["order_id"]
        except (IndexError, KeyError):
            pass

        binder_id = None
        try:
            binder_id = row["binder_id"]
        except (IndexError, KeyError):
            pass

        batch_id = None
        try:
            batch_id = row["batch_id"]
        except (IndexError, KeyError):
            pass

        return CollectionEntry(
            id=row["id"],
            printing_id=row["printing_id"],
            finish=row["finish"],
            condition=row["condition"],
            language=row["language"],
            purchase_price=row["purchase_price"],
            acquired_at=row["acquired_at"],
            source=row["source"],
            source_image=source_image,
            notes=row["notes"],
            tags=row["tags"],
            tradelist=bool(row["tradelist"]),
            alter=bool(row["is_alter"]),
            proxy=bool(row["proxy"]),
            signed=bool(row["signed"]),
            misprint=bool(row["misprint"]),
            status=status,
            sale_price=sale_price,
            order_id=order_id,
            binder_id=binder_id,
            batch_id=batch_id,
        )

    def get_movement_history(self, collection_id: int) -> List[Dict[str, Any]]:
        """Get chronological movement history for a collection entry."""
        cursor = self.conn.execute(
            """SELECT ml.*,
                      fd.name AS from_deck_name, td.name AS to_deck_name,
                      fb.name AS from_binder_name, tb.name AS to_binder_name,
                      fx.name AS from_box_name, tx.name AS to_box_name
               FROM movement_log ml
               LEFT JOIN decks fd ON ml.from_deck_id = fd.id
               LEFT JOIN decks td ON ml.to_deck_id = td.id
               LEFT JOIN binders fb ON ml.from_binder_id = fb.id
               LEFT JOIN binders tb ON ml.to_binder_id = tb.id
               LEFT JOIN boxes fx ON ml.from_box_id = fx.id
               LEFT JOIN boxes tx ON ml.to_box_id = tx.id
               WHERE ml.collection_id = ?
               ORDER BY ml.changed_at, ml.id""",
            (collection_id,),
        )
        return [dict(row) for row in cursor]


class OrderRepository:
    """CRUD operations for orders table."""

    #: What a caller may set on an order; id and created_at are the store's.
    EDITABLE_FIELDS = (
        "order_number", "source", "seller_name", "order_date", "subtotal",
        "shipping", "tax", "total", "shipping_status", "estimated_delivery", "notes",
        "tracking_number", "tracking_url")

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def find(self, order_number: Optional[str], seller_name: Optional[str]) -> Optional[Order]:
        """The stored order with this number and seller: the identity of an order.

        An order with no number matches nothing.
        """
        for order in self.get_by_number(order_number):
            if order.seller_name == seller_name:
                return order
        return None

    def add_batch(self, order_id: int, order: Order) -> int:
        """File a new order's batch, which its copies are grouped under."""
        return BatchRepository(self.conn).create(Batch(
            id=None,
            batch_uuid=str(uuid.uuid4()),
            name=f"Order {order.order_number or '?'} ({order.seller_name or 'Unknown'})",
            batch_type="order",
            order_id=order_id,
        ))

    def batch_id_of(self, order_id: int) -> Optional[int]:
        """The order's batch, or None for an order recorded without one."""
        row = self.conn.execute(
            "SELECT id FROM batches WHERE order_id = ? AND batch_type = 'order' "
            "ORDER BY id LIMIT 1",
            (order_id,),
        ).fetchone()
        return None if row is None else row["id"]

    def create(self, order: Order) -> int:
        """Record a new order and its batch, ready for ``add_card``. Returns its ID."""
        order_id = self.add(order)
        self.add_batch(order_id, order)
        return order_id

    def add(self, order: Order) -> int:
        """Add a new order. Returns the new ID."""
        if order.created_at is None:
            order.created_at = now_iso()
        self._normalize(order)

        cursor = self.conn.execute(
            """
            INSERT INTO orders
            (order_number, source, seller_name, order_date, subtotal,
             shipping, tax, total, shipping_status, estimated_delivery,
             notes, created_at, tracking_number, tracking_url)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order.order_number,
                order.source,
                order.seller_name,
                order.order_date,
                order.subtotal,
                order.shipping,
                order.tax,
                order.total,
                order.shipping_status,
                order.estimated_delivery,
                order.notes,
                order.created_at,
                order.tracking_number,
                order.tracking_url,
            ),
        )
        return cursor.lastrowid

    @staticmethod
    def _normalize(order: Order) -> None:
        """Hold the fields to what they store: ISO dates, a known shipping status.
        Raises ValueError for text that is neither."""
        order.order_date = order_fields.iso_date(order.order_date)
        order.estimated_delivery = order_fields.iso_date(order.estimated_delivery)
        order.shipping_status = order_fields.shipping_status(order.shipping_status)
        order.tracking_number = order.tracking_number or None
        order.tracking_url = order.tracking_url or None

    def get(self, order_id: int) -> Optional[Order]:
        """Get an order by ID."""
        cursor = self.conn.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_order(row)

    def get_by_number(self, order_number: str) -> List[Order]:
        """Get orders by order number (may be multiple sellers per order)."""
        cursor = self.conn.execute(
            "SELECT * FROM orders WHERE order_number = ? ORDER BY seller_name",
            (order_number,),
        )
        return [self._row_to_order(row) for row in cursor]

    def list_all(self, source: Optional[str] = None,
                 order_numbers: Optional[List[str]] = None,
                 pending: bool = False,
                 since: Optional[str] = None) -> List[Dict[str, Any]]:
        """List orders, newest first, with card counts and ordered counts.

        Each filter given narrows the list: ``source``; ``order_numbers`` (any of);
        ``pending`` (copies still on order); ``since`` (an ISO order date, on or after).
        Raises ValueError for a ``since`` that is not an ISO date.
        """
        query = """
            SELECT o.*, COUNT(c.id) as card_count,
                   SUM(CASE WHEN c.status = 'ordered' THEN 1 ELSE 0 END) as ordered_count
            FROM orders o
            LEFT JOIN collection c ON c.order_id = o.id
            WHERE 1=1
        """
        params: list = []
        if source:
            query += " AND o.source = ?"
            params.append(source)
        if order_numbers is not None:
            query += f" AND o.order_number IN ({','.join('?' * len(order_numbers))})"
            params.extend(order_numbers)
        if since:
            query += " AND o.order_date >= ?"
            params.append(date.fromisoformat(since).isoformat())
        query += " GROUP BY o.id"
        if pending:
            query += " HAVING ordered_count > 0"
        query += " ORDER BY o.created_at DESC"

        cursor = self.conn.execute(query, params)
        return [{**row, "seller_url": order_fields.order_link(row["source"], row["order_number"])}
                for row in map(dict, cursor)]

    def get_order_cards(self, order_id: int) -> List[Dict[str, Any]]:
        """Get all collection entries for an order, each priced in its own finish."""
        cursor = self.conn.execute(
            f"""
            SELECT c.*, card.name, card.type_line, card.cmc,
                   COALESCE(NULLIF(card.mana_cost, ''), p.face0_mana_cost, '') AS mana_cost,
                   p.set_code, p.collector_number, p.rarity, p.image_uri, p.layout, s.set_name,
                   {_COPY_ENRICH_COLUMNS}
            FROM collection c
            JOIN printings p ON c.printing_id = p.printing_id
            JOIN cards card ON p.oracle_id = card.oracle_id
            JOIN sets s ON p.set_code = s.set_code
            {_COPY_ENRICH_JOINS}
            WHERE c.order_id = ?
            ORDER BY card.name, c.id
            """,
            (order_id,),
        )
        return [dict(row) for row in cursor]

    def add_card(self, order_id: int, printing_id: str, finish: str,
                 condition: str, purchase_price: Optional[float]) -> int:
        """Add one ``ordered`` copy to an order, and to its batch. Returns the copy's id.

        Checked here rather than by foreign key: a split database enforces none.
        Raises LookupError for an unknown order, ValueError for an unknown printing.
        """
        if self.get(order_id) is None:
            raise LookupError("order not found")
        if PrintingRepository(self.conn).get(printing_id) is None:
            raise ValueError(f"unknown printing_id {printing_id!r}")
        batch_id = self.batch_id_of(order_id)
        copy_id = CollectionRepository(self.conn).add(CollectionEntry(
            id=None, printing_id=printing_id, finish=finish, condition=condition,
            purchase_price=purchase_price, source="order_import", status="ordered",
            order_id=order_id, batch_id=batch_id))
        if batch_id is not None:
            BatchRepository(self.conn).increment_card_count(batch_id, 1)
        return copy_id

    def receive_order(self, order_id: int, card_ids: Optional[List[int]] = None) -> int:
        """Batch flip ordered cards in this order to owned. Returns count.

        If card_ids is provided, only those specific collection entries are received.
        """
        ts = now_iso()
        # Get IDs of cards to update
        if card_ids:
            placeholders = ",".join("?" * len(card_ids))
            cursor = self.conn.execute(
                f"SELECT id FROM collection WHERE order_id = ? AND status = 'ordered' AND id IN ({placeholders})",
                [order_id] + card_ids,
            )
        else:
            cursor = self.conn.execute(
                "SELECT id FROM collection WHERE order_id = ? AND status = 'ordered'",
                (order_id,),
            )
        ids = [row["id"] for row in cursor]
        if not ids:
            return 0

        # Update status
        placeholders = ",".join("?" * len(ids))
        self.conn.execute(
            f"UPDATE collection SET status = 'owned' WHERE id IN ({placeholders})",
            ids,
        )

        # Log status changes
        for cid in ids:
            self.conn.execute(
                "INSERT INTO status_log (collection_id, from_status, to_status, changed_at, note) "
                "VALUES (?, 'ordered', 'owned', ?, 'order received')",
                (cid, ts),
            )

        return len(ids)

    def update(self, order: Order) -> bool:
        """Update an order. Returns True if updated.

        An order that is ``canceled`` lets go of its copies still on order, however
        it came to be canceled."""
        self._normalize(order)
        cursor = self.conn.execute(
            """
            UPDATE orders SET order_number=?, source=?, seller_name=?, order_date=?,
                subtotal=?, shipping=?, tax=?, total=?,
                shipping_status=?, estimated_delivery=?, notes=?,
                tracking_number=?, tracking_url=?
            WHERE id = ?
            """,
            (
                order.order_number, order.source, order.seller_name, order.order_date,
                order.subtotal, order.shipping, order.tax, order.total,
                order.shipping_status, order.estimated_delivery, order.notes,
                order.tracking_number, order.tracking_url, order.id,
            ),
        )
        if cursor.rowcount and order.shipping_status == "canceled":
            CollectionRepository(self.conn).erase_on_order(order.id)
        return cursor.rowcount > 0

    def update_fields(self, order_id: int, changes: Dict[str, Any]) -> bool:
        """Partial update: the EDITABLE_FIELDS present in ``changes`` are written.

        Returns False for an unknown order.
        """
        order = self.get(order_id)
        if order is None:
            return False
        for name in self.EDITABLE_FIELDS:
            if name in changes:
                setattr(order, name, changes[name])
        return self.update(order)

    def delete(self, order_id: int) -> bool:
        """Delete an order none of whose copies is still ``ordered``.

        Copies that have arrived stay in the collection, no longer under an
        order. Returns False for an unknown order; raises ValueError while
        copies are still on their way.
        """
        if self.get(order_id) is None:
            return False
        pending = self.conn.execute(
            "SELECT COUNT(*) FROM collection WHERE order_id = ? AND status = 'ordered'",
            (order_id,),
        ).fetchone()[0]
        if pending:
            noun = "copy" if pending == 1 else "copies"
            raise ValueError(
                f"order {order_id} has {pending} {noun} still ordered; "
                "receive or delete them first")
        for table in ("collection", "batches"):
            self.conn.execute(
                f"UPDATE {table} SET order_id = NULL WHERE order_id = ?", (order_id,))
        self.conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        return True

    def _row_to_order(self, row: sqlite3.Row) -> Order:
        return Order(
            id=row["id"],
            order_number=row["order_number"],
            source=row["source"],
            seller_name=row["seller_name"],
            order_date=row["order_date"],
            subtotal=row["subtotal"],
            shipping=row["shipping"],
            tax=row["tax"],
            total=row["total"],
            shipping_status=row["shipping_status"],
            estimated_delivery=row["estimated_delivery"],
            notes=row["notes"],
            created_at=row["created_at"],
            tracking_number=row["tracking_number"],
            tracking_url=row["tracking_url"],
            seller_url=order_fields.order_link(row["source"], row["order_number"]),
        )


class WishlistRepository:
    """CRUD operations for wishlist table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def add(self, entry: WishlistEntry) -> int:
        """Add a wishlist entry. Returns the new ID."""
        if entry.added_at is None:
            entry.added_at = now_iso()

        cursor = self.conn.execute(
            """
            INSERT INTO wishlist
            (oracle_id, printing_id, max_price, priority, notes, added_at, source, fulfilled_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.oracle_id,
                entry.printing_id,
                entry.max_price,
                entry.priority,
                entry.notes,
                entry.added_at,
                entry.source,
                entry.fulfilled_at,
            ),
        )
        return cursor.lastrowid

    def get(self, entry_id: int) -> Optional[WishlistEntry]:
        """Get a wishlist entry by ID."""
        cursor = self.conn.execute(
            "SELECT * FROM wishlist WHERE id = ?", (entry_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_entry(row)

    def update(self, entry: WishlistEntry) -> bool:
        """Update a wishlist entry. Returns True if updated."""
        if entry.id is None:
            return False
        cursor = self.conn.execute(
            """
            UPDATE wishlist SET
                oracle_id = ?, printing_id = ?, max_price = ?,
                priority = ?, notes = ?, source = ?, fulfilled_at = ?
            WHERE id = ?
            """,
            (
                entry.oracle_id,
                entry.printing_id,
                entry.max_price,
                entry.priority,
                entry.notes,
                entry.source,
                entry.fulfilled_at,
                entry.id,
            ),
        )
        return cursor.rowcount > 0

    def delete(self, entry_id: int) -> bool:
        """Delete a wishlist entry. Returns True if deleted."""
        cursor = self.conn.execute(
            "DELETE FROM wishlist WHERE id = ?", (entry_id,)
        )
        return cursor.rowcount > 0

    def fulfill(self, entry_id: int) -> bool:
        """Mark a wishlist entry as fulfilled."""
        cursor = self.conn.execute(
            "UPDATE wishlist SET fulfilled_at = ? WHERE id = ?",
            (now_iso(), entry_id),
        )
        return cursor.rowcount > 0

    def list_all(
        self,
        fulfilled: Optional[bool] = None,
        oracle_id: Optional[str] = None,
        name: Optional[str] = None,
        limit: Optional[int] = None,
        entry_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """List wishlist entries with card info joined."""
        query = """
            SELECT
                w.id, w.oracle_id, w.printing_id, w.max_price,
                w.priority, w.notes, w.added_at, w.source, w.fulfilled_at,
                card.name, card.type_line, card.mana_cost,
                p.set_code, p.collector_number, p.image_uri,
                -- An entry for any printing takes the card's layout from one that isn't reversible.
                COALESCE(p.layout, (SELECT a.layout FROM printings a WHERE a.oracle_id = w.oracle_id
                                     ORDER BY a.layout = 'reversible_card' LIMIT 1)) AS layout
            FROM wishlist w
            JOIN cards card ON w.oracle_id = card.oracle_id
            LEFT JOIN printings p ON w.printing_id = p.printing_id
            WHERE 1=1
        """
        params = []

        if entry_id is not None:
            query += " AND w.id = ?"
            params.append(entry_id)

        if fulfilled is not None:
            if fulfilled:
                query += " AND w.fulfilled_at IS NOT NULL"
            else:
                query += " AND w.fulfilled_at IS NULL"

        if oracle_id:
            query += " AND w.oracle_id = ?"
            params.append(oracle_id)

        if name:
            query += " AND card.name LIKE ?"
            params.append(f"%{name}%")

        query += " ORDER BY w.priority DESC, w.added_at DESC"

        if limit:
            query += " LIMIT ?"
            params.append(limit)

        cursor = self.conn.execute(query, params)
        return [dict(row) for row in cursor]

    def view(self, entry_id: int) -> Optional[Dict[str, Any]]:
        """One entry as list_all shows it."""
        return next(iter(self.list_all(entry_id=entry_id)), None)

    def count(self, fulfilled: Optional[bool] = None) -> int:
        """Count wishlist entries."""
        if fulfilled is not None:
            if fulfilled:
                cursor = self.conn.execute(
                    "SELECT COUNT(*) FROM wishlist WHERE fulfilled_at IS NOT NULL"
                )
            else:
                cursor = self.conn.execute(
                    "SELECT COUNT(*) FROM wishlist WHERE fulfilled_at IS NULL"
                )
        else:
            cursor = self.conn.execute("SELECT COUNT(*) FROM wishlist")
        return cursor.fetchone()[0]

    def _row_to_entry(self, row: sqlite3.Row) -> WishlistEntry:
        return WishlistEntry(
            id=row["id"],
            oracle_id=row["oracle_id"],
            printing_id=row["printing_id"],
            max_price=row["max_price"],
            priority=row["priority"],
            notes=row["notes"],
            added_at=row["added_at"],
            source=row["source"],
            fulfilled_at=row["fulfilled_at"],
        )


class SealedProductRepository:
    """CRUD operations for sealed_products table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def get(self, uuid: str) -> Optional[SealedProduct]:
        """Get a sealed product by UUID."""
        cursor = self.conn.execute(
            "SELECT * FROM sealed_products WHERE uuid = ?", (uuid,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_product(row)

    def get_by_tcgplayer_id(self, tcgplayer_product_id: str) -> Optional[SealedProduct]:
        """Get a sealed product by TCGPlayer product ID."""
        cursor = self.conn.execute(
            "SELECT * FROM sealed_products WHERE tcgplayer_product_id = ?",
            (tcgplayer_product_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_product(row)

    def search_by_name(self, name: str, limit: int = 20) -> List[SealedProduct]:
        """Search sealed products by name (case-insensitive, each word matched independently)."""
        words = name.split()
        if not words:
            return []
        clauses = ["name LIKE ? COLLATE NOCASE"] * len(words)
        params = [f"%{w}%" for w in words]
        params.append(limit)
        cursor = self.conn.execute(
            f"SELECT * FROM sealed_products WHERE {' AND '.join(clauses)} ORDER BY name LIMIT ?",
            params,
        )
        return [self._row_to_product(row) for row in cursor]

    def list_by_set(self, set_code: str) -> List[SealedProduct]:
        """List all sealed products for a set."""
        cursor = self.conn.execute(
            "SELECT * FROM sealed_products WHERE set_code = ? ORDER BY category, name",
            (set_code,),
        )
        return [self._row_to_product(row) for row in cursor]

    def list_sets_with_products(self) -> List[Dict[str, Any]]:
        """List sets that have sealed products, with counts."""
        cursor = self.conn.execute("""
            SELECT sp.set_code, s.set_name, COUNT(*) as product_count
            FROM sealed_products sp
            LEFT JOIN sets s ON sp.set_code = s.set_code
            GROUP BY sp.set_code
            ORDER BY s.released_at DESC
        """)
        return [dict(row) for row in cursor]

    def count(self) -> int:
        """Get total number of sealed products."""
        return self.conn.execute("SELECT COUNT(*) FROM sealed_products").fetchone()[0]

    def _row_to_product(self, row: sqlite3.Row) -> SealedProduct:
        source = "mtgjson"
        try:
            source = row["source"]
        except (IndexError, KeyError):
            pass

        return SealedProduct(
            uuid=row["uuid"],
            name=row["name"],
            set_code=row["set_code"],
            category=row["category"],
            subtype=row["subtype"],
            tcgplayer_product_id=row["tcgplayer_product_id"],
            card_count=row["card_count"],
            product_size=row["product_size"],
            release_date=row["release_date"],
            purchase_url_tcgplayer=row["purchase_url_tcgplayer"],
            purchase_url_cardkingdom=row["purchase_url_cardkingdom"],
            contents_json=row["contents_json"],
            imported_at=row["imported_at"],
            source=source,
        )


class SealedProductCardRepository:
    """Read-only access to pre-resolved sealed product card contents."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def get_cards_for_product(self, sealed_product_uuid: str) -> List[Dict]:
        """Get resolved card data for a sealed product.

        JOINs through mtgjson_uuid_map → printings → cards to resolve
        each card to its printing_id, name, set_code, etc.
        """
        rows = self.conn.execute("""
            SELECT
                spc.mtgjson_uuid,
                spc.quantity,
                spc.is_foil,
                spc.zone,
                spc.source_type,
                spc.source_name,
                um.set_code,
                um.collector_number,
                p.printing_id,
                p.rarity,
                p.image_uri,
                c.name AS card_name
            FROM sealed_product_cards spc
            LEFT JOIN mtgjson_uuid_map um ON spc.mtgjson_uuid = um.uuid
            LEFT JOIN printings p ON um.set_code = p.set_code
                AND um.collector_number = p.collector_number
            LEFT JOIN cards c ON p.oracle_id = c.oracle_id
            WHERE spc.sealed_product_uuid = ?
        """, (sealed_product_uuid,)).fetchall()

        result = []
        for r in rows:
            result.append({
                "mtgjson_uuid": r["mtgjson_uuid"],
                "quantity": r["quantity"],
                "is_foil": bool(r["is_foil"]),
                "zone": r["zone"],
                "source_type": r["source_type"],
                "source_name": r["source_name"],
                "set_code": r["set_code"],
                "collector_number": r["collector_number"],
                "printing_id": r["printing_id"],
                "rarity": r["rarity"],
                "image_uri": r["image_uri"],
                "name": r["card_name"],
            })
        return result

    def has_cards(self, sealed_product_uuid: str) -> bool:
        """Check if a sealed product has any pre-resolved card contents."""
        row = self.conn.execute(
            "SELECT 1 FROM sealed_product_cards WHERE sealed_product_uuid = ? LIMIT 1",
            (sealed_product_uuid,),
        ).fetchone()
        return row is not None

    def card_count(self, sealed_product_uuid: str) -> int:
        """Get total card count (sum of quantities) for a sealed product."""
        row = self.conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM sealed_product_cards WHERE sealed_product_uuid = ?",
            (sealed_product_uuid,),
        ).fetchone()
        return row[0]


class SealedCollectionRepository:
    """CRUD operations for sealed_collection table."""

    VALID_TRANSITIONS = {
        'owned': {'sold', 'traded', 'gifted', 'listed', 'opened'},
        'listed': {'sold', 'owned'},
        'opened': {'owned'},  # undo a jumpstart crack
    }

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def add(self, entry: SealedCollectionEntry) -> int:
        """Add a sealed product to the collection. Returns the new ID."""
        if entry.added_at is None:
            entry.added_at = now_iso()
        cursor = self.conn.execute(
            """
            INSERT INTO sealed_collection
            (sealed_product_uuid, quantity, condition, purchase_price, purchase_date,
             source, seller_name, notes, status, sale_price, added_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.sealed_product_uuid,
                entry.quantity,
                entry.condition,
                entry.purchase_price,
                entry.purchase_date,
                entry.source,
                entry.seller_name,
                entry.notes,
                entry.status,
                entry.sale_price,
                entry.added_at,
            ),
        )
        return cursor.lastrowid

    def get(self, entry_id: int) -> Optional[SealedCollectionEntry]:
        """Get a sealed collection entry by ID."""
        cursor = self.conn.execute(
            "SELECT * FROM sealed_collection WHERE id = ?", (entry_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_entry(row)

    def update(self, entry: SealedCollectionEntry) -> bool:
        """Update a sealed collection entry. Returns True if updated."""
        if entry.id is None:
            return False
        cursor = self.conn.execute(
            """
            UPDATE sealed_collection SET
                sealed_product_uuid = ?, quantity = ?, condition = ?,
                purchase_price = ?, purchase_date = ?, source = ?,
                seller_name = ?, notes = ?, status = ?, sale_price = ?
            WHERE id = ?
            """,
            (
                entry.sealed_product_uuid,
                entry.quantity,
                entry.condition,
                entry.purchase_price,
                entry.purchase_date,
                entry.source,
                entry.seller_name,
                entry.notes,
                entry.status,
                entry.sale_price,
                entry.id,
            ),
        )
        return cursor.rowcount > 0

    def delete(self, entry_id: int) -> bool:
        """Delete a sealed collection entry. Returns True if deleted."""
        cursor = self.conn.execute(
            "DELETE FROM sealed_collection WHERE id = ?", (entry_id,)
        )
        return cursor.rowcount > 0

    def list_all(
        self,
        set_code: Optional[str] = None,
        category: Optional[str] = None,
        subtype: Optional[str] = None,
        status: Optional[str] = None,
        entry_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """List sealed collection entries with product info and latest prices."""
        query = """
            SELECT
                sc.id, sc.sealed_product_uuid, sc.quantity, sc.condition,
                sc.purchase_price, sc.purchase_date, sc.source, sc.seller_name,
                sc.notes, sc.status, sc.sale_price, sc.added_at,
                sp.name, sp.set_code, sp.category, sp.subtype,
                sp.tcgplayer_product_id, sp.card_count, sp.release_date,
                sp.purchase_url_tcgplayer, sp.purchase_url_cardkingdom,
                sp.contents_json,
                s.set_name,
                lsp.market_price, lsp.low_price, lsp.mid_price, lsp.high_price
            FROM sealed_collection sc
            JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid
            LEFT JOIN sets s ON sp.set_code = s.set_code
            LEFT JOIN latest_sealed_prices lsp ON sp.tcgplayer_product_id = lsp.tcgplayer_product_id
            WHERE 1=1
        """
        params: List[Any] = []

        if entry_id is not None:
            query += " AND sc.id = ?"
            params.append(entry_id)
        if set_code:
            query += " AND sp.set_code = ?"
            params.append(set_code.lower())
        if category:
            query += " AND sp.category = ?"
            params.append(category)
        if subtype:
            query += " AND sp.subtype = ?"
            params.append(subtype)
        if status:
            query += " AND sc.status = ?"
            params.append(status)

        query += " ORDER BY sc.added_at DESC"
        cursor = self.conn.execute(query, params)
        return [dict(row) for row in cursor]

    def dispose(
        self,
        entry_id: int,
        new_status: str,
        sale_price: Optional[float] = None,
        quantity: Optional[int] = None,
    ) -> int:
        """Transition a sealed product to a disposition status.

        Returns the id of the entry now in that status.
        If *quantity* is given and less than the entry's current quantity,
        the entry is split: the original keeps the remainder and a new
        entry is created with the disposed quantity and new status.
        """
        entry = self.get(entry_id)
        if not entry:
            raise ValueError(f"Sealed collection entry {entry_id} not found")

        allowed = self.VALID_TRANSITIONS.get(entry.status)
        if not allowed or new_status not in allowed:
            raise ValueError(
                f"Cannot transition from '{entry.status}' to '{new_status}'"
            )

        if quantity is not None and quantity < entry.quantity:
            if quantity < 1:
                raise ValueError("quantity must be at least 1")
            # Split: decrement original, create new entry with new status
            entry.quantity -= quantity
            self.update(entry)
            split = SealedCollectionEntry(
                id=None,
                sealed_product_uuid=entry.sealed_product_uuid,
                quantity=quantity,
                condition=entry.condition,
                purchase_price=entry.purchase_price,
                purchase_date=entry.purchase_date,
                source=entry.source,
                seller_name=entry.seller_name,
                notes=entry.notes,
                status=new_status,
                sale_price=sale_price,
            )
            return self.add(split)

        entry.status = new_status
        if sale_price is not None:
            entry.sale_price = sale_price
        self.update(entry)
        return entry_id

    def bulk_dispose(
        self,
        entry_ids: List[int],
        new_status: str,
        sale_price: Optional[float] = None,
    ) -> Dict[str, List[int]]:
        """Bulk-transition sealed products to a disposition status.

        Skips entries that are not found or cannot transition to new_status.
        Returns dict with 'disposed' and 'skipped' ID lists.
        """
        disposed = []
        skipped = []
        for entry_id in entry_ids:
            entry = self.get(entry_id)
            if not entry:
                skipped.append(entry_id)
                continue
            allowed = self.VALID_TRANSITIONS.get(entry.status)
            if not allowed or new_status not in allowed:
                skipped.append(entry_id)
                continue
            entry.status = new_status
            if sale_price is not None:
                entry.sale_price = sale_price
            self.update(entry)
            disposed.append(entry_id)
        return {"disposed": disposed, "skipped": skipped}

    ACTIVE_STATUSES = ('owned', 'listed')

    def stats(self) -> Dict[str, Any]:
        """Get sealed collection statistics.

        Totals (entries, quantity, cost, value) only count active
        inventory (owned/listed).  Disposed items are tracked in
        by_status but excluded from headline numbers.
        """
        stats: Dict[str, Any] = {}
        stats["total_entries"] = self.conn.execute(
            "SELECT COUNT(*) FROM sealed_collection"
            " WHERE status IN ('owned', 'listed')"
        ).fetchone()[0]
        stats["total_quantity"] = self.conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM sealed_collection"
            " WHERE status IN ('owned', 'listed')"
        ).fetchone()[0]

        cursor = self.conn.execute(
            "SELECT status, COUNT(*) as cnt, SUM(quantity) as qty FROM sealed_collection GROUP BY status"
        )
        stats["by_status"] = {row["status"]: {"count": row["cnt"], "quantity": row["qty"]} for row in cursor}

        total_cost = self.conn.execute(
            "SELECT COALESCE(SUM(purchase_price * quantity), 0)"
            " FROM sealed_collection"
            " WHERE purchase_price IS NOT NULL"
            " AND status IN ('owned', 'listed')"
        ).fetchone()[0]
        stats["total_cost"] = total_cost

        market_value = self.conn.execute(
            """SELECT COALESCE(SUM(lsp.market_price * sc.quantity), 0)
            FROM sealed_collection sc
            JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid
            LEFT JOIN latest_sealed_prices lsp ON sp.tcgplayer_product_id = lsp.tcgplayer_product_id
            WHERE sc.status IN ('owned', 'listed')"""
        ).fetchone()[0]
        stats["market_value"] = market_value
        stats["gain_loss"] = market_value - total_cost

        return stats

    def _row_to_entry(self, row: sqlite3.Row) -> SealedCollectionEntry:
        return SealedCollectionEntry(
            id=row["id"],
            sealed_product_uuid=row["sealed_product_uuid"],
            quantity=row["quantity"],
            condition=row["condition"],
            purchase_price=row["purchase_price"],
            purchase_date=row["purchase_date"],
            source=row["source"],
            seller_name=row["seller_name"],
            notes=row["notes"],
            status=row["status"],
            sale_price=row["sale_price"],
            added_at=row["added_at"],
        )


def _log_movement(conn, collection_id, from_deck_id, to_deck_id,
                  from_binder_id, to_binder_id, from_zone, to_zone, note=None,
                  from_box_id=None, to_box_id=None):
    """Insert an append-only movement_log entry."""
    conn.execute(
        "INSERT INTO movement_log (collection_id, from_deck_id, to_deck_id, "
        "from_binder_id, to_binder_id, from_zone, to_zone, changed_at, note, "
        "from_box_id, to_box_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (collection_id, from_deck_id, to_deck_id,
         from_binder_id, to_binder_id, from_zone, to_zone, now_iso(), note,
         from_box_id, to_box_id),
    )


#: A copy aliased ``col`` is held while any deck_cards row names it, whatever the
#: deck's state (a copy is in at most one deck: idx_deck_cards_one_deck_per_copy),
#: or while a cube holds it (cube_copies; the store keeps a copy out of a deck and a
#: cube at once).  It is free while owned, in no binder or box and not held; a cube may
#: also hold one still ordered.  No fragment
#: binds anything but _FREE_FOR_DECK_SQL, which is free as one deck sees it, its own
#: hold not counting, and binds that deck's id.
_HOLD_SQL = (
    "SELECT 1 FROM deck_cards dc JOIN decks d ON dc.deck_id = d.id "
    "WHERE dc.collection_id = col.id"
)
def cube_hold_sql(copy_alias: str = "col") -> str:
    """The cube half of the hold rule for a copy under ``copy_alias``: a row exists
    while a cube holds it.  Every query that asks whether a copy is held by a cube
    takes it from here."""
    return f"SELECT 1 FROM cube_copies cc WHERE cc.collection_id = {copy_alias}.id"


_CUBE_HOLD_SQL = cube_hold_sql("col")
#: Appended to a query over ``col`` that wants copies no cube holds.
NOT_CUBE_HELD_SQL = f"NOT EXISTS ({_CUBE_HOLD_SQL})"
_RESERVED_COPY_SQL = f"(EXISTS ({_HOLD_SQL}) OR EXISTS ({_CUBE_HOLD_SQL}))"
_UNBOUND_COPY_SQL = "col.status = 'owned' AND col.binder_id IS NULL AND col.box_id IS NULL"
FREE_COPY_SQL = f"{_UNBOUND_COPY_SQL} AND NOT {_RESERVED_COPY_SQL}"
#: What a cube may take: a free copy, or one that is as free but still on order.
_CUBE_HOLDABLE_SQL = (
    "col.status IN ('owned', 'ordered') AND col.binder_id IS NULL AND col.box_id IS NULL "
    f"AND NOT {_RESERVED_COPY_SQL}"
)
_FREE_FOR_DECK_SQL = (
    f"{_UNBOUND_COPY_SQL} AND NOT EXISTS ({_HOLD_SQL} AND d.id != ?) "
    f"AND NOT EXISTS ({_CUBE_HOLD_SQL})"
)


def _empty_copies() -> Dict[str, list]:
    return {"held": [], "held_on_order": [], "on_order": [], "free": [], "elsewhere": []}


def _short_and_to_buy(qty: int, held: int, supply: int):
    """What a line of ``qty`` with ``held`` copies lacks, and how much of that no copy
    on order or free (``supply`` of them) can fill.  The one rule of Short and To buy."""
    short = max(0, qty - held)
    return short, max(0, short - supply)


def _loose_copy(copy: Dict[str, Any], oracle_id: str, name: str) -> Dict[str, Any]:
    """A held copy that fills no line, as ``not_on_list`` gives it: no ``order_id``."""
    out = {k: v for k, v in copy.items() if k != "order_id"}
    return {**out, "oracle_id": oracle_id, "name": name}


def _sorted_copies(conn: sqlite3.Connection, scope: str, params: tuple, mine, extra):
    """Every owned or ordered copy in ``scope`` (SQL over col, p, cc, cp), sorted by
    card into where it stands for one holder, in one query.  ``mine(row)`` says the
    holder holds the copy; ``extra(row)`` adds to a held copy's facts.

    * ``held``: owned copies the holder holds;
    * ``held_on_order``: ``ordered`` copies the holder holds;
    * ``on_order``: ``ordered`` copies nothing holds;
      each ``ordered`` copy, held or not, has its ``order_id`` (None without one);
    * ``free``: copies the one hold rule (FREE_COPY_SQL) calls free;
    * ``elsewhere``: owned copies another deck or cube holds, or a binder or box.

    Returns ({oracle_id: buckets}, {oracle_id: card name})."""
    rows = conn.execute(
        f"""SELECT col.id AS copy_id, col.printing_id, col.finish, col.status,
                   p.set_code, p.collector_number,
                   col.binder_id, col.box_id, col.order_id, p.oracle_id, cd.name AS card_name,
                   ({FREE_COPY_SQL}) AS is_free,
                   cc.cube_id AS direct_cube, cp.cube_id AS pack_cube,
                   hd.id AS deck_id, hd.name AS deck_name, hdc.zone AS deck_zone,
                   hcu.id AS cube_id, hcu.name AS cube_name,
                   bd.name AS binder_name, bx.name AS box_name
              FROM collection col
              JOIN printings p ON p.printing_id = col.printing_id
              JOIN cards cd ON cd.oracle_id = p.oracle_id
              LEFT JOIN cube_copies cc ON cc.collection_id = col.id
              LEFT JOIN deck_cards hdc ON hdc.collection_id = col.id
              LEFT JOIN decks hd ON hd.id = hdc.deck_id
              LEFT JOIN cube_packs cp ON cp.deck_id = hd.id
              LEFT JOIN cubes hcu ON hcu.id = COALESCE(cc.cube_id, cp.cube_id)
              LEFT JOIN binders bd ON bd.id = col.binder_id
              LEFT JOIN boxes bx ON bx.id = col.box_id
             WHERE col.status IN ('owned', 'ordered') AND ({scope})
             ORDER BY col.id""", params).fetchall()
    by_card: Dict[str, Dict[str, list]] = {}
    names: Dict[str, str] = {}
    for r in rows:
        names[r["oracle_id"]] = r["card_name"]
        bucket = by_card.setdefault(r["oracle_id"], _empty_copies())
        copy = {"copy_id": r["copy_id"], "printing_id": r["printing_id"],
                "finish": r["finish"]}
        printed = {"set_code": r["set_code"], "collector_number": r["collector_number"]}
        held_here = mine(r)
        if held_here and r["status"] == "owned":
            bucket["held"].append({**copy, **extra(r)})
        elif r["status"] == "ordered":
            copy["order_id"] = r["order_id"]
            if held_here:
                bucket["held_on_order"].append({**copy, **extra(r)})
            elif r["deck_id"] is None and r["cube_id"] is None:
                bucket["on_order"].append({**copy, **printed})
        elif r["is_free"]:
            bucket["free"].append({**copy, **printed})
        elif r["cube_id"] is not None or r["deck_id"] is not None \
                or r["binder_id"] is not None or r["box_id"] is not None:
            holder = ({"kind": "deck", "id": r["deck_id"], "name": r["deck_name"],
                       "cube_id": r["cube_id"], "cube_name": r["cube_name"]}
                      if r["deck_id"] is not None
                      else {"kind": "cube", "id": r["cube_id"], "name": r["cube_name"]}
                      if r["cube_id"] is not None
                      else {"kind": "binder", "id": r["binder_id"],
                            "name": r["binder_name"]}
                      if r["binder_id"] is not None
                      else {"kind": "box", "id": r["box_id"], "name": r["box_name"]})
            bucket["elsewhere"].append({**copy, "holder": holder})
    return by_card, names


def _add_display(conn: sqlite3.Connection, lines: List[Dict[str, Any]],
                 not_on_list: List[Dict[str, Any]]) -> None:
    """What the page groups, sorts and pictures a card by, from two set-based reads.

    A line shows its preferred printing; one with none shows its card's most
    recently released non-digital printing (a printing and a set both not
    digital).  A not-on-list copy shows its own printing.  ``type_line``,
    ``mana_cost``, ``cmc`` and ``colors`` are the card's; ``rarity``,
    ``image_uri``, ``set_code``, ``collector_number``, ``layout`` (what the card modal opens on) and ``price`` (TCGplayer's, in the finish the printing or copy
    has) are the printing's."""
    bare = sorted({line["oracle_id"] for line in lines if not line["printing_id"]})
    default = {r["oracle_id"]: r["printing_id"] for r in conn.execute(
        """SELECT oracle_id, printing_id FROM (
               SELECT p.oracle_id, p.printing_id,
                      ROW_NUMBER() OVER (PARTITION BY p.oracle_id
                                         ORDER BY s.released_at DESC, p.printing_id) AS rn
                 FROM printings p JOIN sets s ON s.set_code = p.set_code
                WHERE p.oracle_id IN (SELECT value FROM json_each(?))
                  AND COALESCE(p.digital, 0) = 0 AND s.digital = 0)
            WHERE rn = 1""", (json.dumps(bare),))} if bare else {}
    shown = {line["oracle_id"]: line["printing_id"] or default.get(line["oracle_id"]) for line in lines}
    wanted = sorted({pid for pid in shown.values() if pid}
                    | {c["printing_id"] for c in not_on_list})
    facts = {r["printing_id"]: r for r in conn.execute(
        f"""SELECT p.printing_id, p.rarity, p.image_uri, p.set_code,
                  p.collector_number, p.layout, ({PRINTING_IS_FOIL}) AS is_foil,
                  _n.price AS normal_price, _f.price AS foil_price
             FROM printings p
             LEFT JOIN latest_prices _n ON _n.set_code = p.set_code
              AND _n.collector_number = p.collector_number
              AND _n.source = 'tcgplayer' AND _n.price_type = 'normal'
             LEFT JOIN latest_prices _f ON _f.set_code = p.set_code
              AND _f.collector_number = p.collector_number
              AND _f.source = 'tcgplayer' AND _f.price_type = 'foil'
            WHERE p.printing_id IN (SELECT value FROM json_each(?))""",
        (json.dumps(wanted),))} if wanted else {}
    oracle_ids = sorted({x["oracle_id"] for x in lines} | {c["oracle_id"] for c in not_on_list})
    cards = {r["oracle_id"]: r for r in conn.execute(
        """SELECT oracle_id, type_line, mana_cost, cmc, colors FROM cards
            WHERE oracle_id IN (SELECT value FROM json_each(?))""",
        (json.dumps(oracle_ids),))}

    def display(oracle_id, printing_id, foil=None):
        card = cards[oracle_id]
        out = {"type_line": card["type_line"], "mana_cost": card["mana_cost"],
               "cmc": card["cmc"], "colors": parse_json_array(card["colors"]),
               "rarity": None, "image_uri": None, "price": None,
               "set_code": None, "collector_number": None, "layout": None}
        # A card with no non-digital printing has no printing to show: its
        # printing fields are absent, which the page draws as no image and no price.
        r = facts.get(printing_id)
        if r is not None:
            is_foil = r["is_foil"] if foil is None else foil
            out.update(rarity=r["rarity"], image_uri=r["image_uri"], set_code=r["set_code"],
                       collector_number=r["collector_number"], layout=r["layout"],
                       price=r["foil_price" if is_foil else "normal_price"])
        return out

    for line in lines:
        line.update(display(line["oracle_id"], shown[line["oracle_id"]]))
    for c in not_on_list:
        c.update(display(c["oracle_id"], c["printing_id"], c["finish"] in ("foil", "etched")))


class LineMoveInvalid(ValueError):
    """A line move whose request is wrong whatever the deck holds."""


def line_move_problem(printing_id, from_zone, zone, not_on_list) -> Optional[str]:
    """What is wrong with the arguments naming a deck line and its new zone, or None."""
    if not isinstance(printing_id, str) or not printing_id:
        return "printing_id is required"
    zones = ("mainboard", "sideboard", "commander")
    if from_zone not in zones or zone not in zones:
        return "from_zone and zone must each be mainboard, sideboard or commander"
    if from_zone == zone:
        return "zone must differ from from_zone"
    if not isinstance(not_on_list, bool):
        return "not_on_list must be true or false"
    return None


def _fill_planned_rows(rows, owned, ordered) -> Dict[int, int]:
    """Which planned row each of one card's copies in a zone fills: {copy_id: row id}.

    ``owned`` (those on the list) fill before ``ordered``.  Within each, a copy
    first fills the row of its own printing, then leftovers any row with room.
    Rows and copies are taken by printing id, then copy id; finish plays no part.
    """
    rows = sorted(rows, key=lambda r: r["printing_id"])
    room = {r["id"]: r["quantity"] for r in rows}
    fills: Dict[int, int] = {}
    for group in (owned, ordered):
        group = sorted(group, key=lambda c: (c["printing_id"], c["copy_id"]))
        for own_printing in (True, False):
            for copy in group:
                if copy["copy_id"] in fills:
                    continue
                for row in rows:
                    if room[row["id"]] and (not own_printing
                                            or row["printing_id"] == copy["printing_id"]):
                        room[row["id"]] -= 1
                        fills[copy["copy_id"]] = row["id"]
                        break
    return fills


class DeckRepository:
    """CRUD operations for decks table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def add(self, deck: Deck) -> int:
        ts = now_iso()
        is_precon = 1 if (deck.is_precon or deck.origin_set_code) else 0
        cursor = self.conn.execute(
            """INSERT INTO decks (name, description, format, is_precon,
               sleeve_color, deck_box, storage_location,
               origin_set_code, origin_theme, origin_variation,
               state_id, commander_oracle_id, commander_printing_id,
               plan, sub_plans, deck_group, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (deck.name, deck.description, deck.format, is_precon,
             deck.sleeve_color, deck.deck_box, deck.storage_location,
             deck.origin_set_code, deck.origin_theme, deck.origin_variation,
             deck.state_id, deck.commander_oracle_id,
             deck.commander_printing_id, deck.plan, deck.sub_plans,
             deck.deck_group, ts, ts),
        )
        return cursor.lastrowid

    def holder_of(self, copy_id: int) -> Optional[Dict[str, Any]]:
        """The deck (id, name) that holds a copy, whatever its state, or None."""
        row = self.conn.execute(
            "SELECT d.id, d.name FROM deck_cards dc JOIN decks d ON dc.deck_id = d.id "
            "WHERE dc.collection_id = ? ORDER BY dc.id LIMIT 1",
            (copy_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def cube_holder_of(self, copy_id: int) -> Optional[Dict[str, Any]]:
        """The cube (id, name) that holds a copy, or None."""
        row = self.conn.execute(
            "SELECT cu.id, cu.name FROM cube_copies cc JOIN cubes cu ON cu.id = cc.cube_id "
            "WHERE cc.collection_id = ?", (copy_id,)).fetchone()
        return None if row is None else dict(row)

    @staticmethod
    def copy_ids_sql(deck_id: str) -> str:
        """SELECT of the copies the deck `deck_id` (a SQL expression) holds."""
        return f"SELECT collection_id FROM deck_cards WHERE deck_id = {deck_id}"

    def _total_value_sql(self) -> str:
        """The `total_value` column of a query over decks aliased `d`."""
        return value_sql(self.conn, self.copy_ids_sql("d.id"))

    def get(self, deck_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            f"""SELECT d.*, ds.name AS state,
                      (SELECT cp.cube_id FROM cube_packs cp WHERE cp.deck_id = d.id) AS cube_id,
                      (SELECT cu.name FROM cube_packs cp JOIN cubes cu ON cu.id = cp.cube_id
                        WHERE cp.deck_id = d.id) AS cube_name,
                      (SELECT g.id FROM deck_groups g WHERE g.name = d.deck_group) AS deck_group_id,
                      (SELECT dp.draft_id FROM draft_players dp WHERE dp.deck_id = d.id) AS draft_id,
                      (SELECT COALESCE(g.name, dr.name) FROM draft_players dp
                         JOIN drafts dr ON dr.id = dp.draft_id
                         LEFT JOIN deck_groups g ON g.id = dr.group_id
                        WHERE dp.deck_id = d.id) AS draft_name,
                      (SELECT dr.group_id FROM draft_players dp JOIN drafts dr ON dr.id = dp.draft_id
                        WHERE dp.deck_id = d.id) AS draft_group_id,
                      (SELECT COUNT(*) FROM deck_cards dc WHERE dc.deck_id = d.id) as card_count,
                      {self._total_value_sql()} as total_value,
                      (SELECT COALESCE(SUM(e.quantity), 0)
                       FROM deck_expected_cards e WHERE e.deck_id = d.id) as expected_card_count
               FROM decks d
               JOIN deck_states ds ON d.state_id = ds.id
               WHERE d.id = ?""",
            (deck_id,),
        ).fetchone()
        return dict(row) if row else None

    def update(self, deck_id: int, data: Dict[str, Any]) -> bool:
        fields = []
        params = []
        allowed = ("name", "description", "format", "is_precon",
                    "sleeve_color", "deck_box", "storage_location",
                    "origin_set_code", "origin_theme", "origin_variation",
                    "state_id",
                    "commander_oracle_id", "commander_printing_id",
                    "plan", "sub_plans", "deck_group")
        if data.get("deck_group") is not None:
            DeckGroupRepository(self.conn).require(data["deck_group"])
        for key in allowed:
            if key in data:
                fields.append(f"{key} = ?")
                val = data[key]
                if key == "is_precon":
                    val = 1 if val else 0
                params.append(val)
        # Auto-set is_precon when origin_set_code is provided
        if "origin_set_code" in data and data["origin_set_code"]:
            if "is_precon" not in data:
                fields.append("is_precon = ?")
                params.append(1)
        if not fields:
            return False
        fields.append("updated_at = ?")
        params.append(now_iso())
        params.append(deck_id)
        cursor = self.conn.execute(
            f"UPDATE decks SET {', '.join(fields)} WHERE id = ?", params
        )
        return cursor.rowcount > 0

    def record_commander(self, deck_id: int) -> None:
        """Record a commander deck's commander when its lists settle which card it is.

        The card is the one in the deck's commander zone or, with that zone
        empty, the one its stored precon list names, and the deck must hold it.
        A commander already recorded is kept; two or more named cards (partners,
        or precon lists that disagree) record nothing.
        """
        deck = self.conn.execute(
            "SELECT name, format, state_id, origin_set_code, origin_theme, "
            "commander_oracle_id, commander_printing_id FROM decks WHERE id = ?",
            (deck_id,),
        ).fetchone()
        if (deck is None or deck["format"] != "commander"
                or deck["commander_oracle_id"] or deck["commander_printing_id"]):
            return
        # What the deck holds, as its lines show it: a constructed deck's copies,
        # any other deck's expected cards and copies.
        sql = ("SELECT p.oracle_id, p.printing_id, dc.zone FROM deck_cards dc "
               "JOIN collection c ON c.id = dc.collection_id "
               "JOIN printings p ON p.printing_id = dc.printing_id WHERE dc.deck_id = ?")
        params = [deck_id]
        if deck["state_id"] != DECK_STATE_CONSTRUCTED:
            sql += (" UNION ALL SELECT p.oracle_id, p.printing_id, e.zone "
                    "FROM deck_expected_cards e "
                    "JOIN printings p ON p.printing_id = e.printing_id WHERE e.deck_id = ?")
            params.append(deck_id)
        held = self.conn.execute(sql, params).fetchall()
        named = {r["oracle_id"] for r in held if r["zone"] == "commander"}
        listed = set()
        if not named:
            precon = self._precon_commanders(deck)
            named = {oracle_id for oracle_id, _ in precon}
            listed = {printing_id for _, printing_id in precon}
        if len(named) != 1:
            return
        oracle_id = named.pop()
        printings = [
            (r["zone"] != "commander", r["printing_id"] not in listed, r["printing_id"])
            for r in held if r["oracle_id"] == oracle_id
        ]
        if printings:
            self.conn.execute(
                "UPDATE decks SET commander_oracle_id = ?, commander_printing_id = ? "
                "WHERE id = ?", (oracle_id, min(printings)[2], deck_id))

    def _precon_commanders(self, deck: sqlite3.Row) -> set:
        """(oracle_id, printing_id) of each commander the deck's stored precon
        lists name: the list it was imported from, else those of its name.  A
        card the catalogue cannot resolve is (None, None)."""
        if deck["origin_set_code"] and deck["origin_theme"]:
            rows = self.conn.execute(
                "SELECT deck_data FROM mtgjson_decks WHERE set_code = ? AND base_name = ?",
                (deck["origin_set_code"].lower(), deck["origin_theme"]),
            ).fetchall()
        else:
            # A deck's name and a list's differ in punctuation, a leading "The"
            # and a parenthesised set or game name ("The Hosts of Mordor",
            # "Turtle Power!", "Limit Break (FINAL FANTASY VII)").
            def key(name):
                return re.sub(r"^the\s+|\([^)]*\)|\W", "", name.casefold())

            wanted = key(deck["name"])
            rows = [
                r for r in self.conn.execute(
                    "SELECT name, deck_data FROM mtgjson_decks WHERE type LIKE '%commander%'")
                if key(r["name"]) == wanted
            ]
        found = set()
        for row in rows:
            for entry in json.loads(row["deck_data"]).get("commander", []):
                card = self.conn.execute(
                    "SELECT p.oracle_id, p.printing_id FROM mtgjson_uuid_map m "
                    "JOIN printings p ON p.set_code = m.set_code "
                    "AND p.collector_number = m.collector_number WHERE m.uuid = ?",
                    (entry["uuid"],),
                ).fetchone()
                found.add((None, None) if card is None else tuple(card))
        return found

    def release(self, deck_id: int) -> int:
        """Return a deck's physical copies to the collection; the deck stays.

        A constructed deck holds no copies afterwards, so it goes back to
        ready.  Returns the number of copies released.
        """
        rows = self.conn.execute(
            "SELECT collection_id, zone FROM deck_cards WHERE deck_id = ? AND collection_id IS NOT NULL",
            (deck_id,),
        ).fetchall()
        for row in rows:
            _log_movement(self.conn, row["collection_id"], deck_id, None,
                          None, None, row["zone"], None, note="deck released")
        self.conn.execute(
            "DELETE FROM deck_cards WHERE deck_id = ? AND collection_id IS NOT NULL",
            (deck_id,),
        )
        ts = now_iso()
        self.conn.execute(
            "UPDATE decks SET state_id = ?, updated_at = ? WHERE id = ? AND state_id = ?",
            (DECK_STATE_READY, ts, deck_id, DECK_STATE_CONSTRUCTED),
        )
        if rows:
            touch_containers(self.conn, ts, decks=[deck_id])
        return len(rows)

    def delete(self, deck_id: int) -> bool:
        # Log movements before deleting deck_cards rows
        rows = self.conn.execute(
            "SELECT collection_id, zone FROM deck_cards WHERE deck_id = ? AND collection_id IS NOT NULL",
            (deck_id,),
        ).fetchall()
        for row in rows:
            _log_movement(self.conn, row["collection_id"], deck_id, None,
                          None, None, row["zone"], None, note="deck deleted")
        # Explicitly delete deck_cards (don't rely on CASCADE needing PRAGMA foreign_keys)
        self.conn.execute("DELETE FROM deck_cards WHERE deck_id = ?", (deck_id,))
        # movement_log keeps its rows (the note says the deck was deleted) but
        # may not point at a deck that no longer exists.
        self.conn.execute("UPDATE movement_log SET from_deck_id = NULL WHERE from_deck_id = ?", (deck_id,))
        self.conn.execute("UPDATE movement_log SET to_deck_id = NULL WHERE to_deck_id = ?", (deck_id,))
        # An ingest batch outlives the deck it filed into; its reference has no cascade.
        self.conn.execute("UPDATE batches SET deck_id = NULL WHERE deck_id = ?", (deck_id,))
        cursor = self.conn.execute("DELETE FROM decks WHERE id = ?", (deck_id,))
        return cursor.rowcount > 0

    def list_all(self, q: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every deck by name, or those ``q`` matches (db/container_search.py)."""
        cursor = self.conn.execute(
            f"""SELECT d.*, ds.name AS state,
                      (SELECT cp.cube_id FROM cube_packs cp WHERE cp.deck_id = d.id) AS cube_id,
                      (SELECT cu.name FROM cube_packs cp JOIN cubes cu ON cu.id = cp.cube_id
                        WHERE cp.deck_id = d.id) AS cube_name,
                      (SELECT g.id FROM deck_groups g WHERE g.name = d.deck_group) AS deck_group_id,
                      (SELECT dp.draft_id FROM draft_players dp WHERE dp.deck_id = d.id) AS draft_id,
                      (SELECT COUNT(*) FROM deck_cards dc WHERE dc.deck_id = d.id) as card_count,
                      {self._total_value_sql()} as total_value,
                      (CASE WHEN d.state_id = 3
                            THEN (SELECT GROUP_CONCAT(color || ':' || cnt)
                                  FROM (SELECT je.value AS color, COUNT(*) AS cnt
                                        FROM deck_cards dc3
                                        JOIN printings p ON dc3.printing_id = p.printing_id
                                        JOIN cards card ON p.oracle_id = card.oracle_id,
                                             json_each(card.colors) je
                                        WHERE dc3.deck_id = d.id
                                        GROUP BY je.value
                                        ORDER BY cnt DESC))
                            ELSE (SELECT GROUP_CONCAT(color || ':' || cnt)
                                  FROM (SELECT je.value AS color, COUNT(*) AS cnt
                                        FROM deck_expected_cards e3
                                        JOIN printings p ON e3.printing_id = p.printing_id
                                        JOIN cards card ON p.oracle_id = card.oracle_id,
                                             json_each(card.colors) je
                                        WHERE e3.deck_id = d.id
                                        GROUP BY je.value
                                        ORDER BY cnt DESC))
                       END) as deck_colors,
                      (SELECT COALESCE(SUM(e.quantity), 0)
                       FROM deck_expected_cards e WHERE e.deck_id = d.id) as expected_card_count
               FROM decks d
               JOIN deck_states ds ON d.state_id = ds.id
               ORDER BY d.name"""
        )
        return search(DECKS, sort_by_name([dict(row) for row in cursor]), q)

    def find_by_origin(self, origin_set_code: str, origin_theme: str,
                       origin_variation: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Find a deck by its origin metadata (set code + theme + optional variation)."""
        if origin_variation is not None:
            row = self.conn.execute(
                f"""SELECT d.*, ds.name AS state,
                          (SELECT COUNT(*) FROM deck_cards dc WHERE dc.deck_id = d.id) as card_count,
                          {self._total_value_sql()} as total_value
                   FROM decks d
                   JOIN deck_states ds ON d.state_id = ds.id
                   WHERE d.origin_set_code = ? AND d.origin_theme = ? AND d.origin_variation = ?
                   LIMIT 1""",
                (origin_set_code, origin_theme, origin_variation),
            ).fetchone()
        else:
            row = self.conn.execute(
                f"""SELECT d.*, ds.name AS state,
                          (SELECT COUNT(*) FROM deck_cards dc WHERE dc.deck_id = d.id) as card_count,
                          {self._total_value_sql()} as total_value
                   FROM decks d
                   JOIN deck_states ds ON d.state_id = ds.id
                   WHERE d.origin_set_code = ? AND d.origin_theme = ?
                   LIMIT 1""",
                (origin_set_code, origin_theme),
            ).fetchone()
        return dict(row) if row else None

    def get_cards(self, deck_id: int, zone: Optional[str] = None) -> List[Dict[str, Any]]:
        # A constructed deck holds physical copies, so it prices each one in
        # the finish that copy was recorded in -- the same rule
        # /api/collection uses, which is why the two pages agree.  A row whose
        # collection entry is gone has a NULL finish and prices as nonfoil.
        query = f"""
            SELECT c.id, dc.printing_id, c.finish, c.condition, c.status, c.language,
                   c.purchase_price, c.acquired_at, dc.zone AS deck_zone,
                   dc.quantity,
                   p.set_code, p.collector_number, p.rarity, p.artist,
                   p.image_uri, p.frame_effects, p.border_color, p.full_art,
                   p.promo, p.promo_types, p.finishes,
                   card.name, card.type_line, card.mana_cost, card.cmc,
                   card.colors, card.color_identity, p.oracle_id,
                   card.oracle_text, card.keywords, p.power, p.toughness,
                   p.layout,
                   s.set_name,
                   {_COPY_ENRICH_COLUMNS}
            FROM deck_cards dc
            JOIN printings p ON dc.printing_id = p.printing_id
            JOIN cards card ON p.oracle_id = card.oracle_id
            JOIN sets s ON p.set_code = s.set_code
            LEFT JOIN collection c ON dc.collection_id = c.id
            {_COPY_ENRICH_JOINS}
            WHERE dc.deck_id = ?
        """
        params: list = [deck_id]
        if zone:
            query += " AND dc.zone = ?"
            params.append(zone)
        query += " ORDER BY card.name"
        return [dict(row) for row in self.conn.execute(query, params)]

    def adjust_card_quantity(self, deck_id: int, printing_id: str,
                             zone: str, delta: int) -> Dict[str, Any]:
        """Adjust the quantity of a card in a deck by +1 or -1.

        Works for all deck states:
        - Idea/ready: adjusts quantity in deck_expected_cards.
        - Constructed: adds/removes a physical collection entry in deck_cards.

        Returns {ok, new_qty} or raises ValueError.
        """
        if delta not in (1, -1):
            raise ValueError("delta must be +1 or -1")
        row = self.conn.execute(
            "SELECT state_id FROM decks WHERE id = ?", (deck_id,)
        ).fetchone()
        if not row:
            raise ValueError("Deck not found")
        state_id = row["state_id"]

        if state_id != DECK_STATE_CONSTRUCTED:
            # Idea/ready: adjust quantity in deck_expected_cards
            row = self._plan_line(deck_id, printing_id, zone)
            if delta == 1:
                if row:
                    new_qty = row["quantity"] + 1
                    self.conn.execute(
                        "UPDATE deck_expected_cards SET quantity = ? WHERE id = ?",
                        (new_qty, row["id"]),
                    )
                else:
                    self.conn.execute(
                        "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity) "
                        "VALUES (?, ?, ?, 1)",
                        (deck_id, printing_id, zone),
                    )
                    new_qty = 1
                if zone == "commander":
                    self.record_commander(deck_id)
            else:  # delta == -1
                if not row or row["quantity"] <= 0:
                    raise ValueError("Card not in deck")
                new_qty = row["quantity"] - 1
                if new_qty <= 0:
                    self.conn.execute(
                        "DELETE FROM deck_expected_cards WHERE id = ?",
                        (row["id"],),
                    )
                else:
                    self.conn.execute(
                        "UPDATE deck_expected_cards SET quantity = ? WHERE id = ?",
                        (new_qty, row["id"]),
                    )
            total = self.conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) FROM deck_expected_cards "
                "WHERE deck_id = ? AND printing_id = ? AND zone = ?",
                (deck_id, printing_id, zone)).fetchone()[0]
            return {"ok": True, "new_qty": total}

        else:
            # Constructed: add/remove physical collection entries
            if delta == -1:
                # Remove one deck_cards row for this printing_id
                row = self.conn.execute(
                    "SELECT dc.id, dc.collection_id, dc.zone FROM deck_cards dc "
                    "WHERE dc.deck_id = ? AND dc.printing_id = ? AND dc.zone = ? "
                    "LIMIT 1",
                    (deck_id, printing_id, zone),
                ).fetchone()
                if not row:
                    raise ValueError("Card not in deck")
                self.conn.execute("DELETE FROM deck_cards WHERE id = ?", (row["id"],))
                if row["collection_id"]:
                    _log_movement(self.conn, row["collection_id"],
                                  from_deck_id=deck_id, to_deck_id=None,
                                  from_binder_id=None, to_binder_id=None,
                                  from_zone=row["zone"], to_zone=None,
                                  note="quantity adjust -1")
                touch_containers(self.conn, now_iso(), decks=[deck_id])
                remaining = self.conn.execute(
                    "SELECT COUNT(*) as cnt FROM deck_cards "
                    "WHERE deck_id = ? AND printing_id = ? AND zone = ?",
                    (deck_id, printing_id, zone),
                ).fetchone()["cnt"]
                return {"ok": True, "new_qty": remaining}

            else:  # delta == +1
                # Find an unassigned owned copy (same oracle_id, not in a constructed deck or binder)
                oracle_id = self.conn.execute(
                    "SELECT oracle_id FROM printings WHERE printing_id = ?",
                    (printing_id,),
                ).fetchone()
                if not oracle_id:
                    raise ValueError("Unknown printing")
                oracle_id = oracle_id["oracle_id"]
                candidate = self._free_copy(oracle_id, printing_id)
                if not candidate:
                    raise ValueError("No unassigned copy available")
                self.add_cards(deck_id, [candidate["id"]], zone=zone)
                current = self.conn.execute(
                    "SELECT COUNT(*) as cnt FROM deck_cards "
                    "WHERE deck_id = ? AND printing_id = ? AND zone = ?",
                    (deck_id, printing_id, zone),
                ).fetchone()["cnt"]
                return {"ok": True, "new_qty": current}

    def get_cards_for_state(self, deck_id: int, zone: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return cards for a deck, branching on state.

        Idea/ready decks read from deck_expected_cards.
        Constructed decks read from deck_cards (physical assignments).
        """
        row = self.conn.execute(
            "SELECT state_id FROM decks WHERE id = ?", (deck_id,)
        ).fetchone()
        if not row or row["state_id"] == DECK_STATE_CONSTRUCTED:
            return self.get_cards(deck_id, zone=zone)

        # An expected card carries the finish from deck_expected_cards.finish,
        # which is sourced from MTGJSON's isFoil at import time.
        query = f"""
            SELECT NULL as id, e.printing_id, e.finish as finish,
                   NULL as condition, NULL as status, NULL as language,
                   NULL as purchase_price, NULL as acquired_at,
                   e.zone AS deck_zone, e.quantity,
                   p.set_code, p.collector_number, p.rarity, p.artist,
                   p.image_uri, p.frame_effects, p.border_color, p.full_art,
                   p.promo, p.promo_types, p.finishes,
                   card.name, card.type_line, card.mana_cost, card.cmc,
                   card.colors, card.color_identity, p.oracle_id,
                   card.oracle_text, card.keywords, p.power, p.toughness,
                   p.layout,
                   s.set_name,
                   {_PRINTING_ENRICH_COLUMNS}
            FROM deck_expected_cards e
            JOIN printings p ON e.printing_id = p.printing_id
            JOIN cards card ON p.oracle_id = card.oracle_id
            JOIN sets s ON p.set_code = s.set_code
            {_PRINTING_ENRICH_JOINS}
            WHERE e.deck_id = ?
        """
        params: list = [deck_id]
        if zone:
            query += " AND e.zone = ?"
            params.append(zone)
        query += " ORDER BY card.name"
        return [dict(row) for row in self.conn.execute(query, params)]

    def _resolve_finish(self, printing_id: str, supplied: Optional[str]) -> str:
        """Return the finish to store for a printing.

        When supplied is given, validate it against the printing's finishes and
        return it (a supplied value from MTGJSON is authoritative).  When None,
        derive: nonfoil if offered, otherwise the single available finish.
        Raises ValueError on empty finishes or a supplied finish the printing
        does not offer.
        """
        row = self.conn.execute(
            "SELECT finishes FROM printings WHERE printing_id = ?", (printing_id,)
        ).fetchone()
        finishes = json.loads(row["finishes"]) if row and row["finishes"] else []
        if not finishes:
            raise ValueError(
                f"printing {printing_id!r} has empty finishes — data defect"
            )
        if supplied is not None:
            if supplied not in finishes:
                raise ValueError(
                    f"finish {supplied!r} is not offered by printing {printing_id!r}; "
                    f"available: {finishes}"
                )
            return supplied
        return "nonfoil" if "nonfoil" in finishes else finishes[0]

    def refuse_draft(self, deck_id: int, why: str) -> None:
        """A draft's deck is cards of a cube: nothing records or takes copies for it."""
        if self.conn.execute("SELECT 1 FROM draft_players WHERE deck_id = ?", (deck_id,)).fetchone():
            raise ValueError(f"This deck is from a draft, so {why}.")

    def _plan_line(self, deck_id: int, printing_id: str, zone: str) -> Optional[sqlite3.Row]:
        """The (id, quantity) of the zone's first line of a printing, whatever its finish."""
        return self.conn.execute(
            "SELECT id, quantity FROM deck_expected_cards "
            "WHERE deck_id = ? AND printing_id = ? AND zone = ? ORDER BY id LIMIT 1",
            (deck_id, printing_id, zone)).fetchone()

    def plan_more(self, deck_id: int, printing_id: str, zone: str, quantity: int,
                  finish: Optional[str]) -> None:
        """Plan ``quantity`` more of a printing in a zone: on its line there if it has
        one, in that line's finish, else on a new one in ``finish``."""
        line = self._plan_line(deck_id, printing_id, zone)
        if line:
            self.conn.execute("UPDATE deck_expected_cards SET quantity = quantity + ? WHERE id = ?",
                              (quantity, line["id"]))
        else:
            self.conn.execute(
                "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, finish) "
                "VALUES (?, ?, ?, ?, ?)", (deck_id, printing_id, zone, quantity, finish))

    def add_expected_cards(self, deck_id: int, printing_ids: List[str],
                           zone: str = "mainboard",
                           finish: Optional[str] = None) -> int:
        """Add cards to an idea/ready deck's expected list."""
        count = 0
        for pid in printing_ids:
            resolved = self._resolve_finish(pid, finish)
            if not self._plan_line(deck_id, pid, zone):
                self.plan_more(deck_id, pid, zone, 1, resolved)
                count += 1
        if zone == "commander":
            self.record_commander(deck_id)
        return count

    def add_card_by_name(self, deck_id: int, text: str) -> Dict[str, Any]:
        """Put one more of a named card in a deck's mainboard.

        ``text`` is a card name, or a set code and collector number. A constructed
        deck takes a free copy of the card, the named printing first, and raises its
        plan, if it has one, to cover it. With no free copy the card is planned one
        past the more of what the deck plans and holds; a deck with no plan yet plans what it
        holds too, so no other card turns "not on list". Any other deck plans one
        more. ``to_buy`` says no copy was taken and one is to be bought. Raises
        ValueError, having written nothing, when the deck is unknown or the text
        names no card or several.
        """
        # A write that changes nothing: it takes the write lock, so the copy
        # chosen below cannot be taken meanwhile.
        self.conn.execute("UPDATE decks SET id = id WHERE 0")
        deck = self.conn.execute(
            "SELECT state_id FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if deck is None:
            raise ValueError("Deck not found")
        oracle_id, name, printing_id = self._named_card(text)
        constructed = deck["state_id"] == DECK_STATE_CONSTRUCTED
        has_plan = self.has_plan(deck_id)
        preferred = printing_id or self._planned_printing(deck_id, oracle_id)
        added = {"name": name, "copy_id": None, "to_buy": False}
        copy = self._free_copy(oracle_id, preferred) if constructed else None
        if copy:
            self.add_cards(deck_id, [copy["id"]])
            added["copy_id"] = copy["id"]
            if not has_plan:
                return added
        elif constructed and not has_plan:
            self.conn.execute(
                "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, finish) "
                "SELECT dc.deck_id, dc.printing_id, dc.zone, COUNT(*), MAX(col.finish) "
                "FROM deck_cards dc JOIN collection col ON col.id = dc.collection_id "
                "WHERE dc.deck_id = ? AND dc.printing_id NOT IN ("
                "  SELECT p.printing_id FROM deck_expected_cards e "
                "  JOIN printings ep ON ep.printing_id = e.printing_id "
                "  JOIN printings p ON p.oracle_id = ep.oracle_id WHERE e.deck_id = dc.deck_id) "
                "GROUP BY dc.printing_id, dc.zone", (deck_id,))

        planned = self.conn.execute(
            "SELECT COALESCE(SUM(e.quantity), 0) FROM deck_expected_cards e "
            "JOIN printings p ON p.printing_id = e.printing_id "
            "WHERE e.deck_id = ? AND e.zone = 'mainboard' AND p.oracle_id = ?",
            (deck_id, oracle_id)).fetchone()[0]
        if constructed:
            held = self.conn.execute(
                "SELECT COUNT(*) FROM deck_cards dc "
                "JOIN printings p ON p.printing_id = dc.printing_id "
                "WHERE dc.deck_id = ? AND dc.zone = 'mainboard' AND p.oracle_id = ?",
                (deck_id, oracle_id)).fetchone()[0]
            # A copy taken lists only itself, not older copies already past the line.
            more = int(held > planned) if copy else max(planned, held) + 1 - planned
        else:
            more = 1
        if more:
            printing = (printing_id or self._planned_printing(deck_id, oracle_id)
                        or (copy and copy["printing_id"]) or self._usual_printing(oracle_id))
            finish = copy["finish"] if copy else self._resolve_finish(printing, None)
            self.plan_more(deck_id, printing, "mainboard", more, finish)
        if constructed:
            added["to_buy"] = not copy
        else:
            added["to_buy"] = any(
                line["counts"]["to_buy"] > 0 for line in self.plan_status(deck_id)["lines"]
                if line["oracle_id"] == oracle_id and line["zone"] == "mainboard")
        return added

    def _free_copy(self, oracle_id: str, printing_id: Optional[str]) -> Optional[sqlite3.Row]:
        """The free copy of a card to take: of ``printing_id`` first, else the oldest."""
        return self.conn.execute(
            "SELECT col.id, col.printing_id, col.finish FROM collection col "
            "JOIN printings p ON p.printing_id = col.printing_id "
            f"WHERE p.oracle_id = ? AND {FREE_COPY_SQL} "
            "ORDER BY col.printing_id IS NOT ?, col.id LIMIT 1",
            (oracle_id, printing_id)).fetchone()

    def _planned_printing(self, deck_id: int, oracle_id: str) -> Optional[str]:
        """The printing a deck's mainboard first plans of a card, if it plans any."""
        row = self.conn.execute(
            "SELECT e.printing_id FROM deck_expected_cards e "
            "JOIN printings p ON p.printing_id = e.printing_id "
            "WHERE e.deck_id = ? AND e.zone = 'mainboard' AND p.oracle_id = ? "
            "ORDER BY e.id LIMIT 1",
            (deck_id, oracle_id)).fetchone()
        return row and row["printing_id"]

    def _named_card(self, text: str) -> Tuple[str, str, Optional[str]]:
        """(oracle_id, name, printing_id) of the one card ``text`` names; the
        printing is set only when the text is a set code and collector number.

        A whole name wins over a double-faced card's front face, which wins over
        names holding every word typed, as the collection search matches words.
        """
        typed = text.strip()
        cards = (
            "SELECT DISTINCT c.oracle_id, c.name{printing} FROM printings p "
            "JOIN cards c ON c.oracle_id = p.oracle_id "
            "JOIN sets s ON s.set_code = p.set_code "
            "WHERE s.digital = 0 "
            "AND COALESCE(s.set_type, '') NOT IN ('token', 'memorabilia') AND ({where}) "
            "ORDER BY c.name")
        set_cn = re.fullmatch(r"([a-z0-9]{3,5})\s+#?(\d+[a-z★]?)", typed, re.IGNORECASE)
        if set_cn:
            row = self.conn.execute(
                cards.format(printing=", p.printing_id",
                             where="p.set_code = ? AND p.collector_number = ?"),
                (set_cn[1].lower(), set_cn[2])).fetchone()
            if row:
                return row["oracle_id"], row["name"], row["printing_id"]
            raise ValueError(f"No card is named {typed}")

        def like(value: str) -> str:
            return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

        words = typed.split()
        word = "(c.name LIKE ? ESCAPE '\\' OR p.flavor_name LIKE ? ESCAPE '\\')"
        tiers = [
            ("c.name = ? COLLATE NOCASE OR p.flavor_name = ? COLLATE NOCASE", [typed, typed]),
            ("c.name LIKE ? ESCAPE '\\'", [like(typed) + " // %"]),
            (" AND ".join([word] * len(words)),
             [f"%{like(w)}%" for w in words for _ in range(2)]),
        ]
        for where, params in tiers if words else []:
            rows = self.conn.execute(cards.format(printing="", where=where), params).fetchall()
            if len(rows) == 1:
                return rows[0]["oracle_id"], rows[0]["name"], None
            if rows:
                some = ", ".join(r["name"] for r in rows[:3])
                raise ValueError(
                    f"{len(rows)} cards match {typed} ({some}{', …' if len(rows) > 3 else ''}): "
                    "type the full name")
        raise ValueError(f"No card is named {typed}")

    def _usual_printing(self, oracle_id: str) -> str:
        """The printing to plan for a card named without one: the newest owned, else
        the newest that is not digital."""
        # `+` keeps the status term off its index: see docs/agents/queries.md.
        return self.conn.execute(
            "SELECT p.printing_id FROM printings p "
            "JOIN sets s ON s.set_code = p.set_code "
            "WHERE p.oracle_id = ? AND s.digital = 0 "
            "AND COALESCE(s.set_type, '') NOT IN ('token', 'memorabilia') "
            "ORDER BY EXISTS (SELECT 1 FROM collection col "
            "  WHERE col.printing_id = p.printing_id AND +col.status = 'owned') DESC, "
            "s.released_at DESC, p.number_sortable, p.printing_id LIMIT 1",
            (oracle_id,)).fetchone()["printing_id"]

    def remove_expected_cards(self, deck_id: int, printing_ids: List[str]) -> int:
        """Remove cards from an idea/ready deck's expected list."""
        if not printing_ids:
            return 0
        placeholders = ",".join("?" * len(printing_ids))
        cursor = self.conn.execute(
            f"DELETE FROM deck_expected_cards WHERE deck_id = ? AND printing_id IN ({placeholders})",
            [deck_id] + printing_ids,
        )
        return cursor.rowcount

    def remove_expected_cards_by_oracle(self, deck_id: int, oracle_id: str,
                                        zone: str) -> int:
        """Remove all expected entries for a given oracle_id+zone.

        Completeness reports group by oracle_id, so the UI only has an
        oracle_id when asking to drop a missing/present/extra entry. This
        sweeps every printing of that card from the expected list.
        """
        cursor = self.conn.execute(
            "DELETE FROM deck_expected_cards "
            "WHERE deck_id = ? AND zone = ? AND printing_id IN ("
            "  SELECT printing_id FROM printings WHERE oracle_id = ?"
            ")",
            (deck_id, zone, oracle_id),
        )
        return cursor.rowcount

    def _check_deck(self, deck_id: int) -> None:
        if self.conn.execute("SELECT 1 FROM decks WHERE id = ?", (deck_id,)).fetchone() is None:
            raise ValueError("deck not found")

    def _check_placeable(self, deck_id: int, collection_ids: List[int]) -> None:
        """Raise ValueError unless the deck and every copy exist and no cube
        holds one of the copies."""
        self._check_deck(deck_id)
        placeholders = ",".join("?" * len(collection_ids))
        found = {r["id"] for r in self.conn.execute(
            f"SELECT id FROM collection WHERE id IN ({placeholders})", collection_ids)}
        unknown = [i for i in collection_ids if i not in found]
        if unknown:
            raise ValueError(f"copy not found: {unknown}")
        held = [r["collection_id"] for r in self.conn.execute(
            f"SELECT collection_id FROM cube_copies "
            f"WHERE collection_id IN ({placeholders})", collection_ids)]
        if held:
            raise ValueError(f"copy is held by a cube: {held}")

    def add_cards(self, deck_id: int, collection_ids: List[int],
                  zone: str = "mainboard") -> int:
        if not collection_ids:
            return 0
        self._check_placeable(deck_id, collection_ids)
        placeholders = ",".join("?" * len(collection_ids))
        _refuse_placed(self.conn, collection_ids)
        # Get printing_ids for the collection entries
        rows = self.conn.execute(
            f"SELECT id, printing_id FROM collection WHERE id IN ({placeholders})",
            collection_ids,
        ).fetchall()
        count = 0
        for row in rows:
            self.conn.execute(
                "INSERT INTO deck_cards (deck_id, printing_id, collection_id, zone, quantity) "
                "VALUES (?, ?, ?, ?, 1)",
                (deck_id, row["printing_id"], row["id"], zone),
            )
            _log_movement(self.conn, row["id"], None, deck_id, None, None, None, zone)
            count += 1
        touch_containers(self.conn, now_iso(), decks=[deck_id])
        if zone == "commander":
            self.record_commander(deck_id)
        return count

    def remove_cards(self, deck_id: int, collection_ids: List[int]) -> int:
        if not collection_ids:
            return 0
        self._check_deck(deck_id)
        placeholders = ",".join("?" * len(collection_ids))
        # Read current zones before deleting
        rows = self.conn.execute(
            f"SELECT collection_id, zone FROM deck_cards "
            f"WHERE deck_id = ? AND collection_id IN ({placeholders})",
            [deck_id] + collection_ids,
        ).fetchall()
        cursor = self.conn.execute(
            f"DELETE FROM deck_cards "
            f"WHERE deck_id = ? AND collection_id IN ({placeholders})",
            [deck_id] + collection_ids,
        )
        for row in rows:
            _log_movement(self.conn, row["collection_id"], deck_id, None,
                          None, None, row["zone"], None)
        if rows:
            touch_containers(self.conn, now_iso(), decks=[deck_id])
        return cursor.rowcount

    def move_cards(self, collection_ids: List[int], target_deck_id: int,
                   zone: str = "mainboard") -> int:
        if not collection_ids:
            return 0
        self._check_placeable(target_deck_id, collection_ids)
        placeholders = ",".join("?" * len(collection_ids))
        # Read current state before moving
        rows = self.conn.execute(
            f"SELECT c.id, dc.deck_id, c.binder_id, c.box_id, dc.zone AS deck_zone, "
            f"c.printing_id "
            f"FROM collection c "
            f"LEFT JOIN deck_cards dc ON dc.collection_id = c.id "
            f"WHERE c.id IN ({placeholders})",
            collection_ids,
        ).fetchall()
        count = 0
        for row in rows:
            cid = row["id"]
            # Remove from old deck if any
            if row["deck_id"]:
                self.conn.execute(
                    "DELETE FROM deck_cards WHERE collection_id = ?", (cid,)
                )
            # Clear binder or box if any
            if row["binder_id"] or row["box_id"]:
                self.conn.execute(
                    "UPDATE collection SET binder_id = NULL, box_id = NULL WHERE id = ?", (cid,)
                )
            # Add to target deck
            self.conn.execute(
                "INSERT INTO deck_cards (deck_id, printing_id, collection_id, zone, quantity) "
                "VALUES (?, ?, ?, ?, 1)",
                (target_deck_id, row["printing_id"], cid, zone),
            )
            _log_movement(self.conn, cid, row["deck_id"], target_deck_id,
                          row["binder_id"], None, row["deck_zone"], zone,
                          from_box_id=row["box_id"])
            count += 1
        touch_containers(self.conn, now_iso(),
                          decks=[target_deck_id] + [r["deck_id"] for r in rows],
                          binders=[r["binder_id"] for r in rows])
        if zone == "commander":
            self.record_commander(target_deck_id)
        return count

    def move_line(self, deck_id: int, printing_id: str, from_zone: str, zone: str,
                  not_on_list: bool = False) -> Dict[str, int]:
        """Move one line of a deck, as the deck page draws it, to another zone.

        The line is ``printing_id``'s listed line in ``from_zone``, or its "not on
        list" line.  Its copies and its part of the plan move together; the card's
        other lines stay.  Returns {planned, copies}, the numbers moved.  The
        caller commits; on a refusal (ValueError) nothing has been written.
        """
        problem = line_move_problem(printing_id, from_zone, zone, not_on_list)
        if problem:
            raise LineMoveInvalid(problem)
        # Takes the write lock, so the line read below is the line moved.
        self.conn.execute("UPDATE decks SET id = id WHERE 0")
        self._check_deck(deck_id)
        planned, copy_ids = self._line_parts(deck_id, printing_id, from_zone, not_on_list)
        self._move_planned(deck_id, planned, from_zone, zone)
        self.move_cards(copy_ids, deck_id, zone=zone)
        if zone == "commander":
            self.record_commander(deck_id)
        return {"planned": sum(n for _, n in planned), "copies": len(copy_ids)}

    def _line_parts(self, deck_id: int, printing_id: str, from_zone: str,
                    not_on_list: bool) -> tuple:
        """What one line is made of: ([(planned row, quantity of it)], [copy ids])."""
        card_sql = "(SELECT oracle_id FROM printings WHERE printing_id = ?)"
        rows = self.conn.execute(
            "SELECT e.id, e.printing_id, e.quantity, e.finish, c.name "
            "FROM deck_expected_cards e "
            "JOIN printings p ON p.printing_id = e.printing_id "
            "JOIN cards c ON c.oracle_id = p.oracle_id "
            f"WHERE e.deck_id = ? AND e.zone = ? AND p.oracle_id = {card_sql} "
            "ORDER BY e.printing_id",
            (deck_id, from_zone, printing_id),
        ).fetchall()
        copies = self.conn.execute(
            "SELECT col.id AS copy_id, col.printing_id, col.status "
            "FROM deck_cards dc "
            "JOIN collection col ON col.id = dc.collection_id "
            "JOIN printings p ON p.printing_id = col.printing_id "
            f"WHERE dc.deck_id = ? AND dc.zone = ? AND p.oracle_id = {card_sql} "
            "ORDER BY col.id",
            (deck_id, from_zone, printing_id),
        ).fetchall()
        plan = self.plan_status(deck_id)
        kind = '"not on list" line' if not_on_list else "line"
        no_line = ValueError(
            f"the deck has no {kind} of printing_id {printing_id!r} in the {from_zone}")

        if plan is None:
            found = [c["copy_id"] for c in copies if c["printing_id"] == printing_id]
            if not_on_list or not found:
                raise no_line
            return [], found

        # Which owned copies are "not on list" is the plan read's answer; here
        # every other copy of a card this zone does not plan is too.
        off = {c["copy_id"] for c in plan["not_on_list"]}
        if not rows:
            off |= {c["copy_id"] for c in copies}
        fills = _fill_planned_rows(
            rows, *([c for c in copies if c["status"] == status and c["copy_id"] not in off]
                    for status in ("owned", "ordered")))

        if not_on_list:
            found = [c["copy_id"] for c in copies
                     if c["printing_id"] == printing_id and c["copy_id"] in off]
            if not found:
                raise no_line
            return [], found

        constructed = self.conn.execute(
            "SELECT state_id FROM decks WHERE id = ?", (deck_id,)
        ).fetchone()["state_id"] == DECK_STATE_CONSTRUCTED
        if not constructed:
            mine = {r["id"]: r for r in rows if r["printing_id"] == printing_id}
            if not mine:
                raise no_line
            return [(r, r["quantity"]) for r in mine.values()], [
                copy_id for copy_id, row_id in fills.items() if row_id in mine]

        listed = sorted({c["printing_id"] for c in copies if c["copy_id"] not in off})
        planned_printings = [r["printing_id"] for r in rows]
        if not listed:
            # The card is one line, named by any of its planned printings.
            if printing_id not in planned_printings:
                raise no_line
            return [(r, r["quantity"]) for r in rows], []
        if printing_id not in listed:
            raise no_line
        found = [c["copy_id"] for c in copies
                 if c["printing_id"] == printing_id and c["copy_id"] not in off]
        takes_unfilled = printing_id == next(
            (p for p in listed if p in planned_printings), listed[0])
        moved = []
        for row in rows:
            filled = [copy_id for copy_id, row_id in fills.items() if row_id == row["id"]]
            n = sum(1 for copy_id in filled if copy_id in found)
            if takes_unfilled:
                n += row["quantity"] - len(filled)
            if n:
                moved.append((row, n))
        return moved, found

    def _move_planned(self, deck_id: int, planned: list, from_zone: str, zone: str) -> None:
        """Move (planned row, quantity) pairs to ``zone``, merging with the row
        that already plans the printing there."""
        moves = []
        for row, n in planned:
            dests = self.conn.execute(
                "SELECT id, finish FROM deck_expected_cards "
                "WHERE deck_id = ? AND printing_id = ? AND zone = ? ORDER BY id",
                (deck_id, row["printing_id"], zone),
            ).fetchall()
            dest = None
            if dests:
                here = self._resolve_finish(row["printing_id"], row["finish"])
                finishes = [self._resolve_finish(row["printing_id"], d["finish"]) for d in dests]
                if here in finishes:
                    dest = dests[finishes.index(here)]
                else:
                    there = finishes[0]
                    raise ValueError(
                        f"{row['name']} is planned {here} in the {from_zone} and {there} "
                        f"in the {zone}; a zone plans one finish of a printing. Remove one "
                        "of the two lines, then move the other.")
            moves.append((row, n, dest))
        # Every finish is checked above, so a refusal writes nothing.
        for row, n, dest in moves:
            whole = n == row["quantity"]
            if whole:
                self.conn.execute(
                    "UPDATE deck_cards SET zone = ? WHERE deck_id = ? AND printing_id = ? "
                    "AND zone = ? AND collection_id IS NULL",
                    (zone, deck_id, row["printing_id"], from_zone))
            if whole and not dest:
                self.conn.execute(
                    "UPDATE deck_expected_cards SET zone = ? WHERE id = ?", (zone, row["id"]))
                continue
            if whole:
                self.conn.execute(
                    "DELETE FROM deck_expected_cards WHERE id = ?", (row["id"],))
            else:
                self.conn.execute(
                    "UPDATE deck_expected_cards SET quantity = quantity - ? WHERE id = ?",
                    (n, row["id"]))
            if dest:
                self.conn.execute(
                    "UPDATE deck_expected_cards SET quantity = quantity + ?, "
                    "finish = COALESCE(finish, ?) WHERE id = ?",
                    (n, row["finish"], dest["id"]))
            else:
                self.conn.execute(
                    "INSERT INTO deck_expected_cards "
                    "(deck_id, printing_id, zone, quantity, finish) VALUES (?, ?, ?, ?, ?)",
                    (deck_id, row["printing_id"], zone, n, row["finish"]))


    def set_expected_cards(self, deck_id: int, cards: List[Dict]) -> int:
        """Replace the expected card list for a deck.

        Each dict: {printing_id, zone, quantity, finish?}.
        finish is resolved against printings.finishes when absent (nonfoil
        preferred; otherwise the printing's only available finish).
        Returns number of cards inserted.
        """
        self.conn.execute(
            "DELETE FROM deck_expected_cards WHERE deck_id = ?", (deck_id,)
        )
        count = 0
        for card in cards:
            finish = self._resolve_finish(card["printing_id"], card.get("finish"))
            self.conn.execute(
                "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, finish) "
                "VALUES (?, ?, ?, ?, ?)",
                (deck_id, card["printing_id"], card.get("zone", "mainboard"),
                 card.get("quantity", 1), finish),
            )
            count += 1
        if any(card.get("zone") == "commander" for card in cards):
            self.record_commander(deck_id)
        return count

    def get_expected_cards(self, deck_id: int) -> List[Dict]:
        """Return the expected card list with card names joined via printing."""
        rows = self.conn.execute(
            "SELECT e.printing_id, p.oracle_id, c.name, p.layout, p.set_code, p.collector_number, "
            "e.zone, e.quantity, e.finish "
            "FROM deck_expected_cards e "
            "JOIN printings p ON e.printing_id = p.printing_id "
            "JOIN cards c ON p.oracle_id = c.oracle_id "
            "WHERE e.deck_id = ? ORDER BY c.name",
            (deck_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def _commander(self, deck_id: int) -> Optional[sqlite3.Row]:
        """A Commander deck's recorded commander."""
        return self.conn.execute(
            "SELECT commander_oracle_id, commander_printing_id FROM decks "
            "WHERE id = ? AND format = 'commander' AND commander_oracle_id IS NOT NULL",
            (deck_id,),
        ).fetchone()

    def commander_printing(self, oracle_id: str, printing_id: Optional[str]) -> str:
        """The printing to plan for a commander: the one chosen, else one the caller
        owns, else the newest."""
        if printing_id:
            return printing_id
        owned = owned_copies(self.conn, [oracle_id])[oracle_id]
        return shown_printing(self.conn, oracle_id, owned)["printing_id"]

    def has_plan(self, deck_id: int) -> bool:
        """Whether the deck plans anything besides its commander, which every
        Commander deck does from the start."""
        commander = self._commander(deck_id)
        oracle_id = commander and commander["commander_oracle_id"]
        return any(e["zone"] != "commander" or e["oracle_id"] != oracle_id
                   for e in self.get_expected_cards(deck_id))

    def _lines_to_build(self, deck_id: int) -> List[Dict]:
        """The expected lines, a Commander deck's led by one copy of its commander in
        the commander zone, whether or not the list names it.  That line takes any
        finish (``any_finish``)."""
        lines = self.get_expected_cards(deck_id)
        commander = self._commander(deck_id)
        if commander is None:
            return lines
        oracle_id = commander["commander_oracle_id"]
        named = min((e for e in lines if e["oracle_id"] == oracle_id),
                    key=lambda e: ("commander", "mainboard", "sideboard").index(e["zone"]),
                    default=None)
        if named is None:
            printing_id = self.commander_printing(oracle_id, commander["commander_printing_id"])
            named = {"printing_id": printing_id, "oracle_id": oracle_id, "finish": None,
                     "quantity": 0, "name": self.conn.execute(
                         "SELECT name FROM cards WHERE oracle_id = ?", (oracle_id,)
                     ).fetchone()["name"]}
        else:
            lines.remove(named)
            if named["quantity"] > 1:
                lines.append({**named, "quantity": named["quantity"] - 1})
        return [{**named, "zone": "commander", "quantity": 1, "any_finish": True}] + lines

    def copy_counts(self) -> Dict[str, int]:
        """Owned copies, those a constructed deck holds, and those free to reserve."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS owned, "
            f"COALESCE(SUM({_RESERVED_COPY_SQL}), 0) AS reserved, "
            f"COALESCE(SUM({FREE_COPY_SQL}), 0) AS available "
            "FROM collection col WHERE col.status = 'owned'",
            (),
        ).fetchone()
        return dict(row)

    def validate(self, deck_id: int) -> Optional[Dict[str, Any]]:
        """Check a deck's cards against the legality of its format label.

        The cards are the copies a constructed deck holds, and any other deck's
        expected list; a line is one printing in one zone.  The formats that can be checked are the ones the deck's own cards name in
        ``cards.legalities``; any other label is reported as unchecked. A line's
        card must be legal, or restricted with one copy in the whole deck. Deck
        size and copy limits are not checked. None when there is no such deck.
        """
        deck = self.get(deck_id)
        if deck is None:
            return None
        label = deck["format"].lower() if deck["format"] else None
        contents = (
            "(SELECT deck_id, printing_id, zone, COUNT(*) AS quantity FROM deck_cards "
            "WHERE collection_id IS NOT NULL GROUP BY deck_id, printing_id, zone)"
            if deck["state_id"] == DECK_STATE_CONSTRUCTED else "deck_expected_cards"
        )
        lines = self.conn.execute(
            "SELECT e.printing_id, e.quantity, p.oracle_id, c.name, c.legalities "
            f"FROM {contents} e "
            "JOIN printings p ON e.printing_id = p.printing_id "
            "JOIN cards c ON p.oracle_id = c.oracle_id "
            "WHERE e.deck_id = ? ORDER BY c.name, e.printing_id, e.zone",
            (deck_id,),
        ).fetchall()
        legalities = [json.loads(r["legalities"]) if r["legalities"] else {} for r in lines]
        if not any(label in known for known in legalities):
            if label is None:
                reason = "the deck has no format"
            elif not lines:
                reason = "the deck has no lines"
            else:
                reason = f"no card in the deck states a legality for format {label!r}"
            return {"checked": False, "format": label, "reason": reason}
        totals: Dict[str, int] = {}
        for r in lines:
            totals[r["oracle_id"]] = totals.get(r["oracle_id"], 0) + r["quantity"]
        problems = []
        for r, known in zip(lines, legalities):
            legality = known.get(label)
            if legality == "legal" or (legality == "restricted" and totals[r["oracle_id"]] == 1):
                continue
            problems.append(
                {"name": r["name"], "printing_id": r["printing_id"], "legality": legality}
            )
        return {"checked": True, "format": label, "valid": not problems, "problems": problems}

    def plan_status(self, deck_id: int) -> Optional[Dict[str, Any]]:
        """Where the deck's planned list stands against the copies it holds, by the
        cube's rules (``_sorted_copies``).  None for a deck with no plan.

        ``lines`` is one per card and zone (printings of a card summed), with
        ``qty``, the held ``held`` copies and ``counts`` {held, short, to_buy, ordered}.
        ``ordered`` is the part of ``short`` that copies on order fill, ahead of free ones.
        Cards planned in two zones share the copies on order and free.
        ``not_on_list`` is the held copies past their line's qty, or with no line.
        Reading moves no copy."""
        lines: Dict[tuple, Dict[str, Any]] = {}
        for card in self.get_expected_cards(deck_id):
            line = lines.setdefault((card["oracle_id"], card["zone"]), {
                "oracle_id": card["oracle_id"], "name": card["name"], "zone": card["zone"],
                "printing_id": card["printing_id"], "qty": 0})
            line["qty"] += card["quantity"]
        if not lines or (self.get(deck_id)["state_id"] == DECK_STATE_CONSTRUCTED
                         and not self.has_plan(deck_id)):
            return None
        by_card, names = _sorted_copies(
            self.conn,
            "p.oracle_id IN (SELECT ep.oracle_id FROM deck_expected_cards e"
            " JOIN printings ep ON ep.printing_id = e.printing_id WHERE e.deck_id = ?)"
            " OR hdc.deck_id = ?",
            (deck_id, deck_id),
            lambda r: r["deck_id"] == deck_id,
            lambda r: {"zone": r["deck_zone"]})
        # A deck counts the ordered copies it holds as supply, not as filling a line.
        on_order = {o: len(b["held_on_order"]) + len(b["on_order"]) for o, b in by_card.items()}
        supply = {o: n + len(by_card[o]["free"]) for o, n in on_order.items()}
        held: Dict[tuple, list] = {}
        for oracle_id, b in by_card.items():
            for c in b["held"]:
                held.setdefault((oracle_id, c["zone"]), []).append(c)
        not_on_list = []
        for key, line in lines.items():
            copies = held.pop(key, [])
            q, oracle_id = line["qty"], line["oracle_id"]
            short, to_buy = _short_and_to_buy(q, len(copies), supply.get(oracle_id, 0))
            ordered = min(short, on_order.get(oracle_id, 0))
            if oracle_id in supply:
                supply[oracle_id] -= short - to_buy
                on_order[oracle_id] -= ordered
            line["held"] = copies[:q]
            line["counts"] = {"held": len(copies), "short": short, "to_buy": to_buy,
                              "ordered": ordered}
            not_on_list += [{**c, "oracle_id": oracle_id, "name": line["name"]}
                            for c in copies[q:]]
        for (oracle_id, _), copies in held.items():
            not_on_list += [{**c, "oracle_id": oracle_id, "name": names[oracle_id]}
                            for c in copies]
        not_on_list.sort(key=lambda c: c["copy_id"])
        result = list(lines.values())
        _add_display(self.conn, result, not_on_list)
        return {"lines": result, "not_on_list": not_on_list}

    def get_expected_cards_as_cards(self, deck_id: int) -> List[Dict]:
        """Return expected cards with full printing data, shaped like get_cards() output.

        Since printing_id is stored directly, this is a simple join.
        Cards with quantity > 1 produce one row with a quantity field.
        """
        rows = self.conn.execute(
            """SELECT p.oracle_id, e.zone, e.quantity, e.finish,
                      card.name, card.type_line, card.mana_cost, card.cmc,
                      card.colors, card.color_identity,
                      p.printing_id, p.set_code, p.collector_number,
                      p.rarity, p.artist, p.image_uri,
                      p.frame_effects, p.border_color, p.full_art,
                      p.promo, p.promo_types, p.finishes,
                      p.layout,
                      s.set_name
               FROM deck_expected_cards e
               JOIN printings p ON e.printing_id = p.printing_id
               JOIN cards card ON p.oracle_id = card.oracle_id
               JOIN sets s ON p.set_code = s.set_code
               WHERE e.deck_id = ?
               ORDER BY card.name""",
            (deck_id,),
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["deck_zone"] = d.pop("zone")
            d["id"] = None
            d["condition"] = None
            d["language"] = None
            d["purchase_price"] = None
            d["acquired_at"] = None
            result.append(d)
        return result

    def get_deck_completeness(self, deck_id: int) -> Dict:
        """Compare expected cards against actual deck contents.

        Returns {present, missing, extra} with location info for missing cards.
        """
        expected = self.conn.execute(
            "SELECT p.oracle_id, c.name, p.layout, e.zone, e.quantity "
            "FROM deck_expected_cards e "
            "JOIN printings p ON e.printing_id = p.printing_id "
            "JOIN cards c ON p.oracle_id = c.oracle_id "
            "WHERE e.deck_id = ?",
            (deck_id,),
        ).fetchall()

        # Count actual cards by oracle_id+zone in this deck
        actual_rows = self.conn.execute(
            "SELECT p.oracle_id, card.name, p.layout, dc.zone AS deck_zone, COUNT(*) as qty "
            "FROM deck_cards dc "
            "JOIN printings p ON dc.printing_id = p.printing_id "
            "JOIN cards card ON p.oracle_id = card.oracle_id "
            "WHERE dc.deck_id = ? AND dc.collection_id IS NOT NULL "
            "GROUP BY p.oracle_id, dc.zone",
            (deck_id,),
        ).fetchall()
        actual_map: Dict[str, int] = {}
        actual_names: Dict[str, str] = {}
        for r in actual_rows:
            key = f"{r['oracle_id']}|{r['deck_zone']}"
            actual_map[key] = r["qty"]
            actual_names[r["oracle_id"]] = r["name"]

        expected_keys = set()
        present = []
        missing = []

        for r in expected:
            key = f"{r['oracle_id']}|{r['zone']}"
            expected_keys.add(key)
            actual_qty = actual_map.get(key, 0)
            entry = {
                "oracle_id": r["oracle_id"], "name": r["name"], "layout": r["layout"],
                "zone": r["zone"], "expected_qty": r["quantity"],
                "actual_qty": actual_qty,
            }
            if actual_qty >= r["quantity"]:
                present.append(entry)
            else:
                # Find where missing copies are in the collection
                locations = self.conn.execute(
                    "SELECT col.id as collection_id, "
                    "d.name as deck_name, b.name as binder_name, bx.name as box_name, "
                    "col.status "
                    "FROM collection col "
                    "JOIN printings p ON col.printing_id = p.printing_id "
                    "LEFT JOIN deck_cards dc ON dc.collection_id = col.id "
                    "LEFT JOIN decks d ON dc.deck_id = d.id "
                    "LEFT JOIN binders b ON col.binder_id = b.id "
                    "LEFT JOIN boxes bx ON col.box_id = bx.id "
                    "WHERE p.oracle_id = ? AND (dc.deck_id IS NULL OR dc.deck_id != ?)",
                    (r["oracle_id"], deck_id),
                ).fetchall()
                entry["locations"] = [dict(loc) for loc in locations]
                missing.append(entry)

        # Extra: cards in the deck not on the expected list
        extra = []
        for r in actual_rows:
            key = f"{r['oracle_id']}|{r['deck_zone']}"
            if key not in expected_keys:
                extra.append({
                    "oracle_id": r["oracle_id"], "name": r["name"], "layout": r["layout"],
                    "zone": r["deck_zone"], "actual_qty": r["qty"],
                })

        return {"present": present, "missing": missing, "extra": extra}

    def assign_copies(self, deck_id: int, lines: List[Dict]) -> Dict:
        """Make a deck hold one free owned copy per card its lines ask for.

        Each dict: {printing_id, zone, quantity, finish}, finish resolved.  A line
        takes copies of its card in its finish: those the deck holds in its
        printing, then others of that printing, then other printings, each in id
        order.  Every line fills from its own printing before any line takes a
        substitute, and a held copy goes to the line in its zone first, so lines
        naming what the deck holds keep exactly those copies.

        Returns {missing: [...]} as materialize_deck does.  When anything is
        missing nothing is written; otherwise the deck is constructed and holds
        exactly the chosen copies, and only the changes are logged.
        """
        # A write that changes nothing: it takes the write lock, so the copies
        # chosen below cannot be taken meanwhile.
        self.conn.execute("UPDATE decks SET id = id WHERE 0")
        self.refuse_draft(deck_id, "it is not built from the collection")
        held = self._held_zones(deck_id)

        wanted = []
        for line in lines:
            card = self.conn.execute(
                "SELECT p.oracle_id, c.name FROM printings p "
                "JOIN cards c ON p.oracle_id = c.oracle_id WHERE p.printing_id = ?",
                (line["printing_id"],),
            ).fetchone()
            free = self._free_for_deck(deck_id, card["oracle_id"], line["finish"])
            wanted.append((line, card, free, []))

        claimed: set = set()

        def take(line, found, candidates):
            self._claim(found, candidates, line["quantity"], claimed)

        for line, _, free, found in wanted:
            take(line, found, [
                r["id"] for r in free
                if r["printing_id"] == line["printing_id"]
                and line["zone"] in held.get(r["id"], ())])
        for line, _, free, found in wanted:
            own = [r["id"] for r in free if r["printing_id"] == line["printing_id"]]
            take(line, found, sorted(own, key=lambda i: i not in held))
        for line, _, free, found in wanted:
            take(line, found, [r["id"] for r in free])

        missing = [
            {
                "name": card["name"],
                "oracle_id": card["oracle_id"],
                "printing_id": line["printing_id"],
                "zone": line["zone"],
                "expected": line["quantity"],
                "found": len(found),
                "short": line["quantity"] - len(found),
            }
            for line, card, _, found in wanted
            if len(found) < line["quantity"]
        ]
        if missing:
            return {"missing": missing}

        zones = {copy_id: line["zone"] for line, _, _, found in wanted for copy_id in found}
        self._construct_holding(deck_id, held, zones)
        return {"missing": []}

    def _free_for_deck(self, deck_id: int, oracle_id: str,
                       finish: Optional[str]) -> List[sqlite3.Row]:
        """A card's copies in one finish (None: any) that are free as this deck sees
        them, FIFO."""
        return self.conn.execute(
            "SELECT col.id, col.printing_id, col.finish FROM collection col "
            "JOIN printings p ON col.printing_id = p.printing_id "
            f"WHERE p.oracle_id = ? AND col.finish = IFNULL(?, col.finish) AND {_FREE_FOR_DECK_SQL} "
            "ORDER BY col.id",
            (oracle_id, finish, deck_id),
        ).fetchall()

    def _held_zones(self, deck_id: int) -> Dict[int, List[str]]:
        """The copies a deck holds, each with its rows' zones."""
        held: Dict[int, List[str]] = {}
        for row in self.conn.execute(
            "SELECT collection_id, zone FROM deck_cards "
            "WHERE deck_id = ? AND collection_id IS NOT NULL",
            (deck_id,),
        ):
            held.setdefault(row["collection_id"], []).append(row["zone"])
        return held

    @staticmethod
    def _claim(found: List[int], candidates: List[int], quantity: int, claimed: set) -> None:
        """Fill ``found`` up to ``quantity`` from candidates no line has claimed."""
        for copy_id in candidates:
            if len(found) < quantity and copy_id not in claimed:
                found.append(copy_id)
                claimed.add(copy_id)

    def _construct_holding(self, deck_id: int, held: Dict[int, List[str]],
                           zones: Dict[int, str]) -> None:
        """Make a deck constructed, holding exactly ``zones`` (copy id -> zone).

        ``held`` is what it holds now (copy id -> its rows' zones); only the
        changes are written and logged.
        """
        kept = {i for i, zone in zones.items() if held.get(i) == [zone]}
        self.remove_cards(deck_id, [i for i in held if i not in kept])
        # A row whose collection entry was deleted names no copy.
        self.conn.execute(
            "DELETE FROM deck_cards WHERE deck_id = ? AND collection_id IS NULL", (deck_id,)
        )
        for zone in dict.fromkeys(zones.values()):
            self.add_cards(
                deck_id, [i for i, z in zones.items() if z == zone and i not in kept], zone=zone)
        self.update(deck_id, {"state_id": DECK_STATE_CONSTRUCTED})

    def swap_copy(self, deck_id: int, out_copy: int, in_copy: int) -> None:
        """Put ``in_copy`` in ``out_copy``'s place on a constructed deck, in its zone.

        A constructed deck that held ``in_copy`` gets ``out_copy`` in its place,
        otherwise ``out_copy`` is freed.  A binder copy leaves its binder.  Raises
        ValueError, having written nothing, when a copy is unknown, ``out_copy`` is
        not reserved by the deck, ``in_copy`` is not owned, is held by a cube or is
        already in the deck, or the two are different cards.
        """
        # Takes the write lock, as assign_copies does.
        self.conn.execute("UPDATE decks SET id = id WHERE 0")
        copies = {}
        for copy_id in (out_copy, in_copy):
            row = self.conn.execute(
                "SELECT col.id, col.status, col.binder_id, col.box_id, col.printing_id, "
                "p.oracle_id, "
                "c.name FROM collection col JOIN printings p ON col.printing_id = p.printing_id "
                "JOIN cards c ON c.oracle_id = p.oracle_id WHERE col.id = ?",
                (copy_id,)).fetchone()
            if row is None:
                raise ValueError("copy not found")
            copies[copy_id] = row
        out_row, in_row = copies[out_copy], copies[in_copy]
        holder = self.holder_of(out_copy)
        if holder is None or holder["id"] != deck_id:
            raise ValueError(f"copy {out_copy} is not in deck {deck_id}")
        if in_row["status"] != "owned":
            raise ValueError(f"copy {in_copy} is not owned (status {in_row['status']})")
        cube = self.cube_holder_of(in_copy)
        if cube is not None:
            raise ValueError(f"copy {in_copy} is held by cube {cube['name']!r}")
        other = self.holder_of(in_copy)
        if other is not None and other["id"] == deck_id:
            raise ValueError(f"copy {in_copy} is already in deck {deck_id}")
        if out_row["oracle_id"] != in_row["oracle_id"]:
            raise ValueError(
                f"copy {out_copy} is {out_row['name']} but copy {in_copy} is "
                f"{in_row['name']}: a swap needs the same card")

        def row_of(deck, copy_id):
            return self.conn.execute(
                "SELECT id, zone FROM deck_cards WHERE deck_id = ? AND collection_id = ? "
                "ORDER BY id LIMIT 1", (deck, copy_id)).fetchone()

        def replace(row, copy):
            self.conn.execute(
                "UPDATE deck_cards SET collection_id = ?, printing_id = ? WHERE id = ?",
                (copy["id"], copy["printing_id"], row["id"]))

        a_row = row_of(deck_id, out_copy)
        b_row = row_of(other["id"], in_copy) if other is not None else None
        if b_row is not None:
            # One row per copy: free in_copy's row before the other takes it.
            self.conn.execute(
                "UPDATE deck_cards SET collection_id = NULL WHERE id = ?", (b_row["id"],))
        replace(a_row, in_row)
        if b_row is not None:
            replace(b_row, out_row)
        self.conn.execute(
            "UPDATE collection SET binder_id = NULL, box_id = NULL WHERE id = ?", (in_copy,))
        b_id = other["id"] if other is not None else None
        b_zone = b_row["zone"] if b_row is not None else None
        _log_movement(self.conn, out_copy, deck_id, b_id, None, None,
                      a_row["zone"], b_zone, "swapped out by swap_deck_copy")
        _log_movement(self.conn, in_copy, b_id, deck_id, in_row["binder_id"], None,
                      b_zone, a_row["zone"], "swapped in by swap_deck_copy",
                      from_box_id=in_row["box_id"])
        touch_containers(self.conn, now_iso(), decks=[deck_id, b_id],
                          binders=[in_row["binder_id"]])

    def materialize_deck(self, deck_id: int, leave: Iterable[int] = ()) -> Dict:
        """Convert an idea/ready deck to constructed by assigning collection entries.

        A line takes only copies free as this deck sees them (_FREE_FOR_DECK_SQL):
        those it already holds first, then others, each preferring the expected
        printing, then FIFO.  A free copy whose id is in ``leave`` is not taken.
        Held copies no line takes are released.  A Commander
        deck's commander is a line whether or not the list names it.
        Returns {matched: [...], missing: [...], total_matched, total_missing}.
        """
        # Takes the write lock, as assign_copies does: a kept copy is not written
        # again, so what the deck holds must not change under it.
        self.conn.execute("UPDATE decks SET id = id WHERE 0")
        self.refuse_draft(deck_id, "it is not built from the collection")
        expected = self._lines_to_build(deck_id)
        held = self._held_zones(deck_id)
        left = set(leave) - set(held)
        # NULL finish means old/unresolved data — treat as nonfoil (the default).
        finishes = [None if e.get("any_finish") else e["finish"] or "nonfoil" for e in expected]
        # Nothing is written until every line has chosen, so the queries cannot
        # see what an earlier line took.
        # The expected printing first, then finish; the sort is stable, so FIFO within that.
        candidates = [sorted(
            (r for r in self._free_for_deck(deck_id, exp["oracle_id"], finish)
             if r["id"] not in left),
            key=lambda r: (r["printing_id"] != exp["printing_id"], r["finish"] != exp["finish"]),
        ) for exp, finish in zip(expected, finishes)]
        found: List[List[int]] = [[] for _ in expected]
        claimed: set = set()

        # Held copies first: every line takes those of its printing in its zone,
        # then of its printing, before any line takes a held substitute.
        for own_printing, own_zone in ((True, True), (True, False), (False, True), (False, False)):
            for exp, rows, found_ids in zip(expected, candidates, found):
                self._claim(found_ids, [
                    r["id"] for r in rows
                    if r["id"] in held
                    and (not own_printing or r["printing_id"] == exp["printing_id"])
                    and (not own_zone or exp["zone"] in held[r["id"]])
                ], exp["quantity"], claimed)

        for exp, rows, found_ids in zip(expected, candidates, found):
            self._claim(found_ids, [r["id"] for r in rows], exp["quantity"], claimed)

        matched = []
        missing = []
        zones: Dict[int, str] = {}
        for exp, found_ids in zip(expected, found):
            entry = {
                "name": exp["name"],
                "oracle_id": exp["oracle_id"],
                "printing_id": exp["printing_id"],
                "zone": exp["zone"],
                "expected": exp["quantity"],
                "found": len(found_ids),
            }

            if found_ids:
                zones.update({copy_id: exp["zone"] for copy_id in found_ids})
                matched.append(entry)
            if len(found_ids) < exp["quantity"]:
                entry_missing = dict(entry)
                entry_missing["short"] = exp["quantity"] - len(found_ids)
                missing.append(entry_missing)
            elif not found_ids:
                missing.append(entry)

        self._construct_holding(deck_id, held, zones)

        total_missing = sum(
            e["expected"] - e["found"] for e in missing
        )
        return {
            "matched": matched,
            "missing": missing,
            "total_matched": len(zones),
            "total_missing": total_missing,
        }

    def cards_to_acquire(self, deck_id: int) -> List[Dict]:
        """The expected lines, and the commander of a Commander deck whose list does
        not name it and which holds no copy of it."""
        rows = self.conn.execute(
            "SELECT e.printing_id, p.oracle_id, c.name, p.set_code, "
            "       p.collector_number, e.zone, e.quantity, p.finishes, e.finish "
            "FROM deck_expected_cards e "
            "JOIN printings p ON e.printing_id = p.printing_id "
            "JOIN cards c ON p.oracle_id = c.oracle_id "
            "WHERE e.deck_id = ? ORDER BY c.name",
            (deck_id,),
        ).fetchall()
        lines = [dict(r) for r in rows]
        commander = self._commander(deck_id)
        if commander is None:
            return lines
        oracle_id = commander["commander_oracle_id"]
        if any(line["oracle_id"] == oracle_id for line in lines) or self.conn.execute(
                "SELECT 1 FROM deck_cards dc JOIN printings p ON p.printing_id = dc.printing_id "
                "WHERE dc.deck_id = ? AND p.oracle_id = ? AND dc.collection_id IS NOT NULL",
                (deck_id, oracle_id)).fetchone():
            return lines
        printing_id = self.commander_printing(oracle_id, commander["commander_printing_id"])
        finishes = self.conn.execute(
            "SELECT finishes FROM printings WHERE printing_id = ?", (printing_id,)
        ).fetchone()["finishes"]
        return lines + [{"printing_id": printing_id, "quantity": 1, "finish": None,
                         "finishes": finishes}]

    def acquire_expected_cards(self, deck_id: int) -> Dict:
        """Add all expected cards for a deck to the collection.

        Creates one CollectionEntry per physical copy (range over quantity).
        Finish rule: nonfoil if the printing supports it, otherwise the
        printing's single available finish. Raises on empty/NULL finishes —
        that is a data defect, not a fallback case.

        Returns {batch_id, cards_added, previous}.
        previous lists earlier deck_acquire batches for this deck, newest first.
        Caller must check for an empty expected list and return 400 before
        calling this method; calling it on an empty list is a caller error.
        """
        import uuid as _uuid

        self.refuse_draft(deck_id, "its cards are already yours and are not added again")
        expected = self.cards_to_acquire(deck_id)

        deck_row = self.conn.execute(
            "SELECT name, origin_set_code FROM decks WHERE id = ?", (deck_id,)
        ).fetchone()

        previous_rows = self.conn.execute(
            "SELECT id, created_at, card_count FROM batches "
            "WHERE batch_type = 'deck_acquire' AND deck_id = ? "
            "ORDER BY created_at DESC",
            (deck_id,),
        ).fetchall()
        previous = [
            {"batch_id": r["id"], "created_at": r["created_at"], "card_count": r["card_count"]}
            for r in previous_rows
        ]

        batch_repo = BatchRepository(self.conn)
        collection_repo = CollectionRepository(self.conn)

        batch = Batch(
            id=None,
            batch_uuid=str(_uuid.uuid4()),
            name=f"Added: {deck_row['name']}",
            batch_type="deck_acquire",
            set_code=deck_row["origin_set_code"],
            deck_id=deck_id,
        )
        batch_id = batch_repo.create(batch)

        cards_added = 0
        for card in expected:
            finishes = json.loads(card["finishes"]) if card["finishes"] else []
            if not finishes:
                raise ValueError(
                    f"printing {card['printing_id']} has empty finishes — data defect"
                )
            if card["finish"] is not None:
                finish = card["finish"]
                if finish not in finishes:
                    raise ValueError(
                        f"printing {card['printing_id']} does not support "
                        f"finish '{finish}' — available: {finishes}"
                    )
            else:
                finish = "nonfoil" if "nonfoil" in finishes else finishes[0]

            for _ in range(card["quantity"]):
                entry = CollectionEntry(
                    id=None,
                    printing_id=card["printing_id"],
                    finish=finish,
                    condition="Near Mint",
                    source="deck_acquire",
                    batch_id=batch_id,
                )
                collection_repo.add(entry)
                cards_added += 1

        batch_repo.increment_card_count(batch_id, cards_added)
        batch_repo.complete(batch_id)

        return {"batch_id": batch_id, "cards_added": cards_added, "previous": previous}


class DeckGroupRepository:
    """A named container a set of decks is managed through (a cube's packs)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    @staticmethod
    def copy_ids_sql(group_name: str) -> str:
        """SELECT of the copies the decks of the group named `group_name` (a SQL
        expression: decks name their group) hold."""
        return ("SELECT dc.collection_id FROM decks d JOIN deck_cards dc ON dc.deck_id = d.id"
                f" WHERE d.deck_group = {group_name}")

    def _select(self) -> str:
        total_value = value_sql(self.conn, self.copy_ids_sql("g.name"))
        return f"""SELECT g.*,
                    (SELECT dr.id FROM drafts dr WHERE dr.group_id = g.id) AS draft_id,
                    (SELECT COUNT(*) FROM decks d WHERE d.deck_group = g.name) AS deck_count,
                    (SELECT COUNT(*) FROM deck_cards dc JOIN decks d ON dc.deck_id = d.id
                      WHERE d.deck_group = g.name) AS card_count,
                    {total_value} AS total_value
                 FROM deck_groups g"""

    def require(self, name: str) -> None:
        if self.conn.execute("SELECT 1 FROM deck_groups WHERE name = ?", (name,)).fetchone() is None:
            raise ValueError(f"deck group {name!r} does not exist")

    @staticmethod
    def _name(value) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("name is required")
        return value.strip()

    def add(self, data: Dict[str, Any]) -> int:
        name = self._name(data.get("name"))
        if self.conn.execute("SELECT 1 FROM deck_groups WHERE name = ?", (name,)).fetchone():
            raise ValueError(f"deck group {name!r} already exists")
        ts = now_iso()
        cursor = self.conn.execute(
            "INSERT INTO deck_groups (name, description, format, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, data.get("description"), data.get("format"), ts, ts),
        )
        return cursor.lastrowid

    def get(self, group_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(self._select() + " WHERE g.id = ?", (group_id,)).fetchone()
        return dict(row) if row else None

    def list_all(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute(self._select()).fetchall()
        return sort_by_name([dict(r) for r in rows])

    def decks_of(self, group_id: int) -> List[Dict[str, Any]]:
        group = self.get(group_id)
        decks = [d for d in DeckRepository(self.conn).list_all()
                 if d["deck_group"] == group["name"]]
        return decks

    def update(self, group_id: int, data: Dict[str, Any]) -> bool:
        group = self.get(group_id)
        if group is None:
            return False
        name = group["name"]
        if "name" in data:
            new = self._name(data["name"])
            if new != name and self.conn.execute(
                    "SELECT 1 FROM deck_groups WHERE name = ?", (new,)).fetchone():
                raise ValueError(f"deck group {new!r} already exists")
        else:
            new = name
        description = data.get("description", group["description"])
        fmt = data.get("format", group["format"])
        ts = now_iso()
        self.conn.execute(
            "UPDATE deck_groups SET name = ?, description = ?, format = ?, updated_at = ? WHERE id = ?",
            (new, description, fmt, ts, group_id),
        )
        if new != name:
            self.conn.execute(
                "UPDATE decks SET deck_group = ?, updated_at = ? WHERE deck_group = ?",
                (new, ts, name),
            )
        return True

    def release_all(self, group_id: int) -> int:
        """Release every deck in the group; returns the copies freed."""
        repo = DeckRepository(self.conn)
        return sum(repo.release(d["id"]) for d in self.decks_of(group_id))

    def delete(self, group_id: int, mode: str) -> Optional[Dict[str, int]]:
        """Delete a group; its decks are ungrouped ('ungroup') or deleted with it
        ('delete_decks', their cards returning to the collection)."""
        if mode not in ("ungroup", "delete_decks"):
            raise ValueError("decks must be 'ungroup' or 'delete_decks'")
        group = self.get(group_id)
        if group is None:
            return None
        decks = self.decks_of(group_id)
        deleted = 0
        if mode == "ungroup":
            self.conn.execute(
                "UPDATE decks SET deck_group = NULL, updated_at = ? WHERE deck_group = ?",
                (now_iso(), group["name"]),
            )
        else:
            repo = DeckRepository(self.conn)
            for d in decks:
                deleted += 1 if repo.delete(d["id"]) else 0
        self.conn.execute("DELETE FROM deck_groups WHERE id = ?", (group_id,))
        return {"decks": len(decks), "decks_deleted": deleted}


class BoxNotFound(ValueError):
    """The box named does not exist."""

    def __init__(self, box_id):
        super().__init__(f"box {box_id} not found")


def _require_name(name) -> None:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name is required")


def _require_box(conn, box_id: int) -> None:
    if conn.execute("SELECT 1 FROM boxes WHERE id = ?", (box_id,)).fetchone() is None:
        raise BoxNotFound(box_id)


def _container_copy_ids_sql(column: str, container_id: str) -> str:
    """SELECT of the copies whose ``column`` is ``container_id`` (a SQL expression)."""
    return f"SELECT id FROM collection WHERE {column} = {container_id}"


def _container_select_sql(conn, table: str, column: str, where: str = "") -> str:
    """Binders or boxes (as ``b``) with their copy count and value (db/value.py)."""
    total_value = value_sql(conn, _container_copy_ids_sql(column, "b.id"))
    return f"""SELECT b.*,
                  COUNT(c.id) as card_count,
                  {total_value} as total_value
           FROM {table} b
           LEFT JOIN collection c ON c.{column} = b.id
           {where}
           GROUP BY b.id"""


def _container_cards(conn, column: str, container_id: int, extra_columns: str = "",
                     order: str = "card.name, c.id") -> List[Dict[str, Any]]:
    """The copies whose ``column`` (binder_id or box_id) is ``container_id``, each
    with its status, price and the deck or cube that also holds it (a copy is in
    at most one of each)."""
    cursor = conn.execute(
        f"""SELECT c.id, c.printing_id, c.finish, c.condition, c.language,
                  c.purchase_price, c.acquired_at, c.status,
                  p.set_code, p.collector_number, p.rarity, p.artist,
                  p.image_uri, p.frame_effects, p.border_color, p.full_art,
                  p.promo, p.promo_types, p.finishes, p.layout,
                  card.name, card.type_line, card.mana_cost, card.cmc,
                  card.colors, card.color_identity, p.oracle_id,
                  s.set_name,
                  {extra_columns}
                  dk.deck_id, d.name AS deck_name,
                  cc.cube_id, cu.name AS cube_name,
                  {display_price_sql(conn)} AS price,
                  {_COPY_ENRICH_COLUMNS}
           FROM collection c
           JOIN printings p ON c.printing_id = p.printing_id
           JOIN cards card ON p.oracle_id = card.oracle_id
           JOIN sets s ON p.set_code = s.set_code
           LEFT JOIN deck_cards dk ON dk.collection_id = c.id
           LEFT JOIN decks d ON d.id = dk.deck_id
           LEFT JOIN cube_copies cc ON cc.collection_id = c.id
           LEFT JOIN cubes cu ON cu.id = cc.cube_id
           {_COPY_ENRICH_JOINS}
           WHERE c.{column} = ?
           ORDER BY {order}""",
        (container_id,),
    )
    return [dict(row) for row in cursor]


def _copies_that_exist(conn, collection_ids: List[int]) -> Dict[int, Any]:
    """Each named copy's place, keyed by id; refuses an id that is no copy."""
    rows = conn.execute(
        f"SELECT c.id, c.binder_id, c.box_id, dc.deck_id, dc.zone AS deck_zone, "
        f"EXISTS ({cube_hold_sql('c')}) AS in_cube "
        f"FROM collection c LEFT JOIN deck_cards dc ON dc.collection_id = c.id "
        f"WHERE c.id IN ({','.join('?' * len(collection_ids))})",
        collection_ids,
    ).fetchall()
    places = {row["id"]: row for row in rows}
    missing = [i for i in collection_ids if i not in places]
    if missing:
        raise ValueError(f"no such copy: {missing}")
    return places


def _refuse_placed(conn, collection_ids: List[int]) -> None:
    """Refuse when any copy is already in a deck, cube, binder or box."""
    placed = [
        cid for cid, row in _copies_that_exist(conn, collection_ids).items()
        if row["deck_id"] is not None or row["in_cube"]
        or row["binder_id"] is not None or row["box_id"] is not None
    ]
    if placed:
        raise ValueError(f"Cards already assigned to a deck, cube, binder or box: {placed}")


def move_copies(conn, collection_ids: List[int], *, binder_id: Optional[int] = None,
                box_id: Optional[int] = None) -> int:
    """Move copies into one binder or one box, out of whatever deck, binder or box
    they are in.  A copy a cube holds is refused unless it is already in a binder
    or box, so a move never places a cube's loose copy; nothing moves then."""
    if (binder_id is None) == (box_id is None):
        raise ValueError("name one target: a binder or a box")
    if box_id is not None:
        _require_box(conn, box_id)
    elif conn.execute("SELECT 1 FROM binders WHERE id = ?", (binder_id,)).fetchone() is None:
        raise ValueError(f"binder {binder_id} not found")
    collection_ids = list(dict.fromkeys(collection_ids))
    if not collection_ids:
        return 0
    places = _copies_that_exist(conn, collection_ids)
    held = [cid for cid, row in places.items()
            if row["in_cube"] and row["binder_id"] is None and row["box_id"] is None]
    if held:
        raise ValueError(f"Cards held by a cube: {held}")
    for cid in collection_ids:
        row = places[cid]
        conn.execute("DELETE FROM deck_cards WHERE collection_id = ?", (cid,))
        conn.execute("UPDATE collection SET binder_id = ?, box_id = ? WHERE id = ?",
                     (binder_id, box_id, cid))
        _log_movement(conn, cid, row["deck_id"], None, row["binder_id"], binder_id,
                      row["deck_zone"], None, from_box_id=row["box_id"], to_box_id=box_id)
    touch_containers(conn, now_iso(),
                      decks=[row["deck_id"] for row in places.values()],
                      binders=[binder_id] + [row["binder_id"] for row in places.values()])
    return len(collection_ids)


class BinderNotFound(LookupError):
    """No binder has the id asked for."""

    def __init__(self):
        super().__init__("Binder not found")


class BinderRepository:
    """CRUD operations for binders table.

    The /api/binders routes and the binder tools both act through here, so the
    rules of each action live here: a binder has a name, and a call that moves
    copies either moves every one it names or raises having written nothing.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    @staticmethod
    def _require_count(value, what: str) -> None:
        if type(value) is not int or value < 1:
            raise ValueError(f"{what} must be a whole number of 1 or more")

    def _copies(self, binder_id: int, collection_ids: List[int]) -> Dict[int, Optional[int]]:
        """The binder each named copy is in, once the binder and every copy exist."""
        if self.get(binder_id) is None:
            raise BinderNotFound()
        ids = list(dict.fromkeys(int(i) for i in collection_ids))
        placeholders = ",".join("?" * len(ids))
        found = dict(self.conn.execute(
            f"SELECT id, binder_id FROM collection WHERE id IN ({placeholders})", ids,
        ).fetchall())
        unknown = [i for i in ids if i not in found]
        if unknown:
            raise ValueError(f"copy not found: {unknown}")
        return {i: found[i] for i in ids}

    def add(self, binder: Binder) -> int:
        _require_name(binder.name)
        ts = now_iso()
        cursor = self.conn.execute(
            """INSERT INTO binders (name, description, color, binder_type,
               storage_location, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (binder.name, binder.description, binder.color,
             binder.binder_type, binder.storage_location, ts, ts),
        )
        if binder.slots_per_page is not None:
            self.update(cursor.lastrowid, {"slots_per_page": binder.slots_per_page})
        return cursor.lastrowid

    @staticmethod
    def copy_ids_sql(binder_id: str) -> str:
        """SELECT of the copies in the binder `binder_id` (a SQL expression)."""
        return _container_copy_ids_sql("binder_id", binder_id)

    def get(self, binder_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            _container_select_sql(self.conn, "binders", "binder_id", "WHERE b.id = ?"),
            (binder_id,)).fetchone()
        return dict(row) if row else None

    def update(self, binder_id: int, data: Dict[str, Any]) -> bool:
        if "name" in data:
            _require_name(data["name"])
        if "slots_per_page" in data:
            self._require_count(data["slots_per_page"], "slots_per_page")
            highest = self.conn.execute(
                "SELECT MAX(binder_slot) FROM collection WHERE binder_id = ?", (binder_id,)
            ).fetchone()[0]
            if highest is not None and highest > data["slots_per_page"]:
                raise ValueError(f"a copy is in slot {highest}; move it before making the page smaller")
        fields = []
        params = []
        allowed = ("name", "description", "color", "binder_type", "storage_location",
                   "slots_per_page")
        for key in allowed:
            if key in data:
                fields.append(f"{key} = ?")
                params.append(data[key])
        if not fields:
            return False
        fields.append("updated_at = ?")
        params.append(now_iso())
        params.append(binder_id)
        cursor = self.conn.execute(
            f"UPDATE binders SET {', '.join(fields)} WHERE id = ?", params
        )
        return cursor.rowcount > 0

    def delete(self, binder_id: int) -> bool:
        # Log movements before clearing assignments
        rows = self.conn.execute(
            "SELECT id FROM collection WHERE binder_id = ?", (binder_id,)
        ).fetchall()
        for row in rows:
            _log_movement(self.conn, row["id"], None, None,
                          binder_id, None, None, None, note="binder deleted")
        self.conn.execute(
            "UPDATE collection SET binder_id = NULL WHERE binder_id = ?",
            (binder_id,),
        )
        # As deck deletion does: movement_log keeps its rows but may not point
        # at a binder that no longer exists.
        self.conn.execute("UPDATE movement_log SET from_binder_id = NULL WHERE from_binder_id = ?", (binder_id,))
        self.conn.execute("UPDATE movement_log SET to_binder_id = NULL WHERE to_binder_id = ?", (binder_id,))
        cursor = self.conn.execute("DELETE FROM binders WHERE id = ?", (binder_id,))
        return cursor.rowcount > 0

    def list_all(self, q: Optional[str] = None) -> List[Dict[str, Any]]:
        cursor = self.conn.execute(
            _container_select_sql(self.conn, "binders", "binder_id") + " ORDER BY b.name")
        return search(BINDERS, sort_by_name([dict(row) for row in cursor]), q)

    def get_cards(self, binder_id: int) -> List[Dict[str, Any]]:
        """The binder's copies in page and slot order, those with no position
        last by name, each with its status, price and the deck or cube that also
        holds it (a copy is in at most one of each)."""
        return _container_cards(
            self.conn, "binder_id", binder_id,
            extra_columns="c.binder_page AS page, c.binder_slot AS slot,",
            order="c.binder_page IS NULL, c.binder_page, c.binder_slot, card.name, c.id")

    def set_position(self, binder_id: int, collection_id: int,
                     page: Optional[int], slot: Optional[int]) -> None:
        """Say where in the binder a copy sits; both None says nobody knows."""
        if self._copies(binder_id, [collection_id])[int(collection_id)] != binder_id:
            raise ValueError(f"Cards not in this binder: [{collection_id}]")
        if page is not None or slot is not None:
            self._require_count(page, "page")
            self._require_count(slot, "slot")
            size = self.get(binder_id)["slots_per_page"]
            if slot > size:
                raise ValueError(f"slot {slot} is past the binder's {size} slots per page")
        self.conn.execute(
            "UPDATE collection SET binder_page = ?, binder_slot = ? WHERE id = ?",
            (page, slot, collection_id))

    def add_cards(self, binder_id: int, collection_ids: List[int]) -> int:
        if not collection_ids:
            return 0
        collection_ids = list(self._copies(binder_id, collection_ids))
        _refuse_placed(self.conn, collection_ids)
        placeholders = ",".join("?" * len(collection_ids))
        cursor = self.conn.execute(
            f"UPDATE collection SET binder_id = ? WHERE id IN ({placeholders})",
            [binder_id] + collection_ids,
        )
        for cid in collection_ids:
            _log_movement(self.conn, cid, None, None, None, binder_id, None, None)
        touch_containers(self.conn, now_iso(), binders=[binder_id])
        return cursor.rowcount

    def remove_cards(self, binder_id: int, collection_ids: List[int]) -> int:
        if not collection_ids:
            return 0
        copies = self._copies(binder_id, collection_ids)
        elsewhere = [i for i, held_in in copies.items() if held_in != binder_id]
        if elsewhere:
            raise ValueError(f"Cards not in this binder: {elsewhere}")
        collection_ids = list(copies)
        placeholders = ",".join("?" * len(collection_ids))
        cursor = self.conn.execute(
            f"UPDATE collection SET binder_id = NULL "
            f"WHERE binder_id = ? AND id IN ({placeholders})",
            [binder_id] + collection_ids,
        )
        for cid in collection_ids:
            _log_movement(self.conn, cid, None, None, binder_id, None, None, None)
        touch_containers(self.conn, now_iso(), binders=[binder_id])
        return cursor.rowcount

    def move_cards(self, collection_ids: List[int], target_binder_id: int,
                   binder_copies_only: bool = False) -> int:
        """Put copies in a binder, taking each out of its box and off any deck.

        With ``binder_copies_only`` a copy in no binder is refused, so the move
        is binder to binder and no deck or cube membership changes.
        """
        if not collection_ids:
            return 0
        copies = self._copies(target_binder_id, collection_ids)
        if binder_copies_only:
            loose = [i for i, held_in in copies.items() if held_in is None]
            if loose:
                raise ValueError(f"Cards not in any binder: {loose}")
        return move_copies(self.conn, list(copies), binder_id=target_binder_id)


class BoxRepository:
    """CRUD operations for boxes and the copies in them.  A copy is in at most one
    binder or box (a CHECK on collection), and a deck or cube holds it instead."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    @staticmethod
    def copy_ids_sql(box_id: str) -> str:
        """SELECT of the copies in the box `box_id` (a SQL expression)."""
        return _container_copy_ids_sql("box_id", box_id)

    def add(self, box: Box) -> int:
        _require_name(box.name)
        ts = now_iso()
        return self.conn.execute(
            "INSERT INTO boxes (name, description, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (box.name, box.description, ts, ts),
        ).lastrowid

    def get(self, box_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            _container_select_sql(self.conn, "boxes", "box_id", "WHERE b.id = ?"),
            (box_id,)).fetchone()
        return dict(row) if row else None

    def list_all(self, q: Optional[str] = None) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            _container_select_sql(self.conn, "boxes", "box_id") + " ORDER BY b.name")
        return search(BOXES, sort_by_name([dict(row) for row in rows]), q)

    def update(self, box_id: int, data: Dict[str, Any]) -> bool:
        """Change the keys of name and description that ``data`` holds."""
        fields = {k: data[k] for k in ("name", "description") if k in data}
        if "name" in fields:
            _require_name(fields["name"])
        if not fields:
            return self.get(box_id) is not None
        fields["updated_at"] = now_iso()
        cursor = self.conn.execute(
            f"UPDATE boxes SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
            [*fields.values(), box_id])
        return cursor.rowcount > 0

    def delete(self, box_id: int) -> bool:
        """Delete the box; its copies stay in the collection, in no box."""
        for row in self.conn.execute(
                "SELECT id FROM collection WHERE box_id = ?", (box_id,)).fetchall():
            _log_movement(self.conn, row["id"], None, None, None, None, None, None,
                          note="box deleted", from_box_id=box_id)
        # Explicit: foreign keys are off in split-DB mode.
        self.conn.execute("UPDATE collection SET box_id = NULL WHERE box_id = ?", (box_id,))
        return self.conn.execute("DELETE FROM boxes WHERE id = ?", (box_id,)).rowcount > 0

    def get_cards(self, box_id: int) -> List[Dict[str, Any]]:
        return _container_cards(self.conn, "box_id", box_id)

    def add_cards(self, box_id: int, collection_ids: List[int]) -> int:
        """Put unplaced copies in the box, all or nothing."""
        collection_ids = list(dict.fromkeys(collection_ids))
        _require_box(self.conn, box_id)
        _refuse_placed(self.conn, collection_ids)
        for cid in collection_ids:
            self.conn.execute("UPDATE collection SET box_id = ? WHERE id = ?", (box_id, cid))
            _log_movement(self.conn, cid, None, None, None, None, None, None, to_box_id=box_id)
        return len(collection_ids)

    def remove_cards(self, box_id: int, collection_ids: List[int]) -> int:
        """Take copies out of this box; all of them must be in it."""
        _require_box(self.conn, box_id)
        places = _copies_that_exist(self.conn, list(dict.fromkeys(collection_ids)))
        elsewhere = [i for i, row in places.items() if row["box_id"] != box_id]
        if elsewhere:
            raise ValueError(f"Cards not in this box: {elsewhere}")
        for cid in places:
            self.conn.execute("UPDATE collection SET box_id = NULL WHERE id = ?", (cid,))
            _log_movement(self.conn, cid, None, None, None, None, None, None, from_box_id=box_id)
        return len(places)

    def move_cards(self, collection_ids: List[int], target_box_id: int) -> int:
        return move_copies(self.conn, collection_ids, box_id=target_box_id)


class CollectionViewRepository:
    """CRUD operations for collection_views table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def add(self, view: CollectionView) -> int:
        ts = now_iso()
        cursor = self.conn.execute(
            """INSERT INTO collection_views (name, description, filters_json,
               created_at, updated_at) VALUES (?, ?, ?, ?, ?)""",
            (view.name, view.description, view.filters_json, ts, ts),
        )
        return cursor.lastrowid

    def get(self, view_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM collection_views WHERE id = ?", (view_id,)
        ).fetchone()
        return dict(row) if row else None

    def update(self, view_id: int, data: Dict[str, Any]) -> bool:
        fields = []
        params = []
        allowed = ("name", "description", "filters_json")
        for key in allowed:
            if key in data:
                fields.append(f"{key} = ?")
                params.append(data[key])
        if not fields:
            return False
        fields.append("updated_at = ?")
        params.append(now_iso())
        params.append(view_id)
        cursor = self.conn.execute(
            f"UPDATE collection_views SET {', '.join(fields)} WHERE id = ?", params
        )
        return cursor.rowcount > 0

    def delete(self, view_id: int) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM collection_views WHERE id = ?", (view_id,)
        )
        return cursor.rowcount > 0

    def list_all(self) -> List[Dict[str, Any]]:
        cursor = self.conn.execute(
            "SELECT * FROM collection_views ORDER BY name"
        )
        return sort_by_name([dict(row) for row in cursor])


class BatchRepository:
    """CRUD operations for batches table."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create(self, batch: "Batch") -> int:
        ts = now_iso()
        cursor = self.conn.execute(
            """INSERT INTO batches (batch_uuid, name, deck_id, deck_zone,
               card_count, batch_type, product_type, set_code, notes, order_id,
               opened_sealed, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (batch.batch_uuid, batch.name, batch.deck_id, batch.deck_zone,
             batch.card_count, batch.batch_type, batch.product_type,
             batch.set_code, batch.notes, batch.order_id, batch.opened_sealed, ts),
        )
        return cursor.lastrowid

    def get(self, batch_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM batches WHERE id = ?", (batch_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_by_uuid(self, batch_uuid: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM batches WHERE batch_uuid = ?", (batch_uuid,)
        ).fetchone()
        return dict(row) if row else None

    def get_or_create(self, batch: "Batch") -> int:
        """Return the id of the batch with this uuid, creating it if absent.

        The binder grid's session batch has no moment that owns its creation —
        a page visit that adds nothing must leave no batch behind — so the
        first add carrying the uuid creates it and every later one joins it.
        `batch_uuid` is UNIQUE, which is what makes the identity the uuid and
        not the request.

        An existing row's metadata is left alone: the batch was described when
        it was created, and a later add is not a rename.
        """
        row = self.get_by_uuid(batch.batch_uuid)
        if row:
            return row["id"]
        try:
            return self.create(batch)
        except sqlite3.IntegrityError:
            # Two clicks fast enough that both read no batch. The server is
            # threaded and a binder pass is a run of clicks, so this is the
            # one ordering the uuid has to survive: the loser of the race
            # takes the winner's row rather than 500ing the add. Its INSERT
            # waited on the winner's write lock, so by now the row is
            # committed and visible.
            row = self.get_by_uuid(batch.batch_uuid)
            if row is None:
                raise
            return row["id"]

    def list_all(self, batch_type: Optional[str] = None) -> List[Dict[str, Any]]:
        # Order batches are represented as a peer top-level resource at
        # /orders, so they're excluded from the generic batches list. If a
        # caller explicitly asks for batch_type='order' we still honor it.
        if batch_type:
            cursor = self.conn.execute(
                """SELECT b.*, d.name as deck_name,
                          o.order_number, o.seller_name, o.total as order_total
                   FROM batches b
                   LEFT JOIN decks d ON b.deck_id = d.id
                   LEFT JOIN orders o ON b.order_id = o.id
                   WHERE b.batch_type = ?
                   ORDER BY b.created_at DESC""",
                (batch_type,),
            )
        else:
            cursor = self.conn.execute(
                """SELECT b.*, d.name as deck_name,
                          o.order_number, o.seller_name, o.total as order_total
                   FROM batches b
                   LEFT JOIN decks d ON b.deck_id = d.id
                   LEFT JOIN orders o ON b.order_id = o.id
                   WHERE b.batch_type != 'order'
                   ORDER BY b.created_at DESC"""
            )
        return [dict(row) for row in cursor]

    def get_cards(self, batch_id: int) -> List[Dict[str, Any]]:
        cursor = self.conn.execute(
            f"""SELECT c.id, c.printing_id, c.finish, c.condition, c.status,
                      p.set_code, p.collector_number, p.rarity, p.image_uri, p.layout,
                      card.name, card.type_line, card.mana_cost, card.cmc, card.colors,
                      s.set_name,
                      COALESCE(
                          (SELECT d.name FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
                           WHERE dc.collection_id = c.id LIMIT 1),
                          (SELECT cu.name FROM cube_copies cc JOIN cubes cu ON cu.id = cc.cube_id
                           WHERE cc.collection_id = c.id),
                          (SELECT name FROM binders WHERE id = c.binder_id),
                          (SELECT name FROM boxes WHERE id = c.box_id)) AS holder_name,
                      {_COPY_ENRICH_COLUMNS}
               FROM collection c
               JOIN printings p ON c.printing_id = p.printing_id
               JOIN cards card ON p.oracle_id = card.oracle_id
               JOIN sets s ON p.set_code = s.set_code
               {_COPY_ENRICH_JOINS}
               WHERE c.batch_id = ?
               ORDER BY card.name""",
            (batch_id,),
        )
        return [dict(row) for row in cursor]

    def source_images(self, batch_id: int) -> List[str]:
        """Distinct source_image values of the batch's cards, in `get_cards` order."""
        cursor = self.conn.execute(
            """SELECT c.source_image
               FROM collection c
               JOIN printings p ON c.printing_id = p.printing_id
               JOIN cards card ON p.oracle_id = card.oracle_id
               JOIN sets s ON p.set_code = s.set_code
               WHERE c.batch_id = ? AND c.source_image IS NOT NULL
               ORDER BY card.name, c.id""",
            (batch_id,),
        )
        return list(dict.fromkeys(row[0] for row in cursor))

    def update(self, batch_id: int, **kwargs) -> bool:
        """Update batch metadata. Accepts name, product_type, set_code, notes."""
        allowed = {"name", "product_type", "set_code", "notes"}
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return False
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [batch_id]
        cursor = self.conn.execute(
            f"UPDATE batches SET {set_clause} WHERE id = ?", values
        )
        return cursor.rowcount > 0

    def increment_card_count(self, batch_id: int, count: int = 1) -> None:
        self.conn.execute(
            "UPDATE batches SET card_count = card_count + ? WHERE id = ?",
            (count, batch_id),
        )

    def set_deck(self, batch_id: int, deck_id: int, deck_zone: str = "mainboard") -> None:
        self.conn.execute(
            "UPDATE batches SET deck_id = ?, deck_zone = ? WHERE id = ?",
            (deck_id, deck_zone, batch_id),
        )

    def set_opened_sealed(self, batch_id: int, entry_id: Optional[int], added_ids: List[int],
                          removed: Optional["SealedCollectionEntry"] = None) -> None:
        """Record the sealed entry this batch opened, or the units it took off the list,
        and the packs it added."""
        self.conn.execute(
            "UPDATE batches SET opened_sealed = ? WHERE id = ?",
            (json.dumps({"entry_id": entry_id, "added_ids": added_ids,
                         "removed": asdict(removed) if removed else None}), batch_id),
        )

    def complete(self, batch_id: int) -> None:
        self.conn.execute(
            "UPDATE batches SET completed_at = ? WHERE id = ?",
            (now_iso(), batch_id),
        )

    def reverse_batch(self, batch_id: int) -> Dict[str, Any]:
        """Remove all collection entries a batch added and delete the batch.

        Raises ValueError naming all moved cards if any card has been assigned to a
        deck or cube, put in a binder or box, or is no longer owned; an order's copies
        may also be still on order. No rows are deleted when ValueError is raised.

        Returns {"deleted_cards": N, "batch_id": batch_id}.
        """
        in_place = ("owned",)
        if self.get(batch_id)["batch_type"] == "order":
            in_place = ("owned", "ordered")
        rows = self.conn.execute(
            """SELECT c.id, c.status, c.binder_id, c.box_id,
                      COALESCE(c.card_name, 'card #' || c.id) AS name,
                      (SELECT 1 FROM deck_cards dc
                       WHERE dc.collection_id = c.id LIMIT 1) AS in_deck,
                      (SELECT 1 FROM cube_copies cc
                       WHERE cc.collection_id = c.id) AS in_cube
               FROM collection c
               WHERE c.batch_id = ?""",
            (batch_id,),
        ).fetchall()

        moved = [
            r["name"]
            for r in rows
            if r["status"] not in in_place or r["binder_id"] is not None
            or r["box_id"] is not None or r["in_deck"] or r["in_cube"]
        ]
        if moved:
            names = ", ".join(moved[:10])
            suffix = f" (and {len(moved) - 10} more)" if len(moved) > 10 else ""
            raise ValueError(
                f"Cannot reverse: {len(moved)} card(s) have moved — {names}{suffix}"
            )

        ids = [r["id"] for r in rows]
        collection_repo = CollectionRepository(self.conn)
        result = collection_repo.bulk_delete(ids)

        self.conn.execute("DELETE FROM batches WHERE id = ?", (batch_id,))

        return {"deleted_cards": len(result["deleted"]), "batch_id": batch_id}


# Backward-compatible alias
CornerBatchRepository = BatchRepository


CUBE_RARITIES = ("common", "uncommon", "rare", "mythic")


#: The orders a cube's cards may be kept in: by name, or by rarity then collector number.
CUBE_ORDERS = ("name", "rarity")
CUBE_PACK_MODES = ("detach", "delete")


class DraftRepository:
    """Drafts: the record of a draft, its players, packs (or half-decks), and decks."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def _read(self, where: str = "", params: tuple = (),
              include_cards: bool = False) -> List[Dict[str, Any]]:
        drafts = [dict(r) for r in self.conn.execute(
            f"""SELECT dr.id, dr.table_id, dr.cube_id, cu.name AS cube_name, dr.kind, dr.made,
                       dr.state, COALESCE(g.name, dr.name) AS name, dr.name AS saved_name,
                       dr.group_id, dr.created_at
                  FROM drafts dr
                  LEFT JOIN cubes cu ON cu.id = dr.cube_id
                  LEFT JOIN deck_groups g ON g.id = dr.group_id
                 {where} ORDER BY dr.made DESC, dr.id DESC""", params)]
        for draft in drafts:
            draft_id = draft["id"]
            draft["players"] = [
                {"seat": r["seat"], "name": r["name"], "bot": bool(r["is_bot"]),
                 "packs": json.loads(r["packs"]), "deck_id": r["deck_id"],
                 "deck_name": r["deck_name"]}
                for r in self.conn.execute(
                    """SELECT dp.seat, dp.name, dp.is_bot, dp.packs, dp.deck_id,
                              d.name AS deck_name
                         FROM draft_players dp LEFT JOIN decks d ON d.id = dp.deck_id
                        WHERE dp.draft_id = ? ORDER BY dp.seat""", (draft_id,))]
            packs = [dict(r) for r in self.conn.execute(
                """SELECT pk.id, pk.number, pk.round, pk.seat, pk.state,
                          (SELECT COUNT(*) FROM draft_pack_cards c
                            WHERE c.pack_id = pk.id) AS card_count
                     FROM draft_packs pk
                    WHERE pk.draft_id = ? ORDER BY pk.number""", (draft_id,))]
            if include_cards:
                cards_by_pack: Dict[int, List[Dict[str, Any]]] = {}
                # Sealed means sealed: while a draft is under way, never read pack cards.
                if draft["state"] != "under_way" and packs:
                    for r in self.conn.execute(
                        """SELECT dpc.pack_id, dpc.position, dpc.printing_id, dpc.finish,
                                  dpc.taken_by, dpc.pick, c.name, p.set_code,
                                  p.collector_number, p.rarity, c.type_line, c.mana_cost,
                                  c.colors, p.image_uri
                             FROM draft_pack_cards dpc
                             JOIN draft_packs pk ON pk.id = dpc.pack_id
                             LEFT JOIN printings p ON p.printing_id = dpc.printing_id
                             LEFT JOIN cards c ON c.oracle_id = p.oracle_id
                            WHERE pk.draft_id = ? AND pk.state != 'sealed'
                            ORDER BY dpc.pack_id, dpc.position""", (draft_id,)):
                        cards_by_pack.setdefault(r["pack_id"], []).append({
                            "position": r["position"], "printing_id": r["printing_id"],
                            "finish": r["finish"], "name": r["name"],
                            "set_code": r["set_code"],
                            "collector_number": r["collector_number"],
                            "rarity": r["rarity"], "type_line": r["type_line"],
                            "mana_cost": r["mana_cost"],
                            "colors": parse_json_array(r["colors"]),
                            "image_uri": r["image_uri"],
                            "taken_by": r["taken_by"], "pick": r["pick"],
                        })
                for pack in packs:
                    if draft["state"] == "under_way" or pack["state"] == "sealed":
                        pack["cards"] = None
                    else:
                        pack["cards"] = cards_by_pack.get(pack["id"], [])
            draft["packs"] = packs
            draft["half_decks"] = [
                dict(r) for r in self.conn.execute(
                    """SELECT dh.deck_id, COALESCE(d.name, dh.name) AS name, dh.taken_by
                         FROM draft_half_decks dh
                         LEFT JOIN decks d ON d.id = dh.deck_id
                        WHERE dh.draft_id = ? ORDER BY dh.position""", (draft_id,))]
        return drafts

    def list_all(self, cube_id: Optional[int] = None) -> List[Dict[str, Any]]:
        if cube_id is not None:
            return self._read("WHERE dr.cube_id = ?", (cube_id,))
        return self._read()

    def get(self, draft_id: int) -> Optional[Dict[str, Any]]:
        return next(iter(self._read("WHERE dr.id = ?", (draft_id,), include_cards=True)), None)

    def find(self, table_id: str) -> Optional[Dict[str, Any]]:
        return next(iter(self._read("WHERE dr.table_id = ?", (table_id,))), None)

    def add(self, table_id: str, cube_id: int, kind: str, made: str, name: str) -> int:
        return self.conn.execute(
            "INSERT INTO drafts (table_id, cube_id, kind, made, name, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (table_id, cube_id, kind, made, name, now_iso())).lastrowid

    def set_group(self, draft_id: int, group_id: int) -> None:
        self.conn.execute("UPDATE drafts SET group_id = ? WHERE id = ?", (group_id, draft_id))

    def set_player(self, draft_id: int, seat: int, name: str, packs: List[int],
                   deck_id: int, drafted_lands: Dict[str, int],
                   pack_names: Dict[int, str]) -> None:
        self.conn.execute(
            "INSERT INTO draft_players "
            "(draft_id, seat, name, packs, deck_id, drafted_lands, pack_names) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (draft_id, seat) DO UPDATE SET "
            "name = excluded.name, packs = excluded.packs, deck_id = excluded.deck_id, "
            "drafted_lands = excluded.drafted_lands, pack_names = excluded.pack_names",
            (draft_id, seat, name, json.dumps(packs), deck_id, json.dumps(drafted_lands),
             json.dumps(pack_names)))

    # --- what a pull list reads and ticks (services/pull_list.py) ---

    def of_cube(self, cube_id: int) -> List[Dict[str, Any]]:
        return self.list_all(cube_id)

    def kept(self, draft_id: int) -> Dict[int, Dict[str, dict]]:
        """{seat: {"lands": {name: drafted}, "packs": {pack id: name}}}."""
        return {r["seat"]: {"lands": json.loads(r["drafted_lands"]),
                            "packs": {int(k): v for k, v in json.loads(r["pack_names"]).items()}}
                for r in self.conn.execute(
                    "SELECT seat, drafted_lands, pack_names FROM draft_players "
                    "WHERE draft_id = ?", (draft_id,))}

    def planned(self, deck_id: int) -> List[sqlite3.Row]:
        """The deck's expected lines, each with its card and what names the printing."""
        return self.conn.execute(
            """SELECT e.printing_id, e.finish, e.zone, e.quantity, c.oracle_id, c.name,
                      c.type_line, p.layout, p.set_code, p.collector_number,
                      p.number_sortable, p.rarity, p.image_uri
                 FROM deck_expected_cards e
                 JOIN printings p ON p.printing_id = e.printing_id
                 JOIN cards c ON c.oracle_id = p.oracle_id
                WHERE e.deck_id = ? ORDER BY e.id""", (deck_id,)).fetchall()

    def ticks(self, draft_id: int) -> Dict[tuple, Dict[int, int]]:
        """{(putback, line): {seat: copies}}."""
        out: Dict[tuple, Dict[int, int]] = {}
        for r in self.conn.execute(
                "SELECT putback, line, seat, copies FROM draft_ticks WHERE draft_id = ?",
                (draft_id,)):
            out.setdefault((bool(r["putback"]), r["line"]), {})[r["seat"]] = r["copies"]
        return out

    def tick(self, draft_id: int, putback: bool, line: str, copies: Dict[int, int]) -> None:
        self.conn.executemany(
            "INSERT INTO draft_ticks (draft_id, putback, line, seat, copies) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (draft_id, putback, line, seat) "
            "DO UPDATE SET copies = MAX(copies, excluded.copies)",
            [(draft_id, putback, line, seat, n) for seat, n in copies.items()])

    def untick(self, draft_id: int, putback: bool, line: str, seats) -> None:
        self.conn.executemany(
            "DELETE FROM draft_ticks "
            "WHERE draft_id = ? AND putback = ? AND line = ? AND seat = ?",
            [(draft_id, putback, line, seat) for seat in seats])

    def delete(self, draft_id: int) -> Optional[Dict[str, int]]:
        """Delete a draft's decks, packs, half-decks, group and record, and nothing else.
        Another deck filed in the group stays, in no group."""
        draft = self.get(draft_id)
        if draft is None:
            return None
        decks = DeckRepository(self.conn)
        deleted = sum(decks.delete(p["deck_id"]) for p in draft["players"] if p["deck_id"])
        if draft["group_id"] is not None:
            DeckGroupRepository(self.conn).delete(draft["group_id"], "ungroup")
        self.conn.execute(
            "DELETE FROM draft_pack_cards "
            "WHERE pack_id IN (SELECT id FROM draft_packs WHERE draft_id = ?)",
            (draft_id,))
        self.conn.execute("DELETE FROM draft_packs WHERE draft_id = ?", (draft_id,))
        self.conn.execute("DELETE FROM draft_half_decks WHERE draft_id = ?", (draft_id,))
        self.conn.execute("DELETE FROM draft_ticks WHERE draft_id = ?", (draft_id,))
        self.conn.execute("DELETE FROM draft_players WHERE draft_id = ?", (draft_id,))
        self.conn.execute("DELETE FROM drafts WHERE id = ?", (draft_id,))
        return {"decks_deleted": deleted}


class CubePasteError(ValueError):
    """A pasted decklist had lines that did not parse or match; `details` names each."""

    def __init__(self, details: List[str]):
        self.details = details
        super().__init__("Some lines could not be resolved: " + "; ".join(details))


class CubeRepository:
    """Cubes: a name, a description, a storage location, metadata and a list of cards (oracle_id, qty, preferred
    printing) and holds owned or ordered copies directly (``cube_copies``), taken and released by
    copy id and never moved by an edit to the list.  Every change to the list lands in
    ``cube_changes``, one row per line added, cut or altered.

    The store holds one line per card per cube and a positive qty; that a preferred
    printing belongs to the line's card is checked here, because split-DB tenants
    run without foreign keys and cannot see the catalogue's keys.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # --- the cube itself ---

    @staticmethod
    def _name(value) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("name is required")
        return value.strip()

    def _name_free(self, name: str, except_id: Optional[int] = None) -> None:
        row = self.conn.execute("SELECT id FROM cubes WHERE name = ?", (name,)).fetchone()
        if row is not None and row["id"] != except_id:
            raise ValueError(f"cube {name!r} already exists")

    @staticmethod
    def metadata_rows(metadata) -> List[tuple]:
        """``metadata`` as (key, JSON type, value) rows, or a ValueError naming what
        is not a flat map of non-empty string keys to strings, numbers or booleans."""
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        rows = []
        for key, value in metadata.items():
            if not isinstance(key, str) or not key:
                raise ValueError(f"metadata key {key!r} must be a non-empty string")
            if isinstance(value, bool):
                kind = "boolean"
            elif isinstance(value, str):
                kind = "string"
            elif isinstance(value, int) and -2**63 <= value < 2**63:
                kind = "number"
            elif isinstance(value, float) and math.isfinite(value):
                kind = "number"
            else:
                raise ValueError(f"metadata value of {key!r} must be a string, a boolean "
                                 "or a number the store can hold")
            rows.append((key, kind, value))
        return rows

    def _set_metadata(self, cube_id: int, rows: List[tuple]) -> None:
        self.conn.execute("DELETE FROM cube_metadata WHERE cube_id = ?", (cube_id,))
        self.conn.executemany(
            "INSERT INTO cube_metadata (cube_id, key, type, value) VALUES (?, ?, ?, ?)",
            [(cube_id, *row) for row in rows])

    def add(self, data: Dict[str, Any]) -> int:
        name = self._name(data.get("name"))
        self._name_free(name)
        metadata = self.metadata_rows(data.get("metadata", {}))
        ts = now_iso()
        cube_id = self.conn.execute(
            "INSERT INTO cubes (name, description, storage_location, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, data.get("description"), data.get("storage_location") or None, ts, ts),
        ).lastrowid
        self._set_metadata(cube_id, metadata)
        return cube_id

    def update(self, cube_id: int, data: Dict[str, Any]) -> bool:
        """Partial: an absent key is left alone; "" or null clears the description
        or the storage location.  ``metadata`` replaces the whole map."""
        cube = self.get(cube_id)
        if cube is None:
            return False
        unknown = set(data) - {"name", "description", "storage_location", "metadata", "order"}
        if unknown:
            raise ValueError(f"unknown key {sorted(unknown)[0]!r}; "
                             "update takes name, description, storage_location, metadata, order")
        data = {key: None if value == "" and key not in ("name", "metadata") else value
                for key, value in data.items()}
        name = self._name(data["name"]) if "name" in data else cube["name"]
        self._name_free(name, cube_id)
        order = data.get("order", cube["order"])
        if order not in CUBE_ORDERS:
            raise ValueError('order must be "name" or "rarity"')
        if "metadata" in data:
            self._set_metadata(cube_id, self.metadata_rows(data["metadata"]))
        self.conn.execute(
            "UPDATE cubes SET name = ?, description = ?, storage_location = ?, card_order = ?, "
            "updated_at = ? WHERE id = ?",
            (name, data.get("description", cube["description"]),
             data.get("storage_location", cube["storage_location"]), order, now_iso(), cube_id),
        )
        return True

    def delete(self, cube_id: int, packs: str) -> bool:
        """Delete a cube.  Its packs are detached (``"detach"``: the decks stay, with
        their copies) or deleted with it (``"delete"``: their copies are freed)."""
        if packs not in CUBE_PACK_MODES:
            raise ValueError('packs must be "detach" or "delete"')
        if self.get(cube_id) is None:
            return False
        if packs == "delete":
            decks = DeckRepository(self.conn)
            for pack in self.packs(cube_id):
                decks.delete(pack["id"])
        # Explicit: split-DB tenants run without foreign keys, so no cascade fires.
        # A detached pack's row goes with the cube (cube_packs_follow_cube_delete).
        for table in ("cube_copies", "cube_lines", "cube_changes", "cube_metadata"):
            self.conn.execute(f"DELETE FROM {table} WHERE cube_id = ?", (cube_id,))
        return self.conn.execute("DELETE FROM cubes WHERE id = ?", (cube_id,)).rowcount > 0

    # --- what the virtual table reads (services/table_cubes.py) ---

    def table_listing(self) -> List[Dict[str, Any]]:
        """{"id", "name", "packs", "cards"} of every cube, by name: how many packs, and
        how many owned copies the cube holds in no pack.  One query."""
        return sort_by_name([dict(r) for r in self.conn.execute(
            """SELECT cu.id, cu.name,
                      (SELECT COUNT(*) FROM cube_packs cp WHERE cp.cube_id = cu.id) AS packs,
                      (SELECT COUNT(*) FROM cube_copies cc
                         JOIN collection col ON col.id = cc.collection_id
                        WHERE cc.cube_id = cu.id AND col.status = 'owned') AS cards
                 FROM cubes cu""")])

    def pack_names(self, cube_id: int) -> List[Dict[str, Any]]:
        """{"id", "name", "description"} of each of the cube's packs, by deck id."""
        return [dict(r) for r in self.conn.execute(
            "SELECT d.id, d.name, d.description FROM cube_packs cp "
            "JOIN decks d ON d.id = cp.deck_id WHERE cp.cube_id = ? ORDER BY d.id", (cube_id,))]

    def owned_by_printing(self, cube_id: int) -> List[sqlite3.Row]:
        """The owned copies the cube and its packs hold, counted by pack (NULL: no
        pack), printing and finish, with what names and pictures the card.  ``back``
        is the second face's picture, NULL for a printing with one.  By card name,
        set, number and finish.  One query."""
        return self.conn.execute(
            """SELECT held.pack_id, p.printing_id, col.finish, COUNT(*) AS count,
                      p.oracle_id, c.name, p.set_code, p.collector_number,
                      p.number_sortable, p.rarity, c.type_line, c.mana_cost, c.cmc,
                      c.colors, p.image_uri,
                      json_extract(p.raw_json, '$.card_faces[1].image_uris.normal') AS back
                 FROM (SELECT collection_id, NULL AS pack_id FROM cube_copies
                        WHERE cube_id = ?
                       UNION ALL
                       SELECT dc.collection_id, cp.deck_id FROM cube_packs cp
                         JOIN deck_cards dc ON dc.deck_id = cp.deck_id
                        WHERE cp.cube_id = ?) held
                 JOIN collection col ON col.id = held.collection_id AND col.status = 'owned'
                 JOIN printings p ON p.printing_id = col.printing_id
                 JOIN cards c ON c.oracle_id = p.oracle_id
                GROUP BY held.pack_id, p.printing_id, col.finish
                ORDER BY c.name, p.set_code, p.number_sortable, p.printing_id, col.finish""",
            (cube_id, cube_id)).fetchall()

    # --- packs: decks the cube owns ---

    def packs(self, cube_id: int) -> List[Dict[str, Any]]:
        """The cube's packs by deck id: id, name, card count (copies held) and colour
        identity (the union of its cards', in WUBRG order), in one query."""
        return self._packs_of([cube_id])[cube_id]

    def _packs_of(self, cube_ids: List[int]) -> Dict[int, List[Dict[str, Any]]]:
        """``packs`` of each of ``cube_ids``, in one query for them all."""
        rows = self.conn.execute(
            """SELECT cp.cube_id, d.id, d.name,
                      (SELECT COUNT(*) FROM deck_cards dc WHERE dc.deck_id = d.id) AS card_count,
                      (SELECT group_concat(ci, '') FROM
                         (SELECT DISTINCT j.value AS ci FROM deck_cards dc
                            JOIN printings p ON p.printing_id = dc.printing_id
                            JOIN cards c ON c.oracle_id = p.oracle_id
                            JOIN json_each(c.color_identity) j
                           WHERE dc.deck_id = d.id)) AS color_identity
                 FROM cube_packs cp JOIN decks d ON d.id = cp.deck_id
                WHERE cp.cube_id IN (SELECT value FROM json_each(?)) ORDER BY d.id""",
            (json.dumps(cube_ids),)).fetchall()
        packs = {cube_id: [] for cube_id in cube_ids}
        for r in rows:
            pack = dict(r)
            have = pack["color_identity"] or ""
            pack["color_identity"] = [c for c in "WUBRG" if c in have]
            packs[pack.pop("cube_id")].append(pack)
        return packs

    def add_packs(self, cube_id: int, deck_ids: List[int]) -> None:
        """Make decks packs of the cube, all or nothing.  A deck that does not exist
        or is a pack of another cube refuses the call; one already a pack of this
        cube is left as it is."""
        if self.get(cube_id) is None:
            raise ValueError(f"cube {cube_id} not found")
        problems = []
        for deck_id in dict.fromkeys(deck_ids):
            deck = self.conn.execute(
                "SELECT d.name, cp.cube_id, cu.name AS cube_name FROM decks d "
                "LEFT JOIN cube_packs cp ON cp.deck_id = d.id "
                "LEFT JOIN cubes cu ON cu.id = cp.cube_id WHERE d.id = ?",
                (deck_id,)).fetchone()
            if deck is None:
                problems.append(f"deck {deck_id} does not exist")
            elif deck["cube_id"] not in (None, cube_id):
                problems.append(
                    f"deck {deck_id} is a pack of cube {deck['cube_name']!r}")
        if problems:
            raise ValueError("; ".join(problems))
        for deck_id in dict.fromkeys(deck_ids):
            self.conn.execute(
                "INSERT OR IGNORE INTO cube_packs (deck_id, cube_id) VALUES (?, ?)",
                (deck_id, cube_id))
        self._touch(cube_id, now_iso())

    def remove_packs(self, cube_id: int, deck_ids: List[int]) -> None:
        """Take decks out of the cube's packs, all or nothing.  The decks stay, with
        their copies."""
        if self.get(cube_id) is None:
            raise ValueError(f"cube {cube_id} not found")
        mine = {p["id"] for p in self.packs(cube_id)}
        missing = [d for d in dict.fromkeys(deck_ids) if d not in mine]
        if missing:
            raise ValueError("not a pack of this cube: "
                             + ", ".join(f"deck {d}" for d in missing))
        for deck_id in deck_ids:
            self.conn.execute("DELETE FROM cube_packs WHERE deck_id = ?", (deck_id,))
        self._touch(cube_id, now_iso())

    @staticmethod
    def copy_ids_sql(cube_id: str) -> str:
        """SELECT of the copies the cube `cube_id` (a SQL expression) holds: its
        own and its packs'."""
        return (f"SELECT collection_id FROM cube_copies WHERE cube_id = {cube_id}"
                " UNION ALL SELECT dc.collection_id FROM cube_packs cp"
                f" JOIN deck_cards dc ON dc.deck_id = cp.deck_id WHERE cp.cube_id = {cube_id}")

    def _select(self) -> str:
        total_value = value_sql(self.conn, self.copy_ids_sql("cu.id"))
        return f"""SELECT cu.*,
                   (SELECT set_name FROM sets
                     WHERE set_code = cu.rule_set_code) AS rule_set_name,
                   (SELECT COUNT(*) FROM cube_lines l WHERE l.cube_id = cu.id) AS line_count,
                   (SELECT COALESCE(SUM(l.qty), 0) FROM cube_lines l
                     WHERE l.cube_id = cu.id) AS card_count,
                   {total_value} AS total_value
                 FROM cubes cu"""

    @staticmethod
    def _shape(row) -> Dict[str, Any]:
        cube = dict(row)
        cube["order"] = cube.pop("card_order")
        code, set_name = cube.pop("rule_set_code"), cube.pop("rule_set_name")
        rule = cube.pop("rule_no_basics"), *(cube.pop(f"rule_{r}") for r in CUBE_RARITIES)
        cube["source_rule"] = None if code is None else {
            "set_code": code, "set_name": set_name, "no_basics": bool(rule[0]),
            "qty": dict(zip(CUBE_RARITIES, rule[1:])),
        }
        return cube

    def _read(self, where: str, params: list) -> List[Dict[str, Any]]:
        """The cubes ``where`` (over ``cubes cu``) keeps, each with its metadata: one
        query for the cubes and one for all their metadata."""
        cubes = {r["id"]: {**self._shape(r), "metadata": {}}
                 for r in self.conn.execute(self._select() + where, params)}
        for row in self.conn.execute(
                "SELECT cube_id, key, type, value FROM cube_metadata "
                "WHERE cube_id IN (SELECT value FROM json_each(?))", (json.dumps(list(cubes)),)):
            value = bool(row["value"]) if row["type"] == "boolean" else row["value"]
            cubes[row["cube_id"]]["metadata"][row["key"]] = value
        return list(cubes.values())

    def get(self, cube_id: int) -> Optional[Dict[str, Any]]:
        cubes = self._read(" WHERE cu.id = ?", [cube_id])
        return cubes[0] if cubes else None

    def list_all(self, metadata: Optional[Dict[str, Any]] = None,
                 q: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every cube by name, or those holding each pair of ``metadata`` with a value
        of the same JSON type, each with its ``held``, ``on_order`` and ``to_buy``
        totals and its ``packs``; ``q`` narrows them (db/container_search.py)."""
        rows = [] if metadata is None else self.metadata_rows(metadata)
        where = " AND ".join(
            ["cu.id IN (SELECT cube_id FROM cube_metadata "
             "WHERE key = ? AND type = ? AND value = ?)"] * len(rows))
        cubes = sort_by_name(self._read(f" WHERE {where}" if where else "",
                                        [p for row in rows for p in row]))
        self._add_totals_and_packs(cubes)
        return search(CUBES, cubes, q)

    def _add_totals_and_packs(self, cubes: List[Dict[str, Any]]) -> None:
        """What ``view``'s line counts and ``packs`` say, summed for every cube of
        ``cubes`` in three queries: their packs, their lines and one pass over the
        copies of every listed card.  ``held`` sums ``counts.held``, ``on_order``
        sums ``counts.held_on_order`` and ``to_buy`` sums ``counts.to_buy``."""
        by_id = {cube["id"]: cube for cube in cubes}
        ids = (json.dumps(list(by_id)),)
        packs = self._packs_of(list(by_id))
        for cube in cubes:
            cube.update(held=0, on_order=0, to_buy=0, packs=packs[cube["id"]])
        in_cubes = "cube_id IN (SELECT value FROM json_each(?))"
        # Held by any cube, each copy tagged with which; free and on order are
        # held by nothing, so they are the same supply for every cube.
        by_card, _ = _sorted_copies(
            self.conn,
            f"p.oracle_id IN (SELECT oracle_id FROM cube_lines WHERE {in_cubes})", ids,
            lambda r: r["direct_cube"] is not None or r["pack_cube"] is not None,
            lambda r: {"cube_id": r["direct_cube"] or r["pack_cube"]})
        held = {bucket: Counter((c["cube_id"], oracle_id)
                                for oracle_id, b in by_card.items() for c in b[bucket])
                for bucket in ("held", "held_on_order")}
        for r in self.conn.execute(
                f"SELECT cube_id, oracle_id, qty FROM cube_lines WHERE {in_cubes}", ids):
            key = (r["cube_id"], r["oracle_id"])
            b = by_card.get(r["oracle_id"]) or _empty_copies()
            owned, ordered = held["held"][key], held["held_on_order"][key]
            cube = by_id[r["cube_id"]]
            cube["held"] += owned
            cube["on_order"] += ordered
            cube["to_buy"] += _short_and_to_buy(
                r["qty"], owned + ordered, len(b["on_order"]) + len(b["free"]))[1]

    def document(self, cube_id: int) -> Optional[Dict[str, Any]]:
        """The cube with its lines (each card's name) and its change log."""
        cube = self.get(cube_id)
        if cube is None:
            return None
        view = self.view(cube_id)
        return {**cube, "lines": view["lines"], "packs": self.packs(cube_id),
                "copies": self.copies(cube_id), "not_on_list": view["not_on_list"],
                "buy_list": view["buy_list"],
                "changes": self.changes(cube_id)}

    def view(self, cube_id: int) -> Dict[str, Any]:
        """Where the copies that could fill each list line stand, from one set-based
        query over every copy of a listed card or held by the cube (never one query
        per line).  Any printing of a card fills its line.  Per line of qty q:

        * ``held``: owned copies the cube or one of its packs holds;
        * ``held_on_order``: ``ordered`` copies the cube or its packs hold;
        * ``on_order``: ``ordered`` copies nothing holds;
        * ``free``: copies the one hold rule (FREE_COPY_SQL) calls free;
        * ``elsewhere``: owned copies another deck or cube holds, or a binder or box: listed,
          never taken (a copy another cube's pack holds names that deck and its cube);
        * each line and ``not_on_list`` entry has its card's ``oracle_text`` (every face's),
          and each held, held_on_order, on_order or free copy its printing's ``set_code``
          and ``collector_number``;
        * each held_on_order and on_order copy has its ``order_id``;
        * ``counts``: held, held_on_order, on_order, free, elsewhere,
          short = max(0, q - held - held_on_order) and to_buy = max(0, short - on_order - free).

        ``not_on_list`` is the held copies, ordered ones included, that fill no line:
        all of a card the list does not name, and a card's held copies past q (the
        highest copy ids).
        ``buy_list`` is each line with to_buy > 0, at its preferred printing (and that
        printing's ``set_code``) or None.
        Reading moves no copy."""
        by_card, names = _sorted_copies(
            self.conn,
            "p.oracle_id IN (SELECT oracle_id FROM cube_lines WHERE cube_id = ?)"
            " OR cc.cube_id = ? OR cp.cube_id = ?",
            (cube_id, cube_id, cube_id),
            lambda r: cube_id in (r["direct_cube"], r["pack_cube"]),
            lambda r: {"pack_id": r["deck_id"] if r["pack_cube"] == cube_id else None,
                       "set_code": r["set_code"],
                       "collector_number": r["collector_number"]})
        lines, buy_list, not_on_list = [], [], []
        for line in self.lines(cube_id):
            b = by_card.pop(line["oracle_id"], None) or _empty_copies()
            q = line["qty"]
            mine = sorted(b["held"] + b["held_on_order"], key=lambda c: c["copy_id"])
            short, to_buy = _short_and_to_buy(q, len(mine), len(b["on_order"]) + len(b["free"]))
            lines.append({**line, **b, "counts": {
                "held": len(b["held"]), "held_on_order": len(b["held_on_order"]),
                "on_order": len(b["on_order"]), "free": len(b["free"]),
                "elsewhere": len(b["elsewhere"]), "short": short, "to_buy": to_buy}})
            not_on_list += [_loose_copy(c, line["oracle_id"], line["name"])
                            for c in mine[q:]]
            if to_buy:
                buy_list.append({"oracle_id": line["oracle_id"], "name": line["name"],
                                 "qty": to_buy, "printing_id": line["printing_id"]})
        for oracle_id, b in by_card.items():
            not_on_list += [_loose_copy(c, oracle_id, names[oracle_id])
                            for c in b["held"] + b["held_on_order"]]
        not_on_list.sort(key=lambda c: c["copy_id"])
        # The preferred printing's set, for a buy list a vendor reads by set.
        wanted = sorted({e["printing_id"] for e in buy_list if e["printing_id"]})
        sets = {r["printing_id"]: r["set_code"] for r in self.conn.execute(
            f"SELECT printing_id, set_code FROM printings WHERE printing_id IN "
            f"({','.join('?' * len(wanted))})", wanted)} if wanted else {}
        for entry in buy_list:
            entry["set_code"] = sets.get(entry["printing_id"])
        _add_display(self.conn, lines, not_on_list)
        entries = lines + not_on_list
        texts = card_texts(self.conn, {e["oracle_id"] for e in entries})
        for entry in entries:
            entry["oracle_text"] = texts[entry["oracle_id"]]
        return {"lines": lines, "not_on_list": not_on_list, "buy_list": buy_list}

    def copies(self, cube_id: int) -> List[Dict[str, Any]]:
        """The copies the cube holds, by copy id, each with the list line it fills
        (its card's oracle_id) or None.  A line of qty n is filled by the n lowest
        copy ids of its card; any further copy, and any copy of a card the list does
        not name, fills no line."""
        rows = self.conn.execute(
            """SELECT cc.collection_id AS copy_id, col.printing_id, col.finish,
                      p.oracle_id
                 FROM cube_copies cc
                 JOIN collection col ON col.id = cc.collection_id
                 JOIN printings p ON p.printing_id = col.printing_id
                WHERE cc.cube_id = ? ORDER BY cc.collection_id""", (cube_id,)).fetchall()
        room = {oracle_id: qty for oracle_id, (qty, _) in self._current(cube_id).items()}
        copies = []
        for row in rows:
            copy = dict(row)
            oracle_id = copy.pop("oracle_id")
            copy["pack_id"] = None
            if room.get(oracle_id, 0) > 0:
                room[oracle_id] -= 1
                copy["line"] = oracle_id
            else:
                copy["line"] = None
            copies.append(copy)
        # A pack's copies are held by the cube through the pack, and fill no line.
        for row in self.conn.execute(
                """SELECT dc.collection_id AS copy_id, col.printing_id, col.finish,
                          dc.deck_id AS pack_id
                     FROM cube_packs cp
                     JOIN deck_cards dc ON dc.deck_id = cp.deck_id
                     JOIN collection col ON col.id = dc.collection_id
                    WHERE cp.cube_id = ? ORDER BY dc.collection_id""", (cube_id,)):
            copies.append({**dict(row), "line": None})
        return copies

    def _why_not_holdable(self, copy_id: int) -> Optional[str]:
        """Why a copy cannot be held, or None when a cube may take it.
        The queries after that test only name what has it."""
        if self.conn.execute(
                f"SELECT 1 FROM collection col WHERE col.id = ? AND {_CUBE_HOLDABLE_SQL}",
                (copy_id,)).fetchone():
            return None
        row = self.conn.execute(
            "SELECT status, binder_id, box_id FROM collection WHERE id = ?",
            (copy_id,)).fetchone()
        if row is None:
            return f"copy {copy_id} does not exist"
        if row["status"] not in ("owned", "ordered"):
            return f"copy {copy_id} is {row['status']}, not owned"
        if row["binder_id"] is not None:
            return f"copy {copy_id} is in a binder"
        if row["box_id"] is not None:
            return f"copy {copy_id} is in a box"
        deck = DeckRepository(self.conn).holder_of(copy_id)
        if deck is not None:
            return f"copy {copy_id} is held by deck {deck['name']!r}"
        cube = DeckRepository(self.conn).cube_holder_of(copy_id)
        return f"copy {copy_id} is held by cube {cube['name']!r}"

    def _why_not_releasable(self, cube_id: int, copy_id: int) -> Optional[str]:
        """Why this cube cannot give a copy back, or None when it holds it directly."""
        if self.conn.execute(
                "SELECT 1 FROM cube_copies WHERE cube_id = ? AND collection_id = ?",
                (cube_id, copy_id)).fetchone():
            return None
        pack = self.conn.execute(
            "SELECT d.name FROM cube_packs cp JOIN deck_cards dc ON dc.deck_id = cp.deck_id "
            "JOIN decks d ON d.id = cp.deck_id WHERE cp.cube_id = ? AND dc.collection_id = ?",
            (cube_id, copy_id)).fetchone()
        if pack is not None:
            return f"copy {copy_id} is held by the cube's pack {pack['name']!r}"
        return f"the cube does not hold copy {copy_id}"

    def _exchange(self, cube_id: int, out: List[int], into: List[int]) -> None:
        """Give back the copies ``out`` and take ``into``, all or nothing; the refusal
        names every copy at fault and why."""
        if self.get(cube_id) is None:
            raise ValueError(f"cube {cube_id} not found")
        problems = [why for why in (
            *(self._why_not_releasable(cube_id, c) for c in out),
            *map(self._why_not_holdable, into)) if why]
        if problems:
            raise ValueError("; ".join(problems))
        self.conn.executemany(
            "DELETE FROM cube_copies WHERE collection_id = ?", [(c,) for c in out])
        self.conn.executemany(
            "INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)",
            [(c, cube_id) for c in into])
        self._touch(cube_id, now_iso())

    def hold_copies(self, cube_id: int, copy_ids: List[int]) -> None:
        """Take copies for the cube, all or nothing.  Each must be owned or ordered, in no
        binder or box and held by nothing."""
        self._exchange(cube_id, [], list(dict.fromkeys(copy_ids)))

    def release_copies(self, cube_id: int, copy_ids: List[int]) -> None:
        """Give copies back, all or nothing; each must be one this cube holds directly."""
        self._exchange(cube_id, list(dict.fromkeys(copy_ids)), [])

    def swap_copies(self, cube_id: int, swaps: List[Dict[str, Any]]) -> None:
        """Each swap gives back the copy ``out`` and takes the copy ``in``; either may be
        None, for a plain hold or release.  All or nothing, by the rules of ``hold_copies``
        and ``release_copies``, and no copy is named twice.  Which copy is better is the
        caller's to say.  The same swaps with ``in`` and ``out`` exchanged undo it."""
        if not isinstance(swaps, list) or not swaps:
            raise ValueError("swaps must be a list of one or more {out, in}")
        for swap in swaps:
            if not isinstance(swap, dict) or set(swap) - {"out", "in"}:
                raise ValueError("each swap must be an object with out and in")
            if any(c is not None and (not isinstance(c, int) or isinstance(c, bool))
                   for c in swap.values()):
                raise ValueError("out and in must each be a copy id or null")
            if swap.get("out") is None and swap.get("in") is None:
                raise ValueError("a swap needs out, in or both")
        out = [s["out"] for s in swaps if s.get("out") is not None]
        into = [s["in"] for s in swaps if s.get("in") is not None]
        twice = [c for c, n in Counter(out + into).items() if n > 1]
        if twice:
            raise ValueError("; ".join(f"copy {c} is named twice" for c in twice))
        self._exchange(cube_id, out, into)

    def oracle_ids_of(self, copy_ids: List[int]) -> List[str]:
        """The card of each of these copies, each card once."""
        return [r["oracle_id"] for r in self.conn.execute(
            "SELECT DISTINCT p.oracle_id FROM collection c "
            "JOIN printings p ON p.printing_id = c.printing_id "
            "WHERE c.id IN (SELECT value FROM json_each(?))", (json.dumps(copy_ids),))]

    def changed(self, cube_id: int, oracle_ids: List[str]) -> Dict[str, Any]:
        """What a write to these cards left: the cube's id, name and totals (as
        ``list_all`` counts them), and the cards' ``lines`` and ``not_on_list`` entries
        as ``document`` gives them."""
        cube = self.get(cube_id)
        self._add_totals_and_packs([cube])
        view = self.view(cube_id)
        return {"cube": {k: cube[k] for k in ("id", "name", "held", "on_order", "to_buy")},
                **{part: [e for e in view[part] if e["oracle_id"] in oracle_ids]
                   for part in ("lines", "not_on_list")}}

    def calling_for(self, oracle_id: str) -> List[Dict[str, Any]]:
        """Each cube whose list names the card, by name: the line's ``qty``, its
        ``preferred`` printing or None, and the printing of every copy of the card the
        cube or its packs hold, each as {printing_id, set_code, collector_number}."""
        def printing(row):
            return {k: row[k] for k in ("printing_id", "set_code", "collector_number")}

        held: Dict[int, List[Dict[str, Any]]] = {}
        for row in self.conn.execute(
                """SELECT h.cube_id, p.printing_id, p.set_code, p.collector_number
                     FROM (SELECT cube_id, collection_id FROM cube_copies
                           UNION ALL
                           SELECT cp.cube_id, dc.collection_id
                             FROM cube_packs cp JOIN deck_cards dc ON dc.deck_id = cp.deck_id) h
                     JOIN collection col ON col.id = h.collection_id
                     JOIN printings p ON p.printing_id = col.printing_id
                    WHERE p.oracle_id = ? ORDER BY h.collection_id""", (oracle_id,)):
            held.setdefault(row["cube_id"], []).append(printing(row))
        rows = self.conn.execute(
            """SELECT cu.id, cu.name, l.qty, p.printing_id, p.set_code, p.collector_number
                 FROM cube_lines l
                 JOIN cubes cu ON cu.id = l.cube_id
                 LEFT JOIN printings p ON p.printing_id = l.printing_id
                WHERE l.oracle_id = ?""", (oracle_id,)).fetchall()
        return sort_by_name([
            {"id": r["id"], "name": r["name"], "qty": r["qty"],
             "preferred": printing(r) if r["printing_id"] else None,
             "held": held.get(r["id"], [])}
            for r in rows])

    def lines(self, cube_id: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT l.oracle_id, c.name, l.qty, l.printing_id
                 FROM cube_lines l JOIN cards c ON c.oracle_id = l.oracle_id
                WHERE l.cube_id = ?""", (cube_id,)).fetchall()
        return sorted((dict(r) for r in rows),
                      key=lambda r: (natural_key(r["name"]), r["oracle_id"]))

    def changes(self, cube_id: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT ch.id, ch.oracle_id, c.name, ch.changed_at, ch.qty_before, ch.qty_after,
                      ch.printing_before, ch.printing_after
                 FROM cube_changes ch LEFT JOIN cards c ON c.oracle_id = ch.oracle_id
                WHERE ch.cube_id = ? ORDER BY ch.id""", (cube_id,)).fetchall()
        return [dict(r) for r in rows]

    # --- the list ---

    def _validate_line(self, oracle_id, qty, printing_id) -> None:
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
            raise ValueError(f"quantity of {oracle_id} must be a whole number of at least 1")
        if self.conn.execute(
                "SELECT 1 FROM cards WHERE oracle_id = ?", (oracle_id,)).fetchone() is None:
            raise ValueError(f"unknown card {oracle_id!r}")
        if printing_id is not None:
            row = self.conn.execute(
                "SELECT oracle_id FROM printings WHERE printing_id = ?", (printing_id,)).fetchone()
            if row is None:
                raise ValueError(f"unknown printing {printing_id!r}")
            if row["oracle_id"] != oracle_id:
                raise ValueError(
                    f"printing {printing_id!r} is not a printing of card {oracle_id!r}")

    def _log(self, cube_id, oracle_id, before, after, ts) -> None:
        if before == after:
            return
        b = before or (None, None)
        a = after or (None, None)
        self.conn.execute(
            "INSERT INTO cube_changes (cube_id, oracle_id, changed_at, qty_before, qty_after, "
            "printing_before, printing_after) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cube_id, oracle_id, ts, b[0], a[0], b[1], a[1]))

    def _current(self, cube_id) -> Dict[str, tuple]:
        return {r["oracle_id"]: (r["qty"], r["printing_id"]) for r in self.conn.execute(
            "SELECT oracle_id, qty, printing_id FROM cube_lines WHERE cube_id = ?", (cube_id,))}

    def set_list(self, cube_id: int, lines: List[Dict[str, Any]]) -> None:
        """Replace the whole list; every line is checked before any is written."""
        wanted: Dict[str, tuple] = {}
        for line in lines:
            if not isinstance(line, dict):
                raise ValueError("each line must be an object with oracle_id and qty")
            oracle_id = line.get("oracle_id")
            if oracle_id in wanted:
                raise ValueError(f"card {oracle_id!r} appears twice in the list")
            self._validate_line(oracle_id, line.get("qty"), line.get("printing_id"))
            wanted[oracle_id] = (line["qty"], line.get("printing_id"))
        before = self._current(cube_id)
        ts = now_iso()
        for oracle_id in before.keys() - wanted.keys():
            self.conn.execute("DELETE FROM cube_lines WHERE cube_id = ? AND oracle_id = ?",
                              (cube_id, oracle_id))
        for oracle_id, (qty, printing_id) in wanted.items():
            self.conn.execute(
                "INSERT INTO cube_lines (cube_id, oracle_id, qty, printing_id) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (cube_id, oracle_id) DO UPDATE SET qty = excluded.qty, "
                "printing_id = excluded.printing_id", (cube_id, oracle_id, qty, printing_id))
        for oracle_id in sorted(before.keys() | wanted.keys()):
            self._log(cube_id, oracle_id, before.get(oracle_id), wanted.get(oracle_id), ts)
        self._touch(cube_id, ts)

    def set_line(self, cube_id: int, oracle_id: str, qty: int, printing_id: Optional[str]) -> None:
        """One card's quantity and preferred printing; quantity 0 cuts the line."""
        before = self._current(cube_id).get(oracle_id)
        ts = now_iso()
        if qty == 0:
            if before is None:
                raise ValueError(f"card {oracle_id!r} is not in the cube's list")
            if printing_id is not None:
                raise ValueError("a line cut with quantity 0 takes no printing_id")
            self.conn.execute("DELETE FROM cube_lines WHERE cube_id = ? AND oracle_id = ?",
                              (cube_id, oracle_id))
            self._log(cube_id, oracle_id, before, None, ts)
        else:
            self._validate_line(oracle_id, qty, printing_id)
            self.conn.execute(
                "INSERT INTO cube_lines (cube_id, oracle_id, qty, printing_id) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (cube_id, oracle_id) DO UPDATE SET qty = excluded.qty, "
                "printing_id = excluded.printing_id", (cube_id, oracle_id, qty, printing_id))
            self._log(cube_id, oracle_id, before, (qty, printing_id), ts)
        self._touch(cube_id, ts)

    def _touch(self, cube_id, ts) -> None:
        self.conn.execute("UPDATE cubes SET updated_at = ? WHERE id = ?", (ts, cube_id))

    def set_list_from_text(self, cube_id: int, text: str) -> None:
        """Replace the list from a pasted decklist, `QTY NAME` or `QTY NAME [SET]` per line.

        `[SET]` prefers the card's first printing in that set, in collector-number order (the
        order build_from_rule uses); a line without it prefers none.  Every line that does not
        parse or match is named in one CubePasteError and nothing is written."""
        if not isinstance(text, str):
            raise ValueError("decklist must be text")
        cards = CardRepository(self.conn)
        lines: List[Dict[str, Any]] = []
        problems: List[str] = []
        for n, raw in enumerate(text.splitlines(), 1):
            raw = raw.strip()
            if not raw:
                continue
            m = re.fullmatch(r"(\d+)\s+(.+?)(?:\s*\[([^\]]+)\])?", raw)
            if m is None or int(m.group(1)) < 1:
                problems.append(f"Line {n}: expected 'QTY NAME' or 'QTY NAME [SET]': {raw}")
                continue
            qty, name, set_code = int(m.group(1)), m.group(2).strip(), m.group(3)
            found = cards.candidates_by_name(name)
            if not found:
                problems.append(f"Line {n}: card not found: {name}")
                continue
            if len({c.oracle_id for c in found}) > 1:
                problems.append(f"Line {n}: more than one card is named {name}")
                continue
            printing_id = None
            if set_code is not None:
                row = self.conn.execute(
                    "SELECT printing_id FROM printings WHERE oracle_id = ? AND set_code = ? "
                    "ORDER BY number_sortable, printing_id LIMIT 1",
                    (found[0].oracle_id, set_code.strip().lower())).fetchone()
                if row is None:
                    problems.append(f"Line {n}: {name} has no printing in set {set_code.strip()}")
                    continue
                printing_id = row["printing_id"]
            lines.append({"oracle_id": found[0].oracle_id, "qty": qty, "printing_id": printing_id})
        if problems:
            raise CubePasteError(problems)
        self.set_list(cube_id, lines)

    def build_from_rule(self, cube_id: int, set_code: str, no_basics: bool,
                        qty: Dict[str, int]) -> None:
        """Replace the list with one line per card printed in the set, at its rarity's
        quantity (0 leaves that rarity out), preferring its printing in the set, and
        keep the rule on the cube.  Afterwards the list is edited like any other."""
        if not isinstance(set_code, str) or self.conn.execute(
                "SELECT 1 FROM printings WHERE set_code = ?", (set_code.lower(),)).fetchone() is None:
            raise ValueError(f"unknown set {set_code!r}")
        set_code = set_code.lower()
        if set(qty) != set(CUBE_RARITIES) or any(
                not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in qty.values()):
            raise ValueError("qty needs a whole number of at least 0 for each of "
                             + ", ".join(CUBE_RARITIES))
        rows = self.conn.execute(
            """SELECT p.oracle_id, p.printing_id, p.rarity, c.type_line
                 FROM printings p JOIN cards c ON c.oracle_id = p.oracle_id
                WHERE p.set_code = ?
                ORDER BY p.number_sortable, p.printing_id""", (set_code,)).fetchall()
        lines: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            if r["oracle_id"] in lines:
                continue
            if no_basics and (r["type_line"] or "").startswith("Basic") \
                    and "Land" in r["type_line"]:
                continue
            if r["rarity"] not in qty:
                raise ValueError(
                    f"printing {r['printing_id']!r} in {set_code} has rarity {r['rarity']!r}, "
                    "which the rule has no quantity for")
            if qty[r["rarity"]] == 0:
                continue
            lines[r["oracle_id"]] = {"oracle_id": r["oracle_id"], "qty": qty[r["rarity"]],
                                     "printing_id": r["printing_id"]}
        self.set_list(cube_id, list(lines.values()))
        self.conn.execute(
            "UPDATE cubes SET rule_set_code = ?, rule_no_basics = ?, rule_common = ?, "
            "rule_uncommon = ?, rule_rare = ?, rule_mythic = ? WHERE id = ?",
            (set_code, int(no_basics), *(qty[r] for r in CUBE_RARITIES), cube_id))
