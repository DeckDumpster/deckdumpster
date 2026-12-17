"""
Hand-written implementation for manual_id_failed_resolution.

A number that finds nothing is corrected by name.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.fill_by_selector("#qcn", "9999")
    harness.fill_by_selector("#qset", "zzz")
    harness.click_by_selector("[data-act=addid]")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("1 not found")
    harness.click_by_selector(".trow.bad [data-act=find]")
    harness.fill_by_selector(".findbox input", "Beast-Kin Ranger")
    harness.wait_for_visible(".findbox .ac-item")
    harness.click_by_selector(".findbox .ac-item")
    harness.wait_for_text("corrected")
    harness.assert_text_present("1 found")
    harness.assert_text_present("Beast-Kin Ranger")

    harness.screenshot("final_state")
