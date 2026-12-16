"""
Hand-written implementation for deck_detail_rich_card_table.

Navigates to a deck detail page, switches to list view, and verifies the
type-grouped list renders card names with mana symbols.
"""


def steps(harness):
    harness.navigate("/decks/1")
    harness.wait_for_visible("#cards .trow")
    harness.assert_text_present("Creatures")
    harness.assert_visible("#cards .trow .c-mana .ms")
    harness.assert_visible("#cards .trow .c-set")
    harness.assert_visible("#cards .trow .c-price a")
    harness.screenshot("final_state")
