"""Database schema and migrations."""

import re
import sqlite3

from mtg_collector.db.collector_number import number_sortable
from mtg_collector.db.enrich import (
    CK_PRICE_SQL,
    PRINTING_IS_FOIL,
    TCG_PRICE_SQL,
    enrich_price_joins,
)

SCHEMA_VERSION = 77


class SchemaIntegrityError(Exception):
    """Raised when the recorded schema version does not match the objects on disk."""

# Tables whose data can be served from an ATTACHed shared DB via temp views.
SHARED_TABLES = [
    "cards", "sets", "printings", "prices", "price_fetch_log",
    "mtgjson_uuid_map", "mtgjson_printings", "mtgjson_booster_sheets",
    "mtgjson_booster_configs", "mtgjson_decks", "sealed_products",
    "sealed_product_cards", "sealed_prices", "tcgplayer_groups",
    "edhrec_recommendations", "price_history_floor", "price_lost_days",
]
SHARED_VIEWS = ["latest_prices", "latest_sealed_prices"]
# Virtual tables cannot be shadowed by a temp view (MATCH does not push through
# one), so cards_fts is reached by plain name resolution instead: a tenant file
# holds none, and SQLite falls through temp -> main -> shared.
SHARED_VIRTUAL = ["cards_fts"]

CUBES_SQL = """
-- Cubes: a named container with a list of cards (by oracle_id, any printing fills a
-- line), optionally generated once from a set rule that the cube then keeps as where
-- its list came from.  A cube holds copies in cube_copies (CUBE_COPIES_SQL).  The rule columns are all set or all
-- NULL.  A line's preferred printing must be a printing of the line's card: the
-- catalogue is ATTACHed in split-DB mode where foreign keys cannot see it, so
-- CubeRepository checks that one before writing.
CREATE TABLE IF NOT EXISTS cubes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE CHECK (name <> ''),
    description TEXT,
    storage_location TEXT,
    -- The order the cube's cards are kept in (`order` to callers): what a pull list goes by.
    card_order TEXT NOT NULL DEFAULT 'name' CHECK (card_order IN ('name', 'rarity')),
    rule_set_code TEXT,
    rule_no_basics INTEGER CHECK (rule_no_basics IN (0, 1)),
    rule_common INTEGER CHECK (rule_common >= 0),
    rule_uncommon INTEGER CHECK (rule_uncommon >= 0),
    rule_rare INTEGER CHECK (rule_rare >= 0),
    rule_mythic INTEGER CHECK (rule_mythic >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK ((rule_set_code IS NULL) = (rule_no_basics IS NULL)
       AND (rule_set_code IS NULL) = (rule_common IS NULL)
       AND (rule_set_code IS NULL) = (rule_uncommon IS NULL)
       AND (rule_set_code IS NULL) = (rule_rare IS NULL)
       AND (rule_set_code IS NULL) = (rule_mythic IS NULL))
);
CREATE TABLE IF NOT EXISTS cube_lines (
    cube_id INTEGER NOT NULL REFERENCES cubes(id) ON DELETE CASCADE,
    oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
    qty INTEGER NOT NULL CHECK (qty >= 1),
    printing_id TEXT REFERENCES printings(printing_id),
    PRIMARY KEY (cube_id, oracle_id)
);
CREATE TABLE IF NOT EXISTS cube_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cube_id INTEGER NOT NULL REFERENCES cubes(id) ON DELETE CASCADE,
    oracle_id TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    qty_before INTEGER,
    qty_after INTEGER,
    printing_before TEXT,
    printing_after TEXT
);
CREATE INDEX IF NOT EXISTS idx_cube_changes_cube ON cube_changes(cube_id, id);
"""

# A cube's metadata: a flat map its owner's clients set and the server never
# interprets.  One row per key, so the store holds the shape (a non-empty key and a
# string, finite number or boolean) for every writer, and list_cubes' filter is found
# through idx_cube_metadata_match.  `type` is the JSON type, which tells true from 1;
# `value` has no declared type, so an integer stays an integer and "2" never equals 2.
CUBE_METADATA_SQL = """
CREATE TABLE IF NOT EXISTS cube_metadata (
    cube_id INTEGER NOT NULL REFERENCES cubes(id) ON DELETE CASCADE,
    key TEXT NOT NULL CHECK (key <> ''),
    type TEXT NOT NULL CHECK (type IN ('string', 'number', 'boolean')),
    value NOT NULL,
    PRIMARY KEY (cube_id, key),
    CHECK (CASE type
        WHEN 'string' THEN typeof(value) = 'text'
        WHEN 'number' THEN typeof(value) IN ('integer', 'real')
                       AND value > -9e999 AND value < 9e999
        ELSE typeof(value) = 'integer' AND value IN (0, 1) END)
);
CREATE INDEX IF NOT EXISTS idx_cube_metadata_match ON cube_metadata(key, type, value, cube_id);
"""

USER_SCHEMA_SQL = """

-- Orders (TCGPlayer, Card Kingdom, etc.)
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_number TEXT,
    source TEXT,            -- 'tcgplayer', 'cardkingdom', 'other'
    seller_name TEXT,
    order_date TEXT,
    subtotal REAL,
    shipping REAL,
    tax REAL,
    total REAL,
    shipping_status TEXT CHECK (shipping_status IN ('not_confirmed', 'shipped', 'canceled')),
    estimated_delivery TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    tracking_number TEXT,
    tracking_url TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_number ON orders(order_number);

-- Deck state lookup table
CREATE TABLE IF NOT EXISTS deck_states (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO deck_states (id, name, description, sort_order) VALUES
    (1, 'idea', 'Brainstorming space for deck ideas', 0),
    (2, 'ready', 'Finished list, ready to collect', 1),
    (3, 'constructed', 'Physically built deck', 2);

-- Deck groups: a named container a set of decks is managed through (a cube's
-- packs).  Membership is by name: decks.deck_group holds the group's name, and
-- DeckGroupRepository.update renames both in one transaction.
CREATE TABLE IF NOT EXISTS deck_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE CHECK (name <> ''),
    description TEXT,
    format TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Decks (physical deck groupings)
CREATE TABLE IF NOT EXISTS decks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    format TEXT,
    is_precon INTEGER NOT NULL DEFAULT 0,
    sleeve_color TEXT,
    deck_box TEXT,
    storage_location TEXT,
    origin_set_code TEXT,
    origin_theme TEXT,
    origin_variation INTEGER,
    state_id INTEGER NOT NULL DEFAULT 1 REFERENCES deck_states(id),
    commander_oracle_id TEXT REFERENCES cards(oracle_id),
    commander_printing_id TEXT REFERENCES printings(printing_id),
    plan TEXT,
    sub_plans TEXT,
    deck_group TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decks_group ON decks(deck_group);

-- Expected card lists for precon/Jumpstart decks
CREATE TABLE IF NOT EXISTS deck_expected_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
    printing_id TEXT NOT NULL REFERENCES printings(printing_id),
    zone TEXT NOT NULL DEFAULT 'mainboard',
    quantity INTEGER NOT NULL DEFAULT 1,
    finish TEXT
);
CREATE INDEX IF NOT EXISTS idx_deck_expected_deck ON deck_expected_cards(deck_id);
-- One line a printing, zone and finish; COALESCE, or two rows of no finish would both stand.
CREATE UNIQUE INDEX IF NOT EXISTS idx_deck_expected_line
    ON deck_expected_cards(deck_id, printing_id, zone, COALESCE(finish, ''));

-- Deck card membership (join table — replaces collection.deck_id)
CREATE TABLE IF NOT EXISTS deck_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
    printing_id TEXT NOT NULL REFERENCES printings(printing_id),
    collection_id INTEGER REFERENCES collection(id) ON DELETE SET NULL,
    zone TEXT NOT NULL DEFAULT 'mainboard'
        CHECK(zone IN ('mainboard', 'sideboard', 'commander')),
    quantity INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_deck_cards_deck ON deck_cards(deck_id);
CREATE INDEX IF NOT EXISTS idx_deck_cards_collection ON deck_cards(collection_id);
-- A copy is in at most one deck, whatever the deck's state (NULL rows are expected-list placeholders)
CREATE UNIQUE INDEX IF NOT EXISTS idx_deck_cards_one_deck_per_copy ON deck_cards(collection_id) WHERE collection_id IS NOT NULL;

-- Binders (physical binder groupings)
CREATE TABLE IF NOT EXISTS binders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    color TEXT,
    binder_type TEXT,
    storage_location TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    slots_per_page INTEGER NOT NULL DEFAULT 9 CHECK(slots_per_page > 0)
);

-- Boxes (physical containers for copies, like binders)
CREATE TABLE IF NOT EXISTS boxes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Collection views (saved filter criteria)
CREATE TABLE IF NOT EXISTS collection_views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    filters_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- User's collection (one row per physical card owned)
CREATE TABLE IF NOT EXISTS collection (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    printing_id TEXT NOT NULL REFERENCES printings(printing_id),
    finish TEXT NOT NULL CHECK(finish IN ('nonfoil', 'foil', 'etched')),
    condition TEXT NOT NULL DEFAULT 'Near Mint'
        CHECK(condition IN ('Near Mint', 'Lightly Played', 'Moderately Played', 'Heavily Played', 'Damaged')),
    language TEXT NOT NULL DEFAULT 'English',
    purchase_price REAL,
    acquired_at TEXT NOT NULL,  -- ISO 8601 timestamp
    source TEXT NOT NULL,       -- 'photo_ingest', 'moxfield_import', 'archidekt_import', 'deckbox_import', 'manual'
    source_image TEXT,          -- file path of the source image (for photo-based ingestion)
    notes TEXT,
    tags TEXT,                  -- JSON array or comma-separated
    tradelist INTEGER DEFAULT 0,
    is_alter INTEGER DEFAULT 0,
    proxy INTEGER DEFAULT 0,
    signed INTEGER DEFAULT 0,
    misprint INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'owned'
        CHECK(status IN ('owned', 'ordered', 'listed', 'sold', 'removed', 'traded', 'gifted', 'lost')),
    sale_price REAL,
    order_id INTEGER REFERENCES orders(id),
    binder_id INTEGER REFERENCES binders(id) ON DELETE SET NULL,
    batch_id INTEGER REFERENCES batches(id),
    -- Denormalised copy of printings.card_name, which is itself a copy of
    -- cards.name.  It exists so the default collection sort can be served by
    -- an index: /api/collection's owned template drives from `collection`, so
    -- no index on `printings` can order it, and reading the name across the
    -- join costs a temp B-tree over the whole result before LIMIT takes 250.
    -- See idx_collection_card_name below.
    card_name TEXT,
    -- Where the copy sits inside its binder; both NULL when nobody has said.
    -- Cleared by collection_position_follows_binder when binder_id changes.
    binder_page INTEGER CHECK(binder_page > 0),
    binder_slot INTEGER CHECK(binder_slot > 0),
    -- The box holding this copy.  A copy is in at most one binder or box.
    box_id INTEGER REFERENCES boxes(id) ON DELETE SET NULL
        CHECK (box_id IS NULL OR binder_id IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_collection_binder ON collection(binder_id);
-- Partial, so it serves box_id = ? and is never picked for box_id IS NULL.
CREATE INDEX IF NOT EXISTS idx_collection_box ON collection(box_id) WHERE box_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_collection_batch ON collection(batch_id);
-- The default collection page's whole ORDER BY *and* GROUP BY, in one scan.
-- The trailing columns are the owned template's row-identity key, so grouping
-- and ordering are both satisfied by reading this index in order and LIMIT
-- stops it after 250 groups.  Measured on 110,018 printings / 121,020 owned
-- copies: 6.6 s -> 28 ms for the first page, 12.5 s -> 50 ms for expand=copies.
-- Drop a column and the grouping needs its own sort again, which is the whole
-- cost this removes.
CREATE INDEX IF NOT EXISTS idx_collection_card_name
    ON collection(card_name, printing_id, finish, condition, status, order_id);

-- Status audit log (append-only)
CREATE TABLE IF NOT EXISTS status_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_id INTEGER NOT NULL REFERENCES collection(id) ON DELETE CASCADE,
    from_status TEXT,
    to_status TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_status_log_collection ON status_log(collection_id);

-- Movement audit log (append-only — tracks deck/binder assignment changes)
CREATE TABLE IF NOT EXISTS movement_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_id INTEGER NOT NULL REFERENCES collection(id) ON DELETE CASCADE,
    from_deck_id INTEGER REFERENCES decks(id),
    to_deck_id INTEGER REFERENCES decks(id),
    from_binder_id INTEGER REFERENCES binders(id),
    to_binder_id INTEGER REFERENCES binders(id),
    from_zone TEXT,
    to_zone TEXT,
    changed_at TEXT NOT NULL,
    note TEXT,
    -- No REFERENCES: history outlives a deleted box.
    from_box_id INTEGER,
    to_box_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_movement_log_collection ON movement_log(collection_id);

-- Wishlist (separate entity — can be oracle-level or printing-specific)
CREATE TABLE IF NOT EXISTS wishlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
    printing_id TEXT REFERENCES printings(printing_id),  -- NULL = "any printing"
    max_price REAL,
    priority INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    added_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    fulfilled_at TEXT  -- set when the want is satisfied
);
CREATE INDEX IF NOT EXISTS idx_wishlist_oracle ON wishlist(oracle_id);
CREATE INDEX IF NOT EXISTS idx_wishlist_printing ON wishlist(printing_id);

-- Ingest cache: OCR + Claude results by image MD5
CREATE TABLE IF NOT EXISTS ingest_cache (
    image_md5 TEXT PRIMARY KEY,
    image_path TEXT NOT NULL,
    ocr_result TEXT NOT NULL,       -- JSON array of {text, bbox, confidence}
    claude_result TEXT,             -- JSON array of card dicts from Claude
    agent_trace TEXT,               -- JSON array of trace strings from the agent run
    api_usage TEXT,                 -- JSON dict of token usage by model {haiku/sonnet/opus: {input, output}}
    created_at TEXT NOT NULL
);

-- Batches: group cards from any ingestion flow
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_uuid TEXT NOT NULL UNIQUE,
    name TEXT,
    deck_id INTEGER REFERENCES decks(id),
    deck_zone TEXT,
    card_count INTEGER NOT NULL DEFAULT 0,
    batch_type TEXT NOT NULL DEFAULT 'corner',
    product_type TEXT,
    set_code TEXT,
    notes TEXT,
    order_id INTEGER REFERENCES orders(id),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    opened_sealed TEXT              -- JSON: what opening took from the sealed collection, for undo
);
CREATE INDEX IF NOT EXISTS idx_batches_type ON batches(batch_type);
CREATE INDEX IF NOT EXISTS idx_batches_order ON batches(order_id);

-- Ingest lineage: track which card came from which image
CREATE TABLE IF NOT EXISTS ingest_lineage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_id INTEGER NOT NULL REFERENCES collection(id),
    image_md5 TEXT NOT NULL,
    image_path TEXT NOT NULL,
    card_index INTEGER NOT NULL,
    batch_id INTEGER REFERENCES batches(id),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_lineage_md5 ON ingest_lineage(image_md5);
CREATE INDEX IF NOT EXISTS idx_lineage_collection ON ingest_lineage(collection_id);
CREATE INDEX IF NOT EXISTS idx_lineage_batch ON ingest_lineage(batch_id);

-- Ingest images: persistent ingest pipeline state
CREATE TABLE IF NOT EXISTS ingest_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    md5 TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'READY_FOR_OCR'
        CHECK(status IN ('READY_FOR_OCR','PROCESSING','READY_FOR_DISAMBIGUATION','DONE','ERROR','INGESTED')),
    mode TEXT,
    set_hint TEXT,
    ocr_result TEXT,
    claude_result TEXT,
    agent_trace TEXT,               -- JSON array of trace strings from the agent run
    api_usage TEXT,                 -- JSON dict of token usage by model {haiku/sonnet/opus: {input, output}}
    scryfall_matches TEXT,
    crops TEXT,
    disambiguated TEXT,
    names_data TEXT,
    names_disambiguated TEXT,
    user_card_edits TEXT,
    confirmed_finishes TEXT,
    picked_by_person TEXT,          -- JSON per card slot: true where a person chose
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ingest_images_status ON ingest_images(status);

-- Global settings (key-value pairs)
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_collection_printing ON collection(printing_id);
CREATE INDEX IF NOT EXISTS idx_collection_source ON collection(source);
CREATE INDEX IF NOT EXISTS idx_collection_status ON collection(status);

-- User's sealed product collection (one row per acquisition)
CREATE TABLE IF NOT EXISTS sealed_collection (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sealed_product_uuid TEXT NOT NULL REFERENCES sealed_products(uuid),
    quantity INTEGER NOT NULL DEFAULT 1,
    condition TEXT DEFAULT 'Near Mint',
    purchase_price REAL,
    purchase_date TEXT,
    source TEXT,
    seller_name TEXT,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'owned'
        CHECK (status IN ('owned', 'listed', 'sold', 'traded', 'gifted', 'opened')),
    sale_price REAL,
    added_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sealed_collection_product ON sealed_collection(sealed_product_uuid);
CREATE INDEX IF NOT EXISTS idx_sealed_collection_status ON sealed_collection(status);

-- Denormalized sealed collection view
CREATE VIEW IF NOT EXISTS sealed_collection_view AS
SELECT
    sc.id, sc.quantity, sc.condition, sc.purchase_price, sc.purchase_date,
    sc.source, sc.seller_name, sc.notes, sc.status, sc.sale_price, sc.added_at,
    sp.uuid, sp.name, sp.set_code, sp.category, sp.subtype,
    sp.tcgplayer_product_id, sp.card_count, sp.release_date,
    sp.purchase_url_tcgplayer, sp.purchase_url_cardkingdom,
    s.set_name, s.set_type, s.released_at AS set_released_at
FROM sealed_collection sc
JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid
LEFT JOIN sets s ON sp.set_code = s.set_code;

-- Denormalized collection view
CREATE VIEW IF NOT EXISTS collection_view AS
SELECT
    c.id,
    card.name,
    s.set_name,
    p.set_code,
    p.collector_number,
    p.rarity,
    p.promo,
    c.finish,
    c.condition,
    c.language,
    card.type_line,
    card.mana_cost,
    card.cmc,
    card.colors,
    card.color_identity,
    p.artist,
    c.purchase_price,
    c.acquired_at,
    c.source,
    c.source_image,
    c.notes,
    c.tags,
    c.tradelist,
    c.status,
    c.sale_price,
    c.printing_id,
    p.oracle_id,
    c.order_id,
    dc.deck_id,
    dc.zone AS deck_zone,
    c.binder_id,
    c.batch_id,
    d.name AS deck_name,
    ds.name AS deck_state,
    b.name AS binder_name,
    bat.name AS batch_name
FROM collection c
JOIN printings p ON c.printing_id = p.printing_id
JOIN cards card ON p.oracle_id = card.oracle_id
JOIN sets s ON p.set_code = s.set_code
LEFT JOIN deck_cards dc ON dc.collection_id = c.id
LEFT JOIN decks d ON dc.deck_id = d.id
LEFT JOIN deck_states ds ON d.state_id = ds.id
LEFT JOIN binders b ON c.binder_id = b.id
LEFT JOIN batches bat ON c.batch_id = bat.id;
"""

SHARED_SCHEMA_SQL = """
-- Abstract cards (oracle-level, cached from Scryfall)
CREATE TABLE IF NOT EXISTS cards (
    oracle_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type_line TEXT,
    mana_cost TEXT,
    cmc REAL,
    oracle_text TEXT,
    colors TEXT,           -- JSON array: ["R", "G"]
    color_identity TEXT,   -- JSON array
    keywords TEXT,         -- JSON array: ["Flying", "Trample"]
    legalities TEXT        -- JSON object: {"standard": "legal", ...}
);

-- Sets (cached from Scryfall)
CREATE TABLE IF NOT EXISTS sets (
    set_code TEXT PRIMARY KEY,
    set_name TEXT NOT NULL,
    set_type TEXT,
    released_at TEXT,
    digital INTEGER NOT NULL DEFAULT 0,  -- 1 if MTGO/Arena-only set
    cards_fetched_at TEXT,  -- NULL = card list not cached, otherwise ISO timestamp
    -- Where the base set ends and boosterfun begins, and how big the set is in
    -- total.  Both are stored rather than derived: the base/boosterfun boundary
    -- cannot be read off the treatment columns, because frame_effects=["legendary"]
    -- is an ordinary base-set frame and any rule keyed on frame_effects puts fin's
    -- boundary at #6 instead of #309.  Populated at ingest only -- base_set_size
    -- from MTGJSON's baseSetSize, total_set_size from Scryfall's card_count.
    -- NULL is permanent and legitimate for a set with no AllPrintings match; the
    -- UI hides the completion bar rather than rendering 0/0.
    base_set_size INTEGER,
    total_set_size INTEGER
);

-- Specific printings
CREATE TABLE IF NOT EXISTS printings (
    printing_id TEXT PRIMARY KEY,  -- Externally-defined ID (Scryfall printing UUID)
    oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
    set_code TEXT NOT NULL REFERENCES sets(set_code),
    collector_number TEXT NOT NULL,
    rarity TEXT,
    frame_effects TEXT,    -- JSON array
    border_color TEXT,
    full_art INTEGER,
    promo INTEGER,
    promo_types TEXT,      -- JSON array
    finishes TEXT,         -- JSON array (what finishes exist for this printing)
    artist TEXT,
    image_uri TEXT,
    raw_json TEXT,         -- Full Scryfall API response as JSON (for semantic search, etc.)
    power TEXT,
    toughness TEXT,
    loyalty TEXT,
    layout TEXT,
    flavor_text TEXT,
    flavor_name TEXT,
    watermark TEXT,
    digital INTEGER DEFAULT 0,
    reserved INTEGER DEFAULT 0,
    reprint INTEGER DEFAULT 0,
    produced_mana TEXT,    -- JSON array
    games TEXT,            -- JSON array: ["paper", "mtgo", "arena"]
    face0_mana_cost TEXT,
    face1_mana_cost TEXT,
    defense TEXT,
    face1_power TEXT,
    face1_toughness TEXT,
    face1_loyalty TEXT,
    face1_defense TEXT,
    -- Denormalised copy of cards.name, so the collection's default sort can be
    -- served by an index.  See idx_printings_card_name below for why this has
    -- to live on printings rather than being read across the join.
    card_name TEXT,
    -- collector_number encoded as an integer that sorts, computed at ingest.
    -- See mtg_collector/db/collector_number.py for the encoding, and
    -- idx_printings_set_sortable below for why the column has to exist.
    number_sortable INTEGER,
    -- What the printing is priced at with no copy behind it, so that a price
    -- order can be read off an index.  Kept by refresh_printing_prices().
    price_tcg REAL,
    price_ck REAL,
    UNIQUE(set_code, collector_number)
);

-- EDHREC recommendations (popularity data per commander)
CREATE TABLE IF NOT EXISTS edhrec_recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    commander_oracle_id TEXT NOT NULL,
    card_oracle_id TEXT NOT NULL,
    inclusion_rate REAL,
    rank INTEGER,
    synergy_score REAL,
    fetched_at TEXT NOT NULL,
    FOREIGN KEY (commander_oracle_id) REFERENCES cards(oracle_id),
    FOREIGN KEY (card_oracle_id) REFERENCES cards(oracle_id),
    UNIQUE(commander_oracle_id, card_oracle_id)
);
CREATE INDEX IF NOT EXISTS idx_edhrec_commander ON edhrec_recommendations(commander_oracle_id);

-- MTGJSON UUID → (set_code, collector_number) mapping
CREATE TABLE IF NOT EXISTS mtgjson_uuid_map (
    uuid TEXT PRIMARY KEY,
    set_code TEXT NOT NULL,
    collector_number TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uuid_map_card ON mtgjson_uuid_map(set_code, collector_number);

-- Price time series (append-only)
CREATE TABLE IF NOT EXISTS prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    set_code TEXT NOT NULL,
    collector_number TEXT NOT NULL,
    source TEXT NOT NULL,        -- 'cardkingdom', 'tcgplayer'
    price_type TEXT NOT NULL,    -- 'normal', 'foil'
    price REAL NOT NULL,
    observed_at TEXT NOT NULL,   -- date string YYYY-MM-DD
    UNIQUE(set_code, collector_number, source, price_type, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_prices_date ON prices(observed_at);
CREATE INDEX IF NOT EXISTS idx_prices_card ON prices(set_code, collector_number, source, price_type);

-- Price fetch audit log
CREATE TABLE IF NOT EXISTS price_fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at TEXT NOT NULL,
    source_file TEXT,
    dates_imported TEXT,         -- JSON array of date strings
    uuid_total INTEGER,
    uuid_mapped INTEGER,
    uuid_unmapped INTEGER,
    rows_inserted INTEGER
);

-- The first day the price series is to be complete from: one row, set by
-- `mtg data price-backfill --since`.
CREATE TABLE IF NOT EXISTS price_history_floor (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    since TEXT NOT NULL
);

-- Days no source holds prices for.  They get no `prices` rows.
CREATE TABLE IF NOT EXISTS price_lost_days (
    observed_date TEXT PRIMARY KEY,
    recorded_at TEXT NOT NULL
);

-- Latest prices (materialized from prices table after each import)
CREATE TABLE IF NOT EXISTS latest_prices (
    set_code TEXT NOT NULL,
    collector_number TEXT NOT NULL,
    source TEXT NOT NULL,
    price_type TEXT NOT NULL,
    price REAL NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (set_code, collector_number, source, price_type)
);
CREATE INDEX IF NOT EXISTS idx_latest_prices_card ON latest_prices(set_code, collector_number);

-- MTGJSON card printings (imported from AllPrintings.json)
CREATE TABLE IF NOT EXISTS mtgjson_printings (
    uuid            TEXT PRIMARY KEY,
    printing_id     TEXT,
    name            TEXT NOT NULL,
    set_code        TEXT NOT NULL,
    number          TEXT NOT NULL,
    rarity          TEXT,
    border_color    TEXT,
    is_full_art     INTEGER DEFAULT 0,
    frame_effects   TEXT,
    ck_url          TEXT,
    ck_url_foil     TEXT,
    imported_at     TEXT NOT NULL,
    -- MTGJSON's `side`: 'a' for the front face of a multi-face card, 'b'/'c'/'d'
    -- for the rest, NULL for a single-faced one.  printing_id is NOT unique here
    -- -- every face carries the same Scryfall id with its own Card Kingdom link
    -- -- so this is the only column that says which row is the card you see.
    -- Read it through mtg_collector/db/mtgjson_faces.py, never by hand.
    --
    -- Declared last, matching where ALTER TABLE ADD COLUMN put it on deployed
    -- databases.  Catalogue copies (`mtg db split`, `tenant legacy-migrate`)
    -- now pair columns by name (db/table_copy.py, sp-63y52k), so order no
    -- longer decides correctness; it was a positional copy that swapped
    -- sets.digital and sets.cards_fetched_at on prod.
    side            TEXT
);
-- Carries the whole of the front-face resolution in mtgjson_faces:
-- seek on printing_id, then side then uuid already in order, so the
-- ORDER BY costs no sorter.  set_browse's plan test asserts on that.
CREATE INDEX IF NOT EXISTS idx_mtgjson_printing ON mtgjson_printings(printing_id, side, uuid);
CREATE INDEX IF NOT EXISTS idx_mtgjson_set ON mtgjson_printings(set_code);

-- MTGJSON booster sheet entries (uuid/weight per sheet)
CREATE TABLE IF NOT EXISTS mtgjson_booster_sheets (
    id          INTEGER PRIMARY KEY,
    set_code    TEXT NOT NULL,
    product     TEXT NOT NULL,
    sheet_name  TEXT NOT NULL,
    is_foil     INTEGER DEFAULT 0,
    uuid        TEXT NOT NULL,
    weight      INTEGER NOT NULL,
    FOREIGN KEY (uuid) REFERENCES mtgjson_printings(uuid)
);
CREATE INDEX IF NOT EXISTS idx_booster_sheet_lookup ON mtgjson_booster_sheets(set_code, product, sheet_name);

-- MTGJSON booster variant configurations
CREATE TABLE IF NOT EXISTS mtgjson_booster_configs (
    id              INTEGER PRIMARY KEY,
    set_code        TEXT NOT NULL,
    product         TEXT NOT NULL,
    variant_index   INTEGER NOT NULL,
    variant_weight  INTEGER NOT NULL,
    sheet_name      TEXT NOT NULL,
    card_count      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_config_set_product ON mtgjson_booster_configs(set_code, product);

-- Preconstructed / Jumpstart decklists imported from MTGJSON `decks`.
-- Drives the "import known decklist" picker in the New Deck modal.
-- `base_name` strips a trailing variant marker ("Angels (1)" -> "Angels", "Courageous 1" -> "Courageous")
-- when sibling decks with the same stem exist in the same set; otherwise base_name = name and variation is NULL.
CREATE TABLE IF NOT EXISTS mtgjson_decks (
    set_code     TEXT NOT NULL,
    name         TEXT NOT NULL,
    base_name    TEXT NOT NULL,
    variation    INTEGER,
    type         TEXT,           -- 'Jumpstart', 'Commander Deck', 'Theme Deck', ...
    release_date TEXT,
    main_count   INTEGER NOT NULL DEFAULT 0,
    deck_data    TEXT NOT NULL,  -- JSON: {mainBoard: [{uuid,count,isFoil?}], sideBoard, commander}
    PRIMARY KEY (set_code, name)
);
CREATE INDEX IF NOT EXISTS idx_mtgjson_decks_type ON mtgjson_decks(type);
CREATE INDEX IF NOT EXISTS idx_mtgjson_decks_set_type ON mtgjson_decks(set_code, type);
CREATE INDEX IF NOT EXISTS idx_printings_oracle ON printings(oracle_id);
CREATE INDEX IF NOT EXISTS idx_printings_set ON printings(set_code);
CREATE INDEX IF NOT EXISTS idx_cards_name ON cards(name);

-- The collection's default sort, in one index scan.
--
-- /api/collection groups by p.printing_id, which pins printings as the driving
-- table: cards can never become the outer loop, so idx_cards_name can never
-- serve `ORDER BY card.name` no matter what the tiebreak is.  Measured at
-- catalogue scale (109,976 rows) the plan ended in USE TEMP B-TREE FOR ORDER BY
-- and the page query took 2.3 s — with the tiebreak, and also without it.
--
-- Sorting on the denormalised p.card_name and *also* leading the GROUP BY with
-- it lets this one index satisfy the grouping and the ordering together, and
-- LIMIT then stops the scan early: 2.3 s -> 8.8 ms.  Both halves are needed;
-- denormalising while still grouping by p.printing_id alone measured 2.4 s.
CREATE INDEX IF NOT EXISTS idx_printings_card_name ON printings(card_name, printing_id);

-- A bare-word search matches flavor names too; few printings have one.
CREATE INDEX IF NOT EXISTS idx_printings_flavor_name
    ON printings(flavor_name, printing_id) WHERE flavor_name IS NOT NULL;

-- A set in binder order, in one index scan.
--
-- The binder grid is `WHERE set_code = ? ORDER BY number_sortable`, closed on
-- printing_id so the order is total (number_sortable is not unique within a
-- set: `A-150e` and anything else exotic share the `other` bucket).  Closing on
-- printing_id is also what keeps paging honest — see idx_printings_card_name
-- above and de-3qg.
--
-- printing_id is the third column for that reason.  Without it the plan reads
-- SEARCH ... USING INDEX idx_printings_set_sortable (set_code=?) followed by
-- USE TEMP B-TREE FOR RIGHT PART OF ORDER BY: SQLite satisfies the leading
-- terms from the index and then sorts each group of equal number_sortable by
-- hand.  With it, the whole ORDER BY comes off the index and LIMIT stops the
-- scan early.
--
-- The tiebreak must invert with the sort, as everywhere else here: SQLite only
-- scans an index backwards when every ORDER BY term inverts together.
CREATE INDEX IF NOT EXISTS idx_printings_set_sortable
    ON printings(set_code, number_sortable, printing_id);

-- One index for each order a broad search for unowned cards is read in
-- (routes/collection.py), so that a page stops at its last row.
CREATE INDEX IF NOT EXISTS idx_printings_price_tcg ON printings(price_tcg, card_name, printing_id);
CREATE INDEX IF NOT EXISTS idx_printings_price_ck ON printings(price_ck, card_name, printing_id);
CREATE INDEX IF NOT EXISTS idx_printings_set_name ON printings(set_code, card_name, printing_id);
CREATE INDEX IF NOT EXISTS idx_printings_rarity_name ON printings(
    (CASE rarity WHEN 'common' THEN 0 WHEN 'uncommon' THEN 1 WHEN 'rare' THEN 2 WHEN 'mythic' THEN 3 ELSE 4 END),
    card_name, printing_id);
CREATE INDEX IF NOT EXISTS idx_printings_number_name
    ON printings(CAST(collector_number AS INTEGER), card_name, printing_id);
-- The + is what keeps these to that walk, which writes it too: without it a
-- filter such as mv=3 takes them, and reads the catalogue for an owned page.
CREATE INDEX IF NOT EXISTS idx_cards_cmc ON cards((+cmc), name);
CREATE INDEX IF NOT EXISTS idx_cards_type ON cards((+type_line), name);
CREATE INDEX IF NOT EXISTS idx_cards_color ON cards((+color_identity), name);

-- Full-text search on cards (external content mode — no data duplication)
CREATE VIRTUAL TABLE IF NOT EXISTS cards_fts USING fts5(
    name, type_line, oracle_text,
    content='cards', content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

-- Sealed product reference data (imported from MTGJSON AllPrintings.json)
CREATE TABLE IF NOT EXISTS sealed_products (
    uuid TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    set_code TEXT NOT NULL,
    category TEXT NOT NULL,
    subtype TEXT,
    tcgplayer_product_id TEXT,
    card_count INTEGER,
    product_size INTEGER,
    release_date TEXT,
    purchase_url_tcgplayer TEXT,
    purchase_url_cardkingdom TEXT,
    contents_json TEXT,
    imported_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'mtgjson',
    FOREIGN KEY (set_code) REFERENCES sets(set_code)
);
CREATE INDEX IF NOT EXISTS idx_sealed_products_set ON sealed_products(set_code);
CREATE INDEX IF NOT EXISTS idx_sealed_products_tcg ON sealed_products(tcgplayer_product_id);
CREATE INDEX IF NOT EXISTS idx_sealed_products_category ON sealed_products(category);

-- Pre-resolved card contents for sealed products (populated during MTGJSON import)
CREATE TABLE IF NOT EXISTS sealed_product_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sealed_product_uuid TEXT NOT NULL REFERENCES sealed_products(uuid),
    mtgjson_uuid TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    is_foil INTEGER NOT NULL DEFAULT 0,
    zone TEXT,
    source_type TEXT NOT NULL,
    source_name TEXT
);
CREATE INDEX IF NOT EXISTS idx_spc_product ON sealed_product_cards(sealed_product_uuid);

-- Sealed product prices (time series from TCGCSV)
CREATE TABLE IF NOT EXISTS sealed_prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tcgplayer_product_id TEXT NOT NULL,
    low_price REAL,
    mid_price REAL,
    high_price REAL,
    market_price REAL,
    direct_low_price REAL,
    observed_at TEXT NOT NULL,
    UNIQUE(tcgplayer_product_id, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_sealed_prices_product ON sealed_prices(tcgplayer_product_id);
CREATE INDEX IF NOT EXISTS idx_sealed_prices_date ON sealed_prices(observed_at);

-- TCGCSV group mapping (set_code -> tcgplayer groupId)
CREATE TABLE IF NOT EXISTS tcgplayer_groups (
    group_id INTEGER PRIMARY KEY,
    set_code TEXT,
    name TEXT NOT NULL,
    abbreviation TEXT,
    published_on TEXT,
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tcgplayer_groups_abbr ON tcgplayer_groups(abbreviation);

-- Latest sealed prices view: most recent row PER product (same per-key semantics
-- as latest_prices). A global MAX(observed_at) would drop any product missing from
-- the newest fetch even though it has usable price history.
-- UNIQUE(tcgplayer_product_id, observed_at) makes ties impossible, so this yields
-- exactly one row per product that has any price row.
CREATE VIEW IF NOT EXISTS latest_sealed_prices AS
SELECT tcgplayer_product_id, low_price, mid_price, high_price,
       market_price, direct_low_price, observed_at
FROM sealed_prices p
WHERE p.observed_at = (
    SELECT MAX(p2.observed_at) FROM sealed_prices p2
    WHERE p2.tcgplayer_product_id = p.tcgplayer_product_id
);
"""

# The growth cache, kept as its own constant because _migrate_v46_to_v47 applies
# the identical text.  The triggers below are load-bearing for correctness — a
# copy that drifted from this one would leave an upgraded database serving a
# stored series that never notices the collection changing.
GROWTH_CACHE_SQL = """
-- Materialized daily series for the UNFILTERED collection: one row per day,
-- cumulative, absolute.  Written only by mtg_collector/lake/valuation.py;
-- mtg_collector/db/growth.py says why it serves only the unfiltered case.
-- Money is INTEGER cents, exactly as the computed route sums it.
CREATE TABLE IF NOT EXISTS collection_value_history (
    d TEXT PRIMARY KEY,            -- YYYY-MM-DD (UTC)
    n INTEGER NOT NULL,            -- cards held on that day
    tcg_cents INTEGER NOT NULL,
    ck_cents INTEGER NOT NULL
);

-- What the table above was built from.  Every column is a staleness test:
-- read them back and the answer "is this still true?" is a fact, not a guess.
CREATE TABLE IF NOT EXISTS collection_value_history_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    built_at TEXT NOT NULL,
    collection_rev INTEGER NOT NULL,
    price_log_id INTEGER NOT NULL,
    earliest TEXT,                 -- NULL when the collection was empty
    through_d TEXT                 -- last day stored; NULL alongside earliest
);

-- Revision stamp for `collection`, bumped by the triggers below and read by
-- nothing but the growth cache.  A materialized series cannot notice that a
-- card was added, sold, refinished or re-attributed to another printing, so
-- the table says when it changed.  The UPDATE trigger names only the columns
-- the series is computed from: a binder move or an edited note leaves the
-- numbers alone and must not throw the cache away.  It fires on any statement
-- that assigns one of those columns, changed value or not — invalidating one
-- time too many costs a rebuild, invalidating one time too few serves a lie.
CREATE TABLE IF NOT EXISTS collection_rev (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    rev INTEGER NOT NULL
);
INSERT OR IGNORE INTO collection_rev (id, rev) VALUES (1, 0);

CREATE TRIGGER IF NOT EXISTS collection_rev_on_insert
AFTER INSERT ON collection
BEGIN
    UPDATE collection_rev SET rev = rev + 1 WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS collection_rev_on_delete
AFTER DELETE ON collection
BEGIN
    UPDATE collection_rev SET rev = rev + 1 WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS collection_rev_on_update
AFTER UPDATE OF printing_id, finish, acquired_at, status ON collection
BEGIN
    UPDATE collection_rev SET rev = rev + 1 WHERE id = 1;
END;
"""

USER_SCHEMA_SQL = USER_SCHEMA_SQL + CUBES_SQL + CUBE_METADATA_SQL

# A cube holds owned or ordered copies directly, and a copy is in at most one deck or cube.
# The primary key keeps it in one cube; the two deck_cards triggers and the
# cube_copies one keep it out of a deck a cube holds it for and out of a cube a deck
# holds it for -- a store constraint, so no writer can get round it.  Rows follow the
# copy's deletion (a trigger, as deck_cards does, because a trigger binds every writer
# in both DB modes) and the cube's.
CUBE_COPIES_SQL = """
CREATE TABLE IF NOT EXISTS cube_copies (
    collection_id INTEGER PRIMARY KEY REFERENCES collection(id),
    cube_id INTEGER NOT NULL REFERENCES cubes(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_cube_copies_cube ON cube_copies(cube_id);
CREATE TRIGGER IF NOT EXISTS cube_copies_not_in_deck
BEFORE INSERT ON cube_copies
WHEN EXISTS (SELECT 1 FROM deck_cards WHERE collection_id = NEW.collection_id)
BEGIN
    SELECT RAISE(ABORT, 'copy is held by a deck');
END;
CREATE TRIGGER IF NOT EXISTS deck_cards_not_in_cube_insert
BEFORE INSERT ON deck_cards
WHEN NEW.collection_id IS NOT NULL
 AND EXISTS (SELECT 1 FROM cube_copies WHERE collection_id = NEW.collection_id)
BEGIN
    SELECT RAISE(ABORT, 'copy is held by a cube');
END;
CREATE TRIGGER IF NOT EXISTS deck_cards_not_in_cube_update
BEFORE UPDATE OF collection_id ON deck_cards
WHEN NEW.collection_id IS NOT NULL
 AND EXISTS (SELECT 1 FROM cube_copies WHERE collection_id = NEW.collection_id)
BEGIN
    SELECT RAISE(ABORT, 'copy is held by a cube');
END;
CREATE TRIGGER IF NOT EXISTS cube_copies_follow_collection_delete
BEFORE DELETE ON collection
BEGIN
    DELETE FROM cube_copies WHERE collection_id = OLD.id;
END;
"""
USER_SCHEMA_SQL = USER_SCHEMA_SQL + CUBE_COPIES_SQL

# A cube owns packs, each an ordinary deck.  The primary key on deck_id keeps a deck
# a pack of at most one cube, and the two triggers keep a row from outliving either
# end (foreign keys are off in split-DB mode, so a cascade cannot be relied on) --
# a store constraint, so no writer can leave a deck pointing at a cube that is gone.
# The copies a pack holds stay its deck_cards rows; the cube holds them through it.
CUBE_PACKS_SQL = """
CREATE TABLE IF NOT EXISTS cube_packs (
    deck_id INTEGER PRIMARY KEY REFERENCES decks(id),
    cube_id INTEGER NOT NULL REFERENCES cubes(id)
);
CREATE INDEX IF NOT EXISTS idx_cube_packs_cube ON cube_packs(cube_id);
CREATE TRIGGER IF NOT EXISTS cube_packs_follow_deck_delete
BEFORE DELETE ON decks
BEGIN
    DELETE FROM cube_packs WHERE deck_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS cube_packs_follow_cube_delete
BEFORE DELETE ON cubes
BEGIN
    DELETE FROM cube_packs WHERE cube_id = OLD.id;
END;
"""
USER_SCHEMA_SQL = USER_SCHEMA_SQL + CUBE_PACKS_SQL
USER_SCHEMA_SQL = USER_SCHEMA_SQL + GROWTH_CACHE_SQL

# A deck row follows its copy out.  `deck_cards.collection_id ... ON DELETE SET
# NULL` never fires in split-DB mode (foreign keys are off there), and with them
# on it leaves a NULL row that still counts.  BEFORE, because the SET NULL
# action runs ahead of an AFTER trigger and would leave it nothing to match.  A trigger binds every writer in
# both modes.
DECK_CARDS_FOLLOW_COLLECTION_DELETE_SQL = """
CREATE TRIGGER IF NOT EXISTS deck_cards_follow_collection_delete
BEFORE DELETE ON collection
BEGIN
    DELETE FROM deck_cards WHERE collection_id = OLD.id;
END;
"""

USER_SCHEMA_SQL = USER_SCHEMA_SQL + DECK_CARDS_FOLLOW_COLLECTION_DELETE_SQL

# A position belongs to the binder it was given in.  A trigger, so that every
# writer of binder_id (binder moves, deck moves and swaps, binder deletion) drops
# it without having to remember to; setting the binder a copy is already in keeps it.
POSITION_FOLLOWS_BINDER_SQL = """
CREATE TRIGGER IF NOT EXISTS collection_position_follows_binder
AFTER UPDATE OF binder_id ON collection
WHEN NEW.binder_id IS NOT OLD.binder_id
BEGIN
    UPDATE collection SET binder_page = NULL, binder_slot = NULL WHERE id = NEW.id;
END;
"""

USER_SCHEMA_SQL = USER_SCHEMA_SQL + POSITION_FOLLOWS_BINDER_SQL

# Holdings outbox (lakehouse K4).  Written by the triggers below in the same
# transaction as the mutation, so a rolled-back mutation leaves no row and a
# committed one cannot miss.  It ships holdings only -- collection and
# sealed_collection, and only the columns valuation reads: never notes, tags,
# source_image, or any deck / binder / order reference.  Each added source is a
# deletion and retention obligation; add one in its own design.
# A reader folds the log by (source, row_id), highest seq wins; see
# mtg_collector/lake/holdings_outbox.py.  The column lists here and there are one
# fact, pinned by a test.
HOLDINGS_OUTBOX_SQL = """
CREATE TABLE IF NOT EXISTS holdings_outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL CHECK (source IN ('collection', 'sealed_collection')),
    row_id INTEGER NOT NULL,
    op TEXT NOT NULL CHECK (op IN ('upsert', 'delete')),
    payload TEXT,
    CHECK ((op = 'upsert') = (payload IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_holdings_outbox_key ON holdings_outbox(source, row_id, seq);

CREATE TRIGGER IF NOT EXISTS holdings_outbox_collection_insert
AFTER INSERT ON collection
BEGIN
    INSERT INTO holdings_outbox (source, row_id, op, payload)
    VALUES ('collection', NEW.id, 'upsert', json_object('id', NEW.id, 'printing_id', NEW.printing_id, 'finish', NEW.finish, 'condition', NEW.condition, 'language', NEW.language, 'purchase_price', NEW.purchase_price, 'acquired_at', NEW.acquired_at, 'status', NEW.status, 'sale_price', NEW.sale_price, 'is_alter', NEW.is_alter, 'proxy', NEW.proxy, 'signed', NEW.signed, 'misprint', NEW.misprint));
END;

CREATE TRIGGER IF NOT EXISTS holdings_outbox_collection_update
AFTER UPDATE OF printing_id, finish, condition, language, purchase_price, acquired_at, status, sale_price, is_alter, proxy, signed, misprint ON collection
BEGIN
    INSERT INTO holdings_outbox (source, row_id, op, payload)
    VALUES ('collection', NEW.id, 'upsert', json_object('id', NEW.id, 'printing_id', NEW.printing_id, 'finish', NEW.finish, 'condition', NEW.condition, 'language', NEW.language, 'purchase_price', NEW.purchase_price, 'acquired_at', NEW.acquired_at, 'status', NEW.status, 'sale_price', NEW.sale_price, 'is_alter', NEW.is_alter, 'proxy', NEW.proxy, 'signed', NEW.signed, 'misprint', NEW.misprint));
END;

CREATE TRIGGER IF NOT EXISTS holdings_outbox_collection_delete
AFTER DELETE ON collection
BEGIN
    INSERT INTO holdings_outbox (source, row_id, op, payload)
    VALUES ('collection', OLD.id, 'delete', NULL);
END;

CREATE TRIGGER IF NOT EXISTS holdings_outbox_sealed_collection_insert
AFTER INSERT ON sealed_collection
BEGIN
    INSERT INTO holdings_outbox (source, row_id, op, payload)
    VALUES ('sealed_collection', NEW.id, 'upsert', json_object('id', NEW.id, 'sealed_product_uuid', NEW.sealed_product_uuid, 'quantity', NEW.quantity, 'condition', NEW.condition, 'purchase_price', NEW.purchase_price, 'purchase_date', NEW.purchase_date, 'status', NEW.status, 'sale_price', NEW.sale_price, 'added_at', NEW.added_at));
END;

CREATE TRIGGER IF NOT EXISTS holdings_outbox_sealed_collection_update
AFTER UPDATE OF sealed_product_uuid, quantity, condition, purchase_price, purchase_date, status, sale_price, added_at ON sealed_collection
BEGIN
    INSERT INTO holdings_outbox (source, row_id, op, payload)
    VALUES ('sealed_collection', NEW.id, 'upsert', json_object('id', NEW.id, 'sealed_product_uuid', NEW.sealed_product_uuid, 'quantity', NEW.quantity, 'condition', NEW.condition, 'purchase_price', NEW.purchase_price, 'purchase_date', NEW.purchase_date, 'status', NEW.status, 'sale_price', NEW.sale_price, 'added_at', NEW.added_at));
END;

CREATE TRIGGER IF NOT EXISTS holdings_outbox_sealed_collection_delete
AFTER DELETE ON sealed_collection
BEGIN
    INSERT INTO holdings_outbox (source, row_id, op, payload)
    VALUES ('sealed_collection', OLD.id, 'delete', NULL);
END;
"""

USER_SCHEMA_SQL = USER_SCHEMA_SQL + HOLDINGS_OUTBOX_SQL

# Drafts and their packs.  The record names its cube, group and decks by id, so
# any of them may be renamed; the triggers forget one that is deleted, without foreign
# keys, which split-DB mode runs without.  A player with no deck_id has none (or had it
# deleted).  Packs are records of the cut and never hold, assign or move a copy.
DRAFTS_SQL = """
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_id TEXT NOT NULL UNIQUE,      -- the virtual table's id for the draft
    cube_id INTEGER,
    kind TEXT NOT NULL,
    made TEXT NOT NULL,
    name TEXT NOT NULL,
    group_id INTEGER,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'over' CHECK (state IN ('under_way', 'over', 'abandoned')),
    rev INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_drafts_group ON drafts(group_id);
CREATE INDEX IF NOT EXISTS idx_drafts_cube ON drafts(cube_id);
CREATE TABLE IF NOT EXISTS draft_players (
    draft_id INTEGER NOT NULL REFERENCES drafts(id),
    seat INTEGER NOT NULL,
    name TEXT NOT NULL,
    packs TEXT NOT NULL,                -- JSON list of pack deck ids
    deck_id INTEGER,
    -- What the link said, which the deck's lines do not keep: the basic lands drafted from
    -- the cube ({name: count}; the rest of a deck's are not from it) and the packs' names.
    drafted_lands TEXT NOT NULL DEFAULT '{}',
    pack_names TEXT NOT NULL DEFAULT '{}',   -- {pack deck id: name}
    is_bot INTEGER NOT NULL DEFAULT 0 CHECK (is_bot IN (0, 1)),
    PRIMARY KEY (draft_id, seat)
);
CREATE TABLE IF NOT EXISTS draft_packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id INTEGER NOT NULL REFERENCES drafts(id),
    number INTEGER NOT NULL CHECK (number >= 1),
    round INTEGER NOT NULL CHECK (round >= 1),
    seat INTEGER,
    state TEXT NOT NULL CHECK (state IN ('sealed', 'drafted', 'unused')),
    UNIQUE (draft_id, number)
);
CREATE INDEX IF NOT EXISTS idx_draft_packs_draft ON draft_packs(draft_id);
CREATE TABLE IF NOT EXISTS draft_pack_cards (
    pack_id INTEGER NOT NULL REFERENCES draft_packs(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    printing_id TEXT NOT NULL,
    finish TEXT NOT NULL,
    taken_by INTEGER,
    pick INTEGER CHECK (pick IS NULL OR pick >= 1),
    CHECK ((taken_by IS NULL) = (pick IS NULL)),
    PRIMARY KEY (pack_id, position)
);
CREATE TABLE IF NOT EXISTS draft_half_decks (
    draft_id INTEGER NOT NULL REFERENCES drafts(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    deck_id INTEGER,
    source_deck_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    taken_by INTEGER,
    PRIMARY KEY (draft_id, position)
);
CREATE INDEX IF NOT EXISTS idx_draft_half_decks_deck ON draft_half_decks(deck_id);
-- A pull list's ticks: how many of a seat's copies a ticked line covered, Pull (putback 0)
-- and Put back (1) apart.  `line` is the card's oracle_id, "pack:<id>" or "lands:<seat>".
CREATE TABLE IF NOT EXISTS draft_ticks (
    draft_id INTEGER NOT NULL REFERENCES drafts(id),
    putback INTEGER NOT NULL CHECK (putback IN (0, 1)),
    line TEXT NOT NULL,
    seat INTEGER NOT NULL,
    copies INTEGER NOT NULL,
    PRIMARY KEY (draft_id, putback, line, seat)
);
CREATE INDEX IF NOT EXISTS idx_draft_players_deck ON draft_players(deck_id);
CREATE TRIGGER IF NOT EXISTS draft_players_follow_deck_delete
BEFORE DELETE ON decks
BEGIN
    UPDATE draft_players SET deck_id = NULL WHERE deck_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS draft_half_decks_follow_deck_delete
BEFORE DELETE ON decks
BEGIN
    UPDATE draft_half_decks SET deck_id = NULL WHERE deck_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS drafts_follow_group_delete
BEFORE DELETE ON deck_groups
BEGIN
    UPDATE drafts SET group_id = NULL WHERE group_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS drafts_follow_cube_delete
BEFORE DELETE ON cubes
BEGIN
    UPDATE drafts SET cube_id = NULL WHERE cube_id = OLD.id;
END;
"""
USER_SCHEMA_SQL = USER_SCHEMA_SQL + DRAFTS_SQL


# What a tenant file holds: collection, decks, binders, wishlist, orders, ingest,
# settings and the growth cache.  Never a catalog table (sp-y8iflb).
# What shared.sqlite holds: the card catalogue, prices, sealed reference data and
# the cards_fts index over `cards`.  Rebuildable, never replicated.
# A monolithic database (single-DB mode) is both at once.
SCHEMA_SQL = USER_SCHEMA_SQL + SHARED_SCHEMA_SQL

# TRIGGER is in here with the rest: the growth cache's invalidation triggers are
# the difference between a stale chart and a correct one, and a database missing
# them looks perfectly healthy until it quietly serves last week's numbers.
_CREATE_RE = re.compile(
    r"CREATE\s+(?:VIRTUAL\s+)?(?:TABLE|VIEW|INDEX|TRIGGER)\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?\[?([A-Za-z_][A-Za-z0-9_]*)\]?",
    re.IGNORECASE,
)

# Every object a complete schema must contain, derived from SCHEMA_SQL itself so
# it can never drift from the DDL.  A fresh install runs SCHEMA_SQL and nothing
# else, so SCHEMA_SQL *is* the definition of "intact".
#
# Names only, no types: `latest_prices` is a TABLE while `latest_sealed_prices`
# is a VIEW, and which is which changes between releases.  Presence is the
# invariant worth asserting; the type is not.
SCHEMA_OBJECTS = frozenset(_CREATE_RE.findall(SCHEMA_SQL))

# Catalogue tables only catalogue writers read.  A tenant connection attaches the
# catalogue read-only, so until a writer has next migrated it these are absent
# from it, and that is not damage.
WRITER_ONLY_TABLES = frozenset({"price_history_floor", "price_lost_days"})


def verify_schema(conn: sqlite3.Connection) -> list[str]:
    """Return the names of schema objects that SCHEMA_SQL defines but the DB lacks.

    Returns an empty list when the schema is intact.

    Existence only — never row counts.  Under split-DB (MTGC_SHARED_DB) the
    reference tables are emptied in `main` by `db split --prune` and served from
    the ATTACHed `shared` schema, so "populated in main?" is false for a
    perfectly healthy deployment.  `db split --prune` only DELETEs rows, so
    `main` keeps every definition; searching `main` plus every ATTACHed schema
    makes the check identical in monolithic and split deployments.

    The `temp` schema is deliberately excluded.  attach_shared() creates a temp
    view per shared table without validating its target, so a temp view named
    `sealed_products` exists even when shared.sealed_products does not — trusting
    `temp` would blind the check to exactly the tables the prod incident lost.
    """
    present: set[str] = set()
    expected = SCHEMA_OBJECTS
    for row in conn.execute("PRAGMA database_list"):
        schema = row[1]
        if schema == "temp":
            continue
        if schema == "shared":
            expected = expected - WRITER_ONLY_TABLES
        present.update(
            r[0] for r in conn.execute(f"SELECT name FROM [{schema}].sqlite_master")
        )

    return sorted(expected - present)


def verify_shared_schema(conn: sqlite3.Connection) -> list[str]:
    """Return shared reference objects absent from the ATTACHed `shared` schema.

    Empty when no shared DB is attached, or when the shared DB is intact.

    verify_schema() unions `main` with every ATTACHed schema, so an object that
    survives in `main` masks its absence from `shared`.  That union is the right
    rule for the boot path — `db split --prune` only DELETEs rows, so `main`
    keeps every definition and a healthy split deployment must not be called
    damaged.  But under split-DB reads are routed at `shared` by the temp views,
    so an object missing *there* still breaks queries.  This is the per-schema
    view of that, reported by `mtg db verify` only.

    Deliberately not wired into init_db: production mounts the shared volume
    read-only, so the server refusing to boot over it would strand the operator
    with no in-container remedy.  Rebuilding the shared volume is the fix.
    """
    attached = {row[1] for row in conn.execute("PRAGMA database_list")}
    if "shared" not in attached:
        return []

    present = {r[0] for r in conn.execute("SELECT name FROM shared.sqlite_master")}
    return sorted(set(SHARED_TABLES + SHARED_VIEWS + SHARED_VIRTUAL) - present)


def refresh_latest_prices(conn: sqlite3.Connection) -> int:
    """Repopulate the latest_prices table from the prices table.

    Call this after inserting new price data.  Returns the number of rows written.
    """
    written = _fill_latest_prices(conn)
    refresh_printing_prices(conn)
    return written


def refresh_printing_prices(conn: sqlite3.Connection, printing_id: str | None = None) -> None:
    """Resync printings.price_tcg and price_ck from latest_prices.

    For every printing, or the one named.  They are what a row with no copy
    shows, by the same joins that show it.
    """
    one = "" if printing_id is None else " WHERE p.printing_id = ?"
    conn.execute(
        "UPDATE printings SET price_tcg = new.tcg, price_ck = new.ck FROM ("
        f"SELECT p.printing_id, {TCG_PRICE_SQL} AS tcg, {CK_PRICE_SQL} AS ck FROM printings p "
        f"{' '.join(enrich_price_joins(PRINTING_IS_FOIL))}{one}) AS new "
        "WHERE printings.printing_id = new.printing_id "
        "AND (printings.price_tcg IS NOT new.tcg OR printings.price_ck IS NOT new.ck)",
        () if printing_id is None else (printing_id,),
    )


def _fill_latest_prices(conn: sqlite3.Connection) -> int:
    conn.execute("DELETE FROM latest_prices")
    cursor = conn.execute(
        "INSERT INTO latest_prices (set_code, collector_number, source, price_type, price, observed_at) "
        "SELECT p.set_code, p.collector_number, p.source, p.price_type, p.price, p.observed_at "
        "FROM prices p "
        "INNER JOIN ("
        "  SELECT set_code, collector_number, source, price_type, MAX(observed_at) AS max_at "
        "  FROM prices GROUP BY set_code, collector_number, source, price_type"
        ") latest ON p.set_code = latest.set_code "
        "  AND p.collector_number = latest.collector_number "
        "  AND p.source = latest.source "
        "  AND p.price_type = latest.price_type "
        "  AND p.observed_at = latest.max_at"
    )
    return cursor.rowcount


def get_current_version(conn: sqlite3.Connection) -> int:
    """Get the current schema version, or 0 if not initialized."""
    try:
        cursor = conn.execute(
            "SELECT MAX(version) FROM main.schema_version"
        )
        row = cursor.fetchone()
        return row[0] if row[0] is not None else 0
    except sqlite3.OperationalError:
        # Table doesn't exist
        return 0


def init_db(conn: sqlite3.Connection, force: bool = False) -> bool:
    """
    Initialize or migrate the database schema.

    Args:
        conn: Database connection
        force: If True, recreate tables even if they exist

    Returns:
        True if schema was created/updated, False if already up to date

    Raises:
        SchemaIntegrityError: if the recorded version is current but objects
            SCHEMA_SQL defines are missing from the database.
    """
    from mtg_collector.utils import now_iso

    current = get_current_version(conn)

    if current >= SCHEMA_VERSION and not force:
        # The version number is the *only* evidence this path has that the DDL
        # ever ran.  If a version was recorded without its migration executing,
        # the change is skipped permanently and surfaces much later as an
        # unrelated "no such table" deep inside a command.  Check the objects.
        missing = verify_schema(conn)
        if missing:
            raise SchemaIntegrityError(
                f"Database reports schema version {current} but "
                f"{len(missing)} object(s) defined by the schema are missing: "
                f"{', '.join(missing)}. "
                "The recorded version advanced without the DDL being applied. "
                "Run 'mtg db init --force' to re-apply the schema "
                "(CREATE ... IF NOT EXISTS; existing data is preserved)."
            )
        return False

    if current == 0 or force:
        # Fresh install - create all tables.
        #
        # Under split-DB the connection carries temp views shadowing the shared
        # reference tables.  They are a read-routing device and must not be
        # visible to DDL: with the shadow up, `CREATE INDEX ... ON latest_prices`
        # resolves to the temp *view* and SQLite raises "views may not be
        # indexed", which broke `mtg db init --force` — the very repair the
        # integrity check above tells the operator to run.
        from mtg_collector.db.connection import shared_is_attached, suspend_shared_shadow

        # With a catalogue attached the connection's main file is a tenant file,
        # and a tenant file never contains catalog tables.
        ddl = USER_SCHEMA_SQL if shared_is_attached(conn) else SCHEMA_SQL
        with suspend_shared_shadow(conn):
            conn.executescript(ddl)
        # Seed default settings
        _seed_default_settings(conn)
    else:
        # Run migrations
        if current < 2:
            _migrate_v1_to_v2(conn)
        if current < 3:
            _migrate_v2_to_v3(conn)
        if current < 4:
            _migrate_v3_to_v4(conn)
        if current < 5:
            _migrate_v4_to_v5(conn)
        if current < 6:
            _migrate_v5_to_v6(conn)
        if current < 7:
            _migrate_v6_to_v7(conn)
        if current < 8:
            _migrate_v7_to_v8(conn)
        if current < 9:
            _migrate_v8_to_v9(conn)
        if current < 10:
            _migrate_v9_to_v10(conn)
        if current < 11:
            _migrate_v10_to_v11(conn)
        if current < 12:
            _migrate_v11_to_v12(conn)
        if current < 13:
            _migrate_v12_to_v13(conn)
        if current < 14:
            _migrate_v13_to_v14(conn)
        if current < 15:
            _migrate_v14_to_v15(conn)
        if current < 16:
            _migrate_v15_to_v16(conn)
        if current < 17:
            _migrate_v16_to_v17(conn)
        if current < 18:
            _migrate_v17_to_v18(conn)
        if current < 19:
            _migrate_v18_to_v19(conn)
        if current < 20:
            _migrate_v19_to_v20(conn)
        if current < 21:
            _migrate_v20_to_v21(conn)
        if current < 22:
            _migrate_v21_to_v22(conn)
        if current < 23:
            _migrate_v22_to_v23(conn)
        if current < 24:
            _migrate_v23_to_v24(conn)
        if current < 25:
            _migrate_v24_to_v25(conn)
        if current < 26:
            _migrate_v25_to_v26(conn)
        if current < 27:
            _migrate_v26_to_v27(conn)
        if current < 28:
            _migrate_v27_to_v28(conn)
        if current < 29:
            _migrate_v28_to_v29(conn)
        if current < 30:
            _migrate_v29_to_v30(conn)
        if current < 31:
            _migrate_v30_to_v31(conn)
        if current < 32:
            _migrate_v31_to_v32(conn)
        if current < 33:
            _migrate_v32_to_v33(conn)
        if current < 34:
            _migrate_v33_to_v34(conn)
        if current < 35:
            _migrate_v34_to_v35(conn)
        if current < 36:
            _migrate_v35_to_v36(conn)
        if current < 37:
            _migrate_v36_to_v37(conn)
        if current < 38:
            _migrate_v37_to_v38(conn)
        if current < 39:
            _migrate_v38_to_v39(conn)
        if current < 40:
            _migrate_v39_to_v40(conn)
        if current < 41:
            _migrate_v40_to_v41(conn)
        if current < 42:
            _migrate_v41_to_v42(conn)
        if current < 43:
            _migrate_v42_to_v43(conn)
        if current < 44:
            _migrate_v43_to_v44(conn)
        if current < 45:
            _migrate_v44_to_v45(conn)
        if current < 46:
            _migrate_v45_to_v46(conn)
        if current < 47:
            _migrate_v46_to_v47(conn)
        if current < 48:
            _migrate_v47_to_v48(conn)
        if current < 49:
            _migrate_v48_to_v49(conn)
        if current < 50:
            _migrate_v49_to_v50(conn)
        if current < 51:
            _migrate_v50_to_v51(conn)
        if current < 52:
            _migrate_v51_to_v52(conn)
        if current < 53:
            _migrate_v52_to_v53(conn)
        if current < 54:
            _migrate_v53_to_v54(conn)
        if current < 55:
            _migrate_v54_to_v55(conn)
        if current < 56:
            _migrate_v55_to_v56(conn)
        if current < 57:
            _migrate_v56_to_v57(conn)
        if current < 58:
            _migrate_v57_to_v58(conn)
        if current < 59:
            _migrate_v58_to_v59(conn)
        if current < 60:
            _migrate_v59_to_v60(conn)
        if current < 61:
            _migrate_v60_to_v61(conn)
        if current < 62:
            _migrate_v61_to_v62(conn)
        if current < 63:
            _migrate_v62_to_v63(conn)
        if current < 64:
            _migrate_v63_to_v64(conn)
        if current < 65:
            _migrate_v64_to_v65(conn)
        if current < 66:
            _migrate_v65_to_v66(conn)
        if current < 67:
            _migrate_v66_to_v67(conn)
        if current < 68:
            _migrate_v67_to_v68(conn)
        if current < 69:
            _migrate_v68_to_v69(conn)
        if current < 70:
            _migrate_v69_to_v70(conn)
        if current < 71:
            _migrate_v70_to_v71(conn)
        if current < 72:
            _migrate_v71_to_v72(conn)
        if current < 73:
            _migrate_v72_to_v73(conn)
        if current < 74:
            _migrate_v73_to_v74(conn)
        if current < 75:
            _migrate_v74_to_v75(conn)
        if current < 76:
            _migrate_v75_to_v76(conn)
        if current < 77:
            _migrate_v76_to_v77(conn)

    # Record schema version
    conn.execute(
        "INSERT OR REPLACE INTO schema_version (version, applied_at) VALUES (?, ?)",
        (SCHEMA_VERSION, now_iso())
    )
    conn.commit()

    # Last: a migration that rebuilt a table dropped the materializer's triggers.
    from mtg_collector.db import friends_copy

    friends_copy.restore_log(conn)

    return True


def _migrate_v1_to_v2(conn: sqlite3.Connection):
    """Add cards_fetched_at column to sets table."""
    # Check if column already exists
    cursor = conn.execute("PRAGMA table_info(sets)")
    columns = [row[1] for row in cursor.fetchall()]

    if "cards_fetched_at" not in columns:
        conn.execute("ALTER TABLE sets ADD COLUMN cards_fetched_at TEXT")


def _migrate_v2_to_v3(conn: sqlite3.Connection):
    """Add raw_json column to printings table for full Scryfall metadata."""
    cursor = conn.execute("PRAGMA table_info(printings)")
    columns = [row[1] for row in cursor.fetchall()]

    if "raw_json" not in columns:
        conn.execute("ALTER TABLE printings ADD COLUMN raw_json TEXT")


def _migrate_v3_to_v4(conn: sqlite3.Connection):
    """Add source_image column to collection table."""
    cursor = conn.execute("PRAGMA table_info(collection)")
    columns = [row[1] for row in cursor.fetchall()]

    if "source_image" not in columns:
        conn.execute("ALTER TABLE collection ADD COLUMN source_image TEXT")


def _migrate_v4_to_v5(conn: sqlite3.Connection):
    """Add denormalized collection_view."""
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("""
        CREATE VIEW collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.scryfall_id,
            p.oracle_id
        FROM collection c
        JOIN printings p ON c.scryfall_id = p.scryfall_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
    """)


def _migrate_v5_to_v6(conn: sqlite3.Connection):
    """Add ingest_cache and ingest_lineage tables."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ingest_cache (
            image_md5 TEXT PRIMARY KEY,
            image_path TEXT NOT NULL,
            ocr_result TEXT NOT NULL,
            claude_result TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ingest_lineage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id INTEGER NOT NULL REFERENCES collection(id),
            image_md5 TEXT NOT NULL,
            image_path TEXT NOT NULL,
            card_index INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_lineage_md5 ON ingest_lineage(image_md5);
        CREATE INDEX IF NOT EXISTS idx_lineage_collection ON ingest_lineage(collection_id);
    """)


def _seed_default_settings(conn: sqlite3.Connection):
    """Insert default settings values (idempotent)."""
    for key, value in [
        ("image_display", "crop"),
        ("price_sources", "tcg,ck"),
        ("price_floor", "0"),
    ]:
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )


def _migrate_v6_to_v7(conn: sqlite3.Connection):
    """Add settings table with default values."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)
    _seed_default_settings(conn)


def _migrate_v7_to_v8(conn: sqlite3.Connection):
    """Add status/sale_price to collection, status_log table, wishlist table."""
    from mtg_collector.utils import now_iso

    cursor = conn.execute("PRAGMA table_info(collection)")
    columns = [row[1] for row in cursor.fetchall()]

    if "status" not in columns:
        conn.execute(
            "ALTER TABLE collection ADD COLUMN status TEXT NOT NULL DEFAULT 'owned'"
        )
    if "sale_price" not in columns:
        conn.execute("ALTER TABLE collection ADD COLUMN sale_price REAL")

    # Migrate tradelist=1 → status='listed'
    conn.execute("UPDATE collection SET status = 'listed' WHERE tradelist = 1")

    # Status audit log
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS status_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id INTEGER NOT NULL REFERENCES collection(id) ON DELETE CASCADE,
            from_status TEXT,
            to_status TEXT NOT NULL,
            changed_at TEXT NOT NULL,
            note TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_status_log_collection ON status_log(collection_id);
    """)

    # Wishlist
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS wishlist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
            scryfall_id TEXT REFERENCES printings(scryfall_id),
            max_price REAL,
            priority INTEGER NOT NULL DEFAULT 0,
            notes TEXT,
            added_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            fulfilled_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_wishlist_oracle ON wishlist(oracle_id);
        CREATE INDEX IF NOT EXISTS idx_wishlist_scryfall ON wishlist(scryfall_id);
    """)

    # Status index
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_collection_status ON collection(status)"
    )

    # Rebuild collection_view to include status and sale_price
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("""
        CREATE VIEW collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.scryfall_id,
            p.oracle_id
        FROM collection c
        JOIN printings p ON c.scryfall_id = p.scryfall_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
    """)

    # Seed status_log with initial entries for existing collection rows
    ts = now_iso()
    conn.execute("""
        INSERT INTO status_log (collection_id, from_status, to_status, changed_at, note)
        SELECT id, NULL, status, COALESCE(acquired_at, ?), 'migration seed'
        FROM collection
        WHERE id NOT IN (SELECT collection_id FROM status_log)
    """, (ts,))


def _migrate_v8_to_v9(conn: sqlite3.Connection):
    """Add orders table and order_id FK on collection."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT,
            source TEXT,
            seller_name TEXT,
            order_date TEXT,
            subtotal REAL,
            shipping REAL,
            tax REAL,
            total REAL,
            shipping_status TEXT,
            estimated_delivery TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_orders_number ON orders(order_number);
    """)

    cursor = conn.execute("PRAGMA table_info(collection)")
    columns = [row[1] for row in cursor.fetchall()]

    if "order_id" not in columns:
        conn.execute("ALTER TABLE collection ADD COLUMN order_id INTEGER REFERENCES orders(id)")

    # Rebuild collection_view to include order_id
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("""
        CREATE VIEW collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.scryfall_id,
            p.oracle_id,
            c.order_id
        FROM collection c
        JOIN printings p ON c.scryfall_id = p.scryfall_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
    """)


def _migrate_v9_to_v10(conn: sqlite3.Connection):
    """Add ingest_images table for persistent ingest pipeline state."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ingest_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            stored_name TEXT NOT NULL,
            md5 TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'READY_FOR_OCR'
                CHECK(status IN ('READY_FOR_OCR','PROCESSING','READY_FOR_DISAMBIGUATION','DONE','ERROR','INGESTED')),
            mode TEXT,
            ocr_result TEXT,
            claude_result TEXT,
            scryfall_matches TEXT,
            crops TEXT,
            disambiguated TEXT,
            names_data TEXT,
            names_disambiguated TEXT,
            user_card_edits TEXT,
            confirmed_finishes TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ingest_images_status ON ingest_images(status);
    """)


def _migrate_v10_to_v11(conn: sqlite3.Connection):
    """Remove card_count columns; ensure orders table exists (catch-up from rebase)."""
    # Ensure orders table + order_id column exist (may have been skipped if DB
    # was already at v10 under the old numbering before the merge renumbered v8→v9).
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT,
            source TEXT,
            seller_name TEXT,
            order_date TEXT,
            subtotal REAL,
            shipping REAL,
            tax REAL,
            total REAL,
            shipping_status TEXT,
            estimated_delivery TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_orders_number ON orders(order_number);
    """)

    cursor = conn.execute("PRAGMA table_info(collection)")
    columns = [row[1] for row in cursor.fetchall()]
    if "order_id" not in columns:
        conn.execute("ALTER TABLE collection ADD COLUMN order_id INTEGER REFERENCES orders(id)")

    # Rebuild collection_view to include order_id
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("""
        CREATE VIEW collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.scryfall_id,
            p.oracle_id,
            c.order_id
        FROM collection c
        JOIN printings p ON c.scryfall_id = p.scryfall_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
    """)

    # ingest_cache: drop card_count
    cursor = conn.execute("PRAGMA table_info(ingest_cache)")
    columns = [row[1] for row in cursor.fetchall()]
    if "card_count" in columns:
        conn.execute("ALTER TABLE ingest_cache DROP COLUMN card_count")

    # ingest_images: drop card_count
    cursor = conn.execute("PRAGMA table_info(ingest_images)")
    columns = [row[1] for row in cursor.fetchall()]
    if "card_count" in columns:
        conn.execute("ALTER TABLE ingest_images DROP COLUMN card_count")


def _migrate_v11_to_v12(conn: sqlite3.Connection):
    """Catch-up: ensure orders table + order_id exist (fixes v11 DBs that missed v8→v9)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT,
            source TEXT,
            seller_name TEXT,
            order_date TEXT,
            subtotal REAL,
            shipping REAL,
            tax REAL,
            total REAL,
            shipping_status TEXT,
            estimated_delivery TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_orders_number ON orders(order_number);
    """)

    cursor = conn.execute("PRAGMA table_info(collection)")
    columns = [row[1] for row in cursor.fetchall()]
    if "order_id" not in columns:
        conn.execute("ALTER TABLE collection ADD COLUMN order_id INTEGER REFERENCES orders(id)")

    # Rebuild collection_view to include order_id
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("""
        CREATE VIEW collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.scryfall_id,
            p.oracle_id,
            c.order_id
        FROM collection c
        JOIN printings p ON c.scryfall_id = p.scryfall_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
    """)


def _migrate_v12_to_v13(conn: sqlite3.Connection):
    """Add agent_trace column to ingest_cache and ingest_images."""
    for table in ("ingest_cache", "ingest_images"):
        cursor = conn.execute(f"PRAGMA table_info({table})")
        columns = [row[1] for row in cursor.fetchall()]
        if "agent_trace" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN agent_trace TEXT")


def _migrate_v13_to_v14(conn: sqlite3.Connection):
    """Add api_usage column to ingest_cache and ingest_images."""
    for table in ("ingest_cache", "ingest_images"):
        cursor = conn.execute(f"PRAGMA table_info({table})")
        columns = [row[1] for row in cursor.fetchall()]
        if "api_usage" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN api_usage TEXT")


def _migrate_v14_to_v15(conn: sqlite3.Connection):
    """Add price tables, UUID map, and latest_prices view."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mtgjson_uuid_map (
            uuid TEXT PRIMARY KEY,
            set_code TEXT NOT NULL,
            collector_number TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uuid_map_card ON mtgjson_uuid_map(set_code, collector_number);

        CREATE TABLE IF NOT EXISTS prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            set_code TEXT NOT NULL,
            collector_number TEXT NOT NULL,
            source TEXT NOT NULL,
            price_type TEXT NOT NULL,
            price REAL NOT NULL,
            observed_at TEXT NOT NULL,
            UNIQUE(set_code, collector_number, source, price_type, observed_at)
        );
        CREATE INDEX IF NOT EXISTS idx_prices_date ON prices(observed_at);
        CREATE INDEX IF NOT EXISTS idx_prices_card ON prices(set_code, collector_number, source, price_type);

        CREATE TABLE IF NOT EXISTS price_fetch_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fetched_at TEXT NOT NULL,
            source_file TEXT,
            dates_imported TEXT,
            uuid_total INTEGER,
            uuid_mapped INTEGER,
            uuid_unmapped INTEGER,
            rows_inserted INTEGER
        );
    """)

    conn.execute("DROP VIEW IF EXISTS latest_prices")
    conn.execute("""
        CREATE VIEW latest_prices AS
        SELECT set_code, collector_number, source, price_type, price, observed_at
        FROM prices
        WHERE observed_at = (SELECT MAX(observed_at) FROM prices)
    """)


def _migrate_v15_to_v16(conn: sqlite3.Connection):
    """Add MTGJSON printings, booster sheets, and booster configs tables."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mtgjson_printings (
            uuid            TEXT PRIMARY KEY,
            scryfall_id     TEXT,
            name            TEXT NOT NULL,
            set_code        TEXT NOT NULL,
            number          TEXT NOT NULL,
            rarity          TEXT,
            border_color    TEXT,
            is_full_art     INTEGER DEFAULT 0,
            frame_effects   TEXT,
            ck_url          TEXT,
            ck_url_foil     TEXT,
            imported_at     TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_mtgjson_scryfall ON mtgjson_printings(scryfall_id);
        CREATE INDEX IF NOT EXISTS idx_mtgjson_set ON mtgjson_printings(set_code);

        CREATE TABLE IF NOT EXISTS mtgjson_booster_sheets (
            id          INTEGER PRIMARY KEY,
            set_code    TEXT NOT NULL,
            product     TEXT NOT NULL,
            sheet_name  TEXT NOT NULL,
            is_foil     INTEGER DEFAULT 0,
            uuid        TEXT NOT NULL,
            weight      INTEGER NOT NULL,
            FOREIGN KEY (uuid) REFERENCES mtgjson_printings(uuid)
        );
        CREATE INDEX IF NOT EXISTS idx_booster_sheet_lookup ON mtgjson_booster_sheets(set_code, product, sheet_name);

        CREATE TABLE IF NOT EXISTS mtgjson_booster_configs (
            id              INTEGER PRIMARY KEY,
            set_code        TEXT NOT NULL,
            product         TEXT NOT NULL,
            variant_index   INTEGER NOT NULL,
            variant_weight  INTEGER NOT NULL,
            sheet_name      TEXT NOT NULL,
            card_count      INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_config_set_product ON mtgjson_booster_configs(set_code, product);
    """)


def _migrate_v16_to_v17(conn: sqlite3.Connection):
    """Expand status CHECK constraint to include traded, gifted, lost.

    SQLite can't ALTER CHECK constraints, so we rebuild the collection table.
    Must drop collection_view first — SQLite 3.25+ validates schema on
    ALTER TABLE RENAME and will error on a view referencing a dropped table.
    """
    # Drop view BEFORE the table rebuild to avoid schema validation errors
    conn.execute("DROP VIEW IF EXISTS collection_view")

    # Detect partially-migrated state from a previous failed run.
    # executescript auto-commits each DDL statement, so a failure mid-script
    # can leave collection_new present and collection already dropped.
    has_collection = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection'"
    ).fetchone() is not None
    has_collection_new = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_new'"
    ).fetchone() is not None

    if has_collection_new and not has_collection:
        # Recovery: previous run dropped collection but failed on rename
        conn.execute("ALTER TABLE collection_new RENAME TO collection")
    else:
        # Normal migration (clean up leftover collection_new if present)
        conn.executescript("""
            DROP TABLE IF EXISTS collection_new;

            CREATE TABLE collection_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scryfall_id TEXT NOT NULL REFERENCES printings(scryfall_id),
                finish TEXT NOT NULL CHECK(finish IN ('nonfoil', 'foil', 'etched')),
                condition TEXT NOT NULL DEFAULT 'Near Mint'
                    CHECK(condition IN ('Near Mint', 'Lightly Played', 'Moderately Played', 'Heavily Played', 'Damaged')),
                language TEXT NOT NULL DEFAULT 'English',
                purchase_price REAL,
                acquired_at TEXT NOT NULL,
                source TEXT NOT NULL,
                source_image TEXT,
                notes TEXT,
                tags TEXT,
                tradelist INTEGER DEFAULT 0,
                is_alter INTEGER DEFAULT 0,
                proxy INTEGER DEFAULT 0,
                signed INTEGER DEFAULT 0,
                misprint INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'owned'
                    CHECK(status IN ('owned', 'ordered', 'listed', 'sold', 'removed', 'traded', 'gifted', 'lost')),
                sale_price REAL,
                order_id INTEGER REFERENCES orders(id)
            );

            INSERT INTO collection_new SELECT * FROM collection;

            DROP TABLE collection;

            ALTER TABLE collection_new RENAME TO collection;
        """)

    # Ensure indexes and view exist (idempotent for both normal and recovery paths)
    conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_collection_scryfall ON collection(scryfall_id);
        CREATE INDEX IF NOT EXISTS idx_collection_source ON collection(source);
        CREATE INDEX IF NOT EXISTS idx_collection_status ON collection(status);
    """)
    conn.execute("""
        CREATE VIEW collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.scryfall_id,
            p.oracle_id,
            c.order_id
        FROM collection c
        JOIN printings p ON c.scryfall_id = p.scryfall_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
    """)


def _migrate_v17_to_v18(conn: sqlite3.Connection):
    """Add sealed product tables, sealed collection, sealed prices, and TCGCSV groups."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS sealed_products (
            uuid TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            set_code TEXT NOT NULL,
            category TEXT NOT NULL,
            subtype TEXT,
            tcgplayer_product_id TEXT,
            card_count INTEGER,
            product_size INTEGER,
            release_date TEXT,
            purchase_url_tcgplayer TEXT,
            purchase_url_cardkingdom TEXT,
            contents_json TEXT,
            imported_at TEXT NOT NULL,
            FOREIGN KEY (set_code) REFERENCES sets(set_code)
        );
        CREATE INDEX IF NOT EXISTS idx_sealed_products_set ON sealed_products(set_code);
        CREATE INDEX IF NOT EXISTS idx_sealed_products_tcg ON sealed_products(tcgplayer_product_id);
        CREATE INDEX IF NOT EXISTS idx_sealed_products_category ON sealed_products(category);

        CREATE TABLE IF NOT EXISTS sealed_collection (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sealed_product_uuid TEXT NOT NULL REFERENCES sealed_products(uuid),
            quantity INTEGER NOT NULL DEFAULT 1,
            condition TEXT DEFAULT 'Near Mint',
            purchase_price REAL,
            purchase_date TEXT,
            source TEXT,
            seller_name TEXT,
            notes TEXT,
            status TEXT NOT NULL DEFAULT 'owned'
                CHECK (status IN ('owned', 'listed', 'sold', 'traded', 'gifted', 'opened')),
            sale_price REAL,
            added_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sealed_collection_product ON sealed_collection(sealed_product_uuid);
        CREATE INDEX IF NOT EXISTS idx_sealed_collection_status ON sealed_collection(status);

        CREATE TABLE IF NOT EXISTS sealed_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tcgplayer_product_id TEXT NOT NULL,
            low_price REAL,
            mid_price REAL,
            high_price REAL,
            market_price REAL,
            direct_low_price REAL,
            observed_at TEXT NOT NULL,
            UNIQUE(tcgplayer_product_id, observed_at)
        );
        CREATE INDEX IF NOT EXISTS idx_sealed_prices_product ON sealed_prices(tcgplayer_product_id);
        CREATE INDEX IF NOT EXISTS idx_sealed_prices_date ON sealed_prices(observed_at);

        CREATE TABLE IF NOT EXISTS tcgplayer_groups (
            group_id INTEGER PRIMARY KEY,
            set_code TEXT,
            name TEXT NOT NULL,
            abbreviation TEXT,
            published_on TEXT,
            fetched_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tcgplayer_groups_abbr ON tcgplayer_groups(abbreviation);
    """)

    conn.execute("""
        CREATE VIEW IF NOT EXISTS sealed_collection_view AS
        SELECT
            sc.id, sc.quantity, sc.condition, sc.purchase_price, sc.purchase_date,
            sc.source, sc.seller_name, sc.notes, sc.status, sc.sale_price, sc.added_at,
            sp.uuid, sp.name, sp.set_code, sp.category, sp.subtype,
            sp.tcgplayer_product_id, sp.card_count, sp.release_date,
            sp.purchase_url_tcgplayer, sp.purchase_url_cardkingdom,
            s.set_name, s.set_type, s.released_at AS set_released_at
        FROM sealed_collection sc
        JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid
        LEFT JOIN sets s ON sp.set_code = s.set_code
    """)


def _migrate_v18_to_v19(conn: sqlite3.Connection):
    """Add latest_sealed_prices view for efficient price lookups."""
    conn.execute("DROP VIEW IF EXISTS latest_sealed_prices")
    conn.execute("""
        CREATE VIEW latest_sealed_prices AS
        SELECT tcgplayer_product_id, low_price, mid_price, high_price,
               market_price, direct_low_price, observed_at
        FROM sealed_prices
        WHERE observed_at = (SELECT MAX(observed_at) FROM sealed_prices)
    """)


def _migrate_v19_to_v20(conn: sqlite3.Connection):
    """Add source column to sealed_products to distinguish MTGJSON vs TCGCSV products."""
    cursor = conn.execute("PRAGMA table_info(sealed_products)")
    columns = [row[1] for row in cursor.fetchall()]

    if "source" not in columns:
        conn.execute(
            "ALTER TABLE sealed_products ADD COLUMN source TEXT NOT NULL DEFAULT 'mtgjson'"
        )


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Check if a column exists in a table."""
    cursor = conn.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cursor.fetchall())


def _migrate_v20_to_v21(conn: sqlite3.Connection):
    """Rename scryfall_id → printing_id in printings, collection, wishlist, mtgjson_printings."""
    # SQLite validates ALL views when ALTER TABLE RENAME COLUMN is executed.
    # Drop all views first, do the renames, then restore them.
    views = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='view'"
    ).fetchall()
    for v in views:
        conn.execute(f"DROP VIEW IF EXISTS {v[0]}")

    # SQLite 3.25+ supports ALTER TABLE RENAME COLUMN
    # Guard each rename — column may already be named printing_id or table may not exist
    for table in ("printings", "collection", "wishlist", "mtgjson_printings"):
        if _has_column(conn, table, "scryfall_id"):
            conn.execute(f"ALTER TABLE {table} RENAME COLUMN scryfall_id TO printing_id")

    # Restore non-collection views (collection_view is recreated below with updated columns)
    for v in views:
        if v[0] != "collection_view" and v["sql"]:
            try:
                conn.execute(v["sql"])
            except Exception:
                pass  # View may reference columns that don't exist in test schemas

    # Recreate indexes with new names
    conn.execute("DROP INDEX IF EXISTS idx_collection_scryfall")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collection_printing ON collection(printing_id)")
    if _has_column(conn, "wishlist", "printing_id"):
        conn.execute("DROP INDEX IF EXISTS idx_wishlist_scryfall")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_wishlist_printing ON wishlist(printing_id)")
    if _has_column(conn, "mtgjson_printings", "printing_id"):
        conn.execute("DROP INDEX IF EXISTS idx_mtgjson_scryfall")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_mtgjson_printing ON mtgjson_printings(printing_id)")

    # Recreate collection_view with updated column name
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("""
        CREATE VIEW IF NOT EXISTS collection_view AS
        SELECT
            c.id,
            c.printing_id,
            c.finish,
            c.condition,
            c.language,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.is_alter,
            c.proxy,
            c.signed,
            c.misprint,
            c.status,
            c.sale_price,
            c.order_id,
            p.oracle_id,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.frame_effects,
            p.border_color,
            p.full_art,
            p.promo,
            p.promo_types,
            p.finishes,
            p.artist,
            p.image_uri,
            card.name,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.oracle_text,
            card.colors,
            card.color_identity
        FROM collection c
        JOIN printings p ON c.printing_id = p.printing_id
        JOIN cards card ON p.oracle_id = card.oracle_id
    """)


def _migrate_v21_to_v22(conn: sqlite3.Connection):
    """Materialize latest_prices: replace VIEW with TABLE for fast lookups."""
    # Handle both cases: may be a view (original) or already a table
    kind = conn.execute(
        "SELECT type FROM sqlite_master WHERE name='latest_prices'"
    ).fetchone()
    if kind:
        conn.execute(f"DROP {kind[0].upper()} IF EXISTS latest_prices")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS latest_prices (
            set_code TEXT NOT NULL,
            collector_number TEXT NOT NULL,
            source TEXT NOT NULL,
            price_type TEXT NOT NULL,
            price REAL NOT NULL,
            observed_at TEXT NOT NULL,
            PRIMARY KEY (set_code, collector_number, source, price_type)
        );
        CREATE INDEX IF NOT EXISTS idx_latest_prices_card ON latest_prices(set_code, collector_number);
    """)
    # Populate from existing price data
    has_prices = conn.execute("SELECT 1 FROM prices LIMIT 1").fetchone()
    if has_prices:
        _fill_latest_prices(conn)
    conn.commit()


def _migrate_v22_to_v23(conn: sqlite3.Connection):
    """Add INGESTED to ingest_images status CHECK constraint."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='ingest_images'"
    ).fetchone()
    if not row:
        return
    old_ddl = row[0]
    old_check = "CHECK(status IN ('READY_FOR_OCR','PROCESSING','READY_FOR_DISAMBIGUATION','DONE','ERROR'))"
    new_check = "CHECK(status IN ('READY_FOR_OCR','PROCESSING','READY_FOR_DISAMBIGUATION','DONE','ERROR','INGESTED'))"
    if old_check not in old_ddl:
        return  # already migrated or different schema
    new_ddl = old_ddl.replace("ingest_images", "ingest_images_new", 1).replace(old_check, new_check)
    cursor = conn.execute("PRAGMA table_info(ingest_images)")
    cols = ", ".join(r[1] for r in cursor.fetchall())
    # Clean up orphans from previous failed attempts and broken views that
    # block ALTER TABLE RENAME (SQLite validates all views on rename).
    conn.execute("DROP TABLE IF EXISTS ingest_images_new")
    for (vname,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='view'"
    ).fetchall():
        try:
            conn.execute(f"SELECT * FROM [{vname}] LIMIT 0")
        except Exception:
            conn.execute(f"DROP VIEW IF EXISTS [{vname}]")
    conn.execute(new_ddl)
    conn.execute(f"INSERT INTO ingest_images_new ({cols}) SELECT {cols} FROM ingest_images")
    conn.execute("DROP TABLE ingest_images")
    conn.execute("ALTER TABLE ingest_images_new RENAME TO ingest_images")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ingest_images_status ON ingest_images(status)")


def _migrate_v23_to_v24(conn: sqlite3.Connection):
    """Add confirmed_finishes column to ingest_images."""
    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ingest_images'"
    ).fetchone()
    if not table_exists:
        return
    cursor = conn.execute("PRAGMA table_info(ingest_images)")
    cols = [r[1] for r in cursor.fetchall()]
    if "confirmed_finishes" not in cols:
        conn.execute("ALTER TABLE ingest_images ADD COLUMN confirmed_finishes TEXT")


def _migrate_v24_to_v25(conn: sqlite3.Connection):
    """Add digital column to sets table."""
    cursor = conn.execute("PRAGMA table_info(sets)")
    cols = [r[1] for r in cursor.fetchall()]
    if "digital" not in cols:
        conn.execute("ALTER TABLE sets ADD COLUMN digital INTEGER NOT NULL DEFAULT 0")


def _migrate_v25_to_v26(conn: sqlite3.Connection):
    """Add decks, binders, collection_views tables and deck/binder columns to collection."""
    # Create new tables
    conn.execute("""
        CREATE TABLE IF NOT EXISTS decks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            description TEXT,
            format TEXT,
            is_precon INTEGER NOT NULL DEFAULT 0,
            sleeve_color TEXT,
            deck_box TEXT,
            storage_location TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS binders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            description TEXT,
            color TEXT,
            binder_type TEXT,
            storage_location TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS collection_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            description TEXT,
            filters_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    # Add columns to collection table
    cursor = conn.execute("PRAGMA table_info(collection)")
    cols = [r[1] for r in cursor.fetchall()]
    if "deck_id" not in cols:
        conn.execute("ALTER TABLE collection ADD COLUMN deck_id INTEGER REFERENCES decks(id) ON DELETE SET NULL")
    if "binder_id" not in cols:
        conn.execute("ALTER TABLE collection ADD COLUMN binder_id INTEGER REFERENCES binders(id) ON DELETE SET NULL")
    if "deck_zone" not in cols:
        conn.execute(
            "ALTER TABLE collection ADD COLUMN deck_zone TEXT"
            " CHECK(deck_zone IN ('mainboard', 'sideboard', 'commander') OR deck_zone IS NULL)"
        )

    conn.execute("CREATE INDEX IF NOT EXISTS idx_collection_deck ON collection(deck_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collection_binder ON collection(binder_id)")

    # Rebuild collection_view to include deck/binder info
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("""
        CREATE VIEW IF NOT EXISTS collection_view AS
        SELECT
            c.id, c.printing_id, c.finish, c.condition, c.language,
            c.purchase_price, c.acquired_at, c.source, c.source_image,
            c.notes, c.tags, c.tradelist, c.is_alter, c.proxy,
            c.signed, c.misprint, c.status, c.sale_price, c.order_id,
            c.deck_id, c.deck_zone, c.binder_id,
            p.oracle_id, p.set_code, p.collector_number, p.rarity,
            p.frame_effects, p.border_color, p.full_art, p.promo,
            p.promo_types, p.finishes, p.artist, p.image_uri,
            card.name, card.type_line, card.mana_cost, card.cmc,
            card.oracle_text, card.colors, card.color_identity,
            d.name AS deck_name,
            b.name AS binder_name
        FROM collection c
        JOIN printings p ON c.printing_id = p.printing_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        LEFT JOIN decks d ON c.deck_id = d.id
        LEFT JOIN binders b ON c.binder_id = b.id
    """)


def _migrate_v26_to_v27(conn: sqlite3.Connection):
    """Add set_hint column to ingest_images."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    if "ingest_images" not in tables:
        return
    cursor = conn.execute("PRAGMA table_info(ingest_images)")
    cols = [r[1] for r in cursor.fetchall()]
    if "set_hint" not in cols:
        conn.execute("ALTER TABLE ingest_images ADD COLUMN set_hint TEXT")


def _migrate_v27_to_v28(conn: sqlite3.Connection):
    """Add corner_batches table and batch_id column to ingest_lineage."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    if "corner_batches" not in tables:
        conn.execute("""
            CREATE TABLE corner_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_uuid TEXT NOT NULL UNIQUE,
                name TEXT,
                deck_id INTEGER REFERENCES decks(id),
                deck_zone TEXT,
                card_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)
    if "ingest_lineage" in tables:
        cursor = conn.execute("PRAGMA table_info(ingest_lineage)")
        cols = [r[1] for r in cursor.fetchall()]
        if "batch_id" not in cols:
            conn.execute("ALTER TABLE ingest_lineage ADD COLUMN batch_id INTEGER REFERENCES corner_batches(id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lineage_batch ON ingest_lineage(batch_id)")


def _migrate_v28_to_v29(conn: sqlite3.Connection):
    """Add movement_log table and backfill current deck/binder assignments."""
    from mtg_collector.utils import now_iso

    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    if "movement_log" not in tables:
        conn.execute("""
            CREATE TABLE movement_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collection_id INTEGER NOT NULL REFERENCES collection(id) ON DELETE CASCADE,
                from_deck_id INTEGER REFERENCES decks(id),
                to_deck_id INTEGER REFERENCES decks(id),
                from_binder_id INTEGER REFERENCES binders(id),
                to_binder_id INTEGER REFERENCES binders(id),
                from_zone TEXT,
                to_zone TEXT,
                changed_at TEXT NOT NULL,
                note TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_movement_log_collection ON movement_log(collection_id)")

    # Backfill: snapshot current deck/binder assignments as baseline entries
    ts = now_iso()
    rows = conn.execute(
        "SELECT id, deck_id, binder_id, deck_zone FROM collection "
        "WHERE deck_id IS NOT NULL OR binder_id IS NOT NULL"
    ).fetchall()
    for row in rows:
        conn.execute(
            "INSERT INTO movement_log (collection_id, from_deck_id, to_deck_id, "
            "from_binder_id, to_binder_id, from_zone, to_zone, changed_at, note) "
            "VALUES (?, NULL, ?, NULL, ?, NULL, ?, ?, 'backfill')",
            (row[0], row[1], row[2], row[3], ts),
        )


def _migrate_v29_to_v30(conn: sqlite3.Connection):
    """Add origin metadata columns to decks and deck_expected_cards table."""
    columns = [r[1] for r in conn.execute("PRAGMA table_info(decks)").fetchall()]
    if "origin_set_code" not in columns:
        conn.execute("ALTER TABLE decks ADD COLUMN origin_set_code TEXT")
        conn.execute("ALTER TABLE decks ADD COLUMN origin_theme TEXT")
        conn.execute("ALTER TABLE decks ADD COLUMN origin_variation INTEGER")

    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()]
    if "deck_expected_cards" not in tables:
        conn.execute("""
            CREATE TABLE deck_expected_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
                oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
                zone TEXT NOT NULL DEFAULT 'mainboard',
                quantity INTEGER NOT NULL DEFAULT 1,
                UNIQUE(deck_id, oracle_id, zone)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_deck_expected_deck "
            "ON deck_expected_cards(deck_id)"
        )


def _migrate_v30_to_v31(conn: sqlite3.Connection):
    """Generalize corner_batches → batches, add batch_id to collection."""
    from mtg_collector.utils import now_iso

    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()]

    # Must drop views before ALTER TABLE — SQLite validates schema on ALTER
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("DROP VIEW IF EXISTS sealed_collection_view")

    # Rename corner_batches → batches
    if "corner_batches" in tables and "batches" not in tables:
        conn.execute("ALTER TABLE corner_batches RENAME TO batches")
    elif "corner_batches" not in tables and "batches" not in tables:
        conn.execute("""
            CREATE TABLE batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_uuid TEXT NOT NULL UNIQUE,
                name TEXT,
                deck_id INTEGER REFERENCES decks(id),
                deck_zone TEXT,
                card_count INTEGER NOT NULL DEFAULT 0,
                batch_type TEXT NOT NULL DEFAULT 'corner',
                product_type TEXT,
                set_code TEXT,
                notes TEXT,
                order_id INTEGER REFERENCES orders(id),
                created_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)

    # Add new columns to batches (guard each)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(batches)").fetchall()]
    if "batch_type" not in cols:
        conn.execute("ALTER TABLE batches ADD COLUMN batch_type TEXT NOT NULL DEFAULT 'corner'")
    if "product_type" not in cols:
        conn.execute("ALTER TABLE batches ADD COLUMN product_type TEXT")
    if "set_code" not in cols:
        conn.execute("ALTER TABLE batches ADD COLUMN set_code TEXT")
    if "notes" not in cols:
        conn.execute("ALTER TABLE batches ADD COLUMN notes TEXT")
    if "order_id" not in cols:
        conn.execute("ALTER TABLE batches ADD COLUMN order_id INTEGER REFERENCES orders(id)")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_batches_type ON batches(batch_type)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_batches_order ON batches(order_id)")

    # Add batch_id to collection
    coll_cols = [r[1] for r in conn.execute("PRAGMA table_info(collection)").fetchall()]
    if "batch_id" not in coll_cols:
        conn.execute("ALTER TABLE collection ADD COLUMN batch_id INTEGER REFERENCES batches(id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_collection_batch ON collection(batch_id)")

    # Backfill collection.batch_id from ingest_lineage for existing corner batches
    if "ingest_lineage" in tables:
        conn.execute("""
            UPDATE collection SET batch_id = (
                SELECT il.batch_id FROM ingest_lineage il
                WHERE il.collection_id = collection.id AND il.batch_id IS NOT NULL
                LIMIT 1
            )
            WHERE batch_id IS NULL AND id IN (
                SELECT collection_id FROM ingest_lineage WHERE batch_id IS NOT NULL
            )
        """)

    # Create Batch records for each existing order and backfill collection.batch_id
    ts = now_iso()
    if "orders" in tables:
        orders = conn.execute(
            "SELECT id, order_number, seller_name FROM orders"
        ).fetchall()
        for order in orders:
            oid = order[0]
            number = order[1] or "?"
            seller = order[2] or "Unknown"
            # Check if batch already exists for this order
            existing = conn.execute(
                "SELECT id FROM batches WHERE order_id = ?", (oid,)
            ).fetchone()
            if existing:
                batch_id = existing[0]
            else:
                import uuid
                cursor = conn.execute(
                    """INSERT INTO batches (batch_uuid, name, batch_type, order_id, created_at)
                       VALUES (?, ?, 'order', ?, ?)""",
                    (str(uuid.uuid4()), f"Order {number} ({seller})", oid, ts),
                )
                batch_id = cursor.lastrowid
            # Backfill collection entries linked to this order
            conn.execute(
                "UPDATE collection SET batch_id = ? WHERE order_id = ? AND batch_id IS NULL",
                (batch_id, oid),
            )

    # Rebuild sealed_collection_view (we dropped it above for ALTER TABLE safety)
    conn.execute("""
        CREATE VIEW IF NOT EXISTS sealed_collection_view AS
        SELECT
            sc.id, sc.quantity, sc.condition, sc.purchase_price, sc.purchase_date,
            sc.source, sc.seller_name, sc.notes, sc.status, sc.sale_price, sc.added_at,
            sp.uuid, sp.name, sp.set_code, sp.category, sp.subtype,
            sp.tcgplayer_product_id, sp.card_count, sp.release_date,
            sp.purchase_url_tcgplayer, sp.purchase_url_cardkingdom,
            s.set_name, s.set_type, s.released_at AS set_released_at
        FROM sealed_collection sc
        JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid
        LEFT JOIN sets s ON sp.set_code = s.set_code
    """)

    # Rebuild collection_view with batch columns
    conn.execute("""
        CREATE VIEW IF NOT EXISTS collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.printing_id,
            p.oracle_id,
            c.order_id,
            c.deck_id,
            c.deck_zone,
            c.binder_id,
            c.batch_id,
            d.name AS deck_name,
            b.name AS binder_name,
            bat.name AS batch_name
        FROM collection c
        JOIN printings p ON c.printing_id = p.printing_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
        LEFT JOIN decks d ON c.deck_id = d.id
        LEFT JOIN binders b ON c.binder_id = b.id
        LEFT JOIN batches bat ON c.batch_id = bat.id
    """)


def _migrate_v31_to_v32(conn: sqlite3.Connection):
    """Add sealed_product_cards table for pre-resolved sealed product contents."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sealed_product_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sealed_product_uuid TEXT NOT NULL REFERENCES sealed_products(uuid),
            mtgjson_uuid TEXT NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 1,
            is_foil INTEGER NOT NULL DEFAULT 0,
            zone TEXT,
            source_type TEXT NOT NULL,
            source_name TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_spc_product ON sealed_product_cards(sealed_product_uuid)")


def _migrate_v32_to_v33(conn: sqlite3.Connection):
    """Add hypothetical, commander_oracle_id, and plan columns to decks table."""
    cursor = conn.execute("PRAGMA table_info(decks)")
    columns = [row[1] for row in cursor.fetchall()]
    if "hypothetical" not in columns:
        conn.execute("ALTER TABLE decks ADD COLUMN hypothetical INTEGER NOT NULL DEFAULT 0")
    if "commander_oracle_id" not in columns:
        conn.execute("ALTER TABLE decks ADD COLUMN commander_oracle_id TEXT REFERENCES cards(oracle_id)")
    if "plan" not in columns:
        conn.execute("ALTER TABLE decks ADD COLUMN plan TEXT")


def _migrate_v33_to_v34(conn: sqlite3.Connection):
    """Add edhrec_recommendations table."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS edhrec_recommendations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            commander_oracle_id TEXT NOT NULL,
            card_oracle_id TEXT NOT NULL,
            inclusion_rate REAL,
            rank INTEGER,
            synergy_score REAL,
            fetched_at TEXT NOT NULL,
            FOREIGN KEY (commander_oracle_id) REFERENCES cards(oracle_id),
            FOREIGN KEY (card_oracle_id) REFERENCES cards(oracle_id),
            UNIQUE(commander_oracle_id, card_oracle_id)
        );
        CREATE INDEX IF NOT EXISTS idx_edhrec_commander ON edhrec_recommendations(commander_oracle_id);
    """)


def _migrate_v34_to_v35(conn: sqlite3.Connection):
    """Add sub_plans column to decks table for commander sub-plan tracking."""
    cursor = conn.execute("PRAGMA table_info(decks)")
    columns = [row[1] for row in cursor.fetchall()]
    if "sub_plans" not in columns:
        conn.execute("ALTER TABLE decks ADD COLUMN sub_plans TEXT")


def _migrate_v35_to_v36(conn: sqlite3.Connection):
    """Add commander_printing_id column to decks table."""
    cursor = conn.execute("PRAGMA table_info(decks)")
    columns = [row[1] for row in cursor.fetchall()]
    if "commander_printing_id" not in columns:
        conn.execute(
            "ALTER TABLE decks ADD COLUMN commander_printing_id TEXT REFERENCES printings(printing_id)"
        )


def _migrate_v36_to_v37(conn: sqlite3.Connection):
    """Switch deck_expected_cards from oracle_id to printing_id."""
    # Check if already migrated (has printing_id column)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(deck_expected_cards)").fetchall()]
    if "printing_id" in cols:
        return

    # Read existing rows
    existing = conn.execute(
        "SELECT deck_id, oracle_id, zone, quantity FROM deck_expected_cards"
    ).fetchall()

    # Drop and recreate
    conn.execute("DROP TABLE IF EXISTS deck_expected_cards")
    conn.execute("""
        CREATE TABLE deck_expected_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
            printing_id TEXT NOT NULL REFERENCES printings(printing_id),
            zone TEXT NOT NULL DEFAULT 'mainboard',
            quantity INTEGER NOT NULL DEFAULT 1,
            UNIQUE(deck_id, printing_id, zone)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_deck_expected_deck ON deck_expected_cards(deck_id)"
    )

    # Re-insert with resolved printing_id
    for row in existing:
        deck_id, oracle_id, zone, quantity = row
        # Prefer owned printing, fallback to most recent non-digital
        printing = conn.execute(
            """SELECT p.printing_id FROM collection col
               JOIN printings p ON col.printing_id = p.printing_id
               JOIN sets s ON p.set_code = s.set_code
               WHERE p.oracle_id = ? AND col.status = 'owned'
               ORDER BY s.released_at DESC LIMIT 1""",
            (oracle_id,),
        ).fetchone()
        if not printing:
            printing = conn.execute(
                """SELECT p.printing_id FROM printings p
                   JOIN sets s ON p.set_code = s.set_code
                   WHERE p.oracle_id = ? AND s.digital = 0
                   ORDER BY s.released_at DESC LIMIT 1""",
                (oracle_id,),
            ).fetchone()
        if not printing:
            # Last resort: any printing
            printing = conn.execute(
                "SELECT printing_id FROM printings WHERE oracle_id = ? LIMIT 1",
                (oracle_id,),
            ).fetchone()
        if printing:
            conn.execute(
                "INSERT OR IGNORE INTO deck_expected_cards (deck_id, printing_id, zone, quantity) "
                "VALUES (?, ?, ?, ?)",
                (deck_id, printing[0], zone, quantity),
            )


def _migrate_v37_to_v38(conn: sqlite3.Connection):
    """Move deck membership from collection.deck_id to a deck_cards join table.

    This allows hypothetical decks and real decks to use the same table
    for card membership, eliminating the dual-system with deck_expected_cards
    used as a fallback for hypothetical deck display.
    """
    # 1. Create deck_cards table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS deck_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
            printing_id TEXT NOT NULL REFERENCES printings(printing_id),
            collection_id INTEGER REFERENCES collection(id) ON DELETE SET NULL,
            zone TEXT NOT NULL DEFAULT 'mainboard'
                CHECK(zone IN ('mainboard', 'sideboard', 'commander')),
            quantity INTEGER NOT NULL DEFAULT 1
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_deck_cards_deck ON deck_cards(deck_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_deck_cards_collection ON deck_cards(collection_id)")

    # 2. Populate from existing collection.deck_id assignments (real decks)
    conn.execute("""
        INSERT INTO deck_cards (deck_id, printing_id, collection_id, zone, quantity)
        SELECT deck_id, printing_id, id, COALESCE(deck_zone, 'mainboard'), 1
        FROM collection
        WHERE deck_id IS NOT NULL
    """)

    # 3. Populate from deck_expected_cards for hypothetical decks
    #    (only for cards not already covered by collection assignments)
    conn.execute("""
        INSERT INTO deck_cards (deck_id, printing_id, collection_id, zone, quantity)
        SELECT e.deck_id, e.printing_id, NULL, e.zone, e.quantity
        FROM deck_expected_cards e
        JOIN decks d ON e.deck_id = d.id
        WHERE d.hypothetical = 1
          AND NOT EXISTS (
              SELECT 1 FROM deck_cards dc
              WHERE dc.deck_id = e.deck_id AND dc.printing_id = e.printing_id AND dc.zone = e.zone
          )
    """)

    # 4. Check if collection still has deck_id column (skip rebuild if already migrated)
    col_names = [r[1] for r in conn.execute("PRAGMA table_info(collection)").fetchall()]
    if "deck_id" not in col_names:
        # Already migrated (or fresh schema) — just ensure views exist
        conn.execute("DROP VIEW IF EXISTS collection_view")
        conn.execute("""
            CREATE VIEW IF NOT EXISTS collection_view AS
            SELECT
                c.id, card.name, s.set_name, p.set_code, p.collector_number,
                p.rarity, p.promo, c.finish, c.condition, c.language,
                card.type_line, card.mana_cost, card.cmc, card.colors,
                card.color_identity, p.artist, c.purchase_price, c.acquired_at,
                c.source, c.source_image, c.notes, c.tags, c.tradelist,
                c.status, c.sale_price, c.printing_id, p.oracle_id, c.order_id,
                dc.deck_id, dc.zone AS deck_zone, c.binder_id, c.batch_id,
                d.name AS deck_name, b.name AS binder_name, bat.name AS batch_name
            FROM collection c
            JOIN printings p ON c.printing_id = p.printing_id
            JOIN cards card ON p.oracle_id = card.oracle_id
            JOIN sets s ON p.set_code = s.set_code
            LEFT JOIN deck_cards dc ON dc.collection_id = c.id
            LEFT JOIN decks d ON dc.deck_id = d.id
            LEFT JOIN binders b ON c.binder_id = b.id
            LEFT JOIN batches bat ON c.batch_id = bat.id
        """)
        return

    # 5. Check for required tables (skip rebuild if running on incomplete test schemas)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    if "orders" not in tables or "binders" not in tables:
        # Incomplete schema (old migration test) — just drop the columns if possible
        return

    # 6. Drop views before table rebuild (SQLite validates all views during ALTER TABLE)
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("DROP VIEW IF EXISTS sealed_collection_view")

    # 7. Rebuild collection table without deck_id and deck_zone
    has_collection = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection'"
    ).fetchone() is not None
    has_collection_new = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_new'"
    ).fetchone() is not None

    if has_collection_new and not has_collection:
        conn.execute("ALTER TABLE collection_new RENAME TO collection")
    else:
        conn.executescript("""
            DROP TABLE IF EXISTS collection_new;

            CREATE TABLE collection_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printing_id TEXT NOT NULL REFERENCES printings(printing_id),
                finish TEXT NOT NULL CHECK(finish IN ('nonfoil', 'foil', 'etched')),
                condition TEXT NOT NULL DEFAULT 'Near Mint'
                    CHECK(condition IN ('Near Mint', 'Lightly Played', 'Moderately Played', 'Heavily Played', 'Damaged')),
                language TEXT NOT NULL DEFAULT 'English',
                purchase_price REAL,
                acquired_at TEXT NOT NULL,
                source TEXT NOT NULL,
                source_image TEXT,
                notes TEXT,
                tags TEXT,
                tradelist INTEGER DEFAULT 0,
                is_alter INTEGER DEFAULT 0,
                proxy INTEGER DEFAULT 0,
                signed INTEGER DEFAULT 0,
                misprint INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'owned'
                    CHECK(status IN ('owned', 'ordered', 'listed', 'sold', 'removed', 'traded', 'gifted', 'lost')),
                sale_price REAL,
                order_id INTEGER REFERENCES orders(id),
                binder_id INTEGER REFERENCES binders(id) ON DELETE SET NULL,
                batch_id INTEGER REFERENCES batches(id)
            );

            INSERT INTO collection_new (
                id, printing_id, finish, condition, language, purchase_price,
                acquired_at, source, source_image, notes, tags, tradelist,
                is_alter, proxy, signed, misprint, status, sale_price,
                order_id, binder_id, batch_id
            )
            SELECT
                id, printing_id, finish, condition, language, purchase_price,
                acquired_at, source, source_image, notes, tags, tradelist,
                is_alter, proxy, signed, misprint, status, sale_price,
                order_id, binder_id, batch_id
            FROM collection;

            DROP TABLE collection;

            ALTER TABLE collection_new RENAME TO collection;
        """)

    # 6. Recreate indexes
    conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_collection_printing ON collection(printing_id);
        CREATE INDEX IF NOT EXISTS idx_collection_binder ON collection(binder_id);
        CREATE INDEX IF NOT EXISTS idx_collection_batch ON collection(batch_id);
        CREATE INDEX IF NOT EXISTS idx_collection_source ON collection(source);
        CREATE INDEX IF NOT EXISTS idx_collection_status ON collection(status);
    """)

    # 7. Recreate collection_view joining through deck_cards
    conn.execute("""
        CREATE VIEW IF NOT EXISTS collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.printing_id,
            p.oracle_id,
            c.order_id,
            dc.deck_id,
            dc.zone AS deck_zone,
            c.binder_id,
            c.batch_id,
            d.name AS deck_name,
            b.name AS binder_name,
            bat.name AS batch_name
        FROM collection c
        JOIN printings p ON c.printing_id = p.printing_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
        LEFT JOIN deck_cards dc ON dc.collection_id = c.id
        LEFT JOIN decks d ON dc.deck_id = d.id
        LEFT JOIN binders b ON c.binder_id = b.id
        LEFT JOIN batches bat ON c.batch_id = bat.id
    """)

    # 8. Recreate sealed_collection_view if sealed tables exist
    has_sealed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sealed_collection'"
    ).fetchone()
    if has_sealed:
        conn.execute("""
            CREATE VIEW IF NOT EXISTS sealed_collection_view AS
            SELECT
                sc.id, sc.quantity, sc.condition, sc.purchase_price, sc.purchase_date,
                sc.source, sc.seller_name, sc.notes, sc.status, sc.sale_price, sc.added_at,
                sp.uuid, sp.name, sp.set_code, sp.category, sp.subtype,
                sp.tcgplayer_product_id, sp.card_count, sp.release_date,
                sp.purchase_url_tcgplayer, sp.purchase_url_cardkingdom,
                s.set_name, s.set_type, s.released_at AS set_released_at
            FROM sealed_collection sc
            JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid
            LEFT JOIN sets s ON sp.set_code = s.set_code
        """)


def _migrate_v38_to_v39(conn: sqlite3.Connection):
    """Add deck_status column to decks table."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(decks)").fetchall()]
    if "deck_status" not in cols:
        conn.execute(
            "ALTER TABLE decks ADD COLUMN deck_status TEXT NOT NULL DEFAULT 'under_construction' "
            "CHECK(deck_status IN ('under_construction', 'ready', 'constructed'))"
        )


def _migrate_v39_to_v40(conn: sqlite3.Connection):
    """Replace hypothetical + deck_status with deck_states lookup table."""
    # 1. Create deck_states lookup table and seed rows
    conn.execute("""
        CREATE TABLE IF NOT EXISTS deck_states (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            sort_order INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO deck_states (id, name, description, sort_order) VALUES
            (1, 'idea', 'Brainstorming space for deck ideas', 0),
            (2, 'ready', 'Finished list, ready to collect', 1),
            (3, 'constructed', 'Physically built deck', 2)
    """)

    # 2. Drop views that depend on decks
    conn.execute("DROP VIEW IF EXISTS collection_view")
    conn.execute("DROP VIEW IF EXISTS sealed_collection_view")

    # 3. Recreate decks table without hypothetical/deck_status, with state_id
    conn.execute("""
        CREATE TABLE decks_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            description TEXT,
            format TEXT,
            is_precon INTEGER NOT NULL DEFAULT 0,
            sleeve_color TEXT,
            deck_box TEXT,
            storage_location TEXT,
            origin_set_code TEXT,
            origin_theme TEXT,
            origin_variation INTEGER,
            state_id INTEGER NOT NULL DEFAULT 1 REFERENCES deck_states(id),
            commander_oracle_id TEXT REFERENCES cards(oracle_id),
            commander_printing_id TEXT REFERENCES printings(printing_id),
            plan TEXT,
            sub_plans TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    # 4. Copy data with mapping:
    #    hypothetical=1 → idea(1)
    #    hypothetical=0, deck_status='constructed' → constructed(3)
    #    hypothetical=0, deck_status='under_construction' or 'ready' → ready(2)
    conn.execute("""
        INSERT INTO decks_new (
            id, name, description, format, is_precon,
            sleeve_color, deck_box, storage_location,
            origin_set_code, origin_theme, origin_variation,
            state_id,
            commander_oracle_id, commander_printing_id,
            plan, sub_plans, created_at, updated_at
        )
        SELECT
            id, name, description, format, is_precon,
            sleeve_color, deck_box, storage_location,
            origin_set_code, origin_theme, origin_variation,
            CASE
                WHEN hypothetical = 1 THEN 1
                WHEN deck_status = 'constructed' THEN 3
                ELSE 2
            END,
            commander_oracle_id, commander_printing_id,
            plan, sub_plans, created_at, updated_at
        FROM decks
    """)

    # 5. Drop old table, rename new
    conn.execute("DROP TABLE decks")
    conn.execute("ALTER TABLE decks_new RENAME TO decks")

    # 6. Clean up orphan deck_cards rows (NULL collection_id for idea decks)
    conn.execute("""
        DELETE FROM deck_cards
        WHERE collection_id IS NULL
        AND deck_id IN (SELECT id FROM decks WHERE state_id = 1)
    """)

    # 7. Recreate sealed_collection_view if tables exist
    sealed_tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('sealed_collection', 'sealed_products')"
    ).fetchall()}
    if "sealed_collection" in sealed_tables and "sealed_products" in sealed_tables:
        conn.execute("""
            CREATE VIEW IF NOT EXISTS sealed_collection_view AS
            SELECT
                sc.id, sc.quantity, sc.condition, sc.purchase_price, sc.purchase_date,
                sc.source, sc.seller_name, sc.notes, sc.status, sc.sale_price, sc.added_at,
                sp.uuid, sp.name, sp.set_code, sp.category, sp.subtype,
                sp.tcgplayer_product_id, sp.card_count, sp.release_date,
                sp.purchase_url_tcgplayer, sp.purchase_url_cardkingdom,
                s.set_name, s.set_type, s.released_at AS set_released_at
            FROM sealed_collection sc
            JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid
            LEFT JOIN sets s ON sp.set_code = s.set_code
        """)

    # 8. Recreate collection_view with deck_state
    conn.execute("""
        CREATE VIEW IF NOT EXISTS collection_view AS
        SELECT
            c.id,
            card.name,
            s.set_name,
            p.set_code,
            p.collector_number,
            p.rarity,
            p.promo,
            c.finish,
            c.condition,
            c.language,
            card.type_line,
            card.mana_cost,
            card.cmc,
            card.colors,
            card.color_identity,
            p.artist,
            c.purchase_price,
            c.acquired_at,
            c.source,
            c.source_image,
            c.notes,
            c.tags,
            c.tradelist,
            c.status,
            c.sale_price,
            c.printing_id,
            p.oracle_id,
            c.order_id,
            dc.deck_id,
            dc.zone AS deck_zone,
            c.binder_id,
            c.batch_id,
            d.name AS deck_name,
            ds.name AS deck_state,
            b.name AS binder_name,
            bat.name AS batch_name
        FROM collection c
        JOIN printings p ON c.printing_id = p.printing_id
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
        LEFT JOIN deck_cards dc ON dc.collection_id = c.id
        LEFT JOIN decks d ON dc.deck_id = d.id
        LEFT JOIN deck_states ds ON d.state_id = ds.id
        LEFT JOIN binders b ON c.binder_id = b.id
        LEFT JOIN batches bat ON c.batch_id = bat.id
    """)


def _migrate_v40_to_v41(conn: sqlite3.Connection):
    """Remove orphaned deck_cards rows with NULL collection_id.

    These were created by the dual-insert pattern in expected_add and
    jumpstart_insert. deck_expected_cards is the single source of truth
    for idea/ready deck contents.
    """
    conn.execute("DELETE FROM deck_cards WHERE collection_id IS NULL")


def _migrate_v41_to_v42(conn: sqlite3.Connection):
    """Add search-related columns to cards/printings and create FTS5 table."""
    # --- cards table: add keywords and legalities ---
    existing = {r[1] for r in conn.execute("PRAGMA table_info(cards)").fetchall()}
    if "keywords" not in existing:
        conn.execute("ALTER TABLE cards ADD COLUMN keywords TEXT")
    if "legalities" not in existing:
        conn.execute("ALTER TABLE cards ADD COLUMN legalities TEXT")

    # --- printings table: add extracted fields ---
    existing = {r[1] for r in conn.execute("PRAGMA table_info(printings)").fetchall()}
    new_cols = [
        ("power", "TEXT"),
        ("toughness", "TEXT"),
        ("loyalty", "TEXT"),
        ("layout", "TEXT"),
        ("flavor_text", "TEXT"),
        ("flavor_name", "TEXT"),
        ("watermark", "TEXT"),
        ("digital", "INTEGER DEFAULT 0"),
        ("reserved", "INTEGER DEFAULT 0"),
        ("reprint", "INTEGER DEFAULT 0"),
        ("produced_mana", "TEXT"),
        ("games", "TEXT"),
    ]
    for col_name, col_type in new_cols:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE printings ADD COLUMN {col_name} {col_type}")

    # --- Backfill from raw_json (only if the column exists) ---
    printing_cols = {r[1] for r in conn.execute("PRAGMA table_info(printings)").fetchall()}
    if "raw_json" in printing_cols:
        conn.execute("""
            UPDATE printings SET
                power = COALESCE(
                    json_extract(raw_json, '$.power'),
                    json_extract(raw_json, '$.card_faces[0].power')
                ),
                toughness = COALESCE(
                    json_extract(raw_json, '$.toughness'),
                    json_extract(raw_json, '$.card_faces[0].toughness')
                ),
                loyalty = COALESCE(
                    json_extract(raw_json, '$.loyalty'),
                    json_extract(raw_json, '$.card_faces[0].loyalty')
                ),
                layout = json_extract(raw_json, '$.layout'),
                flavor_text = COALESCE(
                    json_extract(raw_json, '$.flavor_text'),
                    json_extract(raw_json, '$.card_faces[0].flavor_text')
                ),
                flavor_name = json_extract(raw_json, '$.flavor_name'),
                watermark = COALESCE(
                    json_extract(raw_json, '$.watermark'),
                    json_extract(raw_json, '$.card_faces[0].watermark')
                ),
                digital = COALESCE(json_extract(raw_json, '$.digital'), 0),
                reserved = COALESCE(json_extract(raw_json, '$.reserved'), 0),
                reprint = COALESCE(json_extract(raw_json, '$.reprint'), 0),
                produced_mana = json_extract(raw_json, '$.produced_mana'),
                games = json_extract(raw_json, '$.games')
            WHERE raw_json IS NOT NULL
        """)

        # --- Backfill cards.legalities from first printing per oracle_id ---
        conn.execute("""
            UPDATE cards SET legalities = (
                SELECT json_extract(p.raw_json, '$.legalities')
                FROM printings p
                WHERE p.oracle_id = cards.oracle_id AND p.raw_json IS NOT NULL
                LIMIT 1
            )
            WHERE legalities IS NULL
        """)

        # --- Backfill cards.keywords from first printing per oracle_id ---
        conn.execute("""
            UPDATE cards SET keywords = (
                SELECT json_extract(p.raw_json, '$.keywords')
                FROM printings p
                WHERE p.oracle_id = cards.oracle_id AND p.raw_json IS NOT NULL
                LIMIT 1
            )
            WHERE keywords IS NULL
        """)

    # --- Create FTS5 virtual table ---
    # Only create if cards table has required columns (may not in minimal test DBs)
    card_cols = {r[1] for r in conn.execute("PRAGMA table_info(cards)").fetchall()}
    if "oracle_text" in card_cols:
        conn.execute("DROP TABLE IF EXISTS cards_fts")
        conn.execute("""
            CREATE VIRTUAL TABLE cards_fts USING fts5(
                name, type_line, oracle_text,
                content='cards', content_rowid='rowid',
                tokenize='unicode61 remove_diacritics 2'
            )
        """)
        conn.execute("INSERT INTO cards_fts(cards_fts) VALUES('rebuild')")


def _migrate_v42_to_v43(conn: sqlite3.Connection):
    """Add face mana cost columns and fix flavor_name face fallback."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(printings)").fetchall()}
    for col_name in ("face0_mana_cost", "face1_mana_cost"):
        if col_name not in existing:
            conn.execute(f"ALTER TABLE printings ADD COLUMN {col_name} TEXT")

    if "raw_json" in existing:
        conn.execute("""
            UPDATE printings SET
                face0_mana_cost = json_extract(raw_json, '$.card_faces[0].mana_cost'),
                face1_mana_cost = json_extract(raw_json, '$.card_faces[1].mana_cost'),
                flavor_name = COALESCE(
                    json_extract(raw_json, '$.flavor_name'),
                    json_extract(raw_json, '$.card_faces[0].flavor_name')
                )
            WHERE raw_json IS NOT NULL
        """)


def _migrate_v43_to_v44(conn: sqlite3.Connection):
    """Add mtgjson_decks table for the precon/Jumpstart import picker.

    Populated next time `mtg data fetch` runs. Until then the picker shows an empty list.
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mtgjson_decks (
            set_code     TEXT NOT NULL,
            name         TEXT NOT NULL,
            base_name    TEXT NOT NULL,
            variation    INTEGER,
            type         TEXT,
            release_date TEXT,
            main_count   INTEGER NOT NULL DEFAULT 0,
            deck_data    TEXT NOT NULL,
            PRIMARY KEY (set_code, name)
        );
        CREATE INDEX IF NOT EXISTS idx_mtgjson_decks_type ON mtgjson_decks(type);
        CREATE INDEX IF NOT EXISTS idx_mtgjson_decks_set_type ON mtgjson_decks(set_code, type);
    """)


def _migrate_v44_to_v45(conn: sqlite3.Connection):
    """Redefine latest_sealed_prices to take the latest row PER product.

    The v18 definition filtered on a single global MAX(observed_at), so any product
    absent from the most recent fetch vanished from the view even when it had a
    perfectly good price from an earlier day (measured on prod: 2,927 of 3,095
    products visible, ~5% silently dropped). This matches latest_prices, which is
    genuinely per-key most-recent.

    A view cannot be altered in place — it must be dropped and recreated.
    """
    conn.execute("DROP VIEW IF EXISTS latest_sealed_prices")
    conn.execute("""
        CREATE VIEW latest_sealed_prices AS
        SELECT tcgplayer_product_id, low_price, mid_price, high_price,
               market_price, direct_low_price, observed_at
        FROM sealed_prices p
        WHERE p.observed_at = (
            SELECT MAX(p2.observed_at) FROM sealed_prices p2
            WHERE p2.tcgplayer_product_id = p.tcgplayer_product_id
        )
    """)


def _migrate_v45_to_v46(conn: sqlite3.Connection):
    """Denormalise cards.name onto printings so the default sort has an index.

    See idx_printings_card_name in SCHEMA_SQL for the measurement this exists
    for.  Backfilling ~110k rows and building the index takes a few seconds.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(printings)")}
    if "card_name" not in columns:
        conn.execute("ALTER TABLE printings ADD COLUMN card_name TEXT")
    rebuild_card_names(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_printings_card_name "
        "ON printings(card_name, printing_id)"
    )


def _migrate_v46_to_v47(conn: sqlite3.Connection):
    """Add the materialized growth series and the trigger that invalidates it.

    Creates the tables empty and the revision stamp at 0.  Nothing backfills the
    series here: `collection_value_history_meta` is left with no row, which
    growth.history_is_current() reads as "never built", so the first unfiltered
    chart request builds it — the same path that rebuilds it after any later
    collection edit.  Doing it at migration time would put a full-history
    aggregation in front of every `mtg` command on the upgrade run.
    """
    conn.executescript(GROWTH_CACHE_SQL)


def _migrate_v47_to_v48(conn: sqlite3.Connection):
    """Add printings.number_sortable and the index the binder grid sorts on.

    Backfilling 112,809 rows and building the index takes a few seconds.  The
    value is a pure function of collector_number, which is half of
    UNIQUE(set_code, collector_number) and so never changes for a row — the
    backfill is the only time the whole catalogue has to be walked.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(printings)")}
    if "number_sortable" not in columns:
        conn.execute("ALTER TABLE printings ADD COLUMN number_sortable INTEGER")
    rebuild_number_sortable(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_printings_set_sortable "
        "ON printings(set_code, number_sortable, printing_id)"
    )


def rebuild_number_sortable(conn):
    """Recompute printings.number_sortable from collector_number.

    Returns the number of rows corrected.

    PrintingRepository.upsert fills this at ingest, which is where it belongs
    and where every catalogue refresh goes through.  This is the backfill the
    v48 migration runs, and the repair for anything that wrote `printings` by
    hand.  It is idempotent: the encoding reads the collector number and
    nothing else, so running it twice corrects nothing the second time.
    """
    rows = conn.execute(
        "SELECT printing_id, collector_number, number_sortable FROM printings"
    ).fetchall()
    stale = []
    for pid, cn, current in rows:
        encoded = number_sortable(cn)
        if current != encoded:
            stale.append((encoded, pid))
    conn.executemany(
        "UPDATE printings SET number_sortable = ? WHERE printing_id = ?", stale
    )
    conn.commit()
    return len(stale)


def _migrate_v48_to_v49(conn: sqlite3.Connection):
    """Add sets.base_set_size and sets.total_set_size.

    Additive only.  Both values come from outside SQLite -- base_set_size from
    MTGJSON's AllPrintings.json, total_set_size from Scryfall's per-set
    card_count -- so there is nothing here to backfill them from without either
    a network call or a ~500 MB JSON parse, and init_db runs in front of every
    `mtg` command.  The eager backfill is `mtg data backfill-sets`, and
    both ingest paths (`mtg cache all`, `mtg data import`) populate the columns
    as a side effect of data they already hold.  Until one of those runs the
    columns are NULL, which is the value the UI is built to degrade on anyway.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(sets)")}
    if "base_set_size" not in columns:
        conn.execute("ALTER TABLE sets ADD COLUMN base_set_size INTEGER")
    if "total_set_size" not in columns:
        conn.execute("ALTER TABLE sets ADD COLUMN total_set_size INTEGER")


def _migrate_v62_to_v63(conn: sqlite3.Connection):
    """Give a copy a page and slot within its binder, and a binder its page
    size.  Copies already there have no position."""
    for table, column, ddl in (
        ("binders", "slots_per_page", "INTEGER NOT NULL DEFAULT 9 CHECK(slots_per_page > 0)"),
        ("collection", "binder_page", "INTEGER CHECK(binder_page > 0)"),
        ("collection", "binder_slot", "INTEGER CHECK(binder_slot > 0)"),
    ):
        if column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    conn.executescript(POSITION_FOLLOWS_BINDER_SQL)


def _migrate_v63_to_v64(conn: sqlite3.Connection):
    """Add boxes, and each copy's box. Existing copies are in no box."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS boxes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            description TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(collection)")}
    if "box_id" not in columns:
        conn.execute(
            "ALTER TABLE collection ADD COLUMN box_id INTEGER "
            "REFERENCES boxes(id) ON DELETE SET NULL "
            "CHECK (box_id IS NULL OR binder_id IS NULL)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collection_box ON collection(box_id) "
                 "WHERE box_id IS NOT NULL")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(movement_log)")}
    for column in ("from_box_id", "to_box_id"):
        if column not in columns:
            conn.execute(f"ALTER TABLE movement_log ADD COLUMN {column} INTEGER")


def _migrate_v66_to_v67(conn: sqlite3.Connection):
    """Give a batch its own record of the sealed entry it opened.  A cracked
    Jumpstart booster kept it in the notes, which are the person's to edit."""
    if "opened_sealed" not in {row[1] for row in conn.execute("PRAGMA table_info(batches)")}:
        conn.execute("ALTER TABLE batches ADD COLUMN opened_sealed TEXT")
    conn.execute(
        """UPDATE batches SET notes = NULL, opened_sealed = json_object(
               'entry_id', json_extract(notes, '$.sealed_collection_id'))
           WHERE batch_type = 'jumpstart_crack'
             AND CASE WHEN json_valid(notes)
                 THEN json_extract(notes, '$.sealed_collection_id') END IS NOT NULL"""
    )


def _migrate_v67_to_v68(conn: sqlite3.Connection):
    """Record who picked each card of a photo.  NULL is recognition: nothing
    stored before this can tell a person's pick from its own."""
    # An old database may not have the table yet: SCHEMA_SQL creates it, column included.
    columns = {r[1] for r in conn.execute("PRAGMA table_info(ingest_images)")}
    if columns and "picked_by_person" not in columns:
        conn.execute("ALTER TABLE ingest_images ADD COLUMN picked_by_person TEXT")


def _migrate_v69_to_v70(conn: sqlite3.Connection):
    """Orders keep ISO dates, a shipping status from a fixed list, and a tracking number
    and link.  Old text is read by the same rules new text is: a date it cannot read
    and a status it does not say (such as "Delivered", which comes from the copies)
    become null."""
    from mtg_collector.db import order_fields

    columns = {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
    if not columns:
        return
    for name in ("tracking_number", "tracking_url"):
        if name not in columns:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {name} TEXT")
    if not {"order_date", "estimated_delivery", "shipping_status"} <= columns:
        return  # a table from before these fields held none of their text

    def date_or_none(text):
        try:
            return order_fields.iso_date(text)
        except ValueError:
            return None

    for row in conn.execute(
        "SELECT id, order_date, estimated_delivery, shipping_status FROM orders"
    ).fetchall():
        conn.execute(
            "UPDATE orders SET order_date = ?, estimated_delivery = ?, shipping_status = ? "
            "WHERE id = ?",
            (date_or_none(row[1]), date_or_none(row[2]),
             order_fields.legacy_shipping_status(row[3]), row[0]),
        )


def _migrate_v68_to_v69(conn: sqlite3.Connection):
    """Give the catalogue its price floor and its lost days.  A tenant file holds
    neither: the catalogue gets them when a writer next opens it."""
    from mtg_collector.db.connection import shared_is_attached

    if shared_is_attached(conn):
        return
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS price_history_floor (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            since TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS price_lost_days (
            observed_date TEXT PRIMARY KEY,
            recorded_at TEXT NOT NULL
        );
    """)


def _migrate_v72_to_v73(conn: sqlite3.Connection):
    """Index the flavor names, so a name search need not read every printing.
    A tenant file holds no printings: the catalogue gets the index when a writer
    next opens it."""
    from mtg_collector.db.connection import shared_is_attached

    if shared_is_attached(conn):
        return
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_printings_flavor_name"
        " ON printings(flavor_name, printing_id) WHERE flavor_name IS NOT NULL"
    )


def _migrate_v76_to_v77(conn: sqlite3.Connection):
    """Draft state, revision, bot seats, packs and laid-out half-decks.
    The catalogue file holds no drafts."""
    def columns(table):
        return {r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")}

    if not columns("drafts"):
        return
    if "state" not in columns("drafts"):
        conn.execute(
            "ALTER TABLE drafts ADD COLUMN state TEXT NOT NULL DEFAULT 'over' "
            "CHECK (state IN ('under_way', 'over', 'abandoned'))"
        )
    if "rev" not in columns("drafts"):
        conn.execute("ALTER TABLE drafts ADD COLUMN rev INTEGER NOT NULL DEFAULT 0")
    if "is_bot" not in columns("draft_players"):
        conn.execute(
            "ALTER TABLE draft_players ADD COLUMN is_bot INTEGER NOT NULL DEFAULT 0 "
            "CHECK (is_bot IN (0, 1))"
        )
    conn.executescript(DRAFTS_SQL)


def _migrate_v75_to_v76(conn: sqlite3.Connection):
    """A cube's order, and what a saved draft's pull list keeps.  The catalogue file holds
    neither."""
    def columns(table):
        return {r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")}

    if columns("cubes") and "card_order" not in columns("cubes"):
        conn.execute("ALTER TABLE cubes ADD COLUMN card_order TEXT NOT NULL DEFAULT 'name' "
                     "CHECK (card_order IN ('name', 'rarity'))")
    if not columns("draft_players"):
        return
    for column in ("drafted_lands", "pack_names"):
        if column not in columns("draft_players"):
            conn.execute(f"ALTER TABLE draft_players ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
    conn.executescript(DRAFTS_SQL)


def _migrate_v74_to_v75(conn: sqlite3.Connection):
    """The saved drafts' tables, and one expected line a printing, zone *and finish*.
    The catalogue file holds no decks."""
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM main.sqlite_master WHERE type = 'table'")}
    if "decks" not in tables:
        return
    if "deck_expected_cards" in tables:
        # Copied out and back: a rename would reparse every view in the file.
        columns = "id, deck_id, printing_id, zone, quantity, finish"
        conn.execute(f"CREATE TEMP TABLE expected_kept AS SELECT {columns} FROM main.deck_expected_cards")
        conn.execute("DROP TABLE main.deck_expected_cards")
        start = USER_SCHEMA_SQL.index("CREATE TABLE IF NOT EXISTS deck_expected_cards")
        end = USER_SCHEMA_SQL.index("-- Deck card membership")
        for statement in re.sub(r"--[^\n]*", "", USER_SCHEMA_SQL[start:end]).split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute(f"INSERT INTO deck_expected_cards ({columns}) SELECT {columns} FROM expected_kept")
        conn.execute("DROP TABLE expected_kept")
    # A trigger cannot be split on ";", and CREATE ... IF NOT EXISTS is safe to run whole.
    conn.executescript(DRAFTS_SQL)


def _migrate_v73_to_v74(conn: sqlite3.Connection):
    """Give each printing its price and each order of unowned cards its index.
    A tenant file holds no printings, as in v73."""
    from mtg_collector.db.connection import shared_is_attached

    if shared_is_attached(conn):
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(printings)")}
    for column in ("price_tcg", "price_ck"):
        if column not in columns:
            conn.execute(f"ALTER TABLE printings ADD COLUMN {column} REAL")
    if conn.execute("SELECT 1 FROM latest_prices LIMIT 1").fetchone():
        refresh_printing_prices(conn)
    start = SCHEMA_SQL.index("CREATE INDEX IF NOT EXISTS idx_printings_price_tcg")
    end = SCHEMA_SQL.index("-- Full-text search on cards")
    for statement in SCHEMA_SQL[start:end].split(";"):
        if statement.strip():
            conn.execute(statement)


def _migrate_v71_to_v72(conn: sqlite3.Connection):
    """Let go of the copies still on order in a canceled order, as canceling one does
    (`CollectionRepository.erase_on_order`).  v70 read old statuses as ``canceled``
    without that step, so those copies counted as on their way for good.  Received
    copies stay.  The delete triggers drop any deck or cube hold with the copy."""
    from mtg_collector.utils import now_iso

    columns = {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
    if "shipping_status" not in columns:
        return  # a catalogue file holds no orders
    rows = conn.execute(
        "SELECT c.id, c.batch_id, c.binder_id FROM collection c JOIN orders o ON o.id = c.order_id "
        "WHERE o.shipping_status = 'canceled' AND c.status = 'ordered'"
    ).fetchall()
    ts = now_iso()
    for copy_id, batch_id, binder_id in rows:
        conn.execute("DELETE FROM ingest_lineage WHERE collection_id = ?", (copy_id,))
        conn.execute("UPDATE batches SET card_count = card_count - 1 WHERE id = ?", (batch_id,))
        conn.execute("UPDATE binders SET updated_at = ? WHERE id = ?", (ts, binder_id))
        conn.execute("DELETE FROM collection WHERE id = ?", (copy_id,))


def _migrate_v70_to_v71(conn: sqlite3.Connection):
    """Add the front face's defense and the back face's stats, backfilled from
    raw_json.  A tenant file holds no printings: the catalogue gets the columns
    when a writer next opens it."""
    from mtg_collector.db.connection import shared_is_attached

    if shared_is_attached(conn):
        return
    existing = {r[1] for r in conn.execute("PRAGMA table_info(printings)")}
    for col_name in ("defense", "face1_power", "face1_toughness", "face1_loyalty", "face1_defense"):
        if col_name not in existing:
            conn.execute(f"ALTER TABLE printings ADD COLUMN {col_name} TEXT")

    if "raw_json" in existing:
        conn.execute("""
            UPDATE printings SET
                defense = COALESCE(
                    json_extract(raw_json, '$.defense'),
                    json_extract(raw_json, '$.card_faces[0].defense')
                ),
                face1_power = json_extract(raw_json, '$.card_faces[1].power'),
                face1_toughness = json_extract(raw_json, '$.card_faces[1].toughness'),
                face1_loyalty = json_extract(raw_json, '$.card_faces[1].loyalty'),
                face1_defense = json_extract(raw_json, '$.card_faces[1].defense')
            WHERE raw_json IS NOT NULL
        """)


def _migrate_v64_to_v65(conn: sqlite3.Connection):
    """Give cubes metadata.  A cube with no rows has none: every existing cube."""
    conn.executescript(CUBE_METADATA_SQL)


def _migrate_v65_to_v66(conn: sqlite3.Connection):
    """Record the commander of each commander deck whose lists settle it
    (DeckRepository.record_commander); no card changes zone."""
    from mtg_collector.db.models import DeckRepository

    repo = DeckRepository(conn)
    for row in conn.execute("SELECT id FROM decks WHERE format = 'commander'").fetchall():
        repo.record_commander(row["id"])


def _migrate_v61_to_v62(conn: sqlite3.Connection):
    """Give a cube the storage_location a deck and a binder have.  A database
    migrated through v59 in this same run already has it, from CUBES_SQL."""
    if "storage_location" not in {row[1] for row in conn.execute("PRAGMA table_info(cubes)")}:
        conn.execute("ALTER TABLE cubes ADD COLUMN storage_location TEXT")


def _migrate_v60_to_v61(conn: sqlite3.Connection):
    """Add cube_packs: the decks a cube owns as its packs, one cube per deck."""
    conn.executescript(CUBE_PACKS_SQL)


def _migrate_v59_to_v60(conn: sqlite3.Connection):
    """Add cube_copies: the copies a cube holds, exclusive with decks."""
    conn.executescript(CUBE_COPIES_SQL)


def _migrate_v58_to_v59(conn: sqlite3.Connection):
    """Add cubes: a container with a card list, a source rule and a change log."""
    conn.executescript(CUBES_SQL)


def _migrate_v57_to_v58(conn: sqlite3.Connection):
    """Give each copy one deck.  Idea and ready decks used to list copies other
    decks held, so a copy could sit on two.  The row with the lowest id keeps it;
    each other row moves to a free copy of the same printing and finish, or is
    removed.  Every change is a movement_log note, for a person to read."""
    from mtg_collector.utils import now_iso

    chosen: set = set()
    dupes = conn.execute(
        "SELECT dc.id, dc.deck_id, dc.zone, dc.collection_id, col.printing_id, col.finish, "
        "(SELECT k.deck_id FROM deck_cards k WHERE k.collection_id = dc.collection_id "
        " ORDER BY k.id LIMIT 1) AS keeper "
        "FROM deck_cards dc JOIN collection col ON col.id = dc.collection_id "
        "WHERE dc.id != (SELECT MIN(k.id) FROM deck_cards k WHERE k.collection_id = dc.collection_id) "
        "ORDER BY dc.id"
    ).fetchall()
    for row in dupes:
        free = conn.execute(
            "SELECT col.id FROM collection col WHERE col.printing_id = ? AND col.finish IS ? "
            "AND col.status = 'owned' AND col.binder_id IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM deck_cards k WHERE k.collection_id = col.id) "
            "ORDER BY col.id",
            (row["printing_id"], row["finish"]),
        ).fetchall()
        target = next((r["id"] for r in free if r["id"] not in chosen), None)
        if target is None:
            conn.execute("DELETE FROM deck_cards WHERE id = ?", (row["id"],))
            note = (f"v58: copy {row['collection_id']} also in deck {row['keeper']}; "
                    f"no free copy, removed")
        else:
            chosen.add(target)
            conn.execute("UPDATE deck_cards SET collection_id = ? WHERE id = ?",
                         (target, row["id"]))
            note = (f"v58: copy {row['collection_id']} also in deck {row['keeper']}; "
                    f"moved to copy {target}")
        conn.execute(
            "INSERT INTO movement_log (collection_id, from_deck_id, to_deck_id, "
            "from_binder_id, to_binder_id, from_zone, to_zone, changed_at, note) "
            "VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?)",
            (row["collection_id"], row["deck_id"], None if target is None else row["deck_id"],
             row["zone"], None if target is None else row["zone"], now_iso(), note),
        )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_deck_cards_one_deck_per_copy "
        "ON deck_cards(collection_id) WHERE collection_id IS NOT NULL"
    )


def _migrate_v56_to_v57(conn: sqlite3.Connection):
    """Deleting a copy deletes its deck rows; drop the rows already left behind.
    Only a non-NULL collection_id naming no copy is debris here: a NULL row still
    has a live writer (the expected-list printing swap) and is left alone."""
    conn.executescript(DECK_CARDS_FOLLOW_COLLECTION_DELETE_SQL)
    conn.execute(
        "DELETE FROM deck_cards WHERE collection_id IS NOT NULL"
        " AND collection_id NOT IN (SELECT id FROM collection)"
    )


def _migrate_v55_to_v56(conn: sqlite3.Connection):
    """Repoint deck rows that drifted from their copy.  Editing a copy's printing
    once left `deck_cards.printing_id` behind; fixing the writers did not repair
    rows already saved that way.

    A row can also name a deleted copy (split mode runs with foreign keys off, so
    ON DELETE SET NULL never fires); it has no printing to take and is left alone."""
    conn.execute(
        "UPDATE deck_cards SET printing_id ="
        " (SELECT c.printing_id FROM collection c WHERE c.id = deck_cards.collection_id)"
        " WHERE collection_id IN (SELECT id FROM collection) AND printing_id IS NOT"
        " (SELECT c.printing_id FROM collection c WHERE c.id = deck_cards.collection_id)"
    )


def _migrate_v54_to_v55(conn: sqlite3.Connection):
    """Add deck groups and a deck's membership in one."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS deck_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE CHECK (name <> ''),
            description TEXT,
            format TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(decks)")]
    if "deck_group" not in cols:
        conn.execute(
            "ALTER TABLE decks ADD COLUMN deck_group TEXT"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_decks_group ON decks(deck_group)")


def _migrate_v53_to_v54(conn: sqlite3.Connection):
    """Add the holdings outbox and its triggers.  Existing rows are not in it:
    `mtg_collector.lake.holdings_outbox.emit` backfills them."""
    # A database migrating from an old version may not have sealed_collection
    # yet (it is created by SCHEMA_SQL, not by the chain); a trigger on a missing
    # table is an error, so each trigger is created only where its table is.
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    head, *triggers = HOLDINGS_OUTBOX_SQL.split("CREATE TRIGGER IF NOT EXISTS ")
    conn.executescript(head)
    for t in triggers:
        table = t.split(" ON ", 1)[1].split()[0]
        if table in tables:
            conn.executescript("CREATE TRIGGER IF NOT EXISTS " + t)


def _migrate_v52_to_v53(conn: sqlite3.Connection):
    """Move cards_fts out of a tenant file: under a shared catalogue it lives there.

    A copy left in `main` would shadow shared.cards_fts by name resolution and
    keep a catalog-sized index per tenant.  Monolithic databases keep theirs.
    """
    from mtg_collector.db.connection import shared_is_attached

    if shared_is_attached(conn):
        conn.execute("DROP TABLE IF EXISTS main.cards_fts")


def _migrate_v51_to_v52(conn: sqlite3.Connection):
    """Add deck_expected_cards.finish — carry MTGJSON isFoil through the pipeline.

    NULL means "use the printing's default finish rule at acquire time"
    (nonfoil when available, else the single available finish).  A non-NULL
    value pins the finish explicitly — used by precons_import when
    MTGJSON reports isFoil=true so a card with both finishes is acquired as
    foil rather than nonfoil.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(deck_expected_cards)")}
    if "finish" not in columns:
        conn.execute("ALTER TABLE deck_expected_cards ADD COLUMN finish TEXT")


def _migrate_v50_to_v51(conn: sqlite3.Connection):
    """Add mtgjson_printings.side — which face of a card the row describes.

    Additive only, and deliberately left NULL.  `side` comes from
    AllPrintings.json and there is nothing in the database to derive it from:
    the two rows a double-faced card produces differ only in `uuid` and their
    Card Kingdom links, both of which are opaque.  A ~500 MB JSON parse in
    front of every `mtg` command is not the price of a column, so the fill is
    the ordinary re-import — `mtg data refresh-catalog`, which the
    mtgc-catalog-refresh timer runs daily at 01:00.

    Until it runs, `side` is NULL on every row and mtgjson_faces resolves a
    duplicated printing_id on `uuid` alone: one row per card rather than
    whichever the seek reached first, which is already what the old query
    lacked.  The re-import then makes it the front face.
    """
    from mtg_collector.db.connection import suspend_shared_shadow

    # Both statements name mtgjson_printings, which is a SHARED_TABLE: with the
    # shadow up the name resolves to a temp view, and SQLite answers "cannot add
    # a column to a view" / "views may not be indexed" rather than touching the
    # table.  Same reason init_db suspends it around SCHEMA_SQL.
    with suspend_shared_shadow(conn):
        columns = {row[1] for row in conn.execute("PRAGMA table_info(mtgjson_printings)")}
        if "side" not in columns:
            conn.execute("ALTER TABLE mtgjson_printings ADD COLUMN side TEXT")
        # idx_mtgjson_printing widens to (printing_id, side, uuid) so the
        # resolution's ORDER BY is read off the index.  A widening is a
        # replacement, which CREATE INDEX IF NOT EXISTS would skip.
        conn.execute("DROP INDEX IF EXISTS idx_mtgjson_printing")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mtgjson_printing "
            "ON mtgjson_printings(printing_id, side, uuid)"
        )


def _migrate_v49_to_v50(conn: sqlite3.Connection):
    """Denormalise printings.card_name onto collection so the owned sort has an index.

    v46 did this for the printings-driven templates.  The owned/default
    template drives from `collection`, so no index on `printings` can order it
    -- see idx_collection_card_name in SCHEMA_SQL for the measurement.

    Backfilling ~121k rows and building the index takes a few seconds.  Under
    split-DB the read of `printings` resolves through the temp shadow views to
    the ATTACHed shared catalogue, which is where the names actually are;
    `collection` is never shared, so the write always lands in this database.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(collection)")}
    if "card_name" not in columns:
        conn.execute("ALTER TABLE collection ADD COLUMN card_name TEXT")
    rebuild_collection_card_names(conn)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_collection_card_name "
        "ON collection(card_name, printing_id, finish, condition, status, order_id)"
    )


def rebuild_collection_card_names(conn):
    """Resync collection.card_name from printings.card_name.

    Returns the number of rows corrected.

    Every write that sets a collection row's printing_id sets card_name from
    the same subquery, so this is not how the column is normally filled -- it
    is the v50 backfill, and the repair for the one thing those writes cannot
    see: a card renamed upstream.  A rename lands in `cards`, rebuild_card_names()
    carries it to `printings`, and this carries it the last hop.  `mtg data
    refresh-catalog` runs both, in that order, so the staleness window is the
    same one printings.card_name already has: until the next catalogue refresh
    a renamed card sorts under its previous name, and nothing displayed is
    affected -- the sort is the only thing that reads this column.

    Idempotent: the WHERE clause matches only rows whose copy disagrees, so a
    second run corrects nothing.
    """
    cursor = conn.execute(
        """
        UPDATE collection SET card_name = (
            SELECT p.card_name FROM printings p
            WHERE p.printing_id = collection.printing_id
        )
        WHERE card_name IS NOT (
            SELECT p.card_name FROM printings p
            WHERE p.printing_id = collection.printing_id
        )
        """
    )
    conn.commit()
    return cursor.rowcount


def rebuild_card_names(conn):
    """Resync printings.card_name from cards.name.

    Returns the number of rows corrected.

    printings.card_name is a denormalised copy, so an upstream rename lands in
    `cards` and leaves `printings` stale.  This is the repair, and it is called
    beside rebuild_fts() after `mtg cache` for the same reason: both are derived
    from `cards`, and the refresh that delivers a rename is the moment to rebuild
    what was derived from the old name.  Between refreshes a renamed card sorts
    under its previous name — the sort is the only thing that reads this column,
    never the name displayed.
    """
    cursor = conn.execute(
        """
        UPDATE printings SET card_name = (
            SELECT c.name FROM cards c WHERE c.oracle_id = printings.oracle_id
        )
        WHERE card_name IS NOT (
            SELECT c.name FROM cards c WHERE c.oracle_id = printings.oracle_id
        )
        """
    )
    conn.commit()
    return cursor.rowcount


def rebuild_fts(conn):
    """Rebuild the cards_fts full-text search index.

    Call after bulk imports (cache all) to sync FTS with cards table.
    """
    # Ensure FTS table exists
    existing = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='cards_fts'"
    ).fetchone()
    if not existing:
        conn.execute("""
            CREATE VIRTUAL TABLE cards_fts USING fts5(
                name, type_line, oracle_text,
                content='cards', content_rowid='rowid',
                tokenize='unicode61 remove_diacritics 2'
            )
        """)
    conn.execute("INSERT INTO cards_fts(cards_fts) VALUES('rebuild')")
    conn.commit()


def drop_all_tables(conn: sqlite3.Connection):
    """Drop all tables (for testing/reset)."""
    conn.executescript("""
        DROP TABLE IF EXISTS cards_fts;
        DROP VIEW IF EXISTS latest_sealed_prices;
        DROP VIEW IF EXISTS sealed_collection_view;
        DROP VIEW IF EXISTS collection_view;
        DROP TABLE IF EXISTS latest_prices;
        DROP TABLE IF EXISTS tcgplayer_groups;
        DROP TABLE IF EXISTS sealed_prices;
        DROP TABLE IF EXISTS sealed_product_cards;
        DROP TABLE IF EXISTS sealed_collection;
        DROP TABLE IF EXISTS sealed_products;
        DROP TABLE IF EXISTS price_fetch_log;
        DROP TABLE IF EXISTS price_history_floor;
        DROP TABLE IF EXISTS price_lost_days;
        DROP TABLE IF EXISTS prices;
        DROP TABLE IF EXISTS mtgjson_decks;
        DROP TABLE IF EXISTS mtgjson_booster_configs;
        DROP TABLE IF EXISTS mtgjson_booster_sheets;
        DROP TABLE IF EXISTS mtgjson_printings;
        DROP TABLE IF EXISTS mtgjson_uuid_map;
        DROP TABLE IF EXISTS edhrec_recommendations;
        DROP TABLE IF EXISTS deck_cards;
        DROP TABLE IF EXISTS deck_expected_cards;
        DROP TABLE IF EXISTS movement_log;
        DROP TABLE IF EXISTS status_log;
        DROP TABLE IF EXISTS wishlist;
        DROP TABLE IF EXISTS settings;
        DROP TABLE IF EXISTS ingest_images;
        DROP TABLE IF EXISTS ingest_lineage;
        DROP TABLE IF EXISTS batches;
        DROP TABLE IF EXISTS ingest_cache;
        DROP TABLE IF EXISTS collection_views;
        DROP TABLE IF EXISTS collection_value_history;
        DROP TABLE IF EXISTS collection_value_history_meta;
        DROP TABLE IF EXISTS collection_rev;
        DROP TABLE IF EXISTS collection;
        DROP TABLE IF EXISTS decks;
        DROP TABLE IF EXISTS deck_states;
        DROP TABLE IF EXISTS binders;
        DROP TABLE IF EXISTS boxes;
        DROP TABLE IF EXISTS orders;
        DROP TABLE IF EXISTS printings;
        DROP TABLE IF EXISTS cards;
        DROP TABLE IF EXISTS sets;
        DROP TABLE IF EXISTS schema_version;
    """)
    conn.commit()
