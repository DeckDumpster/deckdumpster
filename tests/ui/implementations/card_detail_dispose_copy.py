"""
Hand-written implementation for card_detail_dispose_copy.

Sells a copy with a price and a note.
"""


def steps(harness):
    # start_page: /card/lci/68
    harness.wait_for_text("Orazca Puzzle-Door")
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.click_by_selector('.sheet [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Sold")')
    harness.fill_by_selector('.sheet-form [name="price"]', "5.00")
    harness.fill_by_selector('.sheet-form [name="note"]', "eBay sale")
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_visible('.sheet .facts .badge:has-text("sold")')
    harness.assert_text_present("$5.00")
    harness.assert_text_present("eBay sale")
    harness.screenshot("final_state")
