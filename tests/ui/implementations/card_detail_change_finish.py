"""
Hand-written implementation for card_detail_change_finish.

Changes a copy's finish from its sheet.
"""


def steps(harness):
    # start_page: /card/fdn/100 — one owned nonfoil copy of a printing with two finishes.
    harness.wait_for_text("Beast-Kin Ranger")
    harness.wait_for_visible(".copyrow")
    harness.assert_element_count(".copyrow .fin.foil", 0)
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.select_by_label(".sheet [data-finish]", "Foil")
    harness.wait_for_visible(".copyrow .fin.foil")
    harness.screenshot("final_state")
