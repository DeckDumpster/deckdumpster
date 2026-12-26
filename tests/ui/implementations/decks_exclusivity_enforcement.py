"""
Hand-written implementation for decks_exclusivity_enforcement.

Assigns an unassigned copy of Scrawling Crawler to Trade Binder.
Scrawling Crawler has 3 copies: 2 in Bolt Tribal, 1 unassigned (#3).
"""


def steps(harness):
    # Search for Scrawling Crawler on the collection page.
    harness.fill_by_placeholder("Search (e.g. t:creature c:r mv>=3)", "Scrawling Crawler")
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
