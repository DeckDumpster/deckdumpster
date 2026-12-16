# API gaps found while building the design mockups

The redesigned pages need these from the API (the MCP tools and the `/api` routes behind the pages).
The mocks get around each gap, as noted; the real pages cannot. When the design is approved, these
are filed with the epic, one issue per gap or a few grouped by tool.

| # | Gap | Page | Workaround in the mock | Found |
|---|---|---|---|---|
| 1 | `get_card` and `search_cards` do not return `flavor_text`, though the database stores it | card page, card sheet | `data/flavor-rows.sh` fetches it from Scryfall's `/cards/collection` | 2026-12-14 |
| 2 | `search_cards` gives no per-place counts for a row whose copies sit in more than one place (`location.kind: mixed`) | collection | the Location cell says "Mixed · N places" without saying which | 2026-12-14 |
| 3 | No `frame:` search term, so a card's frame cannot be a search link; `is:inverted` is unconfirmed. (An exact name is `!"Name"`, per `search/grammar.py`.) | card sheet search links | frame is not linked; the mock parser accepts `is:inverted` | 2026-12-14 |
| 4 | `get_deck` lists each line's `copy_ids` but not each copy's condition, finish or status | deck page card sheet ("Your copies") | the copies show `—` for condition; the real sheet would call `get_card` per printing | 2026-12-14 |
| 5 | `get_deck` and `list_decks` return `commander_printing_id: null` for every commander deck, e.g. Hosts of Mordor, whose commander Sauron is in the list. Either the commander is never recorded, or it is not returned | deck page header, decks index | the header offers "Set commander" from the deck's own legendary creatures | 2026-12-14 |
| 6 | `list_decks` gives a deck's group by name only (`deck_group`), not `deck_group_id`, so a page cannot link to the group without matching names | decks index, deck group page | the mock joins on the name | 2026-12-15 |
| 7 | `list_cubes` does not return held, on-order and to-buy totals; the live cubes page fetches every cube in full to sum them | cubes index | `data/indexes.json` carries totals summed from `get_cube` | 2026-12-15 |
| 8 | No server-side search over decks, cubes, binders or boxes; the index pages' search filters the list already loaded | index pages | client-side filter; fine at 89 decks | 2026-12-15 |
| 9 | `get_photo` and `list_photos` return no image URL and no crop box for a card, so a client of the tools cannot show the evidence beside the candidates (the pages use `/api/ingest2/images/:id` and `/api/source-image/…`) | review page | Scryfall's image of the printing each card was filed as stands in for the crop, marked "stand-in" | 2026-12-15 |
| 10 | Recognition confidence reaches the pages only inside the trace; the review list and queue have no per-card confidence to sort or flag by (`get_photo` has it) | review page | the mock reads it from `get_photo` | 2026-12-15 |
| 11 | `detect_corners` returns each card with no position in the photo (no box, no corner index), so the page cannot point at the corner a row was read from | corners page | rows list in the order returned, said to follow the corners | 2026-12-15 |
| 12 | `detect_corners` returns a skipped corner as the raw reading only, and a not-found one only inside an error string (`Card not found: U 0412 FIN`), so the page must parse text to offer "Find it…" | corners page | the mock holds the readings as data | 2026-12-15 |
| 13 | `commit_corners` and `/api/corners/commit` put cards only in the collection or a deck and zone; there is no binder, box or cube to file into, as the review page's File offers | corners page | "Put them in" lists decks only | 2026-12-15 |
| 14 | `/api/corners/commit` skips an unknown `printing_id` silently while `commit_corners` refuses it; a fixed or hand-added card needs the refusal, so the page can say which card failed | corners page | not mocked | 2026-12-15 |
| 15 | `get_batch` returns no photos for a batch read from photos or corners (the live page's `/api/batches/:id/cards` does), so a client of the tools cannot show what the batch was read from | batch page | a card's art stands in, marked "stand-in" | 2026-12-15 |
| 16 | `get_batch` returns each card without type, cost, art or price; the batch page needs a second call (`get_cards`) to show them as every card list does | batch page | `data/batch-84-cards.json` from `get_cards` | 2026-12-15 |
| 17 | `search_cards` with `is:unowned` returns the printings you have none of with `tcg_price` and `ck_price` null, and `order:price` does not sort them, so "Other printings…" cannot say which is cheapest | card page, Other printings | the list shows no prices and says they load when a printing is picked | 2026-12-15 |
| 18 | `get_booster_sheets` returns every card of every sheet at once with prices and owned copies (378 KB for an Innistrad draft booster, 264 of them on the foil sheet); there is no way to ask for one sheet | booster sheets | the mock keeps a trimmed copy, `data/sheets-isd.json`; the page folds each sheet until opened | 2026-12-15 |
