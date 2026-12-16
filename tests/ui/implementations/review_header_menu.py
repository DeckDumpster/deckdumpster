"""
The header's menu and the way to the upload page.
"""


def steps(harness):
    harness.wait_for_visible(".phead button[aria-haspopup='menu']")
    harness.click_by_selector(".phead button[aria-haspopup='menu']")
    harness.assert_text_present("Add by corners")
    harness.assert_text_present("Batches")
    harness.assert_text_present("Recognition cost")
    harness.click_by_text("Add photos…", exact=True)
    harness.wait_for_visible("#drop-zone")

    harness.screenshot("final_state")
