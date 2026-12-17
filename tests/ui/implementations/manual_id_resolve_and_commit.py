"""
Hand-written implementation for manual_id_resolve_and_commit.

Typed cards are found, put in a deck and added.
"""


def steps(harness):
    # start_page: /import?k=ids (from the hint)
    harness.wait_for_visible("#qcn")
    harness.select_by_label("#qr", "C")
    harness.fill_by_selector("#qcn", "100")
    harness.fill_by_selector("#qset", "fdn")
    harness.click_by_selector("[data-act=addid]")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("Beast-Kin Ranger")
    harness.select_by_label("#dest", "Bolt Tribal")
    harness.click_by_selector("[data-act=commit]")
    harness.wait_for_visible(".done")
    harness.assert_text_present("Added 1 card to the collection")
    harness.assert_text_present("into Bolt Tribal")

    harness.screenshot("final_state")
