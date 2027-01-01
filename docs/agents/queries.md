# Queries, indexes, sorts and prices

## Known pitfalls

- **Prices join on `(set_code, collector_number)`, NOT `printing_id`.** The `prices` table has no FK to `printings`. Always join through set_code + collector_number.
- **A `latest_prices` join must pin `source` *and* `price_type`.** Its key is
  `(set_code, collector_number, source, price_type)`, so pinning price_type alone
  matches a card priced by both TCG and Card Kingdom twice, and the templates
  that carry no GROUP BY (`expand=copies`) then return, count and page that card
  twice. There is deliberately no
  such join left in `routes/collection.py`: `sort=price`, the status-line totals
  and the `price:` keyword all resolve to `_display_price()`, whose joins pin
  both columns and so match at most one row. The `price:` keyword compiles to
  `search.PRICE_EXPR`, an alias the compiler cannot resolve on its own (it has
  no `settings` to say which source), which each endpoint substitutes with the
  price it displays.
- **On `/api/collection`, `price:` reads the price in the WHERE, by key, not from a join**
  (`price_lookup_sql`). A condition on a joined price makes that LEFT JOIN an inner one, which
  SQLite 3.40 and 3.46 then run ahead of the printings, through an automatic index on the
  source alone, once a card: `is:unowned t:goblin r:rare price>1` never answered. `CROSS JOIN`
  between cards and printings does not stop it.
- **A row with no copy is filtered and sorted on `printings.price_tcg` / `price_ck`**
  (`row_price_lookup_sql`); only a copy's price is looked up. Where `price>`, `>=` or `=` is a
  condition every match passes and nothing else finds printings by an index, the count and
  the page start from that column's index. They group by `+p.printing_id`, or SQLite keeps to
  the primary key for the grouping's order. A walk in another order tests the price with `+`.
- **`mtgjson_printings.printing_id` is not unique.** The PK is `uuid`; MTGJSON emits one row per face of a double-faced card, and both faces carry the same Scryfall id with a *different* Card Kingdom link. **`side` is what says which row is the front face** — `'a'`, against `'b'`/`'c'`/`'d'` for the rest and NULL for a single-faced card — and `mtg_collector/db/mtgjson_faces.py` is the one place that reads it. Resolve through `front_face_sql` / `front_face_uuid_sql` / `front_face_bulk_sql`; never join on `printing_id` directly, which both multiplies rows and picks a face by query plan. In 19 of the 335 duplicated groups in the fixture only the front face has a Card Kingdom link at all, so landing on the back one loses the link; elsewhere the two links redirect to the same product. `side` is populated at import and is NULL on any database that has not been re-imported since — the chain's nightly derive fills it, and until then the resolution is deterministic on `uuid` rather than correct.
- **The card name is denormalised twice, once per driving table.** `printings.card_name` and `collection.card_name` are both copies of `cards.name`, and which one a query reads is a property of the *template*, never a preference: `/api/collection` has a printings-driven template (`is:unowned`, shared links) and two collection-driven ones (the owned default, `expand=copies`), and only the copy on the driving table can be indexed for that template's order. Sorting on `card.name` is unreachable in every case — the GROUP BY pins the driving table, so `cards` can never be the outer loop and `idx_cards_name` cannot serve the ordering no matter what the tiebreak is. Measured on 110,018 printings / 121,020 owned copies: 2.3 s vs 8.8 ms (printings), 6.6 s vs 28 ms (collection, first page), 12.5 s vs 50 ms (`expand=copies`). **Each template's GROUP BY must lead with its own name column** or the sort just moves into the grouping and nothing is gained, and the collection-driven templates must key their GROUP BY/ORDER BY on `c.printing_id`, not `p.printing_id` — the same value, but SQLite will not cross the join to prove it, and `idx_collection_card_name` only carries the collection one.
- **`idx_collection_card_name` needs the `INDEXED BY` hint; the planner will not find it.** Every collection-driven query constrains `c.status` (the endpoint adds `status IN ('owned','ordered')` when the query does not), and with **no `sqlite_stat1`** — nothing here runs `ANALYZE` — SQLite guesses that `IN` is selective and takes `idx_collection_status`, paying a temp B-tree over the whole result. Measured with the column and index in place but no hint: 2.3 s, still on `idx_collection_status`. The hint goes on the **page query only**, and only when the sort is by name: the count and the totals have no ORDER BY, so for them the index is just a scan in an order nobody asked for. It is **not free for every query** — an ordered scan pays for itself because LIMIT stops it early, so a filter selective enough to spread 250 matches across the whole collection makes it walk the lot in name order (`s:lci` 630 ms → 1.2 s), where a less selective one wins big (`r:mythic` 1.1 s → 112 ms). That is the trade, and it is inside the band a filtered search already cost.
- **Each copy has its own writer and its own repair.** `PrintingRepository.upsert` fills `printings.card_name`, and `rebuild_card_names()` runs beside `rebuild_fts()` after `mtg cache` to carry an upstream rename to it. The index each copy exists for is `idx_printings_card_name(card_name, printing_id)` and `idx_collection_card_name(card_name, printing_id, finish, condition, status, order_id)` — the collection one carries the owned template's whole row-identity key (and `order_id`, which is no longer part of it), so dropping a key column from it puts the grouping back on its own sort.
- **`collection.card_name` is filled by the INSERT/UPDATE statement itself, not by a trigger.** Every write that sets a row's `printing_id` sets `card_name` from the same scalar subquery — `CollectionRepository.add`, `CollectionRepository.update`, the Jumpstart land insert, and `mtg db`'s non-English remap. A trigger would be wrong: under split-DB `printings` is a **temp view** over the ATTACHed shared catalogue, and a trigger body in `main` cannot see temp views, so it would silently write NULL on exactly the deployments that matter. An ordinary statement resolves through the shadow and is correct in both modes. **A hand-written `INSERT INTO collection` leaves the sort key NULL and every name ties** — go through the repository. The repair for an upstream rename is `rebuild_collection_card_names()`, which `mtg data refresh-catalog` runs after `mtg cache all` has carried the rename to `printings`; it lives there rather than in `cache all` because under split-DB that command writes to the *shared* catalogue, where `collection` is somebody else's empty table.
- **Sort a set by `printings.number_sortable`, never by casting `collector_number`.** `ORDER BY CAST(collector_number AS INTEGER), collector_number` puts `A-248` *before* card #1, because `CAST('A-248' AS INTEGER)` is 0. `number_sortable` is that number encoded so it sorts — namespace, then value, then suffix — computed at ingest by `PrintingRepository.upsert` (`mtg_collector/db/collector_number.py` holds the encoding and the reasoning). It is **not** unique within a set, so close the `ORDER BY` on `p.printing_id` in the same direction; `idx_printings_set_sortable(set_code, number_sortable, printing_id)` carries printing_id for exactly that reason and serves the whole `ORDER BY` off one scan. `rebuild_number_sortable()` is the repair, but the column cannot go stale the way `card_name` can — it reads `collector_number`, which is half of `UNIQUE(set_code, collector_number)`.
- **A sort's tiebreak must follow the sort's direction.** SQLite reads an index backwards only when every ORDER BY term inverts together, so `p.card_name DESC, p.printing_id ASC` silently falls back to a full sort (4.3 s vs 10 ms). The tiebreak is there to make the order total, which it is in either direction.

## Collection page filtering

All filtering is one Scryfall-style query bar (`?q=...`); the page has no filter dropdown. Standard Scryfall keywords (`c`, `id`, `t`, `o`, `m`, `mv`, `pow`, `tou`, `loy`, `r`, `s`, `cn`, `a`, `ft`, `kw`, `f`, `year`, `layout`, `produces`, `is:`, `has:`) plus collection-only extensions (`status:`, `added:`, `price:`, `deck:`, `binder:`, `cube:`, `order:`, `direction:`, `is:unassigned` / `is:decked` / `is:bindered` / `is:cubed` / `is:wanted` / `is:unowned`). Default when no `status:` is present: `status:owned OR status:ordered`. `is:unowned` flips the query to a LEFT JOIN against `printings` so unowned cards appear (lets users add a card from the modal). `is:owned` keeps to owned and ordered copies. Operators `:`, `=`, `!=`, `>`, `>=`, `<`, `<=` are accepted on numeric/date keywords; the autocomplete suggests both keywords and per-keyword values, with corpus-driven suggestions (artist names, set codes, year/month buckets present in the user's collection) served by `/api/search-suggest`. `added:` resolves dates in the browser's local timezone (the page sends `Intl.DateTimeFormat().resolvedOptions().timeZone` on every `/api/collection` request).

Search compiler lives in `mtg_collector/search/`: `grammar.py` (tokeniser), `transformer.py` (parser → AST), `compiler.py` (AST → SQL), `keywords.py` (canonical name registry), `dates.py` (timezone-aware date parsing).

## Including cards nobody owns

The `include_unowned` setting is applied only to a request carrying `include_unowned=setting`, which the Collection page sends; pickers, the MCP search and shared links do not. It applies to a search about cards (`CompiledQuery.about_cards`: no clause names a copy, and no `status:`), which then runs on the LEFT-JOIN template with the join held to owned and ordered copies and the owned template's row identity, so a printing with only a sold copy is a not-owned row. `owned_first=1` leads the ORDER BY with a group term that turns with the sort direction, because a cursor's seek needs one direction: owned, then held only by a friend the row's mark counts, then nobody's (with no such friend, just the aggregate "has an owned copy"; with none and `is:unowned`, no term). A walked result reads the friends' printings and nobody's as two arms of the same index walk, and the friends' arm starts from their printings where they are few enough to name. `total_owned` counts the owned result rows.

## The whole-result figures on `/api/collection`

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
pricing 109,976 of them to add zero. Measured on that result: 7,271 ms for one
combined statement against 2,515 ms for the pair, of which the sums are under a
millisecond.

**Under the include-unowned setting the count does not group the result**: it is the
matching printings, counted with `collection` unread, plus the copy rows over and above
one a printing, which the sums' own statement returns. A search with a clause that reads a
copy (`price:` prices by its finish) or the wishlist is counted by grouping instead.

**The count cannot ride on that body** — the rows it drops are exactly the ones
the query is about — so it takes its own statement on that template, and only
there. The templates that drive from `collection` have a row per result row, and
one combined scan stays cheaper for them: 792 ms against 1,242 ms split, on
15,045 copies. Do not unify the two paths in either direction.

`total_qty` / `total_value` are sent on the first window only . `total` is
sent on every window, because `deck.js`'s card picker says how many matches it
read from.

**Both bodies are built without the joins their SELECT list does not read.** The
count selects the literal `1` and the totals select a qty and a price, so a join
neither they nor the WHERE nor the conditional joins name is walked 110,018 times
for nothing. Measured in-process on 110,018 printings / 15,045 owned copies /
440,072 price rows: `is:unowned`'s first paint 1,602 ms → 183 ms, the owned
page's 472 ms → 319 ms. Most of that is one plan change — reading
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

## A page with unowned cards is found first, then looked up

The `is:unowned` and `cards=` template runs two statements. The first selects the page's
`printing_id`s, joining only what the search and the sort read; the second is the full row
statement restricted to those ids (and to the same seek). One statement did the price, set,
holder and link lookups for every match before LIMIT threw all but 250 away: 7.3 s for
`is:unowned`. A new column on a row belongs in the second statement; a new join reaches the
first only if the search or the sort reads it.

What keeps the first statement, and the count, from reading every printing:

- A bare word is `p.printing_id IN (...)`, two lists joined by `UNION ALL`: by `oracle_id`
  from the matching cards, and by the partial `idx_printings_flavor_name`. An `OR` on the
  outer row scans, and a plain `UNION` merges in `printing_id` order, which scans too.
- Clauses about the card alone (`CompiledQuery.card_where_sql`) are repeated as
  `p.oracle_id IN (SELECT ... FROM cards card WHERE ...)`, so the cards drive.
- `s:` goes through `sets`, because `p.set_code = ? COLLATE NOCASE` cannot use its index.
- The name leads the GROUP BY only when no clause finds printings by an index
  (`CompiledQuery.narrows`); otherwise it walks the name index past every non-match.
- When the search requires `is:unowned`, a date, condition, quantity, location or status
  sort ties every row, so the term is left out of the ORDER BY and `is:unowned` by date
  added walks the name index. The cursor still carries it. The totals are zero unread.

## A broad search is read in its sort's order

A result of more than `WALK_ABOVE` rows (the count runs first, or the cursor carries it)
is not found and then sorted. `_walked_page` reads the rows with no copy off an index in
the sort's order, with printings (or, for a card's own sort, cards) held as the outer loop
by `CROSS JOIN`, and stops at the page. A copy changes what a row sorts by (its finish
prices it; date, location and the rest are only its), so the rows with a copy are found
from `collection`, sorted, and merged in by `UNION ALL`: their cost grows with the
collection. Shared-link card lists are never walked.

- **Each sort has an index**, in `db/schema.py`. A new sort on this endpoint needs one.
- **A price sort reads `printings.price_tcg` / `price_ck`**, what a printing with no copy
  is priced at. `refresh_printing_prices()` writes them, from `refresh_latest_prices()` and
  `PrintingRepository.upsert`; write `latest_prices` any other way and they are stale.
- **The `cards` indexes are on `+cmc`, `+type_line`, `+color_identity`** and only the walk
  writes the `+`. On the bare columns, `mv=3` took them and read the catalogue for an owned
  page.
- **The walk passes every non-match before the page.** A search on the attribute it is
  sorted by (`t:creature` sorted by type) has its matches in one stretch of that order.

## Friends' cards

`db/friends_cards.py` reads the viewer's copy file, attached as `friends`, beside the catalogue.
What friends see of the viewer is the same queries over temporary views of the viewer's own file
(`show_own`). Their `+(where)` keeps the planner off the index by status, onto the one by
printing. There "several free" is one statement along that index, and nothing runs in parts.
A broad search walks the index of its order, every part of the order in one direction; a narrow
one (at most `WALK_ABOVE` matching copies, or printings) starts from those and sorts. Keep the
`+h.owner`: without it the planner seeks by owner instead of by printing.
`holders_query`, what a card page or a builder asks about cards, starts from the cards asked about.

Two reads touch every copy: the printings an owner has two or more free of, and the finish and
language menus. Each runs in `PARTS` pieces at once, on connections of its own (`_apart`): the
first by stretches of printing id over the covering index by printing, the second by owner over
the primary key. "Several free" counts loose copies there, then asks decks and cubes only about
the pairs that have enough.
`tests/test_friends_cards.py` holds the plans.

## Friends' cards in the collection search

`include:friends` and `friend:<name>|any` run on the LEFT-JOIN template as the include-unowned
setting does, keeping to printings the person or a friend holds. All of it is a condition on the
printing (`services/friends_cards.py`, `CollectionSearch`), so the count, the walk and the cursor
need little of their own. It names the printings where the friends' matching copies are few
(at most `WALK_ABOVE`), so that the search starts from them, and tries each printing against the
copy file otherwise. A search limited to one friend (a `friend:<name>` every match must pass)
whose copies are more than that still starts from them where they are no more than the printings
the other words match (`fewer_than_matches`; the words about a copy are left out of that count):
their printings are named beside the clause, and the count and the page are neither walked nor
driven from the cards; that `EXISTS` carries a `+`, or SQLite 3.51 and later turns it into a join
and may try it last. It must name no copy alias (`c.`, `b.` …): that is what tells a clause
about the card from one about a copy. A `friend:` every match must pass needs no second
condition (`CompiledQuery.required_friends`). A search about copies (`binder:`, `status:` …)
lists no friend's card. The rows' `friends` labels are read after the page, for its printings
alone. From the first read of the copy file the request is one transaction: the materializer
writes while it runs. `tests/test_friends_search.py` holds the plans.

## Paging `/api/collection`: keyset cursor, not OFFSET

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

## Price and Card Kingdom link

Every list of cards this app renders carries the same three derived values — `ck_price`,
`tcg_price`, `ck_url` — and `mtg_collector/db/enrich.py` is the one definition of them.
They are **LEFT JOINs on the query that needs them, never a second pass**: a pass with `IN (...)` clauses sized by the result reaches
225,618 bound parameters on /api/collection against a `SQLITE_MAX_VARIABLE_NUMBER` of 250,000. Every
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
shows a
foil card at the nonfoil price.

`printing_id` is **not** unique in `mtgjson_printings`, so the `ck_url` join resolves to a
uuid first, the way `PackGenerator.get_ck_url()` does. That is what makes the collection
list, the deck page and the card detail page link one double-faced card to one product.
The query must alias `printings` as `p`, and `collection` as `c` when it uses
`COPY_IS_FOIL`.

## Binder browse (`/api/set-browse/:set_code`)

One set laid out as a binder page. `mtg_collector/db/set_browse.py` holds the query;
`set_browse_page` (`services/card_reads.py`) is a thin step over it, shared with the MCP tool. **One row per printing,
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

**A subquery run once per printing has the same trap**, and there `+` is the fix:
`WHERE c.printing_id = p.printing_id AND +c.status = 'owned'` keeps the status term off its
index, so copies are found by printing. Without it `/api/printings/by-oracle` took 2.1 s for
Forest's 881 printings. `tests/test_printings_scan.py` reads the plans.

**Prices key on the printing's `finishes`, not on a copy's `c.finish`** the way
/api/collection does: this view passes `PRINTING_IS_FOIL` to the shared enrichment, that
one passes `COPY_IS_FOIL` (see "Price and Card Kingdom link"). The pocket this view exists
to show you is the one you have *not* filled, and it has no copy to take a finish from; a
printing that exists in nonfoil is priced in nonfoil, a foil-only or etched-only one in
foil.

**Sections** are `base` | `extended` | `promo`, decided by `sets.base_set_size` and nothing
else (see `nightly.md`, "Set sizes"). With `base_set_size` NULL the set is one
contiguous run — everything non-promo is `base`, which is also every pre-2019 set's shape —
and `owned_base`/`total_base` are **null**, not 0/0, so the UI hides the bar.

**All three sections are on by default** (`DEFAULT_SECTIONS`): the meters count every
printing in the set, so a section withheld from the default makes the header disagree with
the grid beneath it by exactly the hidden rows. The `/sets/:set_code` page asks for all three and narrows in its
search box (`section:promo`); the endpoint keeps `sections`, `filter` and `q` for its other
callers.

**Completion counts are computed before `q`, `filter` and `sections`**, so the header meters
do not move when the view is filtered — including when a section is dismissed. They measure
the set, not the view. Both count printings, never copies.

`limit` defaults to 250 and caps at `COLLECTION_LIMIT_MAX`; a bad `limit`, `sort`, `order`,
`filter` or `sections` is a 400 via `PageParamError`, never a silent clamp or fallback.
