"""
Hand-written implementation for orders_list_pending_summary_and_badge.

Verifies the /orders list surfaces pending deliveries: the header summary,
the state key, the two groups, and no Receive button (an order is received
from its own page).
"""


def steps(harness):
    harness.wait_for_visible(".trow")
    harness.assert_text_present("CardHaus Gaming")
    harness.assert_text_present("Card Kingdom")
    harness.assert_visible('.phead :text("cards awaiting delivery")')
    harness.assert_visible('.statekey')
    harness.assert_visible('.tgroup h2:has-text("Awaiting delivery")')
    harness.assert_visible('.tgroup h2:has-text("Received")')
    harness.assert_element_count("[data-receive]", 0)
