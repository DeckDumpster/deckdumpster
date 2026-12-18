"""
Hand-written implementation for collection_inline_deck_creation.

Creates a new deck inline from the card modal's per-copy "Add to Deck"
dropdown using the "New Deck..." option. Uses Cathar Commando (FDN 139)
which is unassigned. The new deck is named in the page's own sheet.
"""


def steps(harness):
    # Search for an unassigned card.
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Cathar Commando")
    # Wait for results and switch to grid view.
    harness.wait_for_visible("#vtbody .trow")
    harness.click_by_selector("#view-grid-btn")
    # Click the card in grid view.
    harness.click_by_selector("#vgrid .tile[data-i]")
    # Wait for modal and copies to load.
    harness.wait_for_visible(".cardsheet", timeout=5_000)
    harness.click_by_selector(".copyrow .cond >> nth=0")
    harness.click_by_selector(".copypanel [data-act='move']")
    harness.wait_for_visible("select.copy-add-to-deck", timeout=5_000)
    # Select "New Deck..." and name it in the sheet that asks.
    harness.select_by_label("select.copy-add-to-deck", "New Deck...")
    harness.fill_by_selector("#ask-field", "Test View")
    harness.click_by_selector(".sheet button[type=submit]")
    # Wait for the assignment to complete — the copy section re-renders
    # showing a "Remove" link instead of the "Add to Deck" dropdown.
    harness.wait_for_text("Test View", timeout=5_000)
    harness.click_by_selector(".copypanel [data-act='move']")
    harness.wait_for_visible(".copy-remove-deck", timeout=5_000)
    harness.screenshot("final_state")
