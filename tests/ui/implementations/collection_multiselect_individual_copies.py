"""
Hand-written implementation for collection_multiselect_individual_copies.

Enables multi-select on the collection page, verifies individual copy rows
appear for Scrawling Crawler, selects the unassigned copy, and assigns it
to deck 2 (Eldrazi Ramp).
"""


def steps(harness):
    # Navigate to collection and search
    harness.navigate("/collection")
    harness.wait_for_visible("#vtbody .trow", timeout=15000)
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Scrawling Crawler")
    harness.wait_for_visible("#vtbody .trow")

    # Enable multi-select (triggers re-fetch with expand=copies)
    harness.click_by_selector("#more-menu-btn")
    harness.click_by_selector("[role=menuitem]:has-text('elect')")

    # Wait for re-fetch with expanded rows
    harness.wait_for_visible("#vtbody .trow")
    harness.screenshot("expanded_individual_copies")

    # Select the unassigned copy's checkbox
    harness.click_by_selector("#vtbody .trow[data-i='2'] [data-pick]")

    # Assign to deck
    harness.click_by_selector("#sel-deck-btn")
    harness.wait_for_visible("#assign-deck-select")
    harness.select_by_label("#assign-deck-select", "Eldrazi Ramp")
    harness.click_by_selector("#assign-add")
    harness.wait_for_hidden("#assign-deck-select")

    harness.screenshot("final_state")
