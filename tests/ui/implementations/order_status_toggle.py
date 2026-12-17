"""
Hand-written implementation for order_status_toggle.

Ordered and Owned are one choice.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.wait_for_visible("#text")
    harness.assert_visible("[data-status=ordered][aria-pressed=true]")
    harness.click_by_selector("[data-status=owned]")
    harness.assert_visible("[data-status=owned][aria-pressed=true]")
    harness.assert_visible("[data-status=ordered][aria-pressed=false]")
    harness.click_by_selector("[data-status=ordered]")
    harness.assert_visible("[data-status=ordered][aria-pressed=true]")

    harness.screenshot("final_state")
