"""
Hand-written implementation for deck_detail_edit_properties.

Opens the edit modal, changes name and format, saves, and verifies
the header updates.
"""


def steps(harness):
    harness.navigate("/decks/1")
    harness.wait_for_text("Bolt Tribal")
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Deck details")')
    harness.wait_for_visible(".sheet #f-name")
    harness.fill_by_selector("#f-name", "Bolt Tribal v2")
    harness.select_by_label("#f-format", "Legacy")
    harness.click_by_selector("#btn-save-deck")
    harness.wait_for_hidden(".sheet")
    harness.wait_for_visible('h1:has-text("Bolt Tribal v2")')
    harness.assert_text_present("Legacy")
    harness.screenshot("final_state")
