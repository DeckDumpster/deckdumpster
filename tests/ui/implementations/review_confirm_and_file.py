"""
Confirm, then file into a binder. DESTRUCTIVE: adds a copy.
"""


def steps(harness):
    harness.wait_for_visible("#queue .qi:has-text('Canyon Wildcat')")
    harness.click_by_selector("#queue .qi:has-text('Canyon Wildcat')")
    harness.wait_for_visible("#item [data-act='confirm']")
    harness.click_by_selector("#item [data-act='confirm']")
    harness.wait_for_text("File 1 card…")
    harness.assert_text_present("Ready to file")
    harness.click_by_selector("#file")
    harness.wait_for_visible(".sheet select[name='to']")
    harness.assert_element_count(".sheet option[value^='deck:']", 2)
    harness.assert_element_count(".sheet option[value^='binder:']", 2)
    harness.select_by_label(".sheet select[name='to']", "Trade Binder")
    harness.click_by_text("File 1", exact=True)
    harness.wait_for_text("Filed 1 into the collection")
    harness.wait_for_hidden("#queue .qi:has-text('Canyon Wildcat')")
    harness.assert_text_present("To review")

    harness.screenshot("final_state")
