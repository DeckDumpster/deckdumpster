"""
Hand-written implementation for sheets_card_badge_link_no_zoom.

Loads BLB play sheets via the deep link, expands a sheet, and clicks a tile's
price, which is a link to the vendor. Only the link should act.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.
    # 5 s because this is the page load, not an interaction.
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']", timeout=5_000)
    harness.assert_element_count(".sec[data-sheet]", 8)

    harness.click_by_selector(".sec[data-sheet='common'] > button")
    harness.wait_for_visible(".sec[data-sheet='common'] .bt a.pr", timeout=5_000)

    # The price is target="_blank", so the vendor page opens in a background tab
    # and this page stays on /sheets.
    harness.click_by_selector(".sec[data-sheet='common'] .bt a.pr")

    # The tile's click handler must not have fired: no card sheet.
    harness.assert_hidden(".cardsheet")

    harness.screenshot("final_state")
