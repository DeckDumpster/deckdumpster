"""
Hand-written implementation for card_detail_change_printing_execute.

Changes a copy's printing; the page follows the copy to it.
"""


def steps(harness):
    # start_page: /card/fdn/34 — Curator of Destinies (4 printings)
    harness.wait_for_text("Curator of Destinies")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.click_by_selector('.copypanel [data-do="more"]')
    harness.click_by_selector('.menu-list button:has-text("Change printing…")')
    harness.wait_for_visible(".sheet .printings")
    harness.click_by_selector('.printings [data-printing][aria-current="false"]')
    harness.wait_for_hidden(".sheet .printings")
    harness.wait_for_visible(".copyrow")
    harness.assert_text_present("Curator of Destinies")
    harness.screenshot("final_state")
