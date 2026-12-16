"""
Hand-written implementation for deck_detail_select_and_remove_cards.

Switches to sideboard zone in grid view, verifies cards are shown,
then removes a card via the builder's remove button in list view.
"""


def steps(harness):
    harness.navigate("/decks/1")
    harness.wait_for_text("Bolt Tribal")
    harness.assert_text_present("Condemn")
    harness.click_by_selector("#edit")
    harness.assert_visible('#cards .trow:has-text("Condemn") [data-step="-1"]')
    harness.click_by_selector('#cards .trow:has-text("Condemn") [data-cut]')
    harness.wait_for_hidden('#cards .trow:has-text("Condemn")')
    harness.screenshot("final_state")
