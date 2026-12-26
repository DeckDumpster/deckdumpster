"""
Hand-written implementation for collection_inline_deck_creation.

Creates a new deck inline from the card modal's per-copy "Add to Deck"
dropdown using the "New deck…" option. Uses Cathar Commando (FDN 139)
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
    harness.click_by_selector(".copyline .cond >> nth=0")
    harness.click_by_selector(".copypanel [data-do='place']")
    harness.wait_for_visible(".sheet-form select[name='deck']", timeout=5_000)
    # Select "New deck…" and name it in the sheet that asks.
    harness.select_by_label(".sheet-form select[name='deck']", "New deck…")
    harness.fill_by_selector(".sheet-form [name='name']", "Test View")
    harness.click_by_selector(".sheet-form button[type=submit]")
    # Wait for the assignment to complete — the copy section re-renders
    # showing a "Remove" link instead of the "Add to Deck" dropdown.
    harness.wait_for_text("Test View", timeout=5_000)
    harness.click_by_selector(".copypanel [data-do='place']")
    harness.wait_for_visible(".sheet-form [data-remove]", timeout=5_000)
    harness.screenshot("final_state")
