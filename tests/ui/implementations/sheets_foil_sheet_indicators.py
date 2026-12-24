"""
Hand-written implementation for sheets_foil_sheet_indicators.

Loads BLB play sheets and verifies foil indicators: the Foil badge in sheet
headers, the foil pill in the variants table, and the foil wash on card art.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.
    # 5 s because this is the page load, not an interaction.
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']", timeout=5_000)
    harness.assert_element_count(".sec[data-sheet]", 8)

    # Foil sheets say so in their headers, and in the variants table
    harness.assert_visible(".sec .meta .badge")
    harness.assert_visible(".vpill.foil")

    # Opening the Foil sheet reads its 322 cards then, so 5 s: it waits out a
    # fetch and a render the scenario itself asked for.
    harness.click_by_selector(".sec[data-sheet='foil'] > button")
    harness.wait_for_visible(".sec[data-sheet='foil'] .art .foil-fx", timeout=5_000)

    harness.screenshot("final_state")
