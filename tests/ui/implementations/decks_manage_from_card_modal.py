"""
Hand-written implementation for decks_manage_from_card_modal.

Assigns an unassigned card to a deck from the card detail modal.
Uses Cathar Commando (FDN 139) which is owned and unassigned in the fixture.
"""


def steps(harness):
    # Search for an unassigned owned card.
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Cathar Commando")
    harness.wait_for_visible("#vtbody .trow")
    harness.click_by_selector("#view-grid-btn")
    # Open the card sheet, then the copy sheet of the free copy, where it is filed from.
    harness.click_by_selector("#vgrid .tile >> nth=0")
    harness.wait_for_visible(".cardsheet", timeout=5_000)
    harness.click_by_selector('.copyline:has(.where:has-text("Free")) .cond >> nth=0')
    harness.click_by_selector(".copypanel [data-do='place']")
    harness.select_by_label(".sheet-form select[name='deck']", "Bolt Tribal")
    harness.wait_for_text("Bolt Tribal", timeout=5_000)
    harness.screenshot("final_state")
