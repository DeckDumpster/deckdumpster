"""
Add by corners before a photo: the drop zone, the empty results and the header.
"""


def steps(harness):
    harness.navigate("/ingest-corners")

    harness.assert_text_present("Drop a photo of card corners")
    harness.assert_visible(".drop [data-act='camera']")
    harness.assert_visible(".drop [data-act='choose']")
    harness.assert_text_present("The cards in a photo show here")
    harness.assert_element_count("#results .rrow", 0)
    harness.assert_text_present("Add by corners")
    harness.assert_text_present("New session")

    harness.click_by_selector("#head button[aria-haspopup='menu']")
    harness.assert_text_present("Add photos")
    harness.assert_text_present("Review")
    harness.assert_text_present("Batches")

    harness.screenshot("final_state")
