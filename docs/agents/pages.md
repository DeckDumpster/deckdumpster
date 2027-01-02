# Pages

## Web routes (the server and the route table)

**The only listener is an ASGI app** (`mtg_collector/asgi_app.py`: FastAPI, served by uvicorn).
`run()` in `mtg_collector/cli/crack_pack_server.py` (`mtg crack-pack-server`) builds it and binds it
on the primary port (TLS when `--https`) and the optional `MTGC_HTTP_PORT` one. Its tenant
middleware resolves a `TenantId` — in single-tenant mode always the one configured tenant — and
binds it in a contextvar; `TenantId` can only be minted by a resolver, and a route's connection
(`native_reply.tenant_opener`) raises outside a request. Routes are in `mtg_collector/routes/`, a
module a family: plain functions of `(get_conn, ...)` returning a `Json`, and `create_router`,
which reads the request and calls them. Query strings are read with `parse_qs`, so a bad parameter
is a 400 with an error body, not FastAPI's 422. SSE is used for long-running ingest processing.
FastAPI's `/docs`, `/redoc` and `/openapi.json` are off.

**HTML pages are dispatched from a table.**
`mtg_collector/cli/page_routes.py` holds `PAGE_ROUTES`, and `mtg_collector/routes/pages.py` serves
every page through `match_page_route`, so the table *is* the routing rather than a description of it.
Its router is included last: it also serves `/static/*` and answers 404 to any path left over.
API endpoints are not in the table — nobody navigates to one, and their parsing has no shape there.

Adding a page means adding a `PageRoute`, and that is deliberately the only way:
`tests/ui/test_nav_reachability.py` reads the same tuple and demands a **visible** anchor
on the rendered homepage for every non-parametrized route, at a standard *and* a narrow
viewport. Default-deny — a new page with no nav link fails the suite. Deliberate
exceptions live in that file's `NAV_EXEMPT`, each with the reason it is a decision (deep
links, legacy aliases, contextual help). Do not add a second list of routes anywhere. The check reads
the rendered DOM, never the HTML source, and at two widths: what this UI renders is
viewport-conditional in places, so a link present in the markup is not yet a link
a user can reach.

## Container totals

Every `total_value` of a deck, cube, binder, box, deck group and `CollectionRepository.stats` is
`value_sql` (`mtg_collector/db/value.py`): the price Collection's Price column shows, in each
copy's finish, over owned and ordered copies. Never `purchase_price`. A cube's copies are its
own and its packs'.

## Commander deck categories and refusals

`services/deck_builder.py` holds both. A card of a commander deck is in one template category:
the first in template order of those it is filed under (`sub_plans` entries, by copy id in
`cards` or card in `oracle_ids`), else `RoleClassifier`'s. `_check_new_card` is the one
second-copy, colour and hundred-card rule; a `CardRefused` carries `refusal.kind` and its
facts to both the route (409) and the tool. `create_deck` puts the commander on the plan in the
commander zone, and `materialize_deck` holds a copy of it whether or not the plan names it. It is
never counted in a category or in a planned deck's audit, and a plan naming only the commander is
no plan (`DeckRepository.has_plan`). A card is held only through a `deck_cards` row
naming a copy.

## Index pages and lists of containers

`/decks`, `/cubes`, `/binders`, `/boxes`, `/batches`, `/sets` and `/orders` are one page,
`static/lists.html` with `lists.js`, built on the shared page parts and `card-table.js`; the path says
the kind. A kind is one entry of `KINDS`: rows, columns, groups, sorts, search terms, tile, header
actions and new form. The search box is the only filter. `q`, `sort`, `sort_dir` (written only when the sort is reversed), `view` and `group` are kept in the URL (defaults left out, read first) and per kind in localStorage (the fallback); the cube page does the same with its own `cube*` keys. `tests/test_lists_page.py` walks it. A deck that is not constructed marks its row (a bar and the name's colour) and has no State column; the header's key counts the states that have a deck, each a search. A list never repeats a row's mark in a column. A column marked `fit` in `card-table.js` (Type, a deck's name, Location) is measured by `DD.ctable.measure` over the whole list, and the name takes the remaining `1fr`.
On `/decks` a cube's packs and a deck group are each a folder: a row under "Cubes and groups" whose chevron
opens its decks in place and whose name leads to the cube or group (`folders()` in `lists.js`); in the grid, one tile.
A deck group's page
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

## Binder and box pages

`/binders/:id` and `/boxes/:id` are one page, `static/container-page.js`, on the design system and
built from the shared page and card parts, with its own layout in `container-page.css` (tokens only).
It owns the header, the search (the only filter, applied in the page), the views (Compact, List, Grid),
group and sort, selecting, the move (which warns when a copy leaves a deck), Add cards, Edit, Delete
and what the card modal says of the place. `binder.js` and `box.js` pass what differs: the form, the headed facts, and the
binder's Pages view (its default: pockets, empty ones fillable, copies in no pocket after), Page and
slot sort, and page/slot fields in the card modal. View, sort and group are remembered per kind; cards
a row is the one count every list shares. A refusal is said in a toast and nowhere else.

## Binder writes

The binder tools and the `/api/binders` routes share `BinderRepository`, which holds their rules:
a binder has a name, and `add_cards` / `remove_cards` / `move_cards` change every copy named or
none. `move_binder_copies` moves only copies already in a binder, so it never changes a deck; the
page's "Move to Binder" (`/cards/move`) also takes a copy off its deck.
A copy's position is `collection.binder_page` / `binder_slot` (both NULL when unsaid), set by
`set_position` (`PUT /api/binders/<id>/cards/<copy_id>`, `set_binder_position`) against the
binder's own `slots_per_page`. The `collection_position_follows_binder` trigger clears it when
`binder_id` changes, so a new writer of that column needs no code of its own.

## Card image display

Card images come from the Scryfall CDN via `printings.image_uri`. The `image_display` setting (`crop` or `contain`) controls how the image is fitted.

## Card detail page

`/card/:set/:cn` (e.g. `/card/lci/150`), and `/card/<name>`: `card_detail.html` and `card-detail.js`, built on the shared page and card parts. One printing is in view (image, Buy and Sell, price history): the one the link names, or for a name the one held most, else the cheapest. Tapping another replaces the address. It reads `GET /api/card/page` (`db/card_page.py`): every printing with its price, the copies under each, and the cubes that call for the card. With `friends=1` it also says which friends have the card (`services/friends_cards.py`, `holders`), worded by `DD.card.friendsLine` and `friendsSection` (`card-parts.js`). The price chart there and in the card modal draws the finishes of your copies of that printing from the stores in the `price_sources` setting, every finish if you have no copy; **All prices** draws the rest (`drawHistory` in `card-parts.js`). `tests/test_card_page.py` walks it.

## Unified deck page

`/decks/:id` serves `deck.html` with `deck.js`, built on the shared page and card parts: Cards (Compact, List, Grid; the search box is the only filter) and Stats tabs, the commander header, edit mode, the card modal with Move to, expected-list import and completeness, Bling and Release. **Play this deck** (a button beside Edit, first in ⋯ on a phone) and the `play_deck` tool both read `play_deck` (`services/deck_text.py`), through `GET /api/decks/:id/play`: the deck as a text list and the link to the table at `MTGC_TABLE_URL`, none when that is unset or the list is empty. The link ends in `&format=<format>` when the deck has a format, then `&half=1` for a half-deck, one shuffled together with another before it is played (`is_half`: format `jumpstart`, or a Beginner Box precon; the number of cards does not count). The table's own page reads the same lists from `GET /api/play/decks` (`docs/agents/accounts.md`). **Copy list** and **Download CSV** (in ⋯, absent for an empty deck) take `list` and `csv` from the same read; **Import expected list…** reads either back (`parse_expected_list` in `importers/decklist.py`: zone headings, or CSV with a `Zone` column), pasted or from the file. Its release and legality reads are `POST /api/decks/:id/release` and `GET /api/decks/:id/validate`. `tests/test_deck_status_filter.py` walks it. The deck list links to `/decks/:id`, and its ⋯ starts a Commander deck.

`/deck-builder` (start a Commander deck from a commander you own) and `/deck-builder/:id` (plan it) serve `builder.html` with `builder.js`, built on the shared page parts. It reads the deck whole from `GET /api/deck-builder/:id/build` (`DeckBuilderService.build_view`: each line's standing, its free copies and the printings its plan names, the template's counts and the free copies for a gap) and again after every change. The commander and every line but a basic land carry `friends` (`holders`), said under the line's name and in the header, and the card opened there lists them; they change none of the deck's numbers. The header's Assign opens the review sheet: a constructed deck takes the chosen copies, any other is built (`materialize`, `leave` naming the copies not to take). `tests/test_deck_status_filter.py` walks it; `testenv shots` fills its captures from `scripts/shots_builder.py`.

## Saved drafts

`/draft#…` is `draft.html`: a finished draft from the virtual table, to save as decks. The draft is the link's base64url JSON ("The draft, to deckdumpster" in DeckDumpster/remote-magic `docs/drafting.md`). The page's first script puts it in `sessionStorage` and clears the address. It opens without a sign-in (`accounts.md`) and then shows only what the link holds. Signed in, it reads `POST /api/drafts/preview`, which writes nothing, saves with `POST /api/drafts` and goes to the draft's pull list; `services/drafts.py` checks the whole draft for both. Each player's deck is a `ready` deck of planned cards in one deck group, so no copy is assigned, moved or released. Saving again adds the decks not there yet; one that differs is replaced, and a deleted one brought back, only by the seat named in `replace` or `restore`. `drafts` and `draft_players` keep the record by id (`DraftRepository`). A draft's deck is not built from the collection and its cards are not added to it (`DeckRepository.materialize_deck`, `assign_copies`, `acquire_expected_cards` refuse), and it is not in `GET /api/play/decks`. **Delete this draft…**, on its group page and its decks' pages, removes its decks, group and record. `MTGC_DRAFTS=off` hides the page and refuses the saving. `tests/test_drafts.py` and `tests/test_draft_page.py` walk it.

`/drafts/:id` is `pull.html`: a saved draft's pull list, linked from its group page and its decks' pages. It reads `GET /api/drafts/:id/pull` and ticks with `POST` to the same address; `services/pull_list.py` serves both and the `get_pull_list` and `tick_pull_list` tools. The view is in the address (`back`, `seat`, `left_out`, `sort=name`); the ticks are in `draft_ticks`, the only thing it writes. A card draft's line is a card, over every deck, in the order the cube is kept (`cubes.card_order`, `order` to callers, set from the cube page's ⋯); a pack draft's is a pack. A tick is a count of a seat's copies, so a line asking for more than was ticked is unticked. `tests/test_pull_list.py` and `tests/test_pull_page.py` walk it.

## Cube page

`/cubes/:id` serves `cube.html` with `cube.js`, built on the shared page and card parts: Compact (colour columns, the default), List and Grid, with Packs and History. The search box is the only filter (`is:missing|ordered|other|held|extra`, `c:`, words); a legend count writes its `is:` term. The jump strip of groups shows in every view (in Compact only while it is one column). Choosing the chosen sort again in ⇅ reverses it (`localStorage` `cubeDir`). A line under the completion bar puts every free copy to its best use (`planSwaps`: missing, then on order, then another printing), through the review sheet and one `swap`; the card modal has a row for each place in a line, with Release, and Assign or Swap in on each free copy that would better it. Every such write is a `swap`, and its toast's Undo is the same swap turned round. The button pressed in the modal turns a ring and its row dims (`.working`) until the cube has been read again; the toast comes as soon as the write is taken. A copy released since the page was opened has Put back on its row. Copies past a line's quantity are extra: its row reads 3/2 and "1 extra", the header counts them, and the bar does not; a card with no line is under "Not part of this cube". A line held only in another printing opens its card modal on that printing. The modal reads nothing of the card when it opens: the page's read (`cube_page` in `routes/cubes.py`) carries `printings`, `card_detail` and your `copies` of every printing a line shows or you have; the /mcp cube tools do not. The modal always changes the line's quantity and printing; on the list, editing is a mode, and in it a desktop's Compact is drawn as the List. `tests/test_cube_page.py` walks it.

## Friends

`/friends` is `friends.html` with `friends.js` (People) and `friends-cards.js` (Cards, the first
tab once anyone's cards may be seen; `?see=mine` is "See what friends see"); `/invite/:token` is `invite.html`
(`accounts.md`, Friends and sharing). While the site shares, the server writes
`data-friends` (the requests waiting) on the page's `.site`; without it no Friends link shows. A switch is `.switch` with
`role="switch"`; a waiting mark is `.dot`.

## Shared helpers

`static/shared.js` holds `formatPrice`, `esc`, `parseJsonField` and `emptyState` (the one empty state,
styled in `components.css`; `tests/test_empty_state.py`).

## Card entry

`static/card-entry.js` (with `card-entry.css`) is the one field that takes a card by name:
`cardEntry(input, {search, onPick})` owns the dropdown, its keys and its mouse pick. A page
passes the search (Collection's query suggestions, `searchPrintings`, or its own rows) and
writes no dropdown of its own; `tests/test_card_entry_pages.py` fails a page that does.

## Adding a copy by hand

`static/shared-add-copy.js` is the one add control: finish (from the printing's `finishes`,
preselected only when there is one), condition and quantity, posted to `POST /api/collection`.
It comes as a form (the cube page's name box) and as the tile's finish pips plus a stepper per
finish in the card modal (`finishPlace`), for a page that shows cards you may not own. Everywhere
else a copy is added from the card modal or the card page (`add` in `copy-actions.js`). The set page and
Boosters add by pip: they draw the card parts' binder tile, open the card modal and send through
`createCopyQueue` in `shared-add-copy.js` (optimistic add, rollback);
the Boosters page gets each card's `owned` per finish from `db/browse_cards.py`
(`/api/generate` and `/api/sheets`, each card with `owned` and its total `owned_qty`). The endpoint and the /mcp
`add_copy` tool share one finish rule, `routes/collection.py::offered_finish`.

## Rarity borders

A card's rarity frame is `components.css`'s `.frame.fr-<rarity>`, coloured by the `--frame-*` tokens.

## Design tokens

A page is written in `static/tokens.css`'s variables and loads `static/theme.js` in
`<head>` before it (dark by default; `ddTheme.set('dark'|'light'|'system')`). A page that loads
`tokens.css` comes under the lint for literal colours, type sizes and radii, as does everything it
loads (`tests/design_lint.py`, run by `tests/test_design_lint.py`). `/static/tokens.html` shows the tokens in both themes.

## Shared page parts

A page takes its parts from `static/components.css` and `static/components.js`, shown at
`/static/components.html`. Its site header is an empty `<div class="site" data-current="/decks">`;
the links are written only in `components.js`, and `tests/test_page_header.py` accepts exactly one. `data-bare` draws the logo alone (the first-login page, `/welcome`; who is sent there is in `accounts.md`). No page has a breadcrumb: the bar marks the section, and names it beside the logo where the links are behind ☰. The bar's search (its button, or `/`) goes to `/collection?q=`; a page whose own box searches the collection marks it `data-site-search`. Every page of one deck draws its name with `DD.deckTitle`. `DD.pageHeader` (actions given once; ⋯ takes the buttons on a
phone), `DD.menu` (popover, sheet on a phone), `DD.sheet`, `DD.toast` (3 s; 8 s and a ✕ with an Undo or Try again, which up to three keep together), `DD.stepper`,
`DD.progress`, and `DD.review`, the sheet for an action that moves many copies at once (`DD.reviewAssign` words it for assigning free copies). A card's image shows its finish by one rule set, `.foil-fx` and `.etched-fx` in `components.css`: `DD.frame` draws it, and an image outside a frame goes through `DD.finished(img, DD.finishOf(card))`. A row that groups copies shows a finish only when they all share it (`DD.sharedFinish`); the card page and the modal show the copy in view's. A list row is `.listrow`: a name, what is said of it, an optional last cell. Hover styles go inside `@media (hover: hover)`.

## Shared card parts

**The card modal is one, `DD.card.modal` in `static/card-modal.js`**: it does everything about the card and its copies (Buy, Sell, wishlist, adding, the copies of every printing in one table, the price chart), and a page passes its `place`: the title, rows, controls and moves that say what the card is there. Its head comment is the contract. Every page opens it; a page never draws a modal, a copy row or a copy action of its own. With no `place` (the collection) it is the card and your copies. What can be done to one copy is `copy-actions.js`, on the card page too; it asks in a sheet, never in a browser dialog. A page's card rows carry their rules (`with_rules` in `db/card_rules.py`), so the modal opens on all the card says.

A page lists cards with these, after `components.js`: `static/card-parts.js` (grid
and binder tiles, the cards-a-row control), `card-table.js` (the one table of cards, its List
view) and `card-columns.js` (Compact). A page calls the modal at once with the row it has, and never awaits a read first. The modal dims the page at once and shows the card only when its copies and wishlist entry are read, so nothing in it moves afterwards; a failed read says why, with Try again. A free copy's place on a deck's or cube's line is `DD.card.placeFor`. Each file's head comment states the row shape it takes and what
the page supplies; `/static/components.html` shows them. A count of a card above one is `DD.count(n)`
over its art, on a tile and on a list row (`card-table.js` draws it from the row's `qty`); a page
writes no count badge of its own.
A page turns a copy from the server into the modal's copy with `DD.card.copyOf` and draws a
printing's rows with `DD.card.copyRows` (oldest landed first, on order last): Cond., Landed, Status, Location,
with no id and no finish column (a foil copy has ✦). Selecting a row opens `DD.card.copyPanel` in the left
column under the set line, or under the row on a phone; there is no second sheet, and ✕ or Escape clears it.
Landed and From come from `CollectionRepository.origin_of`; From is a line of the panel.
A list names, types and costs a card with `DD.listName`, `DD.listType`, `DD.listCost`, `DD.nameEnd` and
`DD.cardName` (`components.js`), by its layout. One that turns (`DD.turns`: `DD.TWO_FACED`, the layouts `is:dfc`
finds, and `flip`) is its front face's and marked; an art card's type is "Art card"; an `adventure` (omens
too) or `prepare` card is its own, with the spell's name muted after it; a split card is said whole, a type
both halves share once. The card page and the sheet draw the rules with `DD.card.rulesText`: a second spell, or
each half of a split card, is a panel, from the `faces` that `card_rules.py` returns for those layouts.
So an endpoint that feeds a list returns `layout`, and its page loads `mana.min.css`.
A card not simply held is marked by its row's class, `st-ordered`, `st-other`, `st-missing` or
`st-extra` (`.trow` and `.crow`): name colour and left bar, drawn once in `components.css`. A page
writes no standing colour and puts no standing badge under a name.

## Price formatting

Use `DD.money(value)` from `components.js`, or `formatPrice(value)` in a script that loads
`shared.js`, for any USD display: `"$3,667.51"` (thousands separators, two decimals). Never write
another price formatter. The four-decimal recognition-cost label in `review.js` is the only
deliberate exception.
