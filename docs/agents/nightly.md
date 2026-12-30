# Nightly jobs, set sizes and the price history

## Set sizes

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
for the same reason. A `sets` row is not evidence that Scryfall ever described it:
`mtg data import` and the TCGCSV sealed importer both create stubs with `INSERT OR IGNORE INTO
sets (set_code, set_name)`, and 174 of the fixture's 192 sets carry NULL `released_at` because
of it — which is `year:` matching nothing, the /sets index bucketing them all under
`released_at IS NULL`, and the deck builder's date filters dropping them. `digital` is the one
descriptor with no NULL to look for (NOT NULL DEFAULT 0), so it is rewritten for every set the
payload carries rather than only for rows that look unfilled.

**The test fixture carries both sizes, and `spg` is deliberately NULL.** 
`scripts/build_test_fixture.py` now writes MTGJSON's `baseSetSize` for the sets it caches
(`total_set_size` already arrived with `ensure_set_cached`), and Special Guests is in that
table with `0` — which `clean_size` reads as an absence — so one cached set stays NULL and
both branches have a fixture. Do not "fix" `spg` to a positive number.

## Growth chart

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

The table has one writer, the lake's valuation (`mtg lake value`, the chain's `mtgc-value`
link; `lake/valuation.store`). No request and no import writes it, and
`tests/test_lake_valuation.py` fails if other code does. The endpoint serves what is stored
with `written_at` (null if never written) and `behind`, and both pages that draw it say how
old it is when it is behind. So a card added today is on the unfiltered chart after the next
run of the chain; a filtered chart has it at once. A new instance has no series until the
chain has run; a test that needs one writes it with `tests/stored_series.py`.

`behind` is decided against three recorded facts, never a heuristic: `collection_rev`
(bumped by triggers on `collection`, and only for `printing_id` / `finish` / `acquired_at` /
`status` — a binder move or an edited note is not in the series), the last `price_fetch_log`
id, and the last day stored. A valuation run while holdings are still unshipped stores a
revision that matches none, so its series reads as behind.

## Lakehouse timer chain

Five links at 08:00 UTC, each `After=` the previous: land → derive → prices → ship → value, every
one a one-off `podman run` of the instance's own `mtgc:<inst>` image (the image `deploy.sh`
rebuilds). `deploy/chain.sh arm|disarm|status <inst>` is the only way to arm them and refuses an
unpaired chain; `deploy.sh` retires the three timers the chain replaced (`mtgc_retire_units`),
and `mtgc-prices` is now the third link. `derive` reads the newest run that landed every
catalogue input (`landing.newest_catalog_run`), not merely the newest run. The DR runbook and the
restore drill against the real buckets are `deploy/LAKE-DR.md` and `deploy/lake-drill.sh`.
