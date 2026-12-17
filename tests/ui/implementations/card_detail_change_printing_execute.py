"""
Hand-written implementation for card_detail_change_printing_execute.

Changes a copy's printing; the page follows the copy to it.
"""


def steps(harness):
    # start_page: /card/fdn/34 — Curator of Destinies (4 printings)
    harness.wait_for_text("Curator of Destinies")
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.click_by_selector('.sheet [data-do="printing"]')
    harness.wait_for_visible(".sheet .printings")
    harness.click_by_selector('.printings [data-printing][aria-current="false"]')
    harness.wait_for_hidden(".sheet .printings")
    harness.wait_for_visible(".copyrow")
    harness.assert_text_present("Curator of Destinies")
    harness.screenshot("final_state")
