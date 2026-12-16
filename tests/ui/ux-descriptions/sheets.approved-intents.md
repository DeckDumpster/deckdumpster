# Boosters, Sheets tab -- Approved Intents

## Analysis Notes

Fixture data (test container at localhost:36437):
- 14 sets available, all have at least one product (no empty-product set exists)
- BLB play: 8 sheets, 4 variants, includes foil sheets, guest cards (theList from `spg`), treatments (BL, SC, FA), full-art lands
- BLB collector: 6 sheets, 2 variants, includes foilShowcaseRareMythic with guest cards and EA/SC/BL/FA treatments
- Both `price_sources` enabled (tcg,ck) but no cards have price data populated (all null) -- price badges will show "SF"/"CK" without dollar amounts
- All cards have `printing_id` and `ck_url` so SF/CK badges will render
- camelCase sheet names present (e.g., `rareMythicWithShowcase`, `foilLand`, `foilShowcaseRareMythic`)

## Implement Now

- `sheets_initial_load_and_set_select` -- I can visit /sheets, wait for the set field to go from disabled "Loading sets..." to enabled "Search sets", type part of a name, choose a result, and see the product buttons appear with the first selected.

- `sheets_product_switch_reloads_sheets` -- With a set chosen, choosing another product replaces the folded sheets with that product's and rewrites the address to name it. Choosing the first product again brings its sheets back.

- `sheets_section_collapse_expand_with_cards` -- On the Sheets tab the Variants section is expanded and every booster sheet is folded. Tapping a sheet's header opens it to show its cards in a grid with pull rates, and tapping it again folds it.

- `sheets_card_zoom_overlay` -- After opening a booster sheet, I can tap a card to open its card sheet, with a large card image and the steppers to add a copy. Closing it returns to the booster sheets.

- `sheets_deep_link_url_hash` -- I can go straight to /sheets#set=blb&product=play and have the page fill itself in: the set field reads "Bloomburrow (BLB)", Play is selected, and the folded sheets appear without any interaction, so the view can be shared and bookmarked.

- `sheets_variants_table_content` -- The Variants section is a table with each variant's chance and pills naming the sheets it draws from, and each folded booster sheet shows how many cards it holds.

- `sheets_foil_sheet_indicators` -- Foil booster sheets show a Foil badge in their headers and a foil-styled pill in the variants table. Opening a foil sheet shows its cards with the foil wash.

## Deferred

- `sheets_keyboard_navigation_dropdown` -- Keyboard arrow/enter/escape in the set dropdown. Medium-value and the mouse-based selection flow already covers set selection. Keyboard-specific behavior is a nice accessibility test but not a regression priority for the first pass.

- `sheets_grid_column_adjustment` -- Plus/minus column buttons and localStorage persistence. Low regression risk; the controls are simple and isolated. localStorage persistence across reloads adds test complexity for minimal value.

- `sheets_open_pack_navigation` -- Clicking "Open Pack" navigates to /crack with hash params. This is a single-link navigation check. Low risk of regression and the link target (/crack page) is tested by its own intents.

- `sheets_subgroup_headers_and_sorting` -- Verifying subgroup header format (rarity, odds fractions, percentages) and sort order (main set before guest, rarity ordering, weight descending). The exact text formatting and sort order are fragile to assert and low regression risk. The presence of subgroup headers is already implicitly validated by the collapse/expand intent.

- `sheets_url_hash_updates_on_interaction` -- Redundant. Hash updates are already verified in `sheets_product_switch_reloads_sheets` (observes hash change on product switch) and `sheets_deep_link_url_hash` (consumes hash on load).

- `sheets_set_input_clears_on_reopen` -- Clicking the set input after a selection clears it and reopens the full list. Niche interaction, low regression risk.

- `sheets_sheet_name_prettification` -- camelCase to "Title Case With Spaces" conversion. Purely cosmetic text formatting. If it breaks, the page still functions. Low value as a standalone test; partially observed in other intents when section headers are read.

- `sheets_external_price_links` -- SF/CK badge links with target=_blank. Cannot verify external navigation in Playwright without new-tab handling complexity. Badge presence is partially covered by `sheets_section_collapse_expand_with_cards`. No price data in fixture makes this even less interesting.

- `sheets_error_state_display` -- No fixture data triggers an API error (all sets have products, all set/product combos return valid sheets). Would require API mocking or a deliberately broken set, neither of which exists.

- `sheets_no_products_available` -- No set in the fixture returns an empty product list. Cannot be tested without data manipulation.

- `sheets_guest_card_border_color` -- Purple bottom border for guest-set cards. Requires inspecting CSS custom property `--set-color` values, which is fragile. The presence of guest cards is already exercised when viewing sheets that contain them.

- `sheets_header_title_home_link` -- Clicking "Explore Sheets" title navigates to /. Trivial link check, not worth a dedicated scenario.

## Cuts (removed entirely)

None removed entirely -- all proposed intents are accounted for above, either approved (merged where appropriate) or deferred with rationale.
