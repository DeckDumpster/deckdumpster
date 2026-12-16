"""
Hand-written implementation for decks_delete_keeps_cards.

Deletes the "Eldrazi Ramp" deck, then navigates to the collection
page and searches for "Disruptor Flute" to verify it's still there.
"""


def steps(harness):
    harness.click_by_text("Eldrazi Ramp")
    harness.wait_for_visible('h1:has-text("Eldrazi Ramp")')
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Delete deck")')
    harness.page.wait_for_url("**/decks")
    harness.navigate("/collection")
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Disruptor Flute")
    harness.wait_for_text("Disruptor Flute")
    harness.screenshot("final_state")
