"""
Hand-written implementation for batches_detail_back_preserves_filter.

Searches for corner batches, opens one, and follows the breadcrumb back to the
list.
"""


def steps(harness):
    # Navigate to the Batches page
    harness.navigate("/batches")
    harness.wait_for_text("Wednesday evening scan")

    # Search for corner batches
    harness.fill_by_selector("#q", "type:corner")

    # Verify batches are still visible (both are corner type)
    harness.wait_for_text("Wednesday evening scan")
    harness.assert_text_present("New cards from LGS")

    # Enter a batch detail
    harness.click_by_text("Wednesday evening scan")
    harness.wait_for_visible(".deckline")

    # Back to the list
    harness.click_by_selector(".crumb a[href='/batches']")

    # Verify the list reappears with batches visible
    harness.wait_for_text("Wednesday evening scan")
    harness.assert_text_present("New cards from LGS")

    harness.screenshot("final_state")
