"""
Hand-written implementation for edit_order_load_and_view.

Verifies the header, the money line, the toolbar and one row per copy.
"""


def steps(harness):
    # start_page: /orders/1 — auto-navigated by test runner.
    harness.wait_for_visible(".trow[data-i]")
    harness.assert_text_present("CardHaus Gaming")
    harness.assert_text_present("DEMO-TCG-001")
    harness.assert_text_present("TCGplayer")
    harness.assert_text_present("5 cards")
    harness.assert_element_count(".trow[data-i]", 5)
    harness.assert_visible("#receipt")
    harness.assert_visible(".phead .actions button:has-text('Edit')")
    harness.assert_visible("#q")
    for view in ("table", "compact", "grid"):
        harness.assert_visible(f"#view button[data-view='{view}']")
    harness.screenshot("final_state")
