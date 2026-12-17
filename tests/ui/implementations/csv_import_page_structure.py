"""
Hand-written implementation for csv_import_page_structure.

The Card list tab as it first loads.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.wait_for_visible("#text")
    harness.assert_text_present("Import a card list")
    harness.assert_text_present("Drop a .csv or .txt file here")
    harness.assert_text_present("Paste a list or drop a file, then Read the list.")
    harness.assert_text_present("Auto-detect")
    harness.assert_text_present("Deck list (text)")
    harness.assert_text_present("Moxfield (CSV)")
    harness.assert_text_present("Archidekt (CSV)")
    harness.assert_text_present("Deckbox (CSV)")
    harness.assert_text_present("Name the batch")
    harness.assert_visible("[data-tab=list][aria-selected=true]")
    harness.assert_visible("#fmt")
    harness.assert_visible("[data-act=read][disabled]")
    harness.assert_visible(".site")

    harness.screenshot("final_state")
