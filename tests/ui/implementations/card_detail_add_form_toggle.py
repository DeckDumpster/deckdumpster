"""
Hand-written implementation for card_detail_add_form_toggle.

Opens the Add a copy sheet and closes it again.
"""


def steps(harness):
    # start_page: /card/lci/68
    harness.wait_for_text("Orazca Puzzle-Door")
    harness.click_by_selector("#add")
    harness.wait_for_visible(".sheet-form")
    harness.assert_visible(".sheet-form [name='date']")
    harness.assert_visible(".sheet-form [name='price']")
    harness.assert_visible(".sheet-form [name='source']")
    harness.press_key("Escape")
    harness.wait_for_hidden(".sheet-form")
    harness.screenshot("final_state")
