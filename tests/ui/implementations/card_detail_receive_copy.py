"""
Hand-written implementation for card_detail_receive_copy.

Marks an ordered copy received.
"""


def steps(harness):
    # start_page: /card/blb/188
    harness.wait_for_text("Peerless Recycling")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.click_by_selector('.copypanel [data-do="receive"]')
    harness.wait_for_hidden('.copypanel [data-do="receive"]')
    harness.wait_for_visible('.copypanel [data-do="place"]')
    harness.screenshot("final_state")
