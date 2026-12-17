"""
Hand-written implementation for deck_create_redirects_to_detail.

Creates a new deck from the list page and verifies the browser redirects
to the new deck's standalone detail page.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("New deck")
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name")
    harness.fill_by_selector("#f-name", "Test Redirect Deck")
    harness.select_by_label("#f-format", "Pioneer")
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible('h1:has-text("Test Redirect Deck")')
    harness.assert_text_present("No cards yet.")
    harness.screenshot("final_state")
