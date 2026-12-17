"""
Hand-written implementation for csv_import_failed_cards_display.

Found and not-found lines are shown together.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.fill_by_selector("#text", "1 Nonexistent Card XYZ (ZZZ) 999\n1 Beast-Kin Ranger (FDN) 100")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("1 not found")
    harness.assert_text_present("1 found")
    harness.assert_text_present("Beast-Kin Ranger")
    harness.assert_visible(".trow.bad [data-act=find]")

    harness.screenshot("final_state")
