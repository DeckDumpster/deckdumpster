"""
Hand-written implementation for binders_add_cards_full_flow.

Opens the Trade Binder page, uses the Add Cards picker to search for and add
"Preacher of the Schism", then verifies it appears in the binder's card list.
"""


def steps(harness):
    # Navigate to the Binders page
    harness.navigate("/binders")
    harness.wait_for_text("Trade Binder")

    # Click into Trade Binder, which opens as its pages
    harness.click_by_text("Trade Binder")
    harness.wait_for_visible(".pocket")

    # Open Add cards and search the free copies
    harness.click_by_selector('.phead button:has-text("Add cards")')
    harness.wait_for_visible("#add-cards-form")
    harness.fill_by_selector("#picker-search", "pr")
    harness.click_by_selector('#picker-cards .picker-card:has-text("Preacher of the Schism")')

    # File the picked copies
    harness.click_by_selector("#add-picked")
    harness.wait_for_hidden("#add-cards-form")

    # Verify the card is now listed and counted
    harness.click_by_selector("#view-list-btn")
    harness.wait_for_visible('.ctable .trow:has-text("Preacher of the Schism")')
    harness.assert_visible('.phead .stats:has-text("7 cards")')

    harness.screenshot("final_state")
