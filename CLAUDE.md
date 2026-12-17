## When to escalate to Ryan, and when to just do the work

**As of 2026-08-26 there is no approval gate.** A bead you file is not deferred by default —
work proceeds unless it matches the escalate list below. If you file a bead and move on
without acting on it (or dispatching it), that is the exact bug this policy replaces: 130
real findings sat parked and invisible under the old gate, including a bug Ryan hit himself.

**Escalate** (label the bead `needs-ryan`, state the decision as a question with a default,
say what's blocked vs. not, say what it costs to reverse): anything needing a credential,
account or console only Ryan holds; destructive or irreversible action on production data;
a product decision about what a feature IS or what a number MEANS; work outside the approved
design's Intent; anything that changes when he gets paged; a choice between two defensible
options where the wrong one is expensive to undo.

**Proceed, do not ask:** bug fixes with one clearly correct answer; missing tests or a stale
spec; wrong docs; behaviour-preserving refactors and cleanups behind a green suite;
operational fixes with an existing runbook; anything an approved design already implies,
even if not itemised. **Filing is not a substitute for doing.**

## Project Overview

MTG Card Collection Builder. Web app (primary) plus a CLI (bulk ingest / scripting / batch jobs). All runtime data lives in a local SQLite database under `~/.mtgc/`. Card data, prices, and sealed-product catalogue are pulled from Scryfall, MTGJSON, and TCGPlayer **only during setup / scheduled refresh** — every page render, search, and API call hits SQLite. The web UI is what users actually touch; the CLI is for headless flows (corner / OCR / order ingestion, exports, deploy automation).

## Development notes

- **Always use `uv`** for Python operations: `uv sync`, `uv run pytest`, `uv run ruff check mtg_collector/`, `uv run mtg ...`. Never `pip`, `python -m venv`, or `make`.
- `ruff` is a dev dependency — `uv run ruff` is always available.
- **STORE DATA IN THE LOCAL DB. DO NOT add runtime calls to Scryfall / MTGJSON / any external service in request handlers.** External services are only touched during `mtg setup`, `mtg cache`, `mtg data fetch*`, and the lakehouse timer chain (`mtgc-land` → `mtgc-derive` → `mtgc-prices` → `mtgc-ship` → `mtgc-value`, 08:00 UTC; `deploy/LAKE-DR.md`).
- **NEVER add fallback logic.** Errors should propagate. No fallback content, no silent defaults, no swallowed exceptions. Let it crash visibly.
- As few error paths as possible. Aggressively limit modality — defaults are good enough for everyone.
- **Tests that demonstrate bugs must fail.** A passing test means the bug is fixed; a failing test means the bug still exists. Never assert the broken behaviour.
- **After implementing any feature with UI changes, run `/qa-finish`.** This skill (`.claude/skills/qa-finish/SKILL.md`) deploys a test container, walks the feature, and writes intent + hint + implementation YAML/Python under `tests/ui/`. Do not hand-write UI scenario tests outside this workflow.

## Before `work submit`

Run the tiers your change touches: `testenv --suites <lint|unit|integration|ui> spira/<bead> deckdumpster`
(declared in `.spira/testenv.toml`, mirroring `deploy/ci.sh`; with no `--suites` it runs `lint` and `unit`).
Commit first — it tests the committed branch. Keep that file's tiers in step with `deploy/ci.sh`.

## Commands

```bash
uv sync                                                # Install deps
uv run ruff check mtg_collector/                       # Lint
uv run shot-scraper install                            # One-time: Chromium for Playwright

# --- Test tiers, in order of speed ---

# 1. Unit tests — no container, no network (~2.5 min, includes generative fuzz)
uv run pytest tests/ --ignore=tests/ui --ignore=tests/integration

# 2. Targeted search tests — fast iteration (~20s)
uv run pytest tests/test_search_compiler.py tests/test_search_corpus.py -q

# 3. Integration tests — need a running container instance, and `deploy/setup.sh` and
#    `deploy/deploy.sh` install only on ubuntu-mini-0 (`deploy/prod-host`) or a CI runner
#    that claims itself with MTGC_CI_RUNNER; anywhere else they refuse. So the integration and
#    ui tiers run in CI's gate, and a deploy-script change is verified with the stub-driven
#    `tests/test_deploy_*.py`: `testenv --suites unit spira/<bead> deckdumpster`. Never install
#    an instance from a builder worktree (sp-9qmwuq).
uv run pytest tests/integration/ --instance <instance>   # only where an instance is running

# MCP conformance (in tier 3's directory, needs no container) — needs dumpster-kit's
# mcp-conformance on PATH: flake.nix pins it, deploy/runner-deps.sh installs it
uv run pytest tests/integration/test_mcp_conformance.py

# 4. Scryfall comparison corpus — opt-in, cached in tests/.scryfall_cache.sqlite (~30s warm)
uv run pytest tests/test_search_scryfall.py --scryfall

# 5. UI scenario tests — Playwright + Claude Vision, expensive (~15-20 min full suite)
uv run pytest tests/ui/ -v --instance <instance>

# Always-skipped: 7 order parser tests need real vendor HTML files (not in repo).

# 6. Everything CI runs, in one script (~25 min; the whole of ci.yml)
INSTANCE=ci-<yourname> bash deploy/ci.sh

# --- App ---
mtg setup                                              # DB + Scryfall cache + MTGJSON
mtg setup --demo                                       # + ~50 demo cards
mtg setup --demo --from-fixture tests/fixtures/test-data.sqlite   # Fast bring-up
mtg crack-pack-server                                  # Web UI on port 8080

# --- Deployment (rootless Podman, per-instance isolation) ---
bash deploy/seed.sh                                    # One-time reusable seed volume (~15-30 min)
bash deploy/seed.sh --force                            # Recreate after schema migrations
# setup.sh / deploy.sh: run on ubuntu-mini-0 only (deploy/prod-host), or a CI runner (MTGC_CI_RUNNER)
bash deploy/setup.sh <name> --test                     # Pre-built fixture (~seconds)
bash deploy/setup.sh <name> --init                     # Clone seed volume (~seconds)
bash deploy/setup.sh <name>                            # No data (auto-port, inherits API key)
bash deploy/deploy.sh <name>                           # Rebuild image + restart
bash deploy/teardown.sh <name> [--purge]               # Stop / remove
bash deploy/prune-instances.sh                         # Clean up orphaned test instances
systemctl --user start mtgc-<name>                     # Start / status
```

## What CI runs

`.github/workflows/ci.yml` checks out the repo and runs `bash deploy/ci.sh`. It has no
other step, so **anything not invoked from `deploy/ci.sh` never runs in CI** — wire new
gates in there. The script is the only list; keeping the steps inline in the workflow is
what made a red CI impossible to reproduce locally, and left the rig's agent instructions —
which live outside this repo — describing a `deploy/ci.sh` that did not exist (de-xz8).

Run it by hand with an instance name of your own — `INSTANCE` defaults to `ci-test`, which
is the self-hosted runner's own instance, and the runner shares a machine with your
worktree. The UI tier needs `ANTHROPIC_API_KEY`; CI passes it in as a repository secret.

## Two-tenant tests

`tests/two_tenant_stack.py` runs the instance's own image the way prod does: a container,
a published port, `MTGC_MULTITENANT=1`, Access JWTs verified against a JWKS sidecar that
shares the container's network namespace. Tenant `alice` is the demo dataset moved on by
`mtg tenant legacy-migrate`; `bobby` is empty; the legacy `collection.sqlite` stays on the
volume as `MTGC_DB`, so a handler that falls back to the server's own file serves it to
everyone. `tests/integration/test_two_tenants.py` asks every API family and page the same
question through the published port (alice sees hers, bobby none), and
`tests/ui/test_two_tenant_pages.py` loads every `PAGE_ROUTES` page in a browser as bobby.
Both run in the existing integration and ui tiers of `deploy/ci.sh`. A new API family needs
a row in `LIST_FAMILIES` or `BY_ID`; a new page is swept automatically.

## Web routes

The HTTP server is `mtg_collector/cli/crack_pack_server.py` — a single-file threaded stdlib `http.server` with manual path dispatch in `do_GET`/`do_POST`/`do_PUT`/`do_DELETE`. SSE is used for long-running ingest processing. No framework.

**The only listener is an ASGI app** (`mtg_collector/asgi_app.py`: FastAPI, served by uvicorn;
multi-tenancy N3, a strangler). `run()` builds it and binds it on the primary port (TLS when
`--https`) and the optional `MTGC_HTTP_PORT` one. Its tenant middleware (`mtg_collector/tenancy/context.py`)
resolves a `TenantId` — in single-tenant mode always the one configured tenant — and binds it in a
contextvar; `TenantId` can only be minted by a resolver. A catch-all route hands every request to
the legacy adapter, which runs `CrackPackHandler` unchanged (in its own thread, with the context
copied) and relays the raw HTTP it writes, SSE included. `CrackPackHandler._get_conn()` raises
outside a request. Routes move to native FastAPI handlers family by family; docs/OpenAPI routes
stay off until the adapter no longer needs every path. The stdlib `ThreadingHTTPServer` is no
longer a listener; it survives only for tests that drive the handler on a bare socket
(`tests/legacy_handler.py` binds the tenant they lack).

**HTML pages are dispatched from a table, not the `elif` chain.**
`mtg_collector/cli/page_routes.py` holds `PAGE_ROUTES`, and `do_GET` routes every page
through `match_page_route`, so the table *is* the routing rather than a description of it.
API endpoints stay in the chain — nobody navigates to one, and their dispatch carries
per-route parsing the table has no shape for.

Adding a page means adding a `PageRoute`, and that is deliberately the only way:
`tests/ui/test_nav_reachability.py` reads the same tuple and demands a **visible** anchor
on the rendered homepage for every non-parametrized route, at a standard *and* a narrow
viewport. Default-deny — a new page with no nav link fails the suite. Deliberate
exceptions live in that file's `NAV_EXEMPT`, each with the reason it is a decision (deep
links, legacy aliases, contextual help). Do not add a second list of routes anywhere; the
check exists because a hand-written one went stale and let `/sets` ship unlinked. It reads
the rendered DOM, never the HTML source, and at two widths: what this UI renders is
viewport-conditional in places (de-l5l), so a link present in the markup is not yet a link
a user can reach.

### HTML pages
| Path | What it serves |
|---|---|
| `/` | Homepage with nav to every section |
| `/collection` | The main collection browser (search, filter, modal, grid/table) |
| `/card/:set/:cn` | Standalone card detail page (printings, copies, price chart, history) |
| `/decks`, `/decks/:id` | Deck list + the deck page |
| `/deck-builder`, `/deck-builder/:id` | Start a Commander deck; plan one |
| `/binders`, `/binders/:id` | Binder list, and the page of one binder |
| `/boxes`, `/boxes/:id` | Box list, and the page of one box |
| `/sealed` | Sealed product inventory and open-pack flow |
| `/orders`, `/orders/:id` | Order list + per-order detail |
| `/cubes`, `/cubes/:id` | Cube list, and the page of one cube |
| `/batches`, `/batches/:id` | Ingestion batches, and one batch |
| `/sets`, `/sets/:set_code` | Every set with its completion, and one set as a binder |
| `/crack`, `/sheets` | Boosters (`boosters.html`): one page, tabs Open a pack and Sheets (`?k=open\|sheets`), with one set and product |
| `/set-value` | Per-set price reports |
| `/upload`, `/recent`, `/process`, `/disambiguate` | OCR ingest pipeline: `/upload` adds photos; the other three are one Review page (every photo not yet filed, and the printing to file it as) |
| `/ingest-corners` | Corner-photo ingest UI |
| `/import` | One page (`import.html`) for orders (`?k=order`), card lists (`?k=list`) and rarity / CN / set entry (`?k=ids`), with a shared preview and commit; `/ingestor-order`, `/import-csv` and `/ingestor-ids` open their own tab. `/api/order/resolve` takes `import_order`'s `corrections`. |
| `/search-help` | Full Scryfall-style search syntax reference |

### Key API namespaces
- `/api/collection`, `/api/collection/copies`, `/api/collection/summary` (the `collection_summary` tool's answer), `/api/collection/:id/*`, `/api/collection/bulk-delete`
- `/api/search`, `/api/search-suggest`, `/api/cards/by-name`, `/api/card/by-set-cn`, `/api/set-browse/:set_code`
- `/api/decks`, `/api/decks/:id/*`, `/api/deck-builder/*`
- `/api/binders`, `/api/binders/:id/*`
- `/api/boxes`, `/api/boxes/:id/*`
- `/api/orders`, `/api/orders/:id/*`, `/api/order/{parse,resolve,commit}`
- `/api/sealed/products`, `/api/sealed/collection`, `/api/sealed/open`, `/api/sealed/prices/*`, `/api/sealed/from-tcgplayer`
- `/api/wishlist`, `/api/wishlist/bulk`
- `/api/ingest2/*` (15+ endpoints for the OCR batch pipeline), `/api/corners/*`, `/api/ingest-ids/*`, `/api/import/*`
- `/api/views`, `/api/settings`, `/api/shorten`, `/api/sets`, `/api/cached-sets`
- `/api/fetch-prices`, `/api/prices-status` (used by the scheduled price timer)
- `/api/jumpstart/*` (Jumpstart-specific helpers)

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
                                   `base_set_size` / `total_set_size` (see Set sizes)
collection_views (id PK)         — saved filters + column layout for the collection page
```

`card → printing → collection entry → optional order` is the fundamental chain. `collection_view` (VIEW) denormalises it. `latest_prices` (VIEW) gives the most recent price per (set_code, collector_number, source, type).

### Other tables

- `wishlist` — FK to `cards` (oracle-level) or `printings` (specific). Priority, max price, fulfilled status.
- `ingest_cache` — cached OCR + Claude results by image MD5 to avoid reprocessing.
- `ingest_images` — persistent web ingest pipeline state (`READY_FOR_OCR` → `PROCESSING` → `DONE` / `ERROR`).
- `ingest_lineage` — maps collection entries back to the source image.
- `decks`, `deck_cards`, `deck_states` — decks with format, sleeve, box, location, and Jumpstart/precon origin metadata.
- `deck_expected_cards` — expected card list (precons, Jumpstart). Keyed on `printing_id`; completeness compared via `oracle_id` join.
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
  materialized growth series, what it was built from, and the trigger-maintained stamp
  that says when the collection last changed. See "Growth chart" under Key patterns.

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

## Key patterns

### Collection page filtering
All filtering is one Scryfall-style query bar (`?q=...`); the page has no filter dropdown. Standard Scryfall keywords (`c`, `id`, `t`, `o`, `m`, `mv`, `pow`, `tou`, `loy`, `r`, `s`, `cn`, `a`, `ft`, `kw`, `f`, `year`, `layout`, `produces`, `is:`, `has:`) plus collection-only extensions (`status:`, `added:`, `price:`, `deck:`, `binder:`, `cube:`, `order:`, `direction:`, `is:unassigned` / `is:decked` / `is:bindered` / `is:cubed` / `is:wanted` / `is:unowned`). Default when no `status:` is present: `status:owned OR status:ordered`. `is:unowned` flips the query to a LEFT JOIN against `printings` so unowned cards appear (lets users add a card from the modal). Operators `:`, `=`, `!=`, `>`, `>=`, `<`, `<=` are accepted on numeric/date keywords; the autocomplete suggests both keywords and per-keyword values, with corpus-driven suggestions (artist names, set codes, year/month buckets present in the user's collection) served by `/api/search-suggest`. `added:` resolves dates in the browser's local timezone (the page sends `Intl.DateTimeFormat().resolvedOptions().timeZone` on every `/api/collection` request).

Search compiler lives in `mtg_collector/search/`: `grammar.py` (tokeniser), `transformer.py` (parser → AST), `compiler.py` (AST → SQL), `keywords.py` (canonical name registry), `dates.py` (timezone-aware date parsing).

### The whole-result figures on `/api/collection`

`total`, `total_qty` and `total_value` describe the result rather than the page —
the client fetches windows as it scrolls, so a page-scoped figure would climb as
the user scrolled. They are **two scans over two different things**, and that is
the part to keep. `total` counts result rows. The two sums range over *copies*: a
result row with no copy has `qty` 0, so it contributes nothing to either sum
whatever that printing is priced at.

The distinction only bites on the LEFT-JOIN template (`is:unowned`, and the
`cards=` shared-link list), where a result row need not have a copy — and for
`is:unowned` none does. So the totals body there **inner-joins `collection`**,
dropping those rows before the three `latest_prices` joins are reached instead of
pricing 109,976 of them to add zero. Measured on that result: 7,271 ms for the
shipped combined statement against 2,515 ms for the pair that replaced it, of
which the sums are under a millisecond.

**The count cannot ride on that body** — the rows it drops are exactly the ones
the query is about — so it takes its own statement on that template, and only
there. The templates that drive from `collection` have a row per result row, and
one combined scan stays cheaper for them: 792 ms against 1,242 ms split, on
15,045 copies. Do not unify the two paths in either direction.

`total_qty` / `total_value` are sent on the first window only (de-962). `total` is
sent on every window, because `deck.js`'s card picker says how many matches it
read from.

**Both bodies are built without the joins their SELECT list does not read.** The
count selects the literal `1` and the totals select a qty and a price, so a join
neither they nor the WHERE nor the conditional joins name is walked 110,018 times
for nothing. Measured in-process on 110,018 printings / 15,045 owned copies /
440,072 price rows: `is:unowned`'s first paint 1,602 ms → 183 ms, the owned
page's 472 ms → 319 ms (de-5l08). Most of that is one plan change — reading
`p.oracle_id` for the `cards` join is what stops the count's scan of
`idx_printings_card_name` being a *covering* one.

Three arguments, one per join, and each is the whole reason that join may go —
do not extend the rule to a join without one. `orders` / `decks` / `binders` join
on an INTEGER PRIMARY KEY and are LEFT, so they match exactly one row and cannot
change a count whatever the data holds. `cards` / `sets` match at most one row
the same way but are INNER, so they rest on there being **no printing whose
oracle_id or set_code has no parent row** — which holds because
`PrintingRepository.upsert` is the only `INSERT INTO printings` in this codebase,
both columns are `NOT NULL REFERENCES`, and every path that reaches it opens the
catalogue through `get_connection(get_shared_write_path(...))`, the branch that
sets `PRAGMA foreign_keys = ON` in split-DB and monolithic mode alike. SQLite
refuses the orphan at INSERT; the 110,018-printing production catalogue holds
none in either direction, and `tests/test_collection_aggregate_joins.py` asserts
the refusal rather than the absence. `deck_cards` is the one join that can fan a
row out, so it is dropped only on a template that GROUPs — `expand=copies` pages
those duplicates and keeps it.

### Paging `/api/collection`: keyset cursor, not OFFSET

Every full page carries `next_cursor`; send it back as `cursor=` and the next window seeks
past the last row (`db/page_cursor.py`) instead of re-running and discarding every earlier
row. The token is opaque: it holds every ORDER BY term of the template that ran (the unique
row identity last), the whole-result `total`, and a fingerprint of the query, sort,
direction and template. A cursor replayed against anything else is a 400, as is `cursor`
together with `offset`. A cursor caller needs no `known_total`; `offset`/`known_total` stay
accepted for `collection.html`, whose virtual scroller jumps to arbitrary pages and so
cannot chain cursors. The seek is NULL-aware (SQLite sorts NULL first) and carries a
redundant bound on the leading term so `idx_collection_card_name` can start at the cursor.
For `qty` and `c.acquired_at` on the grouped templates the seek is a HAVING (they are
properties of the group). Measured on 110,018 printings / 15,045 owned copies
(`scripts/measure_collection_cursor.py`, 250-row windows): `is:unowned` at depth 90,000
384 ms by OFFSET, 11 ms by cursor; flat at ~11 ms at every depth. `tests/test_collection_cursor.py`
walks all sorts x both directions x all three templates, ties and NULLs included.

### Set sizes

`sets.base_set_size` and `sets.total_set_size` are stored, never derived, and populated at
ingest only. `base_set_size` is MTGJSON's `baseSetSize` (where the base set ends and
boosterfun begins); `total_set_size` is Scryfall's per-set `card_count`.

**The boundary cannot be read off the treatment columns.** The obvious heuristic — plain
integer collector number, `border_color='black'`, empty `frame_effects`, not promo — puts
`fin`'s boundary at **#6**, because `frame_effects=["legendary"]` is a perfectly ordinary
base-set frame. MTGJSON says **309**, and 309 is where borderless actually starts. Any rule
built on `frame_effects` inherits that false positive.

**A size is a boundary, not a count.** `fin` has `base_set_size = 309` but **311** printings
at or below it, because suffixed numbers (`123a`, `123b`) sit inside the base range. Base
completion counts printings at or below the boundary; using the boundary value as the
denominator reads 309/309 on a binder with two empty pockets.

**NULL is permanent and legitimate** for a set no source reports a size for (2 of the
fixture's 192). The UI hides the completion bar rather than rendering 0/0 = NaN%. Nothing
here writes NULL over a stored size, and nothing inserts a `sets` row that was not already
cached.

Both ingest paths populate the columns from data they already held — `mtg cache all` from
the `card_count` it fetches to size its own backfill, `mtg data import` from the set objects
it already walks. Neither runs on a timer, so an existing database is brought forward by
`mtg data backfill-sets` (one Scryfall `/sets` call plus local `AllPrintings.json`,
batched, and idempotent: a second run writes zero rows). See `mtg_collector/db/set_backfill.py`.

That command repairs `set_type` / `released_at` / `digital` off the same `/sets` payload, and
for the same reason (de-mfe). A `sets` row is not evidence that Scryfall ever described it:
`mtg data import` and the TCGCSV sealed importer both create stubs with `INSERT OR IGNORE INTO
sets (set_code, set_name)`, and 174 of the fixture's 192 sets carry NULL `released_at` because
of it — which is `year:` matching nothing, the /sets index bucketing them all under
`released_at IS NULL`, and the deck builder's date filters dropping them. `digital` is the one
descriptor with no NULL to look for (NOT NULL DEFAULT 0), so it is rewritten for every set the
payload carries rather than only for rows that look unfilled.

**The test fixture carries both sizes, and `spg` is deliberately NULL.** Until de-1ov the
fixture had neither column, so every set in a `--test` container reported `owned_base` /
`total_base` as NULL and no test against one could reach the populated path at all.
`scripts/build_test_fixture.py` now writes MTGJSON's `baseSetSize` for the sets it caches
(`total_set_size` already arrived with `ensure_set_cached`), and Special Guests is in that
table with `0` — which `clean_size` reads as an absence — so one cached set stays NULL and
both branches have a fixture. Do not "fix" `spg` to a positive number.

### Tenants (registry and `mtg tenant`)

`$MTGC_HOME/registry.sqlite` (`db/registry.py`) is the control plane: `user` (handle ->
opaque ULID `database_id`, `retired_at`, `purged_at`), `user_identity` (email -> database_id),
`tenant_key` (encrypted). Rules are schema CHECKs and partial unique indexes (one active
handle; one active tenant per email; purge only after detach), not just function checks.
`mtg_collector/tenancy/paths.py` is the **only** constructor of tenant paths and takes a
database_id, never a handle; it refuses lowercase or malformed ULIDs. A re-created handle
gets a new ULID, so it can never reach the old files or replica. `mtg tenant
create|list|rename|detach|reattach|purge|adopt|migrate|set-key|identity` is the lifecycle;
`migrate` needs a handle or `--all` and reports every tenant. Keys are read from stdin and
encrypted under `MTGC_MASTER_KEY` / `MTGC_MASTER_KEY_FILE` (`tenancy/keycrypt.py`, stdlib
only), bound to the database_id. Serving is opt-in: `MTGC_MULTITENANT=1` (which needs
`MTGC_HTTP_PORT`, the loopback origin behind Cloudflare Access) resolves each request's verified
identity to a tenant through the registry (401 bad/absent JWT, 403 unbound email, nothing is
provisioned on lookup). Unset, the one configured tenant serves everything, as before.

### Bring-your-own-key OCR

In multi mode a tenant's photo ingest runs on **that tenant's** Anthropic key, from the
registry (`mtg tenant set-key`, `tenancy/apikey.py`), and never on `ANTHROPIC_API_KEY` —
a tenant with no key gets a 503 naming the fix and its pending images are not queued;
everything else works. Single-tenant mode still reads the environment key. The agent's
`query_local_db` reads that tenant's own file (`tenancy/connection.py:database_of`), never
`MTGC_DB`, and recognition with no tenant id is refused in multi mode. The OCR pool is
`tenancy/fairpool.py`: 4 workers, at most one in-flight job per tenant, round-robin across
tenants, a job's exception stays that job's. There is no usage table or cap by design.

### Bearer tokens on /api and /mcp
With `MTGC_MCP_RESOURCE` set (unset or blank: off), the site is an OAuth resource server and
Pocket ID is the authorization server. `mtg_collector/mcp_auth.py` serves the RFC 9728 metadata
and validates access tokens, following `dumpster-kit-mcp-auth`; `OidcMiddleware` decides where
a bearer counts. `/mcp` is judged by the token alone (never the cookie, never a redirect,
always `no-store`), `/api/*` is when it presents a bearer, and pages stay cookie-only. The
resource URL is the one accepted audience. The middleware alone writes
`scope["mtgc.bearer_user"]`, and `MultiTenantResolver` binds its email through the registry
like a session's. Pocket ID access tokens carry only `sub`, and userinfo refuses a
resource-audienced token (never call it), so a website sign-in records `(issuer, sub) -> email`
in the registry's `subject_binding` and a bearer is named from that. An unlearned subject is a
403 `unknown_subject` telling the person to sign in once at `/auth/login`; renewing a session
teaches nothing. Where nothing states groups the registry decides; single-tenant mode refuses.
`tests/test_mcp_auth.py` is the gate.

### Photo and corner ingest over `/mcp`
Photo and corner ingest tools run the same module functions as the `/api/ingest2/*` and
`/api/corners/*` routes (`add_ingest_image`, `confirm_card`, `file_ingest_images`,
`detect_card_corners`, ... in `crack_pack_server.py`), so a change to a step goes there, once.
`confirm_photo_cards` is the pages' confirm followed by Add to Collection. Recognition is
queued against the caller's tenant database (`submit_recognition`) and no tool waits for it.
An image travels as base64, so `/mcp` raises the SDK's 4 MiB request limit
(`MAX_REQUEST_BYTES`). `tests/test_mcp_photo_tools.py` is the gate.

### `/mcp` tools
`mtg_collector/mcp_server.py` serves dumpster-kit's v1 tool contract with the SDK's low-level
server (its high-level one answers an unknown tool with a result, which the contract refuses),
stateless, one JSON reply per POST; GET is a 405. Each tool group is a module of
`mtg_collector/mcp_tools/` exporting its `TOOLS`; `mcp_server.py` holds what groups share and
refuses two tools of one name. A new tool edits only its group's module and that group's test
file, whose `EXPECTED_TOOLS` names it. No tool module holds SQL: a tool calls what an `/api`
route calls, or a repository method. A constructed deck's lines are its `deck_cards` copies
(one per printing, finish and zone), any other deck's are its expected cards; `set_deck_lines`
assigns copies (`DeckRepository.assign_copies`, keeping the ones still named), writes no
expected cards, and rolls back if any line is short; `swap_deck_copy` (`DeckRepository.swap_copy`) exchanges one held copy for another of the same card in one transaction, giving the other constructed deck that held it the out copy. A session manager serves one
event loop, so each uvicorn listener's lifespan makes its own — which is why `_new_listener`
runs with `lifespan="on"`. `tests/test_mcp_tools.py` (protocol and conformance) and the
`tests/test_mcp_<group>.py` files are the gate. A group's test file is named for its module,
except deck building (`test_mcp_skill_tools.py`), values (`test_mcp_value.py`) and ingest
(`test_mcp_import_tools.py`, `test_mcp_photo_tools.py`).
The CSV, order and set-and-number imports and the batch actions have one function per step
in `services/ingest.py`, which the `/api` routes and the tools (`import_list`,
`import_order`, `import_ids`, `*_batch`) both call. Deleting a batch takes back its copies
(`csv_import`, `manual_id`, `deck_acquire`, `jumpstart_crack`), refused once any has moved.
Every card object (`search_cards` rows included) carries `oracle_text`, `power`/`toughness`,
`keywords`, `min_rarity` and the printing's `flavor_text` (null when none) from
`mtg_collector/db/card_rules.py`.
`list_sets`, `get_set_cards`, `generate_booster` and `get_booster_sheets` are the read side of the
Sets, set, /crack and /sheets pages: `set_index`, `set_browse_page`, `booster_pack` and
`booster_sheets` serve both, and the booster tools use the server's own `PackGenerator`.
Sheets come back in the order they were imported.
`add_copy` adds owned, unassigned copies of a printing through `add_copy_entry`, the same
path `POST /api/collection` uses (insert plus wishlist fulfilment).
The sealed tools and the `/api/sealed` routes share `services/sealed.py` (catalogue, list,
add, update, open, Jumpstart crack and themes); dispose and delete are
`SealedCollectionRepository`'s. `open_sealed` cracks a theme when given `deck_name`. Opening refuses a
`sealed_collection_id` that is not an owned entry of the product.
`update_copy`, `get_copy_history`, `receive_copy` and `get_price_history` share
`update_copy_entry`, `copy_history`, `receive_card` and `price_history` with the card page's
routes. `move_deck_line` and `POST /api/decks/<id>/lines/move` (`DeckRepository.move_line`) move one line of a deck, as the deck page draws it, to another zone: its copies and its part of the plan together.
`add_deck_copies` / `remove_deck_copies` / `move_deck_copies` place named copies
through `DeckRepository.add_cards` / `remove_cards` / `move_cards`, whose refusals (unknown
deck or copy, cube-held) are the HTTP routes' 409s too.
The order tools and the `/api/orders` routes share `OrderRepository`: `add_card` (one
`ordered` copy, filed under the order's batch; it checks order and printing itself, since a
split database enforces no foreign key), `update_fields` and `receive_order`. `delete_order` is refused while a copy
is still `ordered`; copies that arrived stay and lose their `order_id`. `create_order`
refuses a number already recorded for that seller, the order import's identity rule.
`POST /api/orders` records an order by hand (`services/ingest.py:create_hand_order`, through
`OrderRepository.create` as `create_order` does): its card lines become `ordered` copies.
`create_order` and `add_order_copies` take an optional `cube_id`: the cube holds every copy the
call creates, in the same transaction, through `CubeRepository.hold_copies`.
`get_deck` (and `create_deck`) also return each line's card and a `lines_digest`
(`mtg_collector/mcp_digest.py`; its field list is part of the contract). A refusal whose
wording the contract fixes, where the schema would speak first, goes in a tool's `prepare`.
The wishlist tools and `/api/wishlist` share `WishlistRepository` and
`db/wishlist_writes.py` (`add_entry`, `update_entry`; `PUT /api/wishlist/<id>` is the web's update);
a named set or number with no such printing is refused, never saved as "any printing".

`get_value` (`services/value.py`) answers for the collection or one container with that
container repository's own `total_value`; `copy_count` is over the repository's
`copy_ids_sql`, the same copies. `get_value_history` is `collection_growth` unfiltered, and
`get_set_values` shares `db/set_value.py` with `/api/set-value-data`. No tool reports what
was paid as a value.
The `commander` and `jumpstart` skills' scripts are MCP clients too
(`mtg_collector/skill_client.py`): a sign-in of their own, kept in
`~/.config/deckdumpster/mcp.json`. Pocket ID registers no clients, so the site serves their
OAuth client ID metadata document at `/oauth/skill-client.json` (public, beside the
protected-resource metadata). A script's capability is a tool, never an HTTP call.
`tests/test_skill_scripts.py` runs every such script against the MCP test world.

### Legacy upgrade path (`mtg tenant legacy-migrate` / `legacy-rollback`)
`tenancy/upgrade.py` moves a pre-tenancy `collection.sqlite` onto a ULID tenant. The legacy
file is **never written**: the catalogue is copied to `$MTGC_HOME/shared.sqlite` (kept if
present, never rewritten), the user file is copied via `sqlite3.backup()` onto a fresh ULID,
the catalogue is dropped from the copy, and the served `collection_view` digest must match
or the copy is detached and purged. Each step is idempotent and refuses a write-locked
database. Before touching anything it measures what it will write (catalogue copy + tenant copy + 25% prune/VACUUM headroom) and refuses with "needs N G, has M G free on <fs>"; `legacy-migrate --check-space` runs only that check, for the cutover runbook *before* production is stopped (sp-9a5dth). Rollback is a detach; migrating again makes a *new* copy of the legacy file. Nothing
here is imported by the server (never a startup gate) and nothing touches backups, so the old
backup prefix stays addressable. `tests/test_upgrade_path.py` is the gate.

### Growth chart
`/api/collection/growth` has two routes to the same numbers, and `mtg_collector/db/growth.py`
holds both. A **query** is aggregated day by day inside SQLite from `collection` + `prices`;
its cost is dominated by reading every price row every held card has ever had, which grows
with the day axis. The **unfiltered** series is instead read out of `collection_value_history`
— O(days), measured 15.4 s → 0.5 ms on a 5.1 M-price-row / 15 k-card / 365-day rig, output
bit-identical.

The materialized table serves the unfiltered case *only*: a filter changes which collection
rows are summed, and there is no materializing one table per filter. That is an explicit
branch on "was a query supplied?", not a fast path with a fallback — a filtered request
never consults the table and so never has a miss to recover from. **Do not add a rule that
tries to serve some filters from it.**

Staleness is decided against three recorded facts, never a heuristic: `collection_rev`
(bumped by triggers on `collection`, and only for `printing_id` / `finish` / `acquired_at` /
`status` — a binder move or an edited note is not in the series), the last `price_fetch_log`
id, and the last day stored. `mtg data fetch-prices` rebuilds after each import; the endpoint
rebuilds on the request that first finds the table stale, because otherwise one added card
would leave the chart on the slow route until the next 06:00 timer run.

### Price and Card Kingdom link

Every list of cards this app renders carries the same three derived values — `ck_price`,
`tcg_price`, `ck_url` — and `mtg_collector/db/enrich.py` is the one definition of them.
They are **LEFT JOINs on the query that needs them, never a second pass**: the passes they
replaced built `IN (...)` clauses sized by the result, which on /api/collection reached
225,618 bound parameters against a `SQLITE_MAX_VARIABLE_NUMBER` of 250,000 (de-ckq). Every
join binds zero parameters and matches at most one row. `tests/test_collection_enrichment.py`
and `tests/test_deck_enrichment.py` each assert that no statement's parameter count grows
with the result, so a reintroduced "bulk lookup" fails there.

**Which finish to price in is the caller's fact**, which is why `enrich_joins` /
`enrich_columns` take a SQL predicate for it rather than baking one in. A list of *copies*
passes `COPY_IS_FOIL` (`c.finish`, etched priced as foil) — /api/collection, and a
constructed deck, which is why the deck page and the collection page show one number for
one card. A list of *printings* passes `PRINTING_IS_FOIL` (the printing's `finishes`) —
/api/set-browse, and an idea/ready deck's expected list, because a card you may not hold
has no copy to take a finish from. Passing the wrong one is not a formatting difference: it
shows a foil card at the nonfoil price, which is what the deck page did until de-4qy.

`printing_id` is **not** unique in `mtgjson_printings`, so the `ck_url` join resolves to a
uuid first, the way `PackGenerator.get_ck_url()` does. That is what makes the collection
list, the deck page and the card detail page link one double-faced card to one product.
The query must alias `printings` as `p`, and `collection` as `c` when it uses
`COPY_IS_FOIL`.

### Container totals

Every `total_value` of a deck, cube, binder, box, deck group and `CollectionRepository.stats` is
`value_sql` (`mtg_collector/db/value.py`): the price Collection's Price column shows, in each
copy's finish, over owned and ordered copies. Never `purchase_price`. A cube's copies are its
own and its packs'.

### Binder browse (`/api/set-browse/:set_code`)

One set laid out as a binder page. `mtg_collector/db/set_browse.py` holds the query;
`crack_pack_server._api_set_browse` is a thin handler over it. **One row per printing,
never per copy** — `qty` is the total and `owned` breaks it down per finish, which is the
pips the grid draws.

**Copies are pre-aggregated in a subquery, and that is not a style choice.** The obvious
`LEFT JOIN collection c ON c.printing_id = p.printing_id AND c.status = 'owned'` fans out
one row per copy (2.41x on `sos` against prod), and the `status` term also hands the
planner a second index to choose between. **Nothing in this app runs `ANALYZE`**, so with
no `sqlite_stat1` SQLite picks `idx_collection_status` and rescans every owned row once
per printing: measured 1,141 ms against 25 ms once statistics exist. Aggregating first
leaves `printing_id` as the only join term, so the plan does not depend on statistics that
are not there — 44 ms with none at all. Do not "simplify" it back to a direct join.

**Prices key on the printing's `finishes`, not on a copy's `c.finish`** the way
/api/collection does: this view passes `PRINTING_IS_FOIL` to the shared enrichment, that
one passes `COPY_IS_FOIL` (see "Price and Card Kingdom link"). The pocket this view exists
to show you is the one you have *not* filled, and it has no copy to take a finish from; a
printing that exists in nonfoil is priced in nonfoil, a foil-only or etched-only one in
foil.

**Sections** are `base` | `extended` | `promo`, decided by `sets.base_set_size` and nothing
else (see "Set sizes"). With `base_set_size` NULL the set is one
contiguous run — everything non-promo is `base`, which is also every pre-2019 set's shape —
and `owned_base`/`total_base` are **null**, not 0/0, so the UI hides the bar.

**All three sections are on by default** (`DEFAULT_SECTIONS`); promos used to be excluded
(de-epk). The meters count every printing in the set, so a section withheld from the default made the
header disagree with the grid beneath it by exactly the hidden rows — `hob` reported 321
printings and drew 320. The `/sets/:set_code` page asks for all three and narrows in its
search box (`section:promo`); the endpoint keeps `sections`, `filter` and `q` for its other
callers.

**Completion counts are computed before `q`, `filter` and `sections`**, so the header meters
do not move when the view is filtered — including when a section is dismissed. They measure
the set, not the view. Both count printings, never copies.

`limit` defaults to 250 and caps at `COLLECTION_LIMIT_MAX`; a bad `limit`, `sort`, `order`,
`filter` or `sections` is a 400 via `PageParamError`, never a silent clamp or fallback.

### Commander deck categories and refusals
`services/deck_builder.py` holds both. A card of a commander deck is in one template category:
the first in template order of those it is filed under (`sub_plans` entries, by copy id in
`cards` or card in `oracle_ids`), else `RoleClassifier`'s. `_check_new_card` is the one
second-copy, colour and hundred-card rule; a `CardRefused` carries `refusal.kind` and its
facts to both the route (409) and the tool. `create_deck` puts the commander on the plan in the
commander zone, and `materialize_deck` holds a copy of it whether or not the plan names it. It is
never counted in a category or in a planned deck's audit, and a plan naming only the commander is
no plan (`DeckRepository.has_plan`). A card is held only through a `deck_cards` row
naming a copy.

### Index pages and lists of containers
`/decks`, `/cubes`, `/binders`, `/boxes`, `/batches`, `/sets` and `/orders` are one page,
`static/lists.html` with `lists.js`, built on the shared page parts and `card-table.js`; the path says
the kind. A kind is one entry of `KINDS`: rows, columns, groups, sorts, search terms, tile, header
actions and new form. The search box is the only filter (kept in `?q=`); view, group and sort are
kept per kind in localStorage. `tests/test_lists_page.py` walks it. A deck group's page
(`/deck-groups/:id`) is the `group` kind: the decks kind over one group's decks, with Edit, Release
and Delete. `static/deck-list.js` holds what a deck row and the New deck form show.
A deck's or binder's Last changed moves with the copies it holds: a repository write that puts one in
or takes one out calls `touch_containers` (`db/models.py`) for every deck and binder it changed, and
`tests/test_container_last_changed.py` is the gate. Boxes and a deck's expected list are not counted.

The four list reads (`/api/{decks,cubes,binders,boxes}?q=` and `list_*(q=…)`) search server-side:
`db/container_search.py` holds the one query language and each kind's terms, applied by each repository's
`list_all`. A new term goes there and into its tool's description. The index page matches batches, sets
and orders itself, with the same syntax.

`DeckRepository.record_commander` is the one rule that records a commander: from the deck's
commander zone, else from its stored precon list, when the deck holds that one card, and never over
a recorded one. Every writer that puts a card in the commander zone calls it, as does precon import.

### Binder and box pages
`/binders/:id` and `/boxes/:id` are one page, `static/container-page.js`, on the design system and
built from the shared page and card parts, with its own layout in `container-page.css` (tokens only).
It owns the header, the search (the only filter, applied in the page), the views (Compact, List, Grid),
group and sort, selecting, the move (which warns when a copy leaves a deck), Add cards, Edit, Delete
and the card sheet. `binder.js` and `box.js` pass what differs: the form, the headed facts, and the
binder's Pages view (its default: pockets, empty ones fillable, copies in no pocket after), Page and
slot sort, and page/slot fields in the card sheet. View, sort and group are remembered per kind; cards
a row is the one count every list shares. A refusal is said in a toast and nowhere else.

### Binder writes
The binder tools and the `/api/binders` routes share `BinderRepository`, which holds their rules:
a binder has a name, and `add_cards` / `remove_cards` / `move_cards` change every copy named or
none. `move_binder_copies` moves only copies already in a binder, so it never changes a deck; the
page's "Move to Binder" (`/cards/move`) also takes a copy off its deck.
A copy's position is `collection.binder_page` / `binder_slot` (both NULL when unsaid), set by
`set_position` (`PUT /api/binders/<id>/cards/<copy_id>`, `set_binder_position`) against the
binder's own `slots_per_page`. The `collection_position_follows_binder` trigger clears it when
`binder_id` changes, so a new writer of that column needs no code of its own.

### HTTP response semantics — one door, policy keyed on the response

Every body leaves through `CrackPackHandler._respond`, and the caching rules
follow from **what the response is**, not from a string the caller passed.
`mtg_collector/http_cache.py` holds the decisions as pure functions.

Four policies, and there is no fifth: `CACHE_DOCUMENT` (`public, no-cache`) for
HTML and for any `/static/*` URL carrying no digest, `CACHE_HASHED_ASSET`
(`public, max-age=31536000, immutable`) for a content-addressed asset URL,
`CACHE_IMMUTABLE` for the ingest-image path (whose headers are unchanged, at
`public, max-age=86400, immutable`), `CACHE_API` (`private, no-cache`) for JSON.
SSE sets its own headers and is untouched.

**`immutable` is a promise about the URL, not about the bytes.** The ingest-image
path rests on a convention — the upload handler refuses a name that already
exists — which is why its window stays a day and not a year; a hash in the URL is
what would earn more. A bare `/static/app.css` rests on nothing at all: it is
rewritten by every deploy, so a long max-age on it is the same bug the pages had.
Every HTML page was served `public, max-age=86400` with no validator, and because
`magic.dumpster.cards` reaches this process through a Cloudflare tunnel, the edge
held each document for a day: six deploys landed on 2026-08-25 and the public
site showed none of them. A hard refresh does not help — it defeats the browser
cache, not the edge.

**The ETag varies with the encoding** — `"<h>"` identity, `"<h>-gzip"` — plus
`Vary: Accept-Encoding`. One tag for two representations is how a cache serves
gzipped bytes to a client that asked for none, or satisfies a byte range out of
the wrong representation; two tags makes that unrepresentable. For the same
reason **a Range request forces identity**, and `Accept-Ranges` is advertised
only on identity responses.

The ETag is a hash of the body, never the mtime: "did this page change on disk"
is what it has to answer, and it stays correct across a container rebuild, which
resets every mtime without changing a byte. There is deliberately **no
`Last-Modified`** — `If-None-Match` already wins whenever a client sends both,
so a second validator would be a second date-parsing error path with no caller.

An unparseable or multi-range `Range` is *ignored* (200), which is what RFC 9110
requires; only a well-formed range outside the representation is a 416.

**Verifying this needs the CDN.** `deploy/cdn-check.sh` compares the edge's ETag
with the origin's, because every localhost check passed on the evening the
public site was a day stale. See `deploy/README.md` → "CDN deploy check".

### Content-addressed assets (`/static/shared.<digest>.css`)

`mtg_collector/static_assets.py` is what puts a hash in the URL, and it is the
only reason any asset may be `immutable`. Pages keep naming their assets by the
path on disk; **the digest is minted as the document goes out**, so there is no
build step, no manifest to regenerate, and an edit is live on the next page load.
`deck.html` names 15 subresources — unhashed, each is a conditional round trip on
a warm load, and hashed, none is.

- **The digest goes in the filename, never in a path segment.**
  `vendor/keyrune/keyrune.min.css` asks for `url('fonts/keyrune.woff2')`, which
  resolves against the directory it was served from. Hashing a directory would
  404 every glyph — the same break `tests/test_vendored_fonts.py` exists to
  prevent, arrived at from the other side.
- **HTML is never content-addressed.** A document's bytes on the wire change
  whenever an asset it names changes, while its own file does not; a digest taken
  from that file would be a promise about bytes nobody sent. Documents stay
  `no-cache` — a document being re-fetched is what makes a deploy visible at all.
- **A stale digest is a 404, never today's bytes.** Serving current content under
  a URL that asked for older content is how a client ends up holding the wrong
  thing under a promise it cannot revalidate away. The only window is a page
  whose HTML predates the deploy, and that HTML is `no-cache`.
- **An unhashed `/static/*` URL still works and still revalidates**, exactly as
  de-dai left it. An asset opts *into* immutability by existing on disk, so a
  reference naming no file stays the visible 404 it always was, and the two JS
  files that build `/static/card_back.jpeg` in a string keep today's behaviour.

### Catalog placement (multi-tenancy 4)
`db/schema.py` holds three DDL constants: `USER_SCHEMA_SQL` (a tenant file), `SHARED_SCHEMA_SQL`
(catalogue, prices, sealed reference, `cards_fts`) and `REGISTRY_SCHEMA_SQL`. `SCHEMA_SQL` is
user+shared for a monolithic DB. `init_db` on a connection with `shared` attached creates user
objects only, and `get_current_version` reads `main.schema_version` (unqualified it would find
the catalogue's). `cards_fts` is reached by plain name resolution: a tenant file holds none, so
SQLite falls through to `shared`; the v53 migration drops a split-mode copy. No request handler
writes the catalogue: price fetches are the chain's `mtgc-prices` link / `mtg data fetch-prices` only
(`tests/test_catalog_placement.py` pins it). `mtg data rebuild-growth` walks `db/tenants.py`'s
tenant list, skips and reports a failing tenant, and exits 2 when partial.

### Card data access policy
All runtime lookups MUST use the local database. Never Scryfall API. See `architecture/CARD_DATA_ACCESS.md`. The Scryfall API is only used by `mtg setup` / `mtg cache all` to populate the DB.

### Card image display
`collection.html` is the canonical reference. Card images come from the Scryfall CDN via `printings.image_uri`. The `image_display` setting (`crop` or `normal`) controls which Scryfall image size is used.

### Card detail page
`/card/:set/:cn` (e.g. `/card/lci/150`), and `/card/<name>`: `card_detail.html` and `card-detail.js`, built on the shared page and card parts. One printing is in view (image, Buy and Sell, price history): the one the link names, or for a name the one held most, else the cheapest. Tapping another replaces the address. It reads `GET /api/card/page` (`db/card_page.py`): every printing with its price, the copies under each, and the cubes that call for the card. `tests/test_card_page.py` walks it.

### Unified deck page
`/decks/:id` serves `deck.html` with `deck.js`, built on the shared page and card parts: Cards (Compact, List, Grid; the search box is the only filter) and Stats tabs, the commander header, edit mode, the card sheet with Move to, expected-list import and completeness, Bling and Release. Its release and legality reads are `POST /api/decks/:id/release` and `GET /api/decks/:id/validate`. `tests/test_deck_status_filter.py` walks it. The deck list links to `/decks/:id`, and its ⋯ starts a Commander deck.

`/deck-builder` (start a Commander deck from a commander you own) and `/deck-builder/:id` (plan it) serve `builder.html` with `builder.js`, built on the shared page parts. It reads the deck whole from `GET /api/deck-builder/:id/build` (`DeckBuilderService.build_view`: each line's standing, the template's counts and the free copies for a gap) and again after every change. `tests/test_deck_status_filter.py` walks it; `testenv shots` fills its captures from `scripts/shots_builder.py`.

### Cube page
`/cubes/:id` serves `cube.html` with `cube.js`, built on the shared page and card parts: Compact (colour columns, the default), List and Grid, with Packs and History. The search box is the only filter (`is:missing|ordered|other|held`, `c:`, words); a legend count writes its `is:` term. Editing is a mode, and in it a desktop's Compact is drawn as the List. `tests/test_cube_page.py` walks it.

### Sealed product flow
`/sealed` lists products from `sealed_products` (imported by the chain's `mtgc-prices` link from MTGJSON) and the user's own sealed inventory from `sealed_collection`. Opening a product calls `/api/sealed/open`, which uses pre-resolved `sealed_product_cards` rows to insert real `collection` entries (no Scryfall lookup at runtime). Sealed prices are a separate time series (`sealed_prices` + `latest_sealed_prices` view) so booster-box prices don't collide with single-card prices. The page is `sealed.html` with `sealed.js`, built on the shared page parts: one row per product and standing, and the search box (`s:`, `t:`, `year:`, `is:`) is the only filter. Opening takes a `quantity` of an entry (a crack takes one), leaving the rest in its old standing. `tests/test_sealed_page.py` walks it.

### Shared CSS/JS foundation
`shared.css` and `shared.js` in `mtg_collector/static/`. New pages should import these; legacy pages still inline their helpers. `shared.css` uses `:root` custom properties and `.site-header` (not bare `header`) to avoid collisions. `shared.js` exports: `emptyState` (the one empty state, styled in `shared.css`, which every page can link; element styles are in `base.css`), `esc`, `parseJsonField`, `renderMana`, `formatPrice`, `getRarityColor`, `RARITY_COLORS`, `DFC_LAYOUTS`, `getCkUrl`.

### Card entry
`static/card-entry.js` (with `card-entry.css`) is the one field that takes a card by name:
`cardEntry(input, {search, onPick})` owns the dropdown, its keys and its mouse pick. A page
passes the search (Collection's query suggestions, `searchPrintings`, or its own rows) and
writes no dropdown of its own; `tests/test_card_entry_pages.py` fails a page that does.

### Adding a copy by hand
`static/shared-add-copy.js` is the one add control: finish (from the printing's `finishes`,
preselected only when there is one), condition and quantity, posted to `POST /api/collection`.
It comes as a form (Collection, Card detail, the cube page's name box) and as the tile's
finish pips plus a stepper per finish in the card sheet, for a page that shows cards you may
not own. A page that adds a copy loads it rather than building its own. The set page and
Boosters add by pip: they draw the card parts' binder tile and card sheet and send through
`createCopyQueue` in `shared-add-copy.js` (optimistic add, rollback);
the Boosters page gets each card's `owned` per finish from `db/browse_cards.py`
(`/api/generate` and `/api/sheets`, each card with `owned` and its total `owned_qty`). The endpoint and the /mcp
`add_copy` tool share one finish rule, `routes/collection.py::offered_finish`.

### Rarity / set border gradients
Cards use CSS custom properties `--rarity-color` and `--set-color` with `linear-gradient(to bottom, …)`. Use `getRarityColor(rarity)` / `RARITY_COLORS` from `shared.js`.

### Design tokens
A rebuilt page is written in `static/tokens.css`'s variables and loads `static/theme.js` in
`<head>` before it (dark by default; `ddTheme.set('dark'|'light'|'system')`). A page that loads
`tokens.css` comes under the lint for literal colours, type sizes and radii, as does everything it
loads (`tests/design_lint.py`, run by `tests/test_design_lint.py`). A sheet or script shared with
pages not yet rebuilt (`shared.css`, `site-header.css`, `shared.js`) writes today's value as the
fallback of a token, `var(--accent, #e94560)`. `/static/tokens.html` shows the tokens in both themes.

### Shared page parts
A rebuilt page takes its parts from `static/components.css` and `static/components.js`, shown at
`/static/components.html`. Its site header is an empty `<div class="site" data-current="/decks">`;
the links are written only in `components.js`, and `tests/test_page_header.py` accepts exactly one
of that or today's `.site-header`. `DD.pageHeader` (actions given once; ⋯ takes the buttons on a
phone), `DD.menu` (popover, sheet on a phone), `DD.sheet`, `DD.toast`, `DD.stepper`,
`DD.progress`. Hover styles go inside `@media (hover: hover)`.

### Shared card parts
A rebuilt page lists cards with these, after `components.js`: `static/card-parts.js` (the card sheet,
grid and binder tiles, the cards-a-row control), `card-table.js` (the one table of cards, its List
view) and `card-columns.js` (Compact). A card sheet given no `copies` draws no copy list or copy actions. Each file's head comment states the row shape it takes and what
the page supplies; `/static/components.html` shows them. A count of a card above one is `DD.count(n)`
over its art, on a tile and on a list row (`card-table.js` draws it from the row's `qty`); a page
writes no count badge of its own. Today's pages keep their own renderers until
rebuilt.

### Price formatting
Use `formatPrice(value)` from `shared.js` for any USD display — it returns `"$3,667.51"` (thousands separators, two decimals). Pages that don't yet import `shared.js` define an inline copy at the top of their script block. The four-decimal recognition-cost label in `review.js` is the only deliberate exception.

### Order ingestion
`order_parser.py` auto-detects format (`tcg_html`, `tcg_text`, `ck_text`) → `ParsedOrder`. `order_resolver.py` maps vendor set names to DB set codes via `SET_NAME_MAP` + DB lookup, then resolves to specific printings with treatment-aware matching (borderless, extended art, showcase, etched, etc.). Idempotent — duplicate `(order_number, seller_name)` is a no-op.

### OCR ingest pipeline
Web upload at `/upload` enqueues an `ingest_images` row with status `READY_FOR_OCR`. A background thread pool (`_ingest_executor` in `crack_pack_server.py`) picks it up, runs OCR + Claude vision, and moves it through `PROCESSING` → `DONE` (or `ERROR`). `/recent` is the Review page (`static/review.html`): status and the choice of printing. Recognition's pick is a suggestion: `/api/ingest2/batch-ingest` with no photo named files only the cards a person confirmed (`picked_by_person`). `services/agent.py` implements the agentic tool-use loop (two tools: `query_local_db`, `analyze_image`). If `ANTHROPIC_API_KEY` is unset, the server logs `pending image(s) waiting — ANTHROPIC_API_KEY not set, skipping processing` and doesn't process — but it does still serve.

### Claude API retry behaviour
Exponential backoff at 3s / 6s / 12s / 24s. Bails immediately on 400 (no retry). See `services/claude.py`.

### Card ingestion via `resolve_and_add_ids()`
Both `mtg ingest-ids` and `mtg ingest-corners` funnel through `resolve_and_add_ids()` in `cli/ingest_ids.py`: look up printing by (set_code, collector_number), create a collection entry with finish / condition / source, fail visibly if not cached (tell the user to run `mtg cache all`).

### WAL mode
SQLite connections use `PRAGMA journal_mode = WAL` (set in `db/connection.py` and `crack_pack_server.py:_get_conn`). Multi-minute price-fetch transactions no longer block readers. **Backup and restore must use `sqlite3.backup()`, not `cp`** — see `tests/ui/conftest.py:_BACKUP_CMD` / `_RESTORE_CMD`. Plain `cp` over the main file leaves WAL state behind; under sustained writes the server can serve stale frames.

## Known pitfalls

- **Prices join on `(set_code, collector_number)`, NOT `printing_id`.** The `prices` table has no FK to `printings`. Always join through set_code + collector_number.
- **A `latest_prices` join must pin `source` *and* `price_type`.** Its key is
  `(set_code, collector_number, source, price_type)`, so pinning price_type alone
  matches a card priced by both TCG and Card Kingdom twice — and the templates
  that carry no GROUP BY (`expand=copies`) then return, count and page that card
  twice: 600 owned copies reported as 1200 (de-fb1). There is deliberately no
  such join left in `crack_pack_server.py`: `sort=price`, the status-line totals
  and the `price:` keyword all resolve to `_display_price()`, whose joins pin
  both columns and so match at most one row. The `price:` keyword compiles to
  `search.PRICE_EXPR`, an alias the compiler cannot resolve on its own (it has
  no `settings` to say which source), which each endpoint substitutes with the
  price it displays.
- **A copy is in one place: a deck, a cube, a binder or a box.** The repository refuses a second (HTTP 409). Use `move_cards()` / `move_copies()` to reassign atomically.
- **JSON arrays stored as TEXT.** `colors`, `finishes`, `promo_types`, `keywords` are JSON-encoded strings. Use `json.loads()`, never SQL array operations.
- **Card not in local DB → tell user to run `mtg cache all`.** Do not fall back to Scryfall API.
- **Test fixture goes stale after schema migrations.** Regenerate with `uv run python scripts/build_test_fixture.py`, then recreate the seed volume with `bash deploy/seed.sh --force`. The full fixture (with sealed product contents) requires `~/.mtgc/AllPrintings.json` — run `mtg data fetch` first.
- **HTML pages share no JS imports (legacy).** Helpers like `getRarityColor()` and `formatPrice()` are inlined in older pages. New pages should use `shared.css` + `shared.js`. Don't introduce a new ad-hoc price formatter — use `formatPrice` (or copy its body verbatim if the page can't load `shared.js`).
- **Restoring DB snapshots with `cp` under WAL mode is broken.** See the "WAL mode" patterns section. Use `sqlite3.backup()`.
- **Never use `rowid` on a shared reference table.** Deployed instances ATTACH `shared.sqlite` and shadow every table in `SHARED_TABLES` with a temp `CREATE VIEW … AS SELECT * FROM shared.<t>`. Views have no rowid, and SQLite resolves `rowid` against one to **NULL rather than an error** — so a join keyed on it silently matches nothing instead of failing loudly. Key on a real unique column (`uuid`, `printing_id`, the PK).
- **`mtgjson_printings.printing_id` is not unique.** The PK is `uuid`; MTGJSON emits one row per face of a double-faced card, and both faces carry the same Scryfall id with a *different* Card Kingdom link. **`side` is what says which row is the front face** — `'a'`, against `'b'`/`'c'`/`'d'` for the rest and NULL for a single-faced card — and `mtg_collector/db/mtgjson_faces.py` is the one place that reads it. Resolve through `front_face_sql` / `front_face_uuid_sql` / `front_face_bulk_sql`; never join on `printing_id` directly, which both multiplies rows and picks a face by query plan. In 19 of the 335 duplicated groups in the fixture only the front face has a Card Kingdom link at all, so landing on the back one loses the link (de-xpu); elsewhere the two links redirect to the same product. `side` is populated at import and is NULL on any database that has not been re-imported since — the chain's nightly derive fills it, and until then the resolution is deterministic on `uuid` rather than correct.
- **The card name is denormalised twice, once per driving table.** `printings.card_name` and `collection.card_name` are both copies of `cards.name`, and which one a query reads is a property of the *template*, never a preference: `/api/collection` has a printings-driven template (`is:unowned`, shared links) and two collection-driven ones (the owned default, `expand=copies`), and only the copy on the driving table can be indexed for that template's order. Sorting on `card.name` is unreachable in every case — the GROUP BY pins the driving table, so `cards` can never be the outer loop and `idx_cards_name` cannot serve the ordering no matter what the tiebreak is. Measured on 110,018 printings / 121,020 owned copies: 2.3 s vs 8.8 ms (printings), 6.6 s vs 28 ms (collection, first page), 12.5 s vs 50 ms (`expand=copies`). **Each template's GROUP BY must lead with its own name column** or the sort just moves into the grouping and nothing is gained, and the collection-driven templates must key their GROUP BY/ORDER BY on `c.printing_id`, not `p.printing_id` — the same value, but SQLite will not cross the join to prove it, and `idx_collection_card_name` only carries the collection one.
- **`idx_collection_card_name` needs the `INDEXED BY` hint; the planner will not find it.** Every collection-driven query constrains `c.status` (the endpoint adds `status IN ('owned','ordered')` when the query does not), and with **no `sqlite_stat1`** — nothing here runs `ANALYZE` — SQLite guesses that `IN` is selective and takes `idx_collection_status`, paying a temp B-tree over the whole result. Measured with the column and index in place but no hint: 2.3 s, still on `idx_collection_status`. The hint goes on the **page query only**, and only when the sort is by name: the count and the totals have no ORDER BY, so for them the index is just a scan in an order nobody asked for. It is **not free for every query** — an ordered scan pays for itself because LIMIT stops it early, so a filter selective enough to spread 250 matches across the whole collection makes it walk the lot in name order (`s:lci` 630 ms → 1.2 s), where a less selective one wins big (`r:mythic` 1.1 s → 112 ms). That is the trade, and it is inside the band a filtered search already cost.
- **Each copy has its own writer and its own repair.** `PrintingRepository.upsert` fills `printings.card_name`, and `rebuild_card_names()` runs beside `rebuild_fts()` after `mtg cache` to carry an upstream rename to it. The index each copy exists for is `idx_printings_card_name(card_name, printing_id)` and `idx_collection_card_name(card_name, printing_id, finish, condition, status, order_id)` — the collection one carries the owned template's whole row-identity key, so dropping a column from it puts the grouping back on its own sort.
- **`collection.card_name` is filled by the INSERT/UPDATE statement itself, not by a trigger.** Every write that sets a row's `printing_id` sets `card_name` from the same scalar subquery — `CollectionRepository.add`, `CollectionRepository.update`, the Jumpstart land insert, and `mtg db`'s non-English remap. A trigger would be wrong: under split-DB `printings` is a **temp view** over the ATTACHed shared catalogue, and a trigger body in `main` cannot see temp views, so it would silently write NULL on exactly the deployments that matter. An ordinary statement resolves through the shadow and is correct in both modes. **A hand-written `INSERT INTO collection` leaves the sort key NULL and every name ties** — go through the repository. The repair for an upstream rename is `rebuild_collection_card_names()`, which `mtg data refresh-catalog` runs after `mtg cache all` has carried the rename to `printings`; it lives there rather than in `cache all` because under split-DB that command writes to the *shared* catalogue, where `collection` is somebody else's empty table.
- **Sort a set by `printings.number_sortable`, never by casting `collector_number`.** `ORDER BY CAST(collector_number AS INTEGER), collector_number` puts `A-248` *before* card #1, because `CAST('A-248' AS INTEGER)` is 0. `number_sortable` is that number encoded so it sorts — namespace, then value, then suffix — computed at ingest by `PrintingRepository.upsert` (`mtg_collector/db/collector_number.py` holds the encoding and the reasoning). It is **not** unique within a set, so close the `ORDER BY` on `p.printing_id` in the same direction; `idx_printings_set_sortable(set_code, number_sortable, printing_id)` carries printing_id for exactly that reason and serves the whole `ORDER BY` off one scan. `rebuild_number_sortable()` is the repair, but the column cannot go stale the way `card_name` can — it reads `collector_number`, which is half of `UNIQUE(set_code, collector_number)`.
- **A sort's tiebreak must follow the sort's direction.** SQLite reads an index backwards only when every ORDER BY term inverts together, so `p.card_name DESC, p.printing_id ASC` silently falls back to a full sort (4.3 s vs 10 ms). The tiebreak is there to make the order total, which it is in either direction.
- **The integration and UI conftests resolve `podman` through the instance's Quadlet unit** (`tests/container_store.py`). A bare `podman` sees only the DEFAULT store, and `MTGC_STORE_ROOT` puts every non-prod instance in another one — so the documented `setup.sh <inst> --test` + `pytest --instance <inst>` found no container, skipped, and reported `124 skipped … exit 0`, which reads as a pass (de-1zq). CI was never exposed: `ci.yml` activates the shim and exports it through `GITHUB_PATH`. The unit's `GlobalArgs=` records where the container actually is, and an unstamped unit names the default store just as definitely — which is what keeps `--instance prod` right on a box whose `store.env` opts everything else in. Do not re-derive the runroot; ask `store-lib.sh`. A named `--instance` that resolves to no container now **fails**; with no flag it still skips, so a plain `pytest tests/` stays a unit run.

## Deployment

Rootless Podman Quadlet. Each instance gets its own repo clone, image (`mtgc:<instance>`), data volume, env file, and port. No sudo.

Key files: `Containerfile` (multi-stage build), `deploy/seed.sh` (one-time seed volume), `deploy/setup.sh`, `deploy/deploy.sh`, `deploy/teardown.sh`, `deploy/prune-instances.sh`, `deploy/store-lib.sh` (which Podman store an instance lives in), `deploy/units-lib.sh` (renders the timer units for one instance, and lists the ones a host has; sourced by setup/deploy/teardown/prune), `deploy/store-teardown.sh`, `deploy/store-isolation-gate.sh` (CI gate: a `--test` bring-up must write nothing to Podman's default store), `deploy/mtgc.container` (Quadlet template with `{{INSTANCE}}` / `{{PORT}}` / `{{HTTP_PUBLISH}}` / `{{TLS_MOUNT}}` / `{{MEMORY_LIMIT}}` placeholders), `deploy/render-quadlet.sh` (template render, called by `setup.sh`), `deploy/backup.sh` (host-side snapshot + S3 sync), `deploy/restore.sh`, the lakehouse chain units `deploy/mtgc-{land,derive,prices,ship,value}.{service,timer}` (armed only by `deploy/chain.sh`), and `deploy/mtgc-backup.{service,timer}`. All instances share a single `mtgc:latest` image; per-instance tags (`mtgc:<instance>`) are aliases. macOS equivalents: `deploy/mac-setup.sh`, `deploy/mac-deploy.sh`, `deploy/mac-teardown.sh` (use `podman run` directly, no systemd).

- `~/.config/mtgc/default.env` holds the shared `ANTHROPIC_API_KEY`; `setup.sh` copies it to new instance env files automatically.
- `~/.config/mtgc/<instance>.env` — per-instance env.
- `~/.config/containers/systemd/mtgc-<instance>.container` — generated Quadlet unit.
- Service name: `mtgc-<instance>`; container name: `systemd-mtgc-<instance>`.
- Server logs a warning and skips OCR processing if `ANTHROPIC_API_KEY` is unset — it does **not** fail to start.
- `MTGC_HTTP_PORT` (optional, per-instance env) adds a **second, plain-HTTP listener** on that container port alongside the TLS listener on 8081; unset means one listener and today's behaviour, and **blank means unset** — `MTGC_HTTP_PORT=` disables the listener instead of crash-looping on `int('')` (de-2mr), which is the same rule `MTGC_TLS_CERT` / `MTGC_TLS_KEY` already read themselves by and the same rule `setup.sh`'s `record` writes by. A non-empty non-integer is still a hard startup failure. It exists for a host-local Cloudflare Tunnel origin, and is only reachable if `setup.sh --http-port <p>` also published it — always as `PublishPort=127.0.0.1:<p>:8080`, loopback hardcoded so plaintext can never face the LAN. See `deploy/README.md` → "Cloudflare Tunnel origin".
- `setup.sh --tls-certs <dir>` (optional) mounts a host directory of externally-obtained certificates at `/certs` **read-only** (`Volume=<dir>:/certs:ro,Z`); unset means no mount at all and today's generated unit. The app only reads certs — point `MTGC_TLS_CERT` / `MTGC_TLS_KEY` at paths under `/certs` to use them. Setting only one of the pair, or an unreadable path, fails startup — never a silent downgrade to self-signed. It never obtains or renews certs; that is the operator's job, and this repo deliberately ships no renewal unit and recommends no tool or cadence. How to actually get one (`tailscale cert`, or certbot DNS-01 as a fallback) is in `deploy/README.md` → "Trusted certificates". Note that fixing the self-signed cert's SAN does **not** stop browser warnings — trust is checked before naming.
- **Every input to the Quadlet render is sticky** — `--http-port`, `--tls-certs`, and the positional HTTPS host port. `setup.sh` records them in the instance env file as `MTGC_HTTP_PUBLISH_PORT` / `MTGC_TLS_CERTS_DIR` / `MTGC_PUBLISH_PORT` and re-applies them when the argument is omitted, because `deploy.sh` regenerates a missing Quadlet by re-running `setup.sh <instance>` with nothing but the name — without the record it would silently drop the plaintext publish (tunnel origin dies quietly), the cert mount (`/certs` unreadable → crash loop), and the pinned port (de-f2d: the instance comes back on a random high port, and `deploy.sh`'s health check finds it via `podman port` and passes, so nothing but the bookmarks and the tunnel route notice). An explicit value overrides; to drop a setting, delete its line from the env file. An instance created with **no** port records nothing and keeps rendering `PublishPort=:8081` — auto-assign is the absence of a port, not a port. `tests/test_deploy_regeneration.py` asserts whole-unit identity across a regeneration, so the next render input added without a record fails there.
- **`MTGC_STORE_ROOT` (optional) puts a NON-PROD instance's images, layers and volumes in an alternate Podman store** via `--root`/`--runroot` — never a `storage.conf`, so the choice cannot leak into unrelated podman use on the box. Rootless Podman's default store is under `$HOME`, which on the deploy box is the 98G root **prod itself runs from** (34G of it was podman's store, measured 2026-08-11). Unset is a strict no-op: the generated Quadlet, the timer units and every podman call are byte-identical to before. Prod never sets it. The generated Quadlet records the store in `GlobalArgs=`, and `deploy.sh` / `teardown.sh` / `restore.sh` / `backup.sh` / `prune-instances.sh` read it back — an **unstamped** unit means the default store just as definitely, so an inherited activation is dropped, not fallen through. Which disk is host config (`~/.config/mtgc/store.env`), read by CI, `store-teardown.sh`, and `setup.sh` **for every instance except `prod`** (de-oqu) — excluded by name, because `setup.sh` is also how prod is installed and where prod's 19G volume lives is not a host config file's decision. The name check is what makes the variable enforced on the path people actually use: the documented `bash deploy/setup.sh <inst> --test` does not go through `ci.yml`, so scoping the read to CI meant every by-hand bring-up kept writing a gigabyte to prod's disk unless the caller remembered to export it. An explicit `MTGC_STORE_ROOT` still wins for every instance including `prod`, and an explicit empty one is how a single run opts back out. **NEVER `podman system reset`**: it is not scoped by `--root`/`--runroot` and took the sibling project's prod down; `deploy/store-teardown.sh` is the correct way to remove a store. CI proves the
  whole thing end to end on every PR with `deploy/store-isolation-gate.sh` (de-3a0), which
  brings up a real `--test` instance in a probe store and fails if the bytes landed under
  `$HOME` instead — or if nothing got built, which would pass a leak-only check vacuously.
  **`$HOME/.local/share/containers` is shared with every other project on the box**, so the
  gate identifies this instance's own objects by name and by the `cards.dumpster.mtgc.build`
  label the `Containerfile` sets as the first instruction of each stage, and only
  asserts on the raw `du` delta when the store's object inventory shows nobody else was
  writing (de-dk3). Do not re-express any of it as a plain before/after byte comparison.
  The label, not `image history` from the tag: a multi-stage build's builder stage is a
  full ~1 GB image that is untagged and is **not** an ancestor of the runtime image, so a
  history walk misses it (de-y5g). The same list is what the gate's cleanup removes, so a
  run that fails leaves nothing behind — that path used to `exit 1` before its own
  leftover check and cost ~1 GB of prod's disk per failing run.
  See `deploy/README.md` → "Container storage" and `deploy/store-lib.sh`.
- **That cleanup may not remove an image anything is standing on, and `-f` is what
  made it able to** (de-z9xj). `podman rmi -f` is documented as *remove all containers
  that are using the image before removing the image*, so on 2026-08-30 at 02:12:33 a
  gate run's reap removed prod's image, its `mtgc:prod` tag and the running
  `systemd-mtgc-prod` in one second. From there the name resolved to nothing, podman read
  a missing **local** name as a *registry* reference, and `Restart=on-failure` retried
  `dial tcp 127.0.0.1:443: connection refused` 4195 times over 15.5 hours. Image-only —
  the 20 GB volume was untouched — and the site was down for all of it. Removal now goes
  through `mtgc_remove_default_store_build_image`, which refuses an image that **any**
  container is built on (running or stopped) or that wears an `mtgc:` name belonging to
  another instance, and otherwise untags its own names and calls `podman rmi` **unforced**.
  This is a second bound, not a replacement for `mtgc_default_store_lock`: the lock decides
  *whose* build an arrival is, and it only holds while every writer takes it — a
  `podman build` typed into a shell takes nothing. A refusal is printed and does **not**
  turn a red gate green; up to a gigabyte left in the default store is the price, and it
  is the price the gate already pays when it cannot take the lock.
- **Every instance's Quadlet hard-fails a crash loop, prod included.**
  `StartLimitIntervalSec=300` / `StartLimitBurst=10` in `[Unit]` — where systemd actually
  reads them; in `[Service]` they parse, load and do nothing. **The interval must outlast
  `RestartSec` × `StartLimitBurst` or the directive is decoration**, and that is the
  property `tests/test_deploy_quadlet.py` asserts rather than the numbers: systemd's own
  default (5 starts in 10s) cannot fire against `RestartSec=10`, because the attempts are
  spaced further apart than the window counting them — which is the mechanism behind
  those 4195 attempts and a unit that never left `activating` for anything to alarm on.
  A unit that dies instantly ten times stops; one that serves half a minute between
  deaths is a flap, not a loop, and belongs to the origin serving check (armed on the
  deployment box, not yet a unit in this repo — de-u6a2). There is
  deliberately no `OnFailure=` beside it — that check already alarms on this outcome, and
  a second path to the same page is a second path to keep in sync. The cost is that
  systemd will not restart out of `failed`, so `deploy.sh` runs `systemctl --user
  reset-failed` **before** the restart: a redeploy is the fix for whatever caused the
  loop, so it is the one path the limit must not block.
- **`deploy.sh` installs the timer units on every redeploy, and that is the only
  path they have to an instance that already exists** (de-46k). `deploy.sh` falls
  back to `setup.sh` only when the Quadlet is *missing*, so for prod — whose
  Quadlet has existed since day one — a unit added to the repo afterwards reached
  the host by no route at all: `mtgc-catalog-check` (de-b5q), `mtgc-catalog-refresh`
  (de-wdq) and `mtgc-diskcheck` (de-yef) were simply absent there, months after
  each shipped and deployed green. **Installing is not arming**: only unit files
  are written, and enablement lives in `*.target.wants/` symlinks that rewriting a
  unit file does not touch, so an armed timer stays armed, a disarmed one stays
  disarmed, and the install can be unconditional. Arming stays a per-instance
  decision made once by hand. The unit list is **the directory** —
  `deploy/mtgc-*.timer` — never a list written down beside it, because a second
  copy is the same bug one level up and its only symptom is a timer that never
  fires; a `.timer` with no `.service` is a hard error. `teardown.sh` and
  `prune-instances.sh` read the other end, the units the *host* has, so a template
  deleted from the repo cannot leave an armed unit behind for an instance that is
  gone — `prune-instances.sh` named four of the eight roles and orphaned the rest,
  and its shortest-prefix match reported `mtgc-backup-check-<inst>` as an instance
  called `check-<inst>`. See
  `deploy/units-lib.sh`, `tests/test_deploy_units.py`, and `deploy/README.md` →
  "Installing timer units".
- **`mtg data check-catalog` alarms on catalog staleness by outcome, not component
  health** (de-b5q). The catalogue sat two months behind — newest set 2026-06-26 against
  upstream's 2026-08-14 — with every timer green, because every timer asks *did my
  download succeed*. This asks whether the set list is current: the lag is upstream's
  newest released set minus the newest released set in `sets`. `mtg cache all` upserts
  every Scryfall set unfiltered, so both sides read one list under one rule and a current
  mirror scores **exactly 0** — a quiet release month moves both sides together, so there
  is no release cadence to tune around. Both sides drop future-dated sets, or a raw
  `MAX(released_at)` reads the same far-future set on each side and measures nothing. It
  deliberately does **not** require the newest set's *cards*: `mtg cache all` skips cards
  with no `oracle_id`, so a token-only release stores zero printings by design and that
  rule would pin the alarm red with nothing able to clear it. STALE exits 1 → the unit
  fails → `OnFailure=` pushes the alert, so there is no second alerting path to keep in
  sync. It reads through `get_connection()`, never `sqlite3.connect()`: `sets` is in
  `SHARED_TABLES`, so a deployed instance's own `sets` is empty and the catalogue is behind
  a temp view over the ATTACHed `shared.sqlite` — opening the instance file directly reports
  a catalogue with no sets in it, a permanent red no refresh could clear. the chain
  is what clears it, so this goes red on a box where that timer was never enabled — the
  correct reading, not a false positive. See
  `mtg_collector/db/catalog_freshness.py`, `deploy/mtgc-catalog-check.{service,timer}`,
  and `deploy/README.md` → "Catalog freshness check".
- **Refresh only lands (lakehouse 5).** `mtg data refresh-catalog` fetches every upstream byte into the raw landing zone (`land_catalog`) and then runs `derive_catalog` on that run; it writes no catalogue row itself. The inline fetch-and-import build is deleted: `build_catalog` raises unless the process is replaying a landed run, and there is no land-only flag, so a refresh cannot succeed without its derive.
- **`mtg data refresh-catalog` is the whole catalogue refresh, and it is one command
  because it used to be two** (de-wdq). `mtg cache all` (Scryfall sets + printings) and
  `mtg data fetch` (MTGJSON) were both by hand, and the second is the one that stopped
  being run — which is how the catalogue got two months behind with every timer green.
  the chain's land and derive links (`deploy/mtgc-land.*`, `deploy/mtgc-derive.*`) replaced the old 01:00 `mtgc-catalog-refresh` and run daily at 08:00 UTC, ahead of the
  sealed catalog (Mon 04:00), EDHREC (Wed 05:00), prices (06:00), and the 09:00 freshness
  check that grades it. **The unit has exactly one `ExecStart=`** — two lines would
  rebuild the same failure mode inside systemd, where a half-refresh reads as a green
  unit. Scryfall runs first because `sets` is what `check-catalog` measures, so a run that
  half-lands lands the half the alarm can see. Neither half is conditional on what is
  already on disk: both sources rebuild daily, so a skip is indistinguishable from a run
  with nothing to do. `fetch_allprintings` no longer wraps its import in a `try/except`
  that printed a warning — that swallowed exit code is what let a current file on disk sit
  beside a stale database. See `deploy/README.md` → "Catalog refresh".
- **Every instance EXCEPT `prod` is generated with a `MemoryMax` ceiling** (de-4u8g). On
  2026-08-27 the CI runner was OOM-killed with ~10 polecats in flight; it does not
  auto-restart, so CI was dead ~24 h — 24 PRs queued checks that never ran and `main`
  froze while the pipeline looked busy. Hardening the runner unit does **not** cover this:
  each instance is its own `mtgc-<instance>.service` with its own cgroup, so a limit on
  the runner bounds the runner and nothing it started. `prod` is excluded **by name**, the
  same shape as the `store.env` exception (de-oqu) and stated the same way — *prod never
  gets a ceiling* — because prod's working set is not something this repo gets to guess at
  and an OOM kill there is an outage rather than a failed test. Prod's unit carries **no**
  `Memory*` directive at all, not a generous one. `MemoryMax` and nothing else: it is the
  bound, the kernel reclaims page cache before it OOM-kills, and a `MemoryHigh` beside it
  would trade a visible kill for a throttled container — a hung CI job is harder to read
  than a dead one. There is no flag and no env knob; the value is a constant in `setup.sh`
  (2 G — ~8x the 257 MB a `--test` instance peaked at across the whole integration suite),
  so a box needing a different one edits it there. It is derived from the instance name rather than recorded in the env
  file like `--http-port` / `--tls-certs`, so the regeneration `deploy.sh` performs cannot
  drop it. See `deploy/README.md` → "Memory ceiling on ephemeral instances".
- **`deploy/diskcheck.sh` is both the disk alarm and the CI/seed pre-flight floor** (de-yef). /
  is 98 G and prod serves from it; it hit 100% on 2026-08-08 and again on 2026-08-11, and
  on both nights the backup produced no object and nothing said so (de-o4e). `MTGC_STORE_ROOT`
  bounded the largest producer of those bytes, but prod's own volume, the price series and
  every other project on the box are still on that disk. Run bare it is the **alarm**:
  percent-used against `MTGC_DISK_THRESHOLD` (90), pushed through the same `alert.sh`
  channel as the backup and catalog checks, always exiting 0 on a healthy disk because it
  is a timer and not a gate. Run `--floor` it is the **gate**: exit 1 below
  `MTGC_DISK_FLOOR_GB` (10) free, called by `ci.sh` before the isolation gate and by
  `seed.sh` before `podman build`, each against the store *it has already resolved* so it
  measures the disk that run will really write to. **`deploy.sh` and `setup.sh` do not
  call it**: a production deploy is never refused for want of disk. `reclaim.sh` frees
  space at its consumer, and a build that runs out fails at `podman build`, which under
  `set -e` stops the script before the running service is restarted. The gate exists
  because running
  out mid-build does not fail as a disk error — at 697 MB free a cargo link reported
  `ld terminated with signal 7 [Bus error]`. **There is no bypass flag**;
  `MTGC_DISK_FLOOR_GB` is the only knob. Free space is read in 1 K blocks and **truncated**,
  never from `df -BG`, which rounds up and would let 9.2 G free clear a 10 G floor. It
  watches `$HOME` *and* `MTGC_STORE_ROOT`, deduplicated by mount point, so an unconfigured box
  checks exactly one filesystem; reading `store.env` here only picks a `df` line to look at
  and is not the store selection `setup.sh` scopes away from `prod`. It deliberately frees
  nothing — which instance to prune is a judgement a timer cannot make, and
  `deploy/prune-instances.sh` stays by hand. See `deploy/README.md` → "Low-disk check".
- **`deploy/backup.sh` spends its own retained copies before it loses a night** (de-4e8).
  Peak usage is the uncompressed host-side snapshot (~1x DB) plus the tarball (~0.3x), so
  the nightly run demands ~15.5 GB free against an 11.4 GB prod database and rises ~91 MB a
  day. It shares the 98 GB root volume with prod's data volume, the tarballs and Podman's
  store, and a refused night is **permanent** — `aws s3 sync` mirrors a directory, so a
  tarball never written can never be backfilled. That cost 42 of the 175 nights from
  2026-03-05, every one of them for want of space (de-o4e). So before refusing, the run
  clears a killed run's abandoned staging (up to a whole database, its EXIT trap never
  fired) and then deletes retained local dailies **oldest first, stopping the moment it
  fits** — a roomy night spends nothing and retention is unchanged. A tarball is deleted
  only when `aws s3 ls` answers for it *at the same size* (a half-uploaded object answers
  too), and never without `MTGC_BACKUP_S3_BUCKET`, because then the local copy is the only
  copy; the sync runs without `--delete`, so this never touches the bucket. The image trees
  are archived straight from the volume mount rather than copied into staging — ~1 GB on
  prod, against a budget that only ever set 200 MB aside for them, so the copy could carry
  a run past a check it had already passed. **The floor is 1x the database and cannot be
  lowered here**: SQLite's backup API needs a seekable destination and this box's sqlite has
  no `sqlite_dbpage`, so there is no streaming a byte-identical copy into the tarball. What
  removes the constraint is putting `MTGC_BACKUP_DIR` on a filesystem that is not the root
  volume, which is a host decision. See `deploy/README.md` → "What the nightly backup needs
  free".
- CI: push to `main` → auto-deploys `prod` at `/opt/mtgc-prod/`. Workflow dispatch (`gh workflow run deploy.yml -f instance=<name>`) for everything else.
- Deploy repo (private CI config + Quadlet host paths): see git history; the repo's CI workflow lives in `.github/workflows/`.

## Container validation

**Validate UI / API changes in an isolated container, on ubuntu-mini-0 or in CI's gate.** `setup.sh` and `deploy.sh` refuse every other host (`deploy/prod-host`; sp-9qmwuq), so a builder on the Spira host does not install an instance: CI's gate runs the integration and ui tiers. Never run the server on the host.

### Setup (Linux, ubuntu-mini-0 only)

```bash
# Fast: pre-built fixture, no network
bash deploy/setup.sh <name> --test && systemctl --user start mtgc-<name> && sleep 5

# Full data: clone seed volume (run deploy/seed.sh once first)
bash deploy/setup.sh <name> --init && systemctl --user start mtgc-<name>
```

`--test` uses `tests/fixtures/test-data.sqlite` baked into the image plus `--demo` data (~50 cards + sealed products); no seed volume needed. `--init` clones the `mtgc-seed-data` volume (DB + Scryfall cache + MTGJSON catalogue + demo data) — falls back to a slow `mtg setup --demo` if the volume doesn't exist.

```bash
podman port systemd-mtgc-<instance> 8081/tcp                            # discover assigned port
```

### Setup (macOS)

```bash
brew install podman && podman machine init && podman machine start      # one-time
bash deploy/mac-setup.sh <instance> --test                              # ~seconds
bash deploy/mac-setup.sh <instance> --init                              # full data (~15-30 min)
podman port mtgc-<instance> 8081/tcp                                    # discover port
```

### Validate

The server uses HTTPS with a self-signed cert — `curl -ks` for everything. This stays the canonical form: port 8081 is HTTPS forever, and the optional `MTGC_HTTP_PORT` plaintext listener is loopback-only and off by default (see Deployment), so it is never how you validate a change.

```bash
PORT=$(podman port systemd-mtgc-<instance> 8081/tcp | grep -oP ':\K[0-9]+' | head -1)     # Linux
PORT=$(podman port mtgc-<instance> 8081/tcp | cut -d: -f2 | head -1)                       # macOS

curl -ks -o /dev/null -w "%{http_code} %{size_download}\n" "https://localhost:${PORT}/<page>"
curl -ks "https://localhost:${PORT}/" | grep -o 'href="/<page>"'
curl -ks -X POST "https://localhost:${PORT}/api/<endpoint>" \
  -H "Content-Type: application/json" -d '{}'

journalctl --user -u mtgc-<instance> -f         # Linux logs
podman logs -f mtgc-<instance>                  # macOS logs
```

### Visual validation

```bash
uv run shot-scraper "https://localhost:${PORT}/collection" \
  --browser-arg '--ignore-certificate-errors' \
  -o screenshots/collection.png
```

### Teardown

```bash
bash deploy/teardown.sh <instance> --purge          # Linux
bash deploy/mac-teardown.sh <instance> --purge      # macOS
```

### Notes
- Instance name should match your branch (e.g. `issue44`, `my-feature`).
- Data persists on the volume across container restarts; only `--purge` removes it.
- After schema migrations, recreate the seed volume (`bash deploy/seed.sh --force`) and the test fixture (`uv run python scripts/build_test_fixture.py`).
- `deploy/prune-instances.sh` cleans up orphaned test instances accumulated from interrupted runs.

## UI scenario tests

Data-driven UX regression tests using Playwright + Claude Vision. Excluded from default `pytest` runs (expensive — each scenario fans out into multiple Claude calls). Run explicitly with a live container:

```bash
uv run pytest tests/ui/ -v --instance <instance>
```

**Creating new UI tests:** after any feature with UI changes, run the `/qa-finish` skill (`.claude/skills/qa-finish/SKILL.md`). It:
1. Analyses the diff with a subagent and proposes 2-5 intent-based scenarios.
2. Deploys a test container and walks the feature with curl + the live server to gather real selectors and texts.
3. Writes intent YAML (`tests/ui/intents/`), hint YAML (`tests/ui/hints/`), and Python implementation (`tests/ui/implementations/`).
4. Runs the new tests against the container before tearing down.

Do **not** create or modify UI scenario tests outside `/qa-finish`. Per-test DB isolation is via session-scoped `sqlite3.backup()` snapshot + per-test restore (see `tests/ui/conftest.py`).

### Timeout budgets

**Every timeout in `tests/ui/` comes from `tests/ui/budget.py`, and there are two of
them.** `INTERACTION_BUDGET_MS` (500) is the app's answer to an interaction on a page
that is already loaded — the deliberate UX budget the collection-payload work exists to
defend. `ROUND_TRIP_BUDGET_MS` (5 000) is anything that crosses to the server and back: a
page load, a text assertion backed by a fetch, and **any action that might navigate**,
because `page.click` blocks until a navigation the click started commits. A 500 ms click
timeout was a navigation budget wearing an interaction budget's clothes, and that is
literally how a *successful* click failed a test — Playwright's call log showed the click
landed and the page reached `/sets`, and the harness raised anyway (de-6q2).

**Both are scaled by `host_contention()` — runnable tasks per CPU, floored at 1.0.** A
wall-clock budget on a shared box measures the box. On the 4-CPU deployment box at load
average 61-85, a `tests/ui -k sets_` run gave 14 failures of which **14 were Playwright
timeouts and 0 were assertion failures**; re-running the same scenarios alone passed. A
suite that reds without a single assertion firing is measuring the other tenants. On a
quiet box the factor is 1.0 and every timeout is byte-identical to what it was before, so
a payload regression still reds on the machine where you actually measure. Do **not**
raise a base budget to make a scenario pass — that is the thing being measured. If a
scenario is slow because of its own *setup*, move that setup under the page-load budget (a
deep-link `start_page`), as `sheets_card_zoom_overlay` and `sheets_deep_link_url_hash` do.

`TIMEOUT_CEILING_MS` (30 000) is Playwright's own default action timeout — the line past
which contention stops being the explanation. It caps what contention may *add*; it never
shrinks a timeout a caller asked for outright. The factor is sampled **once per scenario**
and held: timeouts that drift step to step make a failure unreproducible from its own log.

`tests/test_ui_budget.py` is the guard, and it is default-deny in **both** directions — an
AST walk over `replay.py`, `harness.py` and `test_nav_reachability.py` fails a
timeout-bearing Playwright call that writes a number at the call site *or* omits the
timeout entirely. A literal per call site is the obvious half: with a 500 written twenty
times, raising the budget means finding all twenty, and the ones nobody found are the ones
that flake. **A missing timeout is the half that hides**, because there is nothing at the
call site to read — the call silently inherits Playwright's own 30 s, which no budget
scales. `test_every_routed_page_links_back_to_the_homepage` navigated that way and errored
on `/crack` at a load the budgeted calls in the same run sailed through.

### Lakehouse timer chain (lakehouse 14, K8)
Five links at 08:00 UTC, each `After=` the previous: land → derive → prices → ship → value, every
one a one-off `podman run` of the instance's own `mtgc:<inst>` image (the image `deploy.sh`
rebuilds). `deploy/chain.sh arm|disarm|status <inst>` is the only way to arm them and refuses an
unpaired chain; `deploy.sh` retires the three timers the chain replaced (`mtgc_retire_units`),
and `mtgc-prices` is now the third link. `derive` reads the newest run that landed every
catalogue input (`landing.newest_catalog_run`), not merely the newest run. The DR runbook and the
restore drill against the real buckets are `deploy/LAKE-DR.md` and `deploy/lake-drill.sh`.
