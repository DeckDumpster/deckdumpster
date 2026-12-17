"""
Hand-written implementation for card_detail_not_found.

An address that names no printing says so.
"""


def steps(harness):
    # start_page: /card/zzz/999
    harness.wait_for_text("Card not found")
    harness.assert_visible(".cardpage .empty")
    harness.assert_visible(".site nav")
    harness.screenshot("final_state")
