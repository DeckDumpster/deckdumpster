"""
Hand-written implementation for card_detail_change_printing_picker.

Opens the printing picker from a copy's sheet.
"""


def steps(harness):
    # start_page: /card/dsk/119 — Unstoppable Slasher (3 printings)
    harness.wait_for_text("Unstoppable Slasher")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.click_by_selector('.copypanel [data-do="more"]')
    harness.click_by_selector('.menu-list button:has-text("Change printing…")')
    harness.wait_for_visible(".sheet .printings")
    harness.assert_element_count(".printings [data-printing]", 3)
    harness.assert_element_count('.printings [aria-current="true"]', 1)
    harness.assert_text_present("owned")
    harness.press_key("Escape")
    harness.wait_for_hidden(".sheet .printings")
    harness.screenshot("final_state")
