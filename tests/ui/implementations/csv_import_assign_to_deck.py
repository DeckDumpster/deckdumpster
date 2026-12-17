"""
Hand-written implementation for csv_import_assign_to_deck.

A list's cards can be put in a deck.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.fill_by_selector("#text", "1 Beast-Kin Ranger (FDN) 100")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_visible("#dest")
    harness.select_by_label("#dest", "Bolt Tribal")
    harness.click_by_selector("[data-act=commit]")
    harness.wait_for_visible(".done")
    harness.assert_text_present("into Bolt Tribal")

    harness.screenshot("final_state")
