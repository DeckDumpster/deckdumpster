"""
Hand-written implementation for manual_id_add_and_resolve.

A typed number is found.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.select_by_label("#qr", "C")
    harness.fill_by_selector("#qcn", "100")
    harness.fill_by_selector("#qset", "fdn")
    harness.click_by_selector("[data-act=addid]")
    harness.assert_visible("[data-rm]")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("Beast-Kin Ranger")

    harness.screenshot("final_state")
