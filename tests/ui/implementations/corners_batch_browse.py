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
    harness.wait_for_visible("#detail-view", timeout=5_000)
    harness.wait_for_visible(".card-item", timeout=5_000)
    harness.assert_text_present("New cards from LGS")
    harness.assert_text_present("Corner")
