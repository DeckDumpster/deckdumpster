"""
Hand-written implementation for edit_order_inline_edit_card.

Changes a copy's condition and finish in its card sheet, then reloads.
"""


def steps(harness):
    # start_page: /orders/1 — auto-navigated by test runner.
    card = ".trow[data-i]:has-text('Cathar Commando') .nm"
    harness.click_by_selector(card)
    harness.click_by_selector(".copyline .cond >> nth=0")
    harness.select_by_label(".copypanel select[data-edit='condition']", "Lightly Played")
    harness.wait_for_visible(".copyline .cond:has-text('LP')")
    harness.select_by_label(".copypanel select[data-edit='finish']", "Foil")
    harness.wait_for_visible(".copyline .cond [title='Foil']")
    harness.navigate("/orders/1")
    harness.click_by_selector(card)
    harness.click_by_selector(".copyline .cond >> nth=0")
    harness.wait_for_visible(".sheet select[data-edit='condition']")
    condition = harness.page.input_value(".sheet select[data-edit='condition']")
    finish = harness.page.input_value(".sheet select[data-edit='finish']")
    assert (condition, finish) == ("Lightly Played", "foil"), (condition, finish)
    harness.screenshot("final_state")
