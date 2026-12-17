"""
Hand-written implementation for decks_create_modal_validation.

Tries to save a deck without a name (alert auto-accepted), then enters
a name and saves successfully.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("New deck")
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name")
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible(".sheet .err")
    harness.assert_text_present("Name is required")
    harness.fill_by_selector("#f-name", "Validated Deck")
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible('h1:has-text("Validated Deck")')
