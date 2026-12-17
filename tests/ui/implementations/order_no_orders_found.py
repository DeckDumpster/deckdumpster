"""
Hand-written implementation for order_no_orders_found.

Text that is no order is refused in the preview.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.fill_by_selector("#text", "this is random garbage text that is not an order format at all")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_visible(".fail")
    harness.assert_text_present("No orders found in input.")

    harness.screenshot("final_state")
