"""
Hand-written implementation for csv_import_batch_metadata_in_commit.

A named batch is added with its product and set.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.wait_for_visible("#text")
    harness.click_by_selector("details.batch summary")
    harness.fill_by_selector("[data-b=name]", "Test Batch")
    harness.select_by_label("[data-b=product]", "Booster box")
    harness.fill_by_selector("[data-b=set]", "FDN")
    harness.fill_by_selector("#text", "1 Beast-Kin Ranger (FDN) 100")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("1 found")
    harness.click_by_selector("[data-act=commit]")
    harness.wait_for_visible(".done")
    harness.assert_text_present("Added 1 card to the collection")
    harness.assert_text_present("Open the batch")

    harness.screenshot("final_state")
