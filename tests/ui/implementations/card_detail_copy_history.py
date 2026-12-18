"""
Hand-written implementation for card_detail_copy_history.

Shows and hides a copy's history in its panel.
"""


def steps(harness):
    # start_page: /card/blb/124
    harness.wait_for_text("Artist's Talent")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.click_by_selector('.copypanel [data-do="more"]')
    harness.click_by_selector('.menu-list button:has-text("History")')
    harness.wait_for_visible(".copypanel .history div")
    harness.click_by_selector('.copypanel [data-do="more"]')
    harness.click_by_selector('.menu-list button:has-text("History")')
    harness.wait_for_hidden(".copypanel .history")
    harness.screenshot("final_state")
