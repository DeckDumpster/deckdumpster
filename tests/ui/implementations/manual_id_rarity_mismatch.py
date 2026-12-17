"""
Hand-written implementation for manual_id_rarity_mismatch.

A rarity that does not match the card is flagged.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.select_by_label("#qr", "R")
    harness.fill_by_selector("#qcn", "100")
    harness.fill_by_selector("#qset", "fdn")
    harness.click_by_selector("[data-act=addid]")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("Beast-Kin Ranger")
    harness.assert_text_present("Expected")

    harness.screenshot("final_state")
