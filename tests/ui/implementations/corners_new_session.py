"""
New session says the next cards go in a new batch.
"""


def steps(harness):
    harness.navigate("/ingest-corners")
    harness.assert_visible(".drop")

    harness.click_by_text("New session", exact=True)

    harness.wait_for_visible(".toast")
    harness.assert_text_present("New session: the next cards go in a new batch")
    harness.assert_element_count("#results .rrow", 0)
    harness.assert_text_present("The cards in a photo show here")

    harness.screenshot("final_state")
