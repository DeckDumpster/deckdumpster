"""
Hand-written implementation for csv_import_parse_and_resolve_decklist.

Reading a deck list shows its cards as found.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.fill_by_selector("#text", "1 Beast-Kin Ranger (FDN) 100\n1 Cathar Commando (FDN) 139")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("2 found")
    harness.assert_text_present("Read as a deck list")
    harness.assert_text_present("Beast-Kin Ranger")
    harness.assert_text_present("Cathar Commando")
    harness.assert_visible("[data-act=commit]")
    harness.assert_visible("[data-act=cancel]")

    harness.screenshot("final_state")
