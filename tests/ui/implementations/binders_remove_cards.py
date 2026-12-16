"""
Hand-written implementation for binders_remove_cards.

Opens the Trade Binder page, selects a card via its checkbox, removes it,
and verifies the card disappears from the list.
"""


def steps(harness):
    # Navigate to the Binders page
    harness.navigate("/binders")
    harness.wait_for_text("Trade Binder")

    # Open Trade Binder and list it
    harness.click_by_text("Trade Binder")
    harness.click_by_selector("#view-list-btn")
    row = '.ctable .trow:has-text("Acrobatic Cheerleader")'
    harness.wait_for_visible(row)

    # Select that card's row
    harness.click_by_selector("#selbtn")
    harness.click_by_selector(f"{row} [data-pick]")

    # Remove it
    harness.click_by_selector("#remove-selected")

    # Verify the card is removed
    harness.wait_for_visible('.phead .stats:has-text("5 cards")')
    harness.assert_element_count(row, 0)

    harness.screenshot("final_state")
