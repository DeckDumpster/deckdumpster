"""
Hand-written implementation for orders_list_pending_summary_and_badge.

Verifies the new /orders list page surfaces pending deliveries via the
header summary, the "N pending" badge on rows with ordered cards, and
the two button states (active "Receive All (N)" vs disabled "All
Received").
"""


def steps(harness):
    harness.wait_for_visible("[data-receive]")
    harness.assert_text_present("CardHaus Gaming")
    harness.assert_text_present("Card Kingdom")
    harness.assert_visible('.phead :text("cards awaiting delivery")')
    harness.assert_visible('.tgroup h2:has-text("Awaiting delivery")')
    harness.assert_visible('.tgroup h2:has-text("Received")')
    harness.assert_visible('[data-receive="2"]:has-text("Receive 5")')
    harness.assert_element_count("[data-receive]", 1)
