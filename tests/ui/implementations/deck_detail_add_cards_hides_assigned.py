"""
Hand-written implementation for deck_detail_add_cards_hides_assigned.

Opens deck 2 picker, searches for a fully-assigned card (Condemn) and
verifies the empty state, then searches for a partially-assigned card
(Unstoppable Slasher) and verifies only the unassigned copy appears.
"""


def steps(harness):
    harness.navigate("/decks/2")
    harness.wait_for_text("Eldrazi Ramp")
    harness.click_by_selector("#addbtn")
    harness.wait_for_visible(".sheet #picker-search")
    # every copy of Condemn is in deck 1
    harness.fill_by_placeholder("Search by name, or set and number", "Condemn")
    harness.wait_for_text("No unassigned copies found")
    harness.screenshot("condemn_no_unassigned")
    # one Unstoppable Slasher is in a binder, one is free
    harness.fill_by_placeholder("Search by name, or set and number", "Unstoppable")
    harness.wait_for_text("Unstoppable Slasher")
    harness.assert_element_count(".picker-card", 1)
    harness.screenshot("final_state")
