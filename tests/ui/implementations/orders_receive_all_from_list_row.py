"""
Hand-written implementation for orders_receive_all_from_list_row.

End-to-end test of bulk-receive from the /orders list: click the
Receive All button on the Card Kingdom row, verify the backend flips
all 5 ordered cards to owned, and verify the UI re-renders without
the pending badge or summary.
"""


def steps(harness):
    harness.wait_for_visible('[data-receive="2"]')
    harness.click_by_selector('[data-receive="2"]')
    harness.wait_for_text("Received 5 cards")
    harness.wait_for_hidden("[data-receive]")
    harness.assert_text_present("nothing awaiting delivery")
    harness.assert_element_count('.tgroup h2:has-text("Awaiting delivery")', 0)
