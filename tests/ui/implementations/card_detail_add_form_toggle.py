"""
Hand-written implementation for card_detail_add_form_toggle.

Opens the Add a copy sheet and closes it again.
"""


def steps(harness):
    # start_page: /card/lci/68
    harness.wait_for_text("Orazca Puzzle-Door")
    harness.click_by_selector("#add")
    harness.wait_for_visible(".add-collection-form")
    harness.assert_visible("#add-date")
    harness.assert_visible("#add-price")
    harness.assert_visible("#add-source")
    harness.press_key("Escape")
    harness.wait_for_hidden(".add-collection-form")
    harness.screenshot("final_state")
