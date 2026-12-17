# Deckdumpster: product brief

## Purpose

DeckDumpster is the UI over an API- and MCP-first toolkit for managing a large physical collection of Magic: The Gathering cards. Users, and their agents, manage their cards by adding and removing them using tools that have physical analogues: looking through sets, taking pictures of cards, and even adding them individually while browsing cards they don't own. It includes tools for organizing those cards, for example into decks or cubes, that adapt easily to different physical organization methods they may employ. It helps users understand the value of that collection and its parts. Uniformity across similarly-intentioned pages is important so that users know exactly what to expect even on a new page. Because there is inherently drift between what happens to a physical collection and a digital one, the site always tries to make it easy to reconcile those differences: a card is lost and then found, some cards are ordered but still in the mail, or a card is in a binder instead of a box. The site is human-scale for one user and horizontal across users.

## The seven promises

Each is a sentence of the purpose, stated so a change can be judged against it.

1. **Toolkit first.** Anything a person can do on a page, their agent can do through a tool. A page sits over a tool; it is not the only way in.
2. **Adding and removing have physical analogues.** Looking through a set, photographing cards, and adding one card while browsing cards you don't own.
3. **Organizing follows the physical collection.** Decks, cubes, binders and boxes, however the person stores them.
4. **Value.** The value of the collection and of each of its parts.
5. **Uniformity.** Pages with the same intent behave the same.
6. **Reconciliation.** Wherever a copy is shown, its state and location are shown, and can be corrected in place.
7. **Human-scale and horizontal.** Sized for one person's collection; many people, each with their own, nothing shared between them.

## Surfaces

- **MCP server, 33 tools** (`mtg_collector/mcp_server.py`), each working on the caller's own collection.
- **MCP tools, adding** (`mtg_collector/mcp_server.py`): `add_copy`. Missing: photo ingest, import, order import.
- **MCP tools, removing** (`mtg_collector/mcp_server.py`): none. Missing: no delete or dispose tool; only `set_copy_status`.
- **MCP tools, reconciling** (`mtg_collector/mcp_server.py`): `set_copy_status`, `get_card`, `collection_summary`. Missing: orders, receive, history.
- **MCP tools, decks and groups** (`mtg_collector/mcp_server.py`): 14 tools: create, update, lines, swap, release, validate, groups.
- **MCP tools, cubes** (`mtg_collector/mcp_server.py`): 12 tools: lists, packs, build, hold and release copies.
- **MCP tools, binders and boxes** (`mtg_collector/mcp_server.py`): none. Missing: no binder tool; no box exists at all.
- **MCP tools, value** (`mtg_collector/mcp_server.py`): `get_card`, `get_cards` (price per printing). Missing: no total for a collection, deck, binder or cube.
- **MCP tools, search** (`mtg_collector/mcp_server.py`): `search_cards`, `query_help`, `get_cards`.
- **mtg-cube** adds a read-only `check_cube` MCP tool and the `mtg-set-cube` command (plan a cube, produce a buy list, record an order, receive it), which calls the tools above. (`mtg_collector/mcp_server.py`)
- **HTTP API.** The same sign-in as the MCP server. It covers everything the pages do, including what the MCP tools lack: photo ingest, imports, orders, binders, sealed, wishlist, value history. (`mtg_collector/mcp_server.py`)
- **The CLI is not a surface.** The code is still in the repository and the server lives beside it; a change is not judged by what it does for the CLI. (`mtg_collector/mcp_server.py`)
- All page files are under `mtg_collector/static/`; the page table is `mtg_collector/cli/page_routes.py`.
- **Home** (`mtg_collector/static/index.html`, `/`): menu. MCP tool under it: n/a.
- **Collection** (`mtg_collector/static/collection.html`, `/collection`): search every copy, copy modal, wishlist panel. MCP tool under it: partly: search, add, status.
- **Card detail** (`mtg_collector/static/card_detail.html`, `/card/fdn/1`): one printing: copies, add, dispose, move, history. MCP tool under it: partly.
- **Sets, Set browse** (`mtg_collector/static/sets.html`, `mtg_collector/static/set_browse.html`, `/sets`, `/sets/fdn`): completion; one set as a binder page, tap to add or remove. MCP tool under it: add only.
- **Set value** (`mtg_collector/static/set_value.html`, `/set-value`): value spread across sets. MCP tool under it: none.
- **Decks, Deck, Deck builder, Deck group** (`mtg_collector/static/decks.html`, `mtg_collector/static/deck_builder.html`, `mtg_collector/static/deck_group.html`, `/decks`, `/decks/1`, `/deck-builder`, `/deck-groups/1`): deck lists and building. MCP tool under it: yes.
- **Cubes, Cube** (`mtg_collector/static/cubes.html`, `mtg_collector/static/cube.html`, `/cubes`, `/cubes/1`): cube lists, packs, buy list. MCP tool under it: yes.
- **Binders** (`mtg_collector/static/binders.html`, `/binders`): binder list with detail in place. MCP tool under it: none.
- **Sealed** (`mtg_collector/static/sealed.html`, `/sealed`): sealed products, open a pack. MCP tool under it: none.
- **Orders, Order detail** (`mtg_collector/static/orders.html`, `mtg_collector/static/order_detail.html`, `/orders`, `/orders/1`): orders and receiving. MCP tool under it: none.
- **Upload, Recent, Disambiguate, Corner ingest** (`mtg_collector/static/upload.html`, `mtg_collector/static/recent.html`, `mtg_collector/static/disambiguate.html`, `mtg_collector/static/ingest_corners.html`, `/upload`, `/recent`, `/disambiguate`, `/ingest-corners`): photo ingest. MCP tool under it: none.
- **Manual ID ingest, Order ingest, CSV import, Batches** (`mtg_collector/static/ingest_ids.html`, `mtg_collector/static/ingest_order.html`, `mtg_collector/static/import_csv.html`, `mtg_collector/static/batches.html`, `mtg_collector/static/batch_detail.html`, `/ingestor-ids`, `/ingestor-order`, `/import-csv`, `/batches`, `/batches/1`): typed and bulk ingest. MCP tool under it: none.
- **Crack-a-pack, Explore sheets** (`mtg_collector/static/crack_pack.html`, `mtg_collector/static/explore_sheets.html`, `/crack`, `/sheets`): virtual boosters and booster structure. MCP tool under it: none.
- **Search help** (`mtg_collector/static/search-help.html`, `/search-help`): query syntax. MCP tool under it: yes (`query_help`).
- Tools with no page over them: `validate_deck`, `swap_deck_copy`, `collection_summary`, `check_cube`, the `mtg-set-cube` commands. The wishlist has no page of its own. (`mtg_collector/mcp_server.py`)
- The similarly-intentioned pages that promise 5 binds. (`mtg_collector/cli/page_routes.py`)
- **Page family, list of containers** (`mtg_collector/cli/page_routes.py`): Decks, Cubes, Binders, Deck group. Promise 5 binds the pages of one family.
- **Page family, one container** (`mtg_collector/cli/page_routes.py`): Deck, Cube, binder detail. Promise 5 binds the pages of one family.
- **Page family, list of my copies** (`mtg_collector/cli/page_routes.py`): Collection, Sealed, binder detail. Promise 5 binds the pages of one family.
- **Page family, one thing** (`mtg_collector/cli/page_routes.py`): Card detail, Order detail, Batch detail. Promise 5 binds the pages of one family.
- **Page family, add cards** (`mtg_collector/cli/page_routes.py`): Collection add, Set browse, Card detail, Manual ID, Upload and Recent, CSV import, Order ingest. Promise 5 binds the pages of one family.
- **Page family, browse cards i may not own** (`mtg_collector/cli/page_routes.py`): Set browse, Collection (unowned search), Crack-a-pack, Explore sheets. Promise 5 binds the pages of one family.

## Conventions

- **Tool under every page.** A page's reads and writes go through an API call an agent can also make, and a new capability ships with its MCP tool. example: `mtg_collector/static/deck_builder.html` code: `mtg_collector/mcp_server.py`
- **State and location wherever a copy appears.** Any page or tool that shows one of your copies shows its status and where it is (deck, cube, binder, box, order), and lets you correct either in place. example: `mtg_collector/static/card-detail.js` code: `mtg_collector/routes/collection.py`
- **Add from any browse page.** A page that shows cards you may not own shows whether you own each one and offers to add it. example: `mtg_collector/static/set_browse.html` code: `mtg_collector/static/shared-card-tile.js`
- **Siblings behave alike.** Pages in one family share columns, sort and filter controls, the card-entry field, the empty state and the phone layout. A difference is a departure and is recorded. example: `mtg_collector/static/decks.html` code: `mtg_collector/static/list-page.css`
- **Value of a part.** A container shows its total value in its list row and on its own page. example: `mtg_collector/static/binders.html` code: `mtg_collector/db/models.py`
- **Card list, card modal, card cells and tiles.** One shared implementation of each (`mtg_collector/static/card-list-view.js`, `mtg_collector/static/shared-card-modal.js`, `mtg_collector/static/shared-card-tile.js`, `mtg_collector/static/shared-card-table.js`); a page builds none of its own. example: `mtg_collector/static/deck_builder.html` code: `mtg_collector/static/card-list-view.js`
- **Card entry.** One shared name-entry field with one dropdown, taking the search to use as an argument. No shared field exists yet (departure 13); the example is the reference behaviour. example: `mtg_collector/static/collection.html` code: `mtg_collector/static/shared.js`
- **Page header.** Every page opens with the shared `.site-header`. example: `mtg_collector/static/decks.html` code: `mtg_collector/static/site-header.css`
- **Prices.** Shown through the shared formatter in `mtg_collector/static/shared.js`. example: `mtg_collector/static/binders.html` code: `mtg_collector/static/shared.js`
- **Pages are table-driven.** A page exists only as a `PageRoute`, with a visible link from Home. example: `mtg_collector/static/index.html` code: `mtg_collector/cli/page_routes.py`

## How to run it

- `uv sync`, then `uv run mtg setup --demo --from-fixture tests/fixtures/test-data.sqlite`, then `uv run mtg crack-pack-server`: the site at http://localhost:8080 over demo data (`README.md`, Getting started). Always `uv`, never `pip` or `make` (`CLAUDE.md`).
- From a branch: `testenv shots deckdumpster <path>...` serves the site over fixture data and writes an image per path.

## Known departures

- 1. Promise 1, toolkit first: No MCP tool for binders, orders and receiving, wishlist, sealed, imports, photo ingest, dispose or delete, or any value total. Fifteen pages have no tool under them. (sp-911r1e)
- 2. Promise 1, toolkit first: The repository's own agent scripts call the HTTP API on a LAN address with no sign-in, not the MCP server. (sp-911r1e)
- 3. Promise 2, adding and removing: Photo ingest has no agent entry point. (sp-911r1e)
- 4. Promise 2, adding and removing: Crack-a-pack and Explore sheets show neither ownership nor an add; the cube page's name box adds a list line, not a copy. (sp-911r1e)
- 5. Promise 2, adding and removing: The add forms disagree on finish: Collection takes the row's finish, Card detail always takes the printing's first finish, Set browse lets you pick finish and condition. (sp-911r1e)
- 6. Promise 3, organizing follows the physical collection: There is no box. Location is free text on a deck or binder; a cube has none. (sp-911r1e)
- 7. Promise 3, organizing follows the physical collection: A copy has no position inside a binder. (sp-911r1e)
- 8. Promise 3, organizing follows the physical collection: No tool moves a copy between binders. (sp-911r1e)
- 9. Promise 4, value: No total for a single deck or a single cube, on its page or in the Decks and Cubes lists. Binders and deck groups do show one. (sp-911r1e)
- 10. Promise 4, value: No tool returns a total for anything. (sp-911r1e)
- 11. Promise 5, uniformity: Lists of containers differ: Decks is a sortable table with no value, Cubes a table with no sort and no value, Binders a grid of cards with value and no sort. (sp-911r1e)
- 12. Promise 5, uniformity: Binder detail is a panel inside the list page with no route of its own, no price and no sort; decks and cubes have their own pages on the shared card list. (sp-911r1e)
- 13. Promise 5, uniformity: Card entry is written five ways (Collection, Cube, Order detail and Recent, Manual ID, Binders). (sp-911r1e)
- 14. Promise 5, uniformity: Empty states differ in wording and markup from page to page. (sp-911r1e)
- 15. Promise 5, uniformity: Seven pages have no phone layout rules: Binders, Set browse, Set value, Recent, Upload, Explore sheets, and the unserved process page. (sp-911r1e)
- 16. Promise 5, uniformity: Orders and Sets are reachable only from Home, not from the header. (sp-911r1e)
- 17. Promise 5, uniformity: The cube page has status filters (short, to buy, held); the deck page has none. (sp-911r1e)
- 18. Promise 6, reconciliation: A copy held by a cube is not shown as held on Collection or Card detail, and Collection has no filter for it. (sp-911r1e)
- 19. Promise 6, reconciliation: Collection's table and the binder table do not show where a copy is; only the copy modal does. (sp-911r1e)
- 20. Promise 6, reconciliation: An order's shipping status and expected delivery are stored and never shown. (sp-911r1e)
- 21. Promise 6, reconciliation: Copies that `mtg-set-cube` marks as ordered get no order, so they never appear on the Orders page. (sp-911r1e)
- 22. Promise 6, reconciliation: Sold, traded and gifted cannot be undone on any page; "removed" cannot be reached or fixed on any page. Only the MCP tool can, and it skips the page's own rules for which changes are allowed. (sp-911r1e)
- 23. Promise 6, reconciliation: Disposing of a copy on a page does not check whether a deck or cube holds it; the tool refuses in that case. (sp-911r1e)
- 24. Promise 6, reconciliation: "In a binder instead of a box" cannot be recorded: see 6. (sp-911r1e)
- 25. Carried from the first draft: The cube page beside the deck page: a capture confirming they match has not been made. (sp-911r1e)
- 26. Promise 5, uniformity: The cube page (#823) has its own header controls, one labelled sticky toolbar, a Columns view and a phone layout of one colour at a time; the deck page, binder detail and box detail keep the shared card list. (sp-gy3v39)

## Rulings

- 2026-12-04, Ryan, on the cube page: "there are multiple existing UXs for listing cards and this builder just ignored them". Applies to every page that lists cards: use the existing one.
- 2026-12-04, Ryan: "i think the cube list should look and feel like the deck page, with the caveat that certain things will scale poorly and those are the things that need care".
- 2026-12-05, Ryan: "this feels like more evidence that we need a steward". A page that departs from this brief is recorded above, not shipped silently.
- 2026-12-05, statute `law-no-data-lives-in-code`: "In every dumpster, the dataset is the product and no data lives in code."
- 2026-12-06, Ryan: "the CLI is unused--it can't be used because the service is hosted. however, the mtg-cube repo has mcp and api tools that effectively replace the cli".
- 2026-12-06, Ryan, on the first draft's purpose: "This is not how a person who cares about the product would describe Deckdumpster." The purpose above is his.
- 2026-12-06, Ryan, approving this brief: "yes, this new brief is good. approved. take your defaults on all 3 decisions." The three: Crack-a-pack and Explore sheets belong, as browse pages bound by "add from any browse page"; a box is modelled, as a container like a binder ("seems reasonable as a tool even if someone opts not to use it"); the work is ordered reconciliation first (18 to 23), then the missing tools (1), then uniformity.
- 2026-12-14: "i filed the fucking issue and approved it. anything that prevented it from becoming beads on your end is a defect. file the fucking beads" overrules the steward's return of the draft 'Deck page and binder and box detail take the cube page's labelled toolbar controls and its columns view' on sp-gqfdbh

## Facts a builder needs

- **Data.** One database file per person; a shared file for the card catalogue and prices. Nothing is shared between people.
- **A copy** is one row with a status (owned, ordered, listed, sold, removed, traded, gifted, lost), and may belong to one deck or one cube, one binder and one order.
- **Prices** come from MTGJSON (Card Kingdom and TCGplayer) and TCGCSV for sealed, refreshed daily by timers, with each person's collection value history recorded after.
- **Scale.** Collection pages show 250 rows, at most 1,000; an index is tuned for about 121,000 owned copies.
- **How to see it from a branch.** `testenv shots deckdumpster <path>...` serves the site over fixture data and writes an image per path. There is no second way.

