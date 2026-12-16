"""
Hand-written implementation for deck_detail_add_individual_copy.

Opens deck 2, searches for Scrawling Crawler in the add-cards picker,
verifies only the one unassigned copy appears, selects it, and adds it.
"""


def steps(harness):
    harness.navigate("/decks/2")
    harness.wait_for_text("Eldrazi Ramp")
    harness.click_by_selector("#addbtn")
    harness.wait_for_visible(".sheet #picker-search")
    harness.fill_by_placeholder("Search by name, or set and number", "Scrawling")
    harness.wait_for_text("Scrawling Crawler")
    # only the unassigned copy is offered
    harness.assert_element_count(".picker-card", 1)
    harness.screenshot("single_unassigned_copy")
    harness.fill_by_placeholder("Search by name, or set and number", "Scrawling")
    harness.click_by_selector('.picker-card:has-text("Scrawling Crawler")')
    harness.click_by_selector("#btn-add-picker")
    harness.wait_for_hidden(".sheet")
    harness.wait_for_visible('#cards .trow:has-text("Scrawling Crawler")')
    harness.screenshot("final_state")
