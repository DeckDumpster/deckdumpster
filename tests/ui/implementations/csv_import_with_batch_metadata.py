"""
Hand-written implementation for csv_import_with_batch_metadata.

The Card list tab has optional batch fields.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.wait_for_visible("#text")
    harness.click_by_selector("details.batch summary")
    harness.fill_by_selector("[data-b=name]", "Test Batch")
    harness.select_by_label("[data-b=product]", "Booster box")
    harness.fill_by_selector("[data-b=set]", "FDN")
    harness.assert_visible("[data-b=name]")
    harness.assert_visible("[data-b=product]")
    harness.assert_visible("[data-b=set]")

    harness.screenshot("final_state")
