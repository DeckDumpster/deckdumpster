"""
Hand-written implementation for order_cancel_after_resolve.

Cancel drops the preview and keeps the input.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.fill_by_selector("#text", "1x Mountain [Foundations] - Near Mint")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_visible(".ord")
    harness.click_by_selector("[data-act=cancel]")
    harness.assert_text_present("Paste an order or drop its page, then Read the order.")
    harness.assert_element_count(".ord", 0)

    harness.screenshot("final_state")
