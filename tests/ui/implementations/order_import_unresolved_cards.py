"""
Hand-written implementation for order_import_unresolved_cards.

A card that cannot be found is flagged on its line.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.fill_by_selector("#text", "1x Nonexistent Card [Fake Set] - Near Mint")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("1 not found")
    harness.assert_visible(".trow.bad")
    harness.assert_visible(".trow.bad [data-act=find]")
    harness.assert_visible(".trow.bad [data-act=leaveout]")

    harness.screenshot("final_state")
