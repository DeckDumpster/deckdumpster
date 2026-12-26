"""
Hand-written implementation for sheets_card_zoom_overlay.

Loads BLB play sheets via the deep link, expands a sheet, clicks a card to
open the card sheet (the large image and the add steppers), then closes it.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.
    # 5 s because this is the page load, not an interaction.
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']", timeout=5_000)
    harness.assert_element_count(".sec[data-sheet]", 8)

    harness.click_by_selector(".sec[data-sheet='common'] > button")
    harness.wait_for_visible(".sec[data-sheet='common'] .bt", timeout=5_000)

    harness.click_by_selector(".sec[data-sheet='common'] .bt .art")

    harness.wait_for_visible(".cardsheet")
    harness.wait_for_visible(".cardsheet .placebar .stepper")

    harness.screenshot("zoom_open")

    harness.press_key("Escape")
    harness.wait_for_hidden(".cardsheet")

    harness.screenshot("final_state")
