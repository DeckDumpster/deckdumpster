"""
Hand-written implementation for order_no_input_error.

With nothing pasted there is nothing to read.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.wait_for_visible("#text")
    harness.assert_visible("[data-act=read][disabled]")
    harness.assert_text_present("Paste an order or drop its page, then Read the order.")

    harness.screenshot("final_state")
