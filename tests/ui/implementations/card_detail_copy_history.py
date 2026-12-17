"""
Hand-written implementation for card_detail_copy_history.

Shows and hides a copy's history in its sheet.
"""


def steps(harness):
    # start_page: /card/blb/124
    harness.wait_for_text("Artist's Talent")
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.click_by_selector('.sheet [data-do="history"]')
    harness.wait_for_visible(".sheet .history div")
    harness.click_by_selector('.sheet [data-do="history"]')
    harness.wait_for_hidden(".sheet .history")
    harness.screenshot("final_state")
