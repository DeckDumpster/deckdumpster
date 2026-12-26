"""
Hand-written implementation for binders_manage_from_card_modal.

Assigns an unassigned card to a binder from the card detail modal
on the collection page. Uses Orazca Puzzle-Door (LCI) which is unassigned
and not used by any other test.
"""


def steps(harness):
    # Search for an unassigned card.
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Orazca")
    harness.wait_for_visible("#vtbody .trow")
    harness.click_by_selector("#view-grid-btn")
    # Open the card sheet, then the copy sheet of the free copy, where it is filed from.
    harness.click_by_selector("#vgrid .tile >> nth=0")
    harness.wait_for_visible(".cardsheet", timeout=5_000)
    harness.click_by_selector('.copyline:has(.where:has-text("Free")) .cond >> nth=0')
    harness.click_by_selector(".copypanel [data-do='place']")
    harness.select_by_label(".sheet-form select[name='binder']", "Trade Binder")
    harness.wait_for_text("Trade Binder", timeout=5_000)
    harness.screenshot("final_state")
