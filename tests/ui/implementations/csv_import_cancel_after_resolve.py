"""
Hand-written implementation for csv_import_cancel_after_resolve.

Cancel drops the preview.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.fill_by_selector("#text", "1 Beast-Kin Ranger (FDN) 100")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("1 found")
    harness.click_by_selector("[data-act=cancel]")
    harness.assert_text_present("Paste a list or drop a file, then Read the list.")
    harness.assert_element_count(".ord", 0)

    harness.screenshot("final_state")
