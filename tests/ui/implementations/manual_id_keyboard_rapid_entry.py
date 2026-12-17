"""
Hand-written implementation for manual_id_keyboard_rapid_entry.

Cards can be typed with the keyboard alone.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.fill_by_selector("#qcn", "100")
    harness.press_key("Enter")
    harness.fill_by_selector("#qset", "fdn")
    harness.press_key("Enter")
    harness.fill_by_selector("#qcn", "139")
    harness.press_key("Enter")
    harness.fill_by_selector("#qset", "fdn")
    harness.press_key("Enter")
    harness.fill_by_selector("#qcn", "191")
    harness.press_key("Enter")
    harness.fill_by_selector("#qset", "fdn")
    harness.press_key("Enter")
    harness.assert_text_present("3 cards")
    harness.assert_element_count("[data-rm]", 3)

    harness.screenshot("final_state")
