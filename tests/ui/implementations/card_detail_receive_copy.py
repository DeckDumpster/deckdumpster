"""
Hand-written implementation for card_detail_receive_copy.

Marks an ordered copy received.
"""


def steps(harness):
    # start_page: /card/blb/188
    harness.wait_for_text("Peerless Recycling")
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.click_by_selector('.sheet [data-do="receive"]')
    harness.wait_for_hidden('.sheet [data-do="receive"]')
    harness.wait_for_visible('.sheet [data-do="place"]')
    harness.screenshot("final_state")
