# API gaps found while building the design mockups

The redesigned pages need these from the API (the MCP tools and the `/api` routes behind the pages).
The mocks get around each gap, as noted; the real pages cannot. When the design is approved, these
are filed with the epic, one issue per gap or a few grouped by tool.

| # | Gap | Page | Workaround in the mock | Found |
|---|---|---|---|---|
| 1 | `get_card` and `search_cards` do not return `flavor_text`, though the database stores it | card page, card sheet | `data/flavor-rows.sh` fetches it from Scryfall's `/cards/collection` | 2026-12-14 |
| 2 | `search_cards` gives no per-place counts for a row whose copies sit in more than one place (`location.kind: mixed`) | collection | the Location cell says "Mixed · N places" without saying which | 2026-12-14 |
| 3 | No `frame:` search term, so a card's frame cannot be a search link; `is:inverted` and exact quoted names (`"Name"`) are unconfirmed | card sheet search links | frame is not linked; the mock parser accepts `is:inverted` and quoted names | 2026-12-14 |
| 4 | `get_deck` lists each line's `copy_ids` but not each copy's condition, finish or status | deck page card sheet ("Your copies") | the copies show `—` for condition; the real sheet would call `get_card` per printing | 2026-12-14 |
| 5 | `get_deck` and `list_decks` return `commander_printing_id: null` for every commander deck, e.g. Hosts of Mordor, whose commander Sauron is in the list. Either the commander is never recorded, or it is not returned | deck page header, decks index | the header offers "Set commander" from the deck's own legendary creatures | 2026-12-14 |
| 6 | `list_decks` gives a deck's group by name only (`deck_group`), not `deck_group_id`, so a page cannot link to the group without matching names | decks index, deck group page | the mock joins on the name | 2026-12-15 |
| 7 | `list_cubes` does not return held, on-order and to-buy totals; the live cubes page fetches every cube in full to sum them | cubes index | `data/indexes.json` carries totals summed from `get_cube` | 2026-12-15 |
| 8 | No server-side search over decks, cubes, binders or boxes; the index pages' search filters the list already loaded | index pages | client-side filter; fine at 89 decks | 2026-12-15 |
