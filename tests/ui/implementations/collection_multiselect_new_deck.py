"""
Hand-written implementation for collection_multiselect_new_deck.

Multi-selects a card and creates a new deck inline via the assign modal's
"New Deck..." option. Uses Ruby Medallion (MH3 295) which is
unassigned. The new deck is named in the
page's own sheet.
"""


def steps(harness):
    # Search for an unassigned card.
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Ruby Medallion")
    harness.wait_for_visible("#vtbody .trow")
    # Open the more menu and enable multi-select.
    harness.click_by_selector("#more-menu-btn")
    harness.click_by_selector("[role=menuitem]:has-text('elect')")
    # Select the card via its checkbox in the table row.
    harness.click_by_selector("#vtbody .trow [data-pick]")
    # Click "Add to Deck" in the selection bar.
    harness.click_by_selector("#sel-deck-btn")
    # Wait for the assign overlay to appear.
    harness.wait_for_visible("#assign-deck-select", timeout=5_000)
    harness.select_by_label("#assign-deck-select", "New Deck...")
    # Click the Add button, then name the new deck in the sheet that asks.
    harness.click_by_selector("#assign-add")
    harness.fill_by_selector("#ask-field", "Test View")
    harness.click_by_selector(".sheet button[type=submit]")
    # Wait for the overlay to close.
    harness.wait_for_hidden("#assign-deck-select", timeout=5_000)
    harness.screenshot("final_state")
