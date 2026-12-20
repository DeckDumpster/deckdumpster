# Photo reading, orders, imports and sealed

## Sealed product flow

`/sealed` lists products from `sealed_products` (imported by the chain's `mtgc-prices` link from MTGJSON) and the user's own sealed inventory from `sealed_collection`. Opening a product calls `/api/sealed/open`, which uses pre-resolved `sealed_product_cards` rows to insert real `collection` entries (no Scryfall lookup at runtime). Sealed prices are a separate time series (`sealed_prices` + `latest_sealed_prices` view) so booster-box prices don't collide with single-card prices. The page is `sealed.html` with `sealed.js`, built on the shared page parts: one row per product and standing, and the search box (`s:`, `t:`, `year:`, `is:`) is the only filter. Opening takes a `quantity` of an entry (a crack takes one), leaving the rest in its old standing. `tests/test_sealed_page.py` walks it.

## Order ingestion

`order_parser.py` auto-detects format (`tcg_html`, `tcg_text`, `ck_text`) → `ParsedOrder`. `order_resolver.py` maps vendor set names to DB set codes via `SET_NAME_MAP` + DB lookup, then resolves to specific printings with treatment-aware matching (borderless, extended art, showcase, etched, etc.). An order's dates are ISO (`YYYY-MM-DD`) and its `shipping_status` is `not_confirmed`, `shipped` or `canceled` (null when the source gives none), with an optional `tracking_number` and `tracking_url`; the rules live in `db/order_fields.py` and `OrderRepository` applies them to every write. `seller_url` (TCGplayer only) is worked out from source and number, not stored. Re-importing a stored order `(order_number, seller_name)` adds the copies it lacks and refreshes the shipping status, tracking and expected delivery the paste states (a paste that states none leaves them alone). An order that becomes `canceled`, by any route, deletes its copies still `ordered` along with their deck and cube holds; a canceled paste adds no copies.

## OCR ingest pipeline

Web upload at `/upload` enqueues an `ingest_images` row with status `READY_FOR_OCR`. A background thread pool (`_ingest_executor` in `crack_pack_server.py`) picks it up, runs OCR + Claude vision, and moves it through `PROCESSING` → `DONE` (or `ERROR`). `/recent` is the Review page (`static/review.html`): status and the choice of printing. Recognition's pick is a suggestion: `/api/ingest2/batch-ingest` with no photo named files only the cards a person confirmed (`picked_by_person`). `services/agent.py` implements the agentic tool-use loop (two tools: `query_local_db`, `analyze_image`). If `ANTHROPIC_API_KEY` is unset, the server logs `pending image(s) waiting — ANTHROPIC_API_KEY not set, skipping processing` and doesn't process — but it does still serve.

## Claude API retry behaviour

Exponential backoff at 3s / 6s / 12s / 24s. Bails immediately on 400 (no retry). See `services/claude.py`.

## Card ingestion via `resolve_and_add_ids()`

Both `mtg ingest-ids` and `mtg ingest-corners` funnel through `resolve_and_add_ids()` in `cli/ingest_ids.py`: look up printing by (set_code, collector_number), create a collection entry with finish / condition / source, fail visibly if not cached (tell the user to run `mtg cache all`).
