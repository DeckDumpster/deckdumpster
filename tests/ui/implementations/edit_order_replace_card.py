"""
Hand-written implementation for edit_order_replace_card.

Replaces a copy with another printing from its card sheet.
"""


def steps(harness):
    # start_page: /orders/1 — auto-navigated by test runner.
    harness.click_by_selector(".trow[data-i]:has-text('Witness Protection') .nm")
    harness.click_by_selector(".copyline .cond >> nth=0")
    harness.click_by_selector(".copypanel [data-do='more']")
    harness.click_by_selector("[role=menuitem]:has-text('Replace with another card')")
    harness.fill_by_selector(".sheet input[name='q']", "Beast-Kin Ranger")
    harness.wait_for_visible("#search-dropdown .ac-item")
    harness.click_by_selector("#search-dropdown .ac-item >> nth=0")
    harness.wait_for_hidden(".sheet")
    harness.assert_text_present("Beast-Kin Ranger")
    harness.assert_text_absent("Witness Protection")
    harness.screenshot("final_state")
