"""
Hand-written implementation for batches_type_filter_bar.

Verifies the type filter pill bar on the Batches page filters the batch list.
"""


def steps(harness):
    harness.navigate("/batches")
    harness.wait_for_text("Wednesday evening scan")
    harness.assert_element_count("#list select", 0)
    harness.assert_element_count(".trow", 2)
    harness.fill_by_selector("#q", "type:corner")
    harness.wait_for_text("2 of 2")
    harness.assert_text_present("New cards from LGS")
    harness.fill_by_selector("#q", "type:ocr")
    harness.wait_for_visible(".empty")
    harness.fill_by_selector("#q", "")
    harness.wait_for_visible(".trow")
    harness.assert_element_count(".trow", 2)
