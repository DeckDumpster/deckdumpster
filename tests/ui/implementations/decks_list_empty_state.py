"""
Hand-written implementation for decks_list_empty_state.

Deletes both fixture decks via the UI, then verifies the empty state message.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("Bolt Tribal")
    harness.click_by_text("Bolt Tribal")
    harness.wait_for_visible('h1:has-text("Bolt Tribal")')
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Delete deck")')
    harness.page.wait_for_url("**/decks")
    harness.click_by_text("Eldrazi Ramp")
    harness.wait_for_visible('h1:has-text("Eldrazi Ramp")')
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Delete deck")')
    harness.page.wait_for_url("**/decks")
    harness.wait_for_text("No decks yet")
    harness.assert_text_present("New Deck")
    harness.screenshot("final_state")
