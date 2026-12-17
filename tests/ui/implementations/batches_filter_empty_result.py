"""
Hand-written implementation for batches_filter_empty_result.

Verifies that filtering to a type with no matching batches shows the
empty state message, and switching back to All restores the list.
"""


def steps(harness):
    harness.navigate("/batches")
    harness.wait_for_text("Wednesday evening scan")
    harness.fill_by_selector("#q", "type:ocr")
    harness.wait_for_text("No batches match")
    harness.click_by_selector("[data-reset]")
    harness.wait_for_text("Wednesday evening scan")
    harness.assert_text_present("New cards from LGS")
