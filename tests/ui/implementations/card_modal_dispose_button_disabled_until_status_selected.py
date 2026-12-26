"""
Hand-written implementation for card_modal_dispose_button_disabled_until_status_selected.

Opens a card sheet via grid view and one of its copies. No disposal can be made until a
status has been chosen from the copy's Status menu; choosing one offers the button.
"""


def steps(harness):
    harness.navigate("/collection")
    # Grid view is the stable click path — clicking table rows can hit
    # header-filter cells in Playwright (see project memory).
    harness.click_by_selector("#view-grid-btn")
    harness.wait_for_visible("#vgrid .tile[data-i='0']")

    # Open the card sheet.
    harness.click_by_selector("#vgrid .tile[data-i='0']")
    # Its copies are listed in the sheet; open the first.
    harness.click_by_selector(".copyline .cond >> nth=0")
    # No disposal can be made until a status has been chosen.
    harness.assert_element_count(".sheet-form", 0)
    harness.click_by_selector(".copypanel [data-do='status']")
    harness.click_by_selector("[role=menuitem] >> text=/sold/i")
    harness.assert_visible(".sheet-form button[type=submit]:not([disabled])")
    harness.screenshot("final_state")
