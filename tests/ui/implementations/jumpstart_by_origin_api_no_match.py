"""
No Jumpstart note and no deck choice before a photo is read.
"""


def steps(harness):
    harness.wait_for_visible(".drop")
    harness.assert_element_count(".note.js", 0)
    harness.assert_element_count("#dest", 0)
    harness.assert_text_present("The cards in a photo show here")
    harness.assert_text_present("New session")

    harness.screenshot("final_state")
