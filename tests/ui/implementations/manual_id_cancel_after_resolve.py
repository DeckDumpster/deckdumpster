"""
Hand-written implementation for manual_id_cancel_after_resolve.

Cancel drops the preview and keeps the typed cards.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.fill_by_selector("#qcn", "100")
    harness.fill_by_selector("#qset", "fdn")
    harness.click_by_selector("[data-act=addid]")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("Beast-Kin Ranger")
    harness.click_by_selector("[data-act=cancel]")
    harness.assert_text_present("Add cards by rarity, number and set, then Find them.")
    harness.assert_text_present("1 card")

    harness.screenshot("final_state")
