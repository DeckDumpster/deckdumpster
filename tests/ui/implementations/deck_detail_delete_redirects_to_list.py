"""
Hand-written implementation for deck_detail_delete_redirects_to_list.

Creates a throwaway deck, navigates to its detail page, deletes it,
and verifies the browser redirects back to the deck list.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("New Deck")
    harness.click_by_text("New Deck")
    harness.wait_for_visible("#deck-modal.active")
    harness.fill_by_selector("#f-name", "Deck To Delete")
    harness.click_by_selector("#modal-save-btn")
    harness.wait_for_visible('h1:has-text("Deck To Delete")')
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Delete deck")')
    harness.wait_for_text("New Deck")
    harness.assert_text_present("Bolt Tribal")
    harness.assert_text_absent("Deck To Delete")
    harness.screenshot("final_state")
