"""
Hand-written implementation for collection_multiselect_delete.

Enters multi-select mode, selects an unassigned card, and deletes it.
Uses Orazca Puzzle-Door, whose one copy no deck or cube holds (a held copy
is refused deletion). The browser confirm dialog is auto-accepted by the
harness.
"""


def steps(harness):
    # Navigate and search for an unassigned card
    harness.navigate("/collection")
    harness.wait_for_visible("#vtbody .trow", timeout=15000)
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Orazca Puzzle-Door")
    harness.wait_for_visible("#vtbody .trow")

    # Open more menu and enable multi-select
    harness.click_by_selector("#more-menu-btn")
    harness.click_by_selector("[role=menuitem]:has-text('elect')")

    # Select the card via its checkbox
    harness.click_by_selector("#vtbody .trow [data-pick]")

    # Click delete (confirm dialog auto-accepted)
    harness.click_by_selector("#sel-delete-btn")
    harness.click_by_selector("#sel-delete-confirm")

    # Wait for card to be removed (status switches to "results" noun when totalQty=0)
    harness.wait_for_text("0 results")

    harness.screenshot("final_state")
