"""
Hand-written implementation for deck_detail_add_cards_from_collection.

Opens the add-cards modal on deck 2, searches for "Cathar", selects
Cathar Commando, adds it, and verifies it appears in the deck grid.
"""


def steps(harness):
    harness.navigate("/decks/2")
    harness.wait_for_text("Eldrazi Ramp")
    harness.click_by_selector("#addbtn")
    harness.wait_for_visible(".sheet #picker-search")
    harness.fill_by_placeholder("Search by name, or set and number", "Cathar")
    harness.click_by_selector('.picker-card:has-text("Cathar Commando")')
    harness.click_by_selector("#btn-add-picker")
    harness.wait_for_hidden(".sheet")
    harness.wait_for_visible('#cards .trow:has-text("Cathar Commando")')
    harness.screenshot("final_state")
