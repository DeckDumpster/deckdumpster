"""
Hand-written implementation for edit_order_remove_card.

Removes a copy from its card sheet; the confirm() is auto-accepted.
"""


def steps(harness):
    # start_page: /orders/1 — auto-navigated by test runner.
    harness.wait_for_visible(".trow[data-i]")
    harness.assert_text_present("5 cards")
    harness.click_by_selector(".trow[data-i] .nm >> nth=0")
    harness.click_by_selector(".copyline .cond >> nth=0")
    harness.click_by_selector(".copypanel [data-do='more']")
    harness.click_by_selector("[role=menuitem]:has-text('Delete copy')")
    harness.click_by_selector(".sheet-form button[type=submit]")
    harness.wait_for_text("4 cards")
    harness.assert_element_count(".trow[data-i]", 4)
    harness.screenshot("final_state")
