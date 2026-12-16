"""
Hand-written implementation for decks_create_modal_validation.

Tries to save a deck without a name (alert auto-accepted), then enters
a name and saves successfully.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("New Deck")
    harness.click_by_text("New Deck")
    harness.wait_for_visible("#deck-modal.active")
    harness.click_by_selector("#modal-save-btn")
    harness.assert_visible("#deck-modal.active")
    harness.fill_by_selector("#f-name", "Validated Deck")
    harness.click_by_selector("#modal-save-btn")
    harness.wait_for_visible('h1:has-text("Validated Deck")')
    harness.screenshot("final_state")
