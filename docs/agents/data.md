# The schema and where tables live

## Data model



### Core join chain

```
cards (oracle_id PK)             — abstract card identity (name, colours, mana cost, oracle text)
  └─ printings (printing_id PK)  — specific printing (art, rarity, image_uri, finishes)
       └─ collection (id PK)     — one row per physical card you own/ordered/sold
            ├─ orders (id PK)    — purchase order (vendor, totals, shipping)
            ├─ decks (id PK)     — named deck (format, sleeve, deck box, zones)
            └─ binders (id PK)   — named binder (colour, type)

sets (set_code PK)               — set metadata, `cards_fetched_at` cache marker,
                                   `base_set_size` / `total_set_size` (see `nightly.md`, "Set sizes")
collection_views (id PK)         — saved filters + column layout for the collection page
```

`card → printing → collection entry → optional order` is the fundamental chain. `collection_view` (VIEW) denormalises it. `latest_prices` (VIEW) gives the most recent price per (set_code, collector_number, source, type).

### Other tables

- `wishlist` — FK to `cards` (oracle-level) or `printings` (specific). Priority, max price, fulfilled status.
- `ingest_cache` — cached OCR + Claude results by image MD5 to avoid reprocessing.
- `ingest_images` — persistent web ingest pipeline state (`READY_FOR_OCR` → `PROCESSING` → `DONE` / `ERROR`).
- `ingest_lineage` — maps collection entries back to the source image.
- `decks`, `deck_cards`, `deck_states` — decks with format, sleeve, box, location, and Jumpstart/precon origin metadata.
- `deck_expected_cards` — expected card list (precons, Jumpstart, drafts). One line a deck, printing, zone and finish; a writer that adds to a line adds to the printing's line whatever its finish (`DeckRepository.plan_more`). Completeness compared via `oracle_id` join.
- `drafts`, `draft_players`, `draft_packs`, `draft_pack_cards`, `draft_half_decks` — drafts sent by the virtual table or saved from `/draft`: cube, group, state (`under_way`/`over`/`abandoned`), monotonic `rev`, players (including `is_bot` and deck by id, forgotten by trigger when deleted), dealt packs (`sealed`/`drafted`/`unused`) and their cards (record of the cut only; never holds, assigns or moves a copy), and laid-out half-decks for pack drafts; `draft_ticks` is the pull list's ticks.
- `binders` — colour, type, storage location.
- `cube_metadata` — a cube's flat key/value map, one row per key, set by clients and never interpreted by the server; `list_cubes` filters by it.
- `boxes` — name and description. A copy is in at most one binder or box (`collection.box_id`, held by a CHECK).
- `collection_views` — saved filter/search configurations.
- `status_log`, `movement_log` — append-only audit of status changes and deck/binder moves.
- `settings` — key-value config (`price_sources`, `image_display`, …).
- `batches` — unified groupings for every ingestion flow (corner, OCR, CSV, manual ID, orders, sealed_open) with optional deck assignment.
- `sealed_products`, `sealed_product_cards` — MTGJSON-derived sealed product catalogue with pre-resolved card contents.
- `sealed_collection`, `sealed_prices`, `latest_sealed_prices` (VIEW) — owned sealed inventory and price history.
- `mtgjson_uuid_map`, `mtgjson_printings`, `mtgjson_booster_sheets`, `mtgjson_booster_configs`, `tcgplayer_groups` — MTGJSON / TCGPlayer reference data.
- `edhrec_recommendations` — fetched by `mtgc-land` and imported by `mtgc-derive`.
- `prices`, `price_fetch_log` — append-only price time series and ingest log.
- `collection_value_history`, `collection_value_history_meta`, `collection_rev` — the
  materialized growth series (written only by `mtg lake value`), what it was built from, and the trigger-maintained stamp
  that says when the collection last changed. See `nightly.md`, "Growth chart".

Schema version is `SCHEMA_VERSION` in `db/schema.py` — read the constant, never a
number written down elsewhere. Auto-migrations live in the same file, and
`init_db` raises `SchemaIntegrityError` if the recorded version is current but
objects `SCHEMA_SQL` defines are missing (`mtg db verify` checks this on demand). Repository classes in `db/models.py`: `CardRepository`, `SetRepository`, `PrintingRepository`, `CollectionRepository`, `OrderRepository`, `WishlistRepository`, `SealedProductRepository`, `SealedProductCardRepository`, `SealedCollectionRepository`, `DeckRepository`, `BinderRepository`, `CollectionViewRepository`, `BatchRepository`.

Default DB location: `~/.mtgc/collection.sqlite` (override: `--db` or `MTGC_DB`).

### Conventions

- Collection statuses: `owned`, `ordered`, `listed`, `sold`, `traded`, `gifted`, `lost`, `removed`. Which may change to which, and when a copy may be deleted, is one rule in `db/models.py` (`CollectionRepository.VALID_TRANSITIONS`, `change_status`, `delete_with_lineage`): the dispose and delete endpoints, bulk delete, `set_copy_status`, `delete_copy`, the ingest corrections (reset, refinish, remove-card, correct; an image's copies all go or none do, and `mtg ingest-requeue --image` too), `mtg delete` and `mtg edit --status` all decide by it, and a copy a deck or cube holds is refused by all of them. The one exception: an `ordered` copy only a cube holds can be deleted (and leaves the cube), since nothing else records that it will never arrive; a deck, a cube's pack included, still refuses. Pages are told what a copy may become by `/api/collection/copies` and render it with `static/copy-status.js`; no page holds its own table.
- RARITY_MAP: `C` common, `U` uncommon, `R` rare, `M` mythic, `P` promo, `L` land (= common), `T` token.
- `colors`, `finishes`, `promo_types` columns store JSON arrays as TEXT — use `json.loads()`, never SQL array ops.
- `acquired_at` is stored as a full ISO 8601 UTC string (`2024-03-15T12:34:56.789Z`); the `added:` search keyword compares on the 19-char prefix in the user's local timezone.

## Catalog placement (multi-tenancy 4)

`db/schema.py` holds two DDL constants: `USER_SCHEMA_SQL` (a tenant file) and `SHARED_SCHEMA_SQL`
(catalogue, prices, sealed reference, `cards_fts`); the registry's is in `db/registry.py`. `SCHEMA_SQL` is
user+shared for a monolithic DB. `init_db` on a connection with `shared` attached creates user
objects only, and `get_current_version` reads `main.schema_version` (unqualified it would find
the catalogue's). `cards_fts` is reached by plain name resolution: a tenant file holds none, so
SQLite falls through to `shared`; the v53 migration drops a split-mode copy. No request handler
writes the catalogue: price fetches are the chain's `mtgc-prices` link / `mtg data fetch-prices` only
(`tests/test_catalog_placement.py` pins it).

A migration that returns early when `shared_is_attached(conn)` ("the catalogue gets it when a
writer next opens it") is run by `mtg db upgrade-catalogue`, which opens the shared file as its own
writer. `deploy/deploy.sh` runs it with the new image **before** the restart, so a failure stops the
deploy with the old build serving and the catalogue at its old version (the version row is written
last). The server refuses to start on a catalogue older than `SCHEMA_VERSION`
(`require_catalogue_current`), naming both versions and that command. A new migration of this kind
needs no extra step; one that must not run on a catalogue needs no change either.

## Card data access policy

All runtime lookups MUST use the local database. Never Scryfall API. See `architecture/CARD_DATA_ACCESS.md`. The Scryfall API is only used by `mtg setup` / `mtg cache all` to populate the DB.

## WAL mode

SQLite connections use `PRAGMA journal_mode = WAL` (set in `db/connection.py`). Multi-minute price-fetch transactions no longer block readers. **Backup and restore must use `sqlite3.backup()`, not `cp`** — see `tests/ui/conftest.py:_BACKUP_CMD` / `_RESTORE_CMD`. Plain `cp` over the main file leaves WAL state behind; under sustained writes the server can serve stale frames.

## Pitfalls

- **A copy is in one place: a deck, a cube, a binder or a box.** The repository refuses a second (HTTP 409). Use `move_cards()` / `move_copies()` to reassign atomically.
- **JSON arrays stored as TEXT.** `colors`, `finishes`, `promo_types`, `keywords` are JSON-encoded strings. Use `json.loads()`, never SQL array operations.
- **Card not in local DB → tell user to run `mtg cache all`.** Do not fall back to Scryfall API.
- **Test fixture goes stale after schema migrations.** Regenerate with `uv run python scripts/build_test_fixture.py`, then recreate the seed volume with `bash deploy/seed.sh --force`. The full fixture (with sealed product contents) requires `~/.mtgc/AllPrintings.json` — run `mtg data fetch` first.
- **Restoring DB snapshots with `cp` under WAL mode is broken.** See "WAL mode". Use `sqlite3.backup()`.
- **Never use `rowid` on a shared reference table.** Deployed instances ATTACH `shared.sqlite` and shadow every table in `SHARED_TABLES` with a temp `CREATE VIEW … AS SELECT * FROM shared.<t>`. Views have no rowid, and SQLite resolves `rowid` against one to **NULL rather than an error** — so a join keyed on it silently matches nothing instead of failing loudly. Key on a real unique column (`uuid`, `printing_id`, the PK).
