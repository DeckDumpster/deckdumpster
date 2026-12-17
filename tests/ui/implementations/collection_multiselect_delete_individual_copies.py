"""
Hand-written implementation for collection_multiselect_delete_individual_copies.

Enables multi-select on the collection page, searches for Unstoppable Slasher
(2 copies), selects one, deletes it, and verifies only 1 copy remains.
"""


def steps(harness):
    # Navigate and search for Unstoppable Slasher
    harness.navigate("/collection")
    harness.wait_for_visible("#vtbody .trow", timeout=15000)
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Unstoppable Slasher")
    harness.wait_for_visible("#vtbody .trow")

    # Enable multi-select (triggers re-fetch with expand=copies)
    harness.click_by_selector("#more-menu-btn")
    harness.click_by_selector("[role=menuitem]:has-text('elect')")

    # Wait for expanded rows — should be 2 individual copies
    harness.wait_for_visible("#vtbody .trow")
    harness.screenshot("two_individual_copies")

    # Select first checkbox only
    harness.click_by_selector("#vtbody .trow[data-i='0'] [data-pick]")

    # Click delete (confirm dialog auto-accepted)
    harness.click_by_selector("#sel-delete-btn")
    harness.click_by_selector("#sel-delete-confirm")

    # Wait for re-fetch — should be 1 copy remaining
    harness.wait_for_text("1 card")

    harness.screenshot("final_state")
