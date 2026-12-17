"""
Hand-written implementation for manual_id_foil_toggle_in_results.

A found card can be switched between foil and non-foil.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.fill_by_selector("#qcn", "100")
    harness.fill_by_selector("#qset", "fdn")
    harness.click_by_selector("[data-act=addid]")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("Beast-Kin Ranger")
    harness.click_by_selector("[data-act=foil]")
    harness.assert_visible("[data-act=foil][aria-pressed=true]")
    harness.click_by_selector("[data-act=foil]")
    harness.assert_visible("[data-act=foil][aria-pressed=false]")

    harness.screenshot("final_state")
