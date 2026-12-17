"""
Hand-written implementation for decks_create_minimal.

Creates a deck with only a name (no format, no description) and verifies
it redirects to the detail page.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("New deck")
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name")
    harness.fill_by_selector("#f-name", "Minimal Deck")
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible('h1:has-text("Minimal Deck")')
    harness.assert_text_present("No cards yet.")
    harness.screenshot("final_state")
