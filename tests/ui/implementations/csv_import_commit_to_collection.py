"""
Hand-written implementation for csv_import_commit_to_collection.

Reading a list and adding it.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.fill_by_selector("#text", "1 Beast-Kin Ranger (FDN) 100\n1 Cathar Commando (FDN) 139")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("2 found")
    harness.click_by_selector("[data-act=commit]")
    harness.wait_for_visible(".done")
    harness.assert_text_present("Added 2 cards to the collection")
    harness.assert_text_present("Open the batch")

    harness.screenshot("final_state")
