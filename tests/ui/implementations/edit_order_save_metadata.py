"""
Hand-written implementation for edit_order_save_metadata.

Changes seller, source and shipping in the Edit sheet, then reloads.
"""


def steps(harness):
    # start_page: /orders/1 — auto-navigated by test runner.
    edit = ".phead .actions button:has-text('Edit')"
    harness.click_by_selector(edit)
    harness.fill_by_selector(".sheet [name='seller_name']", "Test Seller")
    harness.select_by_label(".sheet [name='source']", "Card Kingdom")
    harness.fill_by_selector(".sheet [name='shipping']", "5.99")
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_text("Saved")
    harness.navigate("/orders/1")
    harness.wait_for_text("Test Seller")
    harness.assert_text_present("Card Kingdom")
    harness.click_by_selector(edit)
    value = harness.page.input_value(".sheet [name='shipping']")
    assert value == "5.99", f"Expected '5.99', got '{value}'"
    harness.screenshot("final_state")
