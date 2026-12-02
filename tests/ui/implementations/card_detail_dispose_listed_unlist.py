"""
Hand-written implementation for card_detail_dispose_listed_unlist.

Disposes a copy as "Listed", verifies the Unlist option appears, then unlists it
and verifies it returns to owned status with the Listed option restored.
Then marks it Lost and sets it back to owned with Found.
"""


def steps(harness):
    # start_page: /card/lci/113 — auto-navigated by test runner.
    harness.wait_for_text("Preacher of the Schism")
    # Wait for copies to load.
    harness.wait_for_visible(".copy-section", timeout=5_000)
    # Select "Listed" from the dispose dropdown.
    harness.select_by_label(".dispose-select", "Listed")
    # Click Dispose.
    harness.click_by_selector(".dispose-btn")
    # After dispose, the copy status becomes "listed" which is still active,
    # so no .disposition-badge appears. Instead, the dispose-select now
    # shows "Unlist" instead of "Listed". Wait for the page to re-render.
    harness.wait_for_visible(".dispose-select", timeout=5_000)
    # Verify "Unlist" is now an option (status is "listed").
    harness.select_by_label(".dispose-select", "Unlist")
    # Click Dispose again to unlist (sets status back to "owned").
    harness.click_by_selector(".dispose-btn")
    # After unlisting, the copy is "owned" again. The dispose-select should
    # now show "Listed" as an option again.
    harness.wait_for_visible(".dispose-select", timeout=5_000)
    harness.assert_visible(".dispose-select")
    # Mark the same copy Lost; a lost copy shows the badge and a "Found" way back.
    harness.select_by_label(".dispose-select", "Lost")
    harness.click_by_selector(".dispose-btn")
    harness.wait_for_visible(".disposition-badge.lost", timeout=5_000)
    # Found sets it back to owned: the badge goes and "Listed" is offered again.
    harness.select_by_label(".dispose-select", "Found")
    harness.click_by_selector(".dispose-btn")
    harness.wait_for_hidden(".disposition-badge.lost")
    harness.select_by_label(".dispose-select", "Listed")
    harness.screenshot("final_state")
