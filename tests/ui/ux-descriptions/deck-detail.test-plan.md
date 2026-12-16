# Deck page test plan

Scenarios, by intent file under `tests/ui/intents/`:

- `deck_builder_swap_printing_execution`: On an idea deck I enter edit mode, open a line's printing button and pick another printing. The sheet closes, the line shows the new printing, and reopening the sheet marks it as the current one.
- `deck_builder_swap_printing_modal`: On an idea deck I enter edit mode and press a line's printing button. A sheet lists the card's printings with the current one marked, and I can close it without changing anything.
- `deck_builder_swap_unavailable_constructed`: Edit mode offers a printing swap on an idea deck's lines and none on a constructed deck's, whose lines are real copies.
- `deck_create_redirects_to_detail`: After creating a deck from the deck list I land on its page, which says it has no cards yet.
- `deck_detail_add_cards_from_collection`: On a deck's page I press Add cards, search my collection, pick a card and add it. The card appears in the deck's list.
- `deck_detail_add_cards_hides_assigned`: The add-cards picker of a constructed deck offers only copies no deck, binder or box holds.
- `deck_detail_add_individual_copy`: The add-cards picker offers the one free copy of a card, and adding it puts it in the deck.
- `deck_detail_card_links_to_card_page`: From a deck's list I open a card's sheet and follow its Card page link to the card's own page.
- `deck_detail_card_row_opens_modal`: Tapping a card in the deck's list opens the shared card sheet with the card's details and an In this deck section; Escape closes it.
- `deck_detail_delete_redirects_to_list`: I delete a deck from its ⋯ menu, confirm the browser's question, and am returned to the deck list without it.
- `deck_detail_direct_navigation`: Going straight to /decks/:id shows the deck's name, format, state and size, its cards by type and zone, the Cards and Stats tabs, and Add cards, Edit and ⋯.
- `deck_detail_edit_properties`: From ⋯ I open Deck details, rename the deck and change its format, save, and the header shows the new values.
- `deck_detail_list_view_no_overflow`: The deck page's list scrolls only vertically, at desktop and at phone width.
- `deck_detail_rich_card_table`: The deck's list shows cards grouped by type, each with its mana cost, set and price.
- `deck_detail_select_and_remove_cards`: In edit mode each line has a quantity stepper and a remove button, and removing a line takes it off the list.
- `deck_detail_zone_tab_switching`: Lines are grouped by zone, and a zone: term in the search box narrows the list to one zone.
- `deck_edit_change_commander`: With a commander recorded, I choose another in Deck details and the header shows the new one.
- `deck_edit_clear_commander`: I set the commander to none in Deck details and the header says No commander set.
- `deck_edit_nominate_commander`: A commander deck with none offers Set commander, listing its legendary creatures; choosing one shows it in the header.
- `deck_list_links_to_standalone_detail`: Clicking a deck in the list opens its page, with the Compact, List and Grid views.
- `decks_acquire_and_materialize`: I import a Jumpstart deck, add its expected cards to the collection, build it from my collection, and the Stats tab's completeness shows nothing missing.
- `decks_acquire_batch_type_badge`: Adding a deck's expected cards to the collection records a batch that the batches page labels Deck.
- `decks_acquire_repeat_warning`: Adding a deck's cards a second time asks first; Cancel adds nothing and Add anyway adds them.
- `decks_create_and_add_cards`: I create a commander deck and add a card to it from the empty page's Add Card.
- `decks_create_minimal`: I create a deck with only a name and land on its empty page.
- `decks_create_modal_validation`: The new-deck form does not save without a name; with one it creates the deck and opens its page.
- `decks_delete_keeps_cards`: Deleting a deck leaves its cards in the collection.
- `deck_share_button_copies_url`: Copy a link to these cards, under ⋯, copies the collection link to the deck's cards and says so.
- `decks_import_expected_and_completeness`: I import an expected list from ⋯ and the Stats tab shows what is present and missing, and that a missing copy is unassigned.
- `decks_list_empty_state`: After deleting every deck the list says there are none and still offers New Deck.
- `decks_reassemble_unassigned_cards`: Completeness offers to reassemble missing cards that are unassigned; doing so puts them in the deck.
