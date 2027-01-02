# MCP tools

## `/mcp` tools

`mtg_collector/mcp_server.py` serves dumpster-kit's v1 tool contract with the SDK's low-level
server (its high-level one answers an unknown tool with a result, which the contract refuses),
stateless, one JSON reply per POST; GET is a 405. Each tool group is a module of
`mtg_collector/mcp_tools/` exporting its `TOOLS`; `mcp_server.py` holds what groups share and
refuses two tools of one name. A new tool edits only its group's module and that group's test
file, whose `EXPECTED_TOOLS` names it. No tool module holds SQL: a tool calls what an `/api`
route calls, or a repository method. `play_deck` and `GET /api/decks/<id>/play` share `services/deck_text.py`. A constructed deck's lines are its `deck_cards` copies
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
`keywords`, `min_rarity`, the printing's `flavor_text` (null when none) and, for a card with two spells on
one face, each one's `faces` entry, from
`mtg_collector/db/card_rules.py`.
`search_friends_cards` and `/api/friends/cards` share `services/friends_cards.py`, as do `get_card`
and `get_commander_deck` with the card page and the builder (`holders`: which friends have a card).
`search_cards`
takes `include:friends` and `friend:` through the page's own `collection_list`; its description and
`query_help` name them only while the site shares (`offered_keywords`).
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
`import_order` takes `text` or `orders` (data, made into parsed orders by
`ingest.structured_orders`); its dry run returns a `preview_id`, and a commit may name that
instead of the input (`mcp_imports._PREVIEWS`, in memory, one hour, per person, so a restart
forgets it). `cube_id` is an assign target like deck, binder and box. Canceling an order is
`update_order` with `shipping_status: canceled`; no upload URL exists.
`POST /api/orders` records an order by hand (`services/ingest.py:create_hand_order`, through
`OrderRepository.create` as `create_order` does): its card lines become `ordered` copies.
`create_order` and `add_order_copies` take an optional `cube_id`: the cube holds every copy the
call creates, in the same transaction, through `CubeRepository.hold_copies`.
`hold_cube_copies`, `release_cube_copies` and `swap_cube_copies` (`POST /api/cubes/<id>/swap`) are one
write, `CubeRepository._exchange`: copies out and copies in, all or nothing. Those three and
`set_cube_line` answer with `CubeRepository.changed` (the totals and the lines of the cards named),
because a whole cube is more than an agent's client accepts; the page's routes still answer with it.
`get_deck` (and `create_deck`) also return each line's card and a `lines_digest`
(`mtg_collector/mcp_digest.py`; its field list is part of the contract). A refusal whose
wording the contract fixes, where the schema would speak first, goes in a tool's `prepare`.
`list_drafts` (optionally by `cube_id`), `get_draft` and `delete_draft` read and delete drafts
(including their packs and laid-out half-decks; cards are hidden while a draft is `under_way`)
through `DraftRepository`, sharing the same functions as `GET /api/drafts`,
`GET /api/drafts/<id>` and `DELETE /api/drafts/<id>`.
`get_pull_list` and `tick_pull_list` share `services/pull_list.py` with `/api/drafts/<id>/pull`.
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

## Photo and corner ingest over `/mcp`

Photo and corner ingest tools run the same module functions as the `/api/ingest2/*` and
`/api/corners/*` routes (`add_ingest_image`, `confirm_card`, `file_ingest_images`,
`detect_card_corners`, ... in `services/photo_ingest.py`), so a change to a step goes there, once.
`confirm_photo_cards` is the pages' confirm followed by Add to Collection. Recognition is
queued against the caller's tenant database (`submit_recognition`) and no tool waits for it.
An image travels as base64, so `/mcp` raises the SDK's 4 MiB request limit
(`MAX_REQUEST_BYTES`). `tests/test_mcp_photo_tools.py` is the gate.
