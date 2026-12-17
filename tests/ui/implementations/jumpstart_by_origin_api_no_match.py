"""
Add by corners says nothing about a Jumpstart deck until a face card is read.
"""


def steps(harness):
    # start_page is /ingest-corners (auto-navigated by harness)

    harness.assert_visible(".drop")
    harness.assert_element_count(".note.js", 0)
    harness.assert_element_count("#results .rrow", 0)
    harness.assert_text_present("The cards in a photo show here")
    harness.assert_text_present("New session")

    harness.screenshot("final_state")
