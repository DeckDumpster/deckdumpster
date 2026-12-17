"""
Hand-written implementation for corners_batch_browse.

Navigates to the batches page, filters for corner batches, and clicks
one to see its cards in the detail view.
"""


def steps(harness):
    harness.wait_for_visible(".trow", timeout=5_000)
    harness.fill_by_selector("#q", "type:corner")
    harness.wait_for_visible(".trow", timeout=5_000)
    harness.click_by_text("New cards from LGS")
    # Wait for detail view to appear with cards.
    harness.wait_for_visible(".ctable .trow", timeout=5_000)
    # Verify batch metadata is shown.
    harness.assert_text_present("New cards from LGS")
    harness.assert_text_present("Corner")
