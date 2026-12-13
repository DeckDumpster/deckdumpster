"""
Hand-written implementation for binders_remove_cards.

Opens the Trade Binder page, selects a card via its checkbox, removes it,
and verifies the card disappears from the list.
"""


def steps(harness):
    # Navigate to the Binders page
    harness.navigate("/binders")
    harness.wait_for_text("Trade Binder")

    # Open Trade Binder
    harness.click_by_text("Trade Binder")
    row = '.binder-line[data-card-name="Acrobatic Cheerleader"]'
    harness.wait_for_visible(row)

    # Select that card's row
    harness.click_by_selector(f"{row} .binder-select")

    # Click Remove Selected
    harness.click_by_text("Remove Selected")

    # Verify the card is removed
    harness.wait_for_visible('.card-count:text-is("5 cards")')
    harness.assert_element_count(row, 0)

    harness.screenshot("final_state")
