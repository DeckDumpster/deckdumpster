"""
Hand-written implementation for order_page_initial_state.

The Order tab of the Import page as it first loads.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.wait_for_visible("#text")
    harness.assert_text_present("Import an order")
    harness.assert_text_present("Drop saved .html or .txt order pages here")
    harness.assert_text_present("Paste an order or drop its page, then Read the order.")
    harness.assert_visible("[data-tab=order][aria-selected=true]")
    harness.assert_visible("[data-status=ordered][aria-pressed=true]")
    harness.assert_visible("#fmt")
    harness.assert_visible("[data-act=read][disabled]")
    harness.assert_visible(".site")

    harness.screenshot("final_state")
