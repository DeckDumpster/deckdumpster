"""
Hand-written implementation for manual_id_remove_entry.

Typed cards can be removed before finding them.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.fill_by_selector("#qcn", "100")
    harness.fill_by_selector("#qset", "fdn")
    harness.click_by_selector("[data-act=addid]")
    harness.fill_by_selector("#qcn", "139")
    harness.fill_by_selector("#qset", "fdn")
    harness.click_by_selector("[data-act=addid]")
    harness.assert_text_present("2 cards")
    harness.click_by_selector("[data-rm]")
    harness.assert_text_present("1 card")
    harness.click_by_selector("[data-rm]")
    harness.assert_text_present("0 cards")
    harness.assert_visible("[data-act=read][disabled]")

    harness.screenshot("final_state")
