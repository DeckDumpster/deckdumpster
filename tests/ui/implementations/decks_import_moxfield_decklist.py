"""
Hand-written implementation for decks_import_moxfield_decklist.

A text decklist is read on the Card list tab.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.wait_for_visible("#text")
    harness.select_by_label("#fmt", "Deck list (text)")
    harness.fill_by_selector("#text", "1 Scrawling Crawler (FDN) 132")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("Scrawling Crawler")

    harness.screenshot("final_state")
